"""Multi-lane job dispatcher, lease execution wrapper, and deterministic run_worker_once helper."""

from __future__ import annotations

import importlib
import json
import logging
import os
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.edits_cloud import CloudGuardrailError
from mirrormere.db.queries.jobs import (
    claim_job,
    complete_job,
    fail_job,
    record_journal_event,
)
from mirrormere.models import XmpExportRequest
from mirrormere.worker.handlers.bursts_dedup import recompute_duplicates_and_bursts
from mirrormere.worker.handlers.cloud_gemini import CloudTransport, execute_cloud_job
from mirrormere.worker.handlers.embeddings import process_text_embed
from mirrormere.worker.handlers.faces import FaceEngine, process_face_detect, run_face_clustering
from mirrormere.worker.handlers.geonames import resolve_asset_location
from mirrormere.worker.handlers.metadata import ExifToolPool, extract_metadata
from mirrormere.worker.handlers.ocr import process_asset_ocr
from mirrormere.worker.handlers.pets import PetEngine, process_pet_detect
from mirrormere.worker.handlers.proxies import (
    PermanentDecodeError,
    generate_proxies_for_asset,
    render_edited_proxies_for_asset,
)
from mirrormere.worker.handlers.scanner import (
    compute_sha256,
    ingest_single_path,
    reconcile_library,
)
from mirrormere.worker.handlers.video_intel import (
    generate_video_proxy,
    process_video_keyframes,
    process_video_transcribe,
)
from mirrormere.worker.handlers.visual_embed import process_visual_embed
from mirrormere.worker.handlers.vlm_local import VlmTransientError, process_vlm_tag
from mirrormere.worker.handlers.xmp_exporter import export_xmp_assets, write_shadow_xmp

logger = logging.getLogger(__name__)

DEFAULT_WORKER_LANES: tuple[str, ...] = ("ui_urgent", "ingest_fast", "thumbs", "vlm_local")

LEASE_TTL_MS_BY_LANE: dict[str, int] = {
    "ui_urgent": 60_000,
    "ingest_fast": 60_000,
    "thumbs": 60_000,
    "visual_embed_cpu": 60_000,
    "face_cpu": 60_000,
    "ocr_cpu": 60_000,
    "audio_cpu": 150_000,
    "vlm_local": 150_000,
    "cloud_optin": 150_000,
}


@dataclass(slots=True)
class JobExecutionContext:
    """Shared dependencies passed into worker job handlers."""

    db: Database
    config: BootstrapConfig
    exiftool_pool: ExifToolPool | None = None
    http_client: httpx.Client | None = None
    geonames_db_path: Path | None = None
    embedder: Callable[[str], Any] | None = None
    visual_image_embedder: Callable[[Path], Any] | None = None
    visual_text_embedder: Callable[[str], Any] | None = None
    ocr_engine: Callable[[Any], Any] | None = None
    video_transcriber: Callable[[Path], Any] | None = None
    face_engine: FaceEngine | None = None
    face_intra_op_threads_override: int | None = None
    face_engine_pool_size: int = 1
    pet_engine: PetEngine | None = None
    cloud_transport: CloudTransport | None = None
    raw_denoiser: Callable[..., Any] | None = None
    sd_importer: Callable[..., Any] | None = None


_ASSET_UPDATED_JOB_TYPES: frozenset[str] = frozenset(
    {
        "exif_extract",
        "geonames_resolve",
        "thumb_gen",
        "vlm_tag",
        "ocr_extract",
        "video_keyframes",
        "video_transcribe",
        "face_detect",
        "pet_detect",
    }
)


def _parse_payload(raw_json: str | None) -> dict[str, Any]:
    if not raw_json:
        return {}
    try:
        parsed = json.loads(raw_json)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    return {}


def _handle_hash_compute(ctx: JobExecutionContext, asset_id: int) -> None:
    with ctx.db.read_conn() as rconn:
        row = rconn.execute(
            """
            SELECT a.rel_path, l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id = ?
            """,
            (asset_id,),
        ).fetchone()
    if row is None:
        return
    abs_path = Path(str(row["root_path"])).expanduser().resolve() / str(row["rel_path"])
    if not abs_path.is_file():
        return
    digest = compute_sha256(abs_path)
    with ctx.db.write_tx() as wconn:
        wconn.execute(
            """
            UPDATE assets
            SET sha256 = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (digest, asset_id),
        )


def dispatch_job(ctx: JobExecutionContext, job: dict[str, Any]) -> None:
    """Execute a single claimed job row using the appropriate handler."""
    job_type = str(job["job_type"])
    payload = _parse_payload(job.get("payload_json"))
    asset_id = int(job["asset_id"]) if job.get("asset_id") is not None else None

    if job_type == "scan_dir":
        library_id = int(payload["library_id"])
        trigger_source = str(payload.get("trigger_source", "manual"))
        reconcile_library(ctx.db, library_id, trigger_source=trigger_source)
        return

    if job_type == "ingest_asset":
        library_id = int(payload["library_id"])
        file_path = str(payload["path"])
        ingest_single_path(ctx.db, library_id, file_path)
        return

    if job_type == "exif_extract":
        if asset_id is None:
            raise ValueError("exif_extract job missing asset_id")
        extract_metadata(
            ctx.db,
            ctx.config,
            asset_id,
            exiftool_pool=ctx.exiftool_pool,
            enqueue_downstream=bool(payload.get("enqueue_downstream", True)),
        )
        return

    if job_type == "hash_compute":
        if asset_id is None:
            raise ValueError("hash_compute job missing asset_id")
        _handle_hash_compute(ctx, asset_id)
        return

    if job_type == "geonames_resolve":
        if asset_id is None:
            raise ValueError("geonames_resolve job missing asset_id")
        resolve_asset_location(
            ctx.db,
            ctx.config,
            asset_id,
            geonames_db_path=ctx.geonames_db_path,
        )
        return

    if job_type == "thumb_gen":
        if asset_id is None:
            raise ValueError("thumb_gen job missing asset_id")
        raw_tiers = payload.get("tiers")
        if isinstance(raw_tiers, list) and raw_tiers:
            tiers = tuple(str(t) for t in raw_tiers)
        elif payload.get("tier"):
            tiers = (str(payload["tier"]),)
        else:
            tiers = ("micro_320", "grid_640")
        generate_proxies_for_asset(ctx.db, ctx.config, asset_id, tiers=tiers)
        return

    if job_type == "edit_proxy_gen":
        if asset_id is None:
            raw_aid = payload.get("asset_id")
            if raw_aid is None:
                raise ValueError("edit_proxy_gen job missing asset_id")
            asset_id = int(raw_aid)
        raw_tiers = payload.get("tiers")
        if isinstance(raw_tiers, list) and raw_tiers:
            tiers = tuple(str(t) for t in raw_tiers)
        else:
            tiers = ("micro_320", "grid_640", "loupe_2560")
        render_edited_proxies_for_asset(ctx.db, ctx.config, asset_id, tiers=tiers)
        return

    if job_type == "video_proxy":
        if asset_id is None:
            raw_aid = payload.get("asset_id")
            if raw_aid is None:
                raise ValueError("video_proxy job missing asset_id")
            asset_id = int(raw_aid)
        generate_video_proxy(
            ctx.db,
            ctx.config,
            asset_id,
            force=bool(payload.get("force", False)),
        )
        return

    if job_type == "raw_ai_denoise":
        if asset_id is None:
            raw_aid = payload.get("asset_id")
            if raw_aid is None:
                raise ValueError("raw_ai_denoise job missing asset_id")
            asset_id = int(raw_aid)
        model_id = payload.get("model_id")
        device = str(payload.get("device", "auto"))
        amount = payload.get("amount")
        apply_to_stack = bool(payload.get("apply_to_stack", False))

        with ctx.db.write_tx() as wconn:
            record_journal_event(
                wconn,
                "denoise_progress",
                {
                    "asset_id": asset_id,
                    "status": "running",
                    "model_id": str(model_id) if model_id else None,
                    "device": device,
                },
            )

        try:
            if ctx.raw_denoiser is not None:
                denoise_res = ctx.raw_denoiser(
                    ctx.db,
                    ctx.config,
                    asset_id,
                    model_id=str(model_id) if model_id else None,
                    device=device,
                    amount=float(amount) if amount is not None else None,
                    apply_to_stack=apply_to_stack,
                )
            else:
                denoise_mod = importlib.import_module("mirrormere.imaging.raw_denoise")
                fn = (
                    denoise_mod.run_raw_ai_denoise
                    if hasattr(denoise_mod, "run_raw_ai_denoise")
                    else denoise_mod.process_raw_ai_denoise
                )
                denoise_res = fn(
                    ctx.db,
                    ctx.config,
                    asset_id,
                    model_id=str(model_id) if model_id else None,
                    device=device,
                    amount=float(amount) if amount is not None else None,
                    apply_to_stack=apply_to_stack,
                )
        except Exception as exc:
            with ctx.db.write_tx() as wconn:
                record_journal_event(
                    wconn,
                    "denoise_progress",
                    {
                        "asset_id": asset_id,
                        "status": "failed",
                        "model_id": str(model_id) if model_id else None,
                        "error": str(exc)[:300],
                    },
                )
            raise

        with ctx.db.write_tx() as wconn:
            progress_payload: dict[str, Any] = {
                "asset_id": asset_id,
                "status": "succeeded",
                "model_id": (
                    denoise_res.get("model_id")
                    if isinstance(denoise_res, dict)
                    else (str(model_id) if model_id else None)
                ),
            }
            if isinstance(denoise_res, dict) and denoise_res.get("elapsed_ms") is not None:
                progress_payload["elapsed_ms"] = int(denoise_res["elapsed_ms"])
            record_journal_event(wconn, "denoise_progress", progress_payload)
            record_journal_event(
                wconn,
                "asset_updated",
                {
                    "asset_id": asset_id,
                    "action": "raw_ai_denoise",
                },
            )
        return

    if job_type == "batch_export_asset":
        if asset_id is None:
            raw_aid = payload.get("asset_id")
            if raw_aid is None:
                raise ValueError("batch_export_asset job missing asset_id")
            asset_id = int(raw_aid)
        from mirrormere.worker.handlers.edit_renderer import export_asset_to_library

        exp_res = export_asset_to_library(ctx.db, ctx.config, asset_id, payload)
        with ctx.db.write_tx() as wconn:
            updated_payload = {**payload, "result": exp_res}
            wconn.execute(
                "UPDATE jobs SET payload_json = ? WHERE id = ?",
                (json.dumps(updated_payload, separators=(",", ":"), ensure_ascii=False), int(job["id"])),
            )
            record_journal_event(
                wconn,
                "export_progress",
                {
                    "batch_id": payload.get("batch_id"),
                    "asset_id": asset_id,
                    "exported_asset_id": exp_res.get("exported_asset_id"),
                    "target_library_id": exp_res.get("target_library_id"),
                    "target_folder": exp_res.get("target_folder"),
                    "status": "succeeded",
                    "provider": exp_res.get("provider", "homelab_cpu"),
                },
            )
            record_journal_event(
                wconn,
                "asset_updated",
                {
                    "asset_id": exp_res.get("exported_asset_id") or asset_id,
                    "action": "batch_export_asset",
                },
            )
        return

    if job_type == "sd_import":
        if ctx.sd_importer is not None:
            ctx.sd_importer(ctx.db, ctx.config, payload)
        else:
            sd_mod = importlib.import_module("mirrormere.worker.handlers.sd_importer")
            sd_mod.execute_card_import(ctx.db, ctx.config, payload)
        return

    if job_type == "vlm_tag":
        if asset_id is None:
            raise ValueError("vlm_tag job missing asset_id")
        model_override = payload.get("model_override") or payload.get("model_id")
        prompt_version = str(payload.get("prompt_version", "v1"))
        force_retag = bool(payload.get("force_retag", False))
        process_vlm_tag(
            ctx.db,
            ctx.config,
            asset_id,
            model_override=str(model_override) if model_override else None,
            prompt_version=prompt_version,
            force_retag=force_retag,
            http_client=ctx.http_client,
        )
        return

    if job_type == "text_embed":
        if asset_id is None:
            raise ValueError("text_embed job missing asset_id")
        model_id = payload.get("model_id")
        process_text_embed(
            ctx.db,
            asset_id,
            embedder=ctx.embedder,
            model_id=str(model_id) if model_id else None,
        )
        return

    if job_type == "burst_group":
        raw_lib = payload.get("library_id")
        recompute_duplicates_and_bursts(
            ctx.db,
            library_id=int(raw_lib) if raw_lib is not None else None,
        )
        return

    if job_type == "face_detect":
        if asset_id is None:
            raise ValueError("face_detect job missing asset_id")
        process_face_detect(
            ctx.db,
            ctx.config,
            asset_id,
            face_engine=ctx.face_engine,
            intra_op_threads_override=ctx.face_intra_op_threads_override,
            engine_pool_size=ctx.face_engine_pool_size,
            enqueue_downstream=bool(payload.get("enqueue_downstream", True)),
        )
        return

    if job_type == "pet_detect":
        if asset_id is None:
            raise ValueError("pet_detect job missing asset_id")
        process_pet_detect(
            ctx.db,
            ctx.config,
            asset_id,
            pet_engine=ctx.pet_engine,
            image_embedder=ctx.visual_image_embedder,
            enqueue_downstream=bool(payload.get("enqueue_downstream", True)),
        )
        return

    if job_type == "face_cluster":
        run_face_clustering(ctx.db)
        return

    if job_type == "visual_embed":
        if asset_id is None:
            raise ValueError("visual_embed job missing asset_id")
        model_id = payload.get("model_id")
        text_model_id = payload.get("text_model_id")
        process_visual_embed(
            ctx.db,
            ctx.config,
            asset_id,
            image_embedder=ctx.visual_image_embedder,
            text_embedder=ctx.visual_text_embedder,
            model_id=str(model_id) if model_id else None,
            text_model_id=str(text_model_id) if text_model_id else None,
            enqueue_downstream=bool(payload.get("enqueue_downstream", True)),
        )
        return

    if job_type == "ocr_extract":
        if asset_id is None:
            raise ValueError("ocr_extract job missing asset_id")
        process_asset_ocr(
            ctx.db,
            ctx.config,
            asset_id,
            ocr_engine=ctx.ocr_engine,
            enqueue_downstream=bool(payload.get("enqueue_downstream", True)),
        )
        return

    if job_type == "video_keyframes":
        if asset_id is None:
            raise ValueError("video_keyframes job missing asset_id")
        max_frames = int(payload.get("max_frames", 24))
        process_video_keyframes(
            ctx.db,
            ctx.config,
            asset_id,
            image_embedder=ctx.visual_image_embedder,
            max_frames=max_frames,
        )
        return

    if job_type == "video_transcribe":
        if asset_id is None:
            raise ValueError("video_transcribe job missing asset_id")
        process_video_transcribe(
            ctx.db,
            ctx.config,
            asset_id,
            transcriber=ctx.video_transcriber,
            enqueue_downstream=bool(payload.get("enqueue_downstream", True)),
        )
        return

    if job_type == "xmp_export":
        if payload.get("asset_ids"):
            req = XmpExportRequest.model_validate(payload)
            export_xmp_assets(ctx.db, ctx.config, req)
        elif asset_id is not None:
            write_shadow_xmp(ctx.db, ctx.config, asset_id)
        else:
            raise ValueError("xmp_export job requires asset_id or payload.asset_ids")
        return

    if job_type == "cloud_ask":
        # Executed synchronously via POST /api/ask which validates and consumes the approval
        return

    if job_type in (
        "cloud_burst_score",
        "cloud_edit_propose",
        "cloud_cleanup_nano",
        "cloud_book_curate",
        "cloud_synthesize_best",
        "cloud_vlm_tag",
    ):
        raw_approval = job.get("approval_id")
        if raw_approval is None and payload.get("approval_id") is not None:
            raw_approval = payload["approval_id"]
        effective_payload = dict(payload)
        if asset_id is not None and "asset_id" not in effective_payload and not effective_payload.get("asset_ids"):
            effective_payload["asset_id"] = asset_id
            effective_payload["asset_ids"] = [asset_id]
        execute_cloud_job(
            ctx.db,
            ctx.config,
            job_id=int(job["id"]) if job.get("id") is not None else None,
            job_type=job_type,
            approval_id=int(raw_approval) if raw_approval is not None else None,
            payload=effective_payload,
            transport=ctx.cloud_transport,
        )
        return

    raise ValueError(f"Unsupported job_type: {job_type!r}")


def process_one_job(
    ctx: JobExecutionContext,
    *,
    lane: str,
    worker_id: str,
    now_ms: int | None = None,
    retry_delay_ms: int = 5_000,
    circuit_threshold: int = 3,
    circuit_base_backoff_ms: int = 15_000,
    on_lease_start: Callable[[int, str, int], None] | None = None,
    on_lease_end: Callable[[int], None] | None = None,
    yield_gpu_jobs: bool = False,
) -> dict[str, Any] | None:
    """Atomically claim, execute, and complete/fail a single job in `lane`."""
    lease_ttl_ms = LEASE_TTL_MS_BY_LANE.get(lane, 60_000)
    with ctx.db.write_tx() as wconn:
        job = claim_job(
            wconn,
            lane=lane,
            worker_id=worker_id,
            lease_ttl_ms=lease_ttl_ms,
            now_ms=now_ms,
            yield_gpu_jobs=yield_gpu_jobs,
        )
    if job is None:
        return None

    job_id = int(job["id"])
    if on_lease_start is not None:
        on_lease_start(job_id, worker_id, lease_ttl_ms)

    try:
        dispatch_job(ctx, job)
    except VlmTransientError as exc:
        logger.info("Transient VLM error on job %d (%s): %s", job_id, exc.error_code, exc)
        with ctx.db.write_tx() as wconn:
            fail_res = fail_job(
                wconn,
                job_id=job_id,
                error_code=exc.error_code,
                error_message=str(exc),
                now_ms=now_ms,
                retry_delay_ms=retry_delay_ms,
                circuit_threshold=circuit_threshold,
                circuit_base_backoff_ms=circuit_base_backoff_ms,
            )
        return {
            "job_id": job_id,
            "lane": lane,
            "job_type": job["job_type"],
            "outcome": "failed",
            "error_code": exc.error_code,
            "fail_result": fail_res,
        }
    except CloudGuardrailError as exc:
        logger.warning("Cloud guardrail blocked job %d (%s): %s", job_id, exc.code, exc)
        with ctx.db.write_tx() as wconn:
            fail_res = fail_job(
                wconn,
                job_id=job_id,
                error_code=exc.code,
                error_message=str(exc)[:1000],
                now_ms=now_ms,
                retry_delay_ms=retry_delay_ms,
                circuit_threshold=circuit_threshold,
                circuit_base_backoff_ms=circuit_base_backoff_ms,
            )
        return {
            "job_id": job_id,
            "lane": lane,
            "job_type": job["job_type"],
            "outcome": "failed",
            "error_code": exc.code,
            "fail_result": fail_res,
        }
    except PermanentDecodeError as exc:
        logger.warning("Job %d (%s) permanent decode failure: %s", job_id, job["job_type"], exc)
        with ctx.db.write_tx() as wconn:
            fail_res = fail_job(
                wconn,
                job_id=job_id,
                error_code=exc.error_code,
                error_message=str(exc)[:1000],
                now_ms=now_ms,
                retry_delay_ms=retry_delay_ms,
                circuit_threshold=circuit_threshold,
                circuit_base_backoff_ms=circuit_base_backoff_ms,
                permanent=True,
            )
        return {
            "job_id": job_id,
            "lane": lane,
            "job_type": job["job_type"],
            "outcome": "failed",
            "error_code": exc.error_code,
            "fail_result": fail_res,
        }
    except Exception as exc:
        logger.warning("Job %d (%s) failed: %s", job_id, job["job_type"], exc, exc_info=True)
        with ctx.db.write_tx() as wconn:
            fail_res = fail_job(
                wconn,
                job_id=job_id,
                error_code="HANDLER_ERROR",
                error_message=str(exc)[:1000],
                now_ms=now_ms,
                retry_delay_ms=retry_delay_ms,
                circuit_threshold=circuit_threshold,
                circuit_base_backoff_ms=circuit_base_backoff_ms,
            )
        return {
            "job_id": job_id,
            "lane": lane,
            "job_type": job["job_type"],
            "outcome": "failed",
            "error_code": "HANDLER_ERROR",
            "fail_result": fail_res,
        }
    else:
        with ctx.db.write_tx() as wconn:
            complete_job(wconn, job_id=job_id, worker_id=worker_id)
            jtype = str(job["job_type"])
            aid = int(job["asset_id"]) if job.get("asset_id") is not None else None
            if aid is not None and jtype in _ASSET_UPDATED_JOB_TYPES:
                record_journal_event(
                    wconn,
                    "asset_updated",
                    {
                        "asset_id": aid,
                        "action": jtype,
                        "job_id": job_id,
                    },
                )
        return {
            "job_id": job_id,
            "lane": lane,
            "job_type": job["job_type"],
            "outcome": "succeeded",
            "is_canary": bool(job.get("is_canary", False)),
        }
    finally:
        if on_lease_end is not None:
            on_lease_end(job_id)


def run_worker_once(
    db: Database,
    config: BootstrapConfig,
    *,
    lanes: Sequence[str] | None = None,
    max_jobs: int = 200,
    now_ms: int | None = None,
    http_client: httpx.Client | None = None,
    exiftool_pool: ExifToolPool | None = None,
    geonames_db_path: Path | None = None,
    embedder: Callable[[str], Any] | None = None,
    visual_image_embedder: Callable[[Path], Any] | None = None,
    visual_text_embedder: Callable[[str], Any] | None = None,
    ocr_engine: Callable[[Any], Any] | None = None,
    video_transcriber: Callable[[Path], Any] | None = None,
    face_engine: FaceEngine | None = None,
    pet_engine: PetEngine | None = None,
    cloud_transport: CloudTransport | None = None,
    raw_denoiser: Callable[..., Any] | None = None,
    sd_importer: Callable[..., Any] | None = None,
    retry_delay_ms: int = 5_000,
    circuit_threshold: int = 3,
    circuit_base_backoff_ms: int = 15_000,
) -> int:
    """Deterministically drain currently eligible jobs across `lanes` synchronously.

    Returns the number of jobs attempted (succeeded or failed). Ideal for tests
    and `mirrormere scan --sync`.
    """
    active_lanes = tuple(lanes) if lanes is not None else DEFAULT_WORKER_LANES
    worker_id = f"sync-worker-{os.getpid()}-{threading.get_ident()}"

    own_pool: ExifToolPool | None = None
    pool = exiftool_pool
    if pool is None and "ingest_fast" in active_lanes:
        own_pool = ExifToolPool(pool_size=1)
        pool = own_pool

    ctx = JobExecutionContext(
        db=db,
        config=config,
        exiftool_pool=pool,
        http_client=http_client,
        geonames_db_path=geonames_db_path,
        embedder=embedder,
        visual_image_embedder=visual_image_embedder,
        visual_text_embedder=visual_text_embedder,
        ocr_engine=ocr_engine,
        video_transcriber=video_transcriber,
        face_engine=face_engine,
        pet_engine=pet_engine,
        cloud_transport=cloud_transport,
        raw_denoiser=raw_denoiser,
        sd_importer=sd_importer,
    )

    processed = 0
    try:
        while processed < max_jobs:
            did_work = False
            for lane in active_lanes:
                if processed >= max_jobs:
                    break
                res = process_one_job(
                    ctx,
                    lane=lane,
                    worker_id=worker_id,
                    now_ms=now_ms,
                    retry_delay_ms=retry_delay_ms,
                    circuit_threshold=circuit_threshold,
                    circuit_base_backoff_ms=circuit_base_backoff_ms,
                )
                if res is not None:
                    processed += 1
                    did_work = True
                    # Re-check higher-priority lanes first on next iteration
                    break
            if not did_work:
                break
    finally:
        if own_pool is not None:
            own_pool.close()

    return processed
