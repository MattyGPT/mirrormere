"""Comprehensive tests for Phase 1 Worker Scalability, Clustering, LSH, Proxies, Scanner & Resilience."""

from __future__ import annotations

import builtins
import io
import json
import shutil
import struct
import subprocess
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import LibraryCreate, ParametricRecipe, SystemHealthOut
from mirrormere.ops.backup import get_system_health, run_idle_maintenance
from mirrormere.worker.handlers import ask_agent, geo_tagger
from mirrormere.worker.handlers import bursts_dedup as dedup_h
from mirrormere.worker.handlers import faces as faces_h
from mirrormere.worker.handlers import proxies as proxies_h
from mirrormere.worker.handlers import scanner as scanner_h
from mirrormere.worker.handlers import trips as trips_h
from mirrormere.worker.handlers import video_intel as video_h
from mirrormere.worker.handlers.cloud_gemini import CloudJsonResponse
from mirrormere.worker.queue import run_worker_once
from mirrormere.worker.supervisor import (
    BATTERY_GOVERNED_LANES,
    THERMAL_GOVERNED_LANES,
    WorkerSupervisor,
)
from mirrormere.worker.thermals import ThermalSnapshot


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


def _make_jpeg_bytes(
    width: int = 320,
    height: int = 240,
    *,
    color: tuple[int, int, int] = (80, 120, 160),
    textured: bool = True,
) -> bytes:
    img = Image.new("RGB", (width, height), color=color)
    if textured:
        draw = ImageDraw.Draw(img)
        step = 12
        for y in range(0, height, step):
            for x in range(0, width, step):
                if ((x // step) + (y // step)) % 2 == 0:
                    draw.rectangle([x, y, x + 7, y + 7], fill=(225, 200, 170))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _write_jpeg(
    path: Path,
    width: int = 320,
    height: int = 240,
    *,
    color: tuple[int, int, int] = (80, 120, 160),
    textured: bool = True,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_make_jpeg_bytes(width, height, color=color, textured=textured))
    return path


def _unit_vec(seed: int, noise_scale: float = 0.0, base: np.ndarray | None = None) -> np.ndarray:
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal(512).astype(np.float32)
    noise /= np.linalg.norm(noise)
    v = noise if base is None else base.astype(np.float32) + noise * float(noise_scale)
    return (v / np.linalg.norm(v)).astype(np.float32)


def _frontal_landmarks(bx: float, by: float, bw: float, bh: float) -> list[list[float]]:
    return [
        [bx + bw * 0.30, by + bh * 0.38],
        [bx + bw * 0.70, by + bh * 0.38],
        [bx + bw * 0.50, by + bh * 0.58],
        [bx + bw * 0.35, by + bh * 0.78],
        [bx + bw * 0.65, by + bh * 0.78],
    ]


def _insert_asset(
    conn: Any,
    library_id: int,
    rel_path: str,
    *,
    captured_at_utc: str = "2025-07-10T12:00:00.000Z",
    media_type: str = "photo",
    phash_64: int | None = None,
    dhash_64: int | None = None,
    rating: int = 0,
    file_size: int = 150_000,
    mtime_ns: int = 1_700_000_000_000_000_000,
) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1)
    mime = "video/mp4" if media_type == "video" else "image/jpeg"
    year = int(captured_at_utc[:4])
    month = int(captured_at_utc[5:7])
    day = int(captured_at_utc[8:10])
    cur = conn.execute(
        """
        INSERT INTO assets (
            library_id, rel_path, dir_path, filename, stem, ext,
            media_type, mime_type, file_size, mtime_ns,
            width, height, aspect_ratio, phash_64, dhash_64, rating,
            captured_at_utc, captured_year, captured_month, captured_day
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 640, 480, 1.3333, ?, ?, ?, ?, ?, ?, ?)
        RETURNING id
        """,
        (
            library_id,
            rel_path,
            dir_path,
            filename,
            stem,
            ext.lower(),
            media_type,
            mime,
            file_size,
            mtime_ns,
            phash_64,
            dhash_64,
            rating,
            captured_at_utc,
            year,
            month,
            day,
        ),
    )
    return int(cur.fetchone()["id"])


# ---------------------------------------------------------------------------
# 1. Face Embeddings Side-Table, Zero Dead vec_face_embeddings Writes,
#    Single-tx Idempotent process_face_detect & 256-Stripe Crop Locks
# ---------------------------------------------------------------------------


def test_face_side_table_single_tx_idempotent_and_striped_crop_locks(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    photos_dir = tmp_path / "photos"
    try:
        photo_path = _write_jpeg(photos_dir / "duo.jpg", 640, 480)
        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn, LibraryCreate(name="Main", root_path=str(photos_dir))
            )
            aid = _insert_asset(
                wconn,
                lib.id,
                "duo.jpg",
                file_size=photo_path.stat().st_size,
                mtime_ns=photo_path.stat().st_mtime_ns,
            )

        # Pre-generate vlm_1024 proxy so we measure process_face_detect's own write_tx count
        proxies_h.ensure_proxy(db, cfg, aid, "vlm_1024")

        v1 = _unit_vec(101)
        v2 = _unit_vec(202)

        class _MockFaceEngine:
            model_id = "test/mock-face"

            def detect_and_embed(self, _rgb: np.ndarray) -> list[faces_h.DetectedFace]:
                return [
                    faces_h.DetectedFace(
                        bbox_x=0.10,
                        bbox_y=0.15,
                        bbox_w=0.25,
                        bbox_h=0.35,
                        landmarks_5pt=_frontal_landmarks(0.10, 0.15, 0.25, 0.35),
                        det_score=0.98,
                        embedding_f32=v1,
                    ),
                    faces_h.DetectedFace(
                        bbox_x=0.60,
                        bbox_y=0.15,
                        bbox_w=0.25,
                        bbox_h=0.35,
                        landmarks_5pt=_frontal_landmarks(0.60, 0.15, 0.25, 0.35),
                        det_score=0.97,
                        embedding_f32=v2,
                    ),
                ]

        write_tx_calls = 0
        real_write_tx = db.write_tx

        @contextmanager
        def _counting_write_tx() -> Any:
            nonlocal write_tx_calls
            write_tx_calls += 1
            with real_write_tx() as conn:
                yield conn

        db.write_tx = _counting_write_tx  # type: ignore[method-assign]

        res1 = faces_h.process_face_detect(
            db, cfg, aid, face_engine=_MockFaceEngine(), enqueue_downstream=True
        )
        assert res1["faces_detected"] == 2
        assert write_tx_calls == 1  # Strictly ONE single write_tx() per photo!

        with db.read_conn() as rconn:
            vec_cnt = int(rconn.execute("SELECT COUNT(*) FROM vec_face_embeddings").fetchone()[0])
            assert vec_cnt == 0  # Dead write-only vec_face_embeddings is never populated
            emb_rows = rconn.execute(
                "SELECT face_id, length(embedding_f32) AS nbytes FROM face_embeddings ORDER BY face_id ASC"
            ).fetchall()
            assert len(emb_rows) == 2
            assert all(int(r["nbytes"]) == 512 * 4 for r in emb_rows)

        # Retry process_face_detect while unassigned -> idempotent, replaces prior unassigned faces (no dupes!)
        write_tx_calls = 0
        res2 = faces_h.process_face_detect(
            db, cfg, aid, face_engine=_MockFaceEngine(), enqueue_downstream=False
        )
        assert res2["faces_detected"] == 2
        assert write_tx_calls == 1
        with db.read_conn() as rconn:
            total_faces = int(
                rconn.execute("SELECT COUNT(*) FROM face_detections WHERE asset_id = ?", (aid,)).fetchone()[0]
            )
            assert total_faces == 2
            assert int(rconn.execute("SELECT COUNT(*) FROM face_embeddings").fetchone()[0]) == 2
            assert int(rconn.execute("SELECT COUNT(*) FROM vec_face_embeddings").fetchone()[0]) == 0

        # Confirm one face to a Person, then retry process_face_detect -> confirmed face preserved, zero dupes!
        with db.write_tx() as wconn:
            faces_q.assign_face(wconn, res2["face_ids"][0], new_person_name="Alice")
            assert int(wconn.execute("SELECT COUNT(*) FROM vec_face_embeddings").fetchone()[0]) == 0

        res3 = faces_h.process_face_detect(
            db, cfg, aid, face_engine=_MockFaceEngine(), enqueue_downstream=False
        )
        assert res3["faces_detected"] == 1  # Only the unassigned face was re-inserted; Alice was preserved!
        with db.read_conn() as rconn:
            total_faces = int(
                rconn.execute("SELECT COUNT(*) FROM face_detections WHERE asset_id = ?", (aid,)).fetchone()[0]
            )
            assert total_faces == 2

        # Verify fixed 256-stripe crop lock table (no unbounded dict growth)
        assert isinstance(faces_h._CROP_LOCKS, tuple)
        assert len(faces_h._CROP_LOCKS) == 256
        assert faces_h._get_crop_lock(42) is faces_h._get_crop_lock(42 + 256)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 2. HNSW Face Clustering (usearch, n >= 2000) & Same-Photo Cannot-Link
# ---------------------------------------------------------------------------


def test_hnsw_knn_graph_2100_faces_cannot_link_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rng = np.random.default_rng(77)
    n_people = 100
    per_person = 21  # n = 2100 >= HNSW_KNN_THRESHOLD (2000)
    n_total = n_people * per_person

    bases = rng.standard_normal((n_people, 512)).astype(np.float32)
    bases /= np.linalg.norm(bases, axis=1, keepdims=True)

    vecs = np.empty((n_total, 512), dtype=np.float32)
    asset_ids: list[int] = []
    true_person: list[int] = []

    idx = 0
    for p in range(n_people):
        for k in range(per_person):
            noise = rng.standard_normal(512).astype(np.float32)
            noise /= np.linalg.norm(noise)
            v = bases[p] + noise * np.float32(0.22)
            vecs[idx] = v / np.linalg.norm(v)
            # Deliberately put person p's first face and person (p+1)'s first face in the SAME photo
            # AND put two faces of the SAME identity into shared_photo_id=999999 to stress cannot-link!
            if p == 0 and k in (0, 1):
                asset_ids.append(999_999)
            else:
                asset_ids.append(10_000 + idx)
            true_person.append(p)
            idx += 1

    t0 = time.perf_counter()
    adj = faces_h._build_knn_graph(
        vecs,
        asset_ids,
        sim_threshold=0.65,
        k_neighbors=15,
    )
    elapsed_s = time.perf_counter() - t0
    assert elapsed_s < 10.0  # HNSW O(N log N) finishes in <1s on 2100 faces

    # Verify strict direct same-photo mutual exclusion in kNN graph
    for i, neighbors in enumerate(adj):
        for j, weight in neighbors:
            assert asset_ids[i] != asset_ids[j]
            assert weight >= 0.65 * 0.65 - 1e-4

    # Verify transitive same-photo cannot-link invariant in Chinese Whispers
    labels = faces_h._run_chinese_whispers(adj, asset_ids, max_iterations=25, seed=42)
    assert labels[0] != labels[1]  # Identical-identity faces in asset 999_999 MUST NOT merge!

    clusters_by_label: dict[int, list[int]] = {}
    for i, lbl in enumerate(labels):
        clusters_by_label.setdefault(lbl, []).append(i)
    for members in clusters_by_label.values():
        member_assets = [asset_ids[i] for i in members]
        assert len(member_assets) == len(set(member_assets))

    # High recall across all 100 identities
    large_clusters = [m for m in clusters_by_label.values() if len(m) >= 15]
    assert len(large_clusters) >= 95

    # Verify graceful fallback to exact NumPy GEMM when usearch is unavailable
    real_import = builtins.__import__

    def _block_usearch(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "usearch" or name.startswith("usearch."):
            raise ImportError("mocked usearch unavailable")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_usearch)
    small_vecs = vecs[:40]
    small_assets = asset_ids[:40]
    fallback_adj = faces_h._build_knn_graph(
        small_vecs, small_assets, sim_threshold=0.65, k_neighbors=10, hnsw_threshold=10
    )
    assert len(fallback_adj) == 40
    assert any(len(nbrs) > 0 for nbrs in fallback_adj)
    # Cannot-link still strictly holds on fallback
    for i, nbrs in enumerate(fallback_adj):
        for j, _ in nbrs:
            assert small_assets[i] != small_assets[j]


# ---------------------------------------------------------------------------
# 3. 8x8-Bit Multi-Band LSH Recall & Overcrowded Bucket Guard
# ---------------------------------------------------------------------------


def _to_signed_i64(val: int) -> int:
    v = val & 0xFFFFFFFFFFFFFFFF
    return v - (1 << 64) if v >= (1 << 63) else v


def test_lsh_8x8_recall_and_blank_frame_bucket_guard(tmp_path: Path) -> None:
    db, _ = _make_env(tmp_path)
    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos"))
            )
            rng = np.random.default_rng(1234)

            # 1. 25 pairs at Hamming distance 7 with bits spread across ALL 4 16-bit bands
            # (4x16-bit LSH had 0% recall here; 8x8-bit guarantees 100% recall!)
            d7_pairs: list[tuple[int, int]] = []
            for idx in range(25):
                base_u64 = int(rng.integers(1, (1 << 63) - 1, dtype=np.int64)) & 0xFFFFFFFFFFFFFFFF
                # Flip 1 bit in each of 7 distinct 8-bit bands (leaves 1 band intact, hits ALL 4 16-bit bands!)
                flip_mask = 0
                for b in range(7):
                    flip_mask |= 1 << (b * 8 + (idx % 8))
                other_u64 = base_u64 ^ flip_mask
                assert dedup_h.hamming_distance_64(base_u64, other_u64) == 7

                a1 = _insert_asset(
                    wconn, lib.id, f"d7_{idx}_a.jpg", phash_64=_to_signed_i64(base_u64)
                )
                a2 = _insert_asset(
                    wconn, lib.id, f"d7_{idx}_b.jpg", phash_64=_to_signed_i64(other_u64)
                )
                d7_pairs.append((min(a1, a2), max(a1, a2)))

            # 2. 40 pairs at Hamming distance 10 with random bit positions (expect >85% / ~94.6% recall)
            d10_pairs: list[tuple[int, int]] = []
            for idx in range(40):
                base_u64 = int(rng.integers(1, (1 << 63) - 1, dtype=np.int64)) & 0xFFFFFFFFFFFFFFFF
                bits = rng.choice(64, size=10, replace=False)
                flip_mask = 0
                for bit in bits:
                    flip_mask |= 1 << int(bit)
                other_u64 = base_u64 ^ flip_mask
                a1 = _insert_asset(
                    wconn, lib.id, f"d10_{idx}_a.jpg", phash_64=_to_signed_i64(base_u64)
                )
                a2 = _insert_asset(
                    wconn, lib.id, f"d10_{idx}_b.jpg", phash_64=_to_signed_i64(other_u64)
                )
                d10_pairs.append((min(a1, a2), max(a1, a2)))

            # 3. 300 uniform blank/black frames sharing identical phash_64=0 (exceeds max_bucket_size=250)
            for idx in range(300):
                _insert_asset(wconn, lib.id, f"blank_{idx:03d}.jpg", phash_64=0)

        t0 = time.perf_counter()
        res = dedup_h.recompute_duplicates_and_bursts(
            db, library_id=lib.id, near_dup_threshold=10
        )
        elapsed_s = time.perf_counter() - t0
        assert elapsed_s < 2.0  # Bucket cardinality guard prevents 44,850-pair quadratic blowup!

        with db.read_conn() as rconn:
            found_pairs = {
                (
                    min(int(r["primary_asset_id"]), int(r["secondary_asset_id"])),
                    max(int(r["primary_asset_id"]), int(r["secondary_asset_id"])),
                )
                for r in rconn.execute(
                    "SELECT primary_asset_id, secondary_asset_id FROM asset_pairs WHERE pair_type = 'near_duplicate'"
                ).fetchall()
            }

        # 100% recall on all 25 Hamming-distance-7 pairs
        d7_hits = sum(1 for p in d7_pairs if p in found_pairs)
        assert d7_hits == 25

        # High recall (>85%, theoretical 94.6%) on Hamming-distance-10 pairs
        d10_hits = sum(1 for p in d10_pairs if p in found_pairs)
        assert d10_hits >= 34

        # Blank frames were guarded (no 44,850 pair explosion!)
        assert res["near_duplicates"] < 200
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 4. Bokeh-Safe Sharpness, luma_hist_16, grid_1280, Striped Locks & Edited Proxies
# ---------------------------------------------------------------------------


def test_bokeh_sharpness_luma_hist_grid1280_and_edited_proxy_rebake(tmp_path: Path) -> None:
    # Striped 256-lock table
    assert isinstance(proxies_h._GENERATION_LOCKS, tuple)
    assert len(proxies_h._GENERATION_LOCKS) == 256
    assert "grid_1280" in proxies_h.PROXY_TIERS
    assert proxies_h.PROXY_TIERS["grid_1280"].max_edge == 1280
    assert proxies_h.PROXY_TIERS["grid_1280"].quality == 82

    # Bokeh portrait: 88% creamy smooth bokeh + 12% crisp textured subject in center
    bokeh_img = Image.new("RGB", (512, 512), (105, 120, 110))
    draw = ImageDraw.Draw(bokeh_img)
    for y in range(208, 296, 4):
        for x in range(208, 296, 4):
            fill = (210, 185, 165) if ((x // 4 + y // 4) % 2 == 0) else (55, 45, 40)
            draw.rectangle([x, y, x + 3, y + 3], fill=fill)
    bokeh_buf = io.BytesIO()
    bokeh_img.save(bokeh_buf, format="PNG")
    bokeh_bytes = bokeh_buf.getvalue()

    # Uniformly blurry image
    blur_img = bokeh_img.filter(ImageFilter.GaussianBlur(radius=12))
    blur_buf = io.BytesIO()
    blur_img.save(blur_buf, format="PNG")
    blur_bytes = blur_buf.getvalue()

    bokeh_sharp = proxies_h.compute_sharpness_score_from_bytes(bokeh_bytes)
    blur_sharp = proxies_h.compute_sharpness_score_from_bytes(blur_bytes)
    assert bokeh_sharp > 50.0
    assert blur_sharp < 8.0

    bokeh_q = proxies_h.compute_pixel_quality_from_bytes(bokeh_bytes, sharpness_score=bokeh_sharp)
    blur_q = proxies_h.compute_pixel_quality_from_bytes(blur_bytes, sharpness_score=blur_sharp)
    assert bokeh_q["quality_issue"] != "blurry"
    assert blur_q["quality_issue"] == "blurry"

    # Full proxy generation -> luma_hist_16 + grid_1280 + edit_proxy_gen re-bake
    db, cfg = _make_env(tmp_path)
    photos_dir = tmp_path / "photos"
    try:
        src_path = _write_jpeg(photos_dir / "portrait.jpg", 1600, 1200, color=(70, 80, 90))
        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn, LibraryCreate(name="Main", root_path=str(photos_dir))
            )
            aid = _insert_asset(
                wconn,
                lib.id,
                "portrait.jpg",
                file_size=src_path.stat().st_size,
                mtime_ns=src_path.stat().st_mtime_ns,
            )

        p_micro = proxies_h.ensure_proxy(db, cfg, aid, "micro_320")
        p_1280 = proxies_h.ensure_proxy(db, cfg, aid, "grid_1280")
        assert p_micro.is_file()
        assert p_1280.is_file()
        with Image.open(p_1280) as im1280:
            assert max(im1280.size) == 1280

        with db.read_conn() as rconn:
            row = rconn.execute(
                "SELECT luma_hist_16, edit_proxy_rev FROM assets WHERE id = ?", (aid,)
            ).fetchone()
            assert row["luma_hist_16"] is not None
            hist_blob = bytes(row["luma_hist_16"])
            assert len(hist_blob) == 16
            assert int(np.frombuffer(hist_blob, dtype=np.uint8).sum()) >= 240
            assert int(row["edit_proxy_rev"]) == 0

        # Save a visible ParametricRecipe (90° rotation + exposure lift) and enqueue edit_proxy_gen
        with db.write_tx() as wconn:
            edits_q.save_edit_stack(
                wconn,
                aid,
                ParametricRecipe(exposure_ev=1.5, rotation_90=90),
            )
            jobs_q.enqueue_job(
                wconn,
                lane="thumbs",
                job_type="edit_proxy_gen",
                dedupe_key=f"edit_proxy_gen:{aid}:1",
                priority=50,
                asset_id=aid,
                payload={"asset_id": aid},
            )

        ran = run_worker_once(db, cfg, lanes=("thumbs",))
        assert ran == 1

        # Verify proxies were rotated (height > width after 90° on 1600x1200) and edit_proxy_rev bumped
        with Image.open(cfg.proxies_dir / proxies_h.proxy_rel_path(aid, "grid_640")) as im640:
            assert im640.height > im640.width
        with Image.open(cfg.proxies_dir / proxies_h.proxy_rel_path(aid, "loupe_2560")) as im2560:
            assert im2560.height > im2560.width

        with db.read_conn() as rconn:
            rev = int(rconn.execute("SELECT edit_proxy_rev FROM assets WHERE id = ?", (aid,)).fetchone()[0])
            assert rev == 1
            ev = rconn.execute(
                "SELECT event_name, payload_json FROM event_journal WHERE event_name = 'asset_updated' ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            assert ev is not None
            payload = json.loads(ev["payload_json"])
            assert payload["asset_id"] == aid
            assert payload["edit_proxy_rev"] == 1
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 5. Chunked NAS Scanner, Deferred SHA-256 (>4 MiB), Android Motion Photos,
#    O(1) Watchdog Pairing & Dynamic Watch Reload + Network Mount Polling
# ---------------------------------------------------------------------------


def _make_android_motion_photo_v2(path: Path) -> int:
    """Create a synthetic Pixel MotionPhoto v2 JPEG with XMP Item:Length + embedded ftypmp42 trailer."""
    base_jpeg = _make_jpeg_bytes(160, 120)
    mp4_trailer = (
        struct.pack(">I", 24)
        + b"ftypmp42"
        + struct.pack(">I", 0)
        + b"mp42isom"
        + struct.pack(">I", 16)
        + b"mdat"
        + b"\x00" * 8
    )
    xmp = (
        b"http://ns.adobe.com/xap/1.0/\x00"
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        b'<rdf:Description GCamera:MotionPhoto="1" GCamera:MotionPhotoVersion="1">'
        b"<Container:Directory><rdf:Seq>"
        b'<rdf:li><Container:Item Item:Semantic="Primary" Item:Mime="image/jpeg"/></rdf:li>'
        + f'<rdf:li><Container:Item Item:Semantic="MotionPhoto" Item:Mime="video/mp4" Item:Length="{len(mp4_trailer)}"/></rdf:li>'.encode()
        + b"</rdf:Seq></Container:Directory>"
        b"</rdf:Description></rdf:RDF></x:xmpmeta>"
    )
    app1 = b"\xff\xe1" + struct.pack(">H", len(xmp) + 2) + xmp
    jpeg_with_xmp = base_jpeg[:2] + app1 + base_jpeg[2:]
    expected_offset = len(jpeg_with_xmp)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(jpeg_with_xmp + mp4_trailer)
    return expected_offset


def _make_samsung_motion_photo(path: Path) -> int:
    """Create a synthetic Samsung Motion Photo JPEG with MotionPhoto_Data + embedded ftypisom trailer."""
    base_jpeg = _make_jpeg_bytes(160, 120)
    marker = b"MotionPhoto_Data"
    mp4_trailer = (
        struct.pack(">I", 20)
        + b"ftypisom"
        + struct.pack(">I", 512)
        + b"isom"
        + struct.pack(">I", 16)
        + b"moov"
        + b"\x00" * 8
    )
    expected_offset = len(base_jpeg) + len(marker)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(base_jpeg + marker + mp4_trailer)
    return expected_offset


def test_chunked_nas_scanner_motion_photos_o1_pairing_and_network_watcher(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, cfg = _make_env(tmp_path)
    photos_dir = tmp_path / "nas_photos"
    try:
        # 12 small JPEGs + 1 large (>4 MiB) JPEG + 2 Android Motion Photos = 15 files
        for idx in range(12):
            _write_jpeg(photos_dir / f"small_{idx:02d}.jpg", 120, 90)

        large_jpg = photos_dir / "large_5mb.jpg"
        small_bytes = _make_jpeg_bytes(160, 120)
        # Pad between SOI and EOI to > 4 MiB so sync sha256 is deferred to hash_compute
        large_jpg.write_bytes(small_bytes[:-2] + (b"\x00" * (4 * 1024 * 1024 + 4096)) + b"\xff\xd9")

        pixel_path = photos_dir / "PXL_20250710_120000.MP.jpg"
        expected_pixel_offset = _make_android_motion_photo_v2(pixel_path)

        samsung_path = photos_dir / "20250710_120500_samsung.jpg"
        expected_samsung_offset = _make_samsung_motion_photo(samsung_path)

        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn, LibraryCreate(name="NAS", root_path=str(photos_dir))
            )

        # Count write_tx calls during reconcile_library with commit_chunk_size=5
        write_tx_calls = 0
        real_write_tx = db.write_tx

        @contextmanager
        def _counting_write_tx() -> Any:
            nonlocal write_tx_calls
            write_tx_calls += 1
            with real_write_tx() as conn:
                yield conn

        db.write_tx = _counting_write_tx  # type: ignore[method-assign]
        summary = scanner_h.reconcile_library(
            db, lib.id, enqueue_downstream=True, commit_chunk_size=5
        )
        db.write_tx = real_write_tx  # type: ignore[method-assign]

        assert summary.files_added == 15
        # 15 new files / chunk 5 = 3 insert tx + scan_run start + available + finalization >= 5 tx
        assert write_tx_calls >= 5

        with db.read_conn() as rconn:
            # Verify scan_progress journal events recorded
            prog_rows = rconn.execute(
                "SELECT payload_json FROM event_journal WHERE event_name = 'scan_progress' ORDER BY seq ASC"
            ).fetchall()
            statuses = [json.loads(r["payload_json"])["status"] for r in prog_rows]
            assert "running" in statuses
            assert statuses[-1] == "completed"

            # Verify tiny files have sync sha256 while >4 MiB file deferred to hash_compute
            small_row = rconn.execute(
                "SELECT sha256, motion_photo_offset FROM assets WHERE filename = 'small_00.jpg'"
            ).fetchone()
            assert small_row["sha256"] is not None
            assert small_row["motion_photo_offset"] is None

            large_row = rconn.execute(
                "SELECT id, sha256 FROM assets WHERE filename = 'large_5mb.jpg'"
            ).fetchone()
            assert large_row["sha256"] is None
            hc_job = rconn.execute(
                "SELECT status FROM jobs WHERE job_type = 'hash_compute' AND asset_id = ?",
                (int(large_row["id"]),),
            ).fetchone()
            assert hc_job is not None and hc_job["status"] == "queued"

            # Verify Android Motion Photo byte offsets
            pxl_off = rconn.execute(
                "SELECT motion_photo_offset FROM assets WHERE filename = 'PXL_20250710_120000.MP.jpg'"
            ).fetchone()["motion_photo_offset"]
            assert int(pxl_off) == expected_pixel_offset

            sam_off = rconn.execute(
                "SELECT motion_photo_offset FROM assets WHERE filename = '20250710_120500_samsung.jpg'"
            ).fetchone()["motion_photo_offset"]
            assert int(sam_off) == expected_samsung_offset

        # Verify O(1) stem-scoped pairing in ingest_single_path (must NOT call detect_pairs_for_library!)
        def _forbid_full_library_pair(*_args: Any, **_kwargs: Any) -> int:
            raise AssertionError("ingest_single_path must not call O(N) detect_pairs_for_library!")

        monkeypatch.setattr(scanner_h, "detect_pairs_for_library", _forbid_full_library_pair)
        raw_p = photos_dir / "IMG_9000.ARW"
        jpg_p = photos_dir / "IMG_9000.JPG"
        raw_p.write_bytes(b"FAKE_RAW_DATA" * 100)
        _write_jpeg(jpg_p, 160, 120)

        raw_id = scanner_h.ingest_single_path(db, lib.id, raw_p, enqueue_downstream=False)
        jpg_id = scanner_h.ingest_single_path(db, lib.id, jpg_p, enqueue_downstream=False)
        assert raw_id is not None and jpg_id is not None
        with db.read_conn() as rconn:
            pair = rconn.execute(
                """
                SELECT primary_asset_id, secondary_asset_id, pair_type
                FROM asset_pairs
                WHERE primary_asset_id = ? AND secondary_asset_id = ?
                """,
                (raw_id, jpg_id),
            ).fetchone()
            assert pair is not None and pair["pair_type"] == "raw_jpeg"

        # Verify SMB/CIFS/NFS network mount detection, dynamic LibraryWatcher.sync_libraries,
        # and WorkerSupervisor periodic polling on network mounts & degraded inotify!
        nas_dir = tmp_path / "mnt_smb_photos"
        nas_dir.mkdir()
        local_dir2 = tmp_path / "local_lib2"
        local_dir2.mkdir()
        fake_mounts = tmp_path / "proc_mounts"
        fake_mounts.write_text(
            f"/dev/nvme0n1p2 / ext4 rw,relatime 0 0\n"
            f"//192.168.1.10/photos {nas_dir.resolve()} cifs rw,relatime 0 0\n",
            encoding="utf-8",
        )
        assert scanner_h.is_network_mount(nas_dir, proc_mounts_path=fake_mounts) is True
        assert scanner_h.is_network_mount(local_dir2, proc_mounts_path=fake_mounts) is False

        with db.write_tx() as wconn:
            nas_lib = libs_q.create_library(
                wconn, LibraryCreate(name="SMB NAS", root_path=str(nas_dir))
            )

        watcher = scanner_h.LibraryWatcher(db, proc_mounts_path=fake_mounts)
        started = watcher.start()
        try:
            assert started is True
            assert nas_lib.id in watcher.network_libraries
            assert lib.id in watcher._watched_libraries
            assert watcher.libraries_requiring_polling() == [nas_lib.id]

            # Add a new local library dynamically and sync_libraries()
            with db.write_tx() as wconn:
                lib2 = libs_q.create_library(
                    wconn, LibraryCreate(name="Local 2", root_path=str(local_dir2))
                )
            sync_res = watcher.sync_libraries()
            assert lib2.id in sync_res["added"]
            assert lib2.id in watcher._watched_libraries
            assert nas_lib.id in sync_res["network_libraries"]
        finally:
            watcher.stop()

        # WorkerSupervisor periodic poll enqueues scan_dir for network-mounted library
        sup = WorkerSupervisor(
            db,
            cfg,
            enable_watchers=False,
            apply_nice=False,
            watcher_proc_mounts_path=fake_mounts,
        )
        sup._watcher = scanner_h.LibraryWatcher(db, proc_mounts_path=fake_mounts)
        sup._watcher.start()
        try:
            polled = sup.poll_degraded_or_network_libraries_once()
            assert polled == [nas_lib.id]
            with db.read_conn() as rconn:
                job = rconn.execute(
                    "SELECT job_type, payload_json FROM jobs WHERE dedupe_key = ?",
                    (f"scan_dir:{nas_lib.id}",),
                ).fetchone()
                assert job is not None
                assert json.loads(job["payload_json"])["trigger_source"] == "periodic"
        finally:
            sup._watcher.stop()
    finally:
        db.close()


def test_reconcile_library_normalizes_trigger_sources(tmp_path: Path) -> None:
    """Verify canonical and legacy scan trigger_source values never violate scan_runs CHECK constraint."""
    db, _cfg = _make_env(tmp_path)
    try:
        lib_dir = tmp_path / "photos"
        lib_dir.mkdir()
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="Photos", root_path=str(lib_dir)))
        for raw_trigger in ("periodic", "periodic_poll", "mobile_upload", "mobile_chunked_upload"):
            summary = scanner_h.reconcile_library(db, lib.id, trigger_source=raw_trigger)
            assert summary.library_id == lib.id
        with db.read_conn() as rconn:
            rows = rconn.execute(
                "SELECT trigger_source FROM scan_runs WHERE library_id = ? ORDER BY id ASC",
                (lib.id,),
            ).fetchall()
        assert [str(r["trigger_source"]) for r in rows] == [
            "periodic",
            "periodic",
            "watcher_reconcile",
            "watcher_reconcile",
        ]
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 6. Browser-Universal 720p H.264/AAC Faststart Video Proxy
# ---------------------------------------------------------------------------


def test_video_proxy_faststart_720p_h264_and_auto_enqueue(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not installed")

    db, cfg = _make_env(tmp_path)
    photos_dir = tmp_path / "photos"
    photos_dir.mkdir()
    try:
        clip_path = photos_dir / "clip_4k.mov"
        proc = subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc=duration=1:size=1440x810:rate=15",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=1",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                str(clip_path),
            ],
            capture_output=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")

        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn, LibraryCreate(name="Main", root_path=str(photos_dir))
            )
            vid = _insert_asset(
                wconn,
                lib.id,
                "clip_4k.mov",
                media_type="video",
                file_size=clip_path.stat().st_size,
                mtime_ns=clip_path.stat().st_mtime_ns,
            )

        # generate_proxies_for_asset auto-enqueues video_proxy for top-level videos
        proxies_h.generate_proxies_for_asset(db, cfg, vid, tiers=("micro_320",))
        with db.read_conn() as rconn:
            vp_job = rconn.execute(
                "SELECT lane, status FROM jobs WHERE job_type = 'video_proxy' AND asset_id = ?",
                (vid,),
            ).fetchone()
            assert vp_job is not None and vp_job["status"] == "queued"

        # Execute via queue dispatcher
        ran = run_worker_once(db, cfg, lanes=("thumbs",))
        assert ran >= 1

        expected_rel = video_h.video_proxy_rel_path(vid)
        proxy_file = cfg.cache_dir / "video_proxies" / expected_rel
        assert proxy_file.is_file() and proxy_file.stat().st_size > 1000

        # Verify faststart (moov atom appears before mdat atom)
        raw_mp4 = proxy_file.read_bytes()
        assert raw_mp4.find(b"moov") != -1
        assert raw_mp4.find(b"mdat") != -1
        assert raw_mp4.find(b"moov") < raw_mp4.find(b"mdat")

        # Verify ffprobe reports H.264 video <= 720p
        ffprobe = shutil.which("ffprobe")
        if ffprobe:
            probe = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=codec_name,width,height",
                    "-of",
                    "json",
                    str(proxy_file),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            assert probe.returncode == 0
            stream = json.loads(probe.stdout)["streams"][0]
            assert stream["codec_name"] == "h264"
            assert int(stream["height"]) <= 720

        with db.read_conn() as rconn:
            rel_in_db = rconn.execute(
                "SELECT video_proxy_rel_path FROM assets WHERE id = ?", (vid,)
            ).fetchone()["video_proxy_rel_path"]
            assert rel_in_db == expected_rel

        # Verify royalty-free VP9/Opus WebM proxy generation (for Linux Vivaldi/Chromium without H.264)
        webm_res = video_h.generate_video_proxy(db, cfg, vid, fmt="webm")
        assert webm_res["skipped"] is False
        webm_rel = video_h.video_proxy_rel_path(vid, fmt="webm")
        assert webm_res["video_proxy_rel_path"] == webm_rel
        webm_file = cfg.cache_dir / "video_proxies" / webm_rel
        assert webm_file.is_file() and webm_file.stat().st_size > 1000
        if ffprobe:
            probe_webm = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=codec_name,height",
                    "-of",
                    "json",
                    str(webm_file),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            assert probe_webm.returncode == 0
            wstream = json.loads(probe_webm.stdout)["streams"][0]
            assert wstream["codec_name"] == "vp9"
            assert int(wstream["height"]) <= 720
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 7. Multi-Stop Story Trips (No 50 km Shattering) + Non-GPS Mirrorless Photos
# ---------------------------------------------------------------------------


