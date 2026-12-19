"""Sprint 2B REST routes: Video Analyze/Transcribe, Film LUTs, Local AI Masking & Ask Mirrormere."""

from __future__ import annotations

import asyncio
import inspect
import json
from email.parser import BytesParser
from email.policy import default as email_policy_default
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError

from mirrormere.api.events import EventHub
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import video_intel as video_intel_q
from mirrormere.db.queries.edits_cloud import CloudGuardrailError
from mirrormere.models import (
    AskRequest,
    AskResponse,
    AssetMaskOut,
    LutInfoOut,
    LutListResponse,
    MaskType,
    VideoTranscriptSegmentOut,
)

router = APIRouter(tags=["creative-ask"])

MAX_LUT_UPLOAD_BYTES = 16 * 1024 * 1024  # 16 MiB safety cap for .cube uploads

_FORBIDDEN_GUARDRAIL_CODES = frozenset(
    {
        "cloud_offline",
        "cloud_not_confirmed",
        "cloud_budget_exceeded",
        "cloud_proxy_cap_exceeded",
        "cloud_unapproved",
        "blocked_offline",
        "blocked_budget",
        "blocked_unapproved",
    }
)


class VideoAnalyzeResponse(BaseModel):
    keyframes_count: int
    sprite_url: str | None = None


class VideoTranscribeResponse(BaseModel):
    segments_count: int
    transcript_segments: list[VideoTranscriptSegmentOut] = Field(default_factory=list)


class LutUploadJsonRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    cube_text: str = Field(min_length=1)


def _raise_for_guardrail(exc: CloudGuardrailError) -> None:
    code = exc.code.strip().lower()
    status_code = 403 if (code in _FORBIDDEN_GUARDRAIL_CODES or code.startswith("blocked_")) else 400
    raise HTTPException(status_code=status_code, detail=f"[{exc.code}] {exc}") from exc


def _raise_for_value_error(exc: ValueError) -> None:
    msg = str(exc)
    if "not found" in msg.lower():
        raise HTTPException(status_code=404, detail=msg) from exc
    raise HTTPException(status_code=400, detail=msg) from exc


