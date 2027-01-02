"""Track 1 parametric edits, batch develop, auto-horizon, RAW AI denoise, virtual copies, presets & XMP routes."""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from mirrormere.api.events import EventHub
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import (
    ActiveCloudJobOut,
    AiDenoiseRequest,
    AiDenoiseStatus,
    AssetEditsResponse,
    AutoHorizonItemOut,
    AutoHorizonRequest,
    AutoHorizonResponse,
    BatchAiDenoiseRequest,
    BatchAiDenoiseResponse,
    BatchCommitEditsRequest,
    BatchCommitEditsResponse,
    BatchCommitSkippedItem,
    BatchEditRequest,
    BatchEditResponse,
    CommitEditsRequest,
    CommitEditsResponse,
    EditPresetCreateRequest,
    EditPresetOut,
    EditStackOut,
    EditStackRevertRequest,
    EditStackSaveRequest,
    ExportLinearDngRequest,
    ExportLinearDngResponse,
    LutInfoOut,
    ParametricRecipe,
    ReferenceMatchLutRequest,
    RenderVersionRequest,
    RenderVersionResponse,
    RestoreOriginalResponse,
    VirtualCopyCreateRequest,
    VirtualCopyOut,
    XmpExportRequest,
    XmpExportResult,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["edits-xmp"])

_PRESET_SLUG_RE = re.compile(r"[^a-z0-9]+")

# Valid numeric slider ranges for relative batch develop clamping
_RELATIVE_FLOAT_BOUNDS: dict[str, tuple[float, float]] = {
    "straighten_deg": (-45.0, 45.0),
    "exposure_ev": (-4.0, 4.0),
    "contrast": (-100.0, 100.0),
    "highlights": (-100.0, 100.0),
    "shadows": (-100.0, 100.0),
    "whites": (-100.0, 100.0),
    "blacks": (-100.0, 100.0),
    "temp_shift": (-100.0, 100.0),
    "tint": (-100.0, 100.0),
    "vibrance": (-100.0, 100.0),
    "saturation": (-100.0, 100.0),
    "clarity": (-100.0, 100.0),
    "lut_strength": (0.0, 1.0),
    "dehaze": (-100.0, 100.0),
    "texture": (-100.0, 100.0),
    "sharpen_amount": (0.0, 150.0),
    "sharpen_radius": (0.3, 5.0),
    "sharpen_detail": (0.0, 100.0),
    "sharpen_masking": (0.0, 100.0),
    "defringe": (0.0, 100.0),
    "vignette_amount": (-100.0, 100.0),
    "vignette_midpoint": (0.0, 100.0),
    "vignette_feather": (0.0, 100.0),
    "grain_amount": (0.0, 100.0),
    "grain_size": (5.0, 100.0),
    "grain_roughness": (0.0, 100.0),
    "denoise_ai_amount": (0.0, 100.0),
}

_PRESET_PRESERVED_GEOMETRY_FIELDS: tuple[str, ...] = (
    "crop_x",
    "crop_y",
    "crop_w",
    "crop_h",
    "aspect_ratio",
    "straighten_deg",
    "rotation_90",
    "flip_h",
    "flip_v",
    "masks",
    "spot_heals",
)


def _raise_for_value_error(exc: ValueError) -> None:
    msg = str(exc)
    if "not found" in msg.lower():
        raise HTTPException(status_code=404, detail=msg) from exc
    raise HTTPException(status_code=400, detail=msg) from exc


def _bump_edit_proxy_and_enqueue(conn: sqlite3.Connection, asset_id: int) -> int:
    """Increment `assets.edit_proxy_rev` and idempotently enqueue `edit_proxy_gen` on `thumbs`."""
    row = conn.execute(
        """
        UPDATE assets
        SET edit_proxy_rev = edit_proxy_rev + 1,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        RETURNING edit_proxy_rev
        """,
        (int(asset_id),),
    ).fetchone()
    new_rev = int(row["edit_proxy_rev"]) if row is not None else 1
    jobs_q.enqueue_job(
        conn,
        lane="thumbs",
        job_type="edit_proxy_gen",
        dedupe_key=f"edit_proxy_gen:{int(asset_id)}",
        priority=15,
        asset_id=int(asset_id),
        payload={"asset_id": int(asset_id), "edit_proxy_rev": new_rev},
    )
    return new_rev


async def _refresh_shadow_xmp(db: Database, config: BootstrapConfig, asset_id: int) -> None:
    """Best-effort atomic shadow XMP render into DATA_DIR/sidecars/ when exporter is available."""
    try:
        from mirrormere.worker.handlers.xmp_exporter import write_shadow_xmp
    except ImportError:
        return
    await asyncio.to_thread(write_shadow_xmp, db, config, asset_id)


