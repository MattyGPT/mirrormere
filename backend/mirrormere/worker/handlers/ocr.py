"""Local CPU-only RapidOCR (PP-OCRv4 ONNX, 0 MiB VRAM) extraction & FTS5 search sync."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.jobs import enqueue_job
from mirrormere.db.queries.map_ocr import upsert_asset_ocr
from mirrormere.models import AssetOcrResponse
from mirrormere.worker.handlers.proxies import ensure_proxy

logger = logging.getLogger(__name__)

OCR_MODEL_VERSION = "rapidocr-onnxruntime/pp-ocrv4-cpu"

_OCR_ENGINE_LOCK = threading.Lock()
_OCR_ENGINE_SINGLETON: Any | None = None


def _get_cpu_ocr_engine() -> Any:
    """Return thread-safe lazy RapidOCR instance strictly pinned to CPU ONNX (0 MiB VRAM)."""
    global _OCR_ENGINE_SINGLETON
    if _OCR_ENGINE_SINGLETON is not None:
        return _OCR_ENGINE_SINGLETON
    with _OCR_ENGINE_LOCK:
        if _OCR_ENGINE_SINGLETON is not None:
            return _OCR_ENGINE_SINGLETON
        from rapidocr_onnxruntime import RapidOCR

        logger.info("Loading local CPU RapidOCR engine (%s, 0 MiB VRAM)", OCR_MODEL_VERSION)
        _OCR_ENGINE_SINGLETON = RapidOCR(
            det_use_cuda=False,
            cls_use_cuda=False,
            rec_use_cuda=False,
        )
        return _OCR_ENGINE_SINGLETON


def _resolve_ocr_proxy_path(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
) -> Path:
    """Prefer cached loupe_2560 or vlm_1024 proxy, or generate vlm_1024 on demand."""
    with db.read_conn() as rconn:
        rows = rconn.execute(
            """
            SELECT tier, rel_path
            FROM asset_proxies
            WHERE asset_id = ? AND tier IN ('loupe_2560', 'vlm_1024')
            """,
            (asset_id,),
        ).fetchall()
    by_tier = {str(r["tier"]): str(r["rel_path"]) for r in rows}
    for tier in ("loupe_2560", "vlm_1024"):
        rel = by_tier.get(tier)
        if rel:
            candidate = config.proxies_dir / rel
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
    return ensure_proxy(db, config, asset_id, "vlm_1024")


def _normalize_box(raw_box: Any, img_w: int, img_h: int) -> list[list[float]] | None:
    if not isinstance(raw_box, (list, tuple, np.ndarray)) or len(raw_box) == 0:
        return None
    pts: list[list[float]] = []
    for pt in raw_box:
        if not isinstance(pt, (list, tuple, np.ndarray)) or len(pt) < 2:
            return None
        pts.append([float(pt[0]), float(pt[1])])
    if not pts:
        return None
    max_coord = max(max(abs(p[0]), abs(p[1])) for p in pts)
    if max_coord > 1.05 and img_w > 0 and img_h > 0:
        return [
            [
                round(max(0.0, min(1.0, p[0] / float(img_w))), 4),
                round(max(0.0, min(1.0, p[1] / float(img_h))), 4),
            ]
            for p in pts
        ]
    return [[round(p[0], 4), round(p[1], 4)] for p in pts]


def _normalize_ocr_output(
    raw_output: Any,
    img_w: int,
    img_h: int,
) -> tuple[str, list[dict[str, Any]]]:
    """Normalize RapidOCR `(result, elapse)` or injectable mock outputs into `(full_text, blocks)`."""
    if raw_output is None:
        return "", []

    # Injectable dict form: {"full_text": "...", "blocks": [...]}
    if isinstance(raw_output, dict):
        raw_blocks = raw_output.get("blocks") or []
        blocks: list[dict[str, Any]] = []
        lines: list[str] = []
        for item in raw_blocks:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            conf = float(item.get("confidence", 1.0))
            block: dict[str, Any] = {
                "text": text,
                "confidence": round(max(0.0, min(1.0, conf)), 4),
            }
            norm_box = _normalize_box(item.get("box") or item.get("bbox"), img_w, img_h)
            if norm_box is not None:
                block["box"] = norm_box
            blocks.append(block)
            lines.append(text)
        full_text = str(raw_output.get("full_text") or "").strip() or "\n".join(lines)
        return full_text, blocks

    # RapidOCR returns `(result_list_or_None, elapse_list_or_None)`
    items = raw_output
    if isinstance(raw_output, tuple) and len(raw_output) == 2:
        items = raw_output[0]
    if not items:
        return "", []

    blocks = []
    lines = []
    for entry in items:
        if isinstance(entry, dict):
            text = str(entry.get("text") or "").strip()
            if not text:
                continue
            conf = float(entry.get("confidence", 1.0))
            block = {"text": text, "confidence": round(max(0.0, min(1.0, conf)), 4)}
            norm_box = _normalize_box(entry.get("box") or entry.get("bbox"), img_w, img_h)
            if norm_box is not None:
                block["box"] = norm_box
            blocks.append(block)
            lines.append(text)
            continue

        if isinstance(entry, (list, tuple)) and len(entry) >= 2:
            raw_box = entry[0]
            text = str(entry[1] or "").strip()
            if not text:
                continue
            conf = 1.0
            if len(entry) >= 3 and entry[2] is not None:
                try:
                    conf = float(entry[2])
                except (TypeError, ValueError):
                    conf = 1.0
            block = {"text": text, "confidence": round(max(0.0, min(1.0, conf)), 4)}
            norm_box = _normalize_box(raw_box, img_w, img_h)
            if norm_box is not None:
                block["box"] = norm_box
            blocks.append(block)
            lines.append(text)

    return "\n".join(lines), blocks


def process_asset_ocr(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    ocr_engine: Callable[[Any], Any] | None = None,
    enqueue_downstream: bool = True,
) -> AssetOcrResponse:
    """Run local CPU OCR on an asset's vlm_1024/loupe_2560 proxy, persist, and sync search docs.

    Exported for both `ocr_cpu` worker jobs and `@s2a-api`'s on-demand `POST /api/assets/{id}/ocr`.
    """
    with db.read_conn() as rconn:
        asset = rconn.execute(
            "SELECT id, media_type, status FROM assets WHERE id = ?",
            (asset_id,),
        ).fetchone()
    if asset is None:
        raise ValueError(f"Asset {asset_id} not found")

    proxy_path = _resolve_ocr_proxy_path(db, config, asset_id)
    with Image.open(proxy_path) as im:
        pil_rgb = im.convert("RGB")
        img_w, img_h = pil_rgb.size
        rgb_np = np.asarray(pil_rgb, dtype=np.uint8)

    engine = ocr_engine if ocr_engine is not None else _get_cpu_ocr_engine()
    raw_output = engine(rgb_np)
    full_text, blocks = _normalize_ocr_output(raw_output, img_w, img_h)
    model_version = str(getattr(engine, "model_version", OCR_MODEL_VERSION))

    with db.write_tx() as wconn:
        prev_row = wconn.execute(
            "SELECT doc_sha256 FROM asset_search_docs WHERE asset_id = ?",
            (asset_id,),
        ).fetchone()
        prev_sha = str(prev_row["doc_sha256"]) if prev_row is not None else None

        ocr_response = upsert_asset_ocr(
            wconn,
            asset_id=asset_id,
            full_text=full_text,
            blocks=blocks,
            model_version=model_version,
        )

        new_row = wconn.execute(
            "SELECT doc_sha256 FROM asset_search_docs WHERE asset_id = ?",
            (asset_id,),
        ).fetchone()
        new_sha = str(new_row["doc_sha256"]) if new_row is not None else None

        if enqueue_downstream and new_sha is not None and new_sha != prev_sha:
            enqueue_job(
                wconn,
                lane="ingest_fast",
                job_type="text_embed",
                dedupe_key=f"text_embed:{asset_id}",
                priority=80,
                asset_id=asset_id,
            )

    return ocr_response
