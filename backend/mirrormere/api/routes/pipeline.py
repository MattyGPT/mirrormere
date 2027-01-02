"""Pipeline status, lane pause/resume controls, and manual VLM re-tag triggers."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request

from mirrormere.api.events import (
    EventHub,
    get_latest_journal_seq,
    read_journal_events_since,
)
from mirrormere.api.routes.settings import probe_llama_models
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import DeadLetterListResponse, LlamaStatusOut, PipelineStatus
from mirrormere.ops.backup import get_system_health

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/pipeline", tags=["pipeline"])

_LLAMA_STATUS_CACHE_TTL_SEC = 2.0
_FACE_CLUSTER_REVISION_KEY = "face_cluster_revision"


async def _run_write_tx[T](db: Database, fn: Callable[[sqlite3.Connection], T]) -> T:
    """Execute a SQLite write_tx() mutation off the asyncio event loop."""

    def _exec() -> T:
        with db.write_tx() as conn:
            return fn(conn)

    return await asyncio.to_thread(_exec)


def _read_db_pipeline_snapshot(
    db: Database,
    config: BootstrapConfig,
) -> tuple[PipelineStatus, str, str | None]:
    """Read pipeline status, llama base URL, face_cluster_revision, and system health on a read conn."""
    with db.read_conn() as conn:
        base_url = (
            settings_q.get_setting(conn, "llama_base_url")
            or settings_q.get_setting(conn, "vlm_base_url")
            or "http://127.0.0.1:1234"
        )
        disk_warn_raw = settings_q.get_setting(conn, "disk_warn_free_gib", "20")
        try:
            disk_warn_gib = float(disk_warn_raw) if disk_warn_raw is not None else 20.0
        except ValueError:
            disk_warn_gib = 20.0
        face_cluster_rev = settings_q.get_setting(conn, _FACE_CLUSTER_REVISION_KEY)
        status = jobs_q.get_pipeline_status(conn)

    system_health = get_system_health(config, disk_warn_free_gib=disk_warn_gib)
    return status.model_copy(update={"system_health": system_health}), base_url, face_cluster_rev


def _read_db_pipeline_and_journal_snapshot(
    db: Database,
    config: BootstrapConfig,
    last_journal_seq: int | None,
) -> tuple[PipelineStatus, str, str | None, int, list[tuple[int, str, dict[str, Any]]]]:
    """Read pipeline status and tail new cross-process `event_journal` entries in a single read_conn."""
    with db.read_conn() as conn:
        base_url = (
            settings_q.get_setting(conn, "llama_base_url")
            or settings_q.get_setting(conn, "vlm_base_url")
            or "http://127.0.0.1:1234"
        )
        disk_warn_raw = settings_q.get_setting(conn, "disk_warn_free_gib", "20")
        try:
            disk_warn_gib = float(disk_warn_raw) if disk_warn_raw is not None else 20.0
        except ValueError:
            disk_warn_gib = 20.0
        face_cluster_rev = settings_q.get_setting(conn, _FACE_CLUSTER_REVISION_KEY)
        status = jobs_q.get_pipeline_status(conn)
        if last_journal_seq is None:
            latest_seq = get_latest_journal_seq(conn)
            journal_events: list[tuple[int, str, dict[str, Any]]] = []
        else:
            journal_events = read_journal_events_since(conn, last_journal_seq, limit=200)
            latest_seq = journal_events[-1][0] if journal_events else last_journal_seq

    system_health = get_system_health(config, disk_warn_free_gib=disk_warn_gib)
    return (
        status.model_copy(update={"system_health": system_health}),
        base_url,
        face_cluster_rev,
        latest_seq,
        journal_events,
    )


async def get_llama_status(app: FastAPI, base_url: str) -> LlamaStatusOut:
    """Query llama-server /v1/models with a short TTL cache so polling stays snappy."""
    cache: dict[str, tuple[float, LlamaStatusOut]] = getattr(
        app.state, "llama_status_cache", {}
    )
    now = time.monotonic()
    cached = cache.get(base_url)
    if cached is not None and (now - cached[0]) < _LLAMA_STATUS_CACHE_TTL_SEC:
        return cached[1]

    # Allow tests to disable live localhost probes against real host services
    if not getattr(app.state, "probe_llama_in_status", True):
        status = LlamaStatusOut(
            reachable=False,
            base_url=base_url,
            loaded_models=[],
            active_model=None,
        )
        return status

    probe = await probe_llama_models(base_url, timeout=0.4)
    loaded = [m.id for m in probe.models if m.loaded]
    status = LlamaStatusOut(
        reachable=probe.reachable,
        base_url=base_url,
        loaded_models=loaded,
        active_model=loaded[0] if loaded else None,
    )
    cache[base_url] = (now, status)
    app.state.llama_status_cache = cache
    return status


async def build_pipeline_status(app: FastAPI) -> PipelineStatus:
    """Build the full PipelineStatus payload shared by /api/pipeline/status and live SSE."""
    snapshot, base_url, _face_rev = await asyncio.to_thread(
        _read_db_pipeline_snapshot,
        app.state.db,
        app.state.config,
    )
    llama_status = await get_llama_status(app, base_url)
    return snapshot.model_copy(update={"llama_status": llama_status})


def pipeline_status_fingerprint(status: PipelineStatus) -> tuple[Any, ...]:
    """Compute a compact fingerprint of pipeline state so idle UIs receive zero chatter."""
    counts = (
        status.counts.queued,
        status.counts.running,
        status.counts.succeeded,
        status.counts.failed,
        status.counts.dead_letter,
    )
    lanes_summary = tuple(
        (
            lane.lane,
            lane.state,
            lane.circuit_state,
            lane.concurrency_limit,
            lane.queued,
            lane.expired_queued,
            lane.cloud_covered_queued,
            lane.running,
            lane.succeeded,
            lane.failed,
        )
        for lane in status.lanes
    )
    llama_summary = (
        status.llama_status.reachable,
        status.llama_status.active_model,
    )
    thermal = status.thermal_status
    thermal_summary = (
        (
            thermal.guard_enabled,
            thermal.state,
            round(thermal.cpu_temp_c) if thermal.cpu_temp_c is not None else None,
            round(thermal.gpu_temp_c) if thermal.gpu_temp_c is not None else None,
            round(thermal.nvme_temp_c) if thermal.nvme_temp_c is not None else None,
            tuple(thermal.paused_lanes),
            thermal.reason,
        )
        if thermal is not None
        else None
    )
    return (counts, lanes_summary, llama_summary, status.offline_mode, thermal_summary)


def _publish_pipeline_status(app: FastAPI, status: PipelineStatus) -> None:
    hub: EventHub = app.state.event_hub
    app.state.pipeline_last_fingerprint = pipeline_status_fingerprint(status)
    hub.publish("pipeline_progress", status.model_dump())


async def run_pipeline_progress_broadcaster(
    app: FastAPI,
    *,
    interval_sec: float = 2.0,
) -> None:
    """Broadcast `pipeline_progress`, `people_updated`, and worker `event_journal` SSE events."""
    hub: EventHub = app.state.event_hub
    poll_interval = max(0.01, float(interval_sec))
    last_fingerprint: tuple[Any, ...] | None = None
    last_face_rev_initialized = False
    last_face_rev: str | None = None
    last_journal_seq: int | None = None

    while True:
        if hub.subscriber_count <= 0:
            last_fingerprint = None
            app.state.pipeline_last_fingerprint = None
            last_face_rev_initialized = False
            last_face_rev = None
            last_journal_seq = None
            await hub.wait_for_subscribers()

        if hub.subscriber_count <= 0:
            continue

        try:
            (
                snapshot,
                base_url,
                face_rev,
                next_journal_seq,
                journal_events,
            ) = await asyncio.to_thread(
                _read_db_pipeline_and_journal_snapshot,
                app.state.db,
                app.state.config,
                last_journal_seq,
            )
            llama_status = await get_llama_status(app, base_url)
            status = snapshot.model_copy(update={"llama_status": llama_status})
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("Pipeline SSE broadcaster poll error", exc_info=True)
        else:
            fp = pipeline_status_fingerprint(status)
            shared_fp = getattr(app.state, "pipeline_last_fingerprint", None)
            effective_last = shared_fp if shared_fp is not None else last_fingerprint
            if fp != effective_last and hub.subscriber_count > 0:
                last_fingerprint = fp
                app.state.pipeline_last_fingerprint = fp
                hub.publish("pipeline_progress", status.model_dump())
            else:
                last_fingerprint = fp

            shared_rev = getattr(app.state, "last_face_cluster_revision", None)
            if not last_face_rev_initialized:
                last_face_rev = shared_rev if shared_rev is not None else face_rev
                app.state.last_face_cluster_revision = face_rev
                last_face_rev_initialized = True
            else:
                effective_rev = shared_rev if shared_rev is not None else last_face_rev
                if face_rev is not None and face_rev != effective_rev and hub.subscriber_count > 0:
                    last_face_rev = face_rev
                    app.state.last_face_cluster_revision = face_rev
                    hub.publish(
                        "people_updated",
                        {"action": "face_cluster", "revision": face_rev},
                    )
                else:
                    last_face_rev = face_rev

            last_journal_seq = next_journal_seq
            app.state.last_journal_seq = next_journal_seq
            if journal_events and hub.subscriber_count > 0:
                for seq, ev_name, payload in journal_events:
                    hub.publish(ev_name, payload, event_id=seq)

        await asyncio.sleep(poll_interval)


async def _build_pipeline_status(request: Request) -> PipelineStatus:
    return await build_pipeline_status(request.app)


@router.get("/status", response_model=PipelineStatus)
async def get_pipeline_status_endpoint(request: Request) -> PipelineStatus:
    """Return current state of all pipeline lanes, job counts, llama-server, and offline mode."""
    return await _build_pipeline_status(request)


@router.post("/lanes/{lane}/pause", response_model=PipelineStatus)
async def pause_lane_endpoint(request: Request, lane: str) -> PipelineStatus:
    """Pause a single pipeline lane."""
    db: Database = request.app.state.db
    ok = await _run_write_tx(db, lambda conn: jobs_q.pause_lane(conn, lane))
    if not ok:
        raise HTTPException(status_code=404, detail=f"Unknown pipeline lane: {lane}")

    status = await _build_pipeline_status(request)
    _publish_pipeline_status(request.app, status)
    return status


@router.post("/lanes/{lane}/resume", response_model=PipelineStatus)
async def resume_lane_endpoint(request: Request, lane: str) -> PipelineStatus:
    """Resume a single pipeline lane (honoring offline_mode for cloud_optin)."""
    db: Database = request.app.state.db
    ok = await _run_write_tx(db, lambda conn: jobs_q.resume_lane(conn, lane))
    if not ok:
        raise HTTPException(status_code=404, detail=f"Unknown pipeline lane: {lane}")

    status = await _build_pipeline_status(request)
    _publish_pipeline_status(request.app, status)
    return status


@router.post("/pause-all", response_model=PipelineStatus)
async def pause_all_lanes_endpoint(request: Request) -> PipelineStatus:
    """Pause all background pipeline lanes."""
    db: Database = request.app.state.db
    await _run_write_tx(db, jobs_q.pause_all_lanes)

    status = await _build_pipeline_status(request)
    _publish_pipeline_status(request.app, status)
    return status


@router.post("/resume-all", response_model=PipelineStatus)
async def resume_all_lanes_endpoint(request: Request) -> PipelineStatus:
    """Resume all pipeline lanes (respecting global offline_mode)."""
    db: Database = request.app.state.db
    await _run_write_tx(db, jobs_q.resume_all_lanes)

    status = await _build_pipeline_status(request)
    _publish_pipeline_status(request.app, status)
    return status


@router.post("/vlm/retag/{asset_id}")
async def retag_asset_vlm_endpoint(request: Request, asset_id: int) -> dict[str, Any]:
    """Enqueue a high-priority local VLM re-tag job for a single asset."""
    db: Database = request.app.state.db

    def _enqueue_retag(conn: sqlite3.Connection) -> tuple[int, bool] | None:
        asset = conn.execute("SELECT id FROM assets WHERE id = ?", (asset_id,)).fetchone()
        if asset is None:
            return None
        return jobs_q.enqueue_job(
            conn,
            lane="vlm_local",
            job_type="vlm_tag",
            dedupe_key=f"vlm_retag:{asset_id}",
            priority=10,
            asset_id=asset_id,
            payload={"asset_id": asset_id, "force_retag": True},
        )

    res = await _run_write_tx(db, _enqueue_retag)
    if res is None:
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")
    job_id, created = res

    status = await _build_pipeline_status(request)
    _publish_pipeline_status(request.app, status)
    return {
        "status": "queued",
        "job_id": job_id,
        "asset_id": asset_id,
        "created": created,
    }


@router.get("/dead-letter", response_model=DeadLetterListResponse)
def list_dead_letter_endpoint(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> DeadLetterListResponse:
    """Return dead-lettered background jobs for operator inspection and retry."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        items = jobs_q.list_dead_letter_jobs(conn, limit=limit)
    return DeadLetterListResponse(items=items)


