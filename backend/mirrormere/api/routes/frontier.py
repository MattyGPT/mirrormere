"""Sprint 2C REST routes: Darkroom Briefing, Personal Taste, Pet Detection & Static Web Gallery."""

from __future__ import annotations

import asyncio
import inspect
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from mirrormere.api.events import EventHub
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import briefing_taste as briefing_q
from mirrormere.models import (
    AutoDevelopRequest,
    AutoDevelopResponse,
    DarkroomBriefingResponse,
    FaceDetectionOut,
    StaticGalleryExportRequest,
    StaticGalleryExportResult,
    TastePredictRequest,
    TastePredictResponse,
    TasteProfileResponse,
)

router = APIRouter(tags=["frontier"])


class PetDetectResponse(BaseModel):
    detected_count: int = 0
    faces: list[FaceDetectionOut] = Field(default_factory=list)


def _raise_for_value_error(exc: ValueError | KeyError) -> None:
    msg = str(exc)
    if "not found" in msg.lower():
        raise HTTPException(status_code=404, detail=msg) from exc
    raise HTTPException(status_code=400, detail=msg) from exc


def _require_asset(db: Database, asset_id: int) -> None:
    with db.read_conn() as conn:
        row = conn.execute(
            "SELECT id FROM assets WHERE id = ? AND status = 'active'",
            (asset_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")


def _require_collection(db: Database, collection_id: int) -> None:
    with db.read_conn() as conn:
        row = conn.execute(
            "SELECT id FROM collections WHERE id = ?",
            (collection_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Collection {collection_id} not found")


@router.get("/api/briefing", response_model=DarkroomBriefingResponse)
def get_darkroom_briefing_endpoint(request: Request) -> DarkroomBriefingResponse:
    """Return 100% local Darkroom Briefing (burst keepers, archival rescues, On This Day, counts)."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        return briefing_q.get_darkroom_briefing(conn)


@router.get("/api/taste/profile", response_model=TasteProfileResponse)
async def get_taste_profile_endpoint(request: Request) -> TasteProfileResponse:
    """Return local personal edit-style taste profile computed from accepted edit stacks."""
    db: Database = request.app.state.db
    try:
        from mirrormere.worker.handlers.taste_profile import compute_taste_profile
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail="Personal taste profile engine is unavailable",
        ) from exc

    return await asyncio.to_thread(compute_taste_profile, db)


@router.post("/api/assets/{asset_id}/taste/predict", response_model=TastePredictResponse)
async def predict_asset_taste_endpoint(
    request: Request,
    asset_id: int,
    body: TastePredictRequest | None = None,
) -> TastePredictResponse:
    """Predict a restrained parametric edit recipe tailored to the user's personal editing taste."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    _require_asset(db, asset_id)

    req = body if body is not None else TastePredictRequest()
    try:
        from mirrormere.worker.handlers.taste_profile import predict_personal_style
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail="Personal taste prediction engine is unavailable",
        ) from exc

    try:
        return await asyncio.to_thread(
            predict_personal_style,
            db,
            config,
            asset_id,
            locked_sliders=req.locked_sliders,
            current_recipe=req.current_recipe,
        )
    except (ValueError, KeyError) as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover


@router.post("/api/assets/{asset_id}/auto-develop", response_model=AutoDevelopResponse)
async def auto_develop_asset_endpoint(
    request: Request,
    asset_id: int,
    body: AutoDevelopRequest | None = None,
) -> AutoDevelopResponse:
    """Compute a zero-LLM, closed-loop verified Auto-Develop recipe & ranked film looks."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    _require_asset(db, asset_id)

    req = body if body is not None else AutoDevelopRequest()
    try:
        from mirrormere.worker.handlers.auto_advisor import suggest_local_auto_develop
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail="Local Auto-Develop advisor is unavailable",
        ) from exc

    try:
        return await asyncio.to_thread(
            suggest_local_auto_develop,
            db,
            config,
            asset_id,
            locked_sliders=req.locked_sliders,
            current_recipe=req.current_recipe,
            include_film_look=req.include_film_look,
        )
    except (ValueError, KeyError) as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover


@router.post("/api/assets/{asset_id}/pets/detect", response_model=PetDetectResponse)
async def detect_asset_pets_endpoint(request: Request, asset_id: int) -> PetDetectResponse:
    """Run local CPU pet detection & Re-ID matching on a single asset (0 MiB VRAM)."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub
    _require_asset(db, asset_id)

    try:
        from mirrormere.worker.handlers.pets import process_pet_detect
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail="Pet detection engine is unavailable",
        ) from exc

    pet_engine = getattr(request.app.state, "pet_engine", None)
    image_embedder = getattr(request.app.state, "visual_image_embedder", None)

    kwargs: dict[str, Any] = {"pet_engine": pet_engine}
    sig = inspect.signature(process_pet_detect)
    if image_embedder is not None and "image_embedder" in sig.parameters:
        kwargs["image_embedder"] = image_embedder

    try:
        result = await asyncio.to_thread(
            process_pet_detect,
            db,
            config,
            asset_id,
            **kwargs,
        )
    except (ValueError, KeyError) as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover

    detected_count = int(result.get("detected_count", 0)) if isinstance(result, dict) else 0
    faces = result.get("faces", []) if isinstance(result, dict) else []
    if detected_count > 0:
        hub.publish("asset_updated", {"id": asset_id, "asset_id": asset_id})

    return PetDetectResponse(detected_count=detected_count, faces=faces)


@router.post(
    "/api/collections/{collection_id}/export-gallery",
    response_model=StaticGalleryExportResult,
)
async def export_static_gallery_endpoint(
    request: Request,
    collection_id: int,
    body: StaticGalleryExportRequest | None = None,
) -> StaticGalleryExportResult:
    """Export a collection as a self-contained static web gallery (optionally AES-256-GCM encrypted)."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    _require_collection(db, collection_id)

    req = body if body is not None else StaticGalleryExportRequest()
    try:
        from mirrormere.worker.handlers.gallery_exporter import export_static_web_gallery
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail="Static web gallery exporter is unavailable",
        ) from exc

    try:
        return await asyncio.to_thread(
            export_static_web_gallery,
            db,
            config,
            collection_id,
            req,
        )
    except (ValueError, KeyError) as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover
