"""Sprint 2A End-to-End Integration & Verification Gates:
1. Blink-aware burst keeper selection + FacesZoomStrip data hydration + exclude_blinks filter
2. 3-way RRF search + <12 ms GET /api/assets/{id}/similar (6k BLAS path) + exclude_same_day
3. Offline Map R-tree clustering + Map Lasso bbox Smart Collection + Trip route polyline
4. On-demand POST /api/assets/{id}/ocr immediately searchable via GET /api/search with
   chmod -R a-w source immutability and strict 0 MiB VRAM CPU-only ONNX Runtime verification.

Zero hardcoded user paths; all test artifacts live strictly inside pytest tmp_path.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime as ort
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFilter
from PIL.TiffImagePlugin import IFDRational

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import collections as cols_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import search as search_q
from mirrormere.db.queries import visual_search as visual_q
from mirrormere.models import CollectionCreate, LibraryCreate
from mirrormere.worker.handlers.bursts_dedup import recompute_duplicates_and_bursts
from mirrormere.worker.handlers.faces import (
    BLINK_EAR_THRESHOLD,
    DetectedFace,
    process_face_detect,
)
from mirrormere.worker.handlers.metadata import extract_metadata
from mirrormere.worker.handlers.scanner import reconcile_library
from mirrormere.worker.handlers.visual_embed import (
    CLUTTER_PROMPTS,
    NEGATIVE_AESTHETIC_PROMPTS,
    NON_CLUTTER_PROMPTS,
    POSITIVE_AESTHETIC_PROMPTS,
)
from mirrormere.worker.queue import run_worker_once


def _make_config(tmp_path: Path) -> BootstrapConfig:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    return cfg


def _make_stack(
    tmp_path: Path,
    *,
    query_embedder: Any = None,
    visual_query_embedder: Any = None,
    ocr_engine: Any = None,
) -> tuple[Any, BootstrapConfig, Database]:
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    res = db.migrate(backups_dir=cfg.backups_dir)
    assert 7 in res.applied_versions
    app = create_app(
        config=cfg,
        db=db,
        theme_dir=tmp_path / "no-omarchy-theme",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
        query_embedder=query_embedder,
        visual_query_embedder=visual_query_embedder,
        ocr_engine=ocr_engine,
    )
    return app, cfg, db


def _basis_vec(index: int, dim: int = 512) -> np.ndarray:
    v = np.zeros(dim, dtype=np.float32)
    v[index % dim] = 1.0
    return v


def _unit_vec_bytes(dim: int, axis: int, axis2: int | None = None, w2: float = 0.0) -> bytes:
    v = np.zeros(dim, dtype=np.float32)
    v[axis % dim] = 1.0
    if axis2 is not None and w2 != 0.0:
        v[axis2 % dim] += float(w2)
    norm = float(np.linalg.norm(v))
    if norm > 0.0:
        v /= np.float32(norm)
    return v.tobytes()


def _make_portrait_face_image(
    *,
    eyes_open: bool = True,
    blur_eyes: float = 0.0,
    bg_texture: bool = False,
) -> tuple[np.ndarray, tuple[float, float, float, float], list[list[float]]]:
    w, h = 480, 480
    img = Image.new("RGB", (w, h), color=(70, 85, 105))
    draw = ImageDraw.Draw(img)
    if bg_texture:
        for y in range(0, h, 8):
            for x in range(0, w, 8):
                if ((x // 8) + (y // 8)) % 2 == 0:
                    draw.rectangle([x, y, x + 4, y + 4], fill=(235, 235, 235))
    fx1, fy1, fx2, fy2 = 120, 80, 360, 380
    draw.ellipse([fx1, fy1, fx2, fy2], fill=(205, 175, 150), outline=(140, 110, 90), width=2)
    le_cx, le_cy = 192, 195
    re_cx, re_cy = 288, 195
    if eyes_open:
        for cx, cy in ((le_cx, le_cy), (re_cx, re_cy)):
            draw.ellipse([cx - 22, cy - 12, cx + 22, cy + 12], fill=(248, 248, 248), outline=(45, 35, 30), width=2)
            draw.ellipse([cx - 10, cy - 10, cx + 10, cy + 10], fill=(35, 45, 65))
            draw.ellipse([cx - 5, cy - 5, cx + 5, cy + 5], fill=(10, 10, 10))
            draw.rectangle([cx + 2, cy - 5, cx + 4, cy - 3], fill=(255, 255, 255))
    else:
        for cx, cy in ((le_cx, le_cy), (re_cx, re_cy)):
            draw.line([cx - 22, cy, cx + 22, cy], fill=(85, 65, 55), width=2)
    if blur_eyes > 0.0:
        img = img.filter(ImageFilter.GaussianBlur(radius=blur_eyes))

    bbox = (fx1 / w, fy1 / h, (fx2 - fx1) / w, (fy2 - fy1) / h)
    kps_smile = [
        [le_cx / w, le_cy / h],
        [re_cx / w, re_cy / h],
        [240 / w, 250 / h],
        [182 / w, 315 / h],
        [298 / w, 315 / h],
    ]
    return np.asarray(img, dtype=np.uint8), bbox, kps_smile


def _save_jpeg(
    path: Path,
    rgb: np.ndarray | None = None,
    *,
    size: tuple[int, int] = (480, 360),
    color: tuple[int, int, int] = (60, 100, 150),
    gps: tuple[float, float] | None = None,
    dt_original: str = "2025:08:15 14:30:00",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.fromarray(rgb, mode="RGB") if rgb is not None else Image.new("RGB", size, color=color)
    exif = Image.Exif()
    exif[0x010F] = "Fujifilm"
    exif[0x0110] = "X-T5"
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x9003] = dt_original
    if gps is not None:
        lat, lon = gps
        lat_abs, lon_abs = abs(lat), abs(lon)
        lat_d = int(lat_abs)
        lat_m = int((lat_abs - lat_d) * 60)
        lat_s = ((lat_abs - lat_d) * 60 - lat_m) * 60
        lon_d = int(lon_abs)
        lon_m = int((lon_abs - lon_d) * 60)
        lon_s = ((lon_abs - lon_d) * 60 - lon_m) * 60
        gps_ifd = exif.get_ifd(0x8825)
        gps_ifd[1] = "N" if lat >= 0 else "S"
        gps_ifd[2] = (IFDRational(lat_d, 1), IFDRational(lat_m, 1), IFDRational(int(round(lat_s * 100)), 100))
        gps_ifd[3] = "E" if lon >= 0 else "W"
        gps_ifd[4] = (IFDRational(lon_d, 1), IFDRational(lon_m, 1), IFDRational(int(round(lon_s * 100)), 100))
    img.save(path, format="JPEG", quality=92, exif=exif.tobytes())
    return path


def _chmod_tree_readonly(root: Path) -> None:
    for dirpath, _dirnames, filenames in os.walk(root, topdown=False):
        dp = Path(dirpath)
        for fn in filenames:
            (dp / fn).chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        dp.chmod(stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)


def _chmod_tree_writable(root: Path) -> None:
    for dirpath, _dirnames, filenames in os.walk(root, topdown=True):
        dp = Path(dirpath)
        dp.chmod(0o755)
        for fn in filenames:
            (dp / fn).chmod(0o644)


class _StaticFaceEngine:
    model_id = "test/s2a_e2e_face_engine"

    def __init__(self, bbox: tuple[float, float, float, float], kps: list[list[float]]) -> None:
        self._bbox = bbox
        self._kps = kps
        self._emb = _basis_vec(3, 512)

    def detect_and_embed(self, rgb_image: np.ndarray) -> list[DetectedFace]:
        _ = rgb_image
        return [
            DetectedFace(
                bbox_x=self._bbox[0],
                bbox_y=self._bbox[1],
                bbox_w=self._bbox[2],
                bbox_h=self._bbox[3],
                landmarks_5pt=self._kps,
                det_score=0.97,
                embedding_f32=self._emb,
            )
        ]


# ---------------------------------------------------------------------------
# Gate 1: Blink-aware burst keeper selection + FacesZoomStrip data hydration
# ---------------------------------------------------------------------------


def test_s2a_e2e_gate1_blink_burst_keeper_and_faces_zoom_hydration(tmp_path: Path) -> None:
    app, cfg, db = _make_stack(tmp_path)
    try:
        lib_root = tmp_path / "burst_e2e"
        blink_rgb, bbox, kps_smile = _make_portrait_face_image(eyes_open=False, bg_texture=True)
        sharp_rgb, _, _ = _make_portrait_face_image(eyes_open=True, blur_eyes=0.0)
        blur_rgb, _, _ = _make_portrait_face_image(eyes_open=True, blur_eyes=5.0)

        _save_jpeg(lib_root / "BURST_001_blink.jpg", blink_rgb, dt_original="2025:09:10 12:00:01")
        _save_jpeg(lib_root / "BURST_002_sharp.jpg", sharp_rgb, dt_original="2025:09:10 12:00:02")
        _save_jpeg(lib_root / "BURST_003_blur.jpg", blur_rgb, dt_original="2025:09:10 12:00:03")

        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="BurstE2E", root_path=str(lib_root)))

        reconcile_library(db, lib.id)
        run_worker_once(db, cfg, lanes=("ingest_fast", "thumbs"), max_jobs=100)

        with db.read_conn() as rconn:
            rows = rconn.execute(
                "SELECT id, filename FROM assets WHERE library_id = ? ORDER BY filename ASC",
                (lib.id,),
            ).fetchall()
        by_name = {str(r["filename"]): int(r["id"]) for r in rows}
        a_blink = by_name["BURST_001_blink.jpg"]
        a_sharp = by_name["BURST_002_sharp.jpg"]
        a_blur = by_name["BURST_003_blur.jpg"]

        # Deterministic burst grouping with blinker having highest whole-frame Laplacian
        with db.write_tx() as wconn:
            wconn.execute("UPDATE assets SET dhash_64 = 777777 WHERE library_id = ?", (lib.id,))
            wconn.execute("UPDATE assets SET sharpness_score = 980.0 WHERE id = ?", (a_blink,))
            wconn.execute("UPDATE assets SET sharpness_score = 190.0 WHERE id = ?", (a_sharp,))
            wconn.execute("UPDATE assets SET sharpness_score = 310.0 WHERE id = ?", (a_blur,))

        engine = _StaticFaceEngine(bbox, kps_smile)
        for aid in (a_blink, a_sharp, a_blur):
            process_face_detect(db, cfg, aid, face_engine=engine, enqueue_downstream=False)

        stats = recompute_duplicates_and_bursts(db, library_id=lib.id)
        assert stats["burst_groups"] == 1

        with db.read_conn() as rconn:
            bg_id = int(
                rconn.execute("SELECT id FROM burst_groups WHERE library_id = ?", (lib.id,)).fetchone()["id"]
            )

        with TestClient(app) as client:
            # Burst keeper must be the sharp non-blinking frame
            r_burst = client.get(f"/api/bursts/{bg_id}")
            assert r_burst.status_code == 200
            burst_data = r_burst.json()
            assert burst_data["group"]["best_asset_id"] == a_sharp

            # Asset detail & /faces endpoints hydrate all FacesZoomStrip fields
            r_sharp_detail = client.get(f"/api/assets/{a_sharp}")
            assert r_sharp_detail.status_code == 200
            sharp_detail = r_sharp_detail.json()
            assert sharp_detail["has_blinking_face"] is False
            assert len(sharp_detail["faces"]) == 1
            f_sharp = sharp_detail["faces"][0]
            assert f_sharp["is_blinking"] is False
            assert f_sharp["ear_min"] >= BLINK_EAR_THRESHOLD
            assert f_sharp["eye_sharpness"] >= 25.0
            assert f_sharp["smile_score"] >= 0.5
            assert f_sharp["crop_url"].startswith("/media/face/")

            r_blink_faces = client.get(f"/api/assets/{a_blink}/faces")
            assert r_blink_faces.status_code == 200
            f_blink = r_blink_faces.json()["faces"][0]
            assert f_blink["is_blinking"] is True
            assert f_blink["ear_min"] < BLINK_EAR_THRESHOLD

            # exclude_blinks hides blinking shot in timeline
            r_clean = client.get("/api/assets", params={"exclude_blinks": "true"})
            assert r_clean.status_code == 200
            clean_ids = {it["id"] for it in r_clean.json()["items"]}
            assert a_blink not in clean_ids
            assert {a_sharp, a_blur}.issubset(clean_ids)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Gate 2: 3-Way RRF Search + <12 ms GET /api/assets/{id}/similar (6k BLAS)
# ---------------------------------------------------------------------------


def test_s2a_e2e_gate2_three_way_rrf_and_sub_12ms_similar_search(tmp_path: Path) -> None:
    search_q.clear_vector_cache()
    visual_q.clear_visual_vector_cache()

    def fake_text_embedder(prompt: str) -> np.ndarray:
        if prompt in POSITIVE_AESTHETIC_PROMPTS or prompt in NON_CLUTTER_PROMPTS:
            return _basis_vec(0, 512)
        if prompt in NEGATIVE_AESTHETIC_PROMPTS:
            return _basis_vec(1, 512)
        if prompt in CLUTTER_PROMPTS:
            return _basis_vec(2, 512)
        return _basis_vec(0, 512)

    q_text_384 = _unit_vec_bytes(384, 7)
    q_vis_512 = _basis_vec(0, 512).tobytes()

    app, cfg, db = _make_stack(
        tmp_path,
        query_embedder=lambda _q: q_text_384,
        visual_query_embedder=lambda _q: q_vis_512,
    )
    try:
        lib_root = tmp_path / "rrf_lib"
        _save_jpeg(lib_root / "2025/golden_coast.jpg", color=(220, 150, 80), dt_original="2025:07:10 18:00:00")
        _save_jpeg(lib_root / "2025/golden_same_day.jpg", color=(215, 145, 75), dt_original="2025:07:10 18:05:00")
        _save_jpeg(lib_root / "2024/golden_other_year.jpg", color=(210, 140, 70), dt_original="2024:08:20 19:00:00")
        _save_jpeg(lib_root / "2025/receipt_clutter.jpg", color=(245, 245, 245), dt_original="2025:07:11 09:00:00")

        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="RrfLib", root_path=str(lib_root)))

        reconcile_library(db, lib.id)
        run_worker_once(db, cfg, lanes=("ingest_fast", "thumbs"), max_jobs=100)

        with db.read_conn() as rconn:
            rows = rconn.execute(
                "SELECT id, filename FROM assets WHERE library_id = ?", (lib.id,)
            ).fetchall()
        by_name = {str(r["filename"]): int(r["id"]) for r in rows}
        a_coast = by_name["golden_coast.jpg"]
        a_same = by_name["golden_same_day.jpg"]
        a_other = by_name["golden_other_year.jpg"]
        a_clutter = by_name["receipt_clutter.jpg"]

        def fake_image_embedder(proxy_path: Path) -> np.ndarray:
            stem = proxy_path.stem
            if stem == str(a_clutter):
                return _basis_vec(2, 512)
            if stem == str(a_same):
                v = _basis_vec(0, 512)
                v[10] = 0.05
                return v
            if stem == str(a_other):
                v = _basis_vec(0, 512)
                v[11] = 0.12
                return v
            return _basis_vec(0, 512)

        ran = run_worker_once(
            db,
            cfg,
            lanes=("visual_embed_cpu",),
            visual_image_embedder=fake_image_embedder,
            visual_text_embedder=fake_text_embedder,
        )
        assert ran == 4

        # Add caption + text embedding for a_coast so it scores across all 3 RRF signals
        with db.write_tx() as wconn:
            wconn.execute(
                "UPDATE assets SET user_caption = 'Golden coast sunset panorama' WHERE id = ?",
                (a_coast,),
            )
            assets_q.sync_asset_search_doc(wconn, a_coast)
            search_q.upsert_text_embedding(
                wconn,
                asset_id=a_coast,
                model_id="BAAI/bge-small-en-v1.5",
                vector_bytes=q_text_384,
                doc_sha256="coast_sha",
                captured_year=2025,
                library_id=lib.id,
            )

        with TestClient(app) as client:
            r_rrf = client.get(
                "/api/search",
                params={
                    "q": "golden coast sunset",
                    "mode": "hybrid",
                    "min_aesthetic": 8.0,
                    "exclude_clutter": "true",
                },
            )
            assert r_rrf.status_code == 200
            rrf_body = r_rrf.json()
            assert rrf_body["items"][0]["id"] == a_coast
            assert rrf_body["items"][0]["keyword_rank"] == 1
            assert rrf_body["items"][0]["semantic_rank"] == 1
            assert rrf_body["items"][0]["visual_rank"] is not None
            assert all(it["id"] != a_clutter for it in rrf_body["items"])

        # Seed 5,500 synthetic visual embeddings (crossing 5,000 BLAS threshold) and verify <12 ms similar query
        rng = np.random.default_rng(2026)
        bulk_vecs = rng.standard_normal((5500, 512)).astype(np.float32)
        # Keep bulk vectors orthogonal to dim 0 so our real test assets stay top-ranked
        bulk_vecs[:, 0] = 0.0
        bulk_vecs /= np.linalg.norm(bulk_vecs, axis=1, keepdims=True)
        with db.write_tx() as wconn:
            wconn.executemany(
                """
                INSERT INTO vec_image_embeddings (asset_id, library_id, captured_year, media_type, embedding)
                VALUES (?, ?, ?, 'photo', ?)
                """,
                [
                    (100_000 + i, lib.id, 2020 + (i % 6), bulk_vecs[i].tobytes())
                    for i in range(5500)
                ],
            )
        visual_q.clear_visual_vector_cache()

        with TestClient(app) as client:
            # First call warms BLAS matrix cache
            r_warm = client.get(f"/api/assets/{a_coast}/similar", params={"limit": 20})
            assert r_warm.status_code == 200
            assert [it["id"] for it in r_warm.json()["items"]][:2] == [a_same, a_other]

            # Warm call across >5,500 512-d vectors must complete in < 12 ms
            r_fast = client.get(
                f"/api/assets/{a_coast}/similar",
                params={"limit": 20, "exclude_same_day": "true"},
            )
            assert r_fast.status_code == 200
            fast_body = r_fast.json()
            assert fast_body["query_ms"] < 12.0, f"Expected <12 ms, got {fast_body['query_ms']} ms"
            returned_ids = [it["id"] for it in fast_body["items"]]
            assert a_same not in returned_ids
            assert a_other in returned_ids
    finally:
        search_q.clear_vector_cache()
        visual_q.clear_visual_vector_cache()
        db.close()


# ---------------------------------------------------------------------------
# Gate 3: Offline Map R-Tree Clustering + Map Lasso bbox Smart Collection + Trip Route
# ---------------------------------------------------------------------------


def test_s2a_e2e_gate3_offline_map_lasso_smart_collection_and_trip_route(tmp_path: Path) -> None:
    app, cfg, db = _make_stack(tmp_path)
    try:
        lib_root = tmp_path / "map_lib"
        _save_jpeg(lib_root / "paris_1.jpg", gps=(48.8566, 2.3522), dt_original="2025:05:01 09:00:00")
        _save_jpeg(lib_root / "paris_2.jpg", gps=(48.8606, 2.3376), dt_original="2025:05:01 15:00:00")
        _save_jpeg(lib_root / "lyon_1.jpg", gps=(45.7640, 4.8357), dt_original="2025:05:03 11:00:00")
        _save_jpeg(lib_root / "tokyo_1.jpg", gps=(35.6762, 139.6503), dt_original="2024:10:12 18:00:00")

        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="MapLib", root_path=str(lib_root)))

        reconcile_library(db, lib.id)
        with db.read_conn() as rconn:
            rows = rconn.execute(
                "SELECT id, filename FROM assets WHERE library_id = ?", (lib.id,)
            ).fetchall()
        by_name = {str(r["filename"]): int(r["id"]) for r in rows}
        a_p1 = by_name["paris_1.jpg"]
        a_p2 = by_name["paris_2.jpg"]
        a_lyon = by_name["lyon_1.jpg"]
        a_tokyo = by_name["tokyo_1.jpg"]

        # Real EXIF metadata extraction populates rtree_asset_gps automatically
        for aid in (a_p1, a_p2, a_lyon, a_tokyo):
            norm = extract_metadata(db, cfg, aid, enqueue_downstream=False)
            assert norm is not None and norm["gps_lat"] is not None

        with db.write_tx() as wconn:
            wconn.execute(
                """
                INSERT INTO asset_locations (asset_id, country_code, country_name, city_name, display_path, source)
                VALUES
                    (?, 'FR', 'France', 'Paris', 'France / Paris', 'exif_gps'),
                    (?, 'FR', 'France', 'Paris', 'France / Paris', 'exif_gps'),
                    (?, 'FR', 'France', 'Lyon', 'France / Lyon', 'exif_gps'),
                    (?, 'JP', 'Japan', 'Tokyo', 'Japan / Tokyo', 'exif_gps')
                """,
                (a_p1, a_p2, a_lyon, a_tokyo),
            )
            wconn.execute("UPDATE assets SET aesthetic_score = 8.9 WHERE id = ?", (a_p1,))
            wconn.execute("UPDATE assets SET aesthetic_score = 5.2 WHERE id = ?", (a_p2,))
            trip = cols_q.create_collection(wconn, CollectionCreate(name="Spring in France", kind="trip"))
            cols_q.add_collection_items(wconn, trip.id, [a_lyon, a_p2, a_p1])

        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]

            # 1. Offline Map R-tree clustering (low zoom clusters Paris; high zoom splits individual pins)
            r_low = client.get("/api/map/clusters", params={"zoom": 4})
            assert r_low.status_code == 200
            low = r_low.json()
            assert low["total_geotagged"] == 4
            assert low["total_in_viewport"] == 4
            assert any(c["is_cluster"] and c["count"] >= 2 for c in low["clusters"])

            r_high = client.get(
                "/api/map/clusters",
                params={"min_lat": 48.80, "max_lat": 48.92, "min_lon": 2.25, "max_lon": 2.45, "zoom": 15},
            )
            assert r_high.status_code == 200
            high = r_high.json()
            assert high["total_in_viewport"] == 2
            assert {c["asset_id"] for c in high["clusters"]} == {a_p1, a_p2}

            # 2. Map Lasso "Save Area as Smart Collection" exact frontend contract
            r_col = client.post(
                "/api/collections",
                headers={CSRF_HEADER: csrf},
                json={
                    "name": "France Lasso Area",
                    "kind": "smart",
                    "smart_query_json": {
                        "match": "all",
                        "rules": [
                            {"field": "bbox", "op": "eq", "value": "45.0000,49.5000,1.5000,5.5000"},
                        ],
                    },
                },
            )
            assert r_col.status_code in (200, 201)
            col_id = r_col.json()["id"]

            r_col_assets = client.get(f"/api/collections/{col_id}/assets")
            assert r_col_assets.status_code == 200
            assert {it["id"] for it in r_col_assets.json()["items"]} == {a_p1, a_p2, a_lyon}

            # 3. Combined bbox + aesthetic_score smart collection
            r_best_fr = client.post(
                "/api/collections",
                headers={CSRF_HEADER: csrf},
                json={
                    "name": "Best of France",
                    "kind": "smart",
                    "smart_query_json": {
                        "match": "all",
                        "rules": [
                            {"field": "bbox", "op": "eq", "value": "45.0,49.5,1.5,5.5"},
                            {"field": "aesthetic_score", "op": "gte", "value": 8.0},
                        ],
                    },
                },
            )
            assert r_best_fr.status_code in (200, 201)
            r_best_assets = client.get(f"/api/collections/{r_best_fr.json()['id']}/assets")
            assert r_best_assets.status_code == 200
            assert [it["id"] for it in r_best_assets.json()["items"]] == [a_p1]

            # 4. Trip route polyline ordered chronologically
            r_route = client.get(f"/api/trips/{trip.id}/route")
            assert r_route.status_code == 200
            pts = r_route.json()["points"]
            assert [p["asset_id"] for p in pts] == [a_p1, a_p2, a_lyon]
            assert pts[0]["place_label"] == "Paris, France"
            assert pts[2]["place_label"] == "Lyon, France"
            assert all(p["micro_url"].startswith("/media/proxy/") for p in pts)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Gate 4: On-demand OCR -> Immediate Search + chmod -R a-w Immutability + 0 MiB VRAM
# ---------------------------------------------------------------------------


def test_s2a_e2e_gate4_on_demand_ocr_readonly_immutability_and_zero_vram(tmp_path: Path) -> None:
    # 1. Strict 0 MiB VRAM CPU-only ONNX Runtime verification
    providers = ort.get_available_providers()
    assert "CPUExecutionProvider" in providers
    assert not any(
        gpu_ep in providers
        for gpu_ep in ("CUDAExecutionProvider", "TensorrtExecutionProvider", "ROCMExecutionProvider")
    ), f"Unexpected GPU ONNX provider installed: {providers}"

    if shutil.which("nvidia-smi"):
        smi = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            check=False,
        )
        if smi.returncode == 0:
            my_pid = str(os.getpid())
            leaked = [
                line.strip()
                for line in smi.stdout.splitlines()
                if line.strip() and line.strip().split(",")[0].strip() == my_pid
            ]
            assert leaked == [], f"Process allocated GPU VRAM: {leaked}"

    def fake_ocr_engine(rgb_np: np.ndarray) -> tuple[list[Any], list[float]]:
        assert rgb_np.ndim == 3 and rgb_np.shape[2] == 3
        return (
            [
                [
                    [[20.0, 20.0], [340.0, 20.0], [340.0, 60.0], [20.0, 60.0]],
                    "KYOTO RYOKAN CONFIRMATION XZ904",
                    0.99,
                ],
                [
                    [[20.0, 75.0], [240.0, 75.0], [240.0, 110.0], [20.0, 110.0]],
                    "WIFI PASS: BAMBOO-2026",
                    0.97,
                ],
            ],
            [0.01, 0.01, 0.01],
        )

    app, cfg, db = _make_stack(tmp_path, ocr_engine=fake_ocr_engine)
    lib_root = tmp_path / "readonly_ocr_lib"
    lib_root.mkdir(parents=True, exist_ok=True)
    png_path = lib_root / "ryokan_card.png"
    img = Image.new("RGB", (420, 200), color=(250, 250, 250))
    ImageDraw.Draw(img).text((24, 40), "KYOTO RYOKAN CONFIRMATION XZ904", fill=(10, 10, 10))
    img.save(png_path, format="PNG")

    orig_sha = hashlib.sha256(png_path.read_bytes()).hexdigest()
    orig_stat = png_path.stat()

    _chmod_tree_readonly(lib_root)
    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="ReadOnlyOCR", root_path=str(lib_root)))

        reconcile_library(db, lib.id)
        with db.read_conn() as rconn:
            asset_id = int(
                rconn.execute("SELECT id FROM assets WHERE library_id = ?", (lib.id,)).fetchone()["id"]
            )

        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]

            # CSRF enforced
            assert client.post(f"/api/assets/{asset_id}/ocr").status_code == 403

            # On-demand OCR succeeds even when source directory & file are chmod -R a-w
            r_ocr = client.post(f"/api/assets/{asset_id}/ocr", headers={CSRF_HEADER: csrf})
            assert r_ocr.status_code == 200
            ocr_body = r_ocr.json()
            assert "XZ904" in ocr_body["full_text"]
            assert "BAMBOO-2026" in ocr_body["full_text"]
            assert len(ocr_body["blocks"]) == 2

            # Asset detail immediately hydrates ocr_full_text & ocr_blocks
            r_detail = client.get(f"/api/assets/{asset_id}")
            assert r_detail.status_code == 200
            detail = r_detail.json()
            assert "XZ904" in (detail["ocr_full_text"] or "")
            assert len(detail["ocr_blocks"]) == 2

            # Immediately searchable via GET /api/search?q=...
            r_search = client.get("/api/search", params={"q": "XZ904", "mode": "hybrid"})
            assert r_search.status_code == 200
            assert [it["id"] for it in r_search.json()["items"]] == [asset_id]

        # Strict source immutability: zero sidecars, identical bytes & mtime
        assert sorted(p.name for p in lib_root.iterdir()) == ["ryokan_card.png"]
        after_stat = png_path.stat()
        assert after_stat.st_size == orig_stat.st_size
        assert after_stat.st_mtime_ns == orig_stat.st_mtime_ns
        assert hashlib.sha256(png_path.read_bytes()).hexdigest() == orig_sha
    finally:
        _chmod_tree_writable(lib_root)
        db.close()
