"""Track 1 parametric edit stack, proposal accept/reject, shadow XMP & XMP export routes."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from mirrormere.api.events import EventHub
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.models import (
    ActiveCloudJobOut,
    AssetEditsResponse,
    EditStackOut,
    EditStackRevertRequest,
    EditStackSaveRequest,
    RenderVersionRequest,
    RenderVersionResponse,
    XmpExportRequest,
    XmpExportResult,
)

router = APIRouter(tags=["edits-xmp"])


def _raise_for_value_error(exc: ValueError) -> None:
    msg = str(exc)
    if "not found" in msg.lower():
        raise HTTPException(status_code=404, detail=msg) from exc
    raise HTTPException(status_code=400, detail=msg) from exc


async def _refresh_shadow_xmp(db: Database, config: BootstrapConfig, asset_id: int) -> None:
    """Best-effort atomic shadow XMP render into DATA_DIR/sidecars/ when exporter is available."""
    try:
        from mirrormere.worker.handlers.xmp_exporter import write_shadow_xmp
    except ImportError:
        return
    await asyncio.to_thread(write_shadow_xmp, db, config, asset_id)


@router.get("/api/assets/{asset_id}/edits", response_model=AssetEditsResponse)
def get_asset_edits_endpoint(request: Request, asset_id: int) -> AssetEditsResponse:
    """Return active parametric edit stack, version history, AI proposals, variants, and active cloud jobs."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    with db.read_conn() as conn:
        if conn.execute("SELECT 1 FROM assets WHERE id = ?", (asset_id,)).fetchone() is None:
            raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")
        return edits_q.get_asset_edits(conn, asset_id, sidecars_dir=config.sidecars_dir)


@router.get("/api/assets/{asset_id}/cloud-jobs", response_model=list[ActiveCloudJobOut])
def list_asset_cloud_jobs_endpoint(request: Request, asset_id: int) -> list[ActiveCloudJobOut]:
    """Return currently active (queued/leased/running) cloud_optin jobs for a single photo."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        if conn.execute("SELECT 1 FROM assets WHERE id = ?", (asset_id,)).fetchone() is None:
            raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")
        return edits_q.list_active_cloud_jobs_for_asset(conn, asset_id)


@router.post("/api/assets/{asset_id}/render-version", response_model=RenderVersionResponse)
async def render_asset_version_endpoint(
    request: Request,
    asset_id: int,
    body: RenderVersionRequest,
) -> RenderVersionResponse:
    """Render full-res edited copy with EXIF preservation & Mirrormere Software tag (or gated in-place replace)."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    if body.destination == "replace_original" and not body.confirm_replace_original:
        raise HTTPException(
            status_code=400,
            detail="Replacing the original file requires explicit confirmation (confirm_replace_original=true).",
        )

    try:
        from mirrormere.worker.handlers.edit_renderer import render_and_save_version
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="Edit renderer is not available yet") from exc

    try:
        result = await asyncio.to_thread(render_and_save_version, db, config, asset_id, body)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover

    hub.publish(
        "asset_updated",
        {
            "id": asset_id,
            "asset_id": asset_id,
            "variant_id": result.variant.id,
            "replaced_original": body.destination == "replace_original",
        },
    )
    return result


@router.put("/api/assets/{asset_id}/edits", response_model=EditStackOut)
async def save_asset_edits_endpoint(
    request: Request,
    asset_id: int,
    body: EditStackSaveRequest,
) -> EditStackOut:
    """Save a new active versioned parametric edit stack and render shadow XMP."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    try:
        with db.write_tx() as conn:
            stack = edits_q.save_edit_stack(
                conn,
                asset_id,
                body.recipe,
                source="user",
                note=body.note,
            )
    except ValueError as exc:
        _raise_for_value_error(exc)

    await _refresh_shadow_xmp(db, config, asset_id)

    with db.read_conn() as conn:
        refreshed = edits_q.get_active_edit_stack(conn, asset_id)
    if refreshed is not None:
        stack = refreshed

    hub.publish(
        "asset_updated",
        {"id": asset_id, "asset_id": asset_id, "edit_version": stack.version},
    )
    return stack


@router.post("/api/assets/{asset_id}/edits/revert")
async def revert_asset_edits_endpoint(
    request: Request,
    asset_id: int,
    body: EditStackRevertRequest | None = None,
) -> dict[str, Any]:
    """Revert an asset's active edit stack to a specific version or back to original (None)."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub
    version = body.version if body is not None else None

    try:
        with db.write_tx() as conn:
            active_stack = edits_q.revert_edit_stack(conn, asset_id, version=version)
    except ValueError as exc:
        _raise_for_value_error(exc)

    await _refresh_shadow_xmp(db, config, asset_id)

    hub.publish(
        "asset_updated",
        {
            "id": asset_id,
            "asset_id": asset_id,
            "edit_version": active_stack.version if active_stack is not None else None,
        },
    )
    return {"active_stack": active_stack.model_dump() if active_stack is not None else None}


@router.post("/api/edits/proposals/{proposal_id}/accept")
async def accept_edit_proposal_endpoint(request: Request, proposal_id: int) -> dict[str, Any]:
    """Accept an AI/preset edit proposal (applying parametric recipe to active stack + shadow XMP)."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    try:
        with db.write_tx() as conn:
            result = edits_q.update_edit_proposal_status(conn, proposal_id, "accepted")
    except ValueError as exc:
        _raise_for_value_error(exc)

    proposal = result["proposal"]
    active_stack = result["active_stack"]

    if active_stack is not None:
        await _refresh_shadow_xmp(db, config, proposal.asset_id)
        with db.read_conn() as conn:
            refreshed = edits_q.get_active_edit_stack(conn, proposal.asset_id)
            if refreshed is not None:
                active_stack = refreshed

    hub.publish(
        "asset_updated",
        {"id": proposal.asset_id, "asset_id": proposal.asset_id, "proposal_id": proposal.id},
    )
    return {
        "proposal": proposal.model_dump(),
        "active_stack": active_stack.model_dump() if active_stack is not None else None,
    }


@router.post("/api/edits/proposals/{proposal_id}/reject")
def reject_edit_proposal_endpoint(request: Request, proposal_id: int) -> dict[str, Any]:
    """Reject an edit proposal without altering the active edit stack."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            result = edits_q.update_edit_proposal_status(conn, proposal_id, "rejected")
    except ValueError as exc:
        _raise_for_value_error(exc)

    return {"proposal": result["proposal"].model_dump()}


@router.post("/api/xmp/export", response_model=XmpExportResult)
async def export_xmp_endpoint(request: Request, body: XmpExportRequest) -> XmpExportResult:
    """Export standards-compliant XMP sidecars (export_bundle default, sidecar_tree, or gated in_place)."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config

    try:
        from mirrormere.worker.handlers.xmp_exporter import export_xmp_assets
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="XMP exporter is not available yet") from exc

    try:
        return await asyncio.to_thread(export_xmp_assets, db, config, body)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover
