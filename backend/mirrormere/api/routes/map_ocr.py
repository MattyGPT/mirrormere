"""Offline Map R-Tree clusters, Trip Route polylines, and On-Demand Local CPU OCR endpoints."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request

from mirrormere.api.events import EventHub
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import map_ocr as map_ocr_q
from mirrormere.models import (
    AssetOcrResponse,
    MapClustersResponse,
    TripRouteResponse,
)

router = APIRouter(tags=["map-ocr"])


@router.get("/api/map/clusters", response_model=MapClustersResponse)
def map_clusters_endpoint(
    request: Request,
    min_lat: Annotated[float, Query(ge=-90.0, le=90.0)] = -90.0,
    max_lat: Annotated[float, Query(ge=-90.0, le=90.0)] = 90.0,
    min_lon: Annotated[float, Query(ge=-180.0, le=180.0)] = -180.0,
    max_lon: Annotated[float, Query(ge=-180.0, le=180.0)] = 180.0,
    zoom: Annotated[int, Query(ge=0, le=22)] = 4,
    library_id: Annotated[int | None, Query()] = None,
    year_min: Annotated[int | None, Query()] = None,
    year_max: Annotated[int | None, Query()] = None,
) -> MapClustersResponse:
    """Return offline R-Tree viewport clusters (zoom < 14) or photo pins (zoom >= 14)."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        return map_ocr_q.get_map_clusters(
            conn,
            min_lat=min_lat,
            max_lat=max_lat,
            min_lon=min_lon,
            max_lon=max_lon,
            zoom=zoom,
            library_id=library_id,
            year_min=year_min,
            year_max=year_max,
        )


@router.get("/api/trips/{collection_id}/route", response_model=TripRouteResponse)
def trip_route_endpoint(request: Request, collection_id: int) -> TripRouteResponse:
    """Return chronologically ordered GPS points for a collection or trip."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        exists = conn.execute(
            "SELECT id FROM collections WHERE id = ?",
            (collection_id,),
        ).fetchone()
        if exists is None:
            raise HTTPException(
                status_code=404,
                detail=f"Collection {collection_id} not found",
            )
        return map_ocr_q.get_trip_route(conn, collection_id)


@router.get("/api/assets/{asset_id}/ocr", response_model=AssetOcrResponse)
def get_asset_ocr_endpoint(request: Request, asset_id: int) -> AssetOcrResponse:
    """Return stored local CPU OCR text and blocks (or empty payload if not scanned yet)."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        exists = conn.execute(
            "SELECT id FROM assets WHERE id = ?",
            (asset_id,),
        ).fetchone()
        if exists is None:
            raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")
        ocr = map_ocr_q.get_asset_ocr(conn, asset_id)

    if ocr is None:
        return AssetOcrResponse(
            asset_id=asset_id,
            full_text="",
            blocks=[],
            model_version="",
            updated_at="",
        )
    return ocr


@router.post("/api/assets/{asset_id}/ocr", response_model=AssetOcrResponse)
async def scan_asset_ocr_endpoint(request: Request, asset_id: int) -> AssetOcrResponse:
    """Run local CPU OCR on demand for an asset, update FTS5, and broadcast asset_updated SSE."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    with db.read_conn() as conn:
        exists = conn.execute(
            "SELECT id FROM assets WHERE id = ?",
            (asset_id,),
        ).fetchone()
    if exists is None:
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")

    try:
        from mirrormere.worker.handlers.ocr import process_asset_ocr
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Local OCR handler unavailable: {exc}",
        ) from exc

    ocr_engine: Any = getattr(request.app.state, "ocr_engine", None)
    try:
        result = await asyncio.to_thread(
            process_asset_ocr,
            db,
            config,
            asset_id,
            ocr_engine=ocr_engine,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    hub.publish(
        "asset_updated",
        {
            "id": asset_id,
            "asset_id": asset_id,
            "ocr_full_text": result.full_text,
            "ocr_blocks": result.blocks,
            "ocr_updated_at": result.updated_at,
        },
    )
    return result
