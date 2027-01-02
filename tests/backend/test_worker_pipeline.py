"""Comprehensive synthetic tests for the Mirrormere Wave 2 worker & ingestion pipeline.

Zero access to ~/photos: all tests use temporary synthetic fixtures in pytest tmp_path.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageDraw
from PIL.TiffImagePlugin import IFDRational

from mirrormere.config import BootstrapConfig, get_repo_root
from mirrormere.db.connection import Database, open_write_connection
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import AssetUpdateRequest, LibraryCreate
from mirrormere.worker.handlers.geonames import resolve_asset_location
from mirrormere.worker.handlers.metadata import ExifToolPool, extract_metadata
from mirrormere.worker.handlers.proxies import ensure_proxy, evict_proxy_cache
from mirrormere.worker.handlers.scanner import (
    LibraryWatcher,
    check_inotify_headroom,
    reconcile_library,
)
from mirrormere.worker.handlers.vlm_local import probe_llama_server
from mirrormere.worker.queue import run_worker_once
from mirrormere.worker.supervisor import WorkerSupervisor

# ---------------------------------------------------------------------------
# Synthetic Fixture Helpers
# ---------------------------------------------------------------------------


def _make_env(tmp_path: Path) -> tuple[Database, BootstrapConfig]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate()
    return db, cfg


def _create_synthetic_jpeg(
    path: Path,
    *,
    size: tuple[int, int] = (320, 240),
    color: tuple[int, int, int] = (64, 128, 192),
    seed_offset: int = 0,
    gps: tuple[float, float] | None = None,
    camera_make: str = "Sony",
    camera_model: str = "ILCE-7M4",
    date_original: str = "2024:06:15 14:30:00",
) -> Path:
    """Create a distinct synthetic JPEG with valid EXIF (and optional GPS IFD)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=color)
    draw = ImageDraw.Draw(img)
    # Draw distinct pattern so perceptual hashes and content hashes differ cleanly
    draw.rectangle(
        [10 + seed_offset * 5, 10, 100 + seed_offset * 7, 120],
        fill=((color[0] + 80 + seed_offset * 17) % 256, 40, 200),
    )
    draw.ellipse([140, 40 + seed_offset * 3, 280, 200], fill=(220, 180, 50))

    exif = Image.Exif()
    exif[0x010F] = camera_make  # Make
    exif[0x0110] = camera_model  # Model
    exif[0x0112] = 1  # Orientation

    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x9003] = date_original  # DateTimeOriginal
    exif_ifd[0x9011] = "+02:00"  # OffsetTimeOriginal
    exif_ifd[0x8827] = 400  # ISO
    exif_ifd[0x920A] = IFDRational(50, 1)  # FocalLength
    exif_ifd[0x829D] = IFDRational(28, 10)  # FNumber = 2.8
    exif_ifd[0x829A] = IFDRational(1, 250)  # ExposureTime = 1/250s

    if gps is not None:
        lat, lon = gps
        lat_ref = "N" if lat >= 0 else "S"
        lon_ref = "E" if lon >= 0 else "W"
        alat, alon = abs(lat), abs(lon)
        lat_d = int(alat)
        lat_m = int((alat - lat_d) * 60)
        lat_s = round(((alat - lat_d) * 60 - lat_m) * 60 * 100)
        lon_d = int(alon)
        lon_m = int((alon - lon_d) * 60)
        lon_s = round(((alon - lon_d) * 60 - lon_m) * 60 * 100)
        gps_ifd = exif.get_ifd(0x8825)
        gps_ifd[1] = lat_ref
        gps_ifd[2] = (IFDRational(lat_d, 1), IFDRational(lat_m, 1), IFDRational(lat_s, 100))
        gps_ifd[3] = lon_ref
        gps_ifd[4] = (IFDRational(lon_d, 1), IFDRational(lon_m, 1), IFDRational(lon_s, 100))

    img.save(path, format="JPEG", quality=92, exif=exif.tobytes())
    return path


