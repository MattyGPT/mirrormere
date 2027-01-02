"""Lean CPU-only InsightFace/ArcFace (SCRFD + w600k_r50) face pipeline, 160x160 crops & Chinese Whispers clustering."""

from __future__ import annotations

import contextlib
import io
import logging
import math
import os
import sqlite3
import threading
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import cv2
import httpx
import numpy as np
import pyvips
from PIL import Image, ImageOps

try:
    import onnxruntime as ort
except ImportError:  # pragma: no cover - optional in lightweight read-only standby container
    ort = None  # type: ignore[assignment]

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database, is_sqlite_lock_error
from mirrormere.db.queries.faces import (
    DEFAULT_MIN_MARGIN,
    FACE_EMBEDDING_DIM,
    delete_unassigned_faces_for_asset,
    match_face_to_people,
    upsert_face_detection,
)
from mirrormere.db.queries.jobs import current_time_ms, enqueue_job
from mirrormere.db.queries.settings import get_setting
from mirrormere.worker.handlers.proxies import (
    _decode_to_vips_thumbnail,
    ensure_proxy,
    proxy_rel_path,
)

logger = logging.getLogger(__name__)

BUFFALO_L_MODEL_ID = "insightface/buffalo_l"
BUFFALO_L_DOWNLOAD_URL = (
    "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
)
DET_MODEL_FILENAME = "det_10g.onnx"
REC_MODEL_FILENAME = "w600k_r50.onnx"
LANDMARK_106_FILENAME = "2d106det.onnx"
BLINK_EAR_THRESHOLD = 0.20

FACE_CROP_SIZE = 160
FACE_CROP_MARGIN_SCALE = 1.5  # ~25% padding on each side around the face bounding box
MIN_FACE_PIXEL_SIZE = 40
MIN_FACE_SHARPNESS = 15.0
MIN_EYE_SYMMETRY_RATIO = 0.25
DET_FLOOR_SCORE = 0.45
DEFAULT_DET_MIN_SCORE = 0.60

FACE_CLUSTER_PRIORITY = 60
FACE_CLUSTER_INITIAL_THRESHOLD = 20
FACE_CLUSTER_INCREMENTAL_THRESHOLD = 250
FACE_CLUSTER_DEBOUNCE_MS = 60_000
FACE_CLUSTER_WATERMARK_KEY = "face_cluster_last_max_face_id"
FACE_CLUSTER_REVISION_KEY = "face_cluster_revision"
_PROTOTYPE_MATCH_BATCH_SIZE = 100
_CLUSTER_ASSIGN_BATCH_SIZE = 2000

# Canonical 112x112 ArcFace 5-point reference landmarks (left eye, right eye, nose, left mouth, right mouth)
ARCFACE_REF_LMK_112 = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float32,
)

_ENGINE_LOCK = threading.Lock()
_ENGINE_CACHE: dict[tuple[str, int], list[ONNXFaceEngine]] = {}
_ENGINE_RR = 0
_LMK106_LOCK = threading.Lock()
_LMK106_CACHE: dict[str, ort.InferenceSession] = {}
_CROP_LOCK_STRIPES = 256
_CROP_LOCKS: tuple[threading.Lock, ...] = tuple(
    threading.Lock() for _ in range(_CROP_LOCK_STRIPES)
)
HNSW_KNN_THRESHOLD = 2000


def clear_face_engine_caches() -> int:
    """Release cached ONNX face/landmark sessions during worker idle periods."""
    cleared = 0
    with _ENGINE_LOCK:
        cleared += sum(len(pool) for pool in _ENGINE_CACHE.values())
        _ENGINE_CACHE.clear()
    with _LMK106_LOCK:
        cleared += len(_LMK106_CACHE)
        _LMK106_CACHE.clear()
    return cleared


@dataclass(frozen=True, slots=True)
class DetectedFace:
    """Normalized face detection + 5-point landmarks + L2-normalized 512-d ArcFace embedding."""

    bbox_x: float
    bbox_y: float
    bbox_w: float
    bbox_h: float
    landmarks_5pt: list[list[float]]  # 5 [x, y] normalized to [0, 1]
    det_score: float
    embedding_f32: np.ndarray  # shape (512,), dtype float32
    face_pixel_size: int | None = None
    sharpness_score: float | None = None
    yaw_deg: float | None = None
    pitch_deg: float | None = None
    roll_deg: float | None = None


class FaceEngine(Protocol):
    """Protocol implemented by ONNXFaceEngine and injectable offline test engines."""

    model_id: str

    def detect_and_embed(self, rgb_image: np.ndarray) -> list[DetectedFace]: ...


def build_cpu_session_options(
    intra_op_threads: int = 4,
) -> tuple[ort.SessionOptions, list[tuple[str, dict[str, str]]]]:
    """Build strictly CPU-only ONNX Runtime session options (0 MiB GPU VRAM)."""
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = max(1, int(intra_op_threads))
    opts.inter_op_num_threads = 1
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    opts.enable_mem_pattern = True
    opts.enable_cpu_mem_arena = True
    opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
    opts.add_session_config_entry("session.set_denormal_as_zero", "1")
    providers: list[tuple[str, dict[str, str]]] = [
        ("CPUExecutionProvider", {"arena_extend_strategy": "kSameAsRequested"})
    ]
    return opts, providers


def ensure_buffalo_l_models(
    models_dir: Path,
    *,
    download_url: str = BUFFALO_L_DOWNLOAD_URL,
    timeout_s: float = 300.0,
) -> tuple[Path, Path]:
    """Ensure lean buffalo_l ONNX files (ONLY det_10g.onnx & w600k_r50.onnx) exist locally."""
    models_dir.mkdir(parents=True, exist_ok=True)
    det_path = models_dir / DET_MODEL_FILENAME
    rec_path = models_dir / REC_MODEL_FILENAME
    if (
        det_path.is_file()
        and det_path.stat().st_size > 0
        and rec_path.is_file()
        and rec_path.stat().st_size > 0
    ):
        return det_path, rec_path

    tmp_zip = models_dir / f".buffalo_l.{os.getpid()}.{threading.get_ident()}.zip.tmp"
    logger.info("Downloading lean buffalo_l face models (%s, %s) to %s", DET_MODEL_FILENAME, REC_MODEL_FILENAME, models_dir)
    try:
        with httpx.Client(follow_redirects=True, timeout=timeout_s) as client, client.stream(
            "GET", download_url
        ) as resp:
            resp.raise_for_status()
            with open(tmp_zip, "wb") as fh:
                for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                    if chunk:
                        fh.write(chunk)

        wanted = {DET_MODEL_FILENAME: det_path, REC_MODEL_FILENAME: rec_path}
        extracted: set[str] = set()
        with zipfile.ZipFile(tmp_zip, "r") as zf:
            for member in zf.infolist():
                base = Path(member.filename).name
                if base not in wanted or base in extracted:
                    continue
                target = wanted[base]
                tmp_out = models_dir / f".{base}.{os.getpid()}.{threading.get_ident()}.tmp"
                try:
                    with zf.open(member, "r") as src, open(tmp_out, "wb") as dst:
                        while True:
                            buf = src.read(1024 * 1024)
                            if not buf:
                                break
                            dst.write(buf)
                    os.replace(tmp_out, target)
                    extracted.add(base)
                except Exception:
                    if tmp_out.exists():
                        with contextlib.suppress(OSError):
                            tmp_out.unlink()
                    raise

        missing = set(wanted.keys()) - extracted
        if missing:
            raise RuntimeError(f"buffalo_l archive missing required ONNX files: {sorted(missing)}")
    finally:
        if tmp_zip.exists():
            with contextlib.suppress(OSError):
                tmp_zip.unlink()

    return det_path, rec_path


def estimate_similarity_transform(src_pts: np.ndarray, dst_pts: np.ndarray) -> np.ndarray:
    """Compute 2x3 2D similarity transform matrix (Umeyama) mapping src_pts (5,2) -> dst_pts (5,2)."""
    src = np.asarray(src_pts, dtype=np.float64)
    dst = np.asarray(dst_pts, dtype=np.float64)
    num = src.shape[0]
    src_mean = src.mean(axis=0)
    dst_mean = dst.mean(axis=0)
    src_demean = src - src_mean
    dst_demean = dst - dst_mean

    cov = (dst_demean.T @ src_demean) / float(num)
    d = np.ones(2, dtype=np.float64)
    if np.linalg.det(cov) < 0:
        d[1] = -1.0

    u, s, vh = np.linalg.svd(cov)
    rank = np.linalg.matrix_rank(cov)
    if rank == 0:
        return np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float32)

    rot = u @ np.diag(d) @ vh
    if rank == 2 and np.linalg.det(u) * np.linalg.det(vh) < 0:
        d_fix = np.array([1.0, -1.0], dtype=np.float64)
        rot = u @ np.diag(d_fix) @ vh
        scale_num = float(np.sum(s * d_fix))
    else:
        scale_num = float(np.sum(s * d))

    src_var = float(np.sum(src_demean**2) / float(num))
    scale = scale_num / src_var if src_var > 1e-12 else 1.0
    trans = dst_mean - scale * (rot @ src_mean)

    mat = np.zeros((2, 3), dtype=np.float32)
    mat[:, :2] = (scale * rot).astype(np.float32)
    mat[:, 2] = trans.astype(np.float32)
    return mat


def align_face_112(rgb_image: np.ndarray, landmarks_5pt_px: np.ndarray) -> np.ndarray:
    """Align a detected face onto canonical 112x112 ArcFace geometry via 5-point Umeyama warp."""
    mat = estimate_similarity_transform(landmarks_5pt_px, ARCFACE_REF_LMK_112)
    return cv2.warpAffine(
        rgb_image,
        mat,
        (112, 112),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(0, 0, 0),
    )


def _nms(boxes: np.ndarray, scores: np.ndarray, iou_threshold: float = 0.4) -> list[int]:
    if boxes.size == 0:
        return []
    x1 = boxes[:, 0]
    y1 = boxes[:, 1]
    x2 = boxes[:, 2]
    y2 = boxes[:, 3]
    areas = np.maximum(0.0, x2 - x1 + 1.0) * np.maximum(0.0, y2 - y1 + 1.0)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        w = np.maximum(0.0, xx2 - xx1 + 1.0)
        h = np.maximum(0.0, yy2 - yy1 + 1.0)
        inter = w * h
        ovr = inter / np.maximum(areas[i] + areas[order[1:]] - inter, 1e-6)
        inds = np.where(ovr <= iou_threshold)[0]
        order = order[inds + 1]
    return keep


