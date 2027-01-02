"""5-Layer Opt-In Cloud AI estimate, approval, spend ledger, model refresh & API key test routes."""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Any
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field

from mirrormere.api.events import EventHub
from mirrormere.api.routes.settings import _require_admin_request, validate_probe_target_url
from mirrormere.api.security import is_request_remote
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.db.queries.edits_cloud import CloudGuardrailError
from mirrormere.models import (
    CloudApprovalOut,
    CloudApprovalResultResponse,
    CloudApproveRequest,
    CloudEstimateRequest,
    CloudEstimateResponse,
    CloudProviderModelsRequest,
    CloudProviderTestRequest,
    CloudSpendSummaryResponse,
    UntaggedCountResponse,
)
from mirrormere.secrets import (
    ANTHROPIC_API_KEY_NAME,
    GEMINI_API_KEY_NAME,
    OPENAI_COMPAT_API_KEY_NAME,
    get_secret,
)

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


class CloudProviderTestPayload(CloudProviderTestRequest):
    """Test request allowing optional caller-supplied raw api_key when probing an unsaved base_url."""

    api_key: str | None = Field(default=None, max_length=4096)


class CloudProviderModelsPayload(CloudProviderModelsRequest):
    """Models refresh request allowing optional caller-supplied raw api_key when probing an unsaved base_url."""

    api_key: str | None = Field(default=None, max_length=4096)


def _canonicalize_base_url(url: str) -> str:
    """Normalize an HTTP(S) base URL for strict comparison against saved admin configuration."""
    cleaned = url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port is not None else host
    path = parsed.path.rstrip("/")
    return f"{scheme}://{netloc}{path}"


def _resolve_openai_compat_probe(
    request: Request,
    *,
    requested_base_url: str | None,
    requested_api_key: str | None,
    saved_base_url: str,
    stored_api_key: str | None,
    has_mock_transport: bool,
) -> tuple[str, str | None]:
    """Validate probe URL against SSRF and refuse sending a stored keyring key to an unsaved base_url."""
    explicit_url = requested_base_url.strip() if requested_base_url and requested_base_url.strip() else None
    target_url = explicit_url or saved_base_url
    is_remote = is_request_remote(request)

    try:
        validated_url = validate_probe_target_url(
            target_url,
            is_remote=is_remote,
            resolve_dns=is_remote and not has_mock_transport,
            label="OpenAI-compatible base URL",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"[CLOUD_SSRF_BLOCKED] {exc}") from exc

    supplied_key = (
        requested_api_key.strip() if requested_api_key and requested_api_key.strip() else None
    )
    if supplied_key:
        return validated_url, supplied_key

    if not stored_api_key:
        return validated_url, None

    if explicit_url is not None and (
        _canonicalize_base_url(validated_url) != _canonicalize_base_url(saved_base_url)
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "[CLOUD_BASE_URL_MISMATCH] Refusing to send stored API key to an unsaved base_url. "
                "Save openai_compat_base_url in Settings first or supply api_key in the same request."
            ),
        )

    return validated_url, stored_api_key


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
    _require_admin_request(request)
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub
    use_keyring: bool = bool(getattr(request.app.state, "use_keyring", True))

    payload_dict: dict[str, Any] = {}
    sync_jobs: list[tuple[int, dict[str, Any]]] = []
    try:
        if body.operation_type == "cloud_vlm_tag" and not body.sync_execute:
            return await asyncio.to_thread(
                edits_q.create_cloud_approval_and_jobs_chunked,
                db,
                body,
                data_dir=config.data_dir,
                use_keyring=use_keyring,
            )

        with db.write_tx() as conn:
            if body.user_confirmed:
                dup = edits_q.find_duplicate_active_cloud_job(
                    conn,
                    operation_type=body.operation_type,
                    asset_ids=list(body.asset_ids),
                    instruction_prompt=body.instruction_prompt,
                )
                if dup is not None:
                    raise HTTPException(
                        status_code=409,
                        detail="A cloud edit request is already running for this photo.",
                    )
            approval = edits_q.create_cloud_approval_and_job(
                conn,
                body,
                data_dir=config.data_dir,
                use_keyring=use_keyring,
            )
            if body.sync_execute:
                job_rows = conn.execute(
                    "SELECT id, payload_json FROM jobs WHERE approval_id = ? ORDER BY id ASC",
                    (approval.approval_id,),
                ).fetchall()
                for jrow in job_rows:
                    pdict = json.loads(str(jrow["payload_json"])) if jrow["payload_json"] else {}
                    if body.book_id is not None:
                        pdict.setdefault("book_id", body.book_id)
                    if body.base_asset_id is not None:
                        pdict.setdefault("base_asset_id", body.base_asset_id)
                    if body.operation_type == "cloud_book_curate":
                        pdict.setdefault("pseudonymize_people", body.pseudonymize_people)
                    if body.operation_type in ("cloud_cleanup_nano", "cloud_synthesize_best"):
                        pdict.setdefault("attach_likeness_refs", bool(body.attach_likeness_refs))
                        if body.reference_face_ids is not None:
                            pdict.setdefault("reference_face_ids", list(body.reference_face_ids))
                    sync_jobs.append((int(jrow["id"]), pdict))
                if sync_jobs:
                    payload_dict = sync_jobs[0][1]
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
                detail="Cloud executor is not available yet",
            ) from exc

        transport = getattr(request.app.state, "cloud_transport", None)
        exec_result: dict[str, Any] = {}
        affected_ids: list[int] = []
        jobs_to_run = sync_jobs or [(approval.job_id, payload_dict)]
        for jid, jpayload in jobs_to_run:
            try:
                exec_result = await asyncio.to_thread(
                    execute_cloud_job,
                    db,
                    config,
                    job_id=jid,
                    job_type=body.operation_type,
                    approval_id=approval.approval_id,
                    payload=jpayload,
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
                        (exc.code, str(exc), jid),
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
                        (str(exc), jid),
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
                    (jid,),
                )

            for aid in jpayload.get("asset_ids") or []:
                affected_ids.append(int(aid))

        for aid in dict.fromkeys(affected_ids or list(body.asset_ids)):
            hub.publish("asset_updated", {"id": aid, "asset_id": aid})

        updates: dict[str, Any] = {"status": "consumed"}
        if isinstance(exec_result, dict) and exec_result.get("variant_id") is not None:
            vid = int(exec_result["variant_id"])
            updates["variant_id"] = vid
            updates["variant_url"] = str(exec_result.get("variant_url") or f"/media/variant/{vid}")
            if exec_result.get("width") is not None:
                updates["variant_width"] = int(exec_result["width"])
            if exec_result.get("height") is not None:
                updates["variant_height"] = int(exec_result["height"])

        return approval.model_copy(update=updates)

    return approval


