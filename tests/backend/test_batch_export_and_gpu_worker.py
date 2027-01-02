"""Tests for Batch Export JPEGs to Library, Deferred RAW AI Denoise, and Remote GPU Worker API + auto-fallback."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.models import LibraryCreate, ParametricRecipe
from mirrormere.worker.gpu_client import RemoteGpuWorker
from mirrormere.worker.handlers.scanner import ingest_single_path
from mirrormere.worker.queue import JobExecutionContext, process_one_job


def _make_jpeg_file(path: Path, *, bg: tuple[int, int, int] = (70, 120, 180)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (400, 300), color=bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle([30, 30, 130, 90], fill=(235, 185, 95))
    exif = Image.Exif()
    exif[0x010F] = "Sony"
    exif[0x0110] = "ILCE-7M4"
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x9003] = "2027:01:01 18:30:00"
    exif_ifd[0x8827] = 6400
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=94, exif=exif.tobytes())
    path.write_bytes(buf.getvalue())
    return path


def _setup_env(tmp_path: Path) -> tuple[TestClient, str, Database, BootstrapConfig, int, int, Path, int]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    Database(cfg.catalog_db_path).migrate()
    app = create_app(config=cfg)
    client = TestClient(app)
    boot = client.get("/api/bootstrap")
    assert boot.status_code == 200
    csrf = boot.json()["csrf_token"]
    db: Database = app.state.db

    raw_dir = tmp_path / "raw_shoots"
    main_dir = tmp_path / "main_photos"
    raw_dir.mkdir()
    main_dir.mkdir()
    with db.write_tx() as wconn:
        raw_lib = libs_q.create_library(
            wconn, LibraryCreate(name="RAW Shoots", root_path=str(raw_dir), role="main")
        )
        main_lib = libs_q.create_library(
            wconn, LibraryCreate(name="Photos", root_path=str(main_dir), role="main")
        )

    src_file = _make_jpeg_file(raw_dir / "LifeTeen" / "DSC0042.JPG")
    aid = ingest_single_path(db, int(raw_lib.id), src_file, enqueue_downstream=False)
    assert aid is not None
    with db.write_tx() as wconn:
        wconn.execute(
            "UPDATE assets SET rating = 5, flag = 'pick', user_caption = 'LifeTeen worship' WHERE id = ?",
            (int(aid),),
        )
        wconn.execute(
            """
            INSERT INTO asset_metadata (asset_id, camera_make, camera_model, iso, raw_exif_json, extractor_version)
            VALUES (?, 'Sony', 'ILCE-7M4', 6400, '{}', 'test')
            ON CONFLICT(asset_id) DO UPDATE SET iso = 6400
            """,
            (int(aid),),
        )
        edits_q.save_edit_stack(
            wconn,
            int(aid),
            ParametricRecipe(exposure_ev=0.4, contrast=10.0, denoise_ai_amount=65.0),
            source="user",
            note="LifeTeen Edit",
        )
    return client, csrf, db, cfg, int(raw_lib.id), int(main_lib.id), main_dir, int(aid)


def test_batch_export_homelab_cpu_fallback_and_metadata_carryover(tmp_path: Path) -> None:
    client, csrf, db, cfg, _raw_lib_id, main_lib_id, main_dir, src_aid = _setup_env(tmp_path)
    headers = {CSRF_HEADER: csrf}

    # No GPU worker online -> status reports online=False
    st0 = client.get("/api/gpu-worker/status")
    assert st0.status_code == 200
    assert st0.json()["online"] is False

    # Queue batch export with deferred denoise enabled
    resp = client.post(
        "/api/export/batch-to-library",
        headers=headers,
        json={
            "asset_ids": [src_aid],
            "target_library_id": main_lib_id,
            "target_subfolder": "2027/LifeTeen",
            "folder_template": "",
            "format": "jpeg",
            "quality": 90,
            "max_edge": 320,
            "denoise_mode": "recipe",
            "copy_metadata": True,
        },
    )
    assert resp.status_code == 200, resp.text
    batch_id = resp.json()["batch_id"]
    assert resp.json()["queued_count"] == 1

    # Homelab worker processes the batch_export_asset job on CPU
    ctx = JobExecutionContext(db=db, config=cfg)
    ran = process_one_job(ctx, lane="thumbs", worker_id="homelab-cpu", yield_gpu_jobs=True)
    assert ran is not None
    assert ran["outcome"] == "succeeded"

    # Batch status reports succeeded + exported file in target library with carried-over metadata
    bst = client.get(f"/api/export/batch/{batch_id}")
    assert bst.status_code == 200
    data = bst.json()
    assert data["succeeded"] == 1
    assert data["failed"] == 0
    assert data["target_folder"] == "2027/LifeTeen"
    assert len(data["exported_asset_ids"]) == 1
    exported_path = main_dir / "2027" / "LifeTeen" / "DSC0042.jpg"
    assert exported_path.is_file()
    with Image.open(exported_path) as im:
        assert max(im.size) == 320

    with db.read_conn() as rconn:
        row = rconn.execute(
            "SELECT rating, flag, user_caption FROM assets WHERE id = ?",
            (data["exported_asset_ids"][0],),
        ).fetchone()
        assert row is not None
        assert int(row["rating"]) == 5
        assert str(row["flag"]) == "pick"
        assert str(row["user_caption"]) == "LifeTeen worship"


def test_remote_gpu_worker_yield_claim_and_upload_export(tmp_path: Path) -> None:
    client, csrf, db, cfg, _raw_lib_id, main_lib_id, main_dir, src_aid = _setup_env(tmp_path)
    headers = {CSRF_HEADER: csrf}

    # 1. Remote GPU worker sends heartbeat -> online=True
    hb = client.post(
        "/api/gpu-worker/heartbeat",
        headers=headers,
        json={
            "worker_id": "gpu:proartp16-1",
            "hostname": "proartp16-1",
            "gpu_name": "NVIDIA GeForce RTX 4070 Laptop GPU",
            "vram_mb": 8188,
            "cuda_available": True,
            "providers": ["CUDAExecutionProvider", "CPUExecutionProvider"],
            "models": ["builtin_bm3d", "rawnind-utnet2-bayer"],
        },
    )
    assert hb.status_code == 200
    assert hb.json()["online"] is True

    # 2. Enqueue batch export
    resp = client.post(
        "/api/export/batch-to-library",
        headers=headers,
        json={
            "asset_ids": [src_aid],
            "target_library_id": main_lib_id,
            "target_subfolder": "Exports/LifeTeen",
            "folder_template": "",
            "format": "jpeg",
            "quality": 92,
            "denoise_mode": "recipe",
            "compute_preference": "auto",
        },
    )
    assert resp.status_code == 200
    batch_id = resp.json()["batch_id"]

    # 3. Homelab CPU worker YIELDS fresh GPU job while ProArt is online!
    with db.write_tx() as wconn:
        stolen = jobs_q.claim_job(
            wconn,
            lane="thumbs",
            worker_id="homelab-cpu",
            yield_gpu_jobs=True,
        )
    assert stolen is None

    # 4. RemoteGpuWorker claims, downloads, renders locally, and uploads JPEG back to Homelab
    worker_cfg = BootstrapConfig(
        data_dir=tmp_path / "proart_data",
        cache_dir=tmp_path / "proart_cache",
        config_dir=tmp_path / "proart_config",
    )
    # Inject CSRF header on TestClient for loopback test harness
    client.headers.update(headers)
    gpu_worker = RemoteGpuWorker(
        server_url=str(client.base_url),
        bearer_token="test-token-placeholder",
        config=worker_cfg,
        worker_id="gpu:proartp16-1",
        http_client=client,  # type: ignore[arg-type]
    )
    gpu_worker.caps["cuda_available"] = False  # deterministic CPU in CI test runner
    result = gpu_worker.run_once()
    assert result is not None
    assert result["target_rel_path"] == "Exports/LifeTeen/DSC0042.jpg"
    assert (main_dir / "Exports" / "LifeTeen" / "DSC0042.jpg").is_file()

    # 5. Batch status now shows 100% succeeded with remote worker provider tag
    bst = client.get(f"/api/export/batch/{batch_id}")
    assert bst.status_code == 200
    assert bst.json()["succeeded"] == 1
    assert bst.json()["providers_used"]
    assert pytest.approx(1) == len(bst.json()["exported_asset_ids"])