class ONNXFaceEngine:
    """Lean CPU-only ONNX Runtime face engine loading ONLY det_10g.onnx + w600k_r50.onnx (0 MiB VRAM)."""

    model_id: str = BUFFALO_L_MODEL_ID

    def __init__(
        self,
        models_dir: Path,
        *,
        intra_op_threads: int = 4,
        det_size: tuple[int, int] = (640, 640),
        det_floor: float = DET_FLOOR_SCORE,
        nms_threshold: float = 0.4,
        auto_download: bool = True,
    ) -> None:
        self.models_dir = models_dir
        self.intra_op_threads = max(1, int(intra_op_threads))
        self.det_size = det_size
        self.det_floor = float(det_floor)
        self.nms_threshold = float(nms_threshold)
        self.auto_download = auto_download

        self.session_options, self.providers = build_cpu_session_options(self.intra_op_threads)
        self._init_lock = threading.Lock()
        self._det_sess: ort.InferenceSession | None = None
        self._rec_sess: ort.InferenceSession | None = None
        self._anchor_cache: dict[tuple[int, int, int], np.ndarray] = {}

    def _ensure_sessions(self) -> tuple[ort.InferenceSession, ort.InferenceSession]:
        if self._det_sess is not None and self._rec_sess is not None:
            return self._det_sess, self._rec_sess
        with self._init_lock:
            if self._det_sess is not None and self._rec_sess is not None:
                return self._det_sess, self._rec_sess

            det_path = self.models_dir / DET_MODEL_FILENAME
            rec_path = self.models_dir / REC_MODEL_FILENAME
            if self.auto_download:
                det_path, rec_path = ensure_buffalo_l_models(self.models_dir)
            elif not (det_path.is_file() and rec_path.is_file()):
                raise FileNotFoundError(
                    f"Missing ONNX face model(s) in {self.models_dir}: "
                    f"{DET_MODEL_FILENAME}, {REC_MODEL_FILENAME}"
                )

            self._det_sess = ort.InferenceSession(
                str(det_path),
                sess_options=self.session_options,
                providers=self.providers,
            )
            self._rec_sess = ort.InferenceSession(
                str(rec_path),
                sess_options=self.session_options,
                providers=self.providers,
            )
            return self._det_sess, self._rec_sess

    def _get_anchors(self, height: int, width: int, stride: int, num_anchors: int = 2) -> np.ndarray:
        key = (height, width, stride)
        cached = self._anchor_cache.get(key)
        if cached is not None:
            return cached
        centers = np.stack(np.mgrid[:height, :width][::-1], axis=-1).astype(np.float32)
        centers = (centers * float(stride)).reshape((-1, 2))
        if num_anchors > 1:
            centers = np.stack([centers] * num_anchors, axis=1).reshape((-1, 2))
        self._anchor_cache[key] = centers
        return centers

    def _detect_scrfd(
        self,
        det_sess: ort.InferenceSession,
        rgb_image: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        orig_h, orig_w = rgb_image.shape[:2]
        in_w, in_h = self.det_size
        im_ratio = float(orig_h) / float(orig_w)
        model_ratio = float(in_h) / float(in_w)
        if im_ratio > model_ratio:
            new_h = in_h
            new_w = max(1, int(round(new_h / im_ratio)))
        else:
            new_w = in_w
            new_h = max(1, int(round(new_w * im_ratio)))
        det_scale = float(new_h) / float(orig_h)

        resized = cv2.resize(rgb_image, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
        padded = np.zeros((in_h, in_w, 3), dtype=np.uint8)
        padded[:new_h, :new_w, :] = resized

        # SCRFD expects normalized BGR-like or RGB mean-subtracted float32 NCHW
        blob = (padded.astype(np.float32) - 127.5) / 128.0
        blob = np.transpose(blob, (2, 0, 1))[np.newaxis, ...]

        input_name = det_sess.get_inputs()[0].name
        outputs = det_sess.run(None, {input_name: blob})

        strides = (8, 16, 32)
        fmc = 3
        scores_list: list[np.ndarray] = []
        bboxes_list: list[np.ndarray] = []
        kps_list: list[np.ndarray] = []

        for idx, stride in enumerate(strides):
            scores = outputs[idx].reshape(-1)
            bbox_preds = outputs[idx + fmc].reshape(-1, 4) * float(stride)
            kps_preds = outputs[idx + fmc * 2].reshape(-1, 10) * float(stride)

            fh = in_h // stride
            fw = in_w // stride
            anchors = self._get_anchors(fh, fw, stride, num_anchors=2)

            pos_inds = np.where(scores >= self.det_floor)[0]
            if pos_inds.size == 0:
                continue

            sel_scores = scores[pos_inds]
            sel_anchors = anchors[pos_inds]
            sel_bbox = bbox_preds[pos_inds]
            sel_kps = kps_preds[pos_inds]

            # distance2bbox
            x1 = sel_anchors[:, 0] - sel_bbox[:, 0]
            y1 = sel_anchors[:, 1] - sel_bbox[:, 1]
            x2 = sel_anchors[:, 0] + sel_bbox[:, 2]
            y2 = sel_anchors[:, 1] + sel_bbox[:, 3]
            bboxes = np.stack([x1, y1, x2, y2], axis=-1)

            # distance2kps (5 points)
            kps = np.empty((pos_inds.size, 5, 2), dtype=np.float32)
            for p in range(5):
                kps[:, p, 0] = sel_anchors[:, 0] + sel_kps[:, p * 2]
                kps[:, p, 1] = sel_anchors[:, 1] + sel_kps[:, p * 2 + 1]

            scores_list.append(sel_scores)
            bboxes_list.append(bboxes)
            kps_list.append(kps)

        if not scores_list:
            return (
                np.empty((0, 4), dtype=np.float32),
                np.empty((0,), dtype=np.float32),
                np.empty((0, 5, 2), dtype=np.float32),
            )

        all_scores = np.concatenate(scores_list, axis=0)
        all_boxes = np.concatenate(bboxes_list, axis=0) / det_scale
        all_kps = np.concatenate(kps_list, axis=0) / det_scale

        keep = _nms(all_boxes, all_scores, self.nms_threshold)
        return all_boxes[keep], all_scores[keep], all_kps[keep]

    def _embed_arcface(
        self,
        rec_sess: ort.InferenceSession,
        aligned_rgb_112: np.ndarray,
    ) -> np.ndarray:
        blob = (aligned_rgb_112.astype(np.float32) - 127.5) / 127.5
        blob = np.transpose(blob, (2, 0, 1))[np.newaxis, ...]
        input_name = rec_sess.get_inputs()[0].name
        emb = rec_sess.run(None, {input_name: blob})[0].reshape(-1).astype(np.float32)
        norm = float(np.linalg.norm(emb))
        if norm > 0.0:
            emb = emb / np.float32(norm)
        return emb

    def detect_and_embed(self, rgb_image: np.ndarray) -> list[DetectedFace]:
        if rgb_image.ndim != 3 or rgb_image.shape[0] < 16 or rgb_image.shape[1] < 16:
            return []

        det_sess, rec_sess = self._ensure_sessions()
        orig_h, orig_w = rgb_image.shape[:2]
        boxes, scores, kps_all = self._detect_scrfd(det_sess, rgb_image)

        results: list[DetectedFace] = []
        for box, score, kps_px in zip(boxes, scores, kps_all, strict=True):
            x1 = float(np.clip(box[0], 0.0, orig_w - 1))
            y1 = float(np.clip(box[1], 0.0, orig_h - 1))
            x2 = float(np.clip(box[2], x1 + 1.0, orig_w))
            y2 = float(np.clip(box[3], y1 + 1.0, orig_h))

            bbox_x = x1 / float(orig_w)
            bbox_y = y1 / float(orig_h)
            bbox_w = max(1e-4, min(1.0 - bbox_x, (x2 - x1) / float(orig_w)))
            bbox_h = max(1e-4, min(1.0 - bbox_y, (y2 - y1) / float(orig_h)))

            aligned = align_face_112(rgb_image, kps_px)
            emb = self._embed_arcface(rec_sess, aligned)

            norm_lmk = [
                [
                    float(np.clip(pt[0] / float(orig_w), 0.0, 1.0)),
                    float(np.clip(pt[1] / float(orig_h), 0.0, 1.0)),
                ]
                for pt in kps_px
            ]
            results.append(
                DetectedFace(
                    bbox_x=bbox_x,
                    bbox_y=bbox_y,
                    bbox_w=bbox_w,
                    bbox_h=bbox_h,
                    landmarks_5pt=norm_lmk,
                    det_score=float(np.clip(score, 0.0, 1.0)),
                    embedding_f32=emb,
                    face_pixel_size=int(round(min(x2 - x1, y2 - y1))),
                )
            )
        return results


def _get_default_face_engine(
    config: BootstrapConfig,
    intra_op_threads: int,
    *,
    pool_size: int = 1,
) -> ONNXFaceEngine:
    """Return a CPU-only ONNXFaceEngine from a bounded round-robin pool (0 MiB VRAM).

    Evicts stale thread-count entries for the same `models_dir` so adaptive switching
    between baseline and boosted thread counts never retains duplicate ORT sessions in RAM.
    """
    global _ENGINE_RR
    models_dir = config.data_dir / "models" / "buffalo_l"
    resolved_dir = str(models_dir.resolve())
    threads = max(1, int(intra_op_threads))
    target_pool = max(1, min(4, int(pool_size)))
    key = (resolved_dir, threads)
    with _ENGINE_LOCK:
        stale_keys = [k for k in _ENGINE_CACHE if k[0] == resolved_dir and k != key]
        for sk in stale_keys:
            _ENGINE_CACHE.pop(sk, None)

        pool = _ENGINE_CACHE.get(key)
        if pool is None:
            pool = []
            _ENGINE_CACHE[key] = pool
        if len(pool) > target_pool:
            del pool[target_pool:]
        while len(pool) < target_pool:
            pool.append(ONNXFaceEngine(models_dir, intra_op_threads=threads))

        idx = _ENGINE_RR % len(pool)
        _ENGINE_RR += 1
        return pool[idx]


def _compute_crop_laplacian_var(rgb_image: np.ndarray, face: DetectedFace) -> float:
    h, w = rgb_image.shape[:2]
    x1 = max(0, int(math.floor(face.bbox_x * w)))
    y1 = max(0, int(math.floor(face.bbox_y * h)))
    x2 = min(w, int(math.ceil((face.bbox_x + face.bbox_w) * w)))
    y2 = min(h, int(math.ceil((face.bbox_y + face.bbox_h) * h)))
    if x2 - x1 < 4 or y2 - y1 < 4:
        return 0.0
    crop = rgb_image[y1:y2, x1:x2]
    # Standard Rec.601 luminance grayscale in float32
    gray = (
        0.299 * crop[:, :, 0].astype(np.float32)
        + 0.587 * crop[:, :, 1].astype(np.float32)
        + 0.114 * crop[:, :, 2].astype(np.float32)
    )
    if max(gray.shape[0], gray.shape[1]) > 112:
        gray = cv2.resize(gray, (112, 112), interpolation=cv2.INTER_AREA)
    lap = (
        -4.0 * gray[1:-1, 1:-1]
        + gray[:-2, 1:-1]
        + gray[2:, 1:-1]
        + gray[1:-1, :-2]
        + gray[1:-1, 2:]
    )
    return float(np.var(lap))


def _to_gray_f32(image: np.ndarray) -> np.ndarray:
    """Convert RGB or grayscale image slice into float32 Rec.601 luminance."""
    if image.ndim == 2:
        return image.astype(np.float32, copy=False)
    return (
        0.299 * image[:, :, 0].astype(np.float32)
        + 0.587 * image[:, :, 1].astype(np.float32)
        + 0.114 * image[:, :, 2].astype(np.float32)
    )


def _laplacian_var_gray(gray: np.ndarray) -> float:
    if gray.shape[0] < 3 or gray.shape[1] < 3:
        return 0.0
    arr = gray
    if max(arr.shape[0], arr.shape[1]) > 64:
        scale = 64.0 / float(max(arr.shape[0], arr.shape[1]))
        new_w = max(3, int(round(arr.shape[1] * scale)))
        new_h = max(3, int(round(arr.shape[0] * scale)))
        arr = cv2.resize(arr, (new_w, new_h), interpolation=cv2.INTER_AREA)
    lap = (
        -4.0 * arr[1:-1, 1:-1]
        + arr[:-2, 1:-1]
        + arr[2:, 1:-1]
        + arr[1:-1, :-2]
        + arr[1:-1, 2:]
    )
    return float(np.var(lap))


def _estimate_eye_crop_ear(eye_gray: np.ndarray) -> float:
    """Deterministic <1ms CPU-only Eye Aspect Ratio proxy from an eye crop's vertical-edge/opening contrast.

    Open eyes exhibit strong vertical edges (iris/pupil boundaries against sclera) and horizontal
    column intensity variation relative to horizontal eyelid edges; closed/blinking eyes are either
    uniform skin or a thin horizontal crease with minimal vertical-edge ratio -> EAR < 0.20.
    """
    if eye_gray.shape[0] < 4 or eye_gray.shape[1] < 4:
        return 0.25

    norm = cv2.resize(eye_gray, (32, 20), interpolation=cv2.INTER_AREA).astype(np.float32)
    # Focus on central eye aperture region (excludes eyebrow at top and cheek at bottom)
    gx = np.abs(norm[4:16, 7:27] - norm[4:16, 5:25]) * 0.5  # vertical edges (iris/sclera)
    gy = np.abs(norm[5:17, 6:26] - norm[3:15, 6:26]) * 0.5  # horizontal edges (eyelid crease)

    vx = float(np.mean(gx))
    vy = float(np.mean(gy))

    mid_band = norm[6:14, 6:26]
    col_profile = np.mean(mid_band, axis=0)
    col_std = float(np.std(col_profile))

    # Ratio of vertical-edge energy (iris/sclera) to horizontal-edge energy (eyelid crease)
    edge_ratio = vx / (vy + 1.0)
    # Contrast gate: smooth/uniform closed eyelid has near-zero vx and col_std
    contrast_factor = min(1.0, (vx + col_std) / 14.0)
    openness = min(1.0, edge_ratio / 1.05) * contrast_factor

    ear = 0.04 + 0.34 * openness
    return round(float(max(0.02, min(0.45, ear))), 4)


def _get_optional_106_session(models_dir: Path | None) -> ort.InferenceSession | None:
    if models_dir is None:
        return None
    model_path = models_dir / LANDMARK_106_FILENAME
    if not model_path.is_file() or model_path.stat().st_size == 0:
        return None
    key = str(model_path.resolve())
    with _LMK106_LOCK:
        cached = _LMK106_CACHE.get(key)
        if cached is not None:
            return cached
        opts, providers = build_cpu_session_options(intra_op_threads=2)
        sess = ort.InferenceSession(str(model_path), sess_options=opts, providers=providers)
        _LMK106_CACHE[key] = sess
        return sess


def _compute_ear_from_106_landmarks(
    rgb_image: np.ndarray,
    x1: float,
    y1: float,
    bw: float,
    bh: float,
    sess: ort.InferenceSession,
) -> float | None:
    """Compute exact 6-point Soukupova-Cech EAR via optional buffalo_l 2d106det.onnx (0 MiB VRAM)."""
    in_meta = sess.get_inputs()[0]
    in_shape = in_meta.shape
    in_size = int(in_shape[2]) if len(in_shape) >= 4 and isinstance(in_shape[2], int) else 192

    cx = x1 + bw * 0.5
    cy = y1 + bh * 0.5
    scale = float(in_size) / max(max(bw, bh) * 1.5, 1.0)
    mat = np.array(
        [
            [scale, 0.0, float(in_size) * 0.5 - cx * scale],
            [0.0, scale, float(in_size) * 0.5 - cy * scale],
        ],
        dtype=np.float32,
    )
    warped = cv2.warpAffine(
        rgb_image,
        mat,
        (in_size, in_size),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(0, 0, 0),
    )
    blob = np.transpose(warped.astype(np.float32), (2, 0, 1))[np.newaxis, ...]
    out = sess.run(None, {in_meta.name: blob})[0].reshape(-1)
    if out.size < 212:
        return None
    pts = out[:212].reshape(106, 2)
    pts = (pts + 1.0) * (float(in_size) * 0.5)

    def _ear6(p1: int, p2: int, p3: int, p4: int, p5: int, p6: int) -> float | None:
        horiz = float(np.linalg.norm(pts[p1] - pts[p4]))
        if horiz < 1e-4:
            return None
        v1 = float(np.linalg.norm(pts[p2] - pts[p6]))
        v2 = float(np.linalg.norm(pts[p3] - pts[p5]))
        return (v1 + v2) / (2.0 * horiz)

    # InsightFace 2d106det canonical eye landmark indices (left eye 35..42, right eye 89..96)
    ear_l = _ear6(35, 36, 38, 39, 41, 42)
    ear_r = _ear6(89, 90, 92, 93, 95, 96)
    valid = [e for e in (ear_l, ear_r) if e is not None and math.isfinite(e)]
    if not valid:
        return None
    return round(float(max(0.0, min(1.0, min(valid)))), 4)


def compute_face_culling_metrics(
    rgb_image: np.ndarray,
    bbox: Sequence[float],
    keypoints_5: Sequence[Sequence[float]] | np.ndarray | None = None,
    *,
    models_dir: Path | None = None,
) -> tuple[float | None, float | None, float | None, bool]:
    """Compute deterministic CPU-only (ear_min, eye_sharpness, smile_score, is_blinking).

    - `eye_sharpness`: Laplacian variance strictly over left/right eye crops around the 5-pt
      SCRFD eye keypoints (or upper-third bbox fallback).
    - `ear_min` / `is_blinking`: uses optional `2d106det.onnx` if present in `models_dir`,
      otherwise a deterministic <1ms eye-crop vertical-edge/contrast ratio heuristic
      (`is_blinking = True` when `ear_min < 0.20`).
    - `smile_score`: normalized [0.0, 1.0] ratio of mouth-corner width to inter-ocular width.
    """
    if rgb_image.ndim < 2 or rgb_image.shape[0] < 8 or rgb_image.shape[1] < 8 or len(bbox) < 4:
        return None, None, None, False

    img_h, img_w = int(rgb_image.shape[0]), int(rgb_image.shape[1])
    bx, by, bw_raw, bh_raw = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))

    # Accept either normalized [0..1] bbox or pixel-space [x, y, w, h] bbox
    is_norm_bbox = max(abs(bx), abs(by), abs(bw_raw), abs(bh_raw)) <= 1.05
    if is_norm_bbox:
        x1 = bx * float(img_w)
        y1 = by * float(img_h)
        bw = bw_raw * float(img_w)
        bh = bh_raw * float(img_h)
    else:
        x1, y1, bw, bh = bx, by, bw_raw, bh_raw

    if bw < 4.0 or bh < 4.0:
        return None, None, None, False

    pts_px: list[tuple[float, float]] = []
    if keypoints_5 is not None and len(keypoints_5) >= 2:
        raw_pts = [(float(pt[0]), float(pt[1])) for pt in keypoints_5 if len(pt) >= 2]
        if raw_pts:
            max_kp = max(max(abs(px), abs(py)) for px, py in raw_pts)
            is_norm_kp = max_kp <= 1.05
            if is_norm_kp:
                pts_px = [(px * float(img_w), py * float(img_h)) for px, py in raw_pts]
            else:
                pts_px = raw_pts

    # Eye centers + crop radii (5-point keypoints or upper-third bbox fallback)
    iod: float | None = None
    if len(pts_px) >= 2:
        le_x, le_y = pts_px[0]
        re_x, re_y = pts_px[1]
        iod = math.hypot(re_x - le_x, re_y - le_y)

    if iod is not None and iod >= 4.0:
        eye_centers = [pts_px[0], pts_px[1]]
        rx = max(6, int(round(iod * 0.28)))
        ry = max(5, int(round(iod * 0.18)))
    else:
        eye_centers = [
            (x1 + bw * 0.30, y1 + bh * 0.33),
            (x1 + bw * 0.70, y1 + bh * 0.33),
        ]
        rx = max(6, int(round(bw * 0.14)))
        ry = max(5, int(round(bh * 0.10)))

    eye_sharp_vals: list[float] = []
    eye_ear_vals: list[float] = []
    for cx, cy in eye_centers:
        ex1 = max(0, int(math.floor(cx - rx)))
        ey1 = max(0, int(math.floor(cy - ry)))
        ex2 = min(img_w, int(math.ceil(cx + rx)))
        ey2 = min(img_h, int(math.ceil(cy + ry)))
        if ex2 - ex1 < 4 or ey2 - ey1 < 4:
            continue
        eye_gray = _to_gray_f32(rgb_image[ey1:ey2, ex1:ex2])
        eye_sharp_vals.append(_laplacian_var_gray(eye_gray))
        eye_ear_vals.append(_estimate_eye_crop_ear(eye_gray))

    eye_sharpness = (
        round(float(sum(eye_sharp_vals) / len(eye_sharp_vals)), 4) if eye_sharp_vals else None
    )

    ear_min: float | None = None
    sess_106 = _get_optional_106_session(models_dir)
    if sess_106 is not None:
        try:
            ear_min = _compute_ear_from_106_landmarks(rgb_image, x1, y1, bw, bh, sess_106)
        except Exception as exc:
            logger.debug("Optional 2d106det.onnx landmark pass skipped: %s", exc)
            ear_min = None

    if ear_min is None and eye_ear_vals:
        ear_min = round(float(min(eye_ear_vals)), 4)

    is_blinking = bool(ear_min is not None and ear_min < BLINK_EAR_THRESHOLD)

    smile_score: float | None = None
    if len(pts_px) >= 5 and iod is not None and iod > 1e-3:
        lm_x, lm_y = pts_px[3]
        rm_x, rm_y = pts_px[4]
        mouth_w = math.hypot(rm_x - lm_x, rm_y - lm_y)
        ratio = mouth_w / iod
        # Neutral faces sit around ~0.68-0.82; wide smiles sit around ~0.95-1.15+
        smile_score = round(max(0.0, min(1.0, (ratio - 0.65) / 0.45)), 4)

    return ear_min, eye_sharpness, smile_score, is_blinking