def _create_synthetic_mov(path: Path, *, duration_s: float = 1.0) -> Path:
    """Create a tiny valid synthetic QuickTime MOV using ffmpeg."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None, "ffmpeg is required for synthetic video test fixture"
    proc = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c=0x2266aa:s=160x120:d={duration_s:.2f}:r=15",
            "-c:v",
            "mpeg4",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    return path


def _build_synthetic_geonames_db(db_path: Path) -> Path:
    """Create a minimal offline geonames.db with Munich + Marienplatz landmark and Seattle."""
    schema_sql = (get_repo_root() / "db" / "geonames_schema.sql").read_text(encoding="utf-8")
    conn = open_write_connection(db_path, load_vec=False)
    try:
        conn.executescript(schema_sql)
        conn.execute("INSERT INTO countries VALUES ('DE', 'DEU', 'Germany', 'EU')")
        conn.execute("INSERT INTO countries VALUES ('US', 'USA', 'United States', 'NA')")
        conn.execute("INSERT INTO admin1 VALUES ('DE.02', 'DE', 'Bavaria', 'Bavaria')")
        conn.execute("INSERT INTO admin1 VALUES ('US.WA', 'US', 'Washington', 'Washington')")
        conn.execute("INSERT INTO admin2 VALUES ('DE.02.091', 'DE', '02', 'Upper Bavaria', 'Upper Bavaria')")

        places = [
            (2867714, "Munich", "Munich", 48.13743, 11.57549, "P", "PPLA", "DE", "02", "091", 1488000, "Europe/Berlin"),
            (6941014, "Marienplatz", "Marienplatz", 48.13715, 11.57545, "S", "MNMT", "DE", "02", "091", 0, "Europe/Berlin"),
            (5809844, "Seattle", "Seattle", 47.60621, -122.33207, "P", "PPLA2", "US", "WA", "", 737015, "America/Los_Angeles"),
        ]
        for row in places:
            conn.execute(
                "INSERT INTO places VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                row,
            )
            conn.execute(
                "INSERT INTO places_rtree (id, min_lat, max_lat, min_lon, max_lon) VALUES (?, ?, ?, ?, ?)",
                (row[0], row[3], row[3], row[4], row[4]),
            )
        conn.execute("INSERT OR REPLACE INTO geonames_meta VALUES ('has_landmarks', 'true')")
    finally:
        conn.close()
    return db_path


def _sample_vlm_payload(
    *,
    scene_summary: str = "Sunlit alpine town square with historic architecture",
    inferred_location: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "scene_summary": scene_summary,
        "tags": ["architecture", "square", "sunlight", "travel"],
        "subjects": ["historic building", "pedestrians"],
        "setting": "outdoor",
        "lighting": "daylight",
        "mood": ["vibrant", "cheerful"],
        "dominant_colors": ["#4a78a8", "#d8b46c"],
        "quality": {
            "sharpness": "sharp",
            "exposure": "balanced",
            "framing": "strong",
            "is_screenshot_or_doc": False,
            "aesthetic_tier": 4,
        },
        "ocr_text": None,
        "inferred_location": inferred_location,
    }


def _make_mock_llama_client(
    *,
    vlm_payload: dict[str, Any] | None = None,
    loaded_vision_model: str | None = "qwen/qwen4-35b-a3b",
    loaded_text_only_model: str | None = None,
    slots_busy: bool = False,
    offline: bool = False,
) -> tuple[httpx.Client, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []
    payload = vlm_payload if vlm_payload is not None else _sample_vlm_payload()

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append({"method": request.method, "url": str(request.url)})
        if offline:
            raise httpx.ConnectError("Connection refused (simulated offline)", request=request)

        path = request.url.path
        if path == "/v1/models":
            models: list[dict[str, Any]] = []
            if loaded_vision_model:
                models.append(
                    {
                        "id": loaded_vision_model,
                        "status": {"value": "loaded", "args": ["--mmproj", "mmproj.gguf"]},
                        "architecture": {"input_modalities": ["text", "image"]},
                    }
                )
            if loaded_text_only_model:
                models.append(
                    {
                        "id": loaded_text_only_model,
                        "status": {"value": "loaded", "args": []},
                        "architecture": {"input_modalities": ["text"]},
                    }
                )
            models.append(
                {
                    "id": "qwen/qwen3.5-4b",
                    "status": {"value": "unloaded", "args": ["--mmproj", "mmproj.gguf"]},
                    "architecture": {"input_modalities": ["text", "image"]},
                }
            )
            return httpx.Response(200, json={"data": models})

        if path == "/slots":
            return httpx.Response(200, json=[{"id": 0, "is_processing": slots_busy}])

        if path == "/v1/chat/completions":
            req_body = json.loads(request.content.decode("utf-8"))
            calls[-1]["body"] = req_body
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-test",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(payload),
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 900, "completion_tokens": 140},
                },
            )

        return httpx.Response(404, json={"error": "not found"})

    return httpx.Client(transport=httpx.MockTransport(handler)), calls


def _chmod_tree_readonly(root: Path) -> None:
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            fp = Path(dirpath) / fn
            fp.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
        Path(dirpath).chmod(stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)


def _chmod_tree_writable(root: Path) -> None:
    if not root.exists():
        return
    for dirpath, _dirnames, _filenames in os.walk(root):
        Path(dirpath).chmod(0o755)
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            (Path(dirpath) / fn).chmod(0o644)


# ---------------------------------------------------------------------------
# Test 1: Strict Immutability on chmod -R a-w Directory
# ---------------------------------------------------------------------------


def test_strict_immutability_on_readonly_library(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    _build_synthetic_geonames_db(cfg.geonames_db_path)

    lib_root = tmp_path / "ro_photos"
    p1 = _create_synthetic_jpeg(
        lib_root / "2024" / "IMG_0001.jpg",
        gps=(48.1372, 11.5755),
        seed_offset=1,
    )
    v1 = _create_synthetic_mov(lib_root / "2024" / "CLIP_0002.mov", duration_s=1.0)

    # Snapshot every path, size, and mtime_ns before locking read-only
    before_snapshot = {
        str(p.relative_to(lib_root)): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in sorted(lib_root.rglob("*"))
        if p.is_file()
    }

    _chmod_tree_readonly(lib_root)
    client, calls = _make_mock_llama_client()
    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="RO", root_path=str(lib_root)))

        summary = reconcile_library(db, lib.id)
        assert summary.files_added == 2
        assert summary.is_available is True

        processed = run_worker_once(db, cfg, http_client=client)
        assert processed >= 4

        with db.read_conn() as rconn:
            listed = assets_q.list_assets(rconn)
            assert listed.total_count == 2
            photo_item = next(i for i in listed.items if i.filename == "IMG_0001.jpg")
            video_item = next(i for i in listed.items if i.filename == "CLIP_0002.mov")

            detail = assets_q.get_asset_detail(rconn, photo_item.id)
            assert detail is not None
            assert detail.metadata is not None
            assert detail.metadata.camera_make == "Sony"
            assert detail.location is not None
            assert detail.location.city == "Munich"
            assert detail.location.locality == "Marienplatz"
            assert detail.location.source == "exif_gps"
            assert detail.vlm is not None
            assert detail.vlm.scene_summary.startswith("Sunlit alpine")

            # Verify perceptual hashes + generated bands populated
            hrow = rconn.execute(
                "SELECT dhash_64, phash_64, phash_band0, phash_band1 FROM assets WHERE id = ?",
                (photo_item.id,),
            ).fetchone()
            assert hrow["dhash_64"] is not None
            assert hrow["phash_64"] is not None
            assert hrow["phash_band0"] is not None
            assert hrow["phash_band1"] is not None

        # On-demand loupe_2560 for photo + grid_640 for video
        loupe_path = ensure_proxy(db, cfg, photo_item.id, "loupe_2560")
        assert loupe_path.is_file() and loupe_path.suffix == ".webp"
        video_thumb = ensure_proxy(db, cfg, video_item.id, "grid_640")
        assert video_thumb.is_file() and video_thumb.stat().st_size > 0

        # Ensure source tree is 100% untouched (zero added files, zero mtime/size changes)
        after_snapshot = {
            str(p.relative_to(lib_root)): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(lib_root.rglob("*"))
            if p.is_file()
        }
        assert after_snapshot == before_snapshot
        assert p1.exists() and v1.exists()
        assert any(c["url"].endswith("/v1/chat/completions") for c in calls)
    finally:
        client.close()
        db.close()
        _chmod_tree_writable(lib_root)


# ---------------------------------------------------------------------------
# Test 2: Move / Rename Preservation (Inode Pass 1 & Cross-FS Hash Pass 2)
# ---------------------------------------------------------------------------


def test_move_rename_preservation_inode_and_cross_fs(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "lib_moves"
    p_inode = _create_synthetic_jpeg(lib_root / "orig" / "same_fs.jpg", seed_offset=1)
    p_cross = _create_synthetic_jpeg(lib_root / "orig" / "cross_fs.jpg", seed_offset=2, color=(180, 90, 60))

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="Moves", root_path=str(lib_root)))

        s1 = reconcile_library(db, lib.id, enqueue_downstream=False)
        assert s1.files_added == 2

        with db.write_tx() as wconn:
            rows = wconn.execute("SELECT id, rel_path FROM assets ORDER BY rel_path ASC").fetchall()
            id_by_rel = {str(r["rel_path"]): int(r["id"]) for r in rows}
            aid_inode = id_by_rel["orig/same_fs.jpg"]
            aid_cross = id_by_rel["orig/cross_fs.jpg"]

            # Attach user ratings/captions that must survive moves
            assets_q.update_asset(wconn, aid_inode, AssetUpdateRequest(rating=5, flag="pick", user_caption="Keep inode"))
            assets_q.update_asset(wconn, aid_cross, AssetUpdateRequest(rating=4, user_caption="Keep cross-fs"))

            # Simulate NTFS/SMB (inode=0) on cross_fs row so Pass 1 cannot match it
            wconn.execute("UPDATE assets SET inode = 0, dev_id = 0 WHERE id = ?", (aid_cross,))

        # 1. Same-FS rename (preserves inode -> Pass 1)
        new_inode_path = lib_root / "moved" / "renamed_same_fs.jpg"
        new_inode_path.parent.mkdir(parents=True, exist_ok=True)
        os.rename(p_inode, new_inode_path)

        # 2. Cross-FS copy + delete (brand new inode -> Pass 2 quick_hash_64 + sha256)
        new_cross_path = lib_root / "archive" / "copied_cross_fs.jpg"
        new_cross_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p_cross, new_cross_path)
        p_cross.unlink()

        s2 = reconcile_library(db, lib.id, enqueue_downstream=False)
        assert s2.files_added == 0
        assert s2.files_moved == 2
        assert s2.files_missing == 0

        with db.read_conn() as rconn:
            total = int(rconn.execute("SELECT COUNT(*) FROM assets").fetchone()[0])
            assert total == 2  # Zero duplicate rows!

            d_inode = assets_q.get_asset_detail(rconn, aid_inode)
            d_cross = assets_q.get_asset_detail(rconn, aid_cross)
            assert d_inode is not None and d_inode.rel_path == "moved/renamed_same_fs.jpg"
            assert d_inode.rating == 5 and d_inode.flag == "pick" and d_inode.user_caption == "Keep inode"
            assert d_cross is not None and d_cross.rel_path == "archive/copied_cross_fs.jpg"
            assert d_cross.rating == 4 and d_cross.user_caption == "Keep cross-fs"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Test 3: >25% Mass-Vanish Offline Mount Guardrail
# ---------------------------------------------------------------------------


def test_mass_vanish_guardrail_preserves_assets_and_marks_unavailable(tmp_path: Path) -> None:
    db, _cfg = _make_env(tmp_path)
    lib_root = tmp_path / "nas_mount"
    created_paths = [
        _create_synthetic_jpeg(lib_root / f"IMG_{i:04d}.jpg", seed_offset=i)
        for i in range(12)
    ]

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="NAS", root_path=str(lib_root)))

        s1 = reconcile_library(db, lib.id, enqueue_downstream=False)
        assert s1.files_added == 12
        assert s1.is_available is True

        # Remove 5 of 12 files (41.6% > 25%) to simulate partial/unmounted NAS drop
        for fp in created_paths[:5]:
            fp.unlink()

        s2 = reconcile_library(db, lib.id, enqueue_downstream=False)
        assert s2.aborted_mass_vanish is True
        assert s2.is_available is False
        assert s2.files_missing == 0

        with db.read_conn() as rconn:
            lib_after = libs_q.get_library(rconn, lib.id)
            assert lib_after is not None
            assert lib_after.is_available is False
            active_cnt = int(
                rconn.execute(
                    "SELECT COUNT(*) FROM assets WHERE library_id = ? AND status = 'active'",
                    (lib.id,),
                ).fetchone()[0]
            )
            assert active_cnt == 12  # Every single asset preserved!

        # Restore files and verify recovery flips is_available back to True
        for i, fp in enumerate(created_paths[:5]):
            _create_synthetic_jpeg(fp, seed_offset=i)

        s3 = reconcile_library(db, lib.id, enqueue_downstream=False)
        assert s3.aborted_mass_vanish is False
        assert s3.is_available is True
        with db.read_conn() as rconn:
            lib_recovered = libs_q.get_library(rconn, lib.id)
            assert lib_recovered is not None and lib_recovered.is_available is True
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Test 4: Clutter Denylist + Live Photo & RAW+JPEG Pairing
# ---------------------------------------------------------------------------


def test_clutter_denylist_and_live_photo_raw_pairs(tmp_path: Path) -> None:
    db, _cfg = _make_env(tmp_path)
    lib_root = tmp_path / "clutter_lib"

    # Clutter directories and files that MUST be ignored
    (lib_root / ".sync").mkdir(parents=True)
    _create_synthetic_jpeg(lib_root / ".sync" / "ignored_in_sync.jpg", seed_offset=1)
    (lib_root / ".dtrash").mkdir(parents=True)
    _create_synthetic_jpeg(lib_root / ".dtrash" / "trashed.jpg", seed_offset=2)
    (lib_root / ".comments").mkdir(parents=True)
    (lib_root / ".comments" / "note.xml").write_text("<note/>", encoding="utf-8")
    (lib_root / "@eaDir").mkdir(parents=True)
    _create_synthetic_jpeg(lib_root / "@eaDir" / "synology_thumb.jpg", seed_offset=3)
    (lib_root / "IMG_1001.AAE").write_text("<plist/>", encoding="utf-8")
    (lib_root / "IMG_1001.thm").write_bytes(b"thumb")
    (lib_root / ".hidden_photo.jpg").write_bytes(b"not-real")
    (lib_root / "desktop.ini").write_text("[.ShellClassInfo]", encoding="utf-8")

    # Valid Live Photo pair: IMG_1001.jpg + IMG_1001.mov
    _create_synthetic_jpeg(lib_root / "IMG_1001.jpg", seed_offset=4)
    _create_synthetic_mov(lib_root / "IMG_1001.mov", duration_s=1.5)

    # Valid RAW+JPEG pair: DSC0005.ARW + DSC0005.JPG
    raw_bytes = (lib_root / "IMG_1001.jpg").read_bytes()
    (lib_root / "DSC0005.ARW").write_bytes(raw_bytes + b"\x00\x01")
    _create_synthetic_jpeg(lib_root / "DSC0005.JPG", seed_offset=5)

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="Clutter", root_path=str(lib_root)))

        summary = reconcile_library(db, lib.id, enqueue_downstream=False)
        assert summary.files_scanned == 4
        assert summary.files_added == 4
        assert summary.pairs_created == 2

        with db.read_conn() as rconn:
            all_paths = {
                str(r["rel_path"]) for r in rconn.execute("SELECT rel_path FROM assets").fetchall()
            }
            assert all_paths == {"IMG_1001.jpg", "IMG_1001.mov", "DSC0005.ARW", "DSC0005.JPG"}

            # Top-level grid only shows primary assets (IMG_1001.jpg and DSC0005.ARW)
            listed = assets_q.list_assets(rconn)
            assert listed.total_count == 2
            by_name = {i.filename: i for i in listed.items}
            assert by_name["IMG_1001.jpg"].has_live_photo is True
            assert by_name["DSC0005.ARW"].has_raw_pair is True

            # Verify Live Photo .mov is stacked with media_type='live_photo_motion'
            mov_row = rconn.execute(
                "SELECT media_type, primary_asset_id FROM assets WHERE filename = 'IMG_1001.mov'"
            ).fetchone()
            assert mov_row["media_type"] == "live_photo_motion"
            assert mov_row["primary_asset_id"] == by_name["IMG_1001.jpg"].id

            # Verify Detail exposes live_video_url
            detail = assets_q.get_asset_detail(rconn, by_name["IMG_1001.jpg"].id)
            assert detail is not None
            assert detail.live_video_url is not None
            assert detail.live_video_url.startswith("/media/original/")
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Test 5: GeoNames Offline R-Tree + Strict GPS Precedence Over VLM Location
# ---------------------------------------------------------------------------


def test_geonames_resolution_and_gps_precedence_over_vlm(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    _build_synthetic_geonames_db(cfg.geonames_db_path)

    lib_root = tmp_path / "geo_lib"
    _create_synthetic_jpeg(lib_root / "with_gps.jpg", gps=(48.1372, 11.5755), seed_offset=1)
    _create_synthetic_jpeg(lib_root / "no_gps_high_conf.jpg", gps=None, seed_offset=2)
    _create_synthetic_jpeg(lib_root / "no_gps_low_conf.jpg", gps=None, seed_offset=3)
    _create_synthetic_jpeg(lib_root / "user_locked.jpg", gps=(47.6062, -122.3321), seed_offset=4)

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="Geo", root_path=str(lib_root)))

        reconcile_library(db, lib.id, enqueue_downstream=False)

        with db.read_conn() as rconn:
            id_by_name = {
                str(r["filename"]): int(r["id"])
                for r in rconn.execute("SELECT id, filename FROM assets").fetchall()
            }

        # Extract metadata for all 4 photos
        with ExifToolPool(pool_size=1) as pool:
            for aid in id_by_name.values():
                extract_metadata(db, cfg, aid, exiftool_pool=pool, enqueue_downstream=False)

        # Lock user_locked.jpg with a user_override before GeoNames runs
        with db.write_tx() as wconn:
            wconn.execute(
                """
                INSERT INTO asset_locations (
                    asset_id, country_name, city_name, display_path,
                    source, confidence, is_user_locked
                )
                VALUES (?, 'Canada', 'Vancouver', 'Canada > Vancouver', 'user_override', 1.0, 1)
                """,
                (id_by_name["user_locked.jpg"],),
            )

        assert resolve_asset_location(db, cfg, id_by_name["with_gps.jpg"]) is True
        assert resolve_asset_location(db, cfg, id_by_name["no_gps_high_conf.jpg"]) is False
        assert resolve_asset_location(db, cfg, id_by_name["user_locked.jpg"]) is False

        # Run mocked VLM returning a conflicting Paris guess (conf=0.95) on with_gps.jpg & no_gps_high_conf.jpg
        paris_guess = {
            "landmark": "Eiffel Tower",
            "city": "Paris",
            "region": "Ile-de-France",
            "country": "France",
            "confidence": 0.92,
            "visual_cues": "distinctive iron lattice tower",
        }
        client_high, _ = _make_mock_llama_client(
            vlm_payload=_sample_vlm_payload(inferred_location=paris_guess)
        )
        try:
            with db.write_tx() as wconn:
                jobs_q.enqueue_job(
                    wconn,
                    lane="vlm_local",
                    job_type="vlm_tag",
                    dedupe_key=f"vlm_test:{id_by_name['with_gps.jpg']}",
                    asset_id=id_by_name["with_gps.jpg"],
                )
                jobs_q.enqueue_job(
                    wconn,
                    lane="vlm_local",
                    job_type="vlm_tag",
                    dedupe_key=f"vlm_test:{id_by_name['no_gps_high_conf.jpg']}",
                    asset_id=id_by_name["no_gps_high_conf.jpg"],
                )
            assert run_worker_once(db, cfg, lanes=("vlm_local",), http_client=client_high) == 2
        finally:
            client_high.close()

        # Run mocked VLM with low confidence (0.40 < 0.75) on no_gps_low_conf.jpg
        low_guess = {
            "landmark": None,
            "city": "Rome",
            "region": "Lazio",
            "country": "Italy",
            "confidence": 0.40,
            "visual_cues": "generic cobblestone street",
        }
        client_low, _ = _make_mock_llama_client(
            vlm_payload=_sample_vlm_payload(inferred_location=low_guess)
        )
        try:
            with db.write_tx() as wconn:
                jobs_q.enqueue_job(
                    wconn,
                    lane="vlm_local",
                    job_type="vlm_tag",
                    dedupe_key=f"vlm_test:{id_by_name['no_gps_low_conf.jpg']}",
                    asset_id=id_by_name["no_gps_low_conf.jpg"],
                )
            assert run_worker_once(db, cfg, lanes=("vlm_local",), http_client=client_low) == 1
        finally:
            client_low.close()

        with db.read_conn() as rconn:
            # 1. GPS wins over VLM guess!
            d_gps = assets_q.get_asset_detail(rconn, id_by_name["with_gps.jpg"])
            assert d_gps is not None and d_gps.location is not None
            assert d_gps.location.source == "exif_gps"
            assert d_gps.location.city == "Munich"
            assert d_gps.location.locality == "Marienplatz"
            vlm_loc_json = rconn.execute(
                "SELECT inferred_location_json FROM vlm_annotations WHERE asset_id = ? AND is_active = 1",
                (id_by_name["with_gps.jpg"],),
            ).fetchone()[0]
            assert vlm_loc_json is None

            # 2. Missing GPS + high confidence (>= 0.75) writes vlm_inferred
            d_high = assets_q.get_asset_detail(rconn, id_by_name["no_gps_high_conf.jpg"])
            assert d_high is not None and d_high.location is not None
            assert d_high.location.source == "vlm_inferred"
            assert d_high.location.city == "Paris"
            assert d_high.location.locality == "Eiffel Tower"

            # 3. Missing GPS + low confidence (< 0.75) does NOT write asset_locations
            d_low = assets_q.get_asset_detail(rconn, id_by_name["no_gps_low_conf.jpg"])
            assert d_low is not None and d_low.location is None

            # 4. user_override never overwritten by exif_gps
            d_locked = assets_q.get_asset_detail(rconn, id_by_name["user_locked.jpg"])
            assert d_locked is not None and d_locked.location is not None
            assert d_locked.location.source == "user_override"
            assert d_locked.location.city == "Vancouver"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Test 6: llama-server Offline/Busy Resilience & Half-Open Canary Recovery
# ---------------------------------------------------------------------------


def test_llama_offline_busy_circuit_breaker_and_canary_recovery(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "vlm_lib"
    _create_synthetic_jpeg(lib_root / "sunset.jpg", seed_offset=1)

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="VLM", root_path=str(lib_root)))

        reconcile_library(db, lib.id, enqueue_downstream=False)
        with db.read_conn() as rconn:
            aid = int(rconn.execute("SELECT id FROM assets LIMIT 1").fetchone()[0])

        with db.write_tx() as wconn:
            job_id, _ = jobs_q.enqueue_job(
                wconn,
                lane="vlm_local",
                job_type="vlm_tag",
                dedupe_key=f"vlm_cb:{aid}",
                asset_id=aid,
            )

        base_t = 1_700_000_000_000

        # A. LLAMA_BUSY: polite /slots yield does NOT burn attempts and does NOT trip circuit
        busy_client, _ = _make_mock_llama_client(slots_busy=True)
        try:
            ran = run_worker_once(
                db, cfg, lanes=("vlm_local",), max_jobs=1, now_ms=base_t, http_client=busy_client
            )
            assert ran == 1
        finally:
            busy_client.close()

        with db.read_conn() as rconn:
            j = rconn.execute("SELECT status, attempts, error_code FROM jobs WHERE id = ?", (job_id,)).fetchone()
            pl = rconn.execute("SELECT state, circuit_state, consecutive_failures FROM pipeline_lanes WHERE lane = 'vlm_local'").fetchone()
            assert j["status"] == "queued"
            assert j["attempts"] == 0
            assert j["error_code"] == "LLAMA_BUSY"
            assert pl["state"] == "running"
            assert pl["circuit_state"] == "closed"
            assert pl["consecutive_failures"] == 0

        # B. LLAMA_MODEL_MISMATCH when only a text-only model is loaded & allow_model_swap=false
        text_only_client, _ = _make_mock_llama_client(
            loaded_vision_model=None, loaded_text_only_model="granite-4.2-8b"
        )
        try:
            probe = probe_llama_server("http://127.0.0.1:1234", client=text_only_client)
            assert probe.reachable is True
            assert any(m.id == "granite-4.2-8b" and m.loaded and not m.is_vision for m in probe.models)
        finally:
            text_only_client.close()

        # C. 3 consecutive LLAMA_OFFLINE errors -> zero retry burn, trips circuit breaker to OPEN
        offline_client, _ = _make_mock_llama_client(offline=True)
        try:
            for attempt_idx in range(3):
                t_now = base_t + (attempt_idx + 1) * 10_000
                ran = run_worker_once(
                    db,
                    cfg,
                    lanes=("vlm_local",),
                    max_jobs=1,
                    now_ms=t_now,
                    http_client=offline_client,
                    retry_delay_ms=5_000,
                    circuit_threshold=3,
                    circuit_base_backoff_ms=15_000,
                )
                assert ran == 1
        finally:
            offline_client.close()

        with db.read_conn() as rconn:
            j = rconn.execute("SELECT status, attempts, error_code FROM jobs WHERE id = ?", (job_id,)).fetchone()
            pl = rconn.execute(
                "SELECT state, circuit_state, circuit_open_until, consecutive_failures FROM pipeline_lanes WHERE lane = 'vlm_local'"
            ).fetchone()
            assert j["status"] == "queued"
            assert j["attempts"] == 0  # NEVER burned attempts!
            assert j["error_code"] == "LLAMA_OFFLINE"
            assert pl["state"] == "paused_circuit_breaker"
            assert pl["circuit_state"] == "open"
            assert pl["consecutive_failures"] == 3
            open_until = int(pl["circuit_open_until"])

        # D. Before backoff expires, worker claims 0 jobs
        healthy_client, _ = _make_mock_llama_client(
            vlm_payload=_sample_vlm_payload(scene_summary="Recovered after llama-server came back online")
        )
        try:
            ran_early = run_worker_once(
                db,
                cfg,
                lanes=("vlm_local",),
                max_jobs=1,
                now_ms=open_until - 1_000,
                http_client=healthy_client,
            )
            assert ran_early == 0

            # E. Once backoff expires, single-flight half_open canary runs, succeeds, and closes circuit!
            ran_canary = run_worker_once(
                db,
                cfg,
                lanes=("vlm_local",),
                max_jobs=1,
                now_ms=open_until + 1_000,
                http_client=healthy_client,
            )
            assert ran_canary == 1
        finally:
            healthy_client.close()

        with db.read_conn() as rconn:
            j = rconn.execute("SELECT status, attempts FROM jobs WHERE id = ?", (job_id,)).fetchone()
            pl = rconn.execute(
                "SELECT state, circuit_state, circuit_open_until, consecutive_failures FROM pipeline_lanes WHERE lane = 'vlm_local'"
            ).fetchone()
            assert j["status"] == "succeeded"
            assert pl["state"] == "running"
            assert pl["circuit_state"] == "closed"
            assert pl["circuit_open_until"] is None
            assert pl["consecutive_failures"] == 0

            detail = assets_q.get_asset_detail(rconn, aid)
            assert detail is not None and detail.vlm is not None
            assert "Recovered after llama-server" in detail.vlm.scene_summary
            # FTS5 synced
            found = assets_q.list_assets(rconn, q="Recovered")
            assert found.total_count == 1
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Test 7: settings_version Live Hot-Reload Without Restart
# ---------------------------------------------------------------------------


def test_supervisor_settings_version_live_hot_reload(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    supervisor = WorkerSupervisor(
        db,
        cfg,
        lanes=("thumbs", "vlm_local"),
        poll_interval_s=0.05,
        settings_poll_s=0.1,
        reaper_interval_s=60.0,
        heartbeat_interval_s=60.0,
        enable_watchers=False,
        apply_nice=False,
    )
    try:
        supervisor.start()
        initial_cfg = supervisor.runtime_config
        assert initial_cfg.settings_version == 1
        assert initial_cfg.llama_base_url == "http://127.0.0.1:1234"
        assert initial_cfg.vlm_allow_model_swap is False

        # Live patch settings + change lane concurrency WITHOUT restarting supervisor
        with db.write_tx() as wconn:
            new_ver, _ = settings_q.patch_settings(
                wconn,
                {
                    "llama_base_url": "http://127.0.0.1:18080",
                    "vlm_allow_model_swap": "true",
                    "proxy_cache_max_gib": "12",
                },
            )
            jobs_q.set_lane_concurrency(wconn, "thumbs", 3)

        assert new_ver == 2

        # Wait up to 2s for ~100ms control loop to hot-reload
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            rc = supervisor.runtime_config
            if rc.settings_version == 2 and supervisor.active_worker_count("thumbs") == 3:
                break
            time.sleep(0.05)

        rc = supervisor.runtime_config
        assert rc.settings_version == 2
        assert rc.llama_base_url == "http://127.0.0.1:18080"
        assert rc.vlm_allow_model_swap is True
        assert rc.proxy_cache_max_gib == 12.0
        assert supervisor.active_worker_count("thumbs") == 3

        # Scale concurrency back down dynamically
        with db.write_tx() as wconn:
            jobs_q.set_lane_concurrency(wconn, "thumbs", 1)
            settings_q.patch_settings(wconn, {"performance_profile": "quiet"})

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if (
                supervisor.active_worker_count("thumbs") == 1
                and supervisor.runtime_config.performance_profile == "quiet"
            ):
                break
            time.sleep(0.05)

        assert supervisor.active_worker_count("thumbs") == 1
        assert supervisor.runtime_config.performance_profile == "quiet"
    finally:
        supervisor.stop()
        db.close()


# ---------------------------------------------------------------------------
# Bonus Tests: Proxy LRU Eviction & Linux inotify Headroom Guard
# ---------------------------------------------------------------------------


def test_proxy_lru_eviction_and_inotify_guard(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "lru_lib"
    _create_synthetic_jpeg(lib_root / "a.jpg", size=(640, 480), seed_offset=1)
    _create_synthetic_jpeg(lib_root / "b.jpg", size=(640, 480), seed_offset=2)

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="LRU", root_path=str(lib_root)))

        reconcile_library(db, lib.id, enqueue_downstream=False)
        with db.read_conn() as rconn:
            aids = [int(r["id"]) for r in rconn.execute("SELECT id FROM assets ORDER BY id").fetchall()]

        p_micro = ensure_proxy(db, cfg, aids[0], "micro_320")
        p_loupe = ensure_proxy(db, cfg, aids[0], "loupe_2560")
        p_vlm = ensure_proxy(db, cfg, aids[1], "vlm_1024")
        assert p_micro.is_file() and p_loupe.is_file() and p_vlm.is_file()

        # Cap to just enough for micro_320 so loupe_2560 and vlm_1024 evict first
        micro_size = p_micro.stat().st_size
        evicted = evict_proxy_cache(db, cfg, max_bytes=micro_size + 10)
        assert evicted == 2
        assert p_micro.is_file()
        assert not p_loupe.exists()
        assert not p_vlm.exists()

        # Verify Linux inotify headroom guard degrades cleanly when max_user_watches is too small
        fake_proc = tmp_path / "max_user_watches"
        fake_proc.write_text("128\n", encoding="utf-8")
        ok, limit, required = check_inotify_headroom(50, proc_path=fake_proc)
        if os.name == "posix" and Path("/proc").exists():
            assert ok is False
            assert limit == 128
            assert required == 50 * 2 + 4096

        watcher = LibraryWatcher(db, proc_inotify_path=fake_proc)
        started = watcher.start([(lib.id, lib_root)])
        if os.name == "posix" and Path("/proc").exists():
            assert started is False
            assert watcher.degraded_polling is True
        watcher.stop()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Regression Tests: llama-server Router Idle / Overnight Preset / /slots / Thinking
# ---------------------------------------------------------------------------


def test_vlm_router_idle_zero_loaded_fast_overnight_and_slots_handling(tmp_path: Path) -> None:
    from mirrormere.worker.handlers.vlm_local import (
        VlmTransientError,
        _check_slots_busy,
        _extract_json_content,
        _select_vision_model,
    )

    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "router_lib"
    _create_synthetic_jpeg(lib_root / "photo_a.jpg", seed_offset=11)
    _create_synthetic_jpeg(lib_root / "photo_b.jpg", seed_offset=12)

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="Router", root_path=str(lib_root)))

        reconcile_library(db, lib.id, enqueue_downstream=False)
        with db.read_conn() as rconn:
            aids = [int(r["id"]) for r in rconn.execute("SELECT id FROM assets ORDER BY id").fetchall()]

        # 1. Router mode with 0 loaded models (unloaded + sleeping after sleep-idle-seconds=600)
        #    + fast_overnight preset + /slots returning HTTP 400 without ?model=
        calls_idle: list[dict[str, Any]] = []

        def _idle_router_handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            calls_idle.append(
                {
                    "path": path,
                    "query": str(request.url.query),
                    "body": json.loads(request.content.decode("utf-8")) if request.content else None,
                }
            )
            if path == "/v1/models":
                return httpx.Response(
                    200,
                    json={
                        "object": "list",
                        "data": [
                            {
                                "id": "granite-4.2-8b",
                                "status": {"value": "unloaded"},
                                "architecture": {"input_modalities": ["text"]},
                            },
                            {
                                "id": "qwen/qwen3.5-4b",
                                "status": {"value": "unloaded"},
                                "architecture": {"input_modalities": ["text", "image"]},
                            },
                            {
                                "id": "qwen/qwen4-35b-a3b",
                                "status": {"value": "sleeping"},
                                "architecture": {"input_modalities": ["text", "image", "video"]},
                            },
                        ],
                    },
                )
            if path == "/slots":
                return httpx.Response(
                    400,
                    json={"error": {"code": 400, "message": "model name is missing from the request"}},
                )
            if path == "/v1/chat/completions":
                return httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {
                                    "role": "assistant",
                                    "content": json.dumps(
                                        _sample_vlm_payload(scene_summary="Tagged on idle router")
                                    ),
                                },
                            }
                        ],
                        "usage": {"prompt_tokens": 180, "completion_tokens": 110},
                    },
                )
            return httpx.Response(404)

        with db.write_tx() as wconn:
            settings_q.patch_settings(
                wconn,
                {
                    "vlm_backfill_policy": "fast_overnight",
                    "vlm_backfill_model": "qwen/qwen3.5-4b",
                    "vlm_pinned_model": "qwen/qwen3.5-4b",
                    "vlm_allow_model_swap": "true",
                },
            )
            jobs_q.enqueue_job(
                wconn,
                lane="vlm_local",
                job_type="vlm_tag",
                dedupe_key=f"vlm_idle:{aids[0]}",
                asset_id=aids[0],
            )

        idle_client = httpx.Client(transport=httpx.MockTransport(_idle_router_handler))
        try:
            assert run_worker_once(db, cfg, lanes=("vlm_local",), max_jobs=1, http_client=idle_client) == 1
        finally:
            idle_client.close()

        # Verify /slots was skipped when 0 models were loaded, and chat/completions disabled thinking
        assert not any(c["path"] == "/slots" for c in calls_idle)
        chat_call = next(c for c in calls_idle if c["path"] == "/v1/chat/completions")
        assert chat_call["body"]["model"] == "qwen/qwen3.5-4b"
        assert chat_call["body"]["chat_template_kwargs"] == {"enable_thinking": False}
        assert chat_call["body"]["max_tokens"] >= 1536

        with db.read_conn() as rconn:
            detail = assets_q.get_asset_detail(rconn, aids[0])
            assert detail is not None and detail.vlm is not None
            assert detail.vlm.model_id == "qwen/qwen3.5-4b"
            assert detail.vlm.scene_summary == "Tagged on idle router"

        # 2. Router mode with another model currently loaded:
        #    - /slots without ?model= returns 400 -> retries /slots?model=<already_loaded_model> (NOT unloaded!)
        #    - fast_overnight + allow_model_swap=true still selects qwen/qwen3.5-4b
        calls_loaded: list[dict[str, Any]] = []

        def _loaded_router_handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            calls_loaded.append({"path": path, "query": str(request.url.query)})
            if path == "/v1/models":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "id": "qwen/qwen4-35b-a3b",
                                "status": {"value": "loaded"},
                                "architecture": {"input_modalities": ["text", "image"]},
                            },
                            {
                                "id": "qwen/qwen3.5-4b",
                                "status": {"value": "unloaded"},
                                "architecture": {"input_modalities": ["text", "image"]},
                            },
                        ]
                    },
                )
            if path == "/slots":
                if request.url.params.get("model") == "qwen/qwen4-35b-a3b":
                    return httpx.Response(200, json=[{"id": 0, "is_processing": False}])
                return httpx.Response(400, json={"error": {"message": "model name is missing"}})
            if path == "/v1/chat/completions":
                return httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "message": {
                                    "content": "<think>brief thought</think>\n"
                                    + json.dumps(_sample_vlm_payload(scene_summary="Swapped cleanly"))
                                }
                            }
                        ]
                    },
                )
            return httpx.Response(404)

        with db.write_tx() as wconn:
            jobs_q.enqueue_job(
                wconn,
                lane="vlm_local",
                job_type="vlm_tag",
                dedupe_key=f"vlm_swap:{aids[1]}",
                asset_id=aids[1],
            )

        loaded_client = httpx.Client(transport=httpx.MockTransport(_loaded_router_handler))
        try:
            assert run_worker_once(db, cfg, lanes=("vlm_local",), max_jobs=1, http_client=loaded_client) == 1
        finally:
            loaded_client.close()

        slot_calls = [c for c in calls_loaded if c["path"] == "/slots"]
        assert any("model=qwen%2Fqwen4-35b-a3b" in c["query"] for c in slot_calls)
        assert not any("qwen3.5-4b" in c["query"] for c in slot_calls)

        with db.read_conn() as rconn:
            detail_b = assets_q.get_asset_detail(rconn, aids[1])
            assert detail_b is not None and detail_b.vlm is not None
            assert detail_b.vlm.model_id == "qwen/qwen3.5-4b"
            assert detail_b.vlm.scene_summary == "Swapped cleanly"

        # 3. Policy matrix unit checks:
        #    (a) prefer_loaded_vision + allow_model_swap=False + 0 loaded models -> wakes vision model (no eviction!)
        from mirrormere.models import LlamaModelInfo, LlamaProbeResponse

        idle_probe = LlamaProbeResponse(
            reachable=True,
            models=[
                LlamaModelInfo(id="granite-4.2-8b", loaded=False, is_vision=False),
                LlamaModelInfo(id="qwen/qwen3.5-4b", loaded=False, is_vision=True),
            ],
        )
        assert (
            _select_vision_model(
                idle_probe,
                policy="prefer_loaded_vision",
                pinned_model="qwen/qwen3.5-4b",
                allow_model_swap=False,
            )
            == "qwen/qwen3.5-4b"
        )

        #    (b) prefer_loaded_vision + allow_model_swap=False + text-only model IS loaded -> strictly refuses!
        text_loaded_probe = LlamaProbeResponse(
            reachable=True,
            models=[
                LlamaModelInfo(id="granite-4.2-8b", loaded=True, is_vision=False),
                LlamaModelInfo(id="qwen/qwen3.5-4b", loaded=False, is_vision=True),
            ],
        )
        try:
            _select_vision_model(
                text_loaded_probe,
                policy="prefer_loaded_vision",
                pinned_model="qwen/qwen3.5-4b",
                allow_model_swap=False,
            )
            raise AssertionError("Expected LLAMA_MODEL_MISMATCH when text-only model is loaded")
        except VlmTransientError as exc:
            assert exc.error_code == "LLAMA_MODEL_MISMATCH"

        # 4. /slots 404 or 400 never trips errors; inline <think> stripping works cleanly
        slots_404_client = httpx.Client(
            transport=httpx.MockTransport(lambda _req: httpx.Response(404))
        )
        try:
            _check_slots_busy("http://127.0.0.1:1234", client=slots_404_client, loaded_models=["m1"])
        finally:
            slots_404_client.close()

        assert _extract_json_content("<think>reasoning</think>\n{\"a\": 1}") == '{"a": 1}'
    finally:
        db.close()
