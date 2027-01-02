"""Gated CPU-only Pet Detection & Re-ID pipeline (0 MiB VRAM, Sprint 2C T3.3)."""

from __future__ import annotations

import contextlib
import logging
import os
import re
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import cv2
import numpy as np
from PIL import Image

try:
    import onnxruntime as ort
except ImportError:  # pragma: no cover - optional in lightweight read-only standby container
    ort = None  # type: ignore[assignment]

from mirrormere import models_manager as mm
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.faces import (
    DEFAULT_MIN_MARGIN,
    FACE_EMBEDDING_DIM,
    get_face_detection,
    match_face_to_people,
    upsert_face_detection,
)
from mirrormere.db.queries.jobs import enqueue_job
from mirrormere.db.queries.settings import get_setting
from mirrormere.models import FaceDetectionOut
from mirrormere.worker.handlers.faces import (
    FACE_CROP_MARGIN_SCALE,
    _nms,
    build_cpu_session_options,
    ensure_face_crop,
    maybe_enqueue_face_cluster,
)
from mirrormere.worker.handlers.proxies import ensure_proxy
from mirrormere.worker.handlers.visual_embed import (
    DEFAULT_VISUAL_IMAGE_MODEL,
    _get_cpu_image_embedder,
    _normalize_visual_vec,
)

logger = logging.getLogger(__name__)

PET_DEFAULT_MODEL_ID = "mirrormere/pet_clip_reid_v1"
PET_YOLO_MODEL_ID = "onnx/yolo_pet_clip_v1"
PET_MEGADESCRIPTOR_MODEL_ID = "onnx/megadescriptor_pet_reid_v1"
PET_EMBEDDING_DIM = FACE_EMBEDDING_DIM  # 512-d float32 (shared vec_face_embeddings, entity_type='pet')
_COCO_CAT_CLASS_ID = 15
_COCO_DOG_CLASS_ID = 16

PET_TAG_KEYWORDS: frozenset[str] = frozenset(
    {
        "dog",
        "dogs",
        "cat",
        "cats",
        "puppy",
        "puppies",
        "kitten",
        "kittens",
        "pet",
        "pets",
        "canine",
        "feline",
        "kitty",
        "doggo",
        "pup",
        "hound",
        "terrier",
        "retriever",
        "labrador",
        "poodle",
        "beagle",
        "bulldog",
        "dachshund",
        "corgi",
        "husky",
        "spaniel",
        "chihuahua",
        "shiba",
        "rottweiler",
        "collie",
        "tabby",
        "siamese",
        "calico",
        "shepherd",
        "pug",
        "greyhound",
        "dalmatian",
        "pomeranian",
    }
)

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_YOLO_LOCK = threading.Lock()
_YOLO_CACHE: dict[str, ort.InferenceSession] = {}
_REID_LOCK = threading.Lock()
_REID_CACHE: dict[str, ort.InferenceSession] = {}


def is_pet_tag_list(tags: Sequence[str]) -> bool:
    """Return True when any VLM tag/subject contains a whole-word pet keyword (dog, cat, puppy, kitten, pet, etc.)."""
    for raw in tags:
        if not raw:
            continue
        tokens = _TOKEN_RE.findall(str(raw).lower())
        if any(tok in PET_TAG_KEYWORDS for tok in tokens):
            return True
    return False


@dataclass(frozen=True, slots=True)
class DetectedPet:
    """Normalized pet bounding box [0..1] + optional precomputed 512-d embedding."""

    bbox_x: float
    bbox_y: float
    bbox_w: float
    bbox_h: float
    det_score: float = 0.75
    species: str = "pet"
    embedding_f32: np.ndarray | None = None


class PetEngine(Protocol):
    """Protocol implemented by CPU pet detectors and injectable offline test engines."""

    model_id: str

    def detect_pets(self, rgb_image: np.ndarray) -> list[DetectedPet]: ...


