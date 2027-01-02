"""Comprehensive offline unit & integration tests for Phase 1 Studio subsystems:
- Transparent SHA-256 Local Model Manager (offline block, corrupt cleanup, manifests, custom install, verify, remove)
- SD Card / Camera Shoot Importer (removable volumes, pre-copy dedup, O_RDONLY atomic copy, mtime, presets, auto-horizon, high-ISO RAW AI denoise enqueue, event_journal)
- Guided Filter matte edge refinement, interactive point-select masks & models_manager wiring in masking.py / pets.py
- Dependency-free stdio JSON-RPC 2.0 MCP Server (read-only safe mode & --allow-edits)
- Studio REST API routes & CLI (`models`, `import-card`, `denoise`, `mcp`)

Strictly zero external network calls and zero access to personal user directories.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import stat
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import cv2
import httpx
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from typer.testing import CliRunner

from mirrormere import models_manager as mm
from mirrormere.api.app import create_app
from mirrormere.api.events import EventHub
from mirrormere.api.routes import creative_ask, studio
from mirrormere.api.security import CSRF_HEADER, LocalhostSecurityMiddleware
from mirrormere.cli import app as cli_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import masks as masks_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.mcp_server import MirrormereMCPServer
from mirrormere.models import LibraryCreate, ParametricRecipe
from mirrormere.worker.handlers import masking as masking_h
from mirrormere.worker.handlers import pets as pets_h
from mirrormere.worker.handlers.scanner import reconcile_library
from mirrormere.worker.handlers.sd_importer import (
    SdImportRequest,
    detect_horizon_from_rgb,
    execute_card_import,
    expand_import_folder_template,
    list_removable_volumes,
    scan_import_source,
)

# ============================================================================
# Shared Test Fixture Helpers
# ============================================================================


def _make_env(tmp_path: Path) -> tuple[Database, BootstrapConfig]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    res = db.migrate()
    assert 17 in res.applied_versions
    return db, cfg


def _make_jpeg(
    path: Path,
    *,
    size: tuple[int, int] = (480, 360),
    bg: tuple[int, int, int] = (60, 110, 170),
    accent: tuple[int, int, int] = (230, 140, 75),
    exif_dt: str | None = "2025:08:19 14:22:10",
    camera_make: str = "Sony",
    camera_model: str = "ILCE-7M4",
    iso: int | None = 400,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=bg)
    draw = ImageDraw.Draw(img)
    w, h = size
    draw.ellipse([w // 3, h // 4, 2 * w // 3, 3 * h // 4], fill=accent, outline=(25, 25, 25), width=4)

    exif = Image.Exif()
    if camera_make:
        exif[0x010F] = camera_make
    if camera_model:
        exif[0x0110] = camera_model
    exif_ifd = exif.get_ifd(0x8769)
    if exif_dt:
        exif_ifd[0x9003] = exif_dt
    if iso is not None:
        exif_ifd[0x8827] = int(iso)
    img.save(path, format="JPEG", quality=92, exif=exif.tobytes())
    return path


def _make_tiff_raw(
    path: Path,
    *,
    iso: int = 6400,
    exif_dt: str = "2025:08:19 14:22:10",
    camera_make: str = "Sony",
    camera_model: str = "ILCE-7M4",
) -> Path:
    """Create a synthetic TIFF-structured .ARW file carrying real EXIF tags (readable strictly O_RDONLY)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (64, 48), color=(90, 95, 100))
    exif = Image.Exif()
    exif[0x010F] = camera_make
    exif[0x0110] = camera_model
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x9003] = exif_dt
    exif_ifd[0x8827] = int(iso)
    img.save(path, format="TIFF", exif=exif.tobytes())
    return path


def _make_tilted_horizon_image(path: Path, tilt_deg: float = 3.5) -> Path:
    """Create a synthetic coastal landscape with a crisp horizon tilted by +tilt_deg (down to right)."""
    w, h = 640, 480
    img = np.zeros((h, w, 3), dtype=np.uint8)
    slope = math.tan(math.radians(tilt_deg))
    cx, cy = w * 0.5, h * 0.48
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    horizon_y = cy + slope * (xx - cx)
    # Bright sky above horizon, dark ocean below
    sky = yy < horizon_y
    img[sky] = (170, 210, 245)
    img[~sky] = (28, 52, 78)
    # Add a second parallel cloud deck line for clean consensus
    cloud_band = (yy > horizon_y - 60) & (yy < horizon_y - 45)
    img[cloud_band] = (235, 242, 250)

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(img, mode="RGB").save(path, format="JPEG", quality=95)
    return path


def _make_two_object_scene(path: Path) -> Path:
    """Create a scene with two distinct, separated colored objects on a neutral dark background."""
    w, h = 400, 300
    img = np.full((h, w, 3), (30, 35, 42), dtype=np.uint8)
    # Bright crimson circle on left (center ~ x=0.25, y=0.50)
    cv2.circle(img, (100, 150), 52, (230, 50, 55), thickness=-1)
    # Bright emerald square on right (center ~ x=0.75, y=0.50)
    cv2.rectangle(img, (255, 95), (345, 205), (45, 215, 95), thickness=-1)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(img, mode="RGB").save(path, format="PNG")
    return path


def _chmod_tree(root: Path, *, writable: bool) -> None:
    if not root.exists():
        return
    for dirpath, _dirnames, filenames in os.walk(root, topdown=writable):
        p_dir = Path(dirpath)
        if writable:
            p_dir.chmod(0o755)
            for fn in filenames:
                (p_dir / fn).chmod(0o644)
        else:
            for fn in filenames:
                (p_dir / fn).chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            p_dir.chmod(
                stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH
            )


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ============================================================================
# 1. Local AI Model Manager Tests
# ============================================================================


