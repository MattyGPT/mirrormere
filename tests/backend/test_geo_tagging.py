"""Comprehensive tests for GPS Tagging, ExifTool writer, Multi-Signal AI Recommender & Cloud Geolocation."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from mirrormere.api.events import EventHub
from mirrormere.api.routes import geo as geo_route
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import map_ocr as map_ocr_q
from mirrormere.worker.handlers.cloud_gemini import CloudJsonResponse


def _setup_env(tmp_path: Path) -> tuple[BootstrapConfig, Database]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)
    return cfg, db


def _make_client(
    cfg: BootstrapConfig,
    db: Database,
    *,
    exif_writer_fn=None,
    cloud_transport=None,
) -> TestClient:
    app = FastAPI()
    app.state.config = cfg
    app.state.db = db
    app.state.event_hub = EventHub()
    app.state.use_keyring = False
    if exif_writer_fn is not None:
        app.state.geo_exif_writer_fn = exif_writer_fn
    if cloud_transport is not None:
        app.state.cloud_transport = cloud_transport
    app.include_router(geo_route.router)
    return TestClient(app)


def _insert_library(db: Database, root_path: Path) -> int:
    root_path.mkdir(parents=True, exist_ok=True)
    with db.write_tx() as conn:
        row = conn.execute(
            "INSERT INTO libraries (name, root_path, role, is_inbox) VALUES ('Photos', ?, 'main', 0) RETURNING id",
            (str(root_path.resolve()),),
        ).fetchone()
        return int(row["id"])


def _create_real_jpeg(path: Path) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (128, 96), color=(40, 120, 200))
    img.save(path, format="JPEG", quality=90)
    return path.read_bytes()


def _insert_asset(
    db: Database,
    lib_id: int,
    root: Path,
    rel_path: str,
    *,
    captured_at_utc: str = "2026-12-20T18:00:00Z",
    camera_make: str | None = None,
    camera_model: str | None = None,
    gps_lat: float | None = None,
    gps_lon: float | None = None,
    display_path: str | None = None,
    real_jpeg: bool = True,
) -> tuple[int, Path]:
    full_path = root / rel_path
    if real_jpeg:
        payload = _create_real_jpeg(full_path)
    else:
        full_path.parent.mkdir(parents=True, exist_ok=True)
        payload = b"dummy-raw-bytes"
        full_path.write_bytes(payload)
    st = full_path.stat()
    sha256 = hashlib.sha256(payload).hexdigest()
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1) if "." in filename else (filename, "")
    year = int(captured_at_utc[:4])
    month = int(captured_at_utc[5:7])
    day = int(captured_at_utc[8:10])

    with db.write_tx() as conn:
        row = conn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns,
                width, height, aspect_ratio, sha256,
                captured_at_utc, captured_year, captured_month, captured_day
            )
            VALUES (
                ?, ?, ?, ?, ?, ?,
                'photo', 'image/jpeg', ?, ?,
                128, 96, 1.333, ?,
                ?, ?, ?, ?
            )
            RETURNING id
            """,
            (
                lib_id,
                rel_path,
                dir_path,
                filename,
                stem,
                ext.lower(),
                st.st_size,
                st.st_mtime_ns,
                sha256,
                captured_at_utc,
                year,
                month,
                day,
            ),
        ).fetchone()
        aid = int(row["id"])
        conn.execute(
            """
            INSERT INTO asset_metadata (
                asset_id, camera_make, camera_model, gps_lat, gps_lon, raw_exif_json, extractor_version
            )
            VALUES (?, ?, ?, ?, ?, '{}', 'test')
            """,
            (aid, camera_make, camera_model, gps_lat, gps_lon),
        )
        if gps_lat is not None and gps_lon is not None:
            map_ocr_q.upsert_asset_gps_rtree(conn, aid, gps_lat, gps_lon)
            conn.execute(
                """
                INSERT INTO asset_locations (
                    asset_id, country_code, country_name, admin1_name, city_name,
                    display_path, resolved_lat, resolved_lon, source, confidence, is_user_locked
                )
                VALUES (?, 'US', 'United States', 'Pennsylvania', 'Pittsburgh', ?, ?, ?, 'exif_gps', 1.0, 0)
                """,
                (aid, display_path or "United States > Pennsylvania > Pittsburgh", gps_lat, gps_lon),
            )
        assets_q.sync_asset_search_doc(conn, aid)
    return aid, full_path