def _find_optional_pet_onnx_model(
    models_dir: Path,
    *,
    data_dir: Path | None = None,
) -> Path | None:
    """Locate an optional CPU ONNX YOLO pet detector via models_manager or DATA_DIR/models/pets/."""
    if data_dir is not None:
        managed = mm.get_model_path(data_dir, "yolo11n-pet")
        if managed is not None:
            return managed
    if not models_dir.is_dir():
        return None
    for preferred in ("yolo11n_pet.onnx", "pet_det.onnx", "yolov8n.onnx", "yolo11n.onnx"):
        candidate = models_dir / preferred
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    for candidate in sorted(models_dir.glob("*.onnx")):
        low = candidate.name.lower()
        if "megadescriptor" in low or "reid" in low:
            continue
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    return None


def _find_optional_megadescriptor_model(data_dir: Path) -> Path | None:
    """Locate optional MegaDescriptor pet Re-ID ONNX model via models_manager."""
    return mm.get_model_path(data_dir, "megadescriptor-pet")


def _get_reid_session(model_path: Path, cpu_threads: int = 4) -> Any | None:
    if ort is None or not model_path.is_file():
        return None
    key = str(model_path.resolve())
    with _REID_LOCK:
        cached = _REID_CACHE.get(key)
        if cached is not None:
            return cached
        try:
            opts, providers = build_cpu_session_options(intra_op_threads=cpu_threads)
            sess = ort.InferenceSession(key, sess_options=opts, providers=providers)
            _REID_CACHE[key] = sess
            return sess
        except Exception as exc:
            logger.warning("Failed to load MegaDescriptor ONNX model %s: %s", model_path.name, exc)
            return None