def _require_video_asset(db: Database, asset_id: int) -> None:
    with db.read_conn() as conn:
        row = conn.execute(
            "SELECT id, media_type FROM assets WHERE id = ?",
            (asset_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")
    if str(row["media_type"]) != "video":
        raise HTTPException(
            status_code=400,
            detail=f"Asset {asset_id} is not a video (media_type={row['media_type']!r})",
        )


def _parse_multipart_lut_upload(content_type: str, body: bytes) -> tuple[str, str]:
    """Parse multipart/form-data .cube upload using stdlib email parser (no extra deps)."""
    try:
        header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
    except UnicodeEncodeError as exc:
        raise HTTPException(status_code=422, detail="Invalid Content-Type header") from exc

    msg = BytesParser(policy=email_policy_default).parsebytes(header + body)
    if not msg.is_multipart():
        raise HTTPException(status_code=422, detail="Invalid multipart/form-data payload")

    name_val: str | None = None
    cube_text: str | None = None
    filename_fallback: str | None = None

    for part in msg.iter_parts():
        field_name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        raw_payload = part.get_payload(decode=True)
        if raw_payload is None:
            continue
        try:
            text_val = raw_payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPException(status_code=422, detail="LUT file must be valid UTF-8 text") from exc

        if field_name == "name" and not filename:
            cleaned = text_val.strip()
            if cleaned:
                name_val = cleaned
        elif field_name == "cube_text" and not filename:
            cube_text = text_val
        elif filename or field_name in ("file", "lut", "cube"):
            cube_text = text_val
            if filename:
                stem = Path(filename).stem.strip()
                if stem:
                    filename_fallback = stem

    resolved_name = (name_val or filename_fallback or "").strip()
    if not resolved_name:
        raise HTTPException(
            status_code=422,
            detail="Missing LUT name (provide 'name' field or upload a named .cube file)",
        )
    if not cube_text or not cube_text.strip():
        raise HTTPException(
            status_code=422,
            detail="Missing .cube LUT content (provide 'file' upload or 'cube_text' field)",
        )
    return resolved_name[:120], cube_text


# ============================================================================
# T2.2 Video Intelligence: Keyframes/Sprite Analysis & Audio Transcription
# ============================================================================


@router.post("/api/assets/{asset_id}/video/analyze", response_model=VideoAnalyzeResponse)
async def analyze_video_endpoint(request: Request, asset_id: int) -> VideoAnalyzeResponse:
    """Extract scene keyframes, 512-d embeddings, and hover-scrub sprite sheet for a video."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    _require_video_asset(db, asset_id)

    try:
        from mirrormere.worker.handlers.video_intel import process_video_keyframes
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Video keyframe analyzer unavailable: {exc}",
        ) from exc

    image_embedder: Any = getattr(request.app.state, "visual_image_embedder", None)
    try:
        result = await asyncio.to_thread(
            process_video_keyframes,
            db,
            config,
            asset_id,
            image_embedder=image_embedder,
        )
    except (LookupError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover

    keyframes_count: int | None = None
    sprite_url: str | None = None
    if isinstance(result, dict):
        if result.get("keyframes_count") is not None:
            keyframes_count = int(result["keyframes_count"])
        elif isinstance(result.get("keyframes"), list):
            keyframes_count = len(result["keyframes"])
        if result.get("sprite_url") is not None:
            sprite_url = str(result["sprite_url"])

    if keyframes_count is None or sprite_url is None:
        with db.read_conn() as conn:
            intel = video_intel_q.get_video_intelligence(conn, asset_id)
            if keyframes_count is None:
                keyframes_count = len(intel.keyframes)
            if sprite_url is None and intel.sprite_url is not None:
                sprite_url = f"/media/video-sprite/{asset_id}"

    hub.publish(
        "asset_updated",
        {
            "id": asset_id,
            "asset_id": asset_id,
            "keyframes_count": keyframes_count,
            "video_sprite_url": sprite_url,
        },
    )
    return VideoAnalyzeResponse(keyframes_count=keyframes_count, sprite_url=sprite_url)


@router.post("/api/assets/{asset_id}/video/transcribe", response_model=VideoTranscribeResponse)
async def transcribe_video_endpoint(request: Request, asset_id: int) -> VideoTranscribeResponse:
    """Run local CPU speech transcription for a video and sync timestamped FTS5 transcript."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    _require_video_asset(db, asset_id)

    try:
        from mirrormere.worker.handlers.video_intel import process_video_transcribe
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Video transcription handler unavailable: {exc}",
        ) from exc

    transcriber: Any = getattr(request.app.state, "video_transcriber", None)
    try:
        result = await asyncio.to_thread(
            process_video_transcribe,
            db,
            config,
            asset_id,
            transcriber=transcriber,
        )
    except (LookupError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover

    if isinstance(result, dict) and "transcript_segments" in result:
        raw_segments = result["transcript_segments"]
    else:
        raw_segments = result

    segments = [
        seg if isinstance(seg, VideoTranscriptSegmentOut) else VideoTranscriptSegmentOut.model_validate(seg)
        for seg in (raw_segments or [])
    ]

    hub.publish(
        "asset_updated",
        {
            "id": asset_id,
            "asset_id": asset_id,
            "transcript_segments_count": len(segments),
        },
    )
    return VideoTranscribeResponse(
        segments_count=len(segments),
        transcript_segments=segments,
    )


# ============================================================================
# T1.3 Film LUTs: Built-in Looks & Custom Adobe .cube Upload
# ============================================================================


@router.get("/api/luts", response_model=LutListResponse)
async def list_luts_endpoint(request: Request) -> LutListResponse:
    """List built-in procedural film looks and user-uploaded .cube 3D LUTs."""
    config: BootstrapConfig = request.app.state.config
    try:
        from mirrormere.worker.handlers.luts import list_available_luts
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Film LUT catalog handler unavailable: {exc}",
        ) from exc

    items = await asyncio.to_thread(list_available_luts, config.data_dir)
    return LutListResponse(items=items)


@router.post("/api/luts/upload", response_model=LutInfoOut)
async def upload_lut_endpoint(request: Request) -> LutInfoOut:
    """Validate and save a custom Adobe .cube 3D LUT (accepts JSON or multipart file upload)."""
    config: BootstrapConfig = request.app.state.config

    raw_body = await request.body()
    if len(raw_body) > MAX_LUT_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Uploaded .cube LUT exceeds 16 MiB limit")

    content_type = request.headers.get("content-type", "")
    if "multipart/form-data" in content_type.lower():
        name, cube_text = _parse_multipart_lut_upload(content_type, raw_body)
    else:
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=422, detail=f"Invalid JSON payload: {exc}") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=422, detail="Expected JSON object with name and cube_text")
        try:
            parsed = LutUploadJsonRequest.model_validate(payload)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.errors()) from exc
        name = parsed.name.strip()
        cube_text = parsed.cube_text
        if not name or not cube_text.strip():
            raise HTTPException(status_code=422, detail="Both name and cube_text must be non-empty")

    try:
        from mirrormere.worker.handlers.luts import save_custom_lut
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Film LUT storage handler unavailable: {exc}",
        ) from exc

    try:
        return await asyncio.to_thread(save_custom_lut, config.data_dir, name, cube_text)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