def test_model_catalog_offline_block_sha256_corrupt_cleanup_and_custom_install(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"

    # Verify all required Phase 1 models exist in catalog with verified RawNIND hash
    required_ids = {
        "rawnind-utnet2-bayer",
        "rawforge-treenet-heavy",
        "rawforge-treenet-xtrans",
        "rawforge-deblur",
        "birefnet-lite",
        "depth-anything-v2-small",
        "mobilesam-encoder",
        "mobilesam-decoder",
        "yolo11n-pet",
        "megadescriptor-pet",
    }
    assert required_ids.issubset(set(mm.MODEL_CATALOG.keys()))
    rawnind = mm.MODEL_CATALOG["rawnind-utnet2-bayer"]
    assert rawnind.sha256 == "da27509dab6a2915da67e988acd86cf71f9d5bbc8d1aa0ed32933578a887b901"
    assert rawnind.category == "denoise"
    assert rawnind.license_name == "CC-BY-4.0"
    assert rawnind.commercial_ok is True
    assert rawnind.manifest_spec is not None

    # 1A. Global Offline Mode MUST block downloads before touching HTTP transport
    http_calls = 0
    good_payload = b"ONNX-FAKE-MODEL-BYTES-" * 2048
    good_sha = _sha256_bytes(good_payload)
    corrupt_payload = b"CORRUPTED-PAYLOAD-XYZ"

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        if "corrupt" in str(request.url):
            return httpx.Response(200, content=corrupt_payload)
        return httpx.Response(
            200,
            content=good_payload,
            headers={"content-length": str(len(good_payload))},
        )

    client = httpx.Client(transport=httpx.MockTransport(_mock_handler))
    try:
        with pytest.raises(mm.OfflineModeError):
            mm.install_model(
                data_dir,
                "rawnind-utnet2-bayer",
                offline_mode=True,
                http_client=client,
            )
        assert http_calls == 0
        assert mm.get_model_path(data_dir, "rawnind-utnet2-bayer") is None

        # 1B. Corrupt download fails SHA-256 verification and deletes .tmp immediately
        with pytest.raises(mm.ChecksumMismatchError) as exc_info:
            mm.install_model(
                data_dir,
                "rawnind-utnet2-bayer",
                offline_mode=False,
                http_client=client,
                download_url_override="https://models.example.test/corrupt/rawnind.onnx",
            )
        assert exc_info.value.expected == rawnind.sha256
        assert exc_info.value.actual == _sha256_bytes(corrupt_payload)
        assert mm.get_model_path(data_dir, "rawnind-utnet2-bayer") is None
        denoise_dir = data_dir / "models" / "denoise"
        assert list(denoise_dir.glob("*")) == []  # Zero corrupt or .tmp files left behind!

        # 1C. Valid download installs atomically, triggers progress_cb, and writes sibling denoise-model.json
        progress_events: list[tuple[int, int | None]] = []
        installed = mm.install_model(
            data_dir,
            "rawnind-utnet2-bayer",
            offline_mode=False,
            progress_cb=lambda cur, tot: progress_events.append((cur, tot)),
            http_client=client,
            expected_sha256=good_sha,
            download_url_override="https://models.example.test/good/rawnind_utnet2_bayer.onnx",
        )
        assert installed["installed"] is True
        assert installed["verified"] is True
        assert installed["installed_sha256"] == good_sha
        assert progress_events and progress_events[-1][0] == len(good_payload)

        model_path = mm.get_model_path(data_dir, "rawnind-utnet2-bayer")
        assert model_path is not None and model_path.is_file()
        assert model_path.read_bytes() == good_payload

        sibling_manifest = denoise_dir / "denoise-model.json"
        assert sibling_manifest.is_file()
        manifest_data = json.loads(sibling_manifest.read_text(encoding="utf-8"))
        assert manifest_data["id"] == "rawnind-utnet2-bayer"
        assert manifest_data["model_file"] == "rawnind_utnet2_bayer.onnx"
        assert manifest_data["cfa_layout"] == "rggb_4ch"
        assert manifest_data["sha256"] == good_sha

        # 1D. verify_models detects intact vs bitrot corruption (use birefnet-lite with recorded .sha256)
        mm.install_model(
            data_dir,
            "birefnet-lite",
            offline_mode=False,
            http_client=client,
            download_url_override="https://models.example.test/good/treenet.onnx",
        )
        # Remove rawnind (whose pinned catalog hash differs from synthetic test payload) before checking ok=True
        rm_res = mm.remove_model(data_dir, "rawnind-utnet2-bayer")
        assert rm_res["removed"] is True and rm_res["freed_bytes"] == len(good_payload)
        assert mm.get_model_path(data_dir, "rawnind-utnet2-bayer") is None

        verify_ok = mm.verify_models(data_dir)
        assert verify_ok["ok"] is True
        assert verify_ok["checked_count"] == 1
        assert verify_ok["valid_count"] == 1

        # Simulate on-disk corruption -> verify_models must fail!
        biref_path = mm.get_model_path(data_dir, "birefnet-lite")
        assert biref_path is not None
        biref_path.write_bytes(b"TAMPERED-BYTES")
        verify_bad = mm.verify_models(data_dir)
        assert verify_bad["ok"] is False
        assert verify_bad["corrupt_count"] == 1
        assert verify_bad["results"][0]["status"] == "checksum_mismatch"
    finally:
        client.close()

    # 1E. install_custom_model_file with manifest JSON
    custom_src = tmp_path / "my_custom_denoise.onnx"
    custom_bytes = b"CUSTOM-ONNX-WEIGHTS-123456"
    custom_src.write_bytes(custom_bytes)
    custom_manifest = tmp_path / "my_custom_denoise.json"
    custom_manifest.write_text(
        json.dumps(
            {
                "id": "studio-custom-bayer",
                "name": "Studio Custom Bayer",
                "sensor_type": "bayer",
                "tile_size": 256,
                "sha256": _sha256_bytes(custom_bytes),
            }
        ),
        encoding="utf-8",
    )
    custom_out = mm.install_custom_model_file(
        data_dir, custom_src, custom_manifest, category="denoise"
    )
    assert custom_out["id"] == "studio-custom-bayer"
    assert custom_out["is_custom"] is True
    assert custom_out["installed"] is True
    assert mm.get_model_path(data_dir, "studio-custom-bayer") is not None

    # Bad manifest sha256 on custom file must reject
    bad_manifest = tmp_path / "bad_manifest.json"
    bad_manifest.write_text(json.dumps({"sha256": "0" * 64}), encoding="utf-8")
    with pytest.raises(mm.ChecksumMismatchError):
        mm.install_custom_model_file(data_dir, custom_src, bad_manifest, category="denoise")

    # Remove custom model
    rm_custom = mm.remove_model(data_dir, "studio-custom-bayer")
    assert rm_custom["removed"] is True
    assert mm.get_model_path(data_dir, "studio-custom-bayer") is None


# ============================================================================
# 2. SD Card / Camera Shoot Importer Tests
# ============================================================================


def test_sd_importer_volumes_scan_dedup_atomic_copy_preset_horizon_and_denoise(
    tmp_path: Path,
) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "library"
    lib_root.mkdir(parents=True)
    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="Main", root_path=str(lib_root)))

    # Build a synthetic mount root containing one real SD card (DCIM/100MSDCF) and one empty mount
    mount_root = tmp_path / "run_media"
    sd_card = mount_root / "SONY_SD_256"
    cam_dir = sd_card / "DCIM" / "100MSDCF"
    empty_vol = mount_root / "EMPTY_USB"
    empty_vol.mkdir(parents=True)

    # Create:
    # 1. Already-imported JPEG (copied into library first so dedup flags it!)
    dup_src = _make_jpeg(cam_dir / "DSC00001.JPG", iso=200, exif_dt="2025:08:19 10:00:00")
    # 2. Tilted horizon JPEG (new)
    horizon_src = _make_tilted_horizon_image(cam_dir / "DSC00002.JPG", tilt_deg=3.5)
    # 3. High-ISO RAW + JPEG pair (ISO 6400 -> should queue raw_ai_denoise!)
    raw_hi_src = _make_tiff_raw(cam_dir / "DSC00003.ARW", iso=6400, exif_dt="2025:08:19 14:22:10")
    jpg_pair_src = _make_jpeg(cam_dir / "DSC00003.JPG", iso=6400, exif_dt="2025:08:19 14:22:10")
    # 4. Low-ISO RAW (ISO 100 -> should NOT queue raw_ai_denoise!)
    raw_lo_src = _make_tiff_raw(cam_dir / "DSC00004.ARW", iso=100, exif_dt="2025:08:20 09:15:00")

    # Set distinct historical mtime on horizon_src to verify shutil.copystat preservation
    fixed_mtime = 1724070000.0
    os.utime(horizon_src, (fixed_mtime, fixed_mtime))

    # Pre-import DSC00001.JPG into library so it already exists in SQLite assets
    existing_copy = lib_root / "Existing" / "DSC00001.JPG"
    existing_copy.parent.mkdir(parents=True)
    existing_copy.write_bytes(dup_src.read_bytes())
    reconcile_library(db, lib.id, enqueue_downstream=False)

    # Insert a House Style preset in edit_presets (from migration 0017)
    house_recipe = ParametricRecipe(exposure_ev=0.25, contrast=12.0, highlights=-18.0, shadows=14.0)
    with db.write_tx() as wconn:
        wconn.execute(
            """
            INSERT INTO edit_presets (slug, name, category, recipe_json, is_house_style)
            VALUES ('coastal-house', 'Coastal House Style', 'film', ?, 1)
            """,
            (house_recipe.model_dump_json(),),
        )

    # 2A. list_removable_volumes detects SONY_SD_256 and skips EMPTY_USB
    vols = list_removable_volumes(extra_roots=[mount_root])
    assert len(vols) == 1
    assert vols[0]["label"] == "SONY_SD_256"
    assert vols[0]["has_dcim"] is True
    assert vols[0]["camera_folders"] == ["100MSDCF"]
    assert vols[0]["media_count_estimate"] == 5
    assert vols[0]["total_bytes"] > 0

    # Lock SD card strictly read-only to guarantee O_RDONLY compliance!
    orig_hashes = {
        p: _sha256_bytes(p.read_bytes())
        for p in (dup_src, horizon_src, raw_hi_src, jpg_pair_src, raw_lo_src)
    }
    _chmod_tree(sd_card, writable=False)
    try:
        # 2B. scan_import_source groups by date, pairs RAW+JPEG, and detects duplicate before copy
        scan = scan_import_source(db, sd_card)
        assert scan["total_files"] == 5
        assert scan["duplicate_files"] == 1
        assert scan["new_files"] == 4
        assert scan["raw_jpeg_pair_count"] == 1
        assert scan["raw_jpeg_pairs"][0]["stem"] == "DSC00003"
        assert len(scan["date_groups"]) >= 2

        by_name = {f["filename"]: f for f in scan["files"]}
        assert by_name["DSC00001.JPG"]["already_imported"] is True
        assert by_name["DSC00002.JPG"]["already_imported"] is False
        assert by_name["DSC00003.ARW"]["iso"] == 6400
        assert by_name["DSC00004.ARW"]["iso"] == 100

        # 2C. Path traversal guard in folder templates
        with pytest.raises(ValueError, match="parent traversal|absolute"):
            expand_import_folder_template("../outside/{YYYY}", captured_dt=datetime(2025, 8, 19, tzinfo=UTC))
        with pytest.raises(ValueError, match="absolute"):
            expand_import_folder_template("/etc/evil/{YYYY}", captured_dt=datetime(2025, 8, 19, tzinfo=UTC))

        # 2D. Execute card import with House Style, Auto-Horizon, and High-ISO RAW AI Denoise
        res = execute_card_import(
            db,
            cfg,
            SdImportRequest(
                source_dir=str(sd_card),
                target_library_id=lib.id,
                skip_duplicates=True,
                folder_template="{YYYY}/{Month}/{YYYY}-{MM}-{DD}_{Shoot}",
                shoot_name="Big Sur / Coast..",  # slashes & '..' sanitized safely!
                apply_house_style=True,
                auto_horizon=True,
                enqueue_ai_denoise=True,
                min_denoise_iso=1600,
                enqueue_downstream=False,
            ),
        )
        assert res["imported_count"] == 4
        assert res["skipped_duplicate_count"] == 1
        assert res["failed_count"] == 0
        assert res["preset_applied_count"] == 4
        assert res["horizon_adjusted_count"] >= 1
        assert res["denoise_queued_count"] == 1  # Only ISO 6400 RAW, NOT ISO 100 RAW!

        # Verify copied horizon image preserved mtime and got both House Style + Auto-Horizon straighten_deg
        horizon_item = next(it for it in res["items"] if it["source_rel_path"].endswith("DSC00002.JPG"))
        dest_horizon = lib_root / horizon_item["dest_rel_path"]
        assert dest_horizon.is_file()
        assert ".." not in horizon_item["dest_rel_path"]
        assert int(dest_horizon.stat().st_mtime) == int(fixed_mtime)

        with db.read_conn() as rconn:
            h_stack = edits_q.get_active_edit_stack(rconn, horizon_item["asset_id"])
            assert h_stack is not None
            assert h_stack.recipe.contrast == pytest.approx(12.0)  # House Style preserved
            assert h_stack.recipe.straighten_deg == pytest.approx(-3.5, abs=0.8)  # Leveled CCW!

            # Verify raw_ai_denoise job was queued strictly for ISO 6400 RAW
            denoise_jobs = rconn.execute(
                "SELECT asset_id, lane, job_type, payload_json FROM jobs WHERE job_type = 'raw_ai_denoise'"
            ).fetchall()
            assert len(denoise_jobs) == 1
            raw_hi_item = next(it for it in res["items"] if it["source_rel_path"].endswith("DSC00003.ARW"))
            assert int(denoise_jobs[0]["asset_id"]) == raw_hi_item["asset_id"]

            # Verify live import_progress events were written to event_journal
            journal_rows = rconn.execute(
                "SELECT event_name, payload_json FROM event_journal WHERE event_name = 'import_progress' ORDER BY seq ASC"
            ).fetchall()
            phases = [json.loads(r["payload_json"])["phase"] for r in journal_rows]
            assert phases[0] == "started"
            assert "copying" in phases
            assert phases[-1] == "completed"
    finally:
        _chmod_tree(sd_card, writable=True)

    # Confirm every file on the SD card is byte-identical
    for path, expected in orig_hashes.items():
        assert _sha256_bytes(path.read_bytes()) == expected


