"""Comprehensive tests for GPX Bridge, Camera-to-Phone GPS Bridge, and Trip Editorial Share Publishing."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from mirrormere.api.events import EventHub
from mirrormere.api.routes import collections_memories as cols_route
from mirrormere.api.routes import geo as geo_route
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import collections as cols_q
from mirrormere.db.queries import map_ocr as map_ocr_q
from mirrormere.db.queries import sharing as sharing_q
from mirrormere.models import CollectionCreate
from mirrormere.worker.handlers.gpx_bridge import (
    GpxTrackPoint,
    bridge_camera_gps_from_phone,
    interpolate_gps_at_timestamp,
    match_assets_to_gpx,
    parse_gpx_track,
)

SAMPLE_GPX_11 = """<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="MirrormereTest" xmlns="http://www.topografix.com/GPX/1/1">
  <wpt lat="35.0116" lon="135.7681">
    <ele>52.0</ele>
    <time>2026-11-02T10:30:00Z</time>
    <name>Kyoto Station</name>
  </wpt>
  <trk>
    <name>Kyoto Walk</name>
    <trkseg>
      <trkpt lat="35.0000" lon="135.7000">
        <ele>40.0</ele>
        <time>2026-11-02T10:00:00Z</time>
      </trkpt>
      <trkpt lat="35.0100" lon="135.7600">
        <ele>50.5</ele>
        <time>2026-11-02T10:20:00Z</time>
      </trkpt>
    </trkseg>
  </trk>
</gpx>
"""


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


def _build_mini_geonames(path: Path) -> Path:
    """Create a tiny valid offline GeoNames SQLite database for Kyoto / Tokyo."""
    conn = sqlite3.connect(path)
    schema_path = Path(__file__).resolve().parents[2] / "db" / "geonames_schema.sql"
    conn.executescript(schema_path.read_text(encoding="utf-8"))
    conn.execute(
        "INSERT INTO countries (iso_alpha2, iso_alpha3, name, continent) VALUES ('JP', 'JPN', 'Japan', 'AS')"
    )
    conn.execute(
        """
        INSERT INTO admin1 (code, country_code, name, ascii_name)
        VALUES ('JP.22', 'JP', 'Kyoto', 'Kyoto'), ('JP.40', 'JP', 'Tokyo', 'Tokyo')
        """
    )
    conn.execute(
        """
        INSERT INTO places (
            geoname_id, name, ascii_name, lat, lon,
            feature_class, feature_code, country_code, admin1_code, population
        )
        VALUES
            (1857910, 'Kyoto', 'Kyoto', 35.0116, 135.7681, 'P', 'PPLA', 'JP', '22', 1474000),
            (1850147, 'Tokyo', 'Tokyo', 35.6762, 139.6503, 'P', 'PPLC', 'JP', '40', 9733000)
        """
    )
    conn.execute(
        """
        INSERT INTO places_rtree (id, min_lat, max_lat, min_lon, max_lon)
        VALUES
            (1857910, 35.0116, 35.0116, 135.7681, 135.7681),
            (1850147, 35.6762, 35.6762, 139.6503, 139.6503)
        """
    )
    conn.commit()
    conn.close()
    return path


def _make_client(
    cfg: BootstrapConfig,
    db: Database,
    *,
    geonames_path: Path | None = None,
) -> TestClient:
    app = FastAPI()
    app.state.config = cfg
    app.state.db = db
    app.state.event_hub = EventHub()
    if geonames_path is not None:
        app.state.geonames_db_path = geonames_path
    app.include_router(geo_route.router)
    app.include_router(cols_route.router)
    return TestClient(app)


def _insert_library(db: Database, root_path: Path, name: str = "Photos") -> int:
    root_path.mkdir(parents=True, exist_ok=True)
    with db.write_tx() as conn:
        row = conn.execute(
            "INSERT INTO libraries (name, root_path, role, is_inbox) VALUES (?, ?, 'main', 0) RETURNING id",
            (name, str(root_path.resolve())),
        ).fetchone()
        return int(row["id"])


def _insert_asset(
    db: Database,
    lib_id: int,
    root: Path,
    rel_path: str,
    *,
    captured_at_utc: str,
    camera_make: str | None = None,
    camera_model: str | None = None,
    gps_lat: float | None = None,
    gps_lon: float | None = None,
) -> int:
    full_path = root / rel_path
    full_path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (96, 64), color=(50, 90, 140))
    img.save(full_path, format="JPEG", quality=85)
    payload = full_path.read_bytes()
    st = full_path.stat()
    sha = hashlib.sha256(payload).hexdigest()
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1) if "." in filename else (filename, "")

    with db.write_tx() as conn:
        row = conn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns,
                width, height, aspect_ratio, sha256,
                captured_at_utc, captured_year, captured_month, captured_day
            )
            VALUES (?, ?, ?, ?, ?, ?, 'photo', 'image/jpeg', ?, ?, 96, 64, 1.5, ?, ?, ?, ?, ?)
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
                sha,
                captured_at_utc,
                int(captured_at_utc[:4]),
                int(captured_at_utc[5:7]),
                int(captured_at_utc[8:10]),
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
                    asset_id, country_code, country_name, city_name, display_path,
                    resolved_lat, resolved_lon, source, confidence, is_user_locked
                )
                VALUES (?, 'JP', 'Japan', 'Kyoto', 'Japan > Kyoto', ?, ?, 'exif_gps', 1.0, 0)
                """,
                (aid, gps_lat, gps_lon),
            )
        assets_q.sync_asset_search_doc(conn, aid)
    return aid