@pytest.mark.skipif(shutil.which("exiftool") is None, reason="exiftool required")
def test_tag_writes_real_exif_preserves_mtime_and_syncs_catalog(tmp_path: Path) -> None:
    cfg, db = _setup_env(tmp_path)
    lib_root = tmp_path / "photos"
    lib_id = _insert_library(db, lib_root)
    aid, jpg_path = _insert_asset(
        db,
        lib_id,
        lib_root,
        "2026/sony_shot.jpg",
        camera_make="Sony",
        camera_model="ILCE-7M4",
    )
    orig_mtime = jpg_path.stat().st_mtime_ns
    client = _make_client(cfg, db)

    resp = client.post(
        "/api/geo/tag",
        json={
            "asset_ids": [aid],
            "lat": 40.44062,
            "lon": -79.99589,
            "place_name": "Epiphany Church",
            "write_exif": True,
            "raw_mode": "sidecar_xmp",
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["tagged_count"] == 1
    assert body["exif_written_count"] == 1
    assert body["failed_count"] == 0
    assert "Epiphany Church" in body["display_path"]

    # Verify real GPS EXIF was written to the JPEG on disk!
    probe = subprocess.run(
        ["exiftool", "-n", "-s3", "-GPSLatitude", "-GPSLongitude", str(jpg_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    lines = [ln.strip() for ln in probe.stdout.strip().splitlines() if ln.strip()]
    assert len(lines) == 2
    assert abs(float(lines[0]) - 40.44062) < 0.0005
    assert abs(float(lines[1]) - (-79.99589)) < 0.0005

    # Verify file mtime preserved and catalog sha256/rtree/location updated
    new_stat = jpg_path.stat()
    assert abs(new_stat.st_mtime_ns - orig_mtime) < 2_000_000_000
    with db.read_conn() as conn:
        arow = conn.execute("SELECT file_size, sha256 FROM assets WHERE id = ?", (aid,)).fetchone()
        assert int(arow["file_size"]) == new_stat.st_size
        assert arow["sha256"] == hashlib.sha256(jpg_path.read_bytes()).hexdigest()
        rtree = conn.execute("SELECT min_lat, min_lon FROM rtree_asset_gps WHERE asset_id = ?", (aid,)).fetchone()
        assert abs(float(rtree["min_lat"]) - 40.44062) < 0.0001
        loc = conn.execute("SELECT source, is_user_locked, display_path FROM asset_locations WHERE asset_id = ?", (aid,)).fetchone()
        assert loc["source"] == "user_override"
        assert int(loc["is_user_locked"]) == 1

    # Recent locations recorded
    rec = client.get("/api/geo/recent")
    assert rec.status_code == 200
    assert len(rec.json()["items"]) == 1

    # Clear GPS removes both EXIF and catalog
    clr = client.post("/api/geo/clear", json={"asset_ids": [aid], "write_exif": True})
    assert clr.status_code == 200
    assert clr.json()["cleared_count"] == 1
    with db.read_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM rtree_asset_gps WHERE asset_id = ?", (aid,)).fetchone()[0] == 0


def test_raw_mode_toggle_passes_through_to_exif_writer(tmp_path: Path) -> None:
    cfg, db = _setup_env(tmp_path)
    lib_root = tmp_path / "photos"
    lib_id = _insert_library(db, lib_root)
    aid, raw_path = _insert_asset(
        db,
        lib_id,
        lib_root,
        "2026/DSC0001.ARW",
        camera_make="Sony",
        camera_model="ILCE-7M4",
        real_jpeg=False,
    )
    calls: list[dict[str, Any]] = []

    def fake_writer(source_path: Path, **kwargs: Any) -> dict[str, Any]:
        calls.append({"path": source_path, **kwargs})
        use_sidecar = kwargs.get("raw_mode") == "sidecar_xmp"
        return {
            "target_path": str(source_path.with_suffix(".xmp") if use_sidecar else source_path),
            "wrote_sidecar": use_sidecar,
            "modified_in_place": not use_sidecar,
            "file_size": raw_path.stat().st_size,
            "mtime_ns": raw_path.stat().st_mtime_ns,
            "sha256": hashlib.sha256(raw_path.read_bytes()).hexdigest(),
        }

    client = _make_client(cfg, db, exif_writer_fn=fake_writer)

    r1 = client.post(
        "/api/geo/tag",
        json={"asset_ids": [aid], "lat": 40.44, "lon": -79.99, "raw_mode": "sidecar_xmp"},
    )
    assert r1.status_code == 200
    assert r1.json()["sidecar_written_count"] == 1
    assert calls[-1]["raw_mode"] == "sidecar_xmp"

    r2 = client.post(
        "/api/geo/tag",
        json={"asset_ids": [aid], "lat": 40.44, "lon": -79.99, "raw_mode": "in_place"},
    )
    assert r2.status_code == 200
    assert r2.json()["sidecar_written_count"] == 0
    assert calls[-1]["raw_mode"] == "in_place"


def test_temporal_phone_sync_and_clock_offset_and_untagged_groups(tmp_path: Path) -> None:
    cfg, db = _setup_env(tmp_path)
    lib_root = tmp_path / "photos"
    lib_id = _insert_library(db, lib_root)

    # Phone photo with GPS taken at 18:00 and 18:10
    _insert_asset(
        db,
        lib_id,
        lib_root,
        "2026/Park/phone_1.jpg",
        captured_at_utc="2026-12-20T18:00:00Z",
        camera_make="OPPO",
        camera_model="Find X9 Ultra",
        gps_lat=40.4400,
        gps_lon=-79.9900,
        display_path="United States > Pennsylvania > Pittsburgh > PNC Park",
    )
    _insert_asset(
        db,
        lib_id,
        lib_root,
        "2026/Park/phone_2.jpg",
        captured_at_utc="2026-12-20T18:10:00Z",
        camera_make="OPPO",
        camera_model="Find X9 Ultra",
        gps_lat=40.4420,
        gps_lon=-79.9920,
        display_path="United States > Pennsylvania > Pittsburgh > PNC Park",
    )
    # Sony photo WITHOUT GPS taken right in between at 18:05
    sony_id, _ = _insert_asset(
        db,
        lib_id,
        lib_root,
        "2026/Park/sony_1.jpg",
        captured_at_utc="2026-12-20T18:05:00Z",
        camera_make="Sony",
        camera_model="ILCE-7M4",
    )
    # Second Sony photo with 1-hour DST clock error (captured 17:05, needs +60m offset)
    sony_dst_id, _ = _insert_asset(
        db,
        lib_id,
        lib_root,
        "2026/OtherFolder/sony_dst.jpg",
        captured_at_utc="2026-12-20T17:05:00Z",
        camera_make="Sony",
        camera_model="ILCE-7M4",
    )

    client = _make_client(cfg, db)

    # 1. Interpolated temporal match + folder sibling boost
    rec_resp = client.post(
        "/api/geo/recommendations",
        json={"asset_ids": [sony_id], "window_hours": 2.0, "include_visual": False},
    )
    assert rec_resp.status_code == 200
    recs = rec_resp.json()["recommendations"]
    assert len(recs) >= 1
    top = recs[0]
    assert "temporal_sync" in top["signals"]
    assert abs(top["lat"] - 40.4410) < 0.002
    assert abs(top["lon"] - (-79.9910)) < 0.002
    assert top["confidence"] >= 0.94

    # 2. Clock offset (+60m) rescues DST-skewed camera shot
    dst_resp = client.post(
        "/api/geo/recommendations",
        json={
            "asset_ids": [sony_dst_id],
            "window_hours": 0.5,
            "clock_offset_minutes": 60,
            "include_visual": False,
        },
    )
    assert dst_resp.status_code == 200
    dst_recs = dst_resp.json()["recommendations"]
    assert len(dst_recs) == 1
    assert "temporal_sync" in dst_recs[0]["signals"]

    # 3. Untagged Groups Studio lists Sony groups with pre-attached recommendations
    ug = client.get("/api/geo/untagged-groups", params={"camera": "ILCE-7M4"})
    assert ug.status_code == 200
    ug_body = ug.json()
    assert ug_body["total_untagged_assets"] == 2
    assert any(c["camera"] == "ILCE-7M4" and c["count"] == 2 for c in ug_body["cameras"])
    park_group = next(g for g in ug_body["groups"] if g["folder_name"] == "Park")
    assert park_group["top_recommendation"] is not None
    assert park_group["top_recommendation"]["confidence"] >= 0.94


def test_cloud_geo_estimate_and_recommend_with_mock_transport(tmp_path: Path) -> None:
    cfg, db = _setup_env(tmp_path)
    lib_root = tmp_path / "photos"
    lib_id = _insert_library(db, lib_root)
    aid, _ = _insert_asset(db, lib_id, lib_root, "2026/Paris/eiffel.jpg")

    class _MockTransport:
        def generate_json(self, **kwargs: Any) -> CloudJsonResponse:
            return CloudJsonResponse(
                data={
                    "found": True,
                    "place_name": "Eiffel Tower",
                    "city": "Paris",
                    "region": "Ile-de-France",
                    "country": "France",
                    "lat": 48.85837,
                    "lon": 2.29448,
                    "confidence": 0.96,
                    "reasoning": "Distinctive wrought-iron lattice tower in Paris.",
                    "clues": ["Eiffel Tower silhouette", "Folder name 'Paris'"],
                },
                input_tokens=1200,
                output_tokens=120,
            )

    client = _make_client(cfg, db, cloud_transport=_MockTransport())

    # Estimate works without confirm
    est = client.post("/api/geo/cloud-estimate", json={"asset_ids": [aid]})
    assert est.status_code == 200
    assert est.json()["image_count"] == 1
    assert "EXIF/GPS metadata stripped" in est.json()["privacy_note"]

    # Recommend requires confirm=true
    blocked = client.post("/api/geo/cloud-recommend", json={"asset_ids": [aid], "confirm": False})
    assert blocked.status_code == 400

    # Confirmed recommend returns structured pin + reasoning
    ok = client.post("/api/geo/cloud-recommend", json={"asset_ids": [aid], "confirm": True})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["found"] is True
    assert body["recommendation"]["place_name"] == "Eiffel Tower"
    assert abs(body["recommendation"]["lat"] - 48.85837) < 0.001


def test_search_direct_coordinates_offline(tmp_path: Path) -> None:
    cfg, db = _setup_env(tmp_path)
    client = _make_client(cfg, db)
    resp = client.get("/api/geo/search", params={"q": "40.4406, -79.9959", "online": "false"})
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) == 1
    assert abs(items[0]["lat"] - 40.4406) < 0.001
    assert abs(items[0]["lon"] - (-79.9959)) < 0.001


def test_folder_year_guard_blocks_cross_year_phone_sync_and_date_editor_fixes_exif(
    tmp_path: Path,
) -> None:
    cfg, db = _setup_env(tmp_path)
    lib_root = tmp_path / "photos"
    lib_id = _insert_library(db, lib_root)

    # Real 2026 Sony shoot with GPS
    _insert_asset(
        db,
        lib_id,
        lib_root,
        "2026/2026-12-06/sony.jpg",
        captured_at_utc="2026-12-06T18:00:00Z",
        camera_make="Sony",
        camera_model="ILCE-7CR",
        gps_lat=40.6082,
        gps_lon=-80.1065,
        display_path="United States > Pennsylvania > Franklin Park > Saints John and Paul",
    )
    # Real 2022 sibling in the 2022 folder
    _insert_asset(
        db,
        lib_id,
        lib_root,
        "2022/Garland Shoot/sibling_ok.jpg",
        captured_at_utc="2022-05-23T18:25:00Z",
    )
    # Stripped-EXIF 2022 photo whose FileModifyDate fell back to 2026-12-06
    bad_id, bad_path = _insert_asset(
        db,
        lib_id,
        lib_root,
        "2022/Garland Shoot/stripped.jpg",
        captured_at_utc="2026-12-06T18:05:00Z",
    )

    client = _make_client(cfg, db)

    # 1. Phone Sync must NOT match 2026 Sony shot because folder says 2022/
    rec = client.post(
        "/api/geo/recommendations",
        json={"asset_ids": [bad_id], "window_hours": 6.0, "include_visual": False},
    )
    assert rec.status_code == 200
    assert all("temporal_sync" not in r["signals"] for r in rec.json()["recommendations"])

    # 2. Date suggestions recommend the 2022-05-23 folder sibling date
    sug = client.post("/api/geo/date-suggestions", json={"asset_ids": [bad_id]})
    assert sug.status_code == 200
    sug_body = sug.json()
    assert sug_body["folder_year"] == 2022
    assert any(s["captured_at"].startswith("2022-05-23") for s in sug_body["suggestions"])

    # 3. Updating capture date writes real EXIF DateTimeOriginal + updates DB + file mtime
    upd = client.post(
        "/api/geo/date",
        json={
            "asset_ids": [bad_id],
            "captured_at": "2022-05-23T18:25:00Z",
            "write_exif": True,
            "sync_file_mtime": True,
        },
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["updated_count"] == 1
    assert upd.json()["exif_written_count"] == 1
    with db.read_conn() as conn:
        row = conn.execute(
            "SELECT captured_at_utc, captured_year, captured_month, captured_day FROM assets WHERE id = ?",
            (bad_id,),
        ).fetchone()
        assert row["captured_year"] == 2022
        assert row["captured_month"] == 5
        assert row["captured_day"] == 23

    exiftool_bin = shutil.which("exiftool") or "/usr/bin/vendor_perl/exiftool"
    if Path(exiftool_bin).is_file():
        probe = subprocess.run(
            [exiftool_bin, "-s3", "-DateTimeOriginal", str(bad_path)],
            capture_output=True,
            text=True,
            check=True,
        )
        assert probe.stdout.strip().startswith("2022:05:23")


def test_saved_place_home_relabels_existing_nearby_photos_and_keeps_far_photos(
    tmp_path: Path,
) -> None:
    cfg, db = _setup_env(tmp_path)
    lib_root = tmp_path / "photos"
    lib_id = _insert_library(db, lib_root)

    near_id, _ = _insert_asset(
        db,
        lib_id,
        lib_root,
        "2026/home_1.jpg",
        gps_lat=40.50010,
        gps_lon=-79.80010,
        display_path="United States > Pennsylvania > Exampletown > Nearby Church",
    )
    far_id, _ = _insert_asset(
        db,
        lib_id,
        lib_root,
        "2026/downtown.jpg",
        gps_lat=40.44062,
        gps_lon=-79.99589,
        display_path="United States > Pennsylvania > Pittsburgh > Downtown",
    )

    client = _make_client(cfg, db)
    resp = client.post(
        "/api/geo/saved-places",
        json={
            "id": "home",
            "name": "Home",
            "lat": 40.50010,
            "lon": -79.80010,
            "radius_m": 250,
            "is_home": True,
            "apply_to_existing": True,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["relabeled_count"] == 1
    assert body["place"]["is_home"] is True

    with db.read_conn() as conn:
        near_loc = conn.execute(
            "SELECT neighborhood_or_landmark, display_path FROM asset_locations WHERE asset_id = ?",
            (near_id,),
        ).fetchone()
        far_loc = conn.execute(
            "SELECT display_path FROM asset_locations WHERE asset_id = ?",
            (far_id,),
        ).fetchone()
        assert near_loc["neighborhood_or_landmark"] == "Home"
        assert "Home" in near_loc["display_path"]
        assert "Nearby Church" not in near_loc["display_path"]
        assert "Downtown" in far_loc["display_path"]

    listed = client.get("/api/geo/saved-places")
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1
    assert listed.json()["items"][0]["name"] == "Home"


def test_background_batched_exif_write_returns_fast_and_writes_files(tmp_path: Path) -> None:
    import time

    cfg, db = _setup_env(tmp_path)
    lib_root = tmp_path / "photos"
    lib_id = _insert_library(db, lib_root)

    id1, p1 = _insert_asset(db, lib_id, lib_root, "2026/Batch/img1.jpg", camera_model="ILCE-7CR")
    id2, p2 = _insert_asset(db, lib_id, lib_root, "2026/Batch/img2.jpg", camera_model="ILCE-7CR")

    client = _make_client(cfg, db)
    resp = client.post(
        "/api/geo/tag",
        json={
            "asset_ids": [id1, id2],
            "lat": 40.4406,
            "lon": -79.9959,
            "place_name": "Downtown",
            "write_exif": True,
            "background": True,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["tagged_count"] == 2
    assert body["exif_queued_count"] == 2

    # Wait for background ExifTool batch to finish
    deadline = time.monotonic() + 15.0
    status = None
    while time.monotonic() < deadline:
        q = client.get("/api/geo/exif-queue")
        assert q.status_code == 200
        status = q.json()
        if not status["active"] and status["done"] >= 2:
            break
        time.sleep(0.1)

    assert status is not None
    assert status["active"] is False
    assert status["done"] >= 2
    assert status["failed"] == 0

    exiftool_bin = shutil.which("exiftool") or "/usr/bin/vendor_perl/exiftool"
    if Path(exiftool_bin).is_file():
        for path in (p1, p2):
            probe = subprocess.run(
                [exiftool_bin, "-n", "-s3", "-GPSLatitude", "-GPSLongitude", str(path)],
                capture_output=True,
                text=True,
                check=True,
            )
            lines = [ln.strip() for ln in probe.stdout.splitlines() if ln.strip()]
            assert len(lines) == 2
            assert abs(float(lines[0]) - 40.4406) < 0.001
            assert abs(float(lines[1]) - (-79.9959)) < 0.001


def test_ignore_and_restore_untagged_groups(tmp_path: Path) -> None:
    cfg, db = _setup_env(tmp_path)
    lib_root = tmp_path / "photos"
    lib_id = _insert_library(db, lib_root)

    id1, _ = _insert_asset(
        db,
        lib_id,
        lib_root,
        "2026/Scans/scan1.jpg",
        captured_at_utc="2026-06-10T10:00:00Z",
        camera_model="Unknown",
    )
    id2, _ = _insert_asset(
        db,
        lib_id,
        lib_root,
        "2026/Scans/scan2.jpg",
        captured_at_utc="2026-06-10T10:01:00Z",
        camera_model="Unknown",
    )
    id3, _ = _insert_asset(
        db,
        lib_id,
        lib_root,
        "2026/Park/park1.jpg",
        captured_at_utc="2026-06-11T14:00:00Z",
        camera_model="ILCE-7CR",
    )

    client = _make_client(cfg, db)
    before = client.get("/api/geo/untagged-groups").json()
    assert before["total_untagged_assets"] == 3
    assert before["ignored_count"] == 0
    assert len(before["groups"]) == 2

    # Ignore the Scans group
    ign = client.post("/api/geo/ignore", json={"asset_ids": [id1, id2]})
    assert ign.status_code == 200, ign.text
    assert ign.json()["count"] == 2

    after = client.get("/api/geo/untagged-groups").json()
    assert after["total_untagged_assets"] == 1
    assert after["ignored_count"] == 2
    assert len(after["groups"]) == 1
    assert after["groups"][0]["asset_ids"] == [id3]

    # Toggle show_ignored=true to inspect ignored items
    ignored_view = client.get("/api/geo/untagged-groups?show_ignored=true").json()
    assert ignored_view["ignored_count"] == 2
    assert len(ignored_view["groups"]) == 1
    assert set(ignored_view["groups"][0]["asset_ids"]) == {id1, id2}

    # Restore ignored items
    rest = client.post("/api/geo/unignore", json={"asset_ids": [id1, id2]})
    assert rest.status_code == 200, rest.text
    assert rest.json()["count"] == 2

    restored_view = client.get("/api/geo/untagged-groups").json()
    assert restored_view["total_untagged_assets"] == 3
    assert restored_view["ignored_count"] == 0
    assert len(restored_view["groups"]) == 2
