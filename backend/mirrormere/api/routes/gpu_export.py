"""Batch Export JPEGs to Library (with Deferred RAW AI Denoise) & Remote GPU Accelerator Worker API."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.models import ParametricRecipe, RenderFormat

logger = logging.getLogger(__name__)

router = APIRouter(tags=["gpu_export"])

_MAX_GPU_UPLOAD_BYTES = 512 * 1024 * 1024  # 512 MiB cap for uploaded JPEG/PNG/NPZ artifacts


# ============================================================================
# Pydantic v2 Models
# ============================================================================


class GpuWorkerStatusOut(BaseModel):
    online: bool = False
    worker_id: str | None = None
    hostname: str | None = None
    gpu_name: str | None = None
    vram_mb: int | None = None
    cuda_available: bool = False
    providers: list[str] = Field(default_factory=list)
    models: list[str] = Field(default_factory=list)
    active_job_id: int | None = None
    last_seen_ms: int | None = None
    last_seen_ago_sec: float | None = None


class GpuWorkerHeartbeatRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=120)
    hostname: str = Field(min_length=1, max_length=120)
    gpu_name: str | None = Field(default=None, max_length=200)
    vram_mb: int | None = Field(default=None, ge=0)
    cuda_available: bool = False
    providers: list[str] = Field(default_factory=list, max_length=16)
    models: list[str] = Field(default_factory=list, max_length=64)
    active_job_id: int | None = None


class GpuWorkerClaimRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=120)
    hostname: str = Field(min_length=1, max_length=120)
    gpu_name: str | None = Field(default=None, max_length=200)
    vram_mb: int | None = Field(default=None, ge=0)
    cuda_available: bool = False
    providers: list[str] = Field(default_factory=list, max_length=16)
    models: list[str] = Field(default_factory=list, max_length=64)
    lease_ttl_ms: int = Field(default=300_000, ge=30_000, le=900_000)


class GpuClaimedJobOut(BaseModel):
    job_id: int
    job_type: str
    asset_id: int
    filename: str
    stem: str
    is_raw: bool
    media_type: str
    iso: int | None = None
    camera_make: str | None = None
    camera_model: str | None = None
    lens_model: str | None = None
    focal_length_mm: float | None = None
    aperture: float | None = None
    captured_at: str | None = None
    original_url: str
    payload: dict[str, Any] = Field(default_factory=dict)
    recipe: dict[str, Any] | None = None
    denoise_cached: bool = False


class GpuWorkerClaimResponse(BaseModel):
    job: GpuClaimedJobOut | None = None


class GpuJobFailRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=120)
    error_message: str = Field(default="Remote GPU worker failed", max_length=1000)
    fallback_to_cpu: bool = True


class BatchExportToLibraryRequest(BaseModel):
    asset_ids: list[int] = Field(min_length=1, max_length=2000)
    target_library_id: int = Field(ge=1)
    target_subfolder: str = Field(default="", max_length=500)
    folder_template: str = Field(default="", max_length=300)
    shoot_name: str = Field(default="", max_length=120)
    format: RenderFormat = "jpeg"
    quality: int = Field(default=92, ge=1, le=100)
    max_edge: int | None = Field(default=None, ge=320, le=16000)
    denoise_mode: Literal["off", "recipe", "iso_gated", "always"] = "iso_gated"
    min_denoise_iso: int = Field(default=1600, ge=0, le=1_024_000)
    denoise_model_id: str | None = None
    denoise_amount: float = Field(default=75.0, ge=0.0, le=100.0)
    copy_metadata: bool = True
    compute_preference: Literal["auto", "homelab_cpu"] = "auto"


class BatchExportToLibraryResponse(BaseModel):
    batch_id: str
    target_library_id: int
    queued_count: int
    skipped_count: int
    gpu_worker: GpuWorkerStatusOut


class BatchExportErrorOut(BaseModel):
    asset_id: int | None = None
    filename: str | None = None
    error: str


class BatchExportStatusResponse(BaseModel):
    batch_id: str
    total: int = 0
    queued: int = 0
    running: int = 0
    succeeded: int = 0
    failed: int = 0
    target_library_id: int | None = None
    target_folder: str = ""
    exported_asset_ids: list[int] = Field(default_factory=list)
    active_worker: str | None = None
    providers_used: list[str] = Field(default_factory=list)
    errors: list[BatchExportErrorOut] = Field(default_factory=list)
    gpu_worker: GpuWorkerStatusOut


# ============================================================================
# Helpers
# ============================================================================


def _require_admin(request: Request) -> None:
    principal = getattr(request.state, "principal", None)
    if principal is not None and getattr(principal, "role", "admin") != "admin":
        raise HTTPException(status_code=403, detail="Admin role required")


def _require_writable(request: Request) -> None:
    if getattr(request.app.state, "read_only_mode", False):
        raise HTTPException(status_code=503, detail="Mirrormere is currently in read-only mode.")


async def _stream_request_body_to_temp(
    request: Request, tmp_dir: Path, prefix: str, suffix: str
) -> tuple[Path, int]:
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_str = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=str(tmp_dir))
    tmp_path = Path(tmp_str)

    def _write_chunk(data: bytes) -> None:
        view = memoryview(data)
        written = 0
        while written < len(view):
            written += os.write(tmp_fd, view[written:])

    total = 0
    try:
        try:
            async for chunk in request.stream():
                if not chunk:
                    continue
                total += len(chunk)
                if total > _MAX_GPU_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="Uploaded artifact exceeds 512 MiB limit.")
                await asyncio.to_thread(_write_chunk, chunk)
        finally:
            await asyncio.to_thread(os.close, tmp_fd)
        if total == 0:
            raise HTTPException(status_code=400, detail="Empty upload body.")
        return tmp_path, total
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


# ============================================================================
# Batch Export to Library Routes
# ============================================================================


@router.post("/api/export/batch-to-library", response_model=BatchExportToLibraryResponse)
async def batch_export_to_library_endpoint(
    request: Request,
    body: BatchExportToLibraryRequest,
) -> BatchExportToLibraryResponse:
    """Queue a batch of edited photos/RAWs to export (with optional deferred RAW AI Denoise) into a target library."""
    _require_admin(request)
    _require_writable(request)
    db: Database = request.app.state.db

    def _enqueue() -> BatchExportToLibraryResponse:
        from mirrormere.worker.handlers.sd_importer import resolve_import_destination_folder

        # Validate destination folder template before queuing any jobs
        try:
            resolve_import_destination_folder(
                body.target_subfolder,
                body.folder_template,
                captured_dt=datetime.now(UTC),
                shoot_name=body.shoot_name,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        unique_ids = list(dict.fromkeys(int(aid) for aid in body.asset_ids if int(aid) > 0))
        if not unique_ids:
            raise HTTPException(status_code=400, detail="No valid asset IDs provided.")

        batch_id = f"exp_{uuid.uuid4().hex[:12]}"
        with db.read_conn() as rconn:
            lib = rconn.execute(
                "SELECT id, root_path FROM libraries WHERE id = ?",
                (int(body.target_library_id),),
            ).fetchone()
            if lib is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Target library {body.target_library_id} not found",
                )
            ph = ",".join("?" for _ in unique_ids)
            found_rows = rconn.execute(
                f"SELECT id, media_type FROM assets WHERE status = 'active' AND id IN ({ph})",
                unique_ids,
            ).fetchall()
            gpu_status = jobs_q.get_gpu_worker_status(rconn)

        photo_ids = [int(r["id"]) for r in found_rows if str(r["media_type"]) == "photo"]
        skipped = len(unique_ids) - len(photo_ids)

        queued = 0
        with db.write_tx() as wconn:
            for aid in photo_ids:
                payload = {
                    "batch_id": batch_id,
                    "asset_id": aid,
                    "target_library_id": int(body.target_library_id),
                    "target_subfolder": body.target_subfolder.strip(),
                    "folder_template": body.folder_template.strip(),
                    "shoot_name": body.shoot_name.strip(),
                    "format": body.format,
                    "quality": int(body.quality),
                    "max_edge": body.max_edge,
                    "denoise_mode": body.denoise_mode,
                    "min_denoise_iso": int(body.min_denoise_iso),
                    "denoise_model_id": (body.denoise_model_id or "").strip() or None,
                    "denoise_amount": float(body.denoise_amount),
                    "copy_metadata": bool(body.copy_metadata),
                    "compute_preference": body.compute_preference,
                    "enqueue_downstream": True,
                }
                jobs_q.enqueue_job(
                    wconn,
                    lane="thumbs",
                    job_type="batch_export_asset",
                    dedupe_key=f"batch_export:{batch_id}:{aid}",
                    priority=35,
                    asset_id=aid,
                    payload=payload,
                )
                queued += 1

        return BatchExportToLibraryResponse(
            batch_id=batch_id,
            target_library_id=int(body.target_library_id),
            queued_count=queued,
            skipped_count=skipped,
            gpu_worker=GpuWorkerStatusOut(**gpu_status),
        )

    return await asyncio.to_thread(_enqueue)


@router.get("/api/export/batch/{batch_id}", response_model=BatchExportStatusResponse)
async def get_batch_export_status_endpoint(
    request: Request,
    batch_id: str,
) -> BatchExportStatusResponse:
    """Return real-time progress for a queued `batch_export_to_library` batch."""
    db: Database = request.app.state.db
    clean_id = batch_id.strip()
    if not clean_id or len(clean_id) > 64:
        raise HTTPException(status_code=400, detail="Invalid batch_id")

    def _query() -> BatchExportStatusResponse:
        with db.read_conn() as rconn:
            rows = rconn.execute(
                """
                SELECT j.id, j.asset_id, j.status, j.worker_id, j.payload_json, j.last_error,
                       a.filename
                FROM jobs j
                LEFT JOIN assets a ON a.id = j.asset_id
                WHERE j.job_type = 'batch_export_asset'
                  AND j.dedupe_key LIKE ?
                ORDER BY j.id ASC
                """,
                (f"batch_export:{clean_id}:%",),
            ).fetchall()
            gpu_status = jobs_q.get_gpu_worker_status(rconn)

        if not rows:
            raise HTTPException(status_code=404, detail=f"Export batch {clean_id!r} not found")

        queued = 0
        running = 0
        succeeded = 0
        failed = 0
        target_library_id: int | None = None
        target_folder = ""
        exported_asset_ids: list[int] = []
        active_worker: str | None = None
        providers_seen: list[str] = []
        errors: list[BatchExportErrorOut] = []

        for r in rows:
            st = str(r["status"])
            payload: dict[str, Any] = {}
            with contextlib.suppress(json.JSONDecodeError):
                parsed = json.loads(str(r["payload_json"] or "{}"))
                if isinstance(parsed, dict):
                    payload = parsed

            if target_library_id is None and payload.get("target_library_id"):
                target_library_id = int(payload["target_library_id"])

            if st == "queued":
                queued += 1
            elif st in ("leased", "running"):
                running += 1
                if r["worker_id"]:
                    active_worker = str(r["worker_id"])
            elif st == "succeeded":
                succeeded += 1
                res = payload.get("result")
                if isinstance(res, dict):
                    if res.get("exported_asset_id"):
                        exported_asset_ids.append(int(res["exported_asset_id"]))
                    if not target_folder and res.get("target_folder"):
                        target_folder = str(res["target_folder"])
                    prov = str(res.get("provider") or "")
                    if prov and prov not in providers_seen:
                        providers_seen.append(prov)
            else:
                failed += 1
                errors.append(
                    BatchExportErrorOut(
                        asset_id=int(r["asset_id"]) if r["asset_id"] is not None else None,
                        filename=str(r["filename"]) if r["filename"] else None,
                        error=str(r["last_error"] or f"Job status: {st}"),
                    )
                )

        return BatchExportStatusResponse(
            batch_id=clean_id,
            total=len(rows),
            queued=queued,
            running=running,
            succeeded=succeeded,
            failed=failed,
            target_library_id=target_library_id,
            target_folder=target_folder,
            exported_asset_ids=exported_asset_ids,
            active_worker=active_worker,
            providers_used=providers_seen,
            errors=errors[:25],
            gpu_worker=GpuWorkerStatusOut(**gpu_status),
        )

    return await asyncio.to_thread(_query)


# ============================================================================
# Remote GPU Worker Accelerator Routes (e.g. ProArt RTX 4070 over Tailscale)
# ============================================================================


@router.get("/api/gpu-worker/status", response_model=GpuWorkerStatusOut)
async def get_gpu_worker_status_endpoint(request: Request) -> GpuWorkerStatusOut:
    """Return live availability and GPU metadata for any connected external GPU worker."""
    db: Database = request.app.state.db

    def _run() -> dict[str, Any]:
        with db.read_conn() as rconn:
            return jobs_q.get_gpu_worker_status(rconn)

    data = await asyncio.to_thread(_run)
    return GpuWorkerStatusOut(**data)


@router.post("/api/gpu-worker/heartbeat", response_model=GpuWorkerStatusOut)
async def gpu_worker_heartbeat_endpoint(
    request: Request,
    body: GpuWorkerHeartbeatRequest,
) -> GpuWorkerStatusOut:
    """Record a remote GPU worker heartbeat so Homelab yields heavy RAW denoise/export jobs to it."""
    _require_admin(request)
    _require_writable(request)
    db: Database = request.app.state.db

    def _run() -> dict[str, Any]:
        with db.write_tx() as wconn:
            return jobs_q.record_gpu_worker_heartbeat(
                wconn,
                worker_id=body.worker_id,
                hostname=body.hostname,
                gpu_name=body.gpu_name,
                vram_mb=body.vram_mb,
                cuda_available=body.cuda_available,
                providers=body.providers,
                models=body.models,
                active_job_id=body.active_job_id,
            )

    data = await asyncio.to_thread(_run)
    return GpuWorkerStatusOut(**data)


@router.post("/api/gpu-worker/claim", response_model=GpuWorkerClaimResponse)
async def gpu_worker_claim_endpoint(
    request: Request,
    body: GpuWorkerClaimRequest,
) -> GpuWorkerClaimResponse:
    """Atomically lease the next queued `batch_export_asset` or `raw_ai_denoise` job for remote GPU execution."""
    _require_admin(request)
    _require_writable(request)
    db: Database = request.app.state.db

    def _run() -> GpuClaimedJobOut | None:
        with db.write_tx() as wconn:
            job = jobs_q.claim_gpu_job(
                wconn,
                worker_id=body.worker_id,
                lease_ttl_ms=body.lease_ttl_ms,
            )
            # When a multi-slot pipelined GPU worker polls empty while sibling slots are still
            # rendering, keep reporting any active leased/running job owned by this worker.
            active_id: int | None = int(job["id"]) if job is not None else None
            if active_id is None:
                still_active = wconn.execute(
                    """
                    SELECT id FROM jobs
                    WHERE worker_id = ?
                      AND status IN ('leased', 'running')
                    ORDER BY id ASC
                    LIMIT 1
                    """,
                    (body.worker_id,),
                ).fetchone()
                if still_active is not None:
                    active_id = int(still_active["id"])
            jobs_q.record_gpu_worker_heartbeat(
                wconn,
                worker_id=body.worker_id,
                hostname=body.hostname,
                gpu_name=body.gpu_name,
                vram_mb=body.vram_mb,
                cuda_available=body.cuda_available,
                providers=body.providers,
                models=body.models,
                active_job_id=active_id,
            )
        if job is None:
            return None

        payload: dict[str, Any] = {}
        with contextlib.suppress(json.JSONDecodeError):
            parsed = json.loads(str(job.get("payload_json") or "{}"))
            if isinstance(parsed, dict):
                payload = parsed
        aid = int(job["asset_id"]) if job.get("asset_id") is not None else int(payload["asset_id"])

        with db.read_conn() as rconn:
            row = rconn.execute(
                """
                SELECT a.id, a.filename, a.stem, a.is_raw, a.media_type, a.captured_at_utc, m.iso,
                       m.camera_make, m.camera_model, m.lens_model, m.focal_length_mm, m.aperture_fnumber
                FROM assets a
                LEFT JOIN asset_metadata m ON m.asset_id = a.id
                WHERE a.id = ?
                """,
                (aid,),
            ).fetchone()
            if row is None:
                with db.write_tx() as wconn:
                    jobs_q.fail_job(
                        wconn,
                        job_id=int(job["id"]),
                        error_code="ASSET_NOT_FOUND",
                        error_message=f"Asset {aid} no longer exists",
                    )
                return None
            stack = edits_q.get_active_edit_stack(rconn, aid)
            den_row = rconn.execute(
                "SELECT 1 FROM ai_denoise_cache WHERE asset_id = ? LIMIT 1",
                (aid,),
            ).fetchone()

        return GpuClaimedJobOut(
            job_id=int(job["id"]),
            job_type=str(job["job_type"]),
            asset_id=aid,
            filename=str(row["filename"]),
            stem=str(row["stem"] or Path(str(row["filename"])).stem),
            is_raw=bool(row["is_raw"]),
            media_type=str(row["media_type"] or "photo"),
            iso=int(row["iso"]) if row["iso"] is not None else None,
            camera_make=str(row["camera_make"]) if row["camera_make"] else None,
            camera_model=str(row["camera_model"]) if row["camera_model"] else None,
            lens_model=str(row["lens_model"]) if row["lens_model"] else None,
            focal_length_mm=float(row["focal_length_mm"]) if row["focal_length_mm"] is not None else None,
            aperture=float(row["aperture_fnumber"]) if row["aperture_fnumber"] is not None else None,
            captured_at=str(row["captured_at_utc"]) if row["captured_at_utc"] else None,
            original_url=f"/media/original/{aid}",
            payload=payload,
            recipe=stack.recipe.model_dump() if stack is not None else None,
            denoise_cached=den_row is not None,
        )

    claimed = await asyncio.to_thread(_run)
    return GpuWorkerClaimResponse(job=claimed)


@router.post("/api/gpu-worker/jobs/{job_id}/heartbeat")
async def gpu_worker_job_heartbeat_endpoint(
    request: Request,
    job_id: int,
    worker_id: str = Query(..., min_length=1, max_length=120),
    lease_ttl_ms: int = Query(300_000, ge=30_000, le=900_000),
) -> dict[str, Any]:
    """Extend an active remote GPU worker job lease while rendering a large RAW."""
    _require_admin(request)
    _require_writable(request)
    db: Database = request.app.state.db

    def _run() -> bool:
        now = jobs_q.current_time_ms()
        with db.write_tx() as wconn:
            cur = wconn.execute(
                """
                UPDATE jobs
                SET heartbeat_at = ?,
                    lease_expires_at = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ? AND worker_id = ? AND status IN ('leased', 'running')
                """,
                (now, now + lease_ttl_ms, int(job_id), worker_id),
            )
            return cur.rowcount > 0

    renewed = await asyncio.to_thread(_run)
    if not renewed:
        raise HTTPException(status_code=409, detail="Job lease no longer owned by this worker.")
    return {"ok": True, "job_id": job_id}


@router.post("/api/gpu-worker/jobs/{job_id}/upload-export")
async def gpu_worker_upload_export_endpoint(
    request: Request,
    job_id: int,
    worker_id: str = Query(..., min_length=1, max_length=120),
    provider: str = Query("remote_gpu", max_length=80),
    denoised: bool = Query(False),
) -> dict[str, Any]:
    """Accept a GPU-rendered JPEG/WebP/PNG from ProArt, save into target library, and complete the job."""
    _require_admin(request)
    _require_writable(request)
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config

    tmp_path, _sz = await _stream_request_body_to_temp(
        request,
        config.cache_dir / "gpu_uploads",
        prefix=f"gpu_exp_{job_id}_",
        suffix=".bin",
    )
    try:
        rendered_bytes = await asyncio.to_thread(tmp_path.read_bytes)

        def _commit() -> dict[str, Any]:
            from mirrormere.worker.handlers.edit_renderer import finalize_exported_file_into_library

            with db.read_conn() as rconn:
                job_row = rconn.execute(
                    "SELECT id, asset_id, status, worker_id, payload_json FROM jobs WHERE id = ?",
                    (int(job_id),),
                ).fetchone()
            if job_row is None:
                raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
            if str(job_row["status"]) not in ("leased", "running"):
                raise HTTPException(status_code=409, detail=f"Job {job_id} is not active")

            payload = json.loads(str(job_row["payload_json"] or "{}"))
            aid = int(job_row["asset_id"] or payload["asset_id"])
            fmt_raw = str(payload.get("format") or "jpeg").lower()
            fmt: RenderFormat = fmt_raw if fmt_raw in ("jpeg", "png", "webp") else "jpeg"  # type: ignore[assignment]

            exp_res = finalize_exported_file_into_library(
                db,
                config,
                source_asset_id=aid,
                rendered_bytes=rendered_bytes,
                target_library_id=int(payload["target_library_id"]),
                target_subfolder=str(payload.get("target_subfolder") or ""),
                folder_template=str(payload.get("folder_template") or ""),
                shoot_name=str(payload.get("shoot_name") or ""),
                fmt=fmt,
                copy_metadata=bool(payload.get("copy_metadata", True)),
                enqueue_downstream=bool(payload.get("enqueue_downstream", True)),
            )
            exp_res["denoised"] = bool(denoised)
            exp_res["provider"] = provider

            with db.write_tx() as wconn:
                updated_payload = {**payload, "result": exp_res}
                wconn.execute(
                    "UPDATE jobs SET payload_json = ? WHERE id = ?",
                    (json.dumps(updated_payload, separators=(",", ":"), ensure_ascii=False), int(job_id)),
                )
                jobs_q.complete_job(wconn, job_id=int(job_id))
                jobs_q.record_journal_event(
                    wconn,
                    "export_progress",
                    {
                        "batch_id": payload.get("batch_id"),
                        "asset_id": aid,
                        "exported_asset_id": exp_res["exported_asset_id"],
                        "target_library_id": exp_res["target_library_id"],
                        "target_folder": exp_res["target_folder"],
                        "status": "succeeded",
                        "provider": provider,
                    },
                )
                jobs_q.record_journal_event(
                    wconn,
                    "asset_updated",
                    {
                        "asset_id": exp_res["exported_asset_id"],
                        "action": "batch_export_asset",
                    },
                )
            return exp_res

        return await asyncio.to_thread(_commit)
    finally:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)


@router.post("/api/gpu-worker/jobs/{job_id}/upload-denoise")
async def gpu_worker_upload_denoise_endpoint(
    request: Request,
    job_id: int,
    worker_id: str = Query(..., min_length=1, max_length=120),
    model_id: str = Query(..., min_length=1, max_length=120),
    width: int = Query(..., ge=1),
    height: int = Query(..., ge=1),
    gain_scale: float = Query(1.0),
    provider: str = Query("cuda", max_length=80),
    elapsed_ms: int = Query(0, ge=0),
    model_sha256: str = Query("", max_length=128),
) -> dict[str, Any]:
    """Accept a GPU-denoised float16 `.npz` linear cache from ProArt and complete a `raw_ai_denoise` job."""
    _require_admin(request)
    _require_writable(request)
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config

    tmp_path, _sz = await _stream_request_body_to_temp(
        request,
        config.cache_dir / "gpu_uploads",
        prefix=f"gpu_den_{job_id}_",
        suffix=".npz",
    )
    try:

        def _commit() -> dict[str, Any]:
            from mirrormere.imaging.raw_denoise import denoise_cache_rel_path

            with db.read_conn() as rconn:
                job_row = rconn.execute(
                    "SELECT id, asset_id, status, payload_json FROM jobs WHERE id = ?",
                    (int(job_id),),
                ).fetchone()
            if job_row is None:
                raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
            if str(job_row["status"]) not in ("leased", "running"):
                raise HTTPException(status_code=409, detail=f"Job {job_id} is not active")

            payload = json.loads(str(job_row["payload_json"] or "{}"))
            aid = int(job_row["asset_id"] or payload["asset_id"])
            rel_path = denoise_cache_rel_path(aid, model_id)
            dest_path = (config.cache_dir / "ai_denoise" / rel_path).resolve()
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tmp_path, dest_path)

            apply_to_stack = bool(payload.get("apply_to_stack", False))
            amount = payload.get("amount")

            with db.write_tx() as wconn:
                wconn.execute(
                    """
                    INSERT INTO ai_denoise_cache (
                        asset_id, model_id, model_sha256, rel_path,
                        width, height, format, gain_scale, provider, elapsed_ms
                    )
                    VALUES (?, ?, ?, ?, ?, ?, 'f16_rgb', ?, ?, ?)
                    ON CONFLICT(asset_id, model_id) DO UPDATE SET
                        model_sha256 = excluded.model_sha256,
                        rel_path     = excluded.rel_path,
                        width        = excluded.width,
                        height       = excluded.height,
                        gain_scale   = excluded.gain_scale,
                        provider     = excluded.provider,
                        elapsed_ms   = excluded.elapsed_ms,
                        created_at   = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    """,
                    (
                        aid,
                        model_id,
                        model_sha256,
                        rel_path,
                        int(width),
                        int(height),
                        float(gain_scale),
                        provider,
                        int(elapsed_ms),
                    ),
                )
                if apply_to_stack:
                    cur_stack = edits_q.get_active_edit_stack(wconn, aid)
                    base_rec = cur_stack.recipe if cur_stack is not None else ParametricRecipe()
                    eff_amt = (
                        float(amount)
                        if amount is not None
                        else (float(base_rec.denoise_ai_amount) if base_rec.denoise_ai_amount > 0 else 50.0)
                    )
                    updated_rec = base_rec.model_copy(
                        update={"denoise_ai_model": model_id, "denoise_ai_amount": eff_amt}
                    )
                    edits_q.save_edit_stack(
                        wconn,
                        aid,
                        updated_rec,
                        source="local_auto",
                        note=f"AI Denoise ({model_id} · {provider})",
                    )
                jobs_q.complete_job(wconn, job_id=int(job_id))
                jobs_q.record_journal_event(
                    wconn,
                    "denoise_progress",
                    {
                        "asset_id": aid,
                        "status": "succeeded",
                        "model_id": model_id,
                        "provider": provider,
                        "elapsed_ms": int(elapsed_ms),
                    },
                )
                jobs_q.record_journal_event(
                    wconn,
                    "asset_updated",
                    {"asset_id": aid, "action": "raw_ai_denoise"},
                )
            return {"ok": True, "asset_id": aid, "rel_path": rel_path, "provider": provider}

        return await asyncio.to_thread(_commit)
    finally:
        with contextlib.suppress(OSError):
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)


@router.post("/api/gpu-worker/jobs/{job_id}/fail")
async def gpu_worker_fail_job_endpoint(
    request: Request,
    job_id: int,
    body: GpuJobFailRequest,
) -> dict[str, Any]:
    """Report a remote GPU failure and optionally release the job for Homelab CPU fallback."""
    _require_admin(request)
    _require_writable(request)
    db: Database = request.app.state.db

    def _run() -> dict[str, Any]:
        with db.write_tx() as wconn:
            row = wconn.execute(
                "SELECT id, payload_json FROM jobs WHERE id = ? AND status IN ('leased', 'running')",
                (int(job_id),),
            ).fetchone()
            if row is None:
                return {"ok": False, "detail": "Job not active"}
            if body.fallback_to_cpu:
                payload = json.loads(str(row["payload_json"] or "{}"))
                payload["compute_preference"] = "homelab_cpu"
                wconn.execute(
                    """
                    UPDATE jobs
                    SET status = 'queued',
                        worker_id = NULL,
                        leased_at = NULL,
                        lease_expires_at = NULL,
                        payload_json = ?,
                        last_error = ?,
                        run_after = 0,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (
                        json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
                        f"GPU fallback to CPU: {body.error_message[:300]}",
                        int(job_id),
                    ),
                )
                return {"ok": True, "fallback_to_cpu": True}
            res = jobs_q.fail_job(
                wconn,
                job_id=int(job_id),
                error_code="REMOTE_GPU_ERROR",
                error_message=body.error_message[:800],
            )
            return {"ok": True, "fail_result": res}

    return await asyncio.to_thread(_run)
