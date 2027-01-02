"""Manual/Smart Collections, offline Trips detection, and On This Day memory endpoints."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets
import sqlite3
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, ValidationError

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import collections as cols_q
from mirrormere.db.queries import sharing as sharing_q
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
logger = logging.getLogger(__name__)
_TRIP_SLUG_RE = re.compile(r"[^a-z0-9]+")


class MemoryDismissRequest(BaseModel):
    memory_key: str = Field(min_length=1, max_length=64)


class TripPublishShareRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    subtitle: str | None = Field(default=None, max_length=600)
    theme: Literal["obsidian", "paper", "cinema"] = "obsidian"
    allow_downloads: bool = True
    allow_favorites: bool = True
    pick_goal_count: int | None = Field(default=None, ge=1, le=5000)


class TripPublishShareResponse(BaseModel):
    share_link_id: int
    slug: str
    url: str
    asset_count: int
    title: str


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


@router.post("/api/trips/{trip_id}/publish-share", response_model=TripPublishShareResponse)
async def publish_trip_share_endpoint(
    request: Request,
    trip_id: int,
    body: Annotated[TripPublishShareRequest | None, Body()] = None,
) -> TripPublishShareResponse:
    """Create an editorial Public Share Gallery link (/s/{slug}) directly from a Trip collection."""
    db: Database = request.app.state.db
    config: BootstrapConfig | None = getattr(request.app.state, "config", None)
    opts = body or TripPublishShareRequest()

    with db.read_conn() as rconn:
        col = cols_q.get_collection(rconn, trip_id)
        if col is None:
            raise HTTPException(status_code=404, detail=f"Trip {trip_id} not found")
        if col.kind != "trip":
            raise HTTPException(status_code=400, detail=f"Collection {trip_id} is not a trip")

        col_row = rconn.execute(
            "SELECT cover_asset_id FROM collections WHERE id = ?",
            (int(trip_id),),
        ).fetchone()
        cover_asset_id = (
            int(col_row["cover_asset_id"])
            if col_row is not None and col_row["cover_asset_id"] is not None
            else None
        )
        rows = rconn.execute(
            """
            SELECT ca.asset_id
            FROM collection_assets ca
            JOIN assets a ON a.id = ca.asset_id
            WHERE ca.collection_id = ?
              AND a.status = 'active'
            ORDER BY ca.sort_order ASC, a.captured_at_utc ASC, a.id ASC
            """,
            (int(trip_id),),
        ).fetchall()
        asset_ids = [int(r["asset_id"]) for r in rows]

    if not asset_ids:
        raise HTTPException(status_code=400, detail="Trip has no active photos to publish")

    resolved_title = (opts.title or col.name or col.trip_location_label or f"Trip #{trip_id}").strip()
    resolved_subtitle = (
        opts.subtitle.strip()
        if opts.subtitle is not None and opts.subtitle.strip()
        else col.description
    )
    resolved_cover = cover_asset_id if cover_asset_id in asset_ids else asset_ids[0]

    base_slug = _TRIP_SLUG_RE.sub("-", resolved_title.lower()).strip("-")[:48] or f"trip-{trip_id}"
    candidate_slug = sharing_q.normalize_share_slug(f"{base_slug}-{secrets.token_hex(3)}")

    try:
        with db.write_tx() as wconn:
            created = sharing_q.create_shared_link(
                wconn,
                title=resolved_title,
                asset_ids=asset_ids,
                provider="tailscale_lan",
                slug=candidate_slug,
                description=resolved_subtitle,
                theme=opts.theme,
                cover_asset_id=resolved_cover,
                strip_metadata=True,
                bake_edits=True,
                size_preset="2k",
                allow_download=opts.allow_downloads,
                allow_favorites=opts.allow_favorites,
            )
            link_id = int(created["id"])
            if opts.pick_goal_count is not None:
                with contextlib.suppress(sqlite3.OperationalError):
                    wconn.execute(
                        "UPDATE shared_links SET pick_goal_count = ? WHERE id = ?",
                        (int(opts.pick_goal_count), link_id),
                    )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    link_id = int(created["id"])
    token = str(created["token"])

    if config is not None:
        try:
            from mirrormere.worker.handlers.share_edge import build_share_bundle

            manifest = await asyncio.to_thread(build_share_bundle, db, config, link_id)
            if opts.pick_goal_count is not None:
                manifest["pick_goal_count"] = int(opts.pick_goal_count)
                manifest_path = config.shares_dir / token / "manifest.json"
                if manifest_path.is_file():
                    from mirrormere.worker.handlers.share_renderer import _write_bytes_atomic

                    await asyncio.to_thread(
                        _write_bytes_atomic,
                        manifest_path,
                        json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
                    )
            with db.write_tx() as wconn:
                sharing_q.update_shared_link_edge_state(
                    wconn,
                    link_id,
                    edge_status="bundled",
                    bundle_version=str(
                        manifest.get("bundle_version") or created.get("bundle_version")
                    ),
                )
        except Exception as exc:
            logger.debug("Optional share bundle build skipped for trip link %s: %s", link_id, exc)

    public_slug = str(created.get("slug") or token)
    origin = str(request.base_url).rstrip("/")
    try:
        from mirrormere.worker.handlers.share_edge import get_oci_edge_config

        edge_cfg = get_oci_edge_config(db)
        if edge_cfg.public_origin:
            origin = edge_cfg.public_origin.rstrip("/")
    except Exception:
        pass

    return TripPublishShareResponse(
        share_link_id=link_id,
        slug=public_slug,
        url=f"{origin}/s/{public_slug}",
        asset_count=int(created["asset_count"]),
        title=str(created["title"]),
    )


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