def evaluate_face_quality(
    rgb_image: np.ndarray,
    face: DetectedFace,
    *,
    det_min_score: float = DEFAULT_DET_MIN_SCORE,
    min_face_px: int = MIN_FACE_PIXEL_SIZE,
    min_sharpness: float = MIN_FACE_SHARPNESS,
    min_eye_symmetry: float = MIN_EYE_SYMMETRY_RATIO,
) -> dict[str, Any]:
    """Evaluate face size, sharpness, and 5-keypoint pose symmetry for cluster_eligible gating."""
    h, w = rgb_image.shape[:2]
    px_w = face.bbox_w * float(w)
    px_h = face.bbox_h * float(h)
    face_pixel_size = (
        int(face.face_pixel_size)
        if face.face_pixel_size is not None
        else int(round(min(px_w, px_h)))
    )

    sharpness_var = (
        float(face.sharpness_score)
        if face.sharpness_score is not None
        else _compute_crop_laplacian_var(rgb_image, face)
    )

    # 5-keypoint pose symmetry (left eye, right eye, nose)
    yaw_deg = face.yaw_deg
    pitch_deg = face.pitch_deg
    roll_deg = face.roll_deg
    symmetry_ratio = 1.0
    pose_ok = True

    if len(face.landmarks_5pt) >= 3:
        le_x = float(face.landmarks_5pt[0][0]) * float(w)
        le_y = float(face.landmarks_5pt[0][1]) * float(h)
        re_x = float(face.landmarks_5pt[1][0]) * float(w)
        re_y = float(face.landmarks_5pt[1][1]) * float(h)
        nose_x = float(face.landmarks_5pt[2][0]) * float(w)

        min_eye_x = min(le_x, re_x)
        max_eye_x = max(le_x, re_x)
        eye_dx = max_eye_x - min_eye_x

        d_left = abs(nose_x - min_eye_x)
        d_right = abs(max_eye_x - nose_x)
        max_side = max(d_left, d_right, 1e-6)
        symmetry_ratio = min(d_left, d_right) / max_side

        nose_between_eyes = min_eye_x <= nose_x <= max_eye_x
        pose_ok = (eye_dx >= 8.0) and nose_between_eyes and (symmetry_ratio >= min_eye_symmetry)

        if yaw_deg is None:
            yaw_deg = round(((d_left - d_right) / max(eye_dx, 1.0)) * 45.0, 2)
        if roll_deg is None:
            roll_deg = round(math.degrees(math.atan2(re_y - le_y, max(re_x - le_x, 1e-6))), 2)

    det_ok = float(face.det_score) >= float(det_min_score)
    size_ok = face_pixel_size >= int(min_face_px)
    sharp_ok = sharpness_var >= float(min_sharpness)
    cluster_eligible = bool(det_ok and size_ok and sharp_ok and pose_ok)

    size_norm = min(1.0, max(0.0, face_pixel_size / 120.0))
    sharp_norm = min(1.0, max(0.0, sharpness_var / 150.0))
    pose_norm = min(1.0, max(0.0, symmetry_ratio)) if pose_ok else min(0.35, symmetry_ratio)
    quality_score = round(
        max(
            0.0,
            min(
                1.0,
                0.35 * float(face.det_score)
                + 0.25 * size_norm
                + 0.20 * sharp_norm
                + 0.20 * pose_norm,
            ),
        ),
        4,
    )

    return {
        "quality_score": quality_score,
        "cluster_eligible": cluster_eligible,
        "face_pixel_size": face_pixel_size,
        "sharpness_var": round(sharpness_var, 4),
        "symmetry_ratio": round(symmetry_ratio, 4),
        "yaw_deg": yaw_deg,
        "pitch_deg": pitch_deg,
        "roll_deg": roll_deg,
    }


