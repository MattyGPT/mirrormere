"""CPU-only ONNX text embeddings (fastembed BAAI/bge-small-en-v1.5, 0 MiB VRAM) for hybrid search."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

import numpy as np

from mirrormere.db.connection import Database
from mirrormere.db.queries.assets import sync_asset_search_doc
from mirrormere.db.queries.search import upsert_text_embedding
from mirrormere.db.queries.settings import get_setting

logger = logging.getLogger(__name__)

DEFAULT_TEXT_EMBED_MODEL = "BAAI/bge-small-en-v1.5"
EMBEDDING_DIM = 384
CPU_ONNX_PROVIDERS = ["CPUExecutionProvider"]

_EMBEDDER_LOCK = threading.Lock()
_EMBEDDER_CACHE: dict[str, Any] = {}


def _get_cpu_text_embedder(model_id: str) -> Any:
    """Return thread-safe lazy fastembed.TextEmbedding strictly pinned to CPUExecutionProvider."""
    with _EMBEDDER_LOCK:
        cached = _EMBEDDER_CACHE.get(model_id)
        if cached is not None:
            return cached

        from fastembed import TextEmbedding

        logger.info("Loading CPU ONNX text embedding model %s (threads=2, 0 MiB VRAM)", model_id)
        instance = TextEmbedding(
            model_name=model_id,
            providers=CPU_ONNX_PROVIDERS,
            threads=2,
        )
        _EMBEDDER_CACHE[model_id] = instance
        return instance


def _normalize_to_f32_bytes(raw: Any) -> bytes:
    """Convert raw bytes, numpy array, or float sequence into L2-normalized float32[384] bytes."""
    if isinstance(raw, (bytes, bytearray, memoryview)):
        arr = np.frombuffer(raw, dtype=np.float32).copy()
    else:
        arr = np.asarray(raw, dtype=np.float32).reshape(-1)

    if arr.size != EMBEDDING_DIM:
        raise ValueError(f"Expected {EMBEDDING_DIM}-dim embedding, got shape {arr.shape}")

    norm = float(np.linalg.norm(arr))
    if norm > 0.0:
        arr = arr / norm
    return arr.astype(np.float32, copy=False).tobytes()


def embed_query_text(
    text: str,
    *,
    model_id: str = DEFAULT_TEXT_EMBED_MODEL,
    embedder: Callable[[str], Any] | None = None,
) -> bytes:
    """Embed query or document text on CPU ONNX and return L2-normalized float32[384] raw bytes."""
    cleaned = text.strip()
    if not cleaned:
        return np.zeros(EMBEDDING_DIM, dtype=np.float32).tobytes()

    if embedder is not None:
        return _normalize_to_f32_bytes(embedder(cleaned))

    model = _get_cpu_text_embedder(model_id)
    vec = next(iter(model.embed([cleaned])))
    return _normalize_to_f32_bytes(vec)


def _compose_embedding_text(doc: dict[str, Any]) -> str:
    """Compose canonical searchable text from asset_search_docs columns."""
    ordered_fields = (
        "vlm_description",
        "tags_text",
        "location_text",
        "people_names",
        "title_caption",
        "camera_text",
        "ocr_text",
        "path_text",
    )
    parts: list[str] = []
    for col in ordered_fields:
        val = doc.get(col)
        if val and str(val).strip():
            parts.append(str(val).strip())
    return " | ".join(parts)


def process_text_embed(
    db: Database,
    asset_id: int,
    *,
    embedder: Callable[[str], Any] | None = None,
    model_id: str | None = None,
) -> bool:
    """Incrementally embed an asset's search document on CPU ONNX into vec_text_embeddings.

    Returns True if a new embedding was computed and written; False if unchanged or skipped.
    """
    with db.read_conn() as rconn:
        asset = rconn.execute(
            """
            SELECT id, library_id, captured_year, media_type, status
            FROM assets
            WHERE id = ?
            """,
            (asset_id,),
        ).fetchone()
        if asset is None:
            return False

        resolved_model_id = (
            model_id
            or get_setting(rconn, "text_embed_model", DEFAULT_TEXT_EMBED_MODEL)
            or DEFAULT_TEXT_EMBED_MODEL
        ).strip()

        doc_row = rconn.execute(
            """
            SELECT
                title_caption, vlm_description, tags_text, people_names,
                location_text, camera_text, path_text, ocr_text,
                doc_sha256, embedded_doc_sha256, embedded_model_id
            FROM asset_search_docs
            WHERE asset_id = ?
            """,
            (asset_id,),
        ).fetchone()

    if doc_row is None:
        with db.write_tx() as wconn:
            sync_asset_search_doc(wconn, asset_id)
        with db.read_conn() as rconn:
            doc_row = rconn.execute(
                """
                SELECT
                    title_caption, vlm_description, tags_text, people_names,
                    location_text, camera_text, path_text, ocr_text,
                    doc_sha256, embedded_doc_sha256, embedded_model_id
                FROM asset_search_docs
                WHERE asset_id = ?
                """,
                (asset_id,),
            ).fetchone()
        if doc_row is None:
            return False

    doc = dict(doc_row)
    doc_sha256 = str(doc["doc_sha256"])

    # Incremental no-op check: skip when document hash & model match already-embedded state
    if (
        doc.get("embedded_doc_sha256") == doc_sha256
        and doc.get("embedded_model_id") == resolved_model_id
    ):
        return False

    composed = _compose_embedding_text(doc)
    if not composed:
        return False

    vec_bytes = embed_query_text(composed, model_id=resolved_model_id, embedder=embedder)

    with db.write_tx() as wconn:
        upsert_text_embedding(
            wconn,
            asset_id=asset_id,
            model_id=resolved_model_id,
            vector_bytes=vec_bytes,
            doc_sha256=doc_sha256,
            captured_year=int(asset["captured_year"]),
            library_id=int(asset["library_id"]),
            media_type=str(asset["media_type"]),
        )

    return True
