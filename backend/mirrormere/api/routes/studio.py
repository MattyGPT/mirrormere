"""Phase 1 Studio routes: Local Model Manager, SD Card Shoot Importer & Point-Select Masking.

Self-contained Pydantic v2 DTOs (keeps `models.py` conflict-free). Coordinator registers
`studio.router` in `api/app.py` (IMPORTANT: before `creative_ask.router` so
`/api/assets/{asset_id}/masks/point-select` matches before `/api/assets/{asset_id}/masks/{mask_type}`).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import tempfile
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from mirrormere import models_manager as mm
from mirrormere.api.events import EventHub
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import AssetMaskOut, MaskType
from mirrormere.worker.handlers.masking import generate_point_mask
from mirrormere.worker.handlers.sd_importer import (
    SdImportRequest,
    check_local_duplicates,
    execute_card_import,
    finalize_imported_assets,
    import_uploaded_card_file,
    list_removable_volumes,
    scan_import_source,
)

router = APIRouter(tags=["studio"])


# ============================================================================
# Local Pydantic v2 Request / Response Models
# ============================================================================


class LocalModelOut(BaseModel):
    id: str
    name: str
    category: str
    filename: str
    download_url: str = ""
    sha256: str | None = None
    size_bytes: int = 0
    license_name: str = ""
    commercial_ok: bool = True
    description: str = ""
    manifest_spec: dict[str, Any] | None = None
    installed: bool = False
    installed_path: str | None = None
    installed_size_bytes: int | None = None
    installed_sha256: str | None = None
    verified: bool | None = None
    manifest_path: str | None = None
    is_custom: bool = False


class ModelsListResponse(BaseModel):
    offline_mode: bool = False
    models: list[LocalModelOut] = Field(default_factory=list)


class ModelRemoveResponse(BaseModel):
    id: str
    category: str
    removed: bool
    freed_bytes: int = 0


class ModelVerifyItemOut(BaseModel):
    id: str
    category: str
    path: str
    expected_sha256: str | None = None
    actual_sha256: str | None = None
    valid: bool
    status: str


class ModelsVerifyResponse(BaseModel):
    ok: bool
    checked_count: int = 0
    valid_count: int = 0
    corrupt_count: int = 0
    results: list[ModelVerifyItemOut] = Field(default_factory=list)


class RemovableVolumeOut(BaseModel):
    path: str
    label: str
    has_dcim: bool = False
    dcim_path: str | None = None
    camera_folders: list[str] = Field(default_factory=list)
    media_count_estimate: int = 0
    total_bytes: int = 0
    used_bytes: int = 0
    free_bytes: int = 0
    is_removable: bool = True


class VolumesListResponse(BaseModel):
    volumes: list[RemovableVolumeOut] = Field(default_factory=list)


class SdImportScanRequest(BaseModel):
    source_dir: str = Field(min_length=1, max_length=2000)
    include_videos: bool = True


class SdScannedFileOut(BaseModel):
    rel_path: str
    filename: str
    stem: str
    ext: str
    media_type: str
    is_raw: bool = False
    file_size: int
    mtime_ns: int
    quick_hash_64: int
    captured_at_utc: str
    shoot_date: str
    camera_make: str | None = None
    camera_model: str | None = None
    iso: int | None = None
    already_imported: bool = False
    existing_asset_id: int | None = None
    existing_rel_path: str | None = None
    pair_rel_path: str | None = None


class SdDateGroupOut(BaseModel):
    date: str
    file_count: int
    new_count: int
    duplicate_count: int
    total_bytes: int
    files: list[SdScannedFileOut] = Field(default_factory=list)


class SdRawJpegPairOut(BaseModel):
    raw_rel_path: str
    jpeg_rel_path: str
    stem: str


class SdImportScanResponse(BaseModel):
    source_dir: str
    total_files: int = 0
    new_files: int = 0
    duplicate_files: int = 0
    raw_count: int = 0
    jpeg_count: int = 0
    video_count: int = 0
    raw_jpeg_pair_count: int = 0
    total_bytes: int = 0
    new_bytes: int = 0
    date_groups: list[SdDateGroupOut] = Field(default_factory=list)
    raw_jpeg_pairs: list[SdRawJpegPairOut] = Field(default_factory=list)
    files: list[SdScannedFileOut] = Field(default_factory=list)


class SdImportExecuteRequest(BaseModel):
    source_dir: str = Field(min_length=1, max_length=2000)
    target_library_id: int = Field(ge=1)
    selected_rel_paths: list[str] | None = None
    skip_duplicates: bool = True
    target_subfolder: str = Field(default="", max_length=500)
    folder_template: str = Field(default="{YYYY}/{MM}/{YYYY}-{MM}-{DD}", max_length=300)
    shoot_name: str = Field(default="", max_length=120)
    normalize_filenames: bool = False
    include_videos: bool = True
    preset_id: int | None = None
    preset_slug: str | None = None
    apply_house_style: bool = False
    auto_enhance: bool = False
    auto_lens_optics: bool = False
    auto_horizon: bool = False
    enqueue_ai_denoise: bool = False
    min_denoise_iso: int = Field(default=1600, ge=0, le=1_024_000)
    denoise_model_id: str | None = None
    enqueue_downstream: bool = True


class LocalDupCandidateIn(BaseModel):
    rel_path: str = Field(min_length=1, max_length=1000)
    filename: str = Field(min_length=1, max_length=500)
    file_size: int = Field(ge=0)


class LocalDupCheckRequest(BaseModel):
    items: list[LocalDupCandidateIn] = Field(default_factory=list, max_length=5000)


class LocalDupCheckResponse(BaseModel):
    duplicates: dict[str, dict[str, Any]] = Field(default_factory=dict)


class LocalUploadFileResponse(BaseModel):
    status: Literal["imported", "skipped_duplicate"]
    asset_id: int | None = None
    existing_rel_path: str | None = None
    target_rel_path: str
    target_folder: str = ""
    byte_size: int = 0
    is_raw: bool = False
    iso: int | None = None
    media_type: str = "photo"


class LocalImportFinalizeRequest(BaseModel):
    asset_ids: list[int] = Field(default_factory=list, max_length=5000)
    preset_id: int | None = None
    preset_slug: str | None = None
    apply_house_style: bool = False
    auto_enhance: bool = False
    auto_lens_optics: bool = False
    auto_horizon: bool = False
    enqueue_ai_denoise: bool = False
    min_denoise_iso: int = Field(default=1600, ge=0, le=1_024_000)
    denoise_model_id: str | None = None


class LocalImportFinalizeResponse(BaseModel):
    preset_applied_count: int = 0
    auto_enhanced_count: int = 0
    optics_applied_count: int = 0
    horizon_adjusted_count: int = 0
    denoise_queued_count: int = 0
    processed_count: int = 0


class SdImportExecuteResponse(BaseModel):
    import_id: str
    source_dir: str
    target_library_id: int
    imported_count: int = 0
    skipped_duplicate_count: int = 0
    failed_count: int = 0
    preset_applied_count: int = 0
    auto_enhanced_count: int = 0
    optics_applied_count: int = 0
    horizon_adjusted_count: int = 0
    denoise_queued_count: int = 0
    bytes_copied: int = 0
    imported_asset_ids: list[int] = Field(default_factory=list)
    items: list[dict[str, Any]] = Field(default_factory=list)
    errors: list[dict[str, str]] = Field(default_factory=list)


class PointClickIn(BaseModel):
    x: float = Field(ge=0.0, le=1.0)
    y: float = Field(ge=0.0, le=1.0)
    label: Literal[0, 1] = 1


class PointSelectMaskRequest(BaseModel):
    points: list[PointClickIn] = Field(min_length=1, max_length=64)
    mask_type: MaskType = "subject"


# ============================================================================
# Helpers
# ============================================================================


def _require_admin(request: Request) -> None:
    """Block non-admin principals from host model management & SD card import mutations."""
    principal = getattr(request.state, "principal", None)
    if principal is not None and getattr(principal, "role", "admin") != "admin":
        raise HTTPException(status_code=403, detail="Admin role required")


def _raise_for_value_error(exc: ValueError) -> None:
    msg = str(exc)
    if "not found" in msg.lower():
        raise HTTPException(status_code=404, detail=msg) from exc
    raise HTTPException(status_code=400, detail=msg) from exc


# ============================================================================
# Local AI Model Manager Routes
# ============================================================================


@router.get("/api/models", response_model=ModelsListResponse)
async def list_models_endpoint(
    request: Request,
    category: str | None = Query(default=None),
) -> ModelsListResponse:
    """List optional downloadable local AI models and their verified installation status."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config

    def _run() -> tuple[bool, list[dict[str, Any]]]:
        with db.read_conn() as conn:
            offline = settings_q.is_offline_mode(conn)
        items = mm.list_models(config.data_dir, category=category)
        return offline, items

    try:
        offline, items = await asyncio.to_thread(_run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return ModelsListResponse(
        offline_mode=offline,
        models=[LocalModelOut(**it) for it in items],
    )


@router.post("/api/models/verify", response_model=ModelsVerifyResponse)
async def verify_models_endpoint(request: Request) -> ModelsVerifyResponse:
    """Re-hash every installed local AI model on disk and verify SHA-256 integrity."""
    _require_admin(request)
    config: BootstrapConfig = request.app.state.config
    report = await asyncio.to_thread(mm.verify_models, config.data_dir)
    return ModelsVerifyResponse(**report)


@router.post("/api/models/{model_id}/install", response_model=LocalModelOut)
async def install_model_endpoint(request: Request, model_id: str) -> LocalModelOut:
    """Download, SHA-256 verify, and atomically install a catalog model (respects Global Offline Mode)."""
    _require_admin(request)
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    http_client: httpx.Client | None = getattr(request.app.state, "model_http_client", None)

    def _run() -> dict[str, Any]:
        with db.read_conn() as conn:
            offline = settings_q.is_offline_mode(conn)
        return mm.install_model(
            config.data_dir,
            model_id,
            offline_mode=offline,
            http_client=http_client,
        )

    try:
        installed = await asyncio.to_thread(_run)
    except mm.OfflineModeError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except mm.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except mm.ChecksumMismatchError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Model download failed: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return LocalModelOut(**installed)


@router.delete("/api/models/{model_id}", response_model=ModelRemoveResponse)
async def remove_model_endpoint(request: Request, model_id: str) -> ModelRemoveResponse:
    """Remove an installed catalog or custom local AI model from DATA_DIR/models/."""
    _require_admin(request)
    config: BootstrapConfig = request.app.state.config
    try:
        result = await asyncio.to_thread(mm.remove_model, config.data_dir, model_id)
    except mm.ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ModelRemoveResponse(**result)


# ============================================================================
# SD Card / Camera Shoot Importer Routes
# ============================================================================


@router.get("/api/import/volumes", response_model=VolumesListResponse)
async def list_import_volumes_endpoint(request: Request) -> VolumesListResponse:
    """Auto-detect mounted SD cards and camera DCIM volumes."""
    _require_admin(request)
    extra_roots = getattr(request.app.state, "sd_volume_roots", None)
    vols = await asyncio.to_thread(list_removable_volumes, extra_roots=extra_roots)
    return VolumesListResponse(volumes=[RemovableVolumeOut(**v) for v in vols])


@router.post("/api/import/scan", response_model=SdImportScanResponse)
async def scan_import_source_endpoint(
    request: Request,
    body: SdImportScanRequest,
) -> SdImportScanResponse:
    """Scan an SD card or shoot folder strictly read-only with pre-copy duplicate detection."""
    _require_admin(request)
    db: Database = request.app.state.db
    try:
        result = await asyncio.to_thread(
            scan_import_source,
            db,
            body.source_dir,
            include_videos=body.include_videos,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return SdImportScanResponse(**result)


@router.post("/api/import/execute", response_model=SdImportExecuteResponse)
async def execute_card_import_endpoint(
    request: Request,
    body: SdImportExecuteRequest,
) -> SdImportExecuteResponse:
    """Safely copy non-duplicate camera files, ingest, and optionally apply presets / horizon / AI denoise."""
    _require_admin(request)
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub | None = getattr(request.app.state, "event_hub", None)

    req = SdImportRequest(
        source_dir=body.source_dir,
        target_library_id=body.target_library_id,
        selected_rel_paths=body.selected_rel_paths,
        skip_duplicates=body.skip_duplicates,
        target_subfolder=body.target_subfolder,
        folder_template=body.folder_template,
        shoot_name=body.shoot_name,
        normalize_filenames=body.normalize_filenames,
        include_videos=body.include_videos,
        preset_id=body.preset_id,
        preset_slug=body.preset_slug,
        apply_house_style=body.apply_house_style,
        auto_enhance=body.auto_enhance,
        auto_lens_optics=body.auto_lens_optics,
        auto_horizon=body.auto_horizon,
        enqueue_ai_denoise=body.enqueue_ai_denoise,
        min_denoise_iso=body.min_denoise_iso,
        denoise_model_id=body.denoise_model_id,
        enqueue_downstream=body.enqueue_downstream,
    )

    try:
        result = await asyncio.to_thread(execute_card_import, db, config, req, event_hub=hub)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover

    return SdImportExecuteResponse(**result)


@router.post("/api/import/check-local-duplicates", response_model=LocalDupCheckResponse)
async def check_local_import_duplicates_endpoint(
    request: Request,
    body: LocalDupCheckRequest,
) -> LocalDupCheckResponse:
    """Fast pre-upload duplicate check for browser-selected local SD card / camera folders."""
    _require_admin(request)
    db: Database = request.app.state.db
    raw_items = [it.model_dump() for it in body.items]
    dups = await asyncio.to_thread(check_local_duplicates, db, raw_items)
    return LocalDupCheckResponse(duplicates=dups)


_MAX_LOCAL_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB cap per uploaded camera file


@router.post("/api/import/upload-file", response_model=LocalUploadFileResponse)
async def upload_local_import_file_endpoint(
    request: Request,
    filename: str = Query(..., min_length=1, max_length=500),
    target_library_id: int = Query(..., ge=1),
    target_subfolder: str = Query("", max_length=500),
    folder_template: str = Query("{YYYY}/{YYYY}-{MM}-{DD} {Shoot}", max_length=300),
    shoot_name: str = Query("", max_length=120),
    normalize_filenames: bool = Query(False),
    last_modified_ms: int | None = Query(None),
    skip_duplicates: bool = Query(True),
    enqueue_downstream: bool = Query(True),
) -> LocalUploadFileResponse:
    """Stream-upload a single browser-selected SD card / local folder file into the target library."""
    _require_admin(request)
    if getattr(request.app.state, "read_only_mode", False):
        raise HTTPException(status_code=503, detail="Mirrormere is currently in read-only mode.")

    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    orig_name = filename.strip() or "upload.bin"

    tmp_dir = config.cache_dir / "import_uploads"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(orig_name).suffix[:16]
    tmp_fd, tmp_str = tempfile.mkstemp(prefix="sd_up_", suffix=suffix, dir=str(tmp_dir))
    tmp_path = Path(tmp_str)

    def _write_chunk(data: bytes) -> None:
        view = memoryview(data)
        written = 0
        while written < len(view):
            written += os.write(tmp_fd, view[written:])

    total_bytes = 0
    try:
        try:
            async for chunk in request.stream():
                if not chunk:
                    continue
                total_bytes += len(chunk)
                if total_bytes > _MAX_LOCAL_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="Uploaded file exceeds 2 GiB per-file limit.",
                    )
                await asyncio.to_thread(_write_chunk, chunk)
        finally:
            await asyncio.to_thread(os.close, tmp_fd)

        if total_bytes == 0:
            raise HTTPException(status_code=400, detail="Uploaded file body is empty.")

        result = await asyncio.to_thread(
            import_uploaded_card_file,
            db,
            config,
            tmp_upload_path=tmp_path,
            original_filename=orig_name,
            target_library_id=target_library_id,
            target_subfolder=target_subfolder,
            folder_template=folder_template,
            shoot_name=shoot_name,
            normalize_filenames=normalize_filenames,
            last_modified_ms=last_modified_ms,
            skip_duplicates=skip_duplicates,
            enqueue_downstream=enqueue_downstream,
        )
    except HTTPException:
        raise
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover
    finally:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)

    return LocalUploadFileResponse(**result)