def _insert_geo_asset(
    conn: Any,
    library_id: int,
    rel_path: str,
    captured_at_utc: str,
    *,
    lat: float | None,
    lon: float | None,
    country: str | None = None,
    region: str | None = None,
    city: str | None = None,
    rating: int = 0,
) -> int:
    aid = _insert_asset(conn, library_id, rel_path, captured_at_utc=captured_at_utc, rating=rating)
    if lat is not None and lon is not None:
        conn.execute(
            """
            INSERT INTO asset_metadata (asset_id, gps_lat, gps_lon, raw_exif_json, extractor_version)
            VALUES (?, ?, ?, '{}', 'test')
            """,
            (aid, lat, lon),
        )
        conn.execute(
            """
            INSERT INTO asset_locations (
                asset_id, resolved_lat, resolved_lon,
                country_name, admin1_name, city_name, display_path, source
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'exif_gps')
            """,
            (
                aid,
                lat,
                lon,
                country,
                region,
                city,
                " > ".join(p for p in (country, region, city) if p),
            ),
        )
    return aid


def test_multi_stop_story_trip_and_non_gps_mirrorless_inclusion(tmp_path: Path) -> None:
    db, _ = _make_env(tmp_path)
    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos"))
            )
            # Home base: Pittsburgh (8 distinct days)
            for d in range(1, 9):
                _insert_geo_asset(
                    wconn,
                    lib.id,
                    f"home/h_{d}.jpg",
                    f"2025-05-0{d}T14:00:00.000Z",
                    lat=40.4406,
                    lon=-79.9959,
                    country="United States",
                    region="Pennsylvania",
                    city="Pittsburgh",
                )

            # Multi-stop Japan journey (Tokyo -> Kyoto ~370km -> Osaka ~45km, continuous <48h gaps)
            tokyo_ids = [
                _insert_geo_asset(
                    wconn,
                    lib.id,
                    f"japan/tokyo_{i}.jpg",
                    f"2025-06-01T{10 + i}:00:00.000Z",
                    lat=35.6762,
                    lon=139.6503,
                    country="Japan",
                    city="Tokyo",
                )
                for i in range(3)
            ]
            kyoto_ids = [
                _insert_geo_asset(
                    wconn,
                    lib.id,
                    f"japan/kyoto_{i}.jpg",
                    f"2025-06-02T{10 + i}:00:00.000Z",
                    lat=35.0116,
                    lon=135.7681,
                    country="Japan",
                    city="Kyoto",
                )
                for i in range(3)
            ]
            osaka_ids = [
                _insert_geo_asset(
                    wconn,
                    lib.id,
                    f"japan/osaka_{i}.jpg",
                    f"2025-06-03T{10 + i}:00:00.000Z",
                    lat=34.6937,
                    lon=135.5023,
                    country="Japan",
                    city="Osaka",
                )
                for i in range(3)
            ]
            # 2 non-GPS Sony mirrorless photos taken during the Japan trip!
            mirrorless_ids = [
                _insert_geo_asset(
                    wconn,
                    lib.id,
                    "japan/A7CR_001.jpg",
                    "2025-06-02T15:30:00.000Z",
                    lat=None,
                    lon=None,
                    rating=5,
                ),
                _insert_geo_asset(
                    wconn,
                    lib.id,
                    "japan/A7CR_002.jpg",
                    "2025-06-03T08:15:00.000Z",
                    lat=None,
                    lon=None,
                ),
            ]

            # Return home briefly (within 24h!) -> MUST close Japan trip and start separate Denver trip
            _insert_geo_asset(
                wconn,
                lib.id,
                "home/back_home.jpg",
                "2025-06-04T09:00:00.000Z",
                lat=40.4406,
                lon=-79.9959,
                country="United States",
                region="Pennsylvania",
                city="Pittsburgh",
            )

            # Separate Trip 2: Denver (within 36h of Japan end, separated by return-home photo!)
            for i in range(5):
                _insert_geo_asset(
                    wconn,
                    lib.id,
                    f"denver/d_{i}.jpg",
                    f"2025-06-05T{10 + i}:00:00.000Z",
                    lat=39.7392,
                    lon=-104.9903,
                    country="United States",
                    region="Colorado",
                    city="Denver",
                )

        trips = trips_h.detect_trips(db, library_id=lib.id, min_photos=5, gap_hours=48.0)
        assert len(trips) == 2

        japan_trip = next(t for t in trips if "Tokyo" in t.name)
        denver_trip = next(t for t in trips if "Denver" in t.name)

        # Japan did NOT shatter into 3 trips and includes all 9 geotagged + 2 non-GPS mirrorless = 11 photos!
        assert japan_trip.asset_count == len(tokyo_ids) + len(kyoto_ids) + len(osaka_ids) + len(mirrorless_ids)
        assert "Tokyo → Kyoto → Osaka" in (japan_trip.description or "")
        assert japan_trip.trip_location_label == "Tokyo → Kyoto → Osaka"
        # Highest-rated mirrorless photo became cover!
        with db.read_conn() as rconn:
            cover_id = int(
                rconn.execute(
                    "SELECT cover_asset_id FROM collections WHERE id = ?", (japan_trip.id,)
                ).fetchone()["cover_asset_id"]
            )
            assert cover_id == mirrorless_ids[0]
        assert denver_trip.asset_count == 5
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 8. Ask Stop-Words, Cloud Geo Budget/Ledger, Canary Guardrails,
#    Crash-Safe pause_reason, New Job Types & Idle Maintenance (psutil + prune)
# ---------------------------------------------------------------------------


