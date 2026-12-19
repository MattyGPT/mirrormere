"""5-Layer Opt-In Cloud AI estimate, approval, spend ledger, model refresh & API key test routes."""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request

from mirrormere.api.events import EventHub
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.db.queries.edits_cloud import CloudGuardrailError
from mirrormere.models import (
    CloudApprovalOut,
    CloudApproveRequest,
    CloudEstimateRequest,
    CloudEstimateResponse,
    CloudSpendSummaryResponse,
)
from mirrormere.secrets import GEMINI_API_KEY_NAME, get_secret

router = APIRouter(tags=["cloud"])

_FORBIDDEN_GUARDRAIL_CODES = frozenset(
    {
        "cloud_offline",
        "cloud_not_confirmed",
        "cloud_budget_exceeded",
        "cloud_proxy_cap_exceeded",
        "blocked_offline",
        "blocked_budget",
        "blocked_unapproved",
    }
)


def _raise_for_guardrail(exc: CloudGuardrailError) -> None:
    status_code = 403 if exc.code.strip().lower() in _FORBIDDEN_GUARDRAIL_CODES else 400
    raise HTTPException(status_code=status_code, detail=f"[{exc.code}] {exc}") from exc


@router.post("/api/cloud/estimate", response_model=CloudEstimateResponse)
def estimate_cloud_endpoint(request: Request, body: CloudEstimateRequest) -> CloudEstimateResponse:
    """Compute local pre-flight token, payload, USD cost, budget, and privacy estimate."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    use_keyring: bool = bool(getattr(request.app.state, "use_keyring", True))

    try:
        with db.read_conn() as conn:
            return edits_q.estimate_cloud_operation(
                conn,
                body,
                data_dir=config.data_dir,
                use_keyring=use_keyring,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/cloud/approve", response_model=CloudApprovalOut)
async def approve_cloud_endpoint(request: Request, body: CloudApproveRequest) -> CloudApprovalOut:
    """Enforce all 5 cloud guardrails, record immutable 30-min approval, enqueue (or sync-run) job."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub
    use_keyring: bool = bool(getattr(request.app.state, "use_keyring", True))

    payload_dict: dict[str, Any] = {}
    try:
        with db.write_tx() as conn:
            approval = edits_q.create_cloud_approval_and_job(
                conn,
                body,
                data_dir=config.data_dir,
                use_keyring=use_keyring,
            )
            if body.sync_execute:
                job_row = conn.execute(
                    "SELECT payload_json FROM jobs WHERE id = ?",
                    (approval.job_id,),
                ).fetchone()
                if job_row is not None and job_row["payload_json"]:
                    payload_dict = json.loads(str(job_row["payload_json"]))
                if body.book_id is not None:
                    payload_dict.setdefault("book_id", body.book_id)
                if body.base_asset_id is not None:
                    payload_dict.setdefault("base_asset_id", body.base_asset_id)
                if body.operation_type == "cloud_book_curate":
                    payload_dict.setdefault("pseudonymize_people", body.pseudonymize_people)
                if body.operation_type in ("cloud_cleanup_nano", "cloud_synthesize_best"):
                    payload_dict.setdefault("attach_likeness_refs", bool(body.attach_likeness_refs))
                    if body.reference_face_ids is not None:
                        payload_dict.setdefault("reference_face_ids", list(body.reference_face_ids))
    except CloudGuardrailError as exc:
        _raise_for_guardrail(exc)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if body.sync_execute:
        try:
            from mirrormere.worker.handlers.cloud_gemini import execute_cloud_job
        except ImportError as exc:
            raise HTTPException(
                status_code=503,
                detail="Cloud Gemini executor is not available yet",
            ) from exc

        transport = getattr(request.app.state, "cloud_transport", None)
        try:
            exec_result = await asyncio.to_thread(
                execute_cloud_job,
                db,
                config,
                job_id=approval.job_id,
                job_type=body.operation_type,
                approval_id=approval.approval_id,
                payload=payload_dict,
                transport=transport,
                use_keyring=use_keyring,
            )
        except CloudGuardrailError as exc:
            with db.write_tx() as conn:
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'failed',
                        error_code = ?,
                        last_error = ?,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (exc.code, str(exc), approval.job_id),
                )
            _raise_for_guardrail(exc)
        except Exception as exc:
            with db.write_tx() as conn:
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'failed',
                        last_error = ?,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (str(exc), approval.job_id),
                )
            raise HTTPException(status_code=502, detail=f"Cloud execution failed: {exc}") from exc

        with db.write_tx() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET status = 'succeeded',
                    completed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (approval.job_id,),
            )

        affected_ids = payload_dict.get("asset_ids") or body.asset_ids
        for aid in affected_ids:
            hub.publish("asset_updated", {"id": aid, "asset_id": aid})

        updates: dict[str, Any] = {"status": "consumed"}
        if isinstance(exec_result, dict) and exec_result.get("variant_id") is not None:
            vid = int(exec_result["variant_id"])
            updates["variant_id"] = vid
            updates["variant_url"] = str(exec_result.get("variant_url") or f"/media/variant/{vid}")

        return approval.model_copy(update=updates)

    return approval


