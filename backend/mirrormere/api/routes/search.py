"""Hybrid 3-way RRF search (FTS5 + text sqlite-vec + visual CLIP sqlite-vec) and facet endpoints."""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal

import numpy as np
from fastapi import APIRouter, HTTPException, Query, Request

from mirrormere.api.routes import analytics as analytics_routes
from mirrormere.api.routes.assets import parse_bbox_param, parse_person_ids_param
from mirrormere.db.connection import Database
from mirrormere.db.queries import search as search_q
from mirrormere.models import (
    FlagValue,
    MediaType,
    SearchFacetsResponse,
    SearchResponse,
)

router = APIRouter(prefix="/api/search", tags=["search"])


async def _embed_query_if_needed(
    request: Request,
    q: str | None,
    mode: str,
) -> bytes | None:
    """Compute a 384-d float32 query vector when hybrid/semantic mode is requested."""
    if not q or not q.strip():
        return None
    if mode not in ("hybrid", "semantic"):
        return None

    cleaned = q.strip()
    injected = getattr(request.app.state, "query_embedder", None)
    if injected is not None:
        raw = await asyncio.to_thread(injected, cleaned)
        if raw is None:
            return None
        if isinstance(raw, (bytes, bytearray, memoryview)):
            return bytes(raw)
        return np.asarray(raw, dtype=np.float32).tobytes()

    try:
        from mirrormere.worker.handlers.embeddings import embed_query_text
    except ImportError:
        return None

    try:
        return await asyncio.to_thread(embed_query_text, cleaned)
    except Exception:
        # Gracefully fall back to keyword mode if local embedding weights aren't available offline
        return None


def _has_any_visual_embeddings(db: Database) -> bool:
    with db.read_conn() as conn:
        if conn.execute("SELECT 1 FROM vec_image_embeddings LIMIT 1").fetchone() is not None:
            return True
        return conn.execute("SELECT 1 FROM vec_video_keyframes LIMIT 1").fetchone() is not None


async def _embed_visual_query_if_needed(
    request: Request,
    q: str | None,
    mode: str,
) -> bytes | None:
    """Compute a 512-d CLIP float32 query vector for 3-way RRF when hybrid/semantic mode is requested."""
    if not q or not q.strip():
        return None
    if mode not in ("hybrid", "semantic"):
        return None

    cleaned = q.strip()
    injected = getattr(request.app.state, "visual_query_embedder", None)
    if injected is not None:
        raw = await asyncio.to_thread(injected, cleaned)
        if raw is None:
            return None
        if isinstance(raw, (bytes, bytearray, memoryview)):
            return bytes(raw)
        return np.asarray(raw, dtype=np.float32).tobytes()

    db: Database = request.app.state.db
    if not await asyncio.to_thread(_has_any_visual_embeddings, db):
        return None

    try:
        from mirrormere.worker.handlers.visual_embed import embed_visual_query_text
    except ImportError:
        return None

    try:
        return await asyncio.to_thread(embed_visual_query_text, cleaned)
    except Exception:
        # Gracefully fall back to None if local CLIP text weights aren't cached offline
        return None


@router.get("", response_model=SearchResponse)
async def search_assets_endpoint(
    request: Request,
    q: Annotated[str | None, Query()] = None,
    mode: Annotated[Literal["hybrid", "keyword", "semantic"], Query()] = "hybrid",
    year_min: Annotated[int | None, Query()] = None,
    year_max: Annotated[int | None, Query()] = None,
    camera: Annotated[str | None, Query()] = None,
    lens: Annotated[str | None, Query()] = None,
    country: Annotated[str | None, Query()] = None,
    region: Annotated[str | None, Query()] = None,
    city: Annotated[str | None, Query()] = None,
    min_rating: Annotated[int | None, Query(ge=0, le=5)] = None,
    flag: Annotated[FlagValue | None, Query()] = None,
    media_type: Annotated[MediaType | None, Query()] = None,
    quality_sharpness: Annotated[str | None, Query()] = None,
    quality_exposure: Annotated[str | None, Query()] = None,
    quality_framing: Annotated[str | None, Query()] = None,
    tag: Annotated[str | None, Query()] = None,
    library_id: Annotated[int | None, Query()] = None,
    person_ids: Annotated[str | None, Query()] = None,
    min_aesthetic: Annotated[float | None, Query(ge=0.0, le=10.0)] = None,
    exclude_blinks: Annotated[bool, Query()] = False,
    exclude_clutter: Annotated[bool, Query()] = False,
    bbox: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 120,
    cursor: Annotated[str | None, Query()] = None,
) -> SearchResponse:
    """Execute 3-way RRF (FTS5 + text vector + visual CLIP vector), keyword, semantic, or facet search."""
    parsed_person_ids = parse_person_ids_param(person_ids)
    parsed_bbox = parse_bbox_param(bbox)
    query_vector, visual_query_vector = await asyncio.gather(
        _embed_query_if_needed(request, q, mode),
        _embed_visual_query_if_needed(request, q, mode),
    )
    db: Database = request.app.state.db

    def _run_search() -> SearchResponse:
        with db.read_conn() as conn:
            return search_q.hybrid_search(
                conn,
                q=q,
                mode=mode,
                query_vector=query_vector,
                visual_query_vector=visual_query_vector,
                year_min=year_min,
                year_max=year_max,
                camera=camera,
                lens=lens,
                country=country,
                region=region,
                city=city,
                min_rating=min_rating,
                flag=flag,
                media_type=media_type,
                quality_sharpness=quality_sharpness,
                quality_exposure=quality_exposure,
                quality_framing=quality_framing,
                tag=tag,
                library_id=library_id,
                person_ids=parsed_person_ids,
                min_aesthetic=min_aesthetic,
                exclude_blinks=exclude_blinks,
                exclude_clutter=exclude_clutter,
                bbox=parsed_bbox,
                limit=limit,
                cursor=cursor,
            )

    try:
        result = await asyncio.to_thread(_run_search)
        if (q and q.strip()) or parsed_person_ids or tag:
            analytics_routes.record_request_event(
                request,
                surface="app",
                event_type="search",
                path="app:/search",
                meta={"mode": mode, "has_query": bool(q and q.strip()), "results": len(result.items)},
                dedup_window_sec=2,
            )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/facets", response_model=SearchFacetsResponse)
def search_facets_endpoint(
    request: Request,
    library_id: Annotated[int | None, Query()] = None,
) -> SearchFacetsResponse:
    """Return distinct facet values for cameras, lenses, locations, tags, years, and media types."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        return search_q.get_search_facets(conn, library_id=library_id)
