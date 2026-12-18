"""Hybrid semantic (sqlite-vec) + keyword (FTS5) RRF search and facet endpoints."""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal

import numpy as np
from fastapi import APIRouter, HTTPException, Query, Request

from mirrormere.api.routes.assets import parse_person_ids_param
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
    limit: Annotated[int, Query(ge=1, le=500)] = 120,
    cursor: Annotated[str | None, Query()] = None,
) -> SearchResponse:
    """Execute hybrid RRF (FTS5 + sqlite-vec), keyword, semantic, or structured facet search."""
    parsed_person_ids = parse_person_ids_param(person_ids)
    query_vector = await _embed_query_if_needed(request, q, mode)
    db: Database = request.app.state.db
    try:
        with db.read_conn() as conn:
            return search_q.hybrid_search(
                conn,
                q=q,
                mode=mode,
                query_vector=query_vector,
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
                limit=limit,
                cursor=cursor,
            )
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