@router.get("/api/cloud/approvals/{approval_id}/result", response_model=CloudApprovalResultResponse)
def get_cloud_approval_result_endpoint(
    request: Request,
    approval_id: int,
) -> CloudApprovalResultResponse:
    """Return status and structured execution result (e.g. cloud_burst_score winner & rationale) for an approval."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        result = edits_q.get_cloud_approval_result(conn, approval_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Cloud approval {approval_id} not found")
    return result


@router.get("/api/cloud/ledger", response_model=CloudSpendSummaryResponse)
def get_cloud_ledger_endpoint(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> CloudSpendSummaryResponse:
    """Return current calendar-month cloud AI spend summary and append-only usage ledger."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        return edits_q.get_cloud_spend_summary(conn, limit=limit)


@router.get("/api/cloud/untagged-count", response_model=UntaggedCountResponse)
def get_cloud_untagged_count_endpoint(
    request: Request,
    year_filter: Annotated[int | None, Query()] = None,
    collection_id: Annotated[int | None, Query()] = None,
) -> UntaggedCountResponse:
    """Return fast count of active photos not yet tagged by Local or Cloud VLM."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        cnt = edits_q.count_untagged_assets(
            conn,
            year_filter=year_filter,
            collection_id=collection_id,
        )
    return UntaggedCountResponse(untagged_count=cnt)


@router.post("/api/cloud/models/refresh")
async def refresh_cloud_models_endpoint(
    request: Request,
    body: CloudProviderModelsPayload | None = None,
) -> dict[str, Any]:
    """Query active (or specified) cloud provider's models endpoint (blocked in offline_mode)."""
    _require_admin_request(request)
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    use_keyring: bool = bool(getattr(request.app.state, "use_keyring", True))

    with db.read_conn() as conn:
        if settings_q.is_offline_mode(conn):
            raise HTTPException(
                status_code=403,
                detail="[CLOUD_OFFLINE] Global Offline Mode is enabled; cannot refresh cloud models.",
            )
        provider = (
            edits_q.normalize_cloud_provider(body.provider)
            if body is not None and body.provider is not None
            else edits_q.get_active_cloud_provider(conn)
        )
        saved_base_url = (
            settings_q.get_setting(
                conn, "openai_compat_base_url", edits_q.DEFAULT_OPENAI_COMPAT_BASE_URL
            )
            or edits_q.DEFAULT_OPENAI_COMPAT_BASE_URL
        ).strip()

    secret_name = edits_q.secret_name_for_provider(provider)
    stored_api_key = get_secret(
        secret_name,
        data_dir=config.data_dir,
        use_keyring=use_keyring,
    )
    transport = getattr(request.app.state, "cloud_transport", None)

    base_url = saved_base_url
    if provider == "openai_compat":
        base_url, api_key = _resolve_openai_compat_probe(
            request,
            requested_base_url=body.base_url if body is not None else None,
            requested_api_key=body.api_key if body is not None else None,
            saved_base_url=saved_base_url,
            stored_api_key=stored_api_key,
            has_mock_transport=transport is not None,
        )
    else:
        api_key = (
            body.api_key.strip()
            if body is not None and body.api_key and body.api_key.strip()
            else stored_api_key
        )

    if not api_key:
        label = edits_q.provider_display_name(provider)
        raise HTTPException(
            status_code=400,
            detail=f"[CLOUD_API_KEY_MISSING] {label} API key is not configured.",
        )

    try:
        from mirrormere.worker.handlers.cloud_gemini import (
            list_cloud_models,
            list_gemini_models,
        )
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="Cloud client is unavailable") from exc

    try:
        if provider == "openai_compat":
            models = await asyncio.to_thread(
                list_cloud_models,
                "openai_compat",
                api_key,
                base_url=base_url,
                transport=transport,
            )
        elif provider == "anthropic":
            models = await asyncio.to_thread(
                list_cloud_models,
                "anthropic",
                api_key,
                transport=transport,
            )
        else:
            models = await asyncio.to_thread(list_gemini_models, api_key, transport=transport)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to list cloud models: {exc}") from exc

    return {"models": models, "provider": provider}