def _embed_pet_crop_megadescriptor(
    crop_pil: Image.Image,
    model_path: Path,
    *,
    cpu_threads: int = 4,
) -> tuple[np.ndarray, bytes] | None:
    """Compute a 512-d L2-normalized pet Re-ID embedding via MegaDescriptor ONNX (0 MiB VRAM)."""
    sess = _get_reid_session(model_path, cpu_threads=cpu_threads)
    if sess is None:
        return None
    try:
        in_meta = sess.get_inputs()[0]
        in_shape = in_meta.shape
        in_h = int(in_shape[2]) if len(in_shape) >= 4 and isinstance(in_shape[2], int) and in_shape[2] > 0 else 224
        in_w = int(in_shape[3]) if len(in_shape) >= 4 and isinstance(in_shape[3], int) and in_shape[3] > 0 else 224

        resized = crop_pil.resize((in_w, in_h), Image.Resampling.BILINEAR)
        arr = np.asarray(resized, dtype=np.float32) * (1.0 / 255.0)
        mean = np.array([0.5, 0.5, 0.5], dtype=np.float32)
        std = np.array([0.5, 0.5, 0.5], dtype=np.float32)
        blob = ((arr - mean) / std).transpose(2, 0, 1)[None, ...].astype(np.float32)

        raw = np.asarray(sess.run(None, {in_meta.name: blob})[0], dtype=np.float32).reshape(-1)
        if raw.size == 0:
            return None
        if raw.size == PET_EMBEDDING_DIM:
            vec = raw
        elif raw.size > PET_EMBEDDING_DIM:
            # Deterministic folded projection into 512-d preserving full energy across channels
            padded_len = ((raw.size + PET_EMBEDDING_DIM - 1) // PET_EMBEDDING_DIM) * PET_EMBEDDING_DIM
            padded = np.zeros(padded_len, dtype=np.float32)
            padded[: raw.size] = raw
            vec = padded.reshape(-1, PET_EMBEDDING_DIM).mean(axis=0)
        else:
            vec = np.zeros(PET_EMBEDDING_DIM, dtype=np.float32)
            vec[: raw.size] = raw
        return _normalize_visual_vec(vec)
    except Exception as exc:
        logger.warning("MegaDescriptor ONNX inference failed, falling back to CLIP: %s", exc)
        return None


def _get_yolo_session(model_path: Path, cpu_threads: int = 4) -> ort.InferenceSession:
    key = str(model_path.resolve())
    with _YOLO_LOCK:
        cached = _YOLO_CACHE.get(key)
        if cached is not None:
            return cached
        opts, providers = build_cpu_session_options(intra_op_threads=cpu_threads)
        sess = ort.InferenceSession(key, sess_options=opts, providers=providers)
        _YOLO_CACHE[key] = sess
        return sess


class ONNXYoloPetEngine:
    """Optional CPU-only ONNX YOLO pet detector (COCO cat/dog classes, 0 MiB VRAM)."""

    model_id: str = PET_YOLO_MODEL_ID

    def __init__(
        self,
        model_path: Path,
        *,
        cpu_threads: int = 4,
        conf_threshold: float = 0.35,
        nms_threshold: float = 0.45,
        max_pets: int = 5,
    ) -> None:
        self.model_path = model_path
        self.cpu_threads = max(1, int(cpu_threads))
        self.conf_threshold = float(conf_threshold)
        self.nms_threshold = float(nms_threshold)
        self.max_pets = max(1, int(max_pets))

    def detect_pets(self, rgb_image: np.ndarray) -> list[DetectedPet]:
        sess = _get_yolo_session(self.model_path, cpu_threads=self.cpu_threads)
        in_meta = sess.get_inputs()[0]
        in_shape = in_meta.shape
        in_h = int(in_shape[2]) if len(in_shape) >= 4 and isinstance(in_shape[2], int) else 640
        in_w = int(in_shape[3]) if len(in_shape) >= 4 and isinstance(in_shape[3], int) else 640

        orig_h, orig_w = rgb_image.shape[:2]
        scale = min(in_w / float(orig_w), in_h / float(orig_h))
        new_w = max(1, int(round(orig_w * scale)))
        new_h = max(1, int(round(orig_h * scale)))
        resized = cv2.resize(rgb_image, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((in_h, in_w, 3), 114, dtype=np.uint8)
        canvas[:new_h, :new_w] = resized

        blob = np.transpose(canvas.astype(np.float32) / 255.0, (2, 0, 1))[np.newaxis, ...]
        raw_out = sess.run(None, {in_meta.name: blob})[0]
        arr = np.asarray(raw_out, dtype=np.float32)
        if arr.ndim == 3:
            arr = arr[0]
        # YOLOv8/v11 output is typically [4 + num_classes, num_boxes]; transpose if needed
        if arr.ndim == 2 and arr.shape[0] < arr.shape[1] and arr.shape[0] >= 20:
            arr = arr.T
        if arr.ndim != 2 or arr.shape[1] <= _COCO_DOG_CLASS_ID + 4:
            return []

        boxes_px: list[list[float]] = []
        scores: list[float] = []
        species_list: list[str] = []

        for row in arr:
            cat_score = float(row[4 + _COCO_CAT_CLASS_ID])
            dog_score = float(row[4 + _COCO_DOG_CLASS_ID])
            best_score = max(cat_score, dog_score)
            if best_score < self.conf_threshold:
                continue
            cx, cy, bw, bh = float(row[0]), float(row[1]), float(row[2]), float(row[3])
            x1 = max(0.0, (cx - bw * 0.5) / scale)
            y1 = max(0.0, (cy - bh * 0.5) / scale)
            x2 = min(float(orig_w), (cx + bw * 0.5) / scale)
            y2 = min(float(orig_h), (cy + bh * 0.5) / scale)
            if x2 - x1 < 16.0 or y2 - y1 < 16.0:
                continue
            boxes_px.append([x1, y1, x2, y2])
            scores.append(best_score)
            species_list.append("cat" if cat_score >= dog_score else "dog")

        if not boxes_px:
            return []

        boxes_np = np.asarray(boxes_px, dtype=np.float32)
        scores_np = np.asarray(scores, dtype=np.float32)
        keep = _nms(boxes_np, scores_np, iou_threshold=self.nms_threshold)[: self.max_pets]

        results: list[DetectedPet] = []
        for idx in keep:
            x1, y1, x2, y2 = boxes_px[idx]
            results.append(
                DetectedPet(
                    bbox_x=round(max(0.0, min(0.99, x1 / float(orig_w))), 6),
                    bbox_y=round(max(0.0, min(0.99, y1 / float(orig_h))), 6),
                    bbox_w=round(max(0.02, min(1.0 - x1 / float(orig_w), (x2 - x1) / float(orig_w))), 6),
                    bbox_h=round(max(0.02, min(1.0 - y1 / float(orig_h), (y2 - y1) / float(orig_h))), 6),
                    det_score=round(float(scores[idx]), 4),
                    species=species_list[idx],
                )
            )
        return results


class SalientPetDetector:
    """Fast CPU-only salient-subject crop fallback when no optional ONNX YOLO pet model is installed."""

    model_id: str = PET_DEFAULT_MODEL_ID

    def detect_pets(self, rgb_image: np.ndarray) -> list[DetectedPet]:
        if rgb_image.ndim < 2 or rgb_image.shape[0] < 16 or rgb_image.shape[1] < 16:
            return []

        h, w = int(rgb_image.shape[0]), int(rgb_image.shape[1])
        small_w = 128
        small_h = max(32, int(round(small_w * (h / float(w)))))
        small = cv2.resize(rgb_image, (small_w, small_h), interpolation=cv2.INTER_AREA)

        gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY).astype(np.float32)
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        edge_mag = np.hypot(gx, gy)

        # Color contrast against border median highlights the foreground subject cleanly
        border_pixels = np.concatenate(
            [small[0, :], small[-1, :], small[:, 0], small[:, -1]],
            axis=0,
        ).astype(np.float32)
        bg_color = np.median(border_pixels, axis=0)
        color_dist = np.linalg.norm(small.astype(np.float32) - bg_color, axis=2)

        # Gentle center prior
        yy, xx = np.mgrid[0:small_h, 0:small_w].astype(np.float32)
        cx_norm = (xx / max(small_w - 1, 1)) - 0.5
        cy_norm = (yy / max(small_h - 1, 1)) - 0.5
        center_prior = np.exp(-2.2 * (cx_norm**2 + cy_norm**2))

        e_max = float(edge_mag.max()) or 1.0
        c_max = float(color_dist.max()) or 1.0
        saliency = (0.45 * (edge_mag / e_max) + 0.55 * (color_dist / c_max)) * (0.4 + 0.6 * center_prior)

        thresh = float(np.percentile(saliency, 72))
        mask = (saliency >= max(thresh, 0.15)).astype(np.uint8)
        ys, xs = np.where(mask > 0)

        if xs.size < 16 or ys.size < 16:
            # Deterministic central subject crop fallback
            bx, by, bw, bh = 0.2, 0.18, 0.6, 0.64
        else:
            x1 = float(np.percentile(xs, 5)) / float(small_w)
            x2 = float(np.percentile(xs, 95)) / float(small_w)
            y1 = float(np.percentile(ys, 5)) / float(small_h)
            y2 = float(np.percentile(ys, 95)) / float(small_h)
            bx = max(0.04, min(0.75, x1))
            by = max(0.04, min(0.75, y1))
            bw = max(0.20, min(1.0 - bx, x2 - bx))
            bh = max(0.20, min(1.0 - by, y2 - by))

        return [
            DetectedPet(
                bbox_x=round(bx, 6),
                bbox_y=round(by, 6),
                bbox_w=round(bw, 6),
                bbox_h=round(bh, 6),
                det_score=0.72,
                species="pet",
            )
        ]


def _extract_pet_crop_pil(
    pil_rgb: Image.Image,
    *,
    bbox_x: float,
    bbox_y: float,
    bbox_w: float,
    bbox_h: float,
) -> Image.Image:
    """Crop padded square around normalized pet bbox for CLIP embedding."""
    img_w, img_h = pil_rgb.size
    cx = (bbox_x + bbox_w * 0.5) * float(img_w)
    cy = (bbox_y + bbox_h * 0.5) * float(img_h)
    side = max(bbox_w * float(img_w), bbox_h * float(img_h)) * FACE_CROP_MARGIN_SCALE
    side = max(side, 32.0)
    half = side * 0.5
    x1 = int(round(max(0.0, cx - half)))
    y1 = int(round(max(0.0, cy - half)))
    x2 = int(round(min(float(img_w), cx + half)))
    y2 = int(round(min(float(img_h), cy + half)))
    if x2 <= x1:
        x2 = min(img_w, x1 + 1)
    if y2 <= y1:
        y2 = min(img_h, y1 + 1)
    return pil_rgb.crop((x1, y1, x2, y2)).resize((224, 224), Image.Resampling.LANCZOS)


def _embed_pet_crop(
    crop_pil: Image.Image,
    config: BootstrapConfig,
    *,
    image_embedder: Callable[[Path], Any] | None = None,
    visual_model_id: str = DEFAULT_VISUAL_IMAGE_MODEL,
    cpu_threads: int = 4,
) -> tuple[np.ndarray, bytes]:
    """Compute a 512-d L2-normalized CPU pet Re-ID embedding (MegaDescriptor ONNX or CLIP, 0 MiB VRAM)."""
    if image_embedder is None:
        mega_path = _find_optional_megadescriptor_model(config.data_dir)
        if mega_path is not None:
            mega_res = _embed_pet_crop_megadescriptor(crop_pil, mega_path, cpu_threads=cpu_threads)
            if mega_res is not None:
                return mega_res

    tmp_dir = config.cache_dir / "faces" / ".tmp_pets"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = tmp_dir / f"pet_crop_{os.getpid()}_{threading.get_ident()}.webp"
    try:
        crop_pil.save(tmp_path, format="WEBP", quality=88)
        if image_embedder is not None:
            raw_vec = image_embedder(tmp_path)
        else:
            img_model = _get_cpu_image_embedder(visual_model_id)
            raw_vec = next(iter(img_model.embed([tmp_path])))
        return _normalize_visual_vec(raw_vec)
    finally:
        with contextlib.suppress(OSError):
            if tmp_path.exists():
                tmp_path.unlink()


def _compute_pet_quality(rgb_np: np.ndarray, det: DetectedPet) -> tuple[float, int, bool]:
    h, w = rgb_np.shape[:2]
    px_w = max(1.0, det.bbox_w * float(w))
    px_h = max(1.0, det.bbox_h * float(h))
    px_size = int(round(min(px_w, px_h)))

    x1 = max(0, int(det.bbox_x * w))
    y1 = max(0, int(det.bbox_y * h))
    x2 = min(w, max(x1 + 2, int((det.bbox_x + det.bbox_w) * w)))
    y2 = min(h, max(y1 + 2, int((det.bbox_y + det.bbox_h) * h)))
    crop = rgb_np[y1:y2, x1:x2]
    if crop.size >= 16:
        gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY).astype(np.float32)
        sharp = float(cv2.Laplacian(gray, cv2.CV_32F).var())
    else:
        sharp = 0.0

    size_norm = min(1.0, px_size / 140.0)
    sharp_norm = min(1.0, sharp / 120.0)
    quality = round(
        max(0.0, min(1.0, 0.45 * float(det.det_score) + 0.30 * size_norm + 0.25 * sharp_norm)),
        4,
    )
    cluster_eligible = bool(det.det_score >= 0.35 and px_size >= 24)
    return quality, px_size, cluster_eligible


