"""Comprehensive offline unit & integration tests for Sprint 2A Wave 2 background workers:
- T1.1 Blink / Eye-Sharpness / Smile Culling metrics + blink/eye-aware Burst Keeper selection
- T2.1 CPU ONNX 512-d Visual Embeddings + Zero-Shot Aesthetic/Clutter scoring + OCR trigger
- T1.2 GPS R-Tree sync on EXIF metadata extraction
- T1.4 Local CPU RapidOCR extraction, FTS5 search sync & text_embed re-enqueue
- Proxy wiring (`visual_embed` + screenshot/PNG `ocr_extract`), queue dispatch & battery governance

Zero hardcoded user paths; strictly temporary fixtures in pytest `tmp_path` and 0 MiB VRAM.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime as ort
from PIL import Image, ImageDraw, ImageFilter
from PIL.TiffImagePlugin import IFDRational

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import map_ocr as map_ocr_q
from mirrormere.db.queries import search as search_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.db.queries import visual_search as visual_q
from mirrormere.models import LibraryCreate, SystemHealthOut
from mirrormere.worker.handlers.bursts_dedup import recompute_duplicates_and_bursts
from mirrormere.worker.handlers.faces import (
    BLINK_EAR_THRESHOLD,
    DetectedFace,
    compute_face_culling_metrics,
    process_face_detect,
)
from mirrormere.worker.handlers.metadata import extract_metadata
from mirrormere.worker.handlers.ocr import process_asset_ocr
from mirrormere.worker.handlers.proxies import generate_proxies_for_asset
from mirrormere.worker.handlers.scanner import reconcile_library
from mirrormere.worker.handlers.visual_embed import (
    CLUTTER_PROMPTS,
    NEGATIVE_AESTHETIC_PROMPTS,
    NON_CLUTTER_PROMPTS,
    POSITIVE_AESTHETIC_PROMPTS,
    embed_visual_query_text,
    process_visual_embed,
    score_visual_embedding,
)
from mirrormere.worker.queue import run_worker_once
from mirrormere.worker.supervisor import (
    _BATTERY_PAUSED_LANES,
    BATTERY_GOVERNED_LANES,
    SUPERVISOR_DEFAULT_LANES,
    WorkerSupervisor,
)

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
    assert 7 in res.applied_versions
    return db, cfg


def _unit_vec(seed: int, dim: int = 512) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(dim).astype(np.float32)
    return (v / np.linalg.norm(v)).astype(np.float32)


def _basis_vec(index: int, dim: int = 512) -> np.ndarray:
    v = np.zeros(dim, dtype=np.float32)
    v[index % dim] = 1.0
    return v


def _make_portrait_face_image(
    *,
    size: tuple[int, int] = (480, 480),
    eyes_open: bool = True,
    blur_eyes: float = 0.0,
    bg_texture: bool = False,
) -> tuple[np.ndarray, tuple[float, float, float, float], list[list[float]]]:
    """Render a synthetic face with crisp open eyes (sclera + dark iris) or closed eyelid creases."""
    w, h = size
    img = Image.new("RGB", (w, h), color=(70, 85, 105))
    draw = ImageDraw.Draw(img)

    if bg_texture:
        # High-frequency background grid to simulate sharp background even when eyes are blinking
        for y in range(0, h, 8):
            for x in range(0, w, 8):
                if ((x // 8) + (y // 8)) % 2 == 0:
                    draw.rectangle([x, y, x + 4, y + 4], fill=(235, 235, 235))

    # Face oval inside [120..360, 80..380]
    fx1, fy1, fx2, fy2 = 120, 80, 360, 380
    draw.ellipse([fx1, fy1, fx2, fy2], fill=(205, 175, 150), outline=(140, 110, 90), width=2)

    # Eye centers
    le_cx, le_cy = 192, 195
    re_cx, re_cy = 288, 195

    if eyes_open:
        for cx, cy in ((le_cx, le_cy), (re_cx, re_cy)):
            # Bright sclera + dark iris + crisp pupil + specular catchlight
            draw.ellipse([cx - 22, cy - 12, cx + 22, cy + 12], fill=(248, 248, 248), outline=(45, 35, 30), width=2)
            draw.ellipse([cx - 10, cy - 10, cx + 10, cy + 10], fill=(35, 45, 65))
            draw.ellipse([cx - 5, cy - 5, cx + 5, cy + 5], fill=(10, 10, 10))
            draw.rectangle([cx + 2, cy - 5, cx + 4, cy - 3], fill=(255, 255, 255))
    else:
        for cx, cy in ((le_cx, le_cy), (re_cx, re_cy)):
            # Thin horizontal eyelid crease only (no vertical iris/sclera edges)
            draw.line([cx - 22, cy, cx + 22, cy], fill=(85, 65, 55), width=2)

    if blur_eyes > 0.0:
        img = img.filter(ImageFilter.GaussianBlur(radius=blur_eyes))

    bbox = (fx1 / w, fy1 / h, (fx2 - fx1) / w, (fy2 - fy1) / h)
    kps = [
        [le_cx / w, le_cy / h],
        [re_cx / w, re_cy / h],
        [240 / w, 250 / h],
        [204 / w, 315 / h],
        [276 / w, 315 / h],
    ]
    return np.asarray(img, dtype=np.uint8), bbox, kps


def _save_jpeg(
    path: Path,
    rgb: np.ndarray | None = None,
    *,
    size: tuple[int, int] = (480, 360),
    color: tuple[int, int, int] = (50, 90, 140),
    gps: tuple[float, float] | None = None,
    dt_original: str = "2025:08:15 14:30:00",
    camera_model: str = "X-T5",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if rgb is not None:
        img = Image.fromarray(rgb, mode="RGB")
    else:
        img = Image.new("RGB", size, color=color)
        draw = ImageDraw.Draw(img)
        draw.rectangle([20, 20, size[0] - 20, size[1] - 20], outline=(240, 210, 150), width=4)

    exif = Image.Exif()
    exif[0x010F] = "Fujifilm"
    exif[0x0110] = camera_model
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x9003] = dt_original

    if gps is not None:
        lat, lon = gps
        lat_ref = "N" if lat >= 0 else "S"
        lon_ref = "E" if lon >= 0 else "W"
        lat_abs, lon_abs = abs(lat), abs(lon)
        lat_d = int(lat_abs)
        lat_m = int((lat_abs - lat_d) * 60)
        lat_s = ((lat_abs - lat_d) * 60 - lat_m) * 60
        lon_d = int(lon_abs)
        lon_m = int((lon_abs - lon_d) * 60)
        lon_s = ((lon_abs - lon_d) * 60 - lon_m) * 60
        gps_ifd = exif.get_ifd(0x8825)
        gps_ifd[1] = lat_ref
        gps_ifd[2] = (IFDRational(lat_d, 1), IFDRational(lat_m, 1), IFDRational(int(round(lat_s * 100)), 100))
        gps_ifd[3] = lon_ref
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
    model_id = "test/s2a_face_engine"

    def __init__(self, bbox: tuple[float, float, float, float], kps: list[list[float]], seed: int = 7) -> None:
        self._bbox = bbox
        self._kps = kps
        self._emb = _unit_vec(seed)

    def detect_and_embed(self, rgb_image: np.ndarray) -> list[DetectedFace]:
        _ = rgb_image
        return [
            DetectedFace(
                bbox_x=self._bbox[0],
                bbox_y=self._bbox[1],
                bbox_w=self._bbox[2],
                bbox_h=self._bbox[3],
                landmarks_5pt=self._kps,
                det_score=0.96,
                embedding_f32=self._emb,
            )
        ]


# ---------------------------------------------------------------------------
# Test 1: T1.1 Blink / Eye-Sharpness / Smile Culling & Burst Keeper Selection
# ---------------------------------------------------------------------------


def test_t11_culling_metrics_and_blink_aware_burst_keeper(tmp_path: Path) -> None:
    open_rgb, bbox, kps_neutral = _make_portrait_face_image(eyes_open=True, blur_eyes=0.0)
    blur_rgb, _, _ = _make_portrait_face_image(eyes_open=True, blur_eyes=6.0)
    blink_rgb, _, _ = _make_portrait_face_image(eyes_open=False, blur_eyes=0.0, bg_texture=True)

    # 1. Open sharp eyes vs blurred eyes vs blinking eyes
    ear_open, sharp_open, smile_neutral, blink_open = compute_face_culling_metrics(
        open_rgb, bbox, kps_neutral
    )
    ear_blur, sharp_blur, _, _ = compute_face_culling_metrics(blur_rgb, bbox, kps_neutral)
    ear_blink, _sharp_blink, _, blink_closed = compute_face_culling_metrics(
        blink_rgb, bbox, kps_neutral
    )

    assert ear_open is not None and ear_open >= BLINK_EAR_THRESHOLD
    assert blink_open is False
    assert sharp_open is not None and sharp_blur is not None
    assert sharp_open > sharp_blur * 3.0

    assert ear_blink is not None and ear_blink < BLINK_EAR_THRESHOLD
    assert blink_closed is True

    # 2. Smile score: wider mouth-corner distance vs inter-ocular distance scores higher
    kps_smile = [
        kps_neutral[0],
        kps_neutral[1],
        kps_neutral[2],
        [182 / 480, 315 / 480],
        [298 / 480, 315 / 480],
    ]
    _, _, smile_wide, _ = compute_face_culling_metrics(open_rgb, bbox, kps_smile)
    assert smile_neutral is not None and smile_wide is not None
    assert 0.0 <= smile_neutral < 0.35
    assert 0.70 < smile_wide <= 1.0

    # 3. Upper-third bbox fallback when keypoints_5 omitted
    ear_fb, sharp_fb, smile_fb, blink_fb = compute_face_culling_metrics(open_rgb, bbox, None)
    assert ear_fb is not None and sharp_fb is not None and sharp_fb > 0.0
    assert smile_fb is None
    assert blink_fb is False

    # 4. End-to-end face_detect persistence + blink-aware burst keeper selection
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "burst_lib"
    # Frame A: high whole-frame texture (high whole-frame Laplacian), but blinking subject!
    _save_jpeg(lib_root / "IMG_001.jpg", blink_rgb, dt_original="2025:08:15 10:00:01")
    # Frame B: lower whole-frame texture, open crisp eyes -> MUST win burst keeper!
    _save_jpeg(lib_root / "IMG_002.jpg", open_rgb, dt_original="2025:08:15 10:00:02")
    # Frame C: open eyes, but blurred eyes -> should lose to Frame B!
    _save_jpeg(lib_root / "IMG_003.jpg", blur_rgb, dt_original="2025:08:15 10:00:03")

    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="BurstLib", root_path=str(lib_root)))

    reconcile_library(db, lib.id)
    run_worker_once(db, cfg, lanes=("ingest_fast", "thumbs"), max_jobs=100)

    with db.read_conn() as rconn:
        asset_rows = rconn.execute(
            "SELECT id, filename, sharpness_score FROM assets WHERE library_id = ? ORDER BY filename ASC",
            (lib.id,),
        ).fetchall()
    by_name = {str(r["filename"]): int(r["id"]) for r in asset_rows}
    a_blink = by_name["IMG_001.jpg"]
    a_sharp_open = by_name["IMG_002.jpg"]
    a_blur_open = by_name["IMG_003.jpg"]

    # Force identical dhash so burst grouping stays deterministic, and give blinker highest whole-frame Laplacian
    with db.write_tx() as wconn:
        wconn.execute("UPDATE assets SET dhash_64 = 123456 WHERE library_id = ?", (lib.id,))
        wconn.execute("UPDATE assets SET sharpness_score = 950.0 WHERE id = ?", (a_blink,))
        wconn.execute("UPDATE assets SET sharpness_score = 180.0 WHERE id = ?", (a_sharp_open,))
        wconn.execute("UPDATE assets SET sharpness_score = 320.0 WHERE id = ?", (a_blur_open,))

    engine = _StaticFaceEngine(bbox, kps_smile)
    for aid in (a_blink, a_sharp_open, a_blur_open):
        res = process_face_detect(db, cfg, aid, face_engine=engine, enqueue_downstream=False)
        assert res["faces_detected"] == 1

    with db.read_conn() as rconn:
        f_blink = faces_q.list_asset_faces(rconn, a_blink)[0]
        f_sharp = faces_q.list_asset_faces(rconn, a_sharp_open)[0]
        f_blur = faces_q.list_asset_faces(rconn, a_blur_open)[0]

    assert f_blink.is_blinking is True
    assert f_blink.ear_min is not None and f_blink.ear_min < BLINK_EAR_THRESHOLD
    assert f_sharp.is_blinking is False
    assert f_sharp.eye_sharpness is not None and f_blur.eye_sharpness is not None
    assert f_sharp.eye_sharpness > f_blur.eye_sharpness
    assert f_sharp.smile_score is not None and f_sharp.smile_score > 0.7

    # Recompute burst keeper: Frame B (non-blinking sharp eyes) must beat higher whole-frame Laplacian blinker!
    burst_stats = recompute_duplicates_and_bursts(db, library_id=lib.id)
    assert burst_stats["burst_groups"] == 1

    with db.read_conn() as rconn:
        bg = rconn.execute(
            "SELECT id, best_asset_id, selection_source FROM burst_groups WHERE library_id = ?",
            (lib.id,),
        ).fetchone()
    assert bg is not None
    assert int(bg["best_asset_id"]) == a_sharp_open

    # Preserve manually picked best_asset_id on subsequent recompute
    with db.write_tx() as wconn:
        wconn.execute(
            "UPDATE burst_groups SET best_asset_id = ?, selection_source = 'user' WHERE id = ?",
            (a_blur_open, int(bg["id"])),
        )
    recompute_duplicates_and_bursts(db, library_id=lib.id)
    with db.read_conn() as rconn:
        bg2 = rconn.execute(
            "SELECT best_asset_id, selection_source FROM burst_groups WHERE id = ?",
            (int(bg["id"]),),
        ).fetchone()
    assert int(bg2["best_asset_id"]) == a_blur_open
    assert str(bg2["selection_source"]) == "user"


# ---------------------------------------------------------------------------
# Test 2: T2.1 Visual Embeddings + Zero-Shot Aesthetic/Clutter + OCR Trigger
# ---------------------------------------------------------------------------


def test_t21_visual_embed_aesthetic_clutter_and_ocr_trigger(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "vis_lib"
    p_scenic = _save_jpeg(lib_root / "sunset_beach.jpg", color=(220, 140, 80))
    p_receipt = _save_jpeg(lib_root / "store_receipt.jpg", color=(240, 240, 240))

    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="VisLib", root_path=str(lib_root)))

    reconcile_library(db, lib.id)
    run_worker_once(db, cfg, lanes=("ingest_fast", "thumbs"), max_jobs=100)

    with db.read_conn() as rconn:
        rows = rconn.execute(
            "SELECT id, filename FROM assets WHERE library_id = ? ORDER BY filename ASC",
            (lib.id,),
        ).fetchall()
        # proxies.py should have enqueued visual_embed jobs for both top-level photos
        vis_jobs = rconn.execute(
            "SELECT asset_id, lane, job_type, dedupe_key FROM jobs WHERE job_type = 'visual_embed'"
        ).fetchall()
    assert len(vis_jobs) == 2
    assert all(str(j["lane"]) == "visual_embed_cpu" for j in vis_jobs)

    by_name = {str(r["filename"]): int(r["id"]) for r in rows}
    scenic_id = by_name[p_scenic.name]
    receipt_id = by_name[p_receipt.name]

    # Orthogonal synthetic CLIP space:
    # dim 0 = positive aesthetic / real photo, dim 1 = negative aesthetic, dim 2 = clutter (screenshot/receipt)
    def fake_text_embedder(prompt: str) -> np.ndarray:
        if prompt in POSITIVE_AESTHETIC_PROMPTS or prompt in NON_CLUTTER_PROMPTS:
            return _basis_vec(0)
        if prompt in NEGATIVE_AESTHETIC_PROMPTS:
            return _basis_vec(1)
        if prompt in CLUTTER_PROMPTS:
            return _basis_vec(2)
        if "sunset" in prompt.lower() or "beach" in prompt.lower():
            return _basis_vec(0)
        if "receipt" in prompt.lower():
            return _basis_vec(2)
        return _basis_vec(10)

    def fake_image_embedder(proxy_path: Path) -> np.ndarray:
        if proxy_path.stem == str(receipt_id):
            return _basis_vec(2)  # matches clutter prompt strongly
        return _basis_vec(0)  # matches positive aesthetic & non-clutter prompts strongly

    # Verify embed_visual_query_text returns L2-normalized float32[512] bytes
    q_bytes = embed_visual_query_text("sunset over the beach", embedder=fake_text_embedder)
    assert len(q_bytes) == 512 * 4
    q_arr = np.frombuffer(q_bytes, dtype=np.float32)
    assert abs(float(np.linalg.norm(q_arr)) - 1.0) < 1e-5

    # Direct score_visual_embedding sanity check
    scenic_scores = score_visual_embedding(_basis_vec(0), text_embedder=fake_text_embedder)
    clutter_scores = score_visual_embedding(_basis_vec(2), text_embedder=fake_text_embedder)
    assert scenic_scores.aesthetic_score >= 8.5
    assert scenic_scores.is_clutter_candidate is False
    assert clutter_scores.clutter_score >= 0.85
    assert clutter_scores.is_clutter_candidate is True

    # Run queued visual_embed jobs via run_worker_once on visual_embed_cpu lane
    ran = run_worker_once(
        db,
        cfg,
        lanes=("visual_embed_cpu",),
        visual_image_embedder=fake_image_embedder,
        visual_text_embedder=fake_text_embedder,
    )
    assert ran == 2

    with db.read_conn() as rconn:
        scenic_row = rconn.execute(
            """
            SELECT aesthetic_score, clutter_score, is_clutter_candidate,
                   visual_embedded_model, visual_embedded_at
            FROM assets WHERE id = ?
            """,
            (scenic_id,),
        ).fetchone()
        receipt_row = rconn.execute(
            """
            SELECT aesthetic_score, clutter_score, is_clutter_candidate,
                   visual_embedded_model, visual_embedded_at
            FROM assets WHERE id = ?
            """,
            (receipt_id,),
        ).fetchone()

        assert scenic_row["aesthetic_score"] >= 8.5
        assert int(scenic_row["is_clutter_candidate"]) == 0
        assert scenic_row["visual_embedded_model"] == "Qdrant/clip-ViT-B-32-vision"
        assert scenic_row["visual_embedded_at"] is not None

        assert receipt_row["clutter_score"] >= 0.85
        assert int(receipt_row["is_clutter_candidate"]) == 1

        # Clutter candidate must have triggered a prioritized ocr_extract job; scenic JPEG must NOT
        ocr_jobs = rconn.execute(
            "SELECT asset_id, lane, priority FROM jobs WHERE job_type = 'ocr_extract' AND status = 'queued'"
        ).fetchall()
        assert len(ocr_jobs) == 1
        assert int(ocr_jobs[0]["asset_id"]) == receipt_id
        assert str(ocr_jobs[0]["lane"]) == "ocr_cpu"
        assert int(ocr_jobs[0]["priority"]) <= 60

        # Vector query finds scenic asset as #1 hit
        hits = visual_q.search_visual_embeddings(rconn, q_bytes, top_k=5)
        assert hits and hits[0][0] == scenic_id
        assert hits[0][1] > 0.99

    # Direct process_visual_embed with ocr_enabled='false' does not enqueue OCR
    with db.write_tx() as wconn:
        settings_q.patch_settings(wconn, {"ocr_enabled": "false"})
        wconn.execute("DELETE FROM jobs WHERE job_type = 'ocr_extract'")
    direct = process_visual_embed(
        db,
        cfg,
        receipt_id,
        image_embedder=fake_image_embedder,
        text_embedder=fake_text_embedder,
    )
    assert direct["embedded"] is True
    assert direct["is_clutter_candidate"] is True
    assert direct["ocr_enqueued"] is False


# ---------------------------------------------------------------------------
# Test 3: T1.2 GPS R-Tree Sync on Metadata Ingest
# ---------------------------------------------------------------------------


def test_t12_metadata_extract_populates_gps_rtree(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "gps_lib"
    _save_jpeg(lib_root / "tokyo.jpg", gps=(35.6762, 139.6503))
    _save_jpeg(lib_root / "no_gps.jpg", gps=None)

    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="GpsLib", root_path=str(lib_root)))

    reconcile_library(db, lib.id)
    with db.read_conn() as rconn:
        rows = rconn.execute(
            "SELECT id, filename FROM assets WHERE library_id = ?", (lib.id,)
        ).fetchall()
    by_name = {str(r["filename"]): int(r["id"]) for r in rows}
    tokyo_id = by_name["tokyo.jpg"]
    no_gps_id = by_name["no_gps.jpg"]

    norm_tokyo = extract_metadata(db, cfg, tokyo_id, enqueue_downstream=False)
    norm_no_gps = extract_metadata(db, cfg, no_gps_id, enqueue_downstream=False)
    assert norm_tokyo is not None and norm_tokyo["gps_lat"] is not None
    assert norm_no_gps is not None and norm_no_gps["gps_lat"] is None

    with db.read_conn() as rconn:
        rt_tokyo = rconn.execute(
            "SELECT asset_id, min_lat, min_lon FROM rtree_asset_gps WHERE asset_id = ?",
            (tokyo_id,),
        ).fetchone()
        rt_none = rconn.execute(
            "SELECT asset_id FROM rtree_asset_gps WHERE asset_id = ?",
            (no_gps_id,),
        ).fetchone()
        clusters = map_ocr_q.get_map_clusters(
            rconn,
            min_lat=30.0,
            max_lat=40.0,
            min_lon=135.0,
            max_lon=145.0,
            zoom=15,
        )

    assert rt_tokyo is not None
    assert abs(float(rt_tokyo["min_lat"]) - 35.6762) < 0.01
    assert abs(float(rt_tokyo["min_lon"]) - 139.6503) < 0.01
    assert rt_none is None
    assert clusters.total_geotagged == 1
    assert clusters.total_in_viewport == 1
    assert clusters.clusters[0].asset_id == tokyo_id


# ---------------------------------------------------------------------------
# Test 4: T1.4 Local CPU OCR + FTS5 Search + PNG/Screenshot Enqueue + Immutability
# ---------------------------------------------------------------------------


def test_t14_local_cpu_ocr_fts5_search_and_proxy_screenshot_trigger(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "ocr_lib"
    lib_root.mkdir(parents=True, exist_ok=True)

    # Create a PNG screenshot with real rendered text (tests both PNG trigger + read-only source)
    png_path = lib_root / "coffee_receipt.png"
    img = Image.new("RGB", (600, 220), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((30, 70), "STARLIGHT COFFEE INVOICE 8842", fill=(0, 0, 0))
    img.save(png_path, format="PNG")

    # Also create a normal 4:3 JPEG (should NOT auto-enqueue ocr_extract from proxies.py)
    jpg_path = _save_jpeg(lib_root / "portrait.jpg", size=(640, 480))

    # Lock source library read-only to guarantee zero writes to originals
    _chmod_tree_readonly(lib_root)
    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="OcrLib", root_path=str(lib_root)))

        reconcile_library(db, lib.id)
        with db.read_conn() as rconn:
            rows = rconn.execute(
                "SELECT id, filename FROM assets WHERE library_id = ?", (lib.id,)
            ).fetchall()
        by_name = {str(r["filename"]): int(r["id"]) for r in rows}
        png_id = by_name[png_path.name]
        jpg_id = by_name[jpg_path.name]

        generate_proxies_for_asset(db, cfg, png_id)
        generate_proxies_for_asset(db, cfg, jpg_id)

        with db.read_conn() as rconn:
            ocr_queued = [
                int(r["asset_id"])
                for r in rconn.execute(
                    "SELECT asset_id FROM jobs WHERE job_type = 'ocr_extract' AND status = 'queued'"
                ).fetchall()
            ]
        assert ocr_queued == [png_id]

        # Run queued ocr_extract job through queue dispatcher with deterministic injectable OCR engine
        def fake_ocr_engine(rgb_np: np.ndarray) -> tuple[list[Any], list[float]]:
            assert rgb_np.ndim == 3 and rgb_np.shape[2] == 3
            return (
                [
                    [
                        [[30.0, 70.0], [420.0, 70.0], [420.0, 110.0], [30.0, 110.0]],
                        "STARLIGHT COFFEE INVOICE 8842",
                        0.982,
                    ],
                    [
                        [[30.0, 120.0], [260.0, 120.0], [260.0, 155.0], [30.0, 155.0]],
                        "TOTAL PAID $14.50",
                        0.961,
                    ],
                ],
                [0.02, 0.01, 0.01],
            )

        ran = run_worker_once(db, cfg, lanes=("ocr_cpu",), ocr_engine=fake_ocr_engine)
        assert ran == 1

        with db.read_conn() as rconn:
            stored = map_ocr_q.get_asset_ocr(rconn, png_id)
            assert stored is not None
            assert "STARLIGHT COFFEE INVOICE 8842" in stored.full_text
            assert "TOTAL PAID $14.50" in stored.full_text
            assert len(stored.blocks) == 2
            assert stored.blocks[0]["confidence"] == 0.982
            assert len(stored.blocks[0]["box"]) == 4

            # text_embed job must be enqueued because doc_sha256 changed
            te_job = rconn.execute(
                "SELECT id FROM jobs WHERE job_type = 'text_embed' AND asset_id = ? AND status = 'queued'",
                (png_id,),
            ).fetchone()
            assert te_job is not None

            # Immediately FTS5-searchable via hybrid_search!
            sr = search_q.hybrid_search(rconn, q="STARLIGHT 8842", mode="keyword")
            assert any(item.id == png_id for item in sr.items)

        # Running process_asset_ocr again with identical text does NOT re-enqueue text_embed
        with db.write_tx() as wconn:
            wconn.execute("DELETE FROM jobs WHERE job_type = 'text_embed' AND asset_id = ?", (png_id,))
        resp_repeat = process_asset_ocr(db, cfg, png_id, ocr_engine=fake_ocr_engine)
        assert resp_repeat.asset_id == png_id
        with db.read_conn() as rconn:
            te_repeat = rconn.execute(
                "SELECT id FROM jobs WHERE job_type = 'text_embed' AND asset_id = ? AND status = 'queued'",
                (png_id,),
            ).fetchone()
            assert te_repeat is None
    finally:
        _chmod_tree_writable(lib_root)


# ---------------------------------------------------------------------------
# Test 5: Supervisor Lanes, Battery Auto-Pause & Strict 0 MiB VRAM Providers
# ---------------------------------------------------------------------------


def test_supervisor_s2a_lanes_battery_governance_and_cpu_only_ort(tmp_path: Path) -> None:
    # Verify strictly CPU-only ONNX Runtime providers (0 MiB VRAM)
    providers = ort.get_available_providers()
    assert "CPUExecutionProvider" in providers
    assert not any("CUDA" in p or "Tensorrt" in p or "ROCM" in p for p in providers)

    assert "visual_embed_cpu" in SUPERVISOR_DEFAULT_LANES
    assert "ocr_cpu" in SUPERVISOR_DEFAULT_LANES
    assert "visual_embed_cpu" in BATTERY_GOVERNED_LANES
    assert "ocr_cpu" in BATTERY_GOVERNED_LANES
    assert "visual_embed_cpu" in _BATTERY_PAUSED_LANES
    assert "ocr_cpu" in _BATTERY_PAUSED_LANES

    db, cfg = _make_env(tmp_path)
    power = {"on_ac": False}

    sup = WorkerSupervisor(
        db,
        cfg,
        enable_watchers=False,
        apply_nice=False,
        health_provider=lambda: SystemHealthOut(
            on_ac_power=power["on_ac"],
            battery_pct=45 if not power["on_ac"] else 100,
            disk_free_gib=100.0,
            ram_used_pct=35.0,
            warnings=[],
        ),
    )

    sup.check_system_health_once()
    assert sup.is_lane_battery_paused("visual_embed_cpu") is True
    assert sup.is_lane_battery_paused("ocr_cpu") is True

    power["on_ac"] = True
    sup.check_system_health_once()
    assert sup.is_lane_battery_paused("visual_embed_cpu") is False
    assert sup.is_lane_battery_paused("ocr_cpu") is False
