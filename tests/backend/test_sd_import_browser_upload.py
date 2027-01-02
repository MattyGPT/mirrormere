"""Tests for browser-side SD card / local folder upload import, target_subfolder, and direct filing."""

from __future__ import annotations

import io
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import libraries as libs_q
from mirrormere.models import LibraryCreate, ParametricRecipe
from mirrormere.worker.handlers.sd_importer import (
    SdImportRequest,
    execute_card_import,
    resolve_import_destination_folder,
)


def _make_jpeg_bytes(
    *,
    bg: tuple[int, int, int] = (70, 120, 180),
    exif_dt: str = "2026:12:31 19:07:22",
    camera_make: str = "Sony",
    camera_model: str = "ILCE-7M4",
    iso: int = 800,
) -> bytes:
    img = Image.new("RGB", (120, 90), color=bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 100, 70], fill=(240, 200, 90))
    exif = Image.Exif()
    exif[0x010F] = camera_make
    exif[0x0110] = camera_model
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x9003] = exif_dt
    exif_ifd[0x8827] = iso
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92, exif=exif.tobytes())
    return buf.getvalue()


def _make_raw_tiff_bytes(
    *,
    exif_dt: str = "2026:12:31 19:08:00",
    iso: int = 6400,
) -> bytes:
    img = Image.new("RGB", (64, 48), color=(90, 95, 100))
    exif = Image.Exif()
    exif[0x010F] = "Sony"
    exif[0x0110] = "ILCE-7M4"
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x9003] = exif_dt
    exif_ifd[0x8827] = iso
    buf = io.BytesIO()
    img.save(buf, format="TIFF", exif=exif.tobytes())
    return buf.getvalue()


def _make_app_and_lib(tmp_path: Path) -> tuple[TestClient, str, Database, int, Path]:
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

    lib_root = tmp_path / "photos_main"
    lib_root.mkdir(parents=True, exist_ok=True)
    db: Database = app.state.db
    with db.write_tx() as conn:
        lib = libs_q.create_library(
            conn,
            LibraryCreate(name="Photos", root_path=str(lib_root), role="main"),
        )
    return client, csrf, db, int(lib.id), lib_root


def test_resolve_import_destination_folder_subfolder_and_direct() -> None:
    dt = datetime(2026, 12, 31, 19, 7, 22, tzinfo=UTC)

    # Combined target_subfolder + template
    assert (
        resolve_import_destination_folder(
            "Family/Holidays",
            "{YYYY}/{YYYY}-{MM}-{DD} {Shoot}",
            captured_dt=dt,
            shoot_name="New Year's Eve",
        )
        == "Family/Holidays/2026/2026-12-31 New Year_s Eve"
    )

    # Direct into subfolder (empty folder_template)
    assert (
        resolve_import_destination_folder(
            "Trips/Utah",
            "",
            captured_dt=dt,
            shoot_name="Ignored",
        )
        == "Trips/Utah"
    )

    # Both empty -> library root
    assert resolve_import_destination_folder("", "", captured_dt=dt) == ""

    # Traversal rejected
    with pytest.raises(ValueError):
        resolve_import_destination_folder("../escape", "", captured_dt=dt)


def test_server_execute_card_import_direct_into_target_subfolder(tmp_path: Path) -> None:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate()

    lib_root = tmp_path / "photos_main"
    lib_root.mkdir()
    with db.write_tx() as conn:
        lib = libs_q.create_library(
            conn,
            LibraryCreate(name="Photos", root_path=str(lib_root), role="main"),
        )

    card_dir = tmp_path / "sd_card" / "DCIM"
    card_dir.mkdir(parents=True)
    (card_dir / "DSC0001.JPG").write_bytes(_make_jpeg_bytes())

    res = execute_card_import(
        db,
        cfg,
        SdImportRequest(
            source_dir=str(card_dir),
            target_library_id=int(lib.id),
            target_subfolder="Shoots/Studio",
            folder_template="",
            enqueue_downstream=False,
        ),
    )
    assert res["imported_count"] == 1
    assert (lib_root / "Shoots" / "Studio" / "DSC0001.JPG").is_file()
    assert res["items"][0]["target_rel_path"] == "Shoots/Studio/DSC0001.JPG"
    assert res["items"][0]["target_folder"] == "Shoots/Studio"