def _face_crop_rel_path(face_id: int) -> str:
    shard = f"{face_id % 256:02x}"
    return f"faces/{shard}/{face_id}.webp"


def _get_crop_lock(face_id: int) -> threading.Lock:
    return _CROP_LOCKS[int(face_id) % _CROP_LOCK_STRIPES]


def _compute_face_crop_box(
    img_w: int,
    img_h: int,
    *,
    bbox_x: float,
    bbox_y: float,
    bbox_w: float,
    bbox_h: float,
) -> tuple[int, int, int, int]:
    """Compute a padded square (~25% margin) pixel box around a normalized face bbox."""
    cx = (bbox_x + bbox_w * 0.5) * float(img_w)
    cy = (bbox_y + bbox_h * 0.5) * float(img_h)
    side = max(bbox_w * float(img_w), bbox_h * float(img_h)) * FACE_CROP_MARGIN_SCALE
    side = max(side, 16.0)
    half = side * 0.5

    x1 = int(round(max(0.0, cx - half)))
    y1 = int(round(max(0.0, cy - half)))
    x2 = int(round(min(float(img_w), cx + half)))
    y2 = int(round(min(float(img_h), cy + half)))

    if x2 <= x1:
        x1 = min(x1, max(0, img_w - 1))
        x2 = min(img_w, x1 + 1)
    if y2 <= y1:
        y1 = min(y1, max(0, img_h - 1))
        y2 = min(img_h, y1 + 1)
    return x1, y1, x2, y2