def test_ask_stopwords_cloud_geo_budget_and_canary_guardrails(tmp_path: Path) -> None:
    # 1. Ask stop-words & captured_tz_offset_min
    for keep_word in (
        "receipt",
        "receipts",
        "document",
        "documents",
        "screenshot",
        "screenshots",
        "videos",
        "video",
        "favorites",
        "favorite",
    ):
        assert keep_word not in ask_agent._STOP_WORDS
    assert "a.captured_tz_offset_min" in ask_agent._ASSET_HYDRATE_SELECT

    db, cfg = _make_env(tmp_path)
    photos_dir = tmp_path / "photos"
    try:
        p = _write_jpeg(photos_dir / "paris.jpg", 320, 240)
        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn, LibraryCreate(name="Main", root_path=str(photos_dir))
            )
            aid = _insert_asset(
                wconn,
                lib.id,
                "paris.jpg",
                file_size=p.stat().st_size,
                mtime_ns=p.stat().st_mtime_ns,
            )

        class _MockGeoTransport:
            calls = 0

            def generate_json(self, **_kwargs: Any) -> CloudJsonResponse:
                self.calls += 1
                return CloudJsonResponse(
                    data={
                        "found": True,
                        "place_name": "Louvre",
                        "city": "Paris",
                        "country": "France",
                        "lat": 48.8606,
                        "lon": 2.3376,
                        "confidence": 0.92,
                        "reasoning": "Glass pyramid.",
                        "clues": ["Louvre pyramid"],
                    },
                    input_tokens=800,
                    output_tokens=100,
                )

        transport = _MockGeoTransport()

        # 2a. Budget = $0.00 -> blocked BEFORE calling transport + logged to ai_usage_ledger!
        with db.write_tx() as wconn:
            settings_q.patch_settings(wconn, {"cloud_monthly_budget_usd": "0.00"})
        with pytest.raises(RuntimeError, match="budget exceeded"):
            geo_tagger.run_cloud_geo_recommendation(
                db, cfg, asset_ids=[aid], transport=transport
            )
        assert transport.calls == 0
        with db.read_conn() as rconn:
            blocked = rconn.execute(
                "SELECT status, approval_id, operation_type FROM ai_usage_ledger WHERE operation_type = 'cloud_geo_locate'"
            ).fetchall()
            assert len(blocked) == 1
            assert blocked[0]["status"] == "blocked_budget"
            assert blocked[0]["approval_id"] is not None

        # 2b. Budget = $25.00 -> succeeds and records succeeded row with valid approval_id!
        with db.write_tx() as wconn:
            settings_q.patch_settings(wconn, {"cloud_monthly_budget_usd": "25.00"})
        geo_res = geo_tagger.run_cloud_geo_recommendation(
            db, cfg, asset_ids=[aid], transport=transport
        )
        assert geo_res["found"] is True
        assert transport.calls == 1
        with db.read_conn() as rconn:
            ok_rows = rconn.execute(
                "SELECT status, approval_id, estimated_cost_usd FROM ai_usage_ledger WHERE operation_type = 'cloud_geo_locate' AND status = 'succeeded'"
            ).fetchall()
            assert len(ok_rows) == 1
            assert ok_rows[0]["approval_id"] is not None
            assert float(ok_rows[0]["estimated_cost_usd"]) > 0.0

        # 3. Step 3b half_open canary claim enforces offline_mode & ai_approvals guardrails!
        now_ms = jobs_q.current_time_ms()
        with db.write_tx() as wconn:
            # Create an EXPIRED approval + queued cloud_optin job, put lane in open circuit ready for canary
            exp_ap = wconn.execute(
                """
                INSERT INTO ai_approvals (
                    scope_type, operation_type, provider, model_id,
                    asset_count, asset_ids_json, estimated_cost_usd, max_budget_usd,
                    status, expires_at
                )
                VALUES ('asset', 'cloud_vlm_tag', 'gemini', 'gemini-4-neon', 1, ?, 0.01, 1.0,
                        'approved', '2020-01-01T00:00:00.000Z')
                RETURNING id
                """,
                (json.dumps([aid]),),
            ).fetchone()["id"]
            jobs_q.enqueue_job(
                wconn,
                lane="cloud_optin",
                job_type="cloud_vlm_tag",
                dedupe_key=f"cloud_vlm_tag:expired:{aid}",
                asset_id=aid,
                approval_id=int(exp_ap),
            )
            wconn.execute(
                """
                UPDATE pipeline_lanes
                SET state = 'paused_circuit_breaker',
                    circuit_state = 'open',
                    circuit_open_until = ?
                WHERE lane = 'cloud_optin'
                """,
                (now_ms - 1000,),
            )
            # Expired approval MUST NOT be claimed as a canary, and circuit must revert to 'open'!
            claimed_exp = jobs_q.claim_job(
                wconn, lane="cloud_optin", worker_id="w1", now_ms=now_ms
            )
            assert claimed_exp is None
            cs = wconn.execute(
                "SELECT circuit_state FROM pipeline_lanes WHERE lane = 'cloud_optin'"
            ).fetchone()["circuit_state"]
            assert cs == "open"

            # Now create a VALID approval, enable offline_mode -> canary MUST STILL be blocked!
            valid_ap = wconn.execute(
                """
                INSERT INTO ai_approvals (
                    scope_type, operation_type, provider, model_id,
                    asset_count, asset_ids_json, estimated_cost_usd, max_budget_usd,
                    status, expires_at
                )
                VALUES ('asset', 'cloud_vlm_tag', 'gemini', 'gemini-4-neon', 1, ?, 0.01, 1.0,
                        'approved', '2099-01-01T00:00:00.000Z')
                RETURNING id
                """,
                (json.dumps([aid]),),
            ).fetchone()["id"]
            jobs_q.enqueue_job(
                wconn,
                lane="cloud_optin",
                job_type="cloud_vlm_tag",
                dedupe_key=f"cloud_vlm_tag:valid:{aid}",
                asset_id=aid,
                approval_id=int(valid_ap),
            )
            # Set offline_mode='true' directly in app_settings while lane is still in paused_circuit_breaker
            # (simulates race where circuit breaker opened right as offline_mode toggled!)
            wconn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value_json) VALUES ('offline_mode', 'true')"
            )
            claimed_off = jobs_q.claim_job(
                wconn, lane="cloud_optin", worker_id="w1", now_ms=now_ms
            )
            assert claimed_off is None

            # Disable offline_mode -> valid approval IS claimed as canary!
            wconn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value_json) VALUES ('offline_mode', 'false')"
            )
            claimed_ok = jobs_q.claim_job(
                wconn, lane="cloud_optin", worker_id="w1", now_ms=now_ms
            )
            assert claimed_ok is not None
            assert claimed_ok["is_canary"] is True
            assert int(claimed_ok["approval_id"]) == int(valid_ap)
    finally:
        db.close()