def test_parse_gpx_track_sorts_points_and_blocks_xxe():
    points = parse_gpx_track(SAMPLE_GPX_11)
    assert len(points) == 3
    # Sorted chronologically despite <wpt> appearing first in XML
    assert points[0].timestamp_utc == datetime(2026, 11, 2, 10, 0, 0, tzinfo=UTC)
    assert points[1].timestamp_utc == datetime(2026, 11, 2, 10, 20, 0, tzinfo=UTC)
    assert points[2].timestamp_utc == datetime(2026, 11, 2, 10, 30, 0, tzinfo=UTC)
    assert points[2].name == "Kyoto Station"
    assert points[2].elevation == 52.0

    # Namespace-less GPX 1.0 also parses
    plain_gpx = """<gpx version="1.0"><trk><trkseg>
        <trkpt lat="40.4406" lon="-79.9959"><time>2026-08-01T12:00:00+00:00</time></trkpt>
    </trkseg></trk></gpx>"""
    plain_pts = parse_gpx_track(plain_gpx)
    assert len(plain_pts) == 1
    assert plain_pts[0].lat == pytest.approx(40.4406)

    # XXE / DOCTYPE / ENTITY payloads must be rejected
    xxe = """<?xml version="1.0"?>
    <!DOCTYPE gpx [ <!ENTITY xxe SYSTEM "file:///etc/passwd"> ]>
    <gpx><wpt lat="1" lon="2"><time>2026-01-01T00:00:00Z</time><name>&xxe;</name></wpt></gpx>"""
    with pytest.raises(ValueError, match="DOCTYPE|ENTITY"):
        parse_gpx_track(xxe)

    # Malformed XML rejected
    with pytest.raises(ValueError, match="Malformed GPX"):
        parse_gpx_track("<gpx><trkpt></gpx>")