def _read_pet_thresholds(db: Database) -> dict[str, Any]:
    with db.read_conn() as rconn:
        def _f(key: str, default: float) -> float:
            raw = get_setting(rconn, key, str(default))
            try:
                return float(raw) if raw is not None else default
            except ValueError:
                return default

        def _i(key: str, default: int) -> int:
            raw = get_setting(rconn, key, str(default))
            try:
                return max(1, int(raw)) if raw is not None else default
            except ValueError:
                return default

        # Pet CLIP embeddings sit slightly wider than human ArcFace embeddings; reuse face thresholds cleanly
        auto_sim = min(0.99, max(0.01, _f("pet_auto_assign_threshold", 0.72)))
        suggest_sim = min(auto_sim, max(0.01, _f("pet_suggest_threshold", 0.60)))
        min_margin = max(0.0, _f("face_min_margin", DEFAULT_MIN_MARGIN))
        cpu_threads = _i("face_cpu_threads", 4)
        visual_model = (
            get_setting(rconn, "visual_embed_model", DEFAULT_VISUAL_IMAGE_MODEL)
            or DEFAULT_VISUAL_IMAGE_MODEL
        ).strip()

    return {
        "auto_max_dist": round(1.0 - auto_sim, 6),
        "suggest_max_dist": round(1.0 - suggest_sim, 6),
        "min_margin": min_margin,
        "cpu_threads": cpu_threads,
        "visual_model": visual_model,
    }