def _row_to_virtual_copy(row: sqlite3.Row) -> VirtualCopyOut:
    return VirtualCopyOut(
        id=int(row["id"]),
        asset_id=int(row["asset_id"]),
        label=str(row["label"]),
        recipe=ParametricRecipe.model_validate_json(str(row["recipe_json"])),
        is_active=bool(row["is_active"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_edit_preset(row: sqlite3.Row) -> EditPresetOut:
    return EditPresetOut(
        id=int(row["id"]),
        slug=str(row["slug"]),
        name=str(row["name"]),
        category=str(row["category"]),
        recipe=ParametricRecipe.model_validate_json(str(row["recipe_json"])),
        is_house_style=bool(row["is_house_style"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _apply_relative_adjustments(
    base: ParametricRecipe,
    adjustments: dict[str, Any],
) -> ParametricRecipe:
    """Apply additive numeric deltas & field overrides onto `base`, clamped to valid bounds."""
    valid_fields = set(ParametricRecipe.model_fields.keys())
    updates: dict[str, Any] = {}
    for key, val in adjustments.items():
        if key not in valid_fields:
            raise ValueError(f"Unknown ParametricRecipe adjustment field: {key!r}")
        if key in _RELATIVE_FLOAT_BOUNDS and isinstance(val, (int, float)) and not isinstance(val, bool):
            lo, hi = _RELATIVE_FLOAT_BOUNDS[key]
            cur = float(getattr(base, key))
            updates[key] = round(max(lo, min(hi, cur + float(val))), 4)
        elif key == "temperature_k" and isinstance(val, (int, float)) and not isinstance(val, bool):
            cur_k = int(base.temperature_k) if base.temperature_k is not None else 5500
            updates[key] = max(2000, min(12000, int(round(cur_k + float(val)))))
        else:
            updates[key] = val
    return base.model_copy(update=updates)


def _merge_preset_onto_recipe(
    base: ParametricRecipe,
    preset_recipe: ParametricRecipe,
) -> ParametricRecipe:
    """Apply preset tone/color/detail/LUT while preserving per-photo geometry & local heals/masks."""
    preserved = {field: getattr(base, field) for field in _PRESET_PRESERVED_GEOMETRY_FIELDS}
    return preset_recipe.model_copy(update=preserved)


def _load_asset_rgb_for_lut(db: Database, config: BootstrapConfig, asset_id: int) -> np.ndarray:
    """Load an asset's small RGB proxy (or original read-only) for reference look matching."""
    from mirrormere.worker.handlers.proxies import ensure_proxy

    with db.read_conn() as rconn:
        row = rconn.execute(
            """
            SELECT a.id, a.rel_path, a.media_type, a.is_raw, l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id = ?
            """,
            (int(asset_id),),
        ).fetchone()
        if row is None:
            raise ValueError(f"Asset {asset_id} not found")
        prows = rconn.execute(
            """
            SELECT tier, rel_path
            FROM asset_proxies
            WHERE asset_id = ? AND tier IN ('micro_320', 'grid_640', 'loupe_2560')
            """,
            (int(asset_id),),
        ).fetchall()

    by_tier = {str(r["tier"]): str(r["rel_path"]) for r in prows}
    img_path: Path | None = None
    for tier in ("grid_640", "micro_320", "loupe_2560"):
        rel = by_tier.get(tier)
        if rel:
            cand = config.proxies_dir / rel
            if cand.is_file() and cand.stat().st_size > 0:
                img_path = cand
                break

    if img_path is None:
        try:
            img_path = ensure_proxy(db, config, int(asset_id), "micro_320")
        except Exception:
            orig = Path(str(row["root_path"])).expanduser().resolve() / str(row["rel_path"])
            if orig.is_file():
                img_path = orig

    if img_path is None or not img_path.is_file():
        raise FileNotFoundError(f"Could not resolve image bytes for asset {asset_id}")

    with Image.open(img_path) as im:
        oriented = ImageOps.exif_transpose(im).convert("RGB")
        return np.ascontiguousarray(np.asarray(oriented, dtype=np.uint8))


# ============================================================================
# Batch Develop, Auto-Horizon & Batch RAW AI Denoise (static paths FIRST)
# ============================================================================


@router.post("/api/assets/batch-edits", response_model=BatchEditResponse)
async def batch_edits_endpoint(
    request: Request,
    body: BatchEditRequest,
) -> BatchEditResponse:
    """Apply relative/absolute edits, a saved preset, or House Style non-destructively across N photos."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    def _run_batch() -> tuple[list[int], list[int], str | None, dict[int, int]]:
        unique_ids = list(dict.fromkeys(int(aid) for aid in body.asset_ids))
        updated_ids: list[int] = []
        skipped_ids: list[int] = []
        revs: dict[int, int] = {}
        preset_name: str | None = None

        with db.write_tx() as conn:
            target_preset_recipe: ParametricRecipe | None = None
            if body.mode == "preset":
                if body.preset_id is not None:
                    prow = conn.execute(
                        "SELECT * FROM edit_presets WHERE id = ?",
                        (int(body.preset_id),),
                    ).fetchone()
                elif body.preset_slug:
                    prow = conn.execute(
                        "SELECT * FROM edit_presets WHERE slug = ?",
                        (body.preset_slug.strip(),),
                    ).fetchone()
                else:
                    raise ValueError("preset_id or preset_slug is required when mode='preset'")
                if prow is None:
                    raise ValueError("Edit preset not found")
                preset_name = str(prow["name"])
                target_preset_recipe = ParametricRecipe.model_validate_json(str(prow["recipe_json"]))
            elif body.mode == "house_style":
                prow = conn.execute(
                    """
                    SELECT * FROM edit_presets
                    WHERE is_house_style = 1
                    ORDER BY updated_at DESC, id DESC
                    LIMIT 1
                    """
                ).fetchone()
                if prow is not None:
                    preset_name = str(prow["name"])
                    target_preset_recipe = ParametricRecipe.model_validate_json(str(prow["recipe_json"]))
                else:
                    from mirrormere.worker.handlers.taste_profile import compute_taste_profile

                    taste = compute_taste_profile(db)
                    if taste.ready and taste.median_recipe is not None:
                        preset_name = "My Darkroom Style"
                        target_preset_recipe = taste.median_recipe
                    else:
                        raise ValueError("House Style preset not found")
            elif body.mode == "absolute" and body.recipe is None and not body.adjustments:
                raise ValueError("recipe or adjustments is required when mode='absolute'")

            for aid in unique_ids:
                exists = conn.execute(
                    "SELECT 1 FROM assets WHERE id = ? AND status = 'active'",
                    (aid,),
                ).fetchone()
                if exists is None:
                    skipped_ids.append(aid)
                    continue

                cur_stack = edits_q.get_active_edit_stack(conn, aid)
                base_recipe = cur_stack.recipe if cur_stack is not None else ParametricRecipe()

                if body.mode == "relative":
                    new_recipe = _apply_relative_adjustments(base_recipe, body.adjustments)
                    note = body.note or "Batch Develop (Relative)"
                    source = "user"
                elif body.mode == "absolute":
                    if body.recipe is not None:
                        new_recipe = body.recipe
                    else:
                        new_recipe = ParametricRecipe.model_validate(body.adjustments)
                    note = body.note or "Batch Develop"
                    source = "user"
                else:
                    assert target_preset_recipe is not None
                    new_recipe = _merge_preset_onto_recipe(base_recipe, target_preset_recipe)
                    note = body.note or f"Preset: {preset_name}"
                    source = "preset"

                edits_q.save_edit_stack(
                    conn,
                    aid,
                    new_recipe,
                    source=source,
                    note=note,
                )
                revs[aid] = _bump_edit_proxy_and_enqueue(conn, aid)
                updated_ids.append(aid)

        return updated_ids, skipped_ids, preset_name, revs

    try:
        updated_ids, skipped_ids, preset_name, revs = await asyncio.to_thread(_run_batch)
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover

    for aid in updated_ids:
        await _refresh_shadow_xmp(db, config, aid)
        hub.publish(
            "asset_updated",
            {"id": aid, "asset_id": aid, "edit_proxy_rev": revs.get(aid, 1)},
        )

    return BatchEditResponse(
        updated_count=len(updated_ids),
        asset_ids=updated_ids,
        skipped_asset_ids=skipped_ids,
        preset_applied=preset_name,
    )


class BatchAutoEnhanceRequest(BaseModel):
    asset_ids: list[int] = Field(..., min_length=1, max_length=2000)
    include_film_look: bool = False
    auto_optics: bool = False


class BatchAutoEnhanceResponse(BaseModel):
    updated_count: int
    skipped_count: int
    asset_ids: list[int]


class BatchLensOpticsRequest(BaseModel):
    asset_ids: list[int] = Field(..., min_length=1, max_length=2000)
    enable: bool = True
    apply_recommended_sharpness: bool = True


class BatchLensOpticsResponse(BaseModel):
    updated_count: int
    matched_profiles_count: int
    asset_ids: list[int]


@router.post("/api/assets/batch-auto-enhance", response_model=BatchAutoEnhanceResponse)
async def batch_auto_enhance_endpoint(
    request: Request,
    body: BatchAutoEnhanceRequest,
) -> BatchAutoEnhanceResponse:
    """Run Smart Auto Enhance v2 (DxO Smart Lighting + ClearView Plus + 2-axis WB) en masse."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    def _run() -> tuple[list[int], int, dict[int, int]]:
        from mirrormere.worker.handlers.auto_advisor import suggest_local_auto_develop

        unique_ids = list(dict.fromkeys(int(aid) for aid in body.asset_ids))
        updated: list[int] = []
        skipped = 0
        revs: dict[int, int] = {}

        for aid in unique_ids:
            try:
                with db.read_conn() as rconn:
                    cur_stack = edits_q.get_active_edit_stack(rconn, aid)
                cur_recipe = cur_stack.recipe if cur_stack is not None else ParametricRecipe()
                res = suggest_local_auto_develop(
                    db,
                    config,
                    aid,
                    current_recipe=cur_recipe,
                    include_film_look=body.include_film_look,
                    auto_optics=body.auto_optics,
                )
                with db.write_tx() as wconn:
                    edits_q.save_edit_stack(
                        wconn,
                        aid,
                        res.recipe,
                        source="local_auto",
                        note=f"Smart Auto Enhance ({res.reason})",
                    )
                    revs[aid] = _bump_edit_proxy_and_enqueue(wconn, aid)
                updated.append(aid)
            except Exception as exc:
                logger.debug("Batch Auto Enhance skipped asset %d: %s", aid, exc)
                skipped += 1
        return updated, skipped, revs

    updated_ids, skipped_count, revs = await asyncio.to_thread(_run)
    for aid in updated_ids:
        await _refresh_shadow_xmp(db, config, aid)
        hub.publish(
            "asset_updated",
            {"id": aid, "asset_id": aid, "edit_proxy_rev": revs.get(aid, 1)},
        )
    return BatchAutoEnhanceResponse(
        updated_count=len(updated_ids),
        skipped_count=skipped_count,
        asset_ids=updated_ids,
    )


@router.post("/api/assets/batch-lens-optics", response_model=BatchLensOpticsResponse)
async def batch_lens_optics_endpoint(
    request: Request,
    body: BatchLensOpticsRequest,
) -> BatchLensOpticsResponse:
    """Apply calibrated Lensfun / Sony optical distortion, CA, vignetting & DxO Lens Sharpness en masse."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    def _run() -> tuple[list[int], int, dict[int, int]]:
        from mirrormere.imaging.lens_optics import LensMetadata, resolve_lens_optics

        unique_ids = list(dict.fromkeys(int(aid) for aid in body.asset_ids))
        updated: list[int] = []
        matched_count = 0
        revs: dict[int, int] = {}

        with db.write_tx() as conn:
            for aid in unique_ids:
                row = conn.execute(
                    """
                    SELECT a.id, m.camera_make, m.camera_model, m.lens_model,
                           m.focal_length_mm, m.aperture_fnumber, m.iso
                    FROM assets a
                    LEFT JOIN asset_metadata m ON m.asset_id = a.id
                    WHERE a.id = ? AND a.status = 'active'
                    """,
                    (aid,),
                ).fetchone()
                if row is None:
                    continue
                cur_stack = edits_q.get_active_edit_stack(conn, aid)
                base_recipe = cur_stack.recipe if cur_stack is not None else ParametricRecipe()
                if body.enable:
                    meta = LensMetadata(
                        camera_make=str(row["camera_make"]) if row["camera_make"] else None,
                        camera_model=str(row["camera_model"]) if row["camera_model"] else None,
                        lens_model=str(row["lens_model"]) if row["lens_model"] else None,
                        focal_length_mm=float(row["focal_length_mm"]) if row["focal_length_mm"] is not None else None,
                        aperture=float(row["aperture_fnumber"]) if row["aperture_fnumber"] is not None else None,
                        iso=int(row["iso"]) if row["iso"] is not None else None,
                    )
                    resolved = resolve_lens_optics(meta)
                    if resolved.matched:
                        matched_count += 1
                    updates: dict[str, Any] = {
                        "lens_correction": True,
                        "lens_distortion": 100.0,
                        "lens_vignetting": 100.0,
                        "lens_ca": True,
                    }
                    if body.apply_recommended_sharpness:
                        updates["lens_sharpness"] = resolved.recommended_sharpness
                    new_recipe = base_recipe.model_copy(update=updates)
                    note = f"Lens Optics ({resolved.profile_name or 'Generic'})"
                else:
                    new_recipe = base_recipe.model_copy(
                        update={"lens_correction": False, "lens_sharpness": 0.0}
                    )
                    note = "Lens Optics disabled"

                edits_q.save_edit_stack(conn, aid, new_recipe, source="local_auto", note=note)
                revs[aid] = _bump_edit_proxy_and_enqueue(conn, aid)
                updated.append(aid)

        return updated, matched_count, revs

    updated_ids, matched_count, revs = await asyncio.to_thread(_run)
    for aid in updated_ids:
        await _refresh_shadow_xmp(db, config, aid)
        hub.publish(
            "asset_updated",
            {"id": aid, "asset_id": aid, "edit_proxy_rev": revs.get(aid, 1)},
        )
    return BatchLensOpticsResponse(
        updated_count=len(updated_ids),
        matched_profiles_count=matched_count,
        asset_ids=updated_ids,
    )


@router.post("/api/assets/batch-auto-horizon", response_model=AutoHorizonResponse)
async def batch_auto_horizon_endpoint(
    request: Request,
    body: AutoHorizonRequest,
) -> AutoHorizonResponse:
    """Detect (and optionally apply) dominant horizon leveling across N photos on CPU (0 MiB VRAM)."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    from mirrormere.imaging.horizon import detect_horizon_for_asset

    def _run_horizon() -> tuple[list[AutoHorizonItemOut], list[int]]:
        unique_ids = list(dict.fromkeys(int(aid) for aid in body.asset_ids))
        results: list[AutoHorizonItemOut] = []
        applied_ids: list[int] = []

        for aid in unique_ids:
            angle_deg, confidence = detect_horizon_for_asset(
                db, config, aid, min_confidence=body.min_confidence
            )
            did_apply = False
            if body.apply and confidence >= body.min_confidence and abs(angle_deg) >= 0.15:
                with db.write_tx() as conn:
                    cur_stack = edits_q.get_active_edit_stack(conn, aid)
                    base_rec = cur_stack.recipe if cur_stack is not None else ParametricRecipe()
                    updated_rec = base_rec.model_copy(update={"straighten_deg": float(angle_deg)})
                    edits_q.save_edit_stack(
                        conn,
                        aid,
                        updated_rec,
                        source="local_auto",
                        note=f"Auto-Horizon ({angle_deg:+.2f}°)",
                    )
                    _bump_edit_proxy_and_enqueue(conn, aid)
                did_apply = True
                applied_ids.append(aid)
            results.append(
                AutoHorizonItemOut(
                    asset_id=aid,
                    angle_deg=angle_deg,
                    confidence=confidence,
                    applied=did_apply,
                )
            )
        return results, applied_ids

    try:
        items, applied_ids = await asyncio.to_thread(_run_horizon)
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover

    for aid in applied_ids:
        await _refresh_shadow_xmp(db, config, aid)
        hub.publish("asset_updated", {"id": aid, "asset_id": aid})

    return AutoHorizonResponse(items=items, applied_count=len(applied_ids))


def _enqueue_or_run_denoise(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    model_id: str | None,
    amount: float,
    device: str,
    apply_to_stack: bool,
    sync_execute: bool,
    priority: int = 20,
) -> AiDenoiseStatus:
    from mirrormere.imaging.raw_denoise import (
        DEFAULT_DENOISE_MODEL_ID,
        get_denoise_status,
        resolve_denoise_model,
        run_raw_ai_denoise,
    )

    with db.read_conn() as rconn:
        exists = rconn.execute("SELECT 1 FROM assets WHERE id = ?", (int(asset_id),)).fetchone()
        if exists is None:
            raise ValueError(f"Asset {asset_id} not found")
        default_model = settings_q.get_setting(rconn, "ai_denoise_default_model", DEFAULT_DENOISE_MODEL_ID)

    eff_model_id = (model_id or str(default_model or DEFAULT_DENOISE_MODEL_ID)).strip().strip('"')
    spec = resolve_denoise_model(eff_model_id, config.data_dir)

    if sync_execute:
        run_raw_ai_denoise(
            db,
            config,
            int(asset_id),
            model_id=spec.model_id,
            device=device,
            amount=amount,
            apply_to_stack=apply_to_stack,
        )
        return get_denoise_status(db, config, int(asset_id), model_id=spec.model_id)

    status = get_denoise_status(db, config, int(asset_id), model_id=spec.model_id)
    if status.status == "cached":
        if apply_to_stack:
            with db.write_tx() as wconn:
                cur = edits_q.get_active_edit_stack(wconn, int(asset_id))
                base = cur.recipe if cur is not None else ParametricRecipe()
                updated = base.model_copy(
                    update={"denoise_ai_model": spec.model_id, "denoise_ai_amount": float(amount)}
                )
                edits_q.save_edit_stack(
                    wconn,
                    int(asset_id),
                    updated,
                    source="local_auto",
                    note=f"AI Denoise ({spec.model_id})",
                )
                _bump_edit_proxy_and_enqueue(wconn, int(asset_id))
            status.amount = float(amount)
        return status

    with db.write_tx() as wconn:
        job_id, _created = jobs_q.enqueue_job(
            wconn,
            lane="thumbs",
            job_type="raw_ai_denoise",
            dedupe_key=f"raw_ai_denoise:{int(asset_id)}:{spec.model_id}",
            priority=priority,
            asset_id=int(asset_id),
            payload={
                "asset_id": int(asset_id),
                "model_id": spec.model_id,
                "device": device,
                "amount": float(amount),
                "apply_to_stack": bool(apply_to_stack),
            },
        )
    return AiDenoiseStatus(
        asset_id=int(asset_id),
        status="queued",
        model_id=spec.model_id,
        amount=float(amount),
        job_id=job_id,
    )


@router.post("/api/assets/batch-denoise", response_model=BatchAiDenoiseResponse)
async def batch_denoise_endpoint(
    request: Request,
    body: BatchAiDenoiseRequest,
) -> BatchAiDenoiseResponse:
    """Queue or synchronously execute RAW AI Denoise across N selected photos."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    def _run_batch_denoise() -> list[AiDenoiseStatus]:
        unique_ids = list(dict.fromkeys(int(aid) for aid in body.asset_ids))
        out: list[AiDenoiseStatus] = []
        for aid in unique_ids:
            out.append(
                _enqueue_or_run_denoise(
                    db,
                    config,
                    aid,
                    model_id=body.model_id,
                    amount=body.amount,
                    device=body.device,
                    apply_to_stack=body.apply_to_stack,
                    sync_execute=body.sync_execute,
                    priority=40,
                )
            )
        return out

    try:
        items = await asyncio.to_thread(_run_batch_denoise)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover

    queued_count = sum(1 for item in items if item.status in ("queued", "running"))
    cached_count = sum(1 for item in items if item.status == "cached")
    for item in items:
        if item.status == "cached":
            hub.publish("asset_updated", {"id": item.asset_id, "asset_id": item.asset_id})

    return BatchAiDenoiseResponse(
        queued_count=queued_count,
        cached_count=cached_count,
        items=items,
    )


# ============================================================================
# 3D LUT GPU Texture Export & Reference-Photo OKLab Look Transfer
# ============================================================================


@router.post("/api/luts/match-reference", response_model=LutInfoOut)
async def match_reference_lut_endpoint(
    request: Request,
    body: ReferenceMatchLutRequest,
) -> LutInfoOut:
    """Build a local <10 ms 32^3 OKLab reference-match .cube LUT from a reference photo."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    from mirrormere.worker.handlers.luts import build_reference_match_lut

    def _run_match() -> LutInfoOut:
        ref_rgb = _load_asset_rgb_for_lut(db, config, int(body.reference_asset_id))
        if body.source_asset_id is not None:
            src_rgb = _load_asset_rgb_for_lut(db, config, int(body.source_asset_id))
        else:
            # Neutral balanced gradient baseline when matching a reference standalone
            grad = np.linspace(12, 244, 64, dtype=np.uint8)
            rr, gg = np.meshgrid(grad, grad)
            bb = ((rr.astype(np.uint16) + gg.astype(np.uint16)) // 2).astype(np.uint8)
            src_rgb = np.stack([rr, gg, bb], axis=-1)

        info = build_reference_match_lut(
            src_rgb,
            ref_rgb,
            name=body.name,
            data_dir=config.data_dir,
        )

        if body.apply_to_source and body.source_asset_id is not None:
            with db.write_tx() as wconn:
                cur = edits_q.get_active_edit_stack(wconn, int(body.source_asset_id))
                base = cur.recipe if cur is not None else ParametricRecipe()
                updated = base.model_copy(
                    update={"lut_id": info.id, "lut_strength": float(body.strength)}
                )
                edits_q.save_edit_stack(
                    wconn,
                    int(body.source_asset_id),
                    updated,
                    source="preset",
                    note=f"Matched Look: {info.name}",
                )
                _bump_edit_proxy_and_enqueue(wconn, int(body.source_asset_id))
        return info

    try:
        info = await asyncio.to_thread(_run_match)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover

    if body.apply_to_source and body.source_asset_id is not None:
        await _refresh_shadow_xmp(db, config, int(body.source_asset_id))
        hub.publish(
            "asset_updated",
            {"id": int(body.source_asset_id), "asset_id": int(body.source_asset_id)},
        )
    return info


@router.get("/api/luts/{lut_id}/texture")
async def get_lut_texture_endpoint(request: Request, lut_id: str) -> Response:
    """Serve exact 98,304 raw 32x32x32 RGB uint8 bytes (`X-Lut-Size: 32`) for WebGL2 sampler3D."""
    config: BootstrapConfig = request.app.state.config
    from mirrormere.worker.handlers.luts import export_lut_texture_rgb8

    try:
        raw_bytes = await asyncio.to_thread(export_lut_texture_rgb8, lut_id, config.data_dir, size=32)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return Response(
        content=raw_bytes,
        media_type="application/octet-stream",
        headers={
            "X-Lut-Size": "32",
            "Cache-Control": "private, max-age=3600",
        },
    )


# ============================================================================
# Per-Asset Edits, RAW AI Denoise, Linear DNG Export & Virtual Copies
# ============================================================================


@router.get("/api/assets/{asset_id}/edits", response_model=AssetEditsResponse)
def get_asset_edits_endpoint(request: Request, asset_id: int) -> AssetEditsResponse:
    """Return active parametric edit stack, version history, AI proposals, variants, and active cloud jobs."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    with db.read_conn() as conn:
        if conn.execute("SELECT 1 FROM assets WHERE id = ?", (asset_id,)).fetchone() is None:
            raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")
        return edits_q.get_asset_edits(
            conn,
            asset_id,
            sidecars_dir=config.sidecars_dir,
            data_dir=config.data_dir,
        )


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

    event_payload: dict[str, Any] = {
        "id": asset_id,
        "asset_id": asset_id,
        "variant_id": result.variant.id,
        "replaced_original": body.destination == "replace_original",
    }
    if result.edit_proxy_rev > 0:
        event_payload["edit_proxy_rev"] = result.edit_proxy_rev
    hub.publish("asset_updated", event_payload)
    return result


@router.post("/api/assets/{asset_id}/commit-edits", response_model=CommitEditsResponse)
async def commit_asset_edits_endpoint(
    request: Request,
    asset_id: int,
    body: CommitEditsRequest,
) -> CommitEditsResponse:
    """Commit active non-destructive edits directly onto the JPG/PNG/WebP on disk & reset stack."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    if not body.confirm:
        raise HTTPException(
            status_code=400,
            detail="Committing edits onto the original file requires confirm=true.",
        )

    from mirrormere.worker.handlers.edit_renderer import commit_edits_to_file

    try:
        result = await asyncio.to_thread(commit_edits_to_file, db, config, asset_id, body)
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
            "edit_proxy_rev": result.edit_proxy_rev,
            "replaced_original": True,
        },
    )
    return result


@router.post("/api/assets/{asset_id}/restore-original", response_model=RestoreOriginalResponse)
async def restore_asset_original_endpoint(
    request: Request,
    asset_id: int,
) -> RestoreOriginalResponse:
    """Restore the untouched original file from Mirrormere's replaced_originals/ safety backup."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    from mirrormere.worker.handlers.edit_renderer import restore_original_from_backup

    try:
        result = await asyncio.to_thread(restore_original_from_backup, db, config, asset_id)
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
            "edit_proxy_rev": result.edit_proxy_rev,
            "restored_original": True,
        },
    )
    return result


@router.post("/api/assets/batch-commit-edits", response_model=BatchCommitEditsResponse)
async def batch_commit_edits_endpoint(
    request: Request,
    body: BatchCommitEditsRequest,
) -> BatchCommitEditsResponse:
    """Commit active non-destructive edits in-place across N selected JPEGs/PNGs/WebPs, skipping RAWs/unedited."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    if not body.confirm:
        raise HTTPException(
            status_code=400,
            detail="Batch committing edits onto files requires confirm=true.",
        )

    from mirrormere.worker.handlers.edit_renderer import commit_edits_to_file

    def _run() -> tuple[list[int], list[BatchCommitSkippedItem], dict[int, int]]:
        unique_ids = list(dict.fromkeys(int(aid) for aid in body.asset_ids))
        committed: list[int] = []
        skipped: list[BatchCommitSkippedItem] = []
        revs: dict[int, int] = {}
        single_req = CommitEditsRequest(
            quality=body.quality,
            append_mirrormere_exif=body.append_mirrormere_exif,
            keep_backup=body.keep_backup,
            confirm=True,
        )

        # Pre-fetch filenames for clean skip diagnostics
        fn_map: dict[int, str] = {}
        with db.read_conn() as rconn:
            for chunk_start in range(0, len(unique_ids), 500):
                chunk = unique_ids[chunk_start : chunk_start + 500]
                ph = ",".join("?" for _ in chunk)
                for r in rconn.execute(
                    f"SELECT id, filename FROM assets WHERE id IN ({ph})",
                    chunk,
                ).fetchall():
                    fn_map[int(r["id"])] = str(r["filename"])

        for aid in unique_ids:
            try:
                res = commit_edits_to_file(db, config, aid, single_req)
                committed.append(aid)
                revs[aid] = res.edit_proxy_rev
            except (ValueError, FileNotFoundError, PermissionError) as exc:
                skipped.append(
                    BatchCommitSkippedItem(
                        asset_id=aid,
                        filename=fn_map.get(aid),
                        reason=str(exc),
                    )
                )
            except Exception as exc:
                logger.warning("Batch commit failed for asset %d: %s", aid, exc)
                skipped.append(
                    BatchCommitSkippedItem(
                        asset_id=aid,
                        filename=fn_map.get(aid),
                        reason=str(exc),
                    )
                )
        return committed, skipped, revs

    committed_ids, skipped_items, revs = await asyncio.to_thread(_run)
    for aid in committed_ids:
        hub.publish(
            "asset_updated",
            {
                "id": aid,
                "asset_id": aid,
                "edit_proxy_rev": revs.get(aid, 1),
                "replaced_original": True,
            },
        )
    return BatchCommitEditsResponse(
        committed_count=len(committed_ids),
        skipped_count=len(skipped_items),
        committed_asset_ids=committed_ids,
        skipped=skipped_items,
    )


@router.put("/api/assets/{asset_id}/edits", response_model=EditStackOut)
async def save_asset_edits_endpoint(
    request: Request,
    asset_id: int,
    body: EditStackSaveRequest,
) -> EditStackOut:
    """Save a new active versioned parametric edit stack, enqueue edited proxy rebake & render shadow XMP."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    def _save_tx() -> tuple[EditStackOut, int]:
        with db.write_tx() as conn:
            saved = edits_q.save_edit_stack(
                conn,
                asset_id,
                body.recipe,
                source="user",
                note=body.note,
            )
            new_rev = _bump_edit_proxy_and_enqueue(conn, asset_id)
            return saved, new_rev

    try:
        stack, edit_proxy_rev = await asyncio.to_thread(_save_tx)
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover

    await _refresh_shadow_xmp(db, config, asset_id)

    def _read_refreshed() -> EditStackOut | None:
        with db.read_conn() as conn:
            return edits_q.get_active_edit_stack(conn, asset_id)

    refreshed = await asyncio.to_thread(_read_refreshed)
    if refreshed is not None:
        stack = refreshed

    hub.publish(
        "asset_updated",
        {
            "id": asset_id,
            "asset_id": asset_id,
            "edit_version": stack.version,
            "edit_proxy_rev": edit_proxy_rev,
        },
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

    def _revert_tx() -> tuple[EditStackOut | None, int]:
        with db.write_tx() as conn:
            reverted = edits_q.revert_edit_stack(conn, asset_id, version=version)
            new_rev = _bump_edit_proxy_and_enqueue(conn, asset_id)
            return reverted, new_rev

    try:
        active_stack, edit_proxy_rev = await asyncio.to_thread(_revert_tx)
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover

    await _refresh_shadow_xmp(db, config, asset_id)

    hub.publish(
        "asset_updated",
        {
            "id": asset_id,
            "asset_id": asset_id,
            "edit_version": active_stack.version if active_stack is not None else None,
            "edit_proxy_rev": edit_proxy_rev,
        },
    )
    return {"active_stack": active_stack.model_dump() if active_stack is not None else None}


@router.post("/api/assets/{asset_id}/denoise", response_model=AiDenoiseStatus)
async def denoise_asset_endpoint(
    request: Request,
    asset_id: int,
    body: AiDenoiseRequest | None = None,
) -> AiDenoiseStatus:
    """Queue or run DeepPRIME-class RAW/image AI Denoise for a single asset."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub
    req_body = body if body is not None else AiDenoiseRequest()

    try:
        status = await asyncio.to_thread(
            _enqueue_or_run_denoise,
            db,
            config,
            asset_id,
            model_id=req_body.model_id,
            amount=req_body.amount,
            device=req_body.device,
            apply_to_stack=req_body.apply_to_stack,
            sync_execute=req_body.sync_execute,
            priority=20,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover

    if status.status == "cached":
        if req_body.apply_to_stack:
            await _refresh_shadow_xmp(db, config, asset_id)
        hub.publish("asset_updated", {"id": asset_id, "asset_id": asset_id})
    return status


@router.get("/api/assets/{asset_id}/denoise/status", response_model=AiDenoiseStatus)
async def get_asset_denoise_status_endpoint(
    request: Request,
    asset_id: int,
    model_id: str | None = None,
) -> AiDenoiseStatus:
    """Return current AI denoise cache or queue status for an asset."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    from mirrormere.imaging.raw_denoise import get_denoise_status

    try:
        return await asyncio.to_thread(get_denoise_status, db, config, asset_id, model_id=model_id)
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover


@router.post("/api/assets/{asset_id}/export-dng", response_model=ExportLinearDngResponse)
async def export_linear_dng_endpoint(
    request: Request,
    asset_id: int,
    body: ExportLinearDngRequest | None = None,
) -> ExportLinearDngResponse:
    """Export a 16-bit Linear DNG from cached (or freshly computed) AI denoised linear RGB."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    req_body = body if body is not None else ExportLinearDngRequest()

    from mirrormere.imaging.raw_denoise import export_linear_dng

    try:
        return await asyncio.to_thread(
            export_linear_dng,
            db,
            config,
            asset_id,
            model_id=req_body.model_id,
            amount=req_body.amount,
            output_dir=req_body.output_dir,
            run_denoise_if_missing=req_body.run_denoise_if_missing,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover


@router.get("/api/assets/{asset_id}/virtual-copies", response_model=list[VirtualCopyOut])
def list_virtual_copies_endpoint(request: Request, asset_id: int) -> list[VirtualCopyOut]:
    """List non-destructive virtual copies for an asset."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        if conn.execute("SELECT 1 FROM assets WHERE id = ?", (asset_id,)).fetchone() is None:
            raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")
        rows = conn.execute(
            """
            SELECT * FROM asset_virtual_copies
            WHERE asset_id = ?
            ORDER BY created_at ASC, id ASC
            """,
            (int(asset_id),),
        ).fetchall()
        return [_row_to_virtual_copy(r) for r in rows]


@router.post("/api/assets/{asset_id}/virtual-copies", response_model=VirtualCopyOut)
async def create_virtual_copy_endpoint(
    request: Request,
    asset_id: int,
    body: VirtualCopyCreateRequest,
) -> VirtualCopyOut:
    """Create a named non-destructive virtual copy (optionally activating it immediately)."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    def _create_tx() -> VirtualCopyOut:
        with db.write_tx() as conn:
            if conn.execute("SELECT 1 FROM assets WHERE id = ?", (asset_id,)).fetchone() is None:
                raise ValueError(f"Asset {asset_id} not found")
            if body.recipe is not None:
                rec = body.recipe
            else:
                cur_stack = edits_q.get_active_edit_stack(conn, asset_id)
                rec = cur_stack.recipe if cur_stack is not None else ParametricRecipe()

            if body.activate:
                conn.execute(
                    "UPDATE asset_virtual_copies SET is_active = 0 WHERE asset_id = ?",
                    (int(asset_id),),
                )
            row = conn.execute(
                """
                INSERT INTO asset_virtual_copies (asset_id, label, recipe_json, is_active)
                VALUES (?, ?, ?, ?)
                RETURNING *
                """,
                (int(asset_id), body.label.strip(), rec.model_dump_json(), 1 if body.activate else 0),
            ).fetchone()
            vc = _row_to_virtual_copy(row)
            if body.activate:
                edits_q.save_edit_stack(
                    conn,
                    asset_id,
                    vc.recipe,
                    source="user",
                    note=f"Virtual Copy: {vc.label}",
                )
                _bump_edit_proxy_and_enqueue(conn, asset_id)
            return vc

    try:
        vc = await asyncio.to_thread(_create_tx)
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover

    if body.activate:
        await _refresh_shadow_xmp(db, config, asset_id)
        hub.publish("asset_updated", {"id": asset_id, "asset_id": asset_id})
    return vc


@router.delete("/api/assets/{asset_id}/virtual-copies/{copy_id}")
async def delete_virtual_copy_endpoint(
    request: Request,
    asset_id: int,
    copy_id: int,
) -> dict[str, Any]:
    """Delete a virtual copy belonging to an asset."""
    db: Database = request.app.state.db

    def _delete_tx() -> bool:
        with db.write_tx() as conn:
            cur = conn.execute(
                "DELETE FROM asset_virtual_copies WHERE id = ? AND asset_id = ?",
                (int(copy_id), int(asset_id)),
            )
            return cur.rowcount > 0

    deleted = await asyncio.to_thread(_delete_tx)
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail=f"Virtual copy {copy_id} not found for asset {asset_id}",
        )
    return {"deleted": True, "id": int(copy_id), "asset_id": int(asset_id)}


@router.post(
    "/api/assets/{asset_id}/virtual-copies/{copy_id}/activate",
    response_model=VirtualCopyOut,
)
async def activate_virtual_copy_endpoint(
    request: Request,
    asset_id: int,
    copy_id: int,
) -> VirtualCopyOut:
    """Activate a virtual copy, applying its recipe to the active edit stack & rebaking edited proxies."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    def _activate_tx() -> tuple[VirtualCopyOut, int]:
        with db.write_tx() as conn:
            target = conn.execute(
                "SELECT * FROM asset_virtual_copies WHERE id = ? AND asset_id = ?",
                (int(copy_id), int(asset_id)),
            ).fetchone()
            if target is None:
                raise ValueError(f"Virtual copy {copy_id} not found for asset {asset_id}")
            conn.execute(
                "UPDATE asset_virtual_copies SET is_active = 0 WHERE asset_id = ?",
                (int(asset_id),),
            )
            updated = conn.execute(
                """
                UPDATE asset_virtual_copies
                SET is_active = 1,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                RETURNING *
                """,
                (int(copy_id),),
            ).fetchone()
            vc = _row_to_virtual_copy(updated)
            edits_q.save_edit_stack(
                conn,
                asset_id,
                vc.recipe,
                source="user",
                note=f"Virtual Copy: {vc.label}",
            )
            new_rev = _bump_edit_proxy_and_enqueue(conn, asset_id)
            return vc, new_rev

    try:
        vc, edit_proxy_rev = await asyncio.to_thread(_activate_tx)
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover

    await _refresh_shadow_xmp(db, config, asset_id)
    hub.publish(
        "asset_updated",
        {"id": asset_id, "asset_id": asset_id, "edit_proxy_rev": edit_proxy_rev},
    )
    return vc


# ============================================================================
# Reusable Edit Presets & 1-Click House Style
# ============================================================================


@router.get("/api/presets", response_model=list[EditPresetOut])
def list_presets_endpoint(request: Request) -> list[EditPresetOut]:
    """List saved edit presets (House Style first, then alphabetically)."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM edit_presets
            ORDER BY is_house_style DESC, name COLLATE NOCASE ASC, id ASC
            """
        ).fetchall()
        return [_row_to_edit_preset(r) for r in rows]


@router.post("/api/presets", response_model=EditPresetOut)
async def create_preset_endpoint(
    request: Request,
    body: EditPresetCreateRequest,
) -> EditPresetOut:
    """Create (or update on matching slug) a reusable edit preset with optional 1-click House Style flag."""
    db: Database = request.app.state.db

    def _create_preset_tx() -> EditPresetOut:
        clean_name = body.name.strip()
        if not clean_name:
            raise ValueError("Preset name must not be empty")
        base_slug = _PRESET_SLUG_RE.sub("_", clean_name.lower()).strip("_")[:64] or "preset"
        category = (body.category or "custom").strip() or "custom"
        recipe_json = body.recipe.model_dump_json()

        with db.write_tx() as conn:
            if body.is_house_style:
                conn.execute("UPDATE edit_presets SET is_house_style = 0 WHERE is_house_style = 1")

            # Disambiguate slug cleanly if an existing preset has a different name
            slug = base_slug
            for idx in range(2, 100):
                existing = conn.execute(
                    "SELECT id, name FROM edit_presets WHERE slug = ?",
                    (slug,),
                ).fetchone()
                if existing is None or str(existing["name"]).strip().lower() == clean_name.lower():
                    break
                slug = f"{base_slug}_{idx}"

            row = conn.execute(
                """
                INSERT INTO edit_presets (slug, name, category, recipe_json, is_house_style)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(slug) DO UPDATE SET
                    name           = excluded.name,
                    category       = excluded.category,
                    recipe_json    = excluded.recipe_json,
                    is_house_style = excluded.is_house_style,
                    updated_at     = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                RETURNING *
                """,
                (slug, clean_name, category, recipe_json, 1 if body.is_house_style else 0),
            ).fetchone()
            return _row_to_edit_preset(row)

    try:
        return await asyncio.to_thread(_create_preset_tx)
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover


@router.delete("/api/presets/{preset_id}")
async def delete_preset_endpoint(request: Request, preset_id: int) -> dict[str, Any]:
    """Delete a saved edit preset by ID."""
    db: Database = request.app.state.db

    def _delete_tx() -> bool:
        with db.write_tx() as conn:
            cur = conn.execute("DELETE FROM edit_presets WHERE id = ?", (int(preset_id),))
            return cur.rowcount > 0

    deleted = await asyncio.to_thread(_delete_tx)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Preset {preset_id} not found")
    return {"deleted": True, "id": int(preset_id)}


# ============================================================================
# Proposals & Standards-Compliant XMP Sidecar Export
# ============================================================================


@router.post("/api/edits/proposals/{proposal_id}/accept")
async def accept_edit_proposal_endpoint(request: Request, proposal_id: int) -> dict[str, Any]:
    """Accept an AI/preset edit proposal (applying parametric recipe to active stack + shadow XMP)."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    def _accept_tx() -> tuple[dict[str, Any], int | None]:
        with db.write_tx() as conn:
            res = edits_q.update_edit_proposal_status(conn, proposal_id, "accepted")
            rev: int | None = None
            if res["active_stack"] is not None:
                rev = _bump_edit_proxy_and_enqueue(conn, res["proposal"].asset_id)
            return res, rev

    try:
        result, edit_proxy_rev = await asyncio.to_thread(_accept_tx)
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover

    proposal = result["proposal"]
    active_stack = result["active_stack"]

    if active_stack is not None:
        await _refresh_shadow_xmp(db, config, proposal.asset_id)

        def _read_refreshed() -> EditStackOut | None:
            with db.read_conn() as conn:
                return edits_q.get_active_edit_stack(conn, proposal.asset_id)

        refreshed = await asyncio.to_thread(_read_refreshed)
        if refreshed is not None:
            active_stack = refreshed

    payload: dict[str, Any] = {
        "id": proposal.asset_id,
        "asset_id": proposal.asset_id,
        "proposal_id": proposal.id,
    }
    if edit_proxy_rev is not None:
        payload["edit_proxy_rev"] = edit_proxy_rev
    hub.publish("asset_updated", payload)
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