def test_interpolate_gps_linear_clock_offset_and_gap_bounds():
    pts = [
        GpxTrackPoint(35.0, 135.7, datetime(2026, 11, 2, 10, 0, 0, tzinfo=UTC)),
        GpxTrackPoint(35.02, 135.74, datetime(2026, 11, 2, 10, 20, 0, tzinfo=UTC)),
        # Large 3-hour gap before next segment
        GpxTrackPoint(35.6762, 139.6503, datetime(2026, 11, 2, 13, 20, 0, tzinfo=UTC)),
    ]

    # Midpoint linear interpolation
    mid = interpolate_gps_at_timestamp(pts, datetime(2026, 11, 2, 10, 10, 0, tzinfo=UTC))
    assert mid is not None
    assert mid[0] == pytest.approx(35.01, abs=1e-5)
    assert mid[1] == pytest.approx(135.72, abs=1e-5)
    assert mid[2] == pytest.approx(600.0)

    # Camera clock offset: camera reads 09:50:00, clock is 20 min slow (+1200s -> 10:10:00)
    shifted = interpolate_gps_at_timestamp(
        pts,
        datetime(2026, 11, 2, 9, 50, 0, tzinfo=UTC),
        clock_offset_seconds=1200,
    )
    assert shifted is not None
    assert shifted[0] == pytest.approx(35.01, abs=1e-5)
    assert shifted[1] == pytest.approx(135.72, abs=1e-5)

    # Just after segment 1 (5 minutes after 10:20, 2h55m before 13:20): snaps to 10:20 rather than interpolating across 3h gap
    snapped = interpolate_gps_at_timestamp(
        pts,
        datetime(2026, 11, 2, 10, 25, 0, tzinfo=UTC),
        max_gap_seconds=1800,
    )
    assert snapped is not None
    assert snapped[0] == pytest.approx(35.02, abs=1e-5)
    assert snapped[1] == pytest.approx(135.74, abs=1e-5)
    assert snapped[2] == pytest.approx(300.0)

    # Far outside max_gap_seconds -> None
    far = interpolate_gps_at_timestamp(
        pts,
        datetime(2026, 11, 2, 11, 45, 0, tzinfo=UTC),
        max_gap_seconds=1800,
    )
    assert far is None


def test_gpx_import_preview_and_apply_updates_metadata_locations_rtree(tmp_path: Path):
    cfg, db = _setup_env(tmp_path)
    geonames_path = _build_mini_geonames(tmp_path / "geonames.db")
    lib_root = tmp_path / "photos"
    lib_id = _insert_library(db, lib_root)

    # Mirrorless Sony shots without GPS
    a1 = _insert_asset(
        db, lib_id, lib_root, "DSC0001.jpg",
        captured_at_utc="2026-11-02T10:10:00Z",
        camera_make="Sony", camera_model="ILCE-7RV",
    )
    a2 = _insert_asset(
        db, lib_id, lib_root, "DSC0002.jpg",
        captured_at_utc="2026-11-02T15:00:00Z",  # way outside track window
        camera_make="Sony", camera_model="ILCE-7RV",
    )

    client = _make_client(cfg, db, geonames_path=geonames_path)

    # 1. Dry-run preview (apply=False)
    r_prev = client.post(
        "/api/geo/import-gpx",
        json={"gpx_xml": SAMPLE_GPX_11, "max_gap_seconds": 1800, "apply": False},
    )
    assert r_prev.status_code == 200
    prev = r_prev.json()
    assert prev["track_point_count"] == 3
    assert prev["matched_count"] == 1
    assert prev["applied_count"] == 0
    assert prev["applied"] is False
    assert prev["matches"][0]["asset_id"] == a1
    assert prev["matches"][0]["matched_lat"] == pytest.approx(35.005, abs=1e-4)
    assert prev["matches"][0]["matched_lon"] == pytest.approx(135.73, abs=1e-4)
    assert prev["matches"][0]["source"] == "gpx_bridge"

    # Confirm DB not modified during preview
    with db.read_conn() as conn:
        m = conn.execute("SELECT gps_lat, gps_lon FROM asset_metadata WHERE asset_id = ?", (a1,)).fetchone()
        assert m["gps_lat"] is None

    # 2. Apply GPX track (apply=True)
    r_apply = client.post(
        "/api/geo/import-gpx",
        json={"gpx_xml": SAMPLE_GPX_11, "max_gap_seconds": 1800, "apply": True},
    )
    assert r_apply.status_code == 200
    applied = r_apply.json()
    assert applied["applied"] is True
    assert applied["applied_count"] == 1

    with db.read_conn() as conn:
        m1 = conn.execute("SELECT gps_lat, gps_lon FROM asset_metadata WHERE asset_id = ?", (a1,)).fetchone()
        assert m1["gps_lat"] == pytest.approx(35.005, abs=1e-4)
        assert m1["gps_lon"] == pytest.approx(135.73, abs=1e-4)

        loc1 = conn.execute("SELECT city_name, country_name, display_path FROM asset_locations WHERE asset_id = ?", (a1,)).fetchone()
        assert loc1 is not None
        assert loc1["city_name"] == "Kyoto"
        assert loc1["country_name"] == "Japan"

        rt = conn.execute("SELECT min_lat, min_lon FROM rtree_asset_gps WHERE asset_id = ?", (a1,)).fetchone()
        assert rt is not None
        assert rt["min_lat"] == pytest.approx(35.005, abs=1e-4)

        # Out-of-window shot untouched
        m2 = conn.execute("SELECT gps_lat FROM asset_metadata WHERE asset_id = ?", (a2,)).fetchone()
        assert m2["gps_lat"] is None

    # 3. Malformed XML returns 400
    r_bad = client.post("/api/geo/import-gpx", json={"gpx_xml": "not xml"})
    assert r_bad.status_code == 400


def test_bridge_camera_gps_from_phone_preview_and_apply(tmp_path: Path):
    cfg, db = _setup_env(tmp_path)
    geonames_path = _build_mini_geonames(tmp_path / "geonames.db")
    lib_root = tmp_path / "photos"
    lib_id = _insert_library(db, lib_root)

    # Companion phone GPS-tagged shots bracketing a mirrorless shoot
    phone_1 = _insert_asset(
        db, lib_id, lib_root, "IMG_PHONE_1.jpg",
        captured_at_utc="2026-11-03T09:00:00Z",
        camera_make="Apple", camera_model="iPhone 16 Pro",
        gps_lat=35.0100, gps_lon=135.7600,
    )
    _insert_asset(
        db, lib_id, lib_root, "IMG_PHONE_2.jpg",
        captured_at_utc="2026-11-03T09:10:00Z",
        camera_make="Apple", camera_model="iPhone 16 Pro",
        gps_lat=35.0140, gps_lon=135.7700,
    )

    # Non-GPS mirrorless Fujifilm photo taken in between (at 09:05:00)
    fuji_1 = _insert_asset(
        db, lib_id, lib_root, "DSCF1001.jpg",
        captured_at_utc="2026-11-03T09:05:00Z",
        camera_make="FUJIFILM", camera_model="X-T5",
    )
    # Non-GPS photo taken a day later (should NOT match within 1800s)
    fuji_far = _insert_asset(
        db, lib_id, lib_root, "DSCF1099.jpg",
        captured_at_utc="2026-11-04T12:00:00Z",
        camera_make="FUJIFILM", camera_model="X-T5",
    )

    client = _make_client(cfg, db, geonames_path=geonames_path)

    # Preview via API
    r_prev = client.post(
        "/api/geo/bridge-camera-gps",
        json={"max_gap_seconds": 1800, "clock_offset_seconds": 0, "apply": False},
    )
    assert r_prev.status_code == 200
    prev = r_prev.json()
    assert prev["reference_point_count"] == 2
    assert prev["matched_count"] == 1
    assert prev["applied_count"] == 0
    assert prev["source"] == "phone_bridge"
    match = prev["matches"][0]
    assert match["asset_id"] == fuji_1
    assert match["reference_asset_id"] == phone_1
    assert match["matched_lat"] == pytest.approx(35.0120, abs=1e-4)
    assert match["matched_lon"] == pytest.approx(135.7650, abs=1e-4)
    assert match["gap_seconds"] == pytest.approx(300.0)

    # Apply via direct function & verify persistence
    res = bridge_camera_gps_from_phone(
        db, max_gap_seconds=1800, library_id=lib_id, apply=True, geonames_db_path=geonames_path
    )
    assert res["applied"] is True
    assert res["applied_count"] == 1

    with db.read_conn() as conn:
        m = conn.execute("SELECT gps_lat, gps_lon FROM asset_metadata WHERE asset_id = ?", (fuji_1,)).fetchone()
        assert m["gps_lat"] == pytest.approx(35.0120, abs=1e-4)
        assert m["gps_lon"] == pytest.approx(135.7650, abs=1e-4)
        rt = conn.execute("SELECT min_lat FROM rtree_asset_gps WHERE asset_id = ?", (fuji_1,)).fetchone()
        assert rt is not None
        # Out-of-window photo remains untagged
        m_far = conn.execute("SELECT gps_lat FROM asset_metadata WHERE asset_id = ?", (fuji_far,)).fetchone()
        assert m_far["gps_lat"] is None


def test_match_assets_to_gpx_direct_explicit_asset_ids(tmp_path: Path):
    _, db = _setup_env(tmp_path)
    lib_root = tmp_path / "photos"
    lib_id = _insert_library(db, lib_root)
    a1 = _insert_asset(db, lib_id, lib_root, "A1.jpg", captured_at_utc="2026-11-02T10:05:00Z")
    a2 = _insert_asset(db, lib_id, lib_root, "A2.jpg", captured_at_utc="2026-11-02T10:15:00Z")

    res = match_assets_to_gpx(db, SAMPLE_GPX_11, asset_ids=[a2], apply=True)
    assert res["matched_count"] == 1
    assert res["matches"][0]["asset_id"] == a2
    with db.read_conn() as conn:
        assert conn.execute("SELECT gps_lat FROM asset_metadata WHERE asset_id = ?", (a1,)).fetchone()["gps_lat"] is None
        assert conn.execute("SELECT gps_lat FROM asset_metadata WHERE asset_id = ?", (a2,)).fetchone()["gps_lat"] is not None


def test_publish_trip_editorial_share_gallery(tmp_path: Path):
    cfg, db = _setup_env(tmp_path)
    lib_root = tmp_path / "photos"
    lib_id = _insert_library(db, lib_root)

    a1 = _insert_asset(
        db, lib_id, lib_root, "trip_01.jpg",
        captured_at_utc="2026-11-01T10:00:00Z", gps_lat=35.6762, gps_lon=139.6503
    )
    a2 = _insert_asset(
        db, lib_id, lib_root, "trip_02.jpg",
        captured_at_utc="2026-11-03T14:00:00Z", gps_lat=35.0116, gps_lon=135.7681
    )

    with db.write_tx() as conn:
        trip = cols_q.create_collection(
            conn,
            CollectionCreate(
                name="Tokyo → Kyoto — Nov 2026",
                description="Autumn temples and alpine rail stops",
                kind="trip",
            ),
        )
        cols_q.add_collection_items(conn, trip.id, [a1, a2])

        manual = cols_q.create_collection(
            conn,
            CollectionCreate(name="Favorites", kind="manual"),
        )
        cols_q.add_collection_items(conn, manual.id, [a1])

    client = _make_client(cfg, db)

    # Publish trip with custom editorial options
    resp = client.post(
        f"/api/trips/{trip.id}/publish-share",
        json={
            "title": "Autumn in Japan",
            "subtitle": "Two cities, crisp foliage",
            "theme": "paper",
            "allow_downloads": False,
            "allow_favorites": True,
            "pick_goal_count": 20,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["share_link_id"] > 0
    assert data["asset_count"] == 2
    assert data["title"] == "Autumn in Japan"
    assert data["slug"]
    assert data["url"].endswith(f"/s/{data['slug']}")

    # Verify DB state via sharing_q
    with db.read_conn() as conn:
        link = sharing_q.get_shared_link_by_id(conn, data["share_link_id"])
        assert link is not None
        assert link["title"] == "Autumn in Japan"
        assert link["description"] == "Two cities, crisp foliage"
        assert link["theme"] == "paper"
        assert link["allow_download"] is False
        assert link["allow_favorites"] is True
        assert link["asset_count"] == 2
        row_goal = conn.execute(
            "SELECT pick_goal_count FROM shared_links WHERE id = ?",
            (data["share_link_id"],),
        ).fetchone()
        assert int(row_goal["pick_goal_count"]) == 20

    # Empty body defaults to trip's own title/description cleanly
    resp_default = client.post(f"/api/trips/{trip.id}/publish-share")
    assert resp_default.status_code == 200
    assert resp_default.json()["title"] == "Tokyo → Kyoto — Nov 2026"
    assert resp_default.json()["slug"] != data["slug"]

    # Non-existent trip -> 404
    assert client.post("/api/trips/999999/publish-share").status_code == 404

    # Non-trip collection -> 400
    assert client.post(f"/api/trips/{manual.id}/publish-share").status_code == 400