@router.post("/api/settings/secrets/gemini-api-key/test")
async def test_gemini_api_key_endpoint(request: Request) -> dict[str, Any]:
    """Verify the stored Gemini API key without ever returning plaintext (blocked in offline_mode)."""
    _require_admin_request(request)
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


@router.post("/api/settings/secrets/openai-compat-api-key/test")
async def test_openai_compat_api_key_endpoint(
    request: Request,
    body: CloudProviderTestPayload | None = None,
) -> dict[str, Any]:
    """Verify OpenAI-compatible API key against GET <base_url>/models (blocked in offline_mode)."""
    _require_admin_request(request)
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    use_keyring: bool = bool(getattr(request.app.state, "use_keyring", True))

    with db.read_conn() as conn:
        if settings_q.is_offline_mode(conn):
            raise HTTPException(
                status_code=403,
                detail="[CLOUD_OFFLINE] Global Offline Mode is enabled; disable Offline Mode to test API key.",
            )
        saved_base_url = (
            settings_q.get_setting(
                conn, "openai_compat_base_url", edits_q.DEFAULT_OPENAI_COMPAT_BASE_URL
            )
            or edits_q.DEFAULT_OPENAI_COMPAT_BASE_URL
        ).strip()

    stored_api_key = get_secret(
        OPENAI_COMPAT_API_KEY_NAME,
        data_dir=config.data_dir,
        use_keyring=use_keyring,
    )
    transport = getattr(request.app.state, "cloud_transport", None)
    base_url, api_key = _resolve_openai_compat_probe(
        request,
        requested_base_url=body.base_url if body is not None else None,
        requested_api_key=body.api_key if body is not None else None,
        saved_base_url=saved_base_url,
        stored_api_key=stored_api_key,
        has_mock_transport=transport is not None,
    )
    if not api_key:
        return {"valid": False, "message": "OpenAI-compatible API key is not configured."}

    try:
        from mirrormere.worker.handlers.cloud_gemini import test_cloud_api_key
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="Cloud client is unavailable") from exc

    try:
        valid, message = await asyncio.to_thread(
            test_cloud_api_key,
            "openai_compat",
            api_key,
            base_url=base_url,
            transport=transport,
        )
    except ValueError as exc:
        return {"valid": False, "message": str(exc)}
    return {"valid": bool(valid), "message": str(message)}


@router.post("/api/settings/secrets/anthropic-api-key/test")
async def test_anthropic_api_key_endpoint(
    request: Request,
    body: CloudProviderTestPayload | None = None,
) -> dict[str, Any]:
    """Verify the stored (or supplied) Anthropic Claude API key without returning plaintext."""
    _require_admin_request(request)
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    use_keyring: bool = bool(getattr(request.app.state, "use_keyring", True))

    with db.read_conn() as conn:
        if settings_q.is_offline_mode(conn):
            raise HTTPException(
                status_code=403,
                detail="[CLOUD_OFFLINE] Global Offline Mode is enabled; disable Offline Mode to test API key.",
            )

    stored_api_key = get_secret(
        ANTHROPIC_API_KEY_NAME,
        data_dir=config.data_dir,
        use_keyring=use_keyring,
    )
    api_key = (
        body.api_key.strip()
        if body is not None and body.api_key and body.api_key.strip()
        else stored_api_key
    )
    if not api_key:
        return {"valid": False, "message": "Anthropic API key is not configured."}

    try:
        from mirrormere.worker.handlers.cloud_gemini import test_cloud_api_key
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="Cloud client is unavailable") from exc

    transport = getattr(request.app.state, "cloud_transport", None)
    try:
        valid, message = await asyncio.to_thread(
            test_cloud_api_key,
            "anthropic",
            api_key,
            transport=transport,
        )
    except ValueError as exc:
        return {"valid": False, "message": str(exc)}
    return {"valid": bool(valid), "message": str(message)}