def test_browser_sd_import_upload_dedup_and_finalize_flow(tmp_path: Path) -> None:
    client, csrf, db, lib_id, lib_root = _make_app_and_lib(tmp_path)
    headers = {CSRF_HEADER: csrf}

    # Create a House Style preset so finalize-local can apply it
    house_recipe = ParametricRecipe(exposure_ev=0.35, contrast=12.0)
    with db.write_tx() as conn:
        conn.execute(
            """
            INSERT INTO edit_presets (slug, name, category, recipe_json, is_house_style)
            VALUES ('house-warm', 'House Warm', 'House', ?, 1)
            """,
            (house_recipe.model_dump_json(),),
        )

    jpg_bytes = _make_jpeg_bytes(exif_dt="2026:12:31 19:07:22", iso=400)
    raw_bytes = _make_raw_tiff_bytes(exif_dt="2026:12:31 19:08:00", iso=6400)

    # 1. Pre-upload duplicate check: nothing exists yet
    chk1 = client.post(
        "/api/import/check-local-duplicates",
        headers=headers,
        json={
            "items": [
                {
                    "rel_path": "DCIM/DSC0010.JPG",
                    "filename": "DSC0010.JPG",
                    "file_size": len(jpg_bytes),
                },
                {
                    "rel_path": "DCIM/DSC0010.ARW",
                    "filename": "DSC0010.ARW",
                    "file_size": len(raw_bytes),
                },
            ]
        },
    )
    assert chk1.status_code == 200
    assert chk1.json()["duplicates"] == {}

    # 2. Upload JPEG directly into target_subfolder + template
    bin_headers = {**headers, "Content-Type": "application/octet-stream"}
    up_jpg = client.post(
        "/api/import/upload-file",
        headers=bin_headers,
        content=jpg_bytes,
        params={
            "filename": "DSC0010.JPG",
            "target_library_id": str(lib_id),
            "target_subfolder": "Camera Roll",
            "folder_template": "{YYYY}/{YYYY}-{MM}-{DD} {Shoot}",
            "shoot_name": "NYE Party",
            "normalize_filenames": "false",
            "last_modified_ms": "1798744042000",
            "skip_duplicates": "true",
            "enqueue_downstream": "false",
        },
    )
    assert up_jpg.status_code == 200, up_jpg.text
    jpg_data = up_jpg.json()
    assert jpg_data["status"] == "imported"
    assert jpg_data["asset_id"] is not None
    assert jpg_data["target_rel_path"] == "Camera Roll/2026/2026-12-31 NYE Party/DSC0010.JPG"
    assert (lib_root / jpg_data["target_rel_path"]).is_file()

    # 3. Upload high-ISO RAW into same folder
    up_raw = client.post(
        "/api/import/upload-file",
        headers=bin_headers,
        content=raw_bytes,
        params={
            "filename": "DSC0010.ARW",
            "target_library_id": str(lib_id),
            "target_subfolder": "Camera Roll",
            "folder_template": "{YYYY}/{YYYY}-{MM}-{DD} {Shoot}",
            "shoot_name": "NYE Party",
            "skip_duplicates": "true",
            "enqueue_downstream": "false",
        },
    )
    assert up_raw.status_code == 200, up_raw.text
    raw_data = up_raw.json()
    assert raw_data["status"] == "imported"
    assert raw_data["is_raw"] is True
    assert raw_data["iso"] == 6400

    # 4. Pre-upload duplicate check now flags both files
    chk2 = client.post(
        "/api/import/check-local-duplicates",
        headers=headers,
        json={
            "items": [
                {
                    "rel_path": "DCIM/DSC0010.JPG",
                    "filename": "DSC0010.JPG",
                    "file_size": len(jpg_bytes),
                },
                {
                    "rel_path": "DCIM/DSC0099.JPG",
                    "filename": "DSC0099.JPG",
                    "file_size": 12345,
                },
            ]
        },
    )
    assert chk2.status_code == 200
    dups = chk2.json()["duplicates"]
    assert "DCIM/DSC0010.JPG" in dups
    assert dups["DCIM/DSC0010.JPG"]["existing_asset_id"] == jpg_data["asset_id"]
    assert "DCIM/DSC0099.JPG" not in dups

    # 5. Re-uploading identical JPEG with skip_duplicates=true skips without creating a second file
    up_dup = client.post(
        "/api/import/upload-file",
        headers=bin_headers,
        content=jpg_bytes,
        params={
            "filename": "DSC0010.JPG",
            "target_library_id": str(lib_id),
            "target_subfolder": "Camera Roll",
            "folder_template": "",
            "skip_duplicates": "true",
            "enqueue_downstream": "false",
        },
    )
    assert up_dup.status_code == 200
    assert up_dup.json()["status"] == "skipped_duplicate"
    assert up_dup.json()["asset_id"] == jpg_data["asset_id"]

    # 6. Traversal in target_subfolder is rejected
    bad_up = client.post(
        "/api/import/upload-file",
        headers=bin_headers,
        content=_make_jpeg_bytes(bg=(10, 20, 30)),
        params={
            "filename": "DSC0011.JPG",
            "target_library_id": str(lib_id),
            "target_subfolder": "../../etc",
            "folder_template": "",
            "skip_duplicates": "false",
            "enqueue_downstream": "false",
        },
    )
    assert bad_up.status_code == 400

    # 7. Finalize applies House Style preset + queues RAW AI Denoise for ISO >= 1600
    fin = client.post(
        "/api/import/finalize-local",
        headers=headers,
        json={
            "asset_ids": [jpg_data["asset_id"], raw_data["asset_id"]],
            "apply_house_style": True,
            "auto_horizon": False,
            "enqueue_ai_denoise": True,
            "min_denoise_iso": 1600,
        },
    )
    assert fin.status_code == 200, fin.text
    fin_data = fin.json()
    assert fin_data["processed_count"] == 2
    assert fin_data["preset_applied_count"] == 2
    assert fin_data["denoise_queued_count"] == 1

    # Verify edit stack via API and raw_ai_denoise job in DB
    edits_resp = client.get(f"/api/assets/{jpg_data['asset_id']}/edits")
    assert edits_resp.status_code == 200
    assert edits_resp.json()["active_stack"]["recipe"]["exposure_ev"] == pytest.approx(0.35)
    with db.read_conn() as rconn:
        jobs = rconn.execute(
            "SELECT asset_id, job_type FROM jobs WHERE job_type = 'raw_ai_denoise'"
        ).fetchall()
        assert len(jobs) == 1
        assert int(jobs[0]["asset_id"]) == int(raw_data["asset_id"])