@router.post("/api/import/finalize-local", response_model=LocalImportFinalizeResponse)
async def finalize_local_import_endpoint(
    request: Request,
    body: LocalImportFinalizeRequest,
) -> LocalImportFinalizeResponse:
    """Apply House Style/Preset, Auto-Horizon, and RAW AI Denoise to browser-uploaded shoot assets."""
    _require_admin(request)
    if getattr(request.app.state, "read_only_mode", False):
        raise HTTPException(status_code=503, detail="Mirrormere is currently in read-only mode.")

    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub | None = getattr(request.app.state, "event_hub", None)
    try:
        result = await asyncio.to_thread(
            finalize_imported_assets,
            db,
            config,
            asset_ids=body.asset_ids,
            preset_id=body.preset_id,
            preset_slug=body.preset_slug,
            apply_house_style=body.apply_house_style,
            auto_enhance=body.auto_enhance,
            auto_lens_optics=body.auto_lens_optics,
            auto_horizon=body.auto_horizon,
            enqueue_ai_denoise=body.enqueue_ai_denoise,
            min_denoise_iso=body.min_denoise_iso,
            denoise_model_id=body.denoise_model_id,
            event_hub=hub,
        )
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover
    return LocalImportFinalizeResponse(**result)


# ============================================================================
# Interactive Click-to-Select Local Mask Route
# ============================================================================


@router.post("/api/assets/{asset_id}/masks/point-select", response_model=AssetMaskOut)
async def point_select_asset_mask_endpoint(
    request: Request,
    asset_id: int,
    body: PointSelectMaskRequest,
) -> AssetMaskOut:
    """Generate an interactive click-to-segment local mask (MobileSAM ONNX or GrabCut+Guided Filter)."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    def _check_exists() -> bool:
        with db.read_conn() as conn:
            return conn.execute("SELECT 1 FROM assets WHERE id = ?", (asset_id,)).fetchone() is not None

    if not await asyncio.to_thread(_check_exists):
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")

    pts = [(p.x, p.y, int(p.label)) for p in body.points]
    point_mask_engine = getattr(request.app.state, "point_mask_engine", None)
    try:
        result = await asyncio.to_thread(
            generate_point_mask,
            db,
            config,
            asset_id,
            pts,
            mask_type=body.mask_type,
            mask_engine=point_mask_engine,
        )
    except (LookupError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover

    hub.publish(
        "asset_updated",
        {
            "id": asset_id,
            "asset_id": asset_id,
            "mask_type": result.mask_type,
            "mask_url": result.mask_url,
            "point_select": True,
        },
    )
    return result