@router.get("/api/cloud/ledger", response_model=CloudSpendSummaryResponse)
def get_cloud_ledger_endpoint(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> CloudSpendSummaryResponse:
    """Return current calendar-month cloud AI spend summary and append-only usage ledger."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        return edits_q.get_cloud_spend_summary(conn, limit=limit)


@router.post("/api/cloud/models/refresh")
async def refresh_cloud_models_endpoint(request: Request) -> dict[str, Any]:
    """Query Gemini API /v1beta/models using stored keyring secret (blocked in offline_mode)."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    use_keyring: bool = bool(getattr(request.app.state, "use_keyring", True))

    with db.read_conn() as conn:
        if settings_q.is_offline_mode(conn):
            raise HTTPException(
                status_code=403,
                detail="[CLOUD_OFFLINE] Global Offline Mode is enabled; cannot refresh cloud models.",
            )

    api_key = get_secret(
        GEMINI_API_KEY_NAME,
        data_dir=config.data_dir,
        use_keyring=use_keyring,
    )
    if not api_key:
        raise HTTPException(
            status_code=400,
            detail="[CLOUD_API_KEY_MISSING] Gemini API key is not configured.",
        )

    try:
        from mirrormere.worker.handlers.cloud_gemini import list_gemini_models
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="Cloud Gemini client is unavailable") from exc

    transport = getattr(request.app.state, "cloud_transport", None)
    try:
        models = await asyncio.to_thread(list_gemini_models, api_key, transport=transport)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to list Gemini models: {exc}") from exc

    return {"models": models}


@router.post("/api/settings/secrets/gemini-api-key/test")
async def test_gemini_api_key_endpoint(request: Request) -> dict[str, Any]:
    """Verify the stored Gemini API key without ever returning plaintext (blocked in offline_mode)."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    use_keyring: bool = bool(getattr(request.app.state, "use_keyring", True))

    with db.read_conn() as conn:
        if settings_q.is_offline_mode(conn):
            raise HTTPException(
                status_code=403,
                detail="[CLOUD_OFFLINE] Global Offline Mode is enabled; disable Offline Mode to test API key.",
            )

    api_key = get_secret(
        GEMINI_API_KEY_NAME,
        data_dir=config.data_dir,
        use_keyring=use_keyring,
    )
    if not api_key:
        return {"valid": False, "message": "Gemini API key is not configured."}

    try:
        from mirrormere.worker.handlers.cloud_gemini import test_gemini_api_key
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="Cloud Gemini client is unavailable") from exc

    transport = getattr(request.app.state, "cloud_transport", None)
    valid, message = await asyncio.to_thread(test_gemini_api_key, api_key, transport=transport)
    return {"valid": bool(valid), "message": str(message)}