def _write_bytes_atomic(data: bytes, target_path: Path) -> Path:
    """Atomically write bytes to target_path via a same-directory .tmp file + os.replace."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = (
        target_path.parent
        / f".tmp.{target_path.stem}.{os.getpid()}.{threading.get_ident()}.webp"
    )
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(data)
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise
    return target_path


def _crop_and_save_face_webp(
    pil_img: Image.Image,
    *,
    bbox_x: float,
    bbox_y: float,
    bbox_w: float,
    bbox_h: float,
    target_path: Path,
) -> Path:
    """Crop a padded square (~25% margin) around normalized bbox, resize 160x160, write atomically."""
    rgb = pil_img.convert("RGB")
    img_w, img_h = rgb.size
    x1, y1, x2, y2 = _compute_face_crop_box(
        img_w, img_h, bbox_x=bbox_x, bbox_y=bbox_y, bbox_w=bbox_w, bbox_h=bbox_h
    )
    cropped = rgb.crop((x1, y1, x2, y2)).resize(
        (FACE_CROP_SIZE, FACE_CROP_SIZE), Image.Resampling.LANCZOS
    )

    buf = io.BytesIO()
    cropped.save(buf, format="WEBP", quality=85)
    return _write_bytes_atomic(buf.getvalue(), target_path)


def _crop_and_save_face_webp_vips(
    vips_img: pyvips.Image,
    *,
    bbox_x: float,
    bbox_y: float,
    bbox_w: float,
    bbox_h: float,
    target_path: Path,
) -> Path:
    """Crop a padded square via pyvips, resize 160x160 WebP, and write atomically."""
    img_w, img_h = int(vips_img.width), int(vips_img.height)
    x1, y1, x2, y2 = _compute_face_crop_box(
        img_w, img_h, bbox_x=bbox_x, bbox_y=bbox_y, bbox_w=bbox_w, bbox_h=bbox_h
    )
    cropped = vips_img.extract_area(x1, y1, x2 - x1, y2 - y1)
    if cropped.bands == 2:
        cropped = cropped.extract_band(0)
    if cropped.bands == 1:
        cropped = cropped.colourspace("srgb")
    if cropped.bands > 3:
        cropped = cropped.extract_band(0, n=3)
    resized = cropped.thumbnail_image(
        FACE_CROP_SIZE,
        height=FACE_CROP_SIZE,
        size=pyvips.enums.Size.FORCE,
    )
    webp_bytes: bytes = resized.write_to_buffer(".webp", Q=85, strip=True)
    return _write_bytes_atomic(webp_bytes, target_path)


def _find_cached_proxy_for_face_crop(
    config: BootstrapConfig,
    asset_id: int,
    proxies_by_tier: dict[str, str],
) -> Path | None:
    """Return the fastest already-cached proxy file on disk (vlm_1024 -> grid_640 -> loupe_2560)."""
    for tier in ("vlm_1024", "grid_640", "loupe_2560"):
        seen: set[str] = set()
        candidates = []
        db_rel = proxies_by_tier.get(tier)
        if db_rel:
            seen.add(db_rel)
            candidates.append(config.proxies_dir / db_rel)
        canonical = proxy_rel_path(asset_id, tier)
        if canonical not in seen:
            candidates.append(config.proxies_dir / canonical)
        for p in candidates:
            if p.is_file() and p.stat().st_size > 0:
                return p
    return None


def _generate_face_crop_from_asset_readonly(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    bbox_x: float,
    bbox_y: float,
    bbox_w: float,
    bbox_h: float,
    target_path: Path,
) -> Path:
    """Generate a 160x160 face crop with zero SQLite writes, preferring fast proxies & pyvips shrink-on-load."""
    with db.read_conn() as rconn:
        proxies = {
            str(r["tier"]): str(r["rel_path"])
            for r in rconn.execute(
                "SELECT tier, rel_path FROM asset_proxies WHERE asset_id = ?",
                (asset_id,),
            ).fetchall()
        }
        asset = rconn.execute(
            """
            SELECT a.rel_path, a.media_type, a.is_raw, a.duration_ms, l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id = ?
            """,
            (asset_id,),
        ).fetchone()

    cached_proxy = _find_cached_proxy_for_face_crop(config, asset_id, proxies)
    if cached_proxy is not None:
        try:
            vips_img = pyvips.Image.new_from_file(str(cached_proxy), access="sequential")
            return _crop_and_save_face_webp_vips(
                vips_img,
                bbox_x=bbox_x,
                bbox_y=bbox_y,
                bbox_w=bbox_w,
                bbox_h=bbox_h,
                target_path=target_path,
            )
        except Exception as exc:
            logger.debug("pyvips face crop from proxy %s failed, falling back to Pillow: %s", cached_proxy, exc)
            with Image.open(cached_proxy) as im:
                return _crop_and_save_face_webp(
                    im,
                    bbox_x=bbox_x,
                    bbox_y=bbox_y,
                    bbox_w=bbox_w,
                    bbox_h=bbox_h,
                    target_path=target_path,
                )

    if asset is None:
        raise FileNotFoundError(f"Asset {asset_id} not found for face crop")

    src_path = Path(str(asset["root_path"])).expanduser().resolve() / str(asset["rel_path"])
    if not src_path.is_file():
        raise FileNotFoundError(f"Source file for asset {asset_id} not found: {src_path}")

    # Fast zero-write decode via pyvips shrink-on-load (never decodes 40MP+ originals in Pillow)
    try:
        vips_img = _decode_to_vips_thumbnail(
            src_path,
            max_edge=1024,
            media_type=str(asset["media_type"] or "photo"),
            is_raw=bool(asset["is_raw"]),
            tier="vlm_1024",
            duration_ms=asset["duration_ms"],
        )
        return _crop_and_save_face_webp_vips(
            vips_img,
            bbox_x=bbox_x,
            bbox_y=bbox_y,
            bbox_w=bbox_w,
            bbox_h=bbox_h,
            target_path=target_path,
        )
    except Exception as exc:
        logger.debug("pyvips shrink-on-load face crop for asset %d failed, falling back to Pillow: %s", asset_id, exc)

    fd = os.open(src_path, os.O_RDONLY)
    try:
        with os.fdopen(fd, "rb", closefd=False) as fh, Image.open(fh) as im:
            oriented = ImageOps.exif_transpose(im)
            return _crop_and_save_face_webp(
                oriented,
                bbox_x=bbox_x,
                bbox_y=bbox_y,
                bbox_w=bbox_w,
                bbox_h=bbox_h,
                target_path=target_path,
            )
    finally:
        os.close(fd)


def ensure_face_crop(
    db: Database,
    config: BootstrapConfig,
    face_id: int,
    *,
    source_image: Image.Image | None = None,
    update_db: bool = True,
) -> Path:
    """Return existing 160x160 face crop WebP Path, or generate it atomically on demand.

    Checks deterministic `CACHE_DIR/faces/<shard>/<face_id>.webp` FIRST on disk to avoid
    SQLite read/write lock contention during concurrent UI loading.
    Exported for `GET /media/face/{face_id}` and worker face/pet handlers.
    """
    canonical_rel = _face_crop_rel_path(face_id)
    canonical_path = config.cache_dir / canonical_rel
    if canonical_path.is_file() and canonical_path.stat().st_size > 0:
        return canonical_path

    with db.read_conn() as rconn:
        row = rconn.execute(
            """
            SELECT id, asset_id, bbox_x, bbox_y, bbox_w, bbox_h, face_crop_rel_path
            FROM face_detections
            WHERE id = ?
            """,
            (face_id,),
        ).fetchone()
    if row is None:
        raise ValueError(f"Face detection {face_id} not found")

    existing_rel = str(row["face_crop_rel_path"]) if row["face_crop_rel_path"] else ""
    if existing_rel and existing_rel != canonical_rel:
        custom_path = config.cache_dir / existing_rel
        if custom_path.is_file() and custom_path.stat().st_size > 0:
            return custom_path

    lock = _get_crop_lock(face_id)
    with lock:
        if canonical_path.is_file() and canonical_path.stat().st_size > 0:
            return canonical_path

        if source_image is not None:
            _crop_and_save_face_webp(
                source_image,
                bbox_x=float(row["bbox_x"]),
                bbox_y=float(row["bbox_y"]),
                bbox_w=float(row["bbox_w"]),
                bbox_h=float(row["bbox_h"]),
                target_path=canonical_path,
            )
        else:
            _generate_face_crop_from_asset_readonly(
                db,
                config,
                int(row["asset_id"]),
                bbox_x=float(row["bbox_x"]),
                bbox_y=float(row["bbox_y"]),
                bbox_w=float(row["bbox_w"]),
                bbox_h=float(row["bbox_h"]),
                target_path=canonical_path,
            )

        if update_db and existing_rel != canonical_rel:
            try:
                with db.write_tx() as wconn:
                    wconn.execute(
                        """
                        UPDATE face_detections
                        SET face_crop_rel_path = ?,
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ? AND (face_crop_rel_path IS NULL OR face_crop_rel_path != ?)
                        """,
                        (canonical_rel, face_id, canonical_rel),
                    )
            except sqlite3.OperationalError as exc:
                if is_sqlite_lock_error(exc):
                    logger.warning(
                        "Skipped face_crop_rel_path DB update for face %d due to SQLite lock: %s",
                        face_id,
                        exc,
                    )
                else:
                    raise
        return canonical_path


def _read_face_thresholds(db: Database) -> dict[str, Any]:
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

        auto_sim = min(0.99, max(0.01, _f("face_auto_assign_threshold", 0.62)))
        suggest_sim = min(auto_sim, max(0.01, _f("face_suggest_threshold", 0.52)))
        min_margin = max(0.0, _f("face_min_margin", DEFAULT_MIN_MARGIN))
        det_min_score = min(0.99, max(0.1, _f("face_det_min_score", DEFAULT_DET_MIN_SCORE)))
        cpu_threads = _i("face_cpu_threads", 4)

    return {
        "auto_max_dist": round(1.0 - auto_sim, 6),
        "suggest_max_dist": round(1.0 - suggest_sim, 6),
        "min_margin": min_margin,
        "det_min_score": det_min_score,
        "cpu_threads": cpu_threads,
    }


def _bbox_iou(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ax2, ay2 = ax1 + max(0.0, aw), ay1 + max(0.0, ah)
    bx2, by2 = bx1 + max(0.0, bw), by1 + max(0.0, bh)
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    union = (aw * ah) + (bw * bh) - inter
    return (inter / union) if union > 0.0 else 0.0


def process_face_detect(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    face_engine: FaceEngine | None = None,
    intra_op_threads_override: int | None = None,
    engine_pool_size: int = 1,
    enqueue_downstream: bool = True,
) -> dict[str, Any]:
    """Detect faces on an asset's vlm_1024 proxy, store embeddings/crops, and incrementally match.

    Idempotent inside ONE single `db.write_tx()` per photo: replaces any prior unassigned
    detections for `asset_id` before inserting fresh detections (and skips re-inserting
    duplicates overlapping preserved non-unassigned faces).
    """
    with db.read_conn() as rconn:
        asset = rconn.execute(
            "SELECT id, media_type, status FROM assets WHERE id = ?",
            (asset_id,),
        ).fetchone()
    if asset is None or str(asset["status"]) != "active" or str(asset["media_type"]) != "photo":
        return {
            "asset_id": asset_id,
            "faces_detected": 0,
            "auto_assigned": 0,
            "suggested": 0,
            "unassigned_eligible": 0,
            "face_ids": [],
        }

    thresholds = _read_face_thresholds(db)
    proxy_path = ensure_proxy(db, config, asset_id, "vlm_1024", touch_lru=False)
    with Image.open(proxy_path) as im:
        pil_rgb = im.convert("RGB")
        rgb_np = np.asarray(pil_rgb, dtype=np.uint8)

    effective_threads = (
        max(1, int(intra_op_threads_override))
        if intra_op_threads_override is not None
        else thresholds["cpu_threads"]
    )
    engine = (
        face_engine
        if face_engine is not None
        else _get_default_face_engine(
            config,
            effective_threads,
            pool_size=engine_pool_size,
        )
    )
    detections = engine.detect_and_embed(rgb_np)

    # Precompute all quality metrics, culling metrics, and normalized embeddings outside write_tx()
    models_dir = config.data_dir / "models" / "buffalo_l"
    model_id_str = getattr(engine, "model_id", BUFFALO_L_MODEL_ID)
    prepared: list[dict[str, Any]] = []
    for det in detections:
        metrics = evaluate_face_quality(
            rgb_np,
            det,
            det_min_score=thresholds["det_min_score"],
        )
        ear_min, eye_sharpness, smile_score, is_blinking = compute_face_culling_metrics(
            rgb_np,
            (det.bbox_x, det.bbox_y, det.bbox_w, det.bbox_h),
            det.landmarks_5pt,
            models_dir=models_dir,
        )
        emb = np.asarray(det.embedding_f32, dtype=np.float32).reshape(-1)
        if emb.size != FACE_EMBEDDING_DIM:
            raise ValueError(f"Expected {FACE_EMBEDDING_DIM}-d face embedding, got {emb.shape}")
        norm = float(np.linalg.norm(emb))
        if norm > 0.0:
            emb = emb / np.float32(norm)
        prepared.append(
            {
                "det": det,
                "metrics": metrics,
                "ear_min": ear_min,
                "eye_sharpness": eye_sharpness,
                "smile_score": smile_score,
                "is_blinking": is_blinking,
                "emb_bytes": emb.tobytes(),
            }
        )

    face_ids: list[int] = []
    crops_to_write: list[tuple[int, float, float, float, float]] = []
    auto_assigned = 0
    suggested = 0
    unassigned_eligible = 0
    changed_assets: set[int] = set()
    deleted_old_ids: list[int] = []

    # Single atomic, idempotent write_tx() per photo
    with db.write_tx() as wconn:
        deleted_old_ids = delete_unassigned_faces_for_asset(
            wconn, asset_id, entity_type="person"
        )
        preserved_rows = wconn.execute(
            """
            SELECT id, bbox_x, bbox_y, bbox_w, bbox_h
            FROM face_detections
            WHERE asset_id = ?
              AND entity_type = 'person'
            """,
            (asset_id,),
        ).fetchall()
        preserved_boxes = [
            (
                float(r["bbox_x"]),
                float(r["bbox_y"]),
                float(r["bbox_w"]),
                float(r["bbox_h"]),
            )
            for r in preserved_rows
        ]

        for item in prepared:
            det = item["det"]
            metrics = item["metrics"]
            det_box = (
                float(det.bbox_x),
                float(det.bbox_y),
                float(det.bbox_w),
                float(det.bbox_h),
            )
            if any(_bbox_iou(det_box, pbox) >= 0.5 for pbox in preserved_boxes):
                continue

            fid = upsert_face_detection(
                wconn,
                asset_id=asset_id,
                bbox_x=det.bbox_x,
                bbox_y=det.bbox_y,
                bbox_w=det.bbox_w,
                bbox_h=det.bbox_h,
                landmarks_5pt=det.landmarks_5pt,
                det_score=det.det_score,
                quality_score=metrics["quality_score"],
                embedding_f32=item["emb_bytes"],
                cluster_eligible=metrics["cluster_eligible"],
                face_pixel_size=metrics["face_pixel_size"],
                yaw_deg=metrics["yaw_deg"],
                pitch_deg=metrics["pitch_deg"],
                roll_deg=metrics["roll_deg"],
                ear_min=item["ear_min"],
                eye_sharpness=item["eye_sharpness"],
                smile_score=item["smile_score"],
                is_blinking=item["is_blinking"],
                model_id=model_id_str,
            )
            crop_rel = _face_crop_rel_path(fid)
            wconn.execute(
                "UPDATE face_detections SET face_crop_rel_path = ? WHERE id = ?",
                (crop_rel, fid),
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

            face_ids.append(fid)
            crops_to_write.append(
                (fid, float(det.bbox_x), float(det.bbox_y), float(det.bbox_w), float(det.bbox_h))
            )

            state = str(match_res["state"])
            if state == "auto_assigned":
                auto_assigned += 1
            elif state == "auto_suggested":
                suggested += 1
            elif state == "unassigned" and metrics["cluster_eligible"]:
                unassigned_eligible += 1

        if enqueue_downstream:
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

    # Write face crop WebPs to disk outside write_tx()
    for fid, bx, by, bw, bh in crops_to_write:
        target_path = config.cache_dir / _face_crop_rel_path(fid)
        with _get_crop_lock(fid):
            _crop_and_save_face_webp(
                pil_rgb,
                bbox_x=bx,
                bbox_y=by,
                bbox_w=bw,
                bbox_h=bh,
                target_path=target_path,
            )

    # Best-effort cleanup of replaced unassigned crop files
    for old_fid in deleted_old_ids:
        old_crop = config.cache_dir / _face_crop_rel_path(old_fid)
        if old_crop.is_file():
            with contextlib.suppress(OSError):
                old_crop.unlink()

    return {
        "asset_id": asset_id,
        "faces_detected": len(face_ids),
        "auto_assigned": auto_assigned,
        "suggested": suggested,
        "unassigned_eligible": unassigned_eligible,
        "face_ids": face_ids,
    }


def _record_face_cluster_watermark(conn: sqlite3.Connection, max_face_id: int) -> None:
    """Persist the highest face_detections.id processed by run_face_clustering."""
    safe_id = max(0, int(max_face_id))
    conn.execute(
        """
        INSERT INTO app_settings (key, value_json, updated_at)
        VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        ON CONFLICT(key) DO UPDATE SET
            value_json = CAST(
                MAX(CAST(app_settings.value_json AS INTEGER), CAST(excluded.value_json AS INTEGER))
                AS TEXT
            ),
            updated_at = excluded.updated_at
        """,
        (FACE_CLUSTER_WATERMARK_KEY, str(safe_id)),
    )


def _bump_face_cluster_revision(conn: sqlite3.Connection) -> int:
    """Increment the monotonic face_cluster_revision counter so API SSE broadcasts people_updated."""
    cur = conn.execute(
        """
        INSERT INTO app_settings (key, value_json, updated_at)
        VALUES (?, '1', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        ON CONFLICT(key) DO UPDATE SET
            value_json = CAST(CAST(app_settings.value_json AS INTEGER) + 1 AS TEXT),
            updated_at = excluded.updated_at
        RETURNING value_json
        """,
        (FACE_CLUSTER_REVISION_KEY,),
    )
    row = cur.fetchone()
    return int(row["value_json"]) if row is not None else 1


def maybe_enqueue_face_cluster(
    conn: sqlite3.Connection,
    *,
    priority: int = FACE_CLUSTER_PRIORITY,
    initial_threshold: int = FACE_CLUSTER_INITIAL_THRESHOLD,
    incremental_threshold: int = FACE_CLUSTER_INCREMENTAL_THRESHOLD,
    debounce_ms: int = FACE_CLUSTER_DEBOUNCE_MS,
    now_ms: int | None = None,
) -> tuple[int, bool] | None:
    """Progressively enqueue `face_cluster:global` at priority 60 ahead of `face_detect` (150).

    Tracks only *new* eligible unassigned faces detected since the last clustering pass
    (via `face_cluster_last_max_face_id` watermark, falling back to `MAX(completed_at)`
    of succeeded `face_cluster` jobs on upgraded DBs) so leftover singletons
    (`cluster_id IS NULL`) never cause a re-clustering thrash loop:
      (i)   no prior cluster run & no face_clusters exist yet and >= 20 eligible unassigned faces (immediate), OR
      (ii)  >= 250 new eligible unassigned faces since the last cluster pass (debounced by `debounce_ms`
            during active `face_detect` backlogs so bulk scans don't churn cluster IDs every few seconds), OR
      (iii) <= 1 face_detect jobs remain queued AND >= 1 new eligible unassigned face exists (immediate,
            upgrading any debounced queued job in-place).
    """
    raw_watermark = get_setting(conn, FACE_CLUSTER_WATERMARK_KEY)
    last_max_face_id: int | None = None
    if raw_watermark is not None:
        with contextlib.suppress(ValueError):
            last_max_face_id = int(raw_watermark)

    has_prior_cluster_run = False
    if last_max_face_id is not None:
        has_prior_cluster_run = True
        new_unclustered_cnt = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM (
                    SELECT 1
                    FROM face_detections
                    WHERE id > ?
                      AND cluster_eligible = 1
                      AND assignment_state = 'unassigned'
                      AND cluster_id IS NULL
                    LIMIT ?
                )
                """,
                (last_max_face_id, incremental_threshold),
            ).fetchone()[0]
        )
    else:
        last_done_row = conn.execute(
            """
            SELECT MAX(completed_at) AS last_done
            FROM jobs
            WHERE job_type = 'face_cluster'
              AND status = 'succeeded'
            """
        ).fetchone()
        last_done = (
            str(last_done_row["last_done"])
            if last_done_row is not None and last_done_row["last_done"] is not None
            else None
        )
        if last_done is not None:
            has_prior_cluster_run = True
            new_unclustered_cnt = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM (
                        SELECT 1
                        FROM face_detections
                        WHERE created_at > ?
                          AND cluster_eligible = 1
                          AND assignment_state = 'unassigned'
                          AND cluster_id IS NULL
                        LIMIT ?
                    )
                    """,
                    (last_done, incremental_threshold),
                ).fetchone()[0]
            )
        else:
            new_unclustered_cnt = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM (
                        SELECT 1
                        FROM face_detections
                        WHERE cluster_eligible = 1
                          AND assignment_state = 'unassigned'
                          AND cluster_id IS NULL
                        LIMIT ?
                    )
                    """,
                    (incremental_threshold,),
                ).fetchone()[0]
            )

    if new_unclustered_cnt <= 0:
        return None

    queued_face_detect = int(
        conn.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT 1
                FROM jobs
                WHERE lane = 'face_cpu'
                  AND status = 'queued'
                  AND job_type = 'face_detect'
                LIMIT 2
            )
            """
        ).fetchone()[0]
    )

    is_initial_bootstrap = False
    if not has_prior_cluster_run and new_unclustered_cnt >= initial_threshold:
        has_clusters = (
            conn.execute("SELECT 1 FROM face_clusters LIMIT 1").fetchone() is not None
        )
        if not has_clusters:
            is_initial_bootstrap = True

    is_tail = queued_face_detect <= 1
    is_incremental = new_unclustered_cnt >= incremental_threshold

    if not (is_initial_bootstrap or is_tail or is_incremental):
        return None

    if is_initial_bootstrap or is_tail:
        run_after_ms = 0
    else:
        now = current_time_ms() if now_ms is None else int(now_ms)
        run_after_ms = now + max(0, int(debounce_ms))

    return enqueue_job(
        conn,
        lane="face_cpu",
        job_type="face_cluster",
        dedupe_key="face_cluster:global",
        priority=priority,
        run_after_ms=run_after_ms,
    )


def _build_knn_graph_hnsw(
    embeddings: np.ndarray,
    asset_ids: list[int],
    *,
    sim_threshold: float,
    k_neighbors: int,
) -> list[list[tuple[int, float]]]:
    """Build O(N log N) undirected weighted cosine kNN graph via usearch HNSW with cannot-link."""
    from usearch.index import Index

    n = int(embeddings.shape[0])
    dim = int(embeddings.shape[1])
    k_eff = min(max(1, int(k_neighbors)), n - 1)
    # Extra search buffer to absorb self-match + same-photo faces excluded by cannot-link
    k_query = min(n, k_eff + 16)

    vecs = np.ascontiguousarray(embeddings, dtype=np.float32)
    index = Index(
        ndim=dim,
        metric="cos",
        dtype="f32",
        connectivity=16,
        expansion_add=128,
        expansion_search=max(64, k_query * 2),
    )
    keys = np.arange(n, dtype=np.uint64)
    index.add(keys, vecs)

    adj_maps: list[dict[int, float]] = [{} for _ in range(n)]
    chunk_size = 1024

    for start in range(0, n, chunk_size):
        end = min(n, start + chunk_size)
        batch = vecs[start:end]
        matches = index.search(batch, k_query)
        m_keys = np.asarray(matches.keys)
        m_dists = np.asarray(matches.distances)
        if m_keys.ndim == 1:
            m_keys = m_keys.reshape(1, -1)
            m_dists = m_dists.reshape(1, -1)

        for local_i, i in enumerate(range(start, end)):
            aid_i = asset_ids[i]
            row_keys = m_keys[local_i]
            row_dists = m_dists[local_i]
            kept = 0
            adj_i = adj_maps[i]
            for raw_j, raw_dist in zip(row_keys.tolist(), row_dists.tolist(), strict=True):
                j = int(raw_j)
                if j < 0 or j >= n or j == i:
                    continue
                # Same-photo mutual exclusion: two faces in the same photo never share an edge
                if asset_ids[j] == aid_i:
                    continue
                sim = 1.0 - float(raw_dist)
                if sim < sim_threshold:
                    break
                weight = sim * sim
                prev_i = adj_i.get(j)
                if prev_i is None or weight > prev_i:
                    adj_i[j] = weight
                adj_j = adj_maps[j]
                prev_j = adj_j.get(i)
                if prev_j is None or weight > prev_j:
                    adj_j[i] = weight
                kept += 1
                if kept >= k_eff:
                    break

    return [sorted(m.items(), key=lambda kv: kv[0]) for m in adj_maps]


def _build_knn_graph_exact(
    embeddings: np.ndarray,
    asset_ids: list[int],
    *,
    sim_threshold: float,
    k_neighbors: int,
) -> list[list[tuple[int, float]]]:
    """Build exact undirected weighted cosine kNN graph via chunked NumPy GEMM."""
    n = int(embeddings.shape[0])
    adj_maps: list[dict[int, float]] = [{} for _ in range(n)]
    asset_arr = np.asarray(asset_ids, dtype=np.int64)
    # Keep per-chunk similarity buffer bounded (~128 MiB max even at 100k+ faces)
    chunk_size = min(512, max(64, (32 * 1024 * 1024) // max(1, n)))
    k_eff = min(max(1, int(k_neighbors)), n - 1)
    emb_t = embeddings.T

    for start in range(0, n, chunk_size):
        end = min(n, start + chunk_size)
        sims = embeddings[start:end] @ emb_t  # shape (chunk, n)
        sims[np.arange(end - start), np.arange(start, end)] = -2.0  # exclude self

        for local_i, i in enumerate(range(start, end)):
            row = sims[local_i]
            above = np.flatnonzero(row >= sim_threshold)
            if above.size == 0:
                continue
            vals = row[above]
            if above.size > k_eff:
                top_local = np.argpartition(vals, -k_eff)[-k_eff:]
                above = above[top_local]
                vals = vals[top_local]

            aid_i = asset_ids[i]
            diff = asset_arr[above] != aid_i
            if not np.all(diff):
                # Same-photo mutual exclusion: two faces in the same photo never share an edge
                above = above[diff]
                vals = vals[diff]
                if above.size == 0:
                    continue

            weights = (vals.astype(np.float64) ** 2).tolist()
            adj_i = adj_maps[i]
            for j, weight in zip(above.tolist(), weights, strict=True):
                prev_i = adj_i.get(j)
                if prev_i is None or weight > prev_i:
                    adj_i[j] = weight
                adj_j = adj_maps[j]
                prev_j = adj_j.get(i)
                if prev_j is None or weight > prev_j:
                    adj_j[i] = weight

    return [sorted(m.items(), key=lambda kv: kv[0]) for m in adj_maps]


def _build_knn_graph(
    embeddings: np.ndarray,
    asset_ids: list[int],
    *,
    sim_threshold: float,
    k_neighbors: int,
    hnsw_threshold: int = HNSW_KNN_THRESHOLD,
) -> list[list[tuple[int, float]]]:
    """Build undirected weighted cosine kNN graph with strict same-asset mutual exclusion.

    Uses `usearch.index.Index` HNSW (`O(N log N)`) whenever `n >= hnsw_threshold` (default 2000),
    keeping exact NumPy GEMM for smaller datasets and deterministic fallback if `usearch` is absent.
    """
    n = int(embeddings.shape[0])
    if n < 2:
        return [[] for _ in range(n)]

    if n >= max(2, int(hnsw_threshold)):
        try:
            return _build_knn_graph_hnsw(
                embeddings,
                asset_ids,
                sim_threshold=sim_threshold,
                k_neighbors=k_neighbors,
            )
        except ImportError:
            logger.warning("usearch unavailable; falling back to exact NumPy GEMM kNN graph")

    return _build_knn_graph_exact(
        embeddings,
        asset_ids,
        sim_threshold=sim_threshold,
        k_neighbors=k_neighbors,
    )


def _run_chinese_whispers(
    adj: list[list[tuple[int, float]]],
    asset_ids: list[int],
    *,
    max_iterations: int = 25,
    seed: int = 42,
) -> list[int]:
    """Deterministic Chinese Whispers clustering with same-asset cannot-link invariant."""
    n = len(adj)
    labels = list(range(n))
    # Map label -> set of asset_ids currently carrying that label (enforces transitive cannot-link!)
    label_assets: dict[int, set[int]] = {i: {asset_ids[i]} for i in range(n)}
    rng = np.random.default_rng(seed)

    for _ in range(max(1, int(max_iterations))):
        order = rng.permutation(n)
        changed = False
        for raw_i in order:
            i = int(raw_i)
            neighbors = adj[i]
            if not neighbors:
                continue
            cur_label = labels[i]
            aid_i = asset_ids[i]

            label_weights: dict[int, float] = {}
            for j, w in neighbors:
                lbl = labels[j]
                if lbl != cur_label and aid_i in label_assets.get(lbl, ()):
                    # Never merge into a label that already contains another face from the same photo
                    continue
                label_weights[lbl] = label_weights.get(lbl, 0.0) + w

            if not label_weights:
                continue

            # Deterministic tie-breaking: highest total weight, then lowest label ID
            best_label = max(label_weights.items(), key=lambda kv: (kv[1], -kv[0]))[0]
            if best_label != cur_label:
                old_set = label_assets.get(cur_label)
                if old_set is not None:
                    old_set.discard(aid_i)
                    if not old_set:
                        label_assets.pop(cur_label, None)
                labels[i] = best_label
                label_assets.setdefault(best_label, set()).add(aid_i)
                changed = True

        if not changed:
            break

    return labels


def run_face_clustering(
    db: Database,
    *,
    sim_threshold: float = 0.58,
    k_neighbors: int = 20,
    min_cluster_size: int = 2,
    max_iterations: int = 25,
    seed: int = 42,
    event_hub: Any | None = None,
) -> dict[str, int]:
    """Run incremental person matching + deterministic Chinese Whispers discovery clustering.

    Heavy NumPy kNN / Chinese Whispers computation runs completely outside any SQLite
    write transaction so concurrent workers and user actions never encounter lock contention.
    Exported for both `face_cluster` background jobs and `POST /api/people/recluster?sync=true`.
    """
    thresholds = _read_face_thresholds(db)
    matched_to_people = 0

    # Step 1: Only match against person prototypes when prototypes actually exist.
    # Vectorized read-only pre-filter eliminates guaranteed non-matches outside any write lock,
    # and only candidate transitions enter short chunked write_tx() batches.
    with db.read_conn() as rconn:
        proto_rows = rconn.execute(
            """
            SELECT pp.person_id, pp.embedding_f32, p.entity_type
            FROM person_prototypes pp
            JOIN people p ON p.id = pp.person_id
            WHERE p.merged_into_person_id IS NULL
              AND p.is_hidden = 0
            """
        ).fetchall()
        cand_rows = (
            rconn.execute(
                """
                SELECT fd.id,
                       COALESCE(fe.embedding_f32, fd.embedding_f32) AS embedding_f32,
                       fd.assignment_state, fd.entity_type
                FROM face_detections fd
                LEFT JOIN face_embeddings fe ON fe.face_id = fd.id
                WHERE fd.cluster_eligible = 1
                  AND fd.assignment_state IN ('unassigned', 'auto_suggested')
                ORDER BY fd.id ASC
                """
            ).fetchall()
            if proto_rows
            else []
        )

    cand_ids: list[int] = []
    if proto_rows and cand_rows:
        protos_by_et: dict[str, list[np.ndarray]] = {"person": [], "pet": []}
        for pr in proto_rows:
            et = str(pr["entity_type"]) if pr["entity_type"] in ("person", "pet") else "person"
            vec = np.frombuffer(pr["embedding_f32"], dtype=np.float32).copy()
            norm = float(np.linalg.norm(vec))
            if norm > 0.0:
                vec /= np.float32(norm)
            protos_by_et[et].append(vec)

        proto_mats: dict[str, np.ndarray] = {
            et: np.vstack(vecs).astype(np.float32, copy=False)
            for et, vecs in protos_by_et.items()
            if vecs
        }
        # Include a small epsilon above suggest_max_dist so exact match_face_to_people decides borderlines
        min_sim_prefilter = 1.0 - float(thresholds["suggest_max_dist"]) - 1e-4

        unassigned_by_et: dict[str, list[Any]] = {"person": [], "pet": []}
        for cr in cand_rows:
            if str(cr["assignment_state"]) == "auto_suggested":
                # Always re-verify existing suggestions (may promote, change, or clear)
                cand_ids.append(int(cr["id"]))
            else:
                et = str(cr["entity_type"]) if cr["entity_type"] in ("person", "pet") else "person"
                if et in proto_mats:
                    unassigned_by_et[et].append(cr)

        for et, rows_et in unassigned_by_et.items():
            if not rows_et:
                continue
            p_mat_t = proto_mats[et].T  # shape (512, P)
            chunk_n = 4096
            for start in range(0, len(rows_et), chunk_n):
                chunk = rows_et[start : start + chunk_n]
                raw_buf = b"".join(r["embedding_f32"] for r in chunk)
                mat = np.frombuffer(raw_buf, dtype=np.float32).reshape(
                    len(chunk), FACE_EMBEDDING_DIM
                ).copy()
                norms = np.linalg.norm(mat, axis=1, keepdims=True)
                norms = np.where(norms > 0.0, norms, 1.0)
                mat /= norms
                max_sims = np.max(mat @ p_mat_t, axis=1)
                for local_idx in np.flatnonzero(max_sims >= min_sim_prefilter).tolist():
                    cand_ids.append(int(chunk[local_idx]["id"]))
        cand_ids.sort()

    if cand_ids:
        for batch_start in range(0, len(cand_ids), _PROTOTYPE_MATCH_BATCH_SIZE):
            batch = cand_ids[batch_start : batch_start + _PROTOTYPE_MATCH_BATCH_SIZE]
            batch_changed_assets: set[int] = set()
            with db.write_tx() as wconn:
                for fid in batch:
                    try:
                        res = match_face_to_people(
                            wconn,
                            fid,
                            auto_max_dist=thresholds["auto_max_dist"],
                            suggest_max_dist=thresholds["suggest_max_dist"],
                            min_margin=thresholds["min_margin"],
                        )
                    except ValueError:
                        # Face removed concurrently between snapshot read and batch write
                        continue
                    if res["state"] in ("auto_assigned", "auto_suggested"):
                        matched_to_people += 1
                    for caid in res.get("changed_asset_ids", ()):
                        batch_changed_assets.add(int(caid))

                for caid in sorted(batch_changed_assets):
                    enqueue_job(
                        wconn,
                        lane="ingest_fast",
                        job_type="text_embed",
                        dedupe_key=f"text_embed:{caid}",
                        priority=80,
                        asset_id=caid,
                    )

    # Step 2: Read remaining eligible unassigned faces on a read-only connection (zero write lock)
    with db.read_conn() as rconn:
        all_face_rows = rconn.execute(
            """
            SELECT fd.id, fd.asset_id,
                   COALESCE(fe.embedding_f32, fd.embedding_f32) AS embedding_f32,
                   fd.quality_score, fd.entity_type
            FROM face_detections fd
            LEFT JOIN face_embeddings fe ON fe.face_id = fd.id
            WHERE fd.cluster_eligible = 1
              AND fd.assignment_state = 'unassigned'
            ORDER BY fd.id ASC
            """
        ).fetchall()
        proto_count = int(rconn.execute("SELECT COUNT(*) FROM person_prototypes").fetchone()[0])
        neg_by_face: dict[int, set[int]] = {}
        if proto_count > 0 and len(all_face_rows) >= min_cluster_size:
            for nr in rconn.execute(
                "SELECT face_id, rejected_person_id FROM person_negative_constraints"
            ).fetchall():
                neg_by_face.setdefault(int(nr["face_id"]), set()).add(
                    int(nr["rejected_person_id"])
                )

    total_n = len(all_face_rows)
    max_processed_face_id = max((int(r["id"]) for r in all_face_rows), default=0)
    if total_n < min_cluster_size:
        with db.write_tx() as wconn:
            wconn.execute(
                """
                UPDATE face_detections
                SET cluster_id = NULL
                WHERE assignment_state = 'unassigned'
                  AND cluster_id IN (SELECT id FROM face_clusters WHERE status = 'unreviewed')
                """
            )
            wconn.execute("DELETE FROM face_clusters WHERE status = 'unreviewed'")
            _record_face_cluster_watermark(wconn, max_processed_face_id)
            rev = _bump_face_cluster_revision(wconn)
        if event_hub is not None:
            event_hub.publish(
                "people_updated",
                {
                    "action": "face_cluster",
                    "revision": rev,
                    "clusters_created": 0,
                    "matched_to_people": matched_to_people,
                },
            )
        return {
            "matched_to_people": matched_to_people,
            "clusters_created": 0,
            "clustered_faces": 0,
            "unclustered_faces": total_n,
        }

    # Step 3: Pure-CPU NumPy normalization, kNN graph, Chinese Whispers, centroids & cohesion
    # executed completely outside any write transaction.
    rows_by_entity: dict[str, list[Any]] = {"person": [], "pet": []}
    quality_by_fid: dict[int, float] = {}
    for r in all_face_rows:
        et = str(r["entity_type"]) if r["entity_type"] in ("person", "pet") else "person"
        rows_by_entity[et].append(r)
        quality_by_fid[int(r["id"])] = float(r["quality_score"])

    computed_clusters: list[dict[str, Any]] = []
    for entity_type in ("person", "pet"):
        face_rows = rows_by_entity[entity_type]
        if len(face_rows) < min_cluster_size:
            continue

        face_ids = [int(r["id"]) for r in face_rows]
        asset_ids = [int(r["asset_id"]) for r in face_rows]
        qualities = [float(r["quality_score"]) for r in face_rows]
        vecs = np.vstack(
            [np.frombuffer(r["embedding_f32"], dtype=np.float32).copy() for r in face_rows]
        )
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms = np.where(norms > 0.0, norms, 1.0)
        vecs = (vecs / norms).astype(np.float32)

        adj = _build_knn_graph(
            vecs,
            asset_ids,
            sim_threshold=sim_threshold,
            k_neighbors=k_neighbors,
        )
        labels = _run_chinese_whispers(
            adj,
            asset_ids,
            max_iterations=max_iterations,
            seed=seed,
        )

        groups_by_label: dict[int, list[int]] = {}
        for idx, lbl in enumerate(labels):
            groups_by_label.setdefault(lbl, []).append(idx)

        valid_groups = [g for g in groups_by_label.values() if len(g) >= min_cluster_size]
        valid_groups.sort(key=lambda g: (-len(g), min(face_ids[i] for i in g)))

        for member_indices in valid_groups:
            member_fids = [face_ids[i] for i in member_indices]
            rep_idx = max(member_indices, key=lambda i: (qualities[i], -face_ids[i]))
            rep_face_id = face_ids[rep_idx]

            cluster_vecs = vecs[member_indices]
            centroid = cluster_vecs.mean(axis=0)
            c_norm = float(np.linalg.norm(centroid))
            if c_norm > 0.0:
                centroid = (centroid / np.float32(c_norm)).astype(np.float32)
            cohesion = round(float(np.mean(cluster_vecs @ centroid)), 4)

            computed_clusters.append(
                {
                    "entity_type": entity_type,
                    "member_fids": member_fids,
                    "rep_face_id": rep_face_id,
                    "cohesion": cohesion,
                    "centroid_bytes": centroid.tobytes(),
                    "suggested_pid": None,
                    "suggested_conf": None,
                }
            )

    # Optional cluster-level person/pet suggestion lookup on read-only connection (zero write lock)
    if proto_count > 0 and computed_clusters:
        k_probe = min(max(proto_count, 1), 32)
        with db.read_conn() as rconn:
            for item in computed_clusters:
                blocked_pids: set[int] = set()
                for fid in item["member_fids"]:
                    blocked_pids.update(neg_by_face.get(fid, ()))
                cand = rconn.execute(
                    """
                    WITH centroid_hits AS MATERIALIZED (
                        SELECT person_id, distance
                        FROM vec_person_centroids
                        WHERE embedding MATCH ?
                          AND k = ?
                        ORDER BY distance ASC
                    )
                    SELECT ch.person_id, MIN(ch.distance) AS best_dist
                    FROM centroid_hits ch
                    JOIN people p ON p.id = ch.person_id
                    WHERE p.entity_type = ?
                      AND p.merged_into_person_id IS NULL
                      AND p.is_hidden = 0
                    GROUP BY ch.person_id
                    ORDER BY best_dist ASC
                    """,
                    (item["centroid_bytes"], k_probe, item["entity_type"]),
                ).fetchall()
                for crow in cand:
                    pid = int(crow["person_id"])
                    dist = float(crow["best_dist"])
                    if pid in blocked_pids:
                        continue
                    if dist <= thresholds["suggest_max_dist"]:
                        item["suggested_pid"] = pid
                        item["suggested_conf"] = round(max(0.0, min(1.0, 1.0 - dist)), 4)
                    break

    # Step 4: Preserve stable face_clusters.id across re-clustering runs and write only diffs
    # in short chunked write transactions, strictly guarding `assignment_state = 'unassigned'`
    # so concurrent manual naming is never overwritten and displayed cluster IDs stay stable.
    clusters_created = 0
    clustered_faces = 0
    with db.read_conn() as rconn:
        unassigned_rows = rconn.execute(
            """
            SELECT id, cluster_id FROM face_detections
            WHERE cluster_eligible = 1
              AND assignment_state = 'unassigned'
            """
        ).fetchall()
        old_unreviewed_rows = rconn.execute(
            """
            SELECT id, representative_face_id, entity_type
            FROM face_clusters
            WHERE status = 'unreviewed'
              AND person_id IS NULL
            ORDER BY id ASC
            """
        ).fetchall()

    old_unreviewed_ids = [int(r["id"]) for r in old_unreviewed_rows]
    old_unreviewed_set = set(old_unreviewed_ids)
    old_rep_by_cluster: dict[int, int | None] = {
        int(r["id"]): (
            int(r["representative_face_id"]) if r["representative_face_id"] is not None else None
        )
        for r in old_unreviewed_rows
    }
    old_et_by_cluster: dict[int, str] = {
        int(r["id"]): (
            str(r["entity_type"]) if r["entity_type"] in ("person", "pet") else "person"
        )
        for r in old_unreviewed_rows
    }

    still_unassigned: set[int] = set()
    prev_cluster_by_face: dict[int, int] = {}
    old_cluster_sizes: dict[int, int] = {}
    for r in unassigned_rows:
        fid = int(r["id"])
        still_unassigned.add(fid)
        raw_cid = r["cluster_id"]
        if raw_cid is not None:
            cid = int(raw_cid)
            if cid in old_unreviewed_set:
                prev_cluster_by_face[fid] = cid
                old_cluster_sizes[cid] = old_cluster_sizes.get(cid, 0) + 1

    eligible_items: list[tuple[dict[str, Any], list[int], int]] = []
    for item in computed_clusters:
        active_fids = [fid for fid in item["member_fids"] if fid in still_unassigned]
        if len(active_fids) < min_cluster_size:
            continue
        rep_face_id = item["rep_face_id"]
        if rep_face_id not in still_unassigned:
            rep_face_id = max(active_fids, key=lambda fid: (quality_by_fid.get(fid, 0.0), -fid))
        eligible_items.append((item, active_fids, rep_face_id))

    # Deterministic 1-to-1 greedy matching of new clusters to existing unreviewed cluster IDs
    # whenever a cluster shares >= 50% of either cluster's faces or its representative face.
    candidate_matches: list[tuple[int, int, float, int, int, int]] = []
    for new_idx, (item, active_fids, _rep_face_id) in enumerate(eligible_items):
        overlap_counts: dict[int, int] = {}
        active_set = set(active_fids)
        for fid in active_fids:
            old_cid = prev_cluster_by_face.get(fid)
            if old_cid is not None and old_et_by_cluster.get(old_cid) == item["entity_type"]:
                overlap_counts[old_cid] = overlap_counts.get(old_cid, 0) + 1
        new_size = len(active_fids)
        for old_cid, overlap in overlap_counts.items():
            old_size = old_cluster_sizes.get(old_cid, 0)
            rep_match = 1 if old_rep_by_cluster.get(old_cid) in active_set else 0
            if overlap * 2 >= new_size or (old_size > 0 and overlap * 2 >= old_size) or rep_match:
                union_size = max(1, new_size + old_size - overlap)
                jaccard = float(overlap) / float(union_size)
                candidate_matches.append((overlap, rep_match, jaccard, -old_cid, -new_idx, old_cid))

    candidate_matches.sort(reverse=True)
    reused_cid_by_new_idx: dict[int, int] = {}
    kept_old_cids: set[int] = set()
    for _overlap, _rep_match, _jaccard, _neg_old, neg_new_idx, old_cid in candidate_matches:
        new_idx = -neg_new_idx
        if new_idx in reused_cid_by_new_idx or old_cid in kept_old_cids:
            continue
        reused_cid_by_new_idx[new_idx] = old_cid
        kept_old_cids.add(old_cid)

    # Update kept clusters in-place and insert genuinely new clusters in short chunks
    pending_updates: list[tuple[int, int]] = []
    assigned_fids: set[int] = set()
    for start in range(0, len(eligible_items), 250):
        batch_slice = eligible_items[start : start + 250]
        with db.write_tx() as wconn:
            for offset, (item, active_fids, rep_face_id) in enumerate(batch_slice):
                new_idx = start + offset
                reused_cid = reused_cid_by_new_idx.get(new_idx)
                cluster_id: int | None = None
                if reused_cid is not None:
                    cur = wconn.execute(
                        """
                        UPDATE face_clusters
                        SET representative_face_id = ?,
                            face_count = ?,
                            cohesion_score = ?,
                            suggested_person_id = ?,
                            suggestion_confidence = ?,
                            entity_type = ?,
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ?
                          AND status = 'unreviewed'
                          AND person_id IS NULL
                        RETURNING id
                        """,
                        (
                            rep_face_id,
                            len(active_fids),
                            item["cohesion"],
                            item["suggested_pid"],
                            item["suggested_conf"],
                            item["entity_type"],
                            reused_cid,
                        ),
                    )
                    updated_row = cur.fetchone()
                    if updated_row is not None:
                        cluster_id = int(updated_row["id"])
                    else:
                        # Concurrent user action just named/ignored reused_cid; do not steal its faces
                        kept_old_cids.discard(reused_cid)
                        continue
                else:
                    cur = wconn.execute(
                        """
                        INSERT INTO face_clusters (
                            algorithm, representative_face_id, face_count, cohesion_score,
                            status, suggested_person_id, suggestion_confidence, entity_type
                        )
                        VALUES ('chinese_whispers', ?, ?, ?, 'unreviewed', ?, ?, ?)
                        RETURNING id
                        """,
                        (
                            rep_face_id,
                            len(active_fids),
                            item["cohesion"],
                            item["suggested_pid"],
                            item["suggested_conf"],
                            item["entity_type"],
                        ),
                    )
                    cluster_id = int(cur.fetchone()["id"])

                for fid in active_fids:
                    assigned_fids.add(fid)
                    if prev_cluster_by_face.get(fid) != cluster_id:
                        pending_updates.append((cluster_id, fid))
                clusters_created += 1
                clustered_faces += len(active_fids)

    # Assign face_detections.cluster_id ONLY for faces whose cluster_id changed (~10-20ms chunks)
    for start in range(0, len(pending_updates), _CLUSTER_ASSIGN_BATCH_SIZE):
        batch_assign = pending_updates[start : start + _CLUSTER_ASSIGN_BATCH_SIZE]
        with db.write_tx() as wconn:
            wconn.executemany(
                """
                UPDATE face_detections
                SET cluster_id = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                  AND assignment_state = 'unassigned'
                """,
                batch_assign,
            )

    # Clear cluster_id on any unassigned faces that dropped out of clusters (became singletons)
    dropped_face_ids = sorted(fid for fid in prev_cluster_by_face if fid not in assigned_fids)
    for start in range(0, len(dropped_face_ids), _CLUSTER_ASSIGN_BATCH_SIZE):
        fid_chunk = dropped_face_ids[start : start + _CLUSTER_ASSIGN_BATCH_SIZE]
        ph = ",".join("?" for _ in fid_chunk)
        with db.write_tx() as wconn:
            wconn.execute(
                f"""
                UPDATE face_detections
                SET cluster_id = NULL
                WHERE id IN ({ph})
                  AND assignment_state = 'unassigned'
                """,
                fid_chunk,
            )

    retired_old_ids = [cid for cid in old_unreviewed_ids if cid not in kept_old_cids]
    with db.write_tx() as wconn:
        for start in range(0, len(retired_old_ids), 450):
            cid_chunk = retired_old_ids[start : start + 450]
            ph = ",".join("?" for _ in cid_chunk)
            wconn.execute(
                f"""
                UPDATE face_detections
                SET cluster_id = NULL
                WHERE assignment_state = 'unassigned'
                  AND cluster_id IN ({ph})
                """,
                cid_chunk,
            )
            wconn.execute(
                f"DELETE FROM face_clusters WHERE id IN ({ph}) AND status = 'unreviewed'",
                cid_chunk,
            )
        _record_face_cluster_watermark(wconn, max_processed_face_id)
        rev = _bump_face_cluster_revision(wconn)

    if event_hub is not None:
        event_hub.publish(
            "people_updated",
            {
                "action": "face_cluster",
                "revision": rev,
                "clusters_created": clusters_created,
                "matched_to_people": matched_to_people,
            },
        )

    return {
        "matched_to_people": matched_to_people,
        "clusters_created": clusters_created,
        "clustered_faces": clustered_faces,
        "unclustered_faces": max(0, total_n - clustered_faces),
    }