@router.post("/jobs/{job_id}/retry")
async def retry_job_endpoint(request: Request, job_id: int) -> dict[str, bool]:
    """Re-queue a dead-lettered or failed job with reset attempt counter."""
    db: Database = request.app.state.db
    ok = await _run_write_tx(db, lambda conn: jobs_q.retry_dead_letter_job(conn, job_id))
    if not ok:
        raise HTTPException(status_code=404, detail=f"Retryable job {job_id} not found")
    status = await _build_pipeline_status(request)
    _publish_pipeline_status(request.app, status)
    return {"ok": True}


@router.post("/dead-letter/retry-all")
async def retry_all_dead_letter_endpoint(request: Request) -> dict[str, Any]:
    """Re-queue all failed and dead-lettered jobs with reset attempt counters."""
    db: Database = request.app.state.db
    count = await _run_write_tx(db, jobs_q.retry_all_dead_letter_jobs)
    status = await _build_pipeline_status(request)
    _publish_pipeline_status(request.app, status)
    return {"ok": True, "count": count}


@router.post("/dead-letter/dismiss-all")
async def dismiss_all_dead_letter_endpoint(request: Request) -> dict[str, Any]:
    """Cancel/dismiss all failed and dead-lettered jobs."""
    db: Database = request.app.state.db
    count = await _run_write_tx(db, jobs_q.dismiss_all_dead_letter_jobs)
    status = await _build_pipeline_status(request)
    _publish_pipeline_status(request.app, status)
    return {"ok": True, "count": count}