# ============================================================================
# 3. Guided Matte Edge Refinement, Point-Select Masking & Pet Model Wiring
# ============================================================================


def test_guided_filter_matte_and_point_select_mask_and_model_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "mask_lib"
    lib_root.mkdir(parents=True)
    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="Masks", root_path=str(lib_root)))

    # 3A. Guided Filter sharpens a coarse blurry matte onto true image luminance edges
    guide = np.zeros((200, 200, 3), dtype=np.uint8)
    guide[:, 100:] = 235  # Crisp vertical luminance boundary at x = 100
    ideal = np.zeros((200, 200), dtype=np.float32)
    ideal[:, 100:] = 1.0
    # Soft coarse matte with halo spilling across the luminance boundary
    coarse = cv2.GaussianBlur(ideal, (0, 0), sigmaX=6.0)
    refined = masking_h.guided_filter_matte(guide, coarse, radius=20, eps=1e-4)

    coarse_jump = float(coarse[100, 100] - coarse[100, 99])
    refined_jump = float(refined[100, 100] - refined[100, 99])
    assert coarse_jump < 0.10
    assert refined_jump > 0.60  # >6x crisper jump directly on the luminance boundary!

    band = slice(95, 105)
    coarse_err = float(np.mean(np.abs(coarse[:, band] - ideal[:, band])))
    refined_err = float(np.mean(np.abs(refined[:, band] - ideal[:, band])))
    assert refined_err < coarse_err * 0.50  # Dramatic halo reduction hugging the luminance edge!

    # 3B. Interactive click-to-select (generate_point_mask) isolates clicked object cleanly
    _make_two_object_scene(lib_root / "two_objects.png")
    reconcile_library(db, lib.id, enqueue_downstream=False)
    with db.read_conn() as rconn:
        asset_id = int(rconn.execute("SELECT id FROM assets WHERE filename = 'two_objects.png'").fetchone()["id"])

    # Click positive on left crimson circle (x=0.25, y=0.50), negative on background (x=0.50, y=0.10)
    mask_out = masking_h.generate_point_mask(
        db,
        cfg,
        asset_id,
        points=[(0.25, 0.50, 1), (0.50, 0.10, 0)],
        mask_type="subject",
    )
    assert mask_out.asset_id == asset_id
    assert mask_out.mask_type == "subject"
    assert "guided" in mask_out.engine.lower()
    assert "cpu" in mask_out.engine.lower()

    with db.read_conn() as rconn:
        rel = masks_q.get_asset_mask_rel_path(rconn, asset_id, "subject")
    assert rel is not None
    with Image.open(cfg.cache_dir / "masks" / rel) as mim:
        matte = np.asarray(mim.convert("L"), dtype=np.float32) / 255.0
    mh, mw = matte.shape
    left_obj_mean = float(matte[mh // 2 - 15 : mh // 2 + 15, mw // 4 - 15 : mw // 4 + 15].mean())
    right_obj_mean = float(matte[mh // 2 - 15 : mh // 2 + 15, (3 * mw) // 4 - 15 : (3 * mw) // 4 + 15].mean())
    assert left_obj_mean > 0.75
    assert right_obj_mean < 0.20

    # Validation checks on bad point input
    with pytest.raises(ValueError, match="foreground"):
        masking_h.generate_point_mask(db, cfg, asset_id, points=[(0.5, 0.5, 0)])
    with pytest.raises(ValueError, match="normalized"):
        masking_h.generate_point_mask(db, cfg, asset_id, points=[(1.5, 0.5, 1)])

    # 3C. Verify models_manager wiring in pets.py (yolo11n-pet & megadescriptor-pet)
    pets_dir = cfg.data_dir / "models" / "pets"
    pets_dir.mkdir(parents=True, exist_ok=True)
    yolo_stub = pets_dir / "yolo11n_pet.onnx"
    yolo_stub.write_bytes(b"fake-yolo11n-bytes")
    mega_stub = pets_dir / "megadescriptor_pet.onnx"
    mega_stub.write_bytes(b"fake-megadescriptor-bytes")

    resolved_yolo = pets_h._find_optional_pet_onnx_model(pets_dir, data_dir=cfg.data_dir)
    assert resolved_yolo == yolo_stub.resolve()
    resolved_mega = pets_h._find_optional_megadescriptor_model(cfg.data_dir)
    assert resolved_mega == mega_stub.resolve()

    # Verify MegaDescriptor 768-d -> 512-d L2-normalized embedding helper via mocked ONNX session
    class _FakeMegaSession:
        class _In:
            name = "pixel_values"
            shape = [1, 3, 224, 224]

        def get_inputs(self) -> list[Any]:
            return [self._In()]

        def run(self, _outs: Any, feed: dict[str, Any]) -> list[np.ndarray]:
            assert feed["pixel_values"].shape == (1, 3, 224, 224)
            vec = np.arange(1, 769, dtype=np.float32)
            return [vec[None, :]]

    monkeypatch.setattr(pets_h, "_get_reid_session", lambda _p, cpu_threads=4: _FakeMegaSession())
    crop_pil = Image.new("RGB", (224, 224), color=(180, 140, 90))
    vec_f32, vec_bytes = pets_h._embed_pet_crop(crop_pil, cfg)
    assert vec_f32.shape == (512,)
    assert len(vec_bytes) == 512 * 4
    assert float(np.linalg.norm(vec_f32)) == pytest.approx(1.0, abs=1e-4)

    # Horizon detector sanity on tilted image
    with Image.open(_make_tilted_horizon_image(tmp_path / "h_test.jpg", tilt_deg=-4.0)) as him:
        hres = detect_horizon_from_rgb(np.asarray(him.convert("RGB"), dtype=np.uint8))
    assert hres.confidence >= 0.4
    assert hres.angle_deg == pytest.approx(4.0, abs=0.8)


# ============================================================================
# 4. Opt-In Local Stdio JSON-RPC 2.0 MCP Server Tests
# ============================================================================


def test_mcp_stdio_server_readonly_safe_mode_and_allow_edits(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "mcp_photos"
    p1 = _make_tilted_horizon_image(lib_root / "sunset_coast.jpg", tilt_deg=3.0)
    _make_jpeg(lib_root / "mountain_lake.jpg", iso=3200)
    orig_p1_bytes = p1.read_bytes()

    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="Catalog", root_path=str(lib_root)))
        wconn.execute(
            """
            INSERT INTO edit_presets (slug, name, category, recipe_json, is_house_style)
            VALUES ('warm-film', 'Warm Film', 'film', ?, 0)
            """,
            (ParametricRecipe(temp_shift=14.0, contrast=8.0).model_dump_json(),),
        )

    reconcile_library(db, lib.id, enqueue_downstream=False)
    with db.read_conn() as rconn:
        by_name = {
            str(r["filename"]): int(r["id"])
            for r in rconn.execute("SELECT id, filename FROM assets").fetchall()
        }
    a1 = by_name["sunset_coast.jpg"]
    a2 = by_name["mountain_lake.jpg"]

    # Lock original photo strictly read-only to prove MCP NEVER modifies originals
    os.chmod(p1, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    try:
        # 4A. Read-Only Safe Mode (default allow_edits=False) over stdio stream
        ro_requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "clientInfo": {"name": "test"}},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "catalog_status", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "search_photos", "arguments": {"query": "sunset", "mode": "keyword"}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "get_photo_info", "arguments": {"asset_id": a1}}},
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "get_photo_preview", "arguments": {"asset_id": a1, "max_edge": 320, "return_base64": True}}},
            {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "list_models", "arguments": {"category": "denoise"}}},
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "detect_horizon", "arguments": {"asset_id": a1}}},
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "apply_edit_recipe", "arguments": {"asset_id": a1, "recipe": {"exposure_ev": 0.4}}}},
            {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "create_collection", "arguments": {"name": "Blocked Album"}}},
            {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"name": "queue_ai_denoise", "arguments": {"asset_id": a2}}},
        ]
        in_buf = io.StringIO("\n".join(json.dumps(m) for m in ro_requests) + "\n")
        out_buf = io.StringIO()
        MirrormereMCPServer(db, cfg, allow_edits=False).serve_stdio(in_buf, out_buf)

        responses = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
        by_id = {r["id"]: r for r in responses}
        # Notification (no id) emitted zero extra responses
        assert len(responses) == 12

        assert by_id[1]["result"]["serverInfo"]["name"] == "mirrormere"
        assert "read-only" in by_id[1]["result"]["instructions"].lower()
        assert by_id[2]["result"] == {}
        tool_names = {t["name"] for t in by_id[3]["result"]["tools"]}
        assert {
            "catalog_status",
            "search_photos",
            "get_photo_info",
            "get_photo_preview",
            "list_collections",
            "create_collection",
            "list_models",
            "apply_edit_recipe",
            "apply_preset_batch",
            "queue_ai_denoise",
            "detect_horizon",
        }.issubset(tool_names)

        status_data = json.loads(by_id[4]["result"]["content"][0]["text"])
        assert status_data["total_assets"] == 2
        assert status_data["allow_edits"] is False

        search_data = json.loads(by_id[5]["result"]["content"][0]["text"])
        assert any(it["id"] == a1 for it in search_data["items"])

        info_data = json.loads(by_id[6]["result"]["content"][0]["text"])
        assert info_data["filename"] == "sunset_coast.jpg"

        preview_res = by_id[7]["result"]
        assert preview_res["isError"] is False
        preview_meta = json.loads(preview_res["content"][0]["text"])
        raw_webp = base64.b64decode(preview_meta["base64_webp"])
        assert raw_webp[:4] == b"RIFF" and raw_webp[8:12] == b"WEBP"
        assert preview_res["content"][1]["type"] == "image"
        assert preview_res["content"][1]["mimeType"] == "image/webp"

        models_data = json.loads(by_id[8]["result"]["content"][0]["text"])
        assert any(m["id"] == "rawnind-utnet2-bayer" for m in models_data["models"])

        horizon_data = json.loads(by_id[9]["result"]["content"][0]["text"])
        assert horizon_data["angle_deg"] == pytest.approx(-3.0, abs=0.8)

        # All mutating calls MUST be blocked in read-only mode
        for blocked_id in (10, 11, 12):
            assert by_id[blocked_id]["result"]["isError"] is True
            err_body = json.loads(by_id[blocked_id]["result"]["content"][0]["text"])
            assert err_body["error"] == "edit_mode_disabled"

        with db.read_conn() as rconn:
            assert edits_q.get_active_edit_stack(rconn, a1) is None
            assert rconn.execute("SELECT COUNT(*) FROM collections").fetchone()[0] == 0

        # 4B. --allow-edits Mode succeeds non-destructively!
        rw_requests = [
            {
                "jsonrpc": "2.0",
                "id": 20,
                "method": "tools/call",
                "params": {
                    "name": "apply_edit_recipe",
                    "arguments": {
                        "asset_id": a1,
                        "recipe": {"exposure_ev": 0.45, "shadows": 18.0},
                        "note": "MCP darkroom polish",
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 21,
                "method": "tools/call",
                "params": {
                    "name": "create_collection",
                    "arguments": {"name": "Coastal Favorites", "asset_ids": [a1, a2]},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 22,
                "method": "tools/call",
                "params": {
                    "name": "apply_preset_batch",
                    "arguments": {"asset_ids": [a2], "preset_slug": "warm-film"},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 23,
                "method": "tools/call",
                "params": {
                    "name": "queue_ai_denoise",
                    "arguments": {"asset_ids": [a1, a2], "model_id": "rawnind-utnet2-bayer"},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 24,
                "method": "tools/call",
                "params": {"name": "list_collections", "arguments": {}},
            },
        ]
        in_rw = io.StringIO("\n".join(json.dumps(m) for m in rw_requests) + "\n")
        out_rw = io.StringIO()
        MirrormereMCPServer(db, cfg, allow_edits=True).serve_stdio(in_rw, out_rw)
        rw_by_id = {
            r["id"]: r
            for r in (json.loads(line) for line in out_rw.getvalue().splitlines() if line.strip())
        }

        assert rw_by_id[20]["result"]["isError"] is False
        edit_out = json.loads(rw_by_id[20]["result"]["content"][0]["text"])
        assert edit_out["non_destructive"] is True
        assert edit_out["edit_stack"]["recipe"]["exposure_ev"] == pytest.approx(0.45)

        col_out = json.loads(rw_by_id[21]["result"]["content"][0]["text"])
        assert col_out["name"] == "Coastal Favorites"
        assert col_out["added_assets"] == 2

        batch_out = json.loads(rw_by_id[22]["result"]["content"][0]["text"])
        assert batch_out["applied_count"] == 1

        denoise_out = json.loads(rw_by_id[23]["result"]["content"][0]["text"])
        assert denoise_out["queued_count"] == 2

        cols_list = json.loads(rw_by_id[24]["result"]["content"][0]["text"])
        assert len(cols_list["collections"]) == 1

        # Verify originals untouched and non-destructive edit_stacks persisted
        assert p1.read_bytes() == orig_p1_bytes
        with db.read_conn() as rconn:
            st1 = edits_q.get_active_edit_stack(rconn, a1)
            st2 = edits_q.get_active_edit_stack(rconn, a2)
            assert st1 is not None and st1.recipe.exposure_ev == pytest.approx(0.45)
            assert st2 is not None and st2.recipe.temp_shift == pytest.approx(14.0)
    finally:
        os.chmod(p1, stat.S_IRUSR | stat.S_IWUSR)


# ============================================================================
# 5. Studio REST API Routes & CLI Integration Tests
# ============================================================================


def _build_studio_test_app(
    db: Database,
    cfg: BootstrapConfig,
    *,
    csrf_token: str = "test-csrf-token",
    model_http_client: httpx.Client | None = None,
    sd_volume_roots: list[Path] | None = None,
) -> FastAPI:
    """Mount studio.router BEFORE creative_ask.router (mirroring api/app.py merge order)."""
    app = FastAPI()
    app.state.db = db
    app.state.config = cfg
    app.state.csrf_token = csrf_token
    app.state.event_hub = EventHub()
    app.state.model_http_client = model_http_client
    app.state.sd_volume_roots = sd_volume_roots

    # Register studio.router before creative_ask.router so /masks/point-select beats /masks/{mask_type}
    app.include_router(studio.router)
    app.include_router(creative_ask.router)
    app.add_middleware(
        LocalhostSecurityMiddleware,
        csrf_token=csrf_token,
        allow_test_hosts=True,
        db=db,
        data_dir=cfg.data_dir,
        use_keyring=False,
    )
    return app


def test_studio_rest_endpoints_end_to_end(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "studio_lib"
    lib_root.mkdir(parents=True)
    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="Studio", root_path=str(lib_root)))

    # Seed one existing photo for point-select masking
    _make_two_object_scene(lib_root / "object_photo.png")
    reconcile_library(db, lib.id, enqueue_downstream=False)
    with db.read_conn() as rconn:
        asset_id = int(rconn.execute("SELECT id FROM assets").fetchone()["id"])

    # Seed synthetic SD card under mount root
    mount_root = tmp_path / "mounts"
    sd_card = mount_root / "CANON_SD"
    _make_jpeg(sd_card / "DCIM" / "100CANON" / "IMG_1001.JPG", iso=800)

    payload_bytes = b"FAKE-BIREFNET-ONNX-CONTENT" * 100
    mock_client = httpx.Client(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, content=payload_bytes))
    )

    csrf = "studio-csrf-12345"
    headers = {CSRF_HEADER: csrf}
    app = _build_studio_test_app(
        db,
        cfg,
        csrf_token=csrf,
        model_http_client=mock_client,
        sd_volume_roots=[mount_root],
    )

    try:
        with TestClient(app) as client:
            # 1. GET /api/models
            r_list = client.get("/api/models")
            assert r_list.status_code == 200
            body = r_list.json()
            assert body["offline_mode"] is False
            assert len(body["models"]) >= 10

            # 2. Offline mode blocks POST /api/models/{id}/install with 403
            with db.write_tx() as wconn:
                settings_q.patch_settings(wconn, {"offline_mode": "true"})
            r_off = client.post("/api/models/birefnet-lite/install", headers=headers)
            assert r_off.status_code == 403

            # 3. Disable offline mode -> install succeeds, verify passes, delete succeeds
            with db.write_tx() as wconn:
                settings_q.patch_settings(wconn, {"offline_mode": "false"})
            r_inst = client.post("/api/models/birefnet-lite/install", headers=headers)
            assert r_inst.status_code == 200
            assert r_inst.json()["installed"] is True

            r_ver = client.post("/api/models/verify", headers=headers)
            assert r_ver.status_code == 200
            assert r_ver.json()["ok"] is True
            assert r_ver.json()["checked_count"] == 1

            r_del = client.delete("/api/models/birefnet-lite", headers=headers)
            assert r_del.status_code == 200
            assert r_del.json()["removed"] is True

            # 4. SD Card volume listing, scan & execute
            r_vols = client.get("/api/import/volumes")
            assert r_vols.status_code == 200
            assert len(r_vols.json()["volumes"]) == 1
            assert r_vols.json()["volumes"][0]["label"] == "CANON_SD"

            r_scan = client.post(
                "/api/import/scan",
                headers=headers,
                json={"source_dir": str(sd_card)},
            )
            assert r_scan.status_code == 200
            assert r_scan.json()["new_files"] == 1

            r_exec = client.post(
                "/api/import/execute",
                headers=headers,
                json={
                    "source_dir": str(sd_card),
                    "target_library_id": lib.id,
                    "shoot_name": "Portrait Session",
                    "enqueue_downstream": False,
                },
            )
            assert r_exec.status_code == 200
            assert r_exec.json()["imported_count"] == 1

            # 5. POST /api/assets/{asset_id}/masks/point-select (must NOT collide with {mask_type}!)
            r_pt = client.post(
                f"/api/assets/{asset_id}/masks/point-select",
                headers=headers,
                json={
                    "points": [{"x": 0.25, "y": 0.50, "label": 1}],
                    "mask_type": "subject",
                },
            )
            assert r_pt.status_code == 200, r_pt.text
            assert r_pt.json()["asset_id"] == asset_id
            assert r_pt.json()["mask_type"] == "subject"
            assert "guided" in r_pt.json()["engine"]
    finally:
        mock_client.close()


def test_cli_models_import_card_denoise_and_mcp_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_dirs = {
        "MIRRORMERE_DATA_DIR": str(tmp_path / "data"),
        "MIRRORMERE_CACHE_DIR": str(tmp_path / "cache"),
        "MIRRORMERE_CONFIG_DIR": str(tmp_path / "config"),
    }
    for k, v in env_dirs.items():
        monkeypatch.setenv(k, v)

    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "cli_lib"
    lib_root.mkdir(parents=True)
    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="CLI Lib", root_path=str(lib_root)))

    sd_dir = tmp_path / "cli_sd"
    _make_jpeg(sd_dir / "DCIM" / "100NIKON" / "DSC_0101.JPG", iso=1600)
    db.close()

    runner = CliRunner()

    # 1. `mirrormere models list --json` & `mirrormere models verify --json`
    r_mlist = runner.invoke(cli_app, ["models", "list", "--json"])
    assert r_mlist.exit_code == 0, r_mlist.output
    m_payload = json.loads(r_mlist.output)
    assert any(m["id"] == "rawnind-utnet2-bayer" for m in m_payload["models"])

    r_mver = runner.invoke(cli_app, ["models", "verify", "--json"])
    assert r_mver.exit_code == 0, r_mver.output
    assert json.loads(r_mver.output)["ok"] is True

    # 2. `mirrormere import-card --dry-run` and real import
    r_dry = runner.invoke(
        cli_app,
        ["import-card", str(sd_dir), "--library-id", str(lib.id), "--dry-run", "--json"],
    )
    assert r_dry.exit_code == 0, r_dry.output
    assert json.loads(r_dry.output)["new_files"] == 1

    r_imp = runner.invoke(
        cli_app,
        ["import-card", str(sd_dir), "--library-id", str(lib.id), "--shoot", "Field", "--json"],
    )
    assert r_imp.exit_code == 0, r_imp.output
    imp_json = json.loads(r_imp.output)
    assert imp_json["imported_count"] == 1
    imported_aid = imp_json["imported_asset_ids"][0]

    # 3. `mirrormere denoise <asset_id> --queue --json` and standalone file denoise
    r_dn_q = runner.invoke(cli_app, ["denoise", str(imported_aid), "--queue", "--json"])
    assert r_dn_q.exit_code == 0, r_dn_q.output
    assert json.loads(r_dn_q.output)["status"] == "queued"

    noisy_file = _make_jpeg(tmp_path / "noisy_input.jpg", size=(160, 120))
    out_file = tmp_path / "denoised_out.png"
    r_dn_f = runner.invoke(
        cli_app,
        ["denoise", str(noisy_file), "--output", str(out_file), "--json"],
    )
    assert r_dn_f.exit_code == 0, r_dn_f.output
    assert out_file.is_file() and out_file.stat().st_size > 0

    # 4. Real subprocess `mirrormere mcp` over stdio (initialize + tools/list + read-only block)
    sub_env = os.environ.copy()
    sub_env.update(env_dirs)
    stdin_payload = (
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        + "\n"
        + json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "catalog_status", "arguments": {}},
            }
        )
        + "\n"
    )
    proc = subprocess.run(
        [sys.executable, "-m", "mirrormere.cli", "mcp"],
        input=stdin_payload,
        capture_output=True,
        text=True,
        env=sub_env,
        timeout=20.0,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}"
    lines = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
    assert len(lines) == 3
    assert lines[0]["result"]["serverInfo"]["name"] == "mirrormere"
    assert len(lines[1]["result"]["tools"]) == 11
    cat_stat = json.loads(lines[2]["result"]["content"][0]["text"])
    assert cat_stat["total_assets"] == 1
    assert cat_stat["allow_edits"] is False