def process_pet_detect(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    pet_engine: PetEngine | None = None,
    image_embedder: Callable[[Path], Any] | None = None,
    enqueue_downstream: bool = True,
) -> dict[str, Any]:
    """Detect pet crop(s), embed via CPU CLIP (0 MiB VRAM), persist entity_type='pet', and match/cluster."""
    with db.read_conn() as rconn:
        asset = rconn.execute(
            "SELECT id, media_type, status FROM assets WHERE id = ?",
            (asset_id,),
        ).fetchone()
    if asset is None or str(asset["status"]) != "active" or str(asset["media_type"]) != "photo":
        return {
            "asset_id": asset_id,
            "detected_count": 0,
            "faces": [],
            "face_ids": [],
            "auto_assigned": 0,
            "suggested": 0,
        }

    thresholds = _read_pet_thresholds(db)
    proxy_path = ensure_proxy(db, config, asset_id, "vlm_1024")
    with Image.open(proxy_path) as im:
        pil_rgb = im.convert("RGB")
        rgb_np = np.asarray(pil_rgb, dtype=np.uint8)

    engine: PetEngine
    if pet_engine is not None:
        engine = pet_engine
    else:
        yolo_path = _find_optional_pet_onnx_model(
            config.data_dir / "models" / "pets",
            data_dir=config.data_dir,
        )
        if yolo_path is not None:
            engine = ONNXYoloPetEngine(yolo_path, cpu_threads=thresholds["cpu_threads"])
        else:
            engine = SalientPetDetector()

    detections = engine.detect_pets(rgb_np)
    model_id = str(getattr(engine, "model_id", PET_DEFAULT_MODEL_ID))

    face_ids: list[int] = []
    auto_assigned = 0
    suggested = 0
    unassigned_eligible = 0
    changed_assets: set[int] = set()

    for det in detections:
        if det.embedding_f32 is not None:
            _, emb_bytes = _normalize_visual_vec(det.embedding_f32)
        else:
            crop_pil = _extract_pet_crop_pil(
                pil_rgb,
                bbox_x=det.bbox_x,
                bbox_y=det.bbox_y,
                bbox_w=det.bbox_w,
                bbox_h=det.bbox_h,
            )
            _, emb_bytes = _embed_pet_crop(
                crop_pil,
                config,
                image_embedder=image_embedder,
                visual_model_id=thresholds["visual_model"],
                cpu_threads=thresholds["cpu_threads"],
            )

        quality_score, pixel_size, cluster_eligible = _compute_pet_quality(rgb_np, det)

        with db.write_tx() as wconn:
            fid = upsert_face_detection(
                wconn,
                asset_id=asset_id,
                bbox_x=det.bbox_x,
                bbox_y=det.bbox_y,
                bbox_w=det.bbox_w,
                bbox_h=det.bbox_h,
                landmarks_5pt=[],
                det_score=det.det_score,
                quality_score=quality_score,
                embedding_f32=emb_bytes,
                cluster_eligible=cluster_eligible,
                face_pixel_size=pixel_size,
                entity_type="pet",
                model_id=model_id,
            )
            match_res = match_face_to_people(
                wconn,
                fid,
                auto_max_dist=thresholds["auto_max_dist"],
                suggest_max_dist=thresholds["suggest_max_dist"],
                min_margin=thresholds["min_margin"],
            )
            for caid in match_res.get("changed_asset_ids", ()):
                changed_assets.add(int(caid))

        ensure_face_crop(db, config, fid, source_image=pil_rgb)
        face_ids.append(fid)

        state = str(match_res["state"])
        if state == "auto_assigned":
            auto_assigned += 1
        elif state == "auto_suggested":
            suggested += 1
        elif state == "unassigned" and cluster_eligible:
            unassigned_eligible += 1

    if enqueue_downstream:
        with db.write_tx() as wconn:
            for caid in sorted(changed_assets):
                enqueue_job(
                    wconn,
                    lane="ingest_fast",
                    job_type="text_embed",
                    dedupe_key=f"text_embed:{caid}",
                    priority=80,
                    asset_id=caid,
                )
            if unassigned_eligible > 0:
                maybe_enqueue_face_cluster(wconn)

    faces_out: list[FaceDetectionOut] = []
    if face_ids:
        with db.read_conn() as rconn:
            for fid in face_ids:
                fout = get_face_detection(rconn, fid)
                if fout is not None:
                    faces_out.append(fout)

    return {
        "asset_id": asset_id,
        "detected_count": len(faces_out),
        "faces": [f.model_dump() for f in faces_out],
        "face_ids": face_ids,
        "auto_assigned": auto_assigned,
        "suggested": suggested,
    }
