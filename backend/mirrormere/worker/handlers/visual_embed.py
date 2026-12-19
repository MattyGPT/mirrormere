"""CPU-only ONNX 512-d CLIP visual embeddings + zero-shot aesthetic & clutter scoring (0 MiB VRAM)."""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.jobs import enqueue_job
from mirrormere.db.queries.settings import get_setting
from mirrormere.db.queries.visual_search import (
    VISUAL_EMBEDDING_DIM,
    upsert_image_embedding,
)
from mirrormere.worker.handlers.proxies import ensure_proxy

logger = logging.getLogger(__name__)

DEFAULT_VISUAL_IMAGE_MODEL = "Qdrant/clip-ViT-B-32-vision"
DEFAULT_VISUAL_TEXT_MODEL = "Qdrant/clip-ViT-B-32-text"
CPU_ONNX_PROVIDERS = ["CPUExecutionProvider"]

CLUTTER_CANDIDATE_THRESHOLD = 0.58

POSITIVE_AESTHETIC_PROMPTS: tuple[str, ...] = (
    "a stunning professional photograph with beautiful lighting and sharp composition",
    "an award winning candid portrait or breathtaking scenic landscape photography",
    "a crisp well-exposed memorable photo with vibrant natural colors",
)

NEGATIVE_AESTHETIC_PROMPTS: tuple[str, ...] = (
    "a blurry out of focus poorly exposed snapshot with bad framing",
    "a dark grainy motion-blurred low quality accidental photo",
    "a cluttered unappealing dull snapshot",
)

CLUTTER_PROMPTS: tuple[str, ...] = (
    "a screenshot of a phone or computer screen interface, web page, or text chat",
    "a photo of a paper receipt, invoice, document, or printed text page",
    "an accidental blurry pocket shot of the floor, ceiling, or lens cap",
)

NON_CLUTTER_PROMPTS: tuple[str, ...] = (
    "a personal photograph of people, pets, travel, nature, or everyday life",
    "a real-world camera photograph outdoors or indoors",
)


class VisualQualityScores(NamedTuple):
    """Zero-extra-pass calibrated aesthetic & clutter scores derived from a 512-d visual vector."""

    aesthetic_score: float  # 1.0..10.0
    clutter_score: float  # 0.0..1.0
    is_clutter_candidate: bool


_IMAGE_EMBEDDER_LOCK = threading.Lock()
_IMAGE_EMBEDDER_CACHE: dict[str, Any] = {}

_TEXT_EMBEDDER_LOCK = threading.Lock()
_TEXT_EMBEDDER_CACHE: dict[str, Any] = {}

_PROMPT_BANK_LOCK = threading.Lock()
_PROMPT_BANK_CACHE: dict[str, dict[str, np.ndarray]] = {}


def _get_cpu_image_embedder(model_id: str = DEFAULT_VISUAL_IMAGE_MODEL) -> Any:
    """Return thread-safe lazy fastembed.ImageEmbedding strictly pinned to CPUExecutionProvider."""
    with _IMAGE_EMBEDDER_LOCK:
        cached = _IMAGE_EMBEDDER_CACHE.get(model_id)
        if cached is not None:
            return cached

        from fastembed import ImageEmbedding

        logger.info(
            "Loading CPU ONNX visual image embedding model %s (threads=4, 0 MiB VRAM)",
            model_id,
        )
        instance = ImageEmbedding(
            model_name=model_id,
            providers=CPU_ONNX_PROVIDERS,
            threads=4,
            cuda=False,
        )
        _IMAGE_EMBEDDER_CACHE[model_id] = instance
        return instance


def _get_cpu_text_embedder(model_id: str = DEFAULT_VISUAL_TEXT_MODEL) -> Any:
    """Return thread-safe lazy fastembed.TextEmbedding strictly pinned to CPUExecutionProvider."""
    with _TEXT_EMBEDDER_LOCK:
        cached = _TEXT_EMBEDDER_CACHE.get(model_id)
        if cached is not None:
            return cached

        from fastembed import TextEmbedding

        logger.info(
            "Loading CPU ONNX visual text embedding model %s (threads=2, 0 MiB VRAM)",
            model_id,
        )
        instance = TextEmbedding(
            model_name=model_id,
            providers=CPU_ONNX_PROVIDERS,
            threads=2,
            cuda=False,
        )
        _TEXT_EMBEDDER_CACHE[model_id] = instance
        return instance


def _normalize_visual_vec(raw: Any) -> tuple[np.ndarray, bytes]:
    """Convert bytes, numpy array, or float sequence into L2-normalized float32[512] + bytes."""
    if isinstance(raw, (bytes, bytearray, memoryview)):
        arr = np.frombuffer(raw, dtype=np.float32).copy()
    else:
        arr = np.asarray(raw, dtype=np.float32).reshape(-1).copy()

    if arr.size != VISUAL_EMBEDDING_DIM:
        raise ValueError(
            f"Expected {VISUAL_EMBEDDING_DIM}-dim visual embedding, got shape {arr.shape}"
        )

    norm = float(np.linalg.norm(arr))
    if norm > 0.0:
        arr = (arr / np.float32(norm)).astype(np.float32, copy=False)
    return arr, arr.tobytes()


