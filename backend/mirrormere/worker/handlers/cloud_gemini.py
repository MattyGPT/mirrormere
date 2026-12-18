"""5-Layer Opt-In Gemini API & Nano Banana 3 cloud worker with strictly EXIF-stripped proxy uploads."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

import pyvips
from PIL import Image

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.edits_cloud import (
    MAX_CLOUD_PROXY_LONG_EDGE,
    CloudGuardrailError,
    create_asset_variant,
    create_edit_proposal,
    mark_approval_consumed,
    record_ai_usage,
    validate_cloud_approval,
)
from mirrormere.models import ParametricRecipe, clamp_ai_parametric_recipe
from mirrormere.secrets import GEMINI_API_KEY_NAME, get_secret
from mirrormere.worker.handlers.proxies import ensure_proxy

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CloudJsonResponse:
    """Normalized JSON response returned by a CloudTransport."""

    data: dict[str, Any]
    input_tokens: int = 0
    output_tokens: int = 0
    http_status: int = 200


@dataclass(frozen=True, slots=True)
class CloudImageResponse:
    """Normalized lossless PNG image response returned by a CloudTransport."""

    png_bytes: bytes
    width: int
    height: int
    input_tokens: int = 0
    output_tokens: int = 0
    image_tokens: int = 0
    http_status: int = 200


class CloudTransport(Protocol):
    """Pluggable Gemini cloud transport (real google-genai SDK or mock test transport)."""

    def generate_json(
        self,
        model_id: str,
        prompt: str,
        images: list[tuple[bytes, str]],
        response_schema: dict[str, Any],
    ) -> CloudJsonResponse: ...

    def generate_image_cleanup(
        self,
        model_id: str,
        instruction: str,
        image_bytes: bytes,
        mime_type: str,
        output_resolution: str,
    ) -> CloudImageResponse: ...

    def list_models(self) -> list[dict[str, Any]]: ...

    def test_key(self) -> tuple[bool, str]: ...


class GoogleGenAITransport:
    """Default cloud transport backed by the official `google-genai` SDK."""

    def __init__(self, api_key: str) -> None:
        if not api_key or not api_key.strip():
            raise CloudGuardrailError("CLOUD_API_KEY_MISSING", "Gemini API key is not configured.")
        self._api_key = api_key.strip()

    def _client(self) -> Any:
        from google import genai

        return genai.Client(api_key=self._api_key)

    def generate_json(
        self,
        model_id: str,
        prompt: str,
        images: list[tuple[bytes, str]],
        response_schema: dict[str, Any],
    ) -> CloudJsonResponse:
        from google.genai import types

        client = self._client()
        contents: list[Any] = [prompt]
        for img_bytes, mime in images:
            contents.append(types.Part.from_bytes(data=img_bytes, mime_type=mime))

        config = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=response_schema,
            temperature=0.2,
        )
        resp = client.models.generate_content(
            model=model_id,
            contents=contents,
            config=config,
        )
        text = getattr(resp, "text", None) or "{}"
        parsed = json.loads(text)
        usage = getattr(resp, "usage_metadata", None)
        in_tok = int(getattr(usage, "prompt_token_count", 0) or 0)
        out_tok = int(getattr(usage, "candidates_token_count", 0) or 0)
        return CloudJsonResponse(
            data=parsed if isinstance(parsed, dict) else {},
            input_tokens=in_tok,
            output_tokens=out_tok,
            http_status=200,
        )

    def generate_image_cleanup(
        self,
        model_id: str,
        instruction: str,
        image_bytes: bytes,
        mime_type: str,
        output_resolution: str,
    ) -> CloudImageResponse:
        from google.genai import types

        client = self._client()
        contents: list[Any] = [
            f"Perform targeted photorealistic cleanup preserving all natural details. "
            f"Target output resolution: {output_resolution}. Instruction: {instruction}",
            types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
        ]
        config = types.GenerateContentConfig(
            response_modalities=["IMAGE"],
        )
        resp = client.models.generate_content(
            model=model_id,
            contents=contents,
            config=config,
        )

        raw_img_bytes: bytes | None = None
        candidates = getattr(resp, "candidates", None) or []
        for cand in candidates:
            content = getattr(cand, "content", None)
            parts = getattr(content, "parts", None) or []
            for part in parts:
                inline = getattr(part, "inline_data", None)
                if inline is not None and getattr(inline, "data", None):
                    raw_img_bytes = bytes(inline.data)
                    break
            if raw_img_bytes is not None:
                break

        if not raw_img_bytes:
            raise RuntimeError(f"Model {model_id} returned no image output")

        # Normalize to lossless PNG
        with Image.open(io.BytesIO(raw_img_bytes)) as im:
            out_buf = io.BytesIO()
            im.save(out_buf, format="PNG")
            png_bytes = out_buf.getvalue()
            w, h = im.size

        usage = getattr(resp, "usage_metadata", None)
        in_tok = int(getattr(usage, "prompt_token_count", 0) or 0)
        out_tok = int(getattr(usage, "candidates_token_count", 0) or 0)
        return CloudImageResponse(
            png_bytes=png_bytes,
            width=int(w),
            height=int(h),
            input_tokens=in_tok,
            output_tokens=out_tok,
            image_tokens=0,
            http_status=200,
        )

    def list_models(self) -> list[dict[str, Any]]:
        client = self._client()
        models: list[dict[str, Any]] = []
        for m in client.models.list():
            name = str(getattr(m, "name", "") or "")
            short_id = name.removeprefix("models/")
            if not short_id:
                continue
            actions = [str(a) for a in (getattr(m, "supported_actions", None) or [])]
            models.append(
                _normalize_model_entry(
                    {
                        "id": short_id,
                        "display_name": str(getattr(m, "display_name", short_id) or short_id),
                        "description": str(getattr(m, "description", "") or ""),
                        "supported_actions": actions,
                    }
                )
            )
        return models

    def test_key(self) -> tuple[bool, str]:
        try:
            client = self._client()
            first = next(iter(client.models.list()), None)
            if first is None:
                return True, "Gemini API key accepted (no models returned)"
            return True, "Gemini API key verified"
        except Exception as exc:
            return False, str(exc)


def test_gemini_api_key(
    api_key: str,
    *,
    transport: CloudTransport | None = None,
) -> tuple[bool, str]:
    """Verify a Gemini API key via transport (exported for `@api-builder`)."""
    t = transport if transport is not None else GoogleGenAITransport(api_key)
    return t.test_key()


# Prevent pytest from collecting this helper when imported into test modules.
test_gemini_api_key.__test__ = False  # type: ignore[attr-defined]


def _normalize_model_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """Ensure every Gemini model entry includes `supports_vision` and `supports_image_gen` booleans."""
    model_id = str(entry.get("id") or "")
    lowered = model_id.lower()
    actions = [str(a).lower() for a in (entry.get("supported_actions") or [])]

    supports_image_gen = entry.get("supports_image_gen")
    if supports_image_gen is None:
        supports_image_gen = (
            "image" in lowered
            or "banana" in lowered
            or "imagen" in lowered
            or any("image" in a or "predict" in a for a in actions)
        )

    supports_vision = entry.get("supports_vision")
    if supports_vision is None:
        is_embedding_only = "embedding" in lowered or "aqa" in lowered
        supports_vision = (not is_embedding_only) and (
            "gemini" in lowered
            or bool(supports_image_gen)
            or any("generatecontent" in a for a in actions)
        )

    return {
        **entry,
        "id": model_id,
        "display_name": str(entry.get("display_name") or model_id),
        "supports_vision": bool(supports_vision),
        "supports_image_gen": bool(supports_image_gen),
    }


def list_gemini_models(
    api_key: str,
    *,
    transport: CloudTransport | None = None,
) -> list[dict[str, Any]]:
    """List available Gemini models via transport (exported for `@api-builder`)."""
    t = transport if transport is not None else GoogleGenAITransport(api_key)
    return [_normalize_model_entry(m) for m in t.list_models()]


def load_stripped_proxy_bytes(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    proxy_tier: str,
    max_long_edge: int,
) -> tuple[bytes, int, int, str]:
    """Load strictly from proxy cache (NEVER originals), clamp <= 2560px, and strip ALL metadata via pyvips."""
    capped_edge = max(64, min(int(max_long_edge), MAX_CLOUD_PROXY_LONG_EDGE))
    proxy_path = ensure_proxy(db, config, asset_id, proxy_tier)
    img = pyvips.Image.thumbnail(
        str(proxy_path),
        capped_edge,
        size=pyvips.enums.Size.DOWN,
        linear=False,
    )
    if img.interpretation != "srgb":
        with contextlib.suppress(Exception):
            img = img.colourspace("srgb")
    if img.bands == 4:
        img = img.flatten(background=[0, 0, 0])
    # strip=True guarantees 0 EXIF, 0 GPS, 0 IPTC, 0 XMP, and 0 ICC metadata bytes
    jpeg_bytes: bytes = img.write_to_buffer(".jpg", Q=88, strip=True)
    return jpeg_bytes, int(img.width), int(img.height), "image/jpeg"


def _write_variant_png_atomic(
    config: BootstrapConfig,
    png_bytes: bytes,
) -> tuple[str, Path, int, int, int, str]:
    """Validate/normalize lossless PNG bytes and write atomically under DATA_DIR/variants/<shard>/<uuid>.png."""
    with Image.open(io.BytesIO(png_bytes)) as im:
        width, height = im.size
        if im.format != "PNG":
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            final_bytes = buf.getvalue()
        else:
            final_bytes = png_bytes

    variant_uuid = uuid.uuid4().hex
    shard = variant_uuid[:2]
    rel_path = f"{shard}/{variant_uuid}.png"
    target = config.variants_dir / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".tmp.{variant_uuid}.{os.getpid()}.{threading.get_ident()}.png"
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(final_bytes)
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise

    digest = hashlib.sha256(final_bytes).hexdigest()
    return rel_path, target, int(width), int(height), len(final_bytes), digest


_BURST_SCORE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["best_asset_id", "pick_reason"],
    "properties": {
        "best_asset_id": {"type": "integer"},
        "pick_reason": {"type": "string"},
        "frame_scores": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "asset_id": {"type": "integer"},
                    "score": {"type": "number"},
                    "notes": {"type": "string"},
                },
            },
        },
    },
}

_EDIT_PROPOSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["title", "rationale", "recipe"],
    "properties": {
        "title": {"type": "string"},
        "rationale": {"type": "string"},
        "recipe": {
            "type": "object",
            "properties": {
                "crop_x": {"type": "number"},
                "crop_y": {"type": "number"},
                "crop_w": {"type": "number"},
                "crop_h": {"type": "number"},
                "straighten_deg": {"type": "number"},
                "exposure_ev": {"type": "number"},
                "contrast": {"type": "number"},
                "highlights": {"type": "number"},
                "shadows": {"type": "number"},
                "whites": {"type": "number"},
                "blacks": {"type": "number"},
                "temp_shift": {"type": "number"},
                "tint": {"type": "number"},
                "vibrance": {"type": "number"},
                "saturation": {"type": "number"},
                "clarity": {"type": "number"},
            },
        },
        "cleanup_suggestions": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["title", "instruction"],
                "properties": {
                    "title": {"type": "string"},
                    "rationale": {"type": "string"},
                    "instruction": {"type": "string"},
                    "target_bbox": {
                        "type": "array",
                        "items": {"type": "number"},
                    },
                },
            },
        },
    },
}


def execute_cloud_job(
    db: Database,
    config: BootstrapConfig,
    *,
    job_id: int | None,
    job_type: str,
    approval_id: int | None,
    payload: dict[str, Any],
    transport: CloudTransport | None = None,
    now_utc: datetime | None = None,
    use_keyring: bool = True,
) -> dict[str, Any]:
    """Execute an explicitly approved cloud_optin job with 5-layer guardrail verification & ledger audit."""
    raw_asset_ids = payload.get("asset_ids")
    if isinstance(raw_asset_ids, list) and raw_asset_ids:
        asset_ids = [int(x) for x in raw_asset_ids]
    elif payload.get("asset_id") is not None:
        asset_ids = [int(payload["asset_id"])]
    else:
        asset_ids = []

    # Layer 1–4: Re-validate offline_mode, approval existence/expiry/allowlist, proxy cap, & live budget
    guardrail_err: CloudGuardrailError | None = None
    with db.write_tx() as wconn:
        ok, block_reason, approval = validate_cloud_approval(
            wconn, approval_id, asset_ids, now_utc=now_utc
        )
        if not ok:
            # Verify FK existence before writing audit row so tampered/deleted IDs never break logging
            valid_fk_approval_id: int | None = None
            if approval_id is not None:
                exists = wconn.execute(
                    "SELECT id FROM ai_approvals WHERE id = ?",
                    (approval_id,),
                ).fetchone()
                if exists is not None:
                    valid_fk_approval_id = int(exists["id"])

            valid_fk_asset_id: int | None = None
            if asset_ids:
                a_exists = wconn.execute(
                    "SELECT id FROM assets WHERE id = ?",
                    (asset_ids[0],),
                ).fetchone()
                if a_exists is not None:
                    valid_fk_asset_id = int(a_exists["id"])

            valid_fk_job_id: int | None = None
            if job_id is not None:
                j_exists = wconn.execute(
                    "SELECT id FROM jobs WHERE id = ?",
                    (job_id,),
                ).fetchone()
                if j_exists is not None:
                    valid_fk_job_id = int(j_exists["id"])

            ledger_status = block_reason or "blocked_unapproved"
            if valid_fk_approval_id is None:
                ledger_status = "blocked_unapproved"

            record_ai_usage(
                wconn,
                approval_id=valid_fk_approval_id,
                asset_id=valid_fk_asset_id,
                job_id=valid_fk_job_id,
                provider="gemini",
                model_id=str(
                    (approval or {}).get("model_id")
                    or payload.get("model_id")
                    or "gemini-4-neon"
                ),
                operation_type=job_type,
                status=ledger_status,  # type: ignore[arg-type]
                estimated_cost_usd=0.0,
                error_message=f"Cloud guardrail blocked execution ({block_reason})",
            )
            guardrail_err = CloudGuardrailError(
                (block_reason or "blocked_unapproved").upper(),
                f"Cloud job refused by worker guardrail: {block_reason}",
            )

    if guardrail_err is not None:
        raise guardrail_err

    assert approval is not None and approval_id is not None
    model_id = str(approval["model_id"])
    proxy_tier = str(approval["proxy_tier"])
    max_edge = min(int(approval["max_proxy_long_edge"]), MAX_CLOUD_PROXY_LONG_EDGE)
    est_cost = float(approval["estimated_cost_usd"])

    # Resolve transport (injectable mock or real google-genai with write-only secret)
    active_transport = transport
    if active_transport is None:
        api_key = get_secret(
            GEMINI_API_KEY_NAME,
            data_dir=config.data_dir,
            use_keyring=use_keyring,
        )
        if not api_key:
            with db.write_tx() as wconn:
                record_ai_usage(
                    wconn,
                    approval_id=approval_id,
                    asset_id=asset_ids[0] if asset_ids else None,
                    job_id=job_id,
                    provider="gemini",
                    model_id=model_id,
                    operation_type=job_type,
                    status="blocked_unapproved",
                    estimated_cost_usd=0.0,
                    error_message="Gemini API key not configured",
                )
            raise CloudGuardrailError("CLOUD_API_KEY_MISSING", "Gemini API key is not configured.")
        active_transport = GoogleGenAITransport(api_key)

    # Layer 5: Load strictly EXIF/GPS-stripped resized proxies (NEVER originals)
    proxy_blobs: list[tuple[int, bytes, int, int, str]] = []
    for aid in asset_ids:
        img_bytes, pw, ph, mime = load_stripped_proxy_bytes(
            db,
            config,
            aid,
            proxy_tier=proxy_tier,
            max_long_edge=max_edge,
        )
        proxy_blobs.append((aid, img_bytes, pw, ph, mime))

    total_proxy_bytes = sum(len(b[1]) for b in proxy_blobs)
    first_w = proxy_blobs[0][2] if proxy_blobs else None
    first_h = proxy_blobs[0][3] if proxy_blobs else None

    t0 = time.monotonic()
    try:
        if job_type == "cloud_burst_score":
            burst_group_id = payload.get("burst_group_id")
            prompt = (
                "Evaluate these burst frames for sharpness, eyes open, expression, and composition. "
                f"Candidate asset_ids in order: {asset_ids}. "
                "Return JSON choosing the single best_asset_id from the candidate list and a concise pick_reason."
            )
            resp = active_transport.generate_json(
                model_id,
                prompt,
                [(b[1], b[4]) for b in proxy_blobs],
                _BURST_SCORE_SCHEMA,
            )
            latency_ms = int((time.monotonic() - t0) * 1000)

            raw_best = resp.data.get("best_asset_id")
            best_asset_id = int(raw_best) if raw_best is not None else asset_ids[0]
            if best_asset_id not in set(asset_ids):
                best_asset_id = asset_ids[0]
            pick_reason = str(resp.data.get("pick_reason") or "Selected by Gemini burst critique")

            with db.write_tx() as wconn:
                target_bg_id = int(burst_group_id) if burst_group_id is not None else None
                if target_bg_id is None:
                    row = wconn.execute(
                        "SELECT burst_group_id FROM assets WHERE id = ? AND burst_group_id IS NOT NULL",
                        (best_asset_id,),
                    ).fetchone()
                    if row is not None:
                        target_bg_id = int(row["burst_group_id"])

                if target_bg_id is not None:
                    # Verify winner actually belongs to this burst group
                    member = wconn.execute(
                        "SELECT id FROM assets WHERE id = ? AND burst_group_id = ?",
                        (best_asset_id, target_bg_id),
                    ).fetchone()
                    if member is not None:
                        wconn.execute(
                            """
                            UPDATE burst_groups
                            SET best_asset_id = ?,
                                representative_asset_id = ?,
                                selection_source = 'gemini_burst_score',
                                gemini_rationale = ?,
                                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                            WHERE id = ?
                            """,
                            (best_asset_id, best_asset_id, pick_reason[:1000], target_bg_id),
                        )

                ledger_id = record_ai_usage(
                    wconn,
                    approval_id=approval_id,
                    asset_id=best_asset_id,
                    job_id=job_id,
                    provider="gemini",
                    model_id=model_id,
                    operation_type=job_type,
                    proxy_width=first_w,
                    proxy_height=first_h,
                    proxy_bytes=total_proxy_bytes,
                    input_tokens=resp.input_tokens,
                    output_tokens=resp.output_tokens,
                    estimated_cost_usd=est_cost,
                    latency_ms=latency_ms,
                    http_status=resp.http_status,
                    status="succeeded",
                )
                mark_approval_consumed(wconn, approval_id)

            return {
                "operation_type": job_type,
                "burst_group_id": target_bg_id,
                "best_asset_id": best_asset_id,
                "pick_reason": pick_reason,
                "usage_ledger_id": ledger_id,
            }

        if job_type == "cloud_edit_propose":
            target_asset_id = asset_ids[0]
            user_hint = str(payload.get("instruction") or "").strip()
            prompt = (
                "You are a restrained editorial photo finisher. Propose tasteful, subtle parametric adjustments "
                "(exposure_ev within [-1.5, 1.5], contrast/vibrance/saturation within [-35, 35], "
                "highlights/shadows within [-50, 50], straighten_deg within [-10, 10]) and optional "
                "distraction cleanup suggestions (e.g., power lines, trash bin). Never over-process."
            )
            if user_hint:
                prompt += f" User note: {user_hint}"

            resp = active_transport.generate_json(
                model_id,
                prompt,
                [(proxy_blobs[0][1], proxy_blobs[0][4])],
                _EDIT_PROPOSE_SCHEMA,
            )
            latency_ms = int((time.monotonic() - t0) * 1000)

            raw_recipe = resp.data.get("recipe")
            recipe_dict = raw_recipe if isinstance(raw_recipe, dict) else {}
            # Sanitize numeric values into ParametricRecipe bounds, then apply strict AI clamping!
            clamped_recipe = _parse_and_clamp_recipe(recipe_dict)

            title = str(resp.data.get("title") or "Tasteful Editorial Balance")[:120]
            rationale = str(resp.data.get("rationale") or "")[:1000] or None

            proposal_ids: list[int] = []
            with db.write_tx() as wconn:
                p1 = create_edit_proposal(
                    wconn,
                    asset_id=target_asset_id,
                    track="parametric",
                    source="gemini",
                    title=title,
                    rationale=rationale,
                    approval_id=approval_id,
                    recipe=clamped_recipe,
                )
                proposal_ids.append(p1.id)

                raw_cleanups = resp.data.get("cleanup_suggestions")
                if isinstance(raw_cleanups, list):
                    for item in raw_cleanups[:3]:
                        if not isinstance(item, dict) or not item.get("instruction"):
                            continue
                        p2 = create_edit_proposal(
                            wconn,
                            asset_id=target_asset_id,
                            track="generative_cleanup",
                            source="gemini",
                            title=str(item.get("title") or "Remove Distraction")[:120],
                            rationale=str(item.get("rationale") or "")[:500] or None,
                            approval_id=approval_id,
                            cleanup_instruction=str(item["instruction"])[:500],
                            target_bbox=item.get("target_bbox"),
                        )
                        proposal_ids.append(p2.id)

                ledger_id = record_ai_usage(
                    wconn,
                    approval_id=approval_id,
                    asset_id=target_asset_id,
                    job_id=job_id,
                    provider="gemini",
                    model_id=model_id,
                    operation_type=job_type,
                    proxy_width=first_w,
                    proxy_height=first_h,
                    proxy_bytes=total_proxy_bytes,
                    input_tokens=resp.input_tokens,
                    output_tokens=resp.output_tokens,
                    estimated_cost_usd=est_cost,
                    latency_ms=latency_ms,
                    http_status=resp.http_status,
                    status="succeeded",
                )
                mark_approval_consumed(wconn, approval_id)

            return {
                "operation_type": job_type,
                "asset_id": target_asset_id,
                "proposal_ids": proposal_ids,
                "usage_ledger_id": ledger_id,
            }

        if job_type == "cloud_cleanup_nano":
            target_asset_id = asset_ids[0]
            instruction = str(payload.get("instruction") or "Remove distracting background clutter").strip()
            output_resolution = str(payload.get("output_resolution") or ("2K" if proxy_tier == "loupe_2560" else "1K"))
            proposal_id = int(payload["proposal_id"]) if payload.get("proposal_id") is not None else None

            img_resp = active_transport.generate_image_cleanup(
                model_id,
                instruction,
                proxy_blobs[0][1],
                proxy_blobs[0][4],
                output_resolution,
            )
            latency_ms = int((time.monotonic() - t0) * 1000)

            rel_path, target_path, w_out, h_out, byte_size, digest = _write_variant_png_atomic(
                config, img_resp.png_bytes
            )

            with db.write_tx() as wconn:
                ledger_id = record_ai_usage(
                    wconn,
                    approval_id=approval_id,
                    asset_id=target_asset_id,
                    job_id=job_id,
                    provider="gemini",
                    model_id=model_id,
                    operation_type=job_type,
                    proxy_width=first_w,
                    proxy_height=first_h,
                    proxy_bytes=total_proxy_bytes,
                    input_tokens=img_resp.input_tokens,
                    output_tokens=img_resp.output_tokens,
                    image_tokens=img_resp.image_tokens,
                    estimated_cost_usd=est_cost,
                    latency_ms=latency_ms,
                    http_status=img_resp.http_status,
                    status="succeeded",
                )
                variant = create_asset_variant(
                    wconn,
                    asset_id=target_asset_id,
                    variant_type="generative_cleanup",
                    rel_path=rel_path,
                    width=w_out,
                    height=h_out,
                    byte_size=byte_size,
                    sha256=digest,
                    fmt="png",
                    proposal_id=proposal_id,
                    approval_id=approval_id,
                    usage_ledger_id=ledger_id,
                    model_id=model_id,
                    prompt_text=instruction,
                    status="accepted",
                    is_active=True,
                )
                mark_approval_consumed(wconn, approval_id)

            return {
                "operation_type": job_type,
                "asset_id": target_asset_id,
                "variant_id": variant.id,
                "variant_path": str(target_path),
                "usage_ledger_id": ledger_id,
            }

        raise ValueError(f"Unsupported cloud operation_type: {job_type!r}")
    except CloudGuardrailError:
        raise
    except Exception as exc:
        latency_ms = int((time.monotonic() - t0) * 1000)
        with db.write_tx() as wconn:
            record_ai_usage(
                wconn,
                approval_id=approval_id,
                asset_id=asset_ids[0] if asset_ids else None,
                job_id=job_id,
                provider="gemini",
                model_id=model_id,
                operation_type=job_type,
                proxy_width=first_w,
                proxy_height=first_h,
                proxy_bytes=total_proxy_bytes,
                estimated_cost_usd=0.0,
                latency_ms=latency_ms,
                status="failed",
                error_message=str(exc)[:500],
            )
        raise


def _parse_and_clamp_recipe(raw: dict[str, Any]) -> ParametricRecipe:
    """Safely parse potentially out-of-range LLM numbers and apply restrained AI clamping."""

    def _f(key: str, lo: float, hi: float, default: float = 0.0) -> float:
        val = raw.get(key, default)
        try:
            f = float(val)
        except (TypeError, ValueError):
            f = default
        return max(lo, min(hi, f))

    cx = _f("crop_x", 0.0, 0.9, 0.0)
    cy = _f("crop_y", 0.0, 0.9, 0.0)
    cw = _f("crop_w", 0.1, 1.0 - cx, 1.0 - cx)
    ch = _f("crop_h", 0.1, 1.0 - cy, 1.0 - cy)

    temp_k_raw = raw.get("temperature_k")
    temp_k: int | None = None
    if temp_k_raw is not None:
        with contextlib.suppress(TypeError, ValueError):
            temp_k = max(2000, min(12000, int(round(float(temp_k_raw)))))

    base = ParametricRecipe(
        crop_x=cx,
        crop_y=cy,
        crop_w=cw,
        crop_h=ch,
        straighten_deg=_f("straighten_deg", -45.0, 45.0, 0.0),
        exposure_ev=_f("exposure_ev", -4.0, 4.0, 0.0),
        contrast=_f("contrast", -100.0, 100.0, 0.0),
        highlights=_f("highlights", -100.0, 100.0, 0.0),
        shadows=_f("shadows", -100.0, 100.0, 0.0),
        whites=_f("whites", -100.0, 100.0, 0.0),
        blacks=_f("blacks", -100.0, 100.0, 0.0),
        temperature_k=temp_k,
        temp_shift=_f("temp_shift", -100.0, 100.0, 0.0),
        tint=_f("tint", -100.0, 100.0, 0.0),
        vibrance=_f("vibrance", -100.0, 100.0, 0.0),
        saturation=_f("saturation", -100.0, 100.0, 0.0),
        clarity=_f("clarity", -100.0, 100.0, 0.0),
    )
    return clamp_ai_parametric_recipe(base)