def test_crash_safe_pause_reason_queue_dispatch_prune_and_psutil(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    try:
        # 1. User manually pauses ocr_cpu; thermal & battery throttle other heavy lanes
        with db.write_tx() as wconn:
            jobs_q.pause_lane(wconn, "ocr_cpu")
            row_user = wconn.execute(
                "SELECT state, pause_reason FROM pipeline_lanes WHERE lane = 'ocr_cpu'"
            ).fetchone()
            assert row_user["state"] == "paused_user"
            assert row_user["pause_reason"] == "user"

        hot_snap = ThermalSnapshot(
            cpu_temp_c=90.0, gpu_temp_c=88.0, nvme_temp_c=42.0, max_compute_temp_c=90.0
        )
        bat_health = SystemHealthOut(
            on_ac_power=False, battery_pct=45, disk_free_gib=100.0, ram_used_pct=40.0, warnings=[]
        )
        sup1 = WorkerSupervisor(
            db,
            cfg,
            enable_watchers=False,
            apply_nice=False,
            health_provider=lambda: bat_health,
            thermal_provider=lambda: hot_snap,
        )
        # Trigger thermal throttle (2 debounce ticks)
        sup1.check_thermals_once(now=10.0)
        st = sup1.check_thermals_once(now=15.0)
        assert st.state == "throttled"

        with db.read_conn() as rconn:
            reasons = {
                str(r["lane"]): (str(r["state"]), str(r["pause_reason"]))
                for r in rconn.execute("SELECT lane, state, pause_reason FROM pipeline_lanes").fetchall()
            }
        assert reasons["ocr_cpu"] == ("paused_user", "user")  # User pause NEVER overwritten!
        for lane in set(THERMAL_GOVERNED_LANES) - {"ocr_cpu"}:
            assert reasons[lane] == ("paused_user", "thermal")

        # Simulate hard crash (DO NOT call sup1.stop()!) + also set a lane to 'battery' pause
        with db.write_tx() as wconn:
            wconn.execute(
                "UPDATE pipeline_lanes SET pause_reason = 'battery' WHERE lane = 'audio_cpu'"
            )

        # Fresh WorkerSupervisor startup recovers ALL thermal/battery lanes while preserving user pause!
        ac_health = SystemHealthOut(
            on_ac_power=True, battery_pct=100, disk_free_gib=100.0, ram_used_pct=40.0, warnings=[]
        )
        sup2 = WorkerSupervisor(
            db,
            cfg,
            lanes=("ingest_fast", "thumbs"),
            enable_watchers=False,
            apply_nice=False,
            health_provider=lambda: ac_health,
            thermal_provider=lambda: ThermalSnapshot(cpu_temp_c=55.0, max_compute_temp_c=55.0),
        )
        hook_called = [0]
        sup2.register_idle_eviction_hook(lambda: hook_called.__setitem__(0, hook_called[0] + 1))

        sup2.start()
        try:
            with db.read_conn() as rconn:
                after = {
                    str(r["lane"]): (str(r["state"]), str(r["pause_reason"]))
                    for r in rconn.execute("SELECT lane, state, pause_reason FROM pipeline_lanes").fetchall()
                }
            assert after["ocr_cpu"] == ("paused_user", "user")
            for lane in set(BATTERY_GOVERNED_LANES) - {"ocr_cpu"}:
                assert after[lane] == ("running", "none")

            # Test idle model-cache eviction hook + prune_old_jobs inside run_idle_maintenance_if_idle
            old_ts = (datetime.now(UTC) - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            fresh_ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            with db.write_tx() as wconn:
                wconn.execute(
                    """
                    INSERT INTO jobs (lane, job_type, dedupe_key, status, completed_at, updated_at)
                    VALUES
                        ('thumbs', 'thumb_gen', 'old_done:1', 'succeeded', ?, ?),
                        ('thumbs', 'thumb_gen', 'old_cancel:1', 'cancelled', ?, ?),
                        ('thumbs', 'thumb_gen', 'recent_done:1', 'succeeded', ?, ?),
                        ('thumbs', 'thumb_gen', 'old_dlq:1', 'dead_letter', NULL, ?)
                    """,
                    (old_ts, old_ts, old_ts, old_ts, fresh_ts, fresh_ts, old_ts),
                )

            maint = sup2.run_idle_maintenance_if_idle()
            assert maint is not None
            assert maint["pruned_jobs"] == 2
            assert hook_called[0] == 1
            with db.read_conn() as rconn:
                rem_keys = {
                    str(r["dedupe_key"])
                    for r in rconn.execute("SELECT dedupe_key FROM jobs").fetchall()
                }
            assert rem_keys == {"recent_done:1", "old_dlq:1"}
        finally:
            sup2.stop()

        # Verify standalone run_idle_maintenance + psutil get_system_health
        maint2 = run_idle_maintenance(db)
        assert maint2["optimized"] is True
        assert maint2["pruned_jobs"] == 0
        sys_health = get_system_health(cfg)
        assert 0.0 <= sys_health.ram_used_pct <= 100.0
        assert isinstance(sys_health.on_ac_power, bool)

        # Verify queue.py dispatches raw_ai_denoise (emitting denoise_progress + asset_updated) & sd_import
        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos"))
            )
            aid = _insert_asset(wconn, lib.id, "iso6400.arw")
            jobs_q.enqueue_job(
                wconn,
                lane="thumbs",
                job_type="raw_ai_denoise",
                dedupe_key=f"raw_ai_denoise:{aid}",
                asset_id=aid,
                payload={"asset_id": aid, "model_id": "rawnind-utnet2-bayer", "device": "cpu"},
            )
            jobs_q.enqueue_job(
                wconn,
                lane="ingest_fast",
                job_type="sd_import",
                dedupe_key="sd_import:card1",
                payload={"source_dir": "/media/SD/DCIM", "target_library_id": lib.id},
            )

        calls: list[tuple[str, Any]] = []
        ran = run_worker_once(
            db,
            cfg,
            lanes=("ingest_fast", "thumbs"),
            raw_denoiser=lambda _db, _cfg, a_id, **kw: (
                calls.append(("denoise", (a_id, kw))) or {"model_id": kw["model_id"], "elapsed_ms": 42}
            ),
            sd_importer=lambda _db, _cfg, req: calls.append(("sd_import", req)),
        )
        assert ran == 2
        assert any(tag == "denoise" for tag, _ in calls)
        assert any(tag == "sd_import" for tag, _ in calls)

        with db.read_conn() as rconn:
            denoise_events = [
                json.loads(r["payload_json"])
                for r in rconn.execute(
                    "SELECT payload_json FROM event_journal WHERE event_name = 'denoise_progress' ORDER BY seq ASC"
                ).fetchall()
            ]
            assert [e["status"] for e in denoise_events] == ["running", "succeeded"]
            assert denoise_events[-1]["elapsed_ms"] == 42
    finally:
        db.close()