def embed_visual_query_text(
    text: str,
    *,
    embedder: Callable[[str], Any] | None = None,
    model_id: str = DEFAULT_VISUAL_TEXT_MODEL,
) -> bytes:
    """Embed a visual search text query on CPU ONNX and return L2-normalized float32[512] bytes.

    Exported for `@s2a-api` 3-way RRF hybrid search (`FTS5` + text vec + image vec).
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return np.zeros(VISUAL_EMBEDDING_DIM, dtype=np.float32).tobytes()

    if embedder is not None:
        _, norm_bytes = _normalize_visual_vec(embedder(cleaned))
        return norm_bytes

    model = _get_cpu_text_embedder(model_id)
    vec = next(iter(model.embed([cleaned])))
    _, norm_bytes = _normalize_visual_vec(vec)
    return norm_bytes


def _embed_prompt_group(
    prompts: tuple[str, ...],
    *,
    text_embedder: Callable[[str], Any] | None,
    text_model_id: str,
) -> np.ndarray:
    vecs: list[np.ndarray] = []
    if text_embedder is not None:
        for prompt in prompts:
            vec, _ = _normalize_visual_vec(text_embedder(prompt))
            vecs.append(vec)
    else:
        model = _get_cpu_text_embedder(text_model_id)
        for raw_vec in model.embed(list(prompts)):
            vec, _ = _normalize_visual_vec(raw_vec)
            vecs.append(vec)
    return np.stack(vecs, axis=0).astype(np.float32, copy=False)


def _get_prompt_bank(
    *,
    text_embedder: Callable[[str], Any] | None,
    text_model_id: str,
) -> dict[str, np.ndarray]:
    if text_embedder is not None:
        return {
            "pos": _embed_prompt_group(
                POSITIVE_AESTHETIC_PROMPTS,
                text_embedder=text_embedder,
                text_model_id=text_model_id,
            ),
            "neg": _embed_prompt_group(
                NEGATIVE_AESTHETIC_PROMPTS,
                text_embedder=text_embedder,
                text_model_id=text_model_id,
            ),
            "clutter": _embed_prompt_group(
                CLUTTER_PROMPTS,
                text_embedder=text_embedder,
                text_model_id=text_model_id,
            ),
            "non_clutter": _embed_prompt_group(
                NON_CLUTTER_PROMPTS,
                text_embedder=text_embedder,
                text_model_id=text_model_id,
            ),
        }

    with _PROMPT_BANK_LOCK:
        cached = _PROMPT_BANK_CACHE.get(text_model_id)
        if cached is not None:
            return cached

    bank = {
        "pos": _embed_prompt_group(
            POSITIVE_AESTHETIC_PROMPTS,
            text_embedder=None,
            text_model_id=text_model_id,
        ),
        "neg": _embed_prompt_group(
            NEGATIVE_AESTHETIC_PROMPTS,
            text_embedder=None,
            text_model_id=text_model_id,
        ),
        "clutter": _embed_prompt_group(
            CLUTTER_PROMPTS,
            text_embedder=None,
            text_model_id=text_model_id,
        ),
        "non_clutter": _embed_prompt_group(
            NON_CLUTTER_PROMPTS,
            text_embedder=None,
            text_model_id=text_model_id,
        ),
    }
    with _PROMPT_BANK_LOCK:
        _PROMPT_BANK_CACHE[text_model_id] = bank
    return bank


def _sigmoid(x: float) -> float:
    clamped = max(-20.0, min(20.0, float(x)))
    return 1.0 / (1.0 + math.exp(-clamped))


def score_visual_embedding(
    image_embedding: np.ndarray | bytes,
    *,
    text_embedder: Callable[[str], Any] | None = None,
    text_model_id: str = DEFAULT_VISUAL_TEXT_MODEL,
) -> VisualQualityScores:
    """Zero-extra-pass aesthetic (1.0..10.0) & clutter (0.0..1.0) scoring from a 512-d vector."""
    unit_vec, _ = _normalize_visual_vec(image_embedding)
    bank = _get_prompt_bank(text_embedder=text_embedder, text_model_id=text_model_id)

    pos_sim = float(np.mean(bank["pos"] @ unit_vec))
    neg_sim = float(np.mean(bank["neg"] @ unit_vec))
    aesthetic_margin = pos_sim - neg_sim
    aesthetic_prob = _sigmoid(aesthetic_margin * 14.0)
    aesthetic_score = round(max(1.0, min(10.0, 1.0 + 9.0 * aesthetic_prob)), 3)

    clutter_max_sim = float(np.max(bank["clutter"] @ unit_vec))
    non_clutter_sim = float(np.mean(bank["non_clutter"] @ unit_vec))
    clutter_margin = clutter_max_sim - non_clutter_sim
    clutter_score = round(max(0.0, min(1.0, _sigmoid((clutter_margin - 0.015) * 16.0))), 4)
    is_clutter_candidate = bool(clutter_score >= CLUTTER_CANDIDATE_THRESHOLD)

    return VisualQualityScores(
        aesthetic_score=aesthetic_score,
        clutter_score=clutter_score,
        is_clutter_candidate=is_clutter_candidate,
    )


def _resolve_visual_proxy_path(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
) -> Path:
    """Prefer existing cached micro_320/grid_640 proxy, or generate micro_320 on demand."""
    with db.read_conn() as rconn:
        rows = rconn.execute(
            """
            SELECT tier, rel_path
            FROM asset_proxies
            WHERE asset_id = ? AND tier IN ('micro_320', 'grid_640')
            """,
            (asset_id,),
        ).fetchall()
    by_tier = {str(r["tier"]): str(r["rel_path"]) for r in rows}
    for tier in ("micro_320", "grid_640"):
        rel = by_tier.get(tier)
        if rel:
            candidate = config.proxies_dir / rel
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
    return ensure_proxy(db, config, asset_id, "micro_320")


def process_visual_embed(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    image_embedder: Callable[[Path], Any] | None = None,
    text_embedder: Callable[[str], Any] | None = None,
    model_id: str | None = None,
    text_model_id: str | None = None,
    enqueue_downstream: bool = True,
) -> dict[str, Any]:
    """Compute 512-d CPU CLIP visual embedding, aesthetic/clutter scores, and trigger OCR on clutter."""
    with db.read_conn() as rconn:
        asset = rconn.execute(
            """
            SELECT id, library_id, captured_year, media_type, status
            FROM assets
            WHERE id = ?
            """,
            (asset_id,),
        ).fetchone()
        if asset is None or str(asset["status"]) != "active" or str(asset["media_type"]) != "photo":
            return {
                "asset_id": asset_id,
                "embedded": False,
                "skipped": True,
                "aesthetic_score": None,
                "clutter_score": None,
                "is_clutter_candidate": False,
                "ocr_enqueued": False,
            }

        resolved_image_model = (
            model_id
            or get_setting(rconn, "visual_embed_model", DEFAULT_VISUAL_IMAGE_MODEL)
            or DEFAULT_VISUAL_IMAGE_MODEL
        ).strip()
        resolved_text_model = (
            text_model_id
            or get_setting(rconn, "visual_text_model", DEFAULT_VISUAL_TEXT_MODEL)
            or DEFAULT_VISUAL_TEXT_MODEL
        ).strip()
        ocr_enabled = (
            (get_setting(rconn, "ocr_enabled", "true") or "true").strip().lower() == "true"
        )

    proxy_path = _resolve_visual_proxy_path(db, config, asset_id)

    if image_embedder is not None:
        raw_img_vec = image_embedder(proxy_path)
    else:
        img_model = _get_cpu_image_embedder(resolved_image_model)
        raw_img_vec = next(iter(img_model.embed([proxy_path])))

    unit_vec, vec_bytes = _normalize_visual_vec(raw_img_vec)
    scores = score_visual_embedding(
        unit_vec,
        text_embedder=text_embedder,
        text_model_id=resolved_text_model,
    )

    ocr_enqueued = False
    with db.write_tx() as wconn:
        upsert_image_embedding(
            wconn,
            asset_id=asset_id,
            model_id=resolved_image_model,
            vector_bytes=vec_bytes,
            captured_year=int(asset["captured_year"]),
            library_id=int(asset["library_id"]),
            media_type=str(asset["media_type"]),
            aesthetic_score=scores.aesthetic_score,
            clutter_score=scores.clutter_score,
            is_clutter_candidate=scores.is_clutter_candidate,
        )
        if enqueue_downstream and scores.is_clutter_candidate and ocr_enabled:
            job_id = enqueue_job(
                wconn,
                lane="ocr_cpu",
                job_type="ocr_extract",
                dedupe_key=f"ocr_extract:{asset_id}",
                priority=50,
                asset_id=asset_id,
                payload={"reason": "clutter_candidate"},
            )
            ocr_enqueued = job_id is not None

    return {
        "asset_id": asset_id,
        "embedded": True,
        "skipped": False,
        "model_id": resolved_image_model,
        "aesthetic_score": scores.aesthetic_score,
        "clutter_score": scores.clutter_score,
        "is_clutter_candidate": scores.is_clutter_candidate,
        "ocr_enqueued": ocr_enqueued,
    }
