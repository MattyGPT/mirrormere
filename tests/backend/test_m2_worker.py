"""Comprehensive synthetic tests for Milestone 2 worker features:
CPU semantic embeddings, sharpness/dedup/bursts, exact-dup VLM skip, and offline Trip detection.

Zero access to ~/photos: all tests use temporary synthetic fixtures in pytest tmp_path.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import httpx
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import collections as collections_q
from mirrormere.db.queries import dedup_bursts as dedup_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import search as search_q
from mirrormere.models import AssetUpdateRequest, LibraryCreate
from mirrormere.worker.handlers.bursts_dedup import (
    hamming_distance_64,
    recompute_duplicates_and_bursts,
)
from mirrormere.worker.handlers.embeddings import (
    EMBEDDING_DIM,
    embed_query_text,
    process_text_embed,
)
from mirrormere.worker.handlers.metadata import ExifToolPool, extract_metadata
from mirrormere.worker.handlers.proxies import ensure_proxy
from mirrormere.worker.handlers.scanner import reconcile_library
from mirrormere.worker.handlers.trips import detect_trips
from mirrormere.worker.handlers.vlm_local import process_vlm_tag
from mirrormere.worker.queue import run_worker_once

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_env(tmp_path: Path) -> tuple[Database, BootstrapConfig]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    res = db.migrate()
    assert 2 in res.applied_versions
    return db, cfg


def _deterministic_embedder(call_log: list[str] | None = None):
    """Fast deterministic offline 384-d bag-of-words hash embedder for unit tests."""

    def _embed(text: str) -> np.ndarray:
        if call_log is not None:
            call_log.append(text)
        vec = np.zeros(EMBEDDING_DIM, dtype=np.float32)
        for token in text.lower().split():
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "little") % EMBEDDING_DIM
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign
        norm = float(np.linalg.norm(vec))
        if norm > 0.0:
            vec /= norm
        else:
            vec[0] = 1.0
        return vec

    return _embed


def _draw_detailed_scene(
    size: tuple[int, int] = (480, 360),
    *,
    blur_radius: float = 0.0,
    shift_x: int = 0,
) -> Image.Image:
    """Create a rich geometric scene whose sharpness changes dramatically under blur."""
    img = Image.new("RGB", size, color=(32, 64, 110))
    draw = ImageDraw.Draw(img)
    # High-contrast checkerboard + horizon + shapes
    for y in range(20, size[1] - 20, 24):
        for x in range(20, size[0] - 20, 24):
            if ((x // 24) + (y // 24)) % 2 == 0:
                draw.rectangle(
                    [x + shift_x, y, x + 14 + shift_x, y + 14],
                    fill=(235, 220, 180),
                )
    draw.rectangle([80 + shift_x, 90, 220 + shift_x, 260], fill=(210, 75, 55), outline=(255, 255, 255), width=3)
    draw.ellipse([260 + shift_x, 80, 410 + shift_x, 230], fill=(50, 190, 120), outline=(10, 10, 10), width=3)
    if blur_radius > 0.0:
        img = img.filter(ImageFilter.GaussianBlur(radius=blur_radius))
    return img


def _save_jpeg_with_exif(
    path: Path,
    img: Image.Image,
    *,
    date_original: str = "2024:10:12 15:00:00",
    camera_model: str = "ILCE-7M4",
    quality: int = 92,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    exif = Image.Exif()
    exif[0x010F] = "Sony"
    exif[0x0110] = camera_model
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x9003] = date_original
    exif_ifd[0x9011] = "+00:00"
    img.save(path, format="JPEG", quality=quality, exif=exif.tobytes())
    return path


def _insert_geotagged_asset(
    conn,
    library_id: int,
    *,
    rel_path: str,
    captured_at_utc: str,
    lat: float,
    lon: float,
    country: str,
    region: str | None,
    city: str,
    rating: int = 0,
) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1)
    year = int(captured_at_utc[0:4])
    month = int(captured_at_utc[5:7])
    day = int(captured_at_utc[8:10])
    cur = conn.execute(
        """
        INSERT INTO assets (
            library_id, rel_path, dir_path, filename, stem, ext,
            media_type, mime_type, file_size, mtime_ns,
            captured_at_utc, captured_year, captured_month, captured_day, rating
        )
        VALUES (?, ?, ?, ?, ?, ?, 'photo', 'image/jpeg', 12345, 1700000000000000000, ?, ?, ?, ?, ?)
        RETURNING id
        """,
        (library_id, rel_path, dir_path, filename, stem, ext.lower(), captured_at_utc, year, month, day, rating),
    )
    aid = int(cur.fetchone()["id"])
    conn.execute(
        """
        INSERT INTO asset_metadata (
            asset_id, gps_lat, gps_lon, date_source, raw_exif_json, extractor_version
        )
        VALUES (?, ?, ?, 'exif_original', '{}', 'test')
        """,
        (aid, lat, lon),
    )
    parts = [p for p in (country, region, city) if p]
    conn.execute(
        """
        INSERT INTO asset_locations (
            asset_id, country_name, admin1_name, city_name, display_path,
            resolved_lat, resolved_lon, source, confidence
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, 'exif_gps', 1.0)
        """,
        (aid, country, region, city, " > ".join(parts), lat, lon),
    )
    assets_q.sync_asset_search_doc(conn, aid)
    return aid


# ---------------------------------------------------------------------------
# Test 1: Incremental Semantic Re-Embedding (doc_sha256 change detection)
# ---------------------------------------------------------------------------


def test_incremental_text_embed_skips_unchanged_and_updates_on_caption_edit(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "embed_lib"
    img = _draw_detailed_scene()
    _save_jpeg_with_exif(lib_root / "tokyo_rain.jpg", img)

    embed_calls: list[str] = []
    fake_embedder = _deterministic_embedder(embed_calls)

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="Embed", root_path=str(lib_root)))

        reconcile_library(db, lib.id, enqueue_downstream=False)
        with db.read_conn() as rconn:
            aid = int(rconn.execute("SELECT id FROM assets LIMIT 1").fetchone()[0])

        # First embed writes vec_text_embeddings + embedded_doc_sha256
        assert process_text_embed(db, aid, embedder=fake_embedder) is True
        assert len(embed_calls) == 1

        # Re-running with no text change MUST skip cleanly (zero embedder calls)
        assert process_text_embed(db, aid, embedder=fake_embedder) is False
        assert len(embed_calls) == 1

        # Updating user_caption changes doc_sha256 -> enqueuing & running text_embed updates embedding once
        with db.write_tx() as wconn:
            assets_q.update_asset(
                wconn,
                aid,
                AssetUpdateRequest(user_caption="moody rainy neon street in tokyo"),
            )
            jobs_q.enqueue_job(
                wconn,
                lane="ingest_fast",
                job_type="text_embed",
                dedupe_key=f"text_embed:{aid}",
                priority=80,
                asset_id=aid,
            )

        ran = run_worker_once(db, cfg, lanes=("ingest_fast",), embedder=fake_embedder)
        assert ran == 1
        assert len(embed_calls) == 2

        # Second run without edits skips again
        assert process_text_embed(db, aid, embedder=fake_embedder) is False
        assert len(embed_calls) == 2

        # Verify hybrid search finds the embedded caption semantically + by keyword
        qvec = embed_query_text("rainy neon street tokyo", embedder=fake_embedder)
        assert len(qvec) == EMBEDDING_DIM * 4
        with db.read_conn() as rconn:
            res = search_q.hybrid_search(rconn, q="rainy neon street tokyo", query_vector=qvec)
            assert res.mode == "hybrid"
            assert res.total_count == 1
            assert res.items[0].id == aid
            assert res.items[0].semantic_rank == 1
            assert res.items[0].keyword_rank == 1
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Test 2: Exact Duplicates (sha256), Near Duplicates (pHash/dHash), & VLM Skip
# ---------------------------------------------------------------------------


def test_exact_near_duplicates_and_exact_dup_skips_redundant_vlm(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "dedup_lib"

    base_img = _draw_detailed_scene(size=(480, 360))
    orig_path = _save_jpeg_with_exif(
        lib_root / "orig.jpg", base_img, date_original="2024:05:01 10:00:00", quality=95
    )

    # 1. Exact byte-for-byte duplicate
    exact_copy = lib_root / "copy_exact.jpg"
    shutil.copy2(orig_path, exact_copy)

    # 2. Near duplicate: resized + lower JPEG quality (different sha256, near-identical pHash)
    resized_img = base_img.resize((320, 240))
    _save_jpeg_with_exif(
        lib_root / "resized_near.jpg", resized_img, date_original="2024:05:01 10:05:00", quality=75
    )

    # 3. Visually completely different image (should NOT link as duplicate)
    diff_img = Image.new("RGB", (480, 360), color=(240, 240, 240))
    d = ImageDraw.Draw(diff_img)
    d.polygon([(10, 350), (240, 10), (470, 350)], fill=(15, 20, 25))
    _save_jpeg_with_exif(
        lib_root / "different.jpg", diff_img, date_original="2024:05:02 12:00:00"
    )

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="Dedup", root_path=str(lib_root)))

        reconcile_library(db, lib.id, enqueue_downstream=False)
        with db.read_conn() as rconn:
            by_name = {
                str(r["filename"]): int(r["id"])
                for r in rconn.execute("SELECT id, filename FROM assets").fetchall()
            }

        # Generate micro_320 proxies to populate phash_64, dhash_64, and sharpness_score
        for aid in by_name.values():
            ensure_proxy(db, cfg, aid, "micro_320")

        stats = recompute_duplicates_and_bursts(db, library_id=lib.id)
        assert stats["exact_duplicates"] == 1
        assert stats["near_duplicates"] >= 1

        with db.read_conn() as rconn:
            exact_list = dedup_q.list_duplicates(rconn, pair_type="exact")
            assert exact_list.total_count == 1
            exact_pair = exact_list.items[0]
            assert exact_pair.distance == 0.0
            primary_id = exact_pair.primary_asset.id
            secondary_id = exact_pair.secondary_asset.id
            assert {exact_pair.primary_asset.filename, exact_pair.secondary_asset.filename} == {
                "orig.jpg",
                "copy_exact.jpg",
            }

            near_list = dedup_q.list_duplicates(rconn, pair_type="near")
            assert near_list.total_count >= 1
            near_filenames = {
                (p.primary_asset.filename, p.secondary_asset.filename) for p in near_list.items
            }
            assert any("resized_near.jpg" in pair for pair in near_filenames)
            assert all("different.jpg" not in pair for pair in near_filenames)
            assert all(p.distance is not None and p.distance <= 10 for p in near_list.items)

        # Verify exact-duplicate VLM skip: tag primary with mocked llama-server, then try secondary
        vlm_http_calls: list[str] = []

        def _mock_llama(request: httpx.Request) -> httpx.Response:
            vlm_http_calls.append(request.url.path)
            if request.url.path == "/v1/models":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "id": "qwen/qwen4-35b-a3b",
                                "status": {"value": "loaded", "args": ["--mmproj", "m.gguf"]},
                                "architecture": {"input_modalities": ["text", "image"]},
                            }
                        ]
                    },
                )
            if request.url.path == "/slots":
                return httpx.Response(200, json=[{"id": 0, "is_processing": False}])
            if request.url.path == "/v1/chat/completions":
                return httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "scene_summary": "Geometric test pattern",
                                            "tags": ["pattern", "geometric", "test"],
                                            "subjects": ["shapes"],
                                            "setting": "studio",
                                            "lighting": "artificial",
                                            "mood": ["clean"],
                                            "dominant_colors": ["#20406e"],
                                            "quality": {
                                                "sharpness": "sharp",
                                                "exposure": "balanced",
                                                "framing": "strong",
                                                "is_screenshot_or_doc": False,
                                                "aesthetic_tier": 4,
                                            },
                                            "ocr_text": None,
                                            "inferred_location": None,
                                        }
                                    )
                                }
                            }
                        ]
                    },
                )
            return httpx.Response(404)

        client = httpx.Client(transport=httpx.MockTransport(_mock_llama))
        try:
            ann_id = process_vlm_tag(db, cfg, primary_id, http_client=client)
            assert ann_id > 0
            calls_after_primary = len(vlm_http_calls)
            assert calls_after_primary >= 2

            # Secondary exact duplicate MUST skip redundant VLM inference (0 new HTTP calls!)
            skipped = process_vlm_tag(db, cfg, secondary_id, http_client=client)
            assert skipped == 0
            assert len(vlm_http_calls) == calls_after_primary

            # Also verify metadata extraction does not enqueue vlm_tag for secondary exact duplicate
            with ExifToolPool(pool_size=1) as pool:
                extract_metadata(db, cfg, secondary_id, exiftool_pool=pool, enqueue_downstream=True)
            with db.read_conn() as rconn:
                vlm_job = rconn.execute(
                    "SELECT id FROM jobs WHERE asset_id = ? AND job_type = 'vlm_tag'",
                    (secondary_id,),
                ).fetchone()
                assert vlm_job is None
        finally:
            client.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Test 3: 3-Shot Burst Grouping Picks Sharpest Frame & Preserves Manual Pick
# ---------------------------------------------------------------------------


def test_burst_grouping_picks_sharpest_frame_and_preserves_manual_pick(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "burst_lib"

    # 3 rapid frames 1 second apart (same scene, Frame 2 sharp, Frames 1 & 3 blurred)
    _save_jpeg_with_exif(
        lib_root / "BURST_001.jpg",
        _draw_detailed_scene(blur_radius=4.5, shift_x=0),
        date_original="2024:08:10 12:00:01",
    )
    _save_jpeg_with_exif(
        lib_root / "BURST_002.jpg",
        _draw_detailed_scene(blur_radius=0.0, shift_x=2),
        date_original="2024:08:10 12:00:02",
    )
    _save_jpeg_with_exif(
        lib_root / "BURST_003.jpg",
        _draw_detailed_scene(blur_radius=3.5, shift_x=4),
        date_original="2024:08:10 12:00:03",
    )
    # 1 unrelated photo 30 seconds later (must NOT join burst)
    _save_jpeg_with_exif(
        lib_root / "LATER_004.jpg",
        _draw_detailed_scene(blur_radius=0.0, shift_x=0),
        date_original="2024:08:10 12:00:35",
    )

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="Burst", root_path=str(lib_root)))

        reconcile_library(db, lib.id)
        # Drain ingest_fast + thumbs (exif_extract -> thumb_gen -> burst_group + text_embed)
        ran = run_worker_once(
            db,
            cfg,
            lanes=("ingest_fast", "thumbs"),
            embedder=_deterministic_embedder(),
        )
        assert ran >= 8

        with db.read_conn() as rconn:
            rows = {
                str(r["filename"]): dict(r)
                for r in rconn.execute(
                    "SELECT id, filename, dhash_64, sharpness_score, burst_group_id FROM assets"
                ).fetchall()
            }

            b1, b2, b3, later = (
                rows["BURST_001.jpg"],
                rows["BURST_002.jpg"],
                rows["BURST_003.jpg"],
                rows["LATER_004.jpg"],
            )
            # Confirm visual continuity & Laplacian sharpness ranking
            assert hamming_distance_64(b1["dhash_64"], b2["dhash_64"]) <= 16
            assert b2["sharpness_score"] > b1["sharpness_score"]
            assert b2["sharpness_score"] > b3["sharpness_score"]

            # Confirm 3-shot burst grouped and isolated from LATER_004
            bg_id = b1["burst_group_id"]
            assert bg_id is not None
            assert b2["burst_group_id"] == bg_id
            assert b3["burst_group_id"] == bg_id
            assert later["burst_group_id"] is None

            detail = dedup_q.get_burst_group_detail(rconn, bg_id)
            assert detail is not None
            assert detail.group.frame_count == 3
            assert detail.group.best_asset_id == b2["id"]  # Sharpest frame auto-picked!

            # Collapsed timeline shows only 2 cards (burst winner + LATER_004)
            collapsed = assets_q.list_assets(rconn, collapse_bursts=True)
            assert collapsed.total_count == 2
            collapsed_ids = {item.id for item in collapsed.items}
            assert collapsed_ids == {b2["id"], later["id"]}

        # Manually pick BURST_001 and verify recompute preserves user's manual choice
        with db.write_tx() as wconn:
            dedup_q.pick_burst_winner(wconn, bg_id, b1["id"], mark_pick=True)

        recompute_duplicates_and_bursts(db, library_id=lib.id)
        with db.read_conn() as rconn:
            detail_after = dedup_q.get_burst_group_detail(rconn, bg_id)
            assert detail_after is not None
            assert detail_after.group.best_asset_id == b1["id"]
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Test 4: Offline Trip Detector Clusters Multi-Day Away Sequences Idempotently
# ---------------------------------------------------------------------------


def test_offline_trip_detector_clusters_and_is_idempotent(tmp_path: Path) -> None:
    db, _cfg = _make_env(tmp_path)
    lib_root = tmp_path / "trip_lib"
    lib_root.mkdir()

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="Trips", root_path=str(lib_root)))

            # 1. Home cluster: Seattle (8 photos across 4 distinct days)
            home_dates = [
                "2024-09-01T10:00:00Z",
                "2024-09-01T14:00:00Z",
                "2024-09-05T09:00:00Z",
                "2024-09-05T17:00:00Z",
                "2024-09-12T11:00:00Z",
                "2024-09-12T16:00:00Z",
                "2024-09-20T08:00:00Z",
                "2024-09-20T19:00:00Z",
            ]
            for idx, ts in enumerate(home_dates):
                _insert_geotagged_asset(
                    wconn,
                    lib.id,
                    rel_path=f"home/seattle_{idx}.jpg",
                    captured_at_utc=ts,
                    lat=47.6062 + idx * 0.001,
                    lon=-122.3321 + idx * 0.001,
                    country="United States",
                    region="Washington",
                    city="Seattle",
                )

            # 2. Trip 1: Munich, Bavaria (6 photos over 2 consecutive days in Oct 2024)
            munich_dates = [
                "2024-10-10T09:00:00Z",
                "2024-10-10T11:30:00Z",
                "2024-10-10T16:00:00Z",
                "2024-10-11T08:30:00Z",
                "2024-10-11T13:00:00Z",
                "2024-10-11T18:45:00Z",
            ]
            for idx, ts in enumerate(munich_dates):
                _insert_geotagged_asset(
                    wconn,
                    lib.id,
                    rel_path=f"munich/m_{idx}.jpg",
                    captured_at_utc=ts,
                    lat=48.1372 + idx * 0.002,
                    lon=11.5755 + idx * 0.002,
                    country="Germany",
                    region="Bavaria",
                    city="Munich",
                    rating=5 if idx == 2 else 0,
                )

            # 3. Trip 2: Kyoto, Japan (5 photos in Nov 2024, separated by >48h & >50km)
            kyoto_dates = [
                "2024-11-04T07:00:00Z",
                "2024-11-04T12:00:00Z",
                "2024-11-04T17:00:00Z",
                "2024-11-05T09:00:00Z",
                "2024-11-05T14:00:00Z",
            ]
            for idx, ts in enumerate(kyoto_dates):
                _insert_geotagged_asset(
                    wconn,
                    lib.id,
                    rel_path=f"kyoto/k_{idx}.jpg",
                    captured_at_utc=ts,
                    lat=35.0116 + idx * 0.001,
                    lon=135.7681 + idx * 0.001,
                    country="Japan",
                    region=None,
                    city="Kyoto",
                )

            # 4. Small 2-photo stopover (below min_photos=5 -> must NOT become a trip)
            for idx, ts in enumerate(("2024-11-15T10:00:00Z", "2024-11-15T12:00:00Z")):
                _insert_geotagged_asset(
                    wconn,
                    lib.id,
                    rel_path=f"short/s_{idx}.jpg",
                    captured_at_utc=ts,
                    lat=48.8566,
                    lon=2.3522,
                    country="France",
                    region="Ile-de-France",
                    city="Paris",
                )

        # First detection run
        trips1 = detect_trips(db, library_id=lib.id, min_photos=5, gap_hours=48.0, min_distance_km=50.0)
        assert len(trips1) == 2
        titles = {t.name for t in trips1}
        assert "Munich & Bavaria — Oct 2024" in titles
        assert "Kyoto, Japan — Nov 2024" in titles

        by_name = {t.name: t for t in trips1}
        assert by_name["Munich & Bavaria — Oct 2024"].asset_count == 6
        assert by_name["Munich & Bavaria — Oct 2024"].kind == "trip"
        assert by_name["Kyoto, Japan — Nov 2024"].asset_count == 5

        # Second detection run MUST be 100% idempotent (same IDs, same counts, no duplicates)
        trips2 = detect_trips(db, library_id=lib.id, min_photos=5, gap_hours=48.0, min_distance_km=50.0)
        assert len(trips2) == 2
        assert {t.id for t in trips2} == {t.id for t in trips1}

        with db.read_conn() as rconn:
            all_trips = collections_q.list_collections(rconn, kind="trip")
            assert len(all_trips) == 2
    finally:
        db.close()