def test_multi_denoise_model_discovery_signed_match_gain_and_portrait_flip(tmp_path: Path) -> None:
    """Verify coexisting denoise models, signed match_gain recovery, and LibRaw portrait flip."""
    from mirrormere.imaging.raw_denoise import (
        DenoiseModelSpec,
        crop_unpacked_bayer_rgb,
        discover_denoise_models,
        pack_bayer_rggb,
        run_tiled_onnx_denoise,
    )

    data_dir = tmp_path / "data"
    fake_bytes = b"ONNX-FAKE-WEIGHTS-0123456789" * 64
    fake_sha = _sha256_bytes(fake_bytes)

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=fake_bytes, headers={"content-length": str(len(fake_bytes))})

    client = httpx.Client(transport=httpx.MockTransport(_mock_handler))
    try:
        for mid in ("rawnind-utnet2-bayer", "okeinla-v1.2-bayer", "rawforge-treenet-heavy"):
            mm.install_model(
                data_dir,
                mid,
                offline_mode=False,
                http_client=client,
                expected_sha256=fake_sha,
                download_url_override=f"https://models.example.test/{mid}.onnx",
            )
    finally:
        client.close()

    discovered = {m.model_id: m for m in discover_denoise_models(data_dir)}
    assert {"builtin_bm3d", "rawnind-utnet2-bayer", "okeinla-v1.2-bayer", "rawforge-treenet-heavy"}.issubset(
        discovered.keys()
    )
    assert discovered["rawnind-utnet2-bayer"].input_layout == "rggb_4ch"
    assert discovered["rawnind-utnet2-bayer"].scale == 2
    assert discovered["rawnind-utnet2-bayer"].output_scale == "match_gain"
    assert discovered["okeinla-v1.2-bayer"].input_layout == "rggb_4ch"
    assert discovered["okeinla-v1.2-bayer"].output_scale == "match_gain"
    assert discovered["rawforge-treenet-heavy"].input_layout == "rgb_3ch"
    assert discovered["rawforge-treenet-heavy"].scale == 1
    assert discovered["rawforge-treenet-heavy"].output_scale == "none"
    assert discovered["rawforge-treenet-heavy"].input_colorspace == "lin_rec2020"

    # Signed match_gain must recover both Okeinla-style negative scale (-1400x) and RawNIND-style (+1e6x)
    x_bayer = np.full((1, 4, 64, 64), 0.25, dtype=np.float32)
    x_bayer[0, 0, :, :] = 0.40  # R
    x_bayer[0, 3, :, :] = 0.10  # B
    spec_mg = DenoiseModelSpec(
        model_id="okeinla-v1.2-bayer",
        name="Okeinla",
        input_layout="rggb_4ch",
        scale=2,
        tile_size=64,
        overlap=8,
        output_scale="match_gain",
    )
    for factor in (-1400.0, 980_000.0):
        def _factory(_s: DenoiseModelSpec, _d: str, f: float = factor):
            def _run(tile: np.ndarray) -> np.ndarray:
                r = np.repeat(np.repeat(tile[:, 0:1], 2, axis=2), 2, axis=3)
                g = np.repeat(np.repeat(0.5 * (tile[:, 1:2] + tile[:, 2:3]), 2, axis=2), 2, axis=3)
                b = np.repeat(np.repeat(tile[:, 3:4], 2, axis=2), 2, axis=3)
                return np.concatenate([r, g, b], axis=1) * np.float32(f)
            return _run, "cpu"

        out_rgb, _ = run_tiled_onnx_denoise(x_bayer, spec_mg, session_factory=_factory)
        assert out_rgb.shape == (128, 128, 3)
        assert abs(float(out_rgb[..., 0].mean()) - 0.40) < 1e-3
        assert abs(float(out_rgb[..., 1].mean()) - 0.25) < 1e-3
        assert abs(float(out_rgb[..., 2].mean()) - 0.10) < 1e-3

    # Portrait flip=6 (90 deg CW) must rotate landscape sensor (40x60) -> portrait (60x40)
    mosaic = np.full((40, 60), 2000.0, dtype=np.float32)
    pat = np.array([[0, 1], [3, 2]], dtype=np.int32)
    packed = pack_bayer_rggb(mosaic, pat, black_level=0.0, white_level=4095.0, flip=6)
    assert packed.clipped_mask.shape == (60, 40)
    dummy_rgb = np.zeros((40, 60, 3), dtype=np.float32)
    rotated = crop_unpacked_bayer_rgb(dummy_rgb, packed)
    assert rotated.shape == (60, 40, 3)


def test_app_import_sanity(tmp_path: Path) -> None:
    """Confirm create_app still boots cleanly with our changes (no unowned file edits)."""
    db, cfg = _make_env(tmp_path)
    app = create_app(config=cfg, db=db, enable_theme_watcher=False, pipeline_sse_interval_sec=0)
    assert app is not None
    db.close()
