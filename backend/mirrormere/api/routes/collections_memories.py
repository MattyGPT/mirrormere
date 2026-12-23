"""Manual/Smart Collections, offline Trips detection, and On This Day memory endpoints."""

from __future__ import annotations

import asyncio
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, ValidationError

from mirrormere.db.connection import Database
from mirrormere.db.queries import collections as cols_q
from mirrormere.models import (
    AssetListResponse,
    CollectionCreate,
    CollectionItemAddRequest,
    CollectionKind,
    CollectionListResponse,
    CollectionOut,
    CollectionReorderRequest,
    CollectionUpdate,
    OnThisDayResponse,
)

router = APIRouter(tags=["collections-memories"])


class MemoryDismissRequest(BaseModel):
    memory_key: str = Field(min_length=1, max_length=64)


def _validate_smart_ast_strict(raw_ast: Any) -> None:
    """Validate both SmartQueryAst schema and rule/operator compilation."""
    validated = cols_q.validate_smart_query(raw_ast)
    cols_q._compile_smart_where(validated)


@router.get("/api/collections", response_model=CollectionListResponse)
def list_collections_endpoint(
    request: Request,
    kind: Annotated[CollectionKind | None, Query()] = None,
) -> CollectionListResponse:
    """List manual, smart, or trip collections."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        items = cols_q.list_collections(conn, kind=kind)
    return CollectionListResponse(items=items)


@router.post("/api/collections", response_model=CollectionOut, status_code=201)
def create_collection_endpoint(request: Request, body: CollectionCreate) -> CollectionOut:
    """Create a manual, smart, or trip collection with strict smart AST validation."""
    if body.kind == "smart" or body.smart_query_json is not None:
        raw_ast = (
            body.smart_query_json
            if body.smart_query_json is not None
            else {"match": "all", "rules": []}
        )
        try:
            _validate_smart_ast_strict(raw_ast)
        except (ValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=f"Invalid smart_query_json: {exc}") from exc

    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            return cols_q.create_collection(conn, body)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/api/collections/{collection_id}", response_model=CollectionOut)
def update_collection_endpoint(
    request: Request,
    collection_id: int,
    body: CollectionUpdate,
) -> CollectionOut:
    """Update a collection's name, description, or smart query AST."""
    if "smart_query_json" in body.model_fields_set and body.smart_query_json is not None:
        try:
            _validate_smart_ast_strict(body.smart_query_json)
        except (ValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=f"Invalid smart_query_json: {exc}") from exc

    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            updated = cols_q.update_collection(conn, collection_id, body)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if updated is None:
        raise HTTPException(status_code=404, detail=f"Collection {collection_id} not found")
    return updated


@router.delete("/api/collections/{collection_id}", status_code=204)
def delete_collection_endpoint(request: Request, collection_id: int) -> Response:
    """Delete a collection (catalog metadata only; photos on disk are untouched)."""
    db: Database = request.app.state.db
    with db.write_tx() as conn:
        deleted = cols_q.delete_collection(conn, collection_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Collection {collection_id} not found")
    return Response(status_code=204)


@router.get("/api/collections/{collection_id}/assets", response_model=AssetListResponse)
def get_collection_assets_endpoint(
    request: Request,
    collection_id: int,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 120,
) -> AssetListResponse:
    """Return paginated assets belonging to a manual, trip, or smart collection."""
    db: Database = request.app.state.db
    try:
        with db.read_conn() as conn:
            result = cols_q.get_collection_assets(conn, collection_id, limit=limit, cursor=cursor)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if result is None:
        raise HTTPException(status_code=404, detail=f"Collection {collection_id} not found")
    return result


@router.post("/api/collections/{collection_id}/items")
def add_collection_items_endpoint(
    request: Request,
    collection_id: int,
    body: CollectionItemAddRequest,
) -> dict[str, Any]:
    """Add assets to a manual or trip collection."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            col = cols_q.get_collection(conn, collection_id)
            if col is None:
                raise HTTPException(status_code=404, detail=f"Collection {collection_id} not found")
            if col.kind == "smart":
                raise HTTPException(
                    status_code=400,
                    detail="Cannot manually add items to a smart collection",
                )
            added = cols_q.add_collection_items(conn, collection_id, body.asset_ids)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=404, detail=f"Invalid asset ID: {exc}") from exc

    return {"collection_id": collection_id, "added": added}


@router.delete("/api/collections/{collection_id}/items/{asset_id}", status_code=204)
def remove_collection_item_endpoint(
    request: Request,
    collection_id: int,
    asset_id: int,
) -> Response:
    """Remove a single asset from a manual or trip collection."""
    db: Database = request.app.state.db
    with db.write_tx() as conn:
        col = cols_q.get_collection(conn, collection_id)
        if col is None:
            raise HTTPException(status_code=404, detail=f"Collection {collection_id} not found")
        cols_q.remove_collection_items(conn, collection_id, [asset_id])
    return Response(status_code=204)


@router.post("/api/collections/{collection_id}/reorder")
def reorder_collection_item_endpoint(
    request: Request,
    collection_id: int,
    body: CollectionReorderRequest,
) -> dict[str, Any]:
    """Reorder one asset within a manual collection via fractional sort_order."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            col = cols_q.get_collection(conn, collection_id)
            if col is None:
                raise HTTPException(status_code=404, detail=f"Collection {collection_id} not found")
            new_ord = cols_q.reorder_collection_item(
                conn,
                collection_id,
                asset_id=body.asset_id,
                before_asset_id=body.before_asset_id,
                after_asset_id=body.after_asset_id,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "collection_id": collection_id,
        "asset_id": body.asset_id,
        "sort_order": new_ord,
    }


@router.post("/api/trips/detect")
async def detect_trips_endpoint(
    request: Request,
    library_id: Annotated[int | None, Query()] = None,
) -> dict[str, Any]:
    """Run deterministic offline GPS/time-gap Trip detection and return detected Trip collections."""
    db: Database = request.app.state.db
    try:
        from mirrormere.worker.handlers.trips import detect_trips
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail="Offline trip detector is unavailable",
        ) from exc

    trips = await asyncio.to_thread(detect_trips, db, library_id=library_id)
    return {
        "detected_count": len(trips),
        "trips": [t.model_dump() for t in trips],
    }


@router.get("/api/memories/on-this-day", response_model=OnThisDayResponse)
def on_this_day_endpoint(
    request: Request,
    month: Annotated[int | None, Query(ge=1, le=12)] = None,
    day: Annotated[int | None, Query(ge=1, le=31)] = None,
) -> OnThisDayResponse:
    """Return prior-year On This Day photo groups respecting memory_dismissals."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        return cols_q.get_on_this_day(conn, month=month, day=day)


@router.post("/api/memories/dismiss")
def dismiss_memory_endpoint(request: Request, body: MemoryDismissRequest) -> dict[str, bool]:
    """Dismiss a specific On This Day memory group (e.g. '2023-12-18')."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            ok = cols_q.dismiss_memory(conn, body.memory_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": ok}


@router.post("/api/memories/on-this-day/undismiss")
def undismiss_memory_endpoint(request: Request, body: MemoryDismissRequest) -> dict[str, bool]:
    """Restore a previously dismissed On This Day memory group."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            removed = cols_q.undismiss_memory(conn, body.memory_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "removed": removed}