# ============================================================================
# T2.4 On-Demand Local AI Masking (CPU, 0 MiB VRAM)
# ============================================================================


@router.post("/api/assets/{asset_id}/masks/{mask_type}", response_model=AssetMaskOut)
async def generate_asset_mask_endpoint(
    request: Request,
    asset_id: int,
    mask_type: MaskType,
) -> AssetMaskOut:
    """Generate (or regenerate) a local CPU 8-bit alpha matte mask for an asset."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    hub: EventHub = request.app.state.event_hub

    with db.read_conn() as conn:
        exists = conn.execute("SELECT id FROM assets WHERE id = ?", (asset_id,)).fetchone()
    if exists is None:
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")

    try:
        from mirrormere.worker.handlers.masking import generate_asset_mask
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Local masking handler unavailable: {exc}",
        ) from exc

    mask_engine: Any = getattr(request.app.state, "mask_engine", None)
    try:
        result = await asyncio.to_thread(
            generate_asset_mask,
            db,
            config,
            asset_id,
            mask_type,
            mask_engine=mask_engine,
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
            "mask_type": mask_type,
            "mask_url": result.mask_url,
        },
    )
    return result


# ============================================================================
# T2.3 "Ask Mirrormere" Conversational Curation Agent
# ============================================================================


@router.post("/api/ask", response_model=AskResponse)
async def ask_mirrormere_endpoint(request: Request, body: AskRequest) -> AskResponse:
    """Answer natural-language library curation queries (local by default; opt-in cloud guarded)."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config

    try:
        from mirrormere.worker.handlers.ask_agent import run_ask_agent
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Ask Mirrormere agent handler unavailable: {exc}",
        ) from exc

    kwargs: dict[str, Any] = {
        "cloud_transport": getattr(request.app.state, "cloud_transport", None),
        "query_embedder": getattr(request.app.state, "query_embedder", None),
        "visual_query_embedder": getattr(request.app.state, "visual_query_embedder", None),
    }
    try:
        sig = inspect.signature(run_ask_agent)
        if "use_keyring" in sig.parameters:
            kwargs["use_keyring"] = bool(getattr(request.app.state, "use_keyring", True))
    except (TypeError, ValueError):
        pass

    try:
        return await asyncio.to_thread(
            run_ask_agent,
            db,
            config,
            body,
            **kwargs,
        )
    except CloudGuardrailError as exc:
        _raise_for_guardrail(exc)
        raise  # pragma: no cover
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