@router.post("/jobs/{job_id}/cancel")
async def cancel_job_endpoint(request: Request, job_id: int) -> dict[str, bool]:
    """Dismiss/cancel a queued, failed, or dead-lettered job."""
    db: Database = request.app.state.db
    ok = await _run_write_tx(db, lambda conn: jobs_q.cancel_job(conn, job_id))
    if not ok:
        raise HTTPException(status_code=404, detail=f"Cancellable job {job_id} not found")
    status = await _build_pipeline_status(request)
    _publish_pipeline_status(request.app, status)
    return {"ok": True}


@router.post("/cloud/clear-expired")
async def clear_expired_cloud_jobs_endpoint(request: Request) -> dict[str, Any]:
    """Expire overdue cloud approvals and cancel leftover queued cloud_optin jobs."""
    db: Database = request.app.state.db
    reaped = await _run_write_tx(db, jobs_q.reap_expired_cloud_approvals)
    status = await _build_pipeline_status(request)
    _publish_pipeline_status(request.app, status)
    return {"ok": True, **reaped}


@router.post("/viewer-activity")
def report_viewer_activity_endpoint(
    request: Request,
    active: Annotated[bool, Query()] = True,
    ttl_seconds: Annotated[int, Query(ge=5, le=120)] = 30,
) -> dict[str, Any]:
    """Signal whether an interactive Loupe viewer is open so background CPU lanes throttle politely."""
    db: Database = request.app.state.db
    until_ms = jobs_q.current_time_ms() + int(ttl_seconds) * 1000 if active else 0
    with db.write_tx() as conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_at)
            VALUES ('viewer_active_until_ms', ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (str(until_ms),),
        )
    return {"ok": True, "active": active, "viewer_active_until_ms": until_ms}
