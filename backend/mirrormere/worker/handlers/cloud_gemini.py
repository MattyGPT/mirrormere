"""5-Layer Opt-In Gemini API & Nano Banana 3 cloud worker with strictly EXIF-stripped proxy uploads."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import inspect
import io
import json
import logging
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx
import pyvips
from PIL import Image

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.assets import sync_asset_search_doc
from mirrormere.db.queries.books import replace_book_spreads_from_curation
from mirrormere.db.queries.edits_cloud import (
    DEFAULT_ANTHROPIC_BASE_URL,
    DEFAULT_OPENAI_COMPAT_BASE_URL,
    MAX_CLOUD_BOOK_CURATE_CANDIDATES,
    MAX_CLOUD_PROXY_LONG_EDGE,
    CloudGuardrailError,
    compute_cloud_text_cost_usd,
    create_asset_variant,
    create_edit_proposal,
    mark_approval_consumed,
    normalize_cloud_provider,
    provider_display_name,
    record_ai_usage,
    secret_name_for_provider,
    validate_cloud_approval,
)
from mirrormere.db.queries.faces import (
    resolve_likeness_references_by_face_ids,
    select_likeness_references,
)
from mirrormere.db.queries.jobs import enqueue_job
from mirrormere.db.queries.settings import get_setting
from mirrormere.models import (
    ParametricRecipe,
    VlmPhotoAnalysis,
    clamp_ai_parametric_recipe,
)
from mirrormere.secrets import (
    get_secret,
)
from mirrormere.worker.handlers.faces import ensure_face_crop
from mirrormere.worker.handlers.luts import list_available_luts
from mirrormere.worker.handlers.pets import is_pet_tag_list
from mirrormere.worker.handlers.proxies import ensure_proxy
from mirrormere.worker.handlers.taste_profile import compute_taste_profile
from mirrormere.worker.handlers.vlm_local import (
    _build_inferred_display_path,
    _extract_json_content,
    _read_setting_with_aliases,
)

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
        reference_images: list[tuple[bytes, str]] | None = None,
    ) -> CloudImageResponse: ...

    def generate_image_synthesis(
        self,
        *,
        model_id: str,
        instruction: str,
        images: list[tuple[bytes, str]],
        output_resolution: str = "2K",
        reference_images: list[tuple[bytes, str]] | None = None,
    ) -> CloudImageResponse: ...

    def list_models(self) -> list[dict[str, Any]]: ...

    def test_key(self) -> tuple[bool, str]: ...


def _coerce_json_object(parsed: Any, *, provider_label: str, _depth: int = 0) -> dict[str, Any]:
    """Coerce a parsed JSON payload into a dict, unwrapping 1-element [dict] or one double-encoded string."""
    if isinstance(parsed, dict):
        return parsed
    if isinstance(parsed, list) and len(parsed) == 1 and isinstance(parsed[0], dict):
        return parsed[0]
    if isinstance(parsed, str) and _depth == 0:
        try:
            decoded = json.loads(parsed)
        except ValueError as exc:
            raise ValueError(
                f"{provider_label} JSON response must be a JSON object (got {type(parsed).__name__})"
            ) from exc
        return _coerce_json_object(decoded, provider_label=provider_label, _depth=1)
    raise ValueError(
        f"{provider_label} JSON response must be a JSON object (got {type(parsed).__name__})"
    )


_VALID_IMAGE_SIZES = frozenset({"1K", "2K", "4K"})


def _normalize_image_size(output_resolution: str | None) -> str | None:
    """Normalize requested Nano Banana output resolution into a valid Gemini ImageConfig image_size."""
    if not output_resolution:
        return None
    cleaned = str(output_resolution).strip().upper()
    return cleaned if cleaned in _VALID_IMAGE_SIZES else None


def _build_image_generation_config(
    types_mod: Any,
    output_resolution: str | None,
    *,
    include_image_config: bool = True,
) -> Any:
    """Build GenerateContentConfig requesting IMAGE output and optional ImageConfig(image_size=...)."""
    normalized_res = _normalize_image_size(output_resolution)
    if include_image_config and normalized_res and hasattr(types_mod, "ImageConfig"):
        try:
            return types_mod.GenerateContentConfig(
                response_modalities=["IMAGE"],
                image_config=types_mod.ImageConfig(image_size=normalized_res),
            )
        except (TypeError, ValueError) as exc:
            logger.warning(
                "Falling back to GenerateContentConfig without image_config for size=%s: %s",
                normalized_res,
                exc,
            )
    return types_mod.GenerateContentConfig(
        response_modalities=["IMAGE"],
    )


def _is_image_config_rejection_error(exc: Exception) -> bool:
    """Return True when an API 400 error specifically rejects image_config / image_size."""
    msg = str(exc).lower()
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    is_400 = (
        code == 400
        or "400" in msg
        or "invalid_argument" in msg
        or "invalid argument" in msg
    )
    mentions_image_param = any(
        token in msg for token in ("image_config", "image_size", "imageconfig", "imagesize")
    )
    return is_400 and mentions_image_param


def _generate_image_with_config(
    client: Any,
    types_mod: Any,
    *,
    model_id: str,
    contents: list[Any],
    output_resolution: str | None,
) -> Any:
    """Call models.generate_content with ImageConfig(image_size=...), retrying once without it on 400 rejection."""
    config = _build_image_generation_config(types_mod, output_resolution)
    has_image_config = getattr(config, "image_config", None) is not None
    try:
        return client.models.generate_content(
            model=model_id,
            contents=contents,
            config=config,
        )
    except Exception as exc:
        if has_image_config and _is_image_config_rejection_error(exc):
            logger.warning(
                "Model %s rejected image_config/image_size (%s); retrying without image_config",
                model_id,
                exc,
            )
            fallback_config = _build_image_generation_config(
                types_mod, output_resolution, include_image_config=False
            )
            return client.models.generate_content(
                model=model_id,
                contents=contents,
                config=fallback_config,
            )
        raise


def _persist_job_cloud_result(
    wconn: Any,
    *,
    job_id: int | None,
    approval_id: int,
    cloud_result: dict[str, Any],
) -> None:
    """Merge structured `cloud_result` onto the approval's job `payload_json`."""
    target_job_id = job_id
    if target_job_id is None:
        jrow = wconn.execute(
            "SELECT id FROM jobs WHERE approval_id = ? ORDER BY id DESC LIMIT 1",
            (approval_id,),
        ).fetchone()
        if jrow is not None:
            target_job_id = int(jrow["id"])
    if target_job_id is None:
        return

    jpayload_row = wconn.execute(
        "SELECT payload_json FROM jobs WHERE id = ?",
        (target_job_id,),
    ).fetchone()
    merged_payload: dict[str, Any] = {}
    if jpayload_row is not None and jpayload_row["payload_json"]:
        with contextlib.suppress(json.JSONDecodeError):
            parsed_p = json.loads(str(jpayload_row["payload_json"]))
            if isinstance(parsed_p, dict):
                merged_payload = parsed_p
    merged_payload["cloud_result"] = cloud_result
    wconn.execute(
        """
        UPDATE jobs
        SET payload_json = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (json.dumps(merged_payload, separators=(",", ":")), target_job_id),
    )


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
            response_json_schema=response_schema,
            temperature=0.2,
        )
        resp = client.models.generate_content(
            model=model_id,
            contents=contents,
            config=config,
        )
        text = _extract_json_content(getattr(resp, "text", None) or "{}")
        parsed = _coerce_json_object(json.loads(text), provider_label="Gemini")
        usage = getattr(resp, "usage_metadata", None)
        in_tok = int(getattr(usage, "prompt_token_count", 0) or 0)
        out_tok = int(getattr(usage, "candidates_token_count", 0) or 0)
        return CloudJsonResponse(
            data=parsed,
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
        reference_images: list[tuple[bytes, str]] | None = None,
    ) -> CloudImageResponse:
        from google.genai import types

        client = self._client()
        ref_list = list(reference_images or [])
        prompt_text = (
            f"Perform targeted photorealistic cleanup preserving all natural details. "
            f"Target output resolution: {output_resolution}. Instruction: {instruction}"
        )
        if ref_list:
            prompt_text += (
                f" Identity-lock: {len(ref_list)} verified likeness reference crop(s) follow the target frame. "
                "Strictly preserve exact facial identity, eye shape, skin tone, and authentic likeness; "
                "never hallucinate or alter facial features."
            )
        contents: list[Any] = [
            prompt_text,
            types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
        ]
        for ref_bytes, ref_mime in ref_list:
            contents.append(types.Part.from_bytes(data=ref_bytes, mime_type=ref_mime))
        resp = _generate_image_with_config(
            client,
            types,
            model_id=model_id,
            contents=contents,
            output_resolution=output_resolution,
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

    def generate_image_synthesis(
        self,
        *,
        model_id: str,
        instruction: str,
        images: list[tuple[bytes, str]],
        output_resolution: str = "2K",
        reference_images: list[tuple[bytes, str]] | None = None,
    ) -> CloudImageResponse:
        from google.genai import types

        if not images:
            raise ValueError("generate_image_synthesis requires at least one image")

        client = self._client()
        frame_count = len(images)
        ref_list = list(reference_images or [])
        prompt = (
            f"You are a restrained editorial photo retoucher performing multi-frame Best Take synthesis "
            f"across {frame_count} nearly identical photographs captured moments apart. "
            "Treat Image 1 as the base framing, lighting, color balance, and composition. "
            "Use the subsequent donor images only to replace closed eyes, awkward expressions, "
            "minor motion blur, or distracted gazes with sharper, natural expressions of the exact same people. "
            "Preserve authentic facial likeness, natural skin texture, clothing, background geometry, and realistic photographic grain. "
            "Never invent new people, objects, or over-smoothed AI artifacts. "
            f"Target output resolution: {output_resolution}. "
            f"Guidance: {instruction}"
        )
        if ref_list:
            prompt += (
                f" Identity-lock: after the {frame_count} burst frames, {len(ref_list)} verified likeness "
                "reference portrait crop(s) are attached to ground exact facial structure, eye shape, and identity. "
                "Use those reference crops strictly to keep every subject's likeness 100% authentic."
            )
        contents: list[Any] = [prompt]
        for img_bytes, mime in images:
            contents.append(types.Part.from_bytes(data=img_bytes, mime_type=mime))
        for ref_bytes, ref_mime in ref_list:
            contents.append(types.Part.from_bytes(data=ref_bytes, mime_type=ref_mime))

        resp = _generate_image_with_config(
            client,
            types,
            model_id=model_id,
            contents=contents,
            output_resolution=output_resolution,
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
            raise RuntimeError(f"Model {model_id} returned no synthesized image output")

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


_OPENAI_NON_VISION_HINTS = (
    "embedding",
    "embed",
    "whisper",
    "tts",
    "dall-e",
    "moderation",
    "davinci",
    "babbage",
    "audio",
    "realtime",
    "transcribe",
)

_OPENAI_VISION_HINTS = (
    "gpt-4.1",
    "gpt-4o",
    "gpt-4-vision",
    "gpt-4-turbo",
    "gpt-5",
    "o1",
    "o3",
    "o4",
    "claude-3",
    "claude-4",
    "gemini",
    "vision",
    "-vl",
    "_vl",
    "pixtral",
    "llama-4",
    "llama-3.2-11b",
    "llama-3.2-90b",
    "qwen",
    "gemma-3",
    "gemma-4",
    "grok-2-vision",
    "grok-3",
    "grok-4",
    "nova-lite",
    "nova-pro",
    "minicpm-v",
    "internvl",
    "llava",
)


def _validate_openai_base_url(base_url: str) -> str:
    cleaned = (base_url or DEFAULT_OPENAI_COMPAT_BASE_URL).strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid OpenAI-compatible base URL: {base_url!r}")
    return cleaned


def _openai_model_is_vision(entry: dict[str, Any], model_id: str) -> bool:
    """Heuristically detect whether an OpenAI-compatible /models entry supports image inputs."""
    arch = entry.get("architecture")
    if isinstance(arch, dict):
        modalities = arch.get("input_modalities") or arch.get("modalities")
        if isinstance(modalities, list):
            lowered_mods = {str(m).strip().lower() for m in modalities}
            if lowered_mods & {"image", "vision", "multimodal"}:
                return True
            if lowered_mods == {"text"}:
                return False
        modality_str = arch.get("modality")
        if isinstance(modality_str, str) and modality_str.strip():
            low_mod = modality_str.lower()
            if "image" in low_mod or "vision" in low_mod or "multimodal" in low_mod:
                return True
            if low_mod.startswith("text->"):
                return False

    caps = entry.get("capabilities")
    if isinstance(caps, dict):
        if caps.get("vision") is True or caps.get("multimodal") is True or caps.get("image") is True:
            return True
    elif isinstance(caps, list) and any(
        str(c).strip().lower() in ("vision", "image", "multimodal") for c in caps
    ):
        return True

    if entry.get("supports_vision") is True or entry.get("is_vision") is True:
        return True

    lowered = model_id.lower()
    if any(bad in lowered for bad in _OPENAI_NON_VISION_HINTS):
        return False
    return any(hint in lowered for hint in _OPENAI_VISION_HINTS)


def _normalize_openai_model_entry(entry: dict[str, Any]) -> dict[str, Any]:
    model_id = str(entry.get("id") or entry.get("name") or "").strip()
    display_name = str(entry.get("display_name") or entry.get("name") or model_id)
    description = str(entry.get("description") or "")
    supports_vision = _openai_model_is_vision(entry, model_id)
    return {
        "id": model_id,
        "display_name": display_name,
        "description": description,
        "supports_vision": bool(supports_vision),
        "supports_image_gen": False,
    }


_QWEN_THINKING_BASE_URL_HINTS = (
    "qwencloud",
    "dashscope",
    "aliyuncs",
)


def _should_disable_openai_thinking(base_url: str, model_id: str) -> bool:
    """Return True when Qwen / QwenCloud / DashScope endpoints should disable chain-of-thought."""
    low_model = (model_id or "").lower()
    low_url = (base_url or "").lower()
    return "qwen" in low_model or any(hint in low_url for hint in _QWEN_THINKING_BASE_URL_HINTS)


class OpenAICompatCloudTransport:
    """OpenAI-compatible cloud vision/chat transport (OpenAI, OpenRouter, Groq, Together, custom)."""

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_OPENAI_COMPAT_BASE_URL,
        *,
        http_client: httpx.Client | None = None,
        timeout: float = 120.0,
    ) -> None:
        if not api_key or not api_key.strip():
            raise CloudGuardrailError(
                "CLOUD_API_KEY_MISSING",
                "OpenAI-compatible API key is not configured.",
            )
        self._api_key = api_key.strip()
        self._base_url = _validate_openai_base_url(base_url)
        self._http_client = http_client
        self._timeout = float(timeout)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response:
        url = f"{self._base_url}{path}"
        eff_timeout = self._timeout if timeout is None else float(timeout)
        if self._http_client is not None:
            return self._http_client.request(
                method,
                url,
                headers=self._headers(),
                json=json_body,
                timeout=eff_timeout,
            )
        with httpx.Client(timeout=eff_timeout) as client:
            return client.request(
                method,
                url,
                headers=self._headers(),
                json=json_body,
                timeout=eff_timeout,
            )

    def generate_json(
        self,
        model_id: str,
        prompt: str,
        images: list[tuple[bytes, str]],
        response_schema: dict[str, Any],
    ) -> CloudJsonResponse:
        user_content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for img_bytes, mime in images:
            b64 = base64.b64encode(img_bytes).decode("ascii")
            user_content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{b64}"},
                }
            )

        base_messages = [
            {
                "role": "system",
                "content": (
                    "You are a precise vision analysis assistant. "
                    "Respond strictly with a single valid JSON object (not a JSON array) "
                    "matching the requested schema."
                ),
            },
            {
                "role": "user",
                "content": user_content if images else prompt,
            },
        ]

        disable_thinking = _should_disable_openai_thinking(self._base_url, model_id)
        strict_payload: dict[str, Any] = {
            "model": model_id,
            "temperature": 0.2,
            "messages": base_messages,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "mirrormere_structured_response",
                    "strict": True,
                    "schema": response_schema,
                },
            },
        }
        fallback_payload: dict[str, Any] = {
            "model": model_id,
            "temperature": 0.2,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are a precise vision analysis assistant. "
                        "Respond with a single valid JSON object matching this JSON schema: "
                        f"{json.dumps(response_schema, separators=(',', ':'))}"
                    ),
                },
                base_messages[1],
            ],
            "response_format": {"type": "json_object"},
        }

        # For Qwen / QwenCloud / DashScope, request enable_thinking=False first so hybrid-thinking
        # models don't waste output tokens on hidden chain-of-thought. Keep json_schema ->
        # json_object fallback, and if a strict proxy rejects enable_thinking with HTTP 400/422,
        # retry cleanly without enable_thinking.
        attempts: list[dict[str, Any]] = []
        if disable_thinking:
            attempts.append({**strict_payload, "enable_thinking": False})
            attempts.append({**fallback_payload, "enable_thinking": False})
        attempts.append(strict_payload)
        attempts.append(fallback_payload)

        resp: httpx.Response | None = None
        for payload in attempts:
            resp = self._request("POST", "/chat/completions", json_body=payload)
            if resp.status_code not in (400, 422):
                break
        assert resp is not None

        if resp.status_code != 200:
            raise RuntimeError(
                f"OpenAI-compatible endpoint returned HTTP {resp.status_code}: {resp.text[:300]}"
            )

        resp_json = resp.json()
        choices = resp_json.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise ValueError("OpenAI-compatible response missing choices[0]")
        raw_content = choices[0].get("message", {}).get("content")
        cleaned = _extract_json_content(raw_content)
        parsed = _coerce_json_object(
            json.loads(cleaned),
            provider_label="OpenAI-compatible",
        )

        usage = resp_json.get("usage") if isinstance(resp_json.get("usage"), dict) else {}
        in_tok = int(usage.get("prompt_tokens") or 0)
        out_tok = int(usage.get("completion_tokens") or 0)
        return CloudJsonResponse(
            data=parsed,
            input_tokens=in_tok,
            output_tokens=out_tok,
            http_status=resp.status_code,
        )

    def generate_image_cleanup(
        self,
        model_id: str,
        instruction: str,
        image_bytes: bytes,
        mime_type: str,
        output_resolution: str,
        reference_images: list[tuple[bytes, str]] | None = None,
    ) -> CloudImageResponse:
        raise CloudGuardrailError(
            "CLOUD_PROVIDER_UNSUPPORTED",
            "Generative image cleanup requires Google Gemini (Nano Banana 3).",
        )

    def generate_image_synthesis(
        self,
        *,
        model_id: str,
        instruction: str,
        images: list[tuple[bytes, str]],
        output_resolution: str = "2K",
        reference_images: list[tuple[bytes, str]] | None = None,
    ) -> CloudImageResponse:
        raise CloudGuardrailError(
            "CLOUD_PROVIDER_UNSUPPORTED",
            "Multi-frame Best Take synthesis requires Google Gemini (Nano Banana 3).",
        )

    def list_models(self) -> list[dict[str, Any]]:
        resp = self._request("GET", "/models", timeout=15.0)
        if resp.status_code != 200:
            raise RuntimeError(
                f"Failed to list models from {self._base_url}/models (HTTP {resp.status_code}): {resp.text[:240]}"
            )
        payload = resp.json()
        raw_items: list[Any] = []
        if isinstance(payload, dict):
            if isinstance(payload.get("data"), list):
                raw_items = payload["data"]
            elif isinstance(payload.get("models"), list):
                raw_items = payload["models"]
        elif isinstance(payload, list):
            raw_items = payload

        models: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("id") or item.get("name") or "").strip()
            if not mid or mid in seen:
                continue
            seen.add(mid)
            models.append(_normalize_openai_model_entry(item))
        return models

    def test_key(self) -> tuple[bool, str]:
        try:
            resp = self._request("GET", "/models", timeout=15.0)
        except Exception as exc:
            return False, f"Connection failed: {exc}"

        if resp.status_code in (401, 403):
            return False, f"Authentication rejected (HTTP {resp.status_code})"
        if resp.status_code != 200:
            return False, f"Endpoint returned HTTP {resp.status_code}: {resp.text[:160]}"

        try:
            payload = resp.json()
            raw_list = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(raw_list, list):
                return True, f"OpenAI-compatible endpoint verified ({len(raw_list)} models available)"
        except ValueError:
            pass
        return True, "OpenAI-compatible API key verified"


_ANTHROPIC_API_VERSION = "2023-06-01"


def _normalize_anthropic_base_url(base_url: str | None) -> str:
    cleaned = (base_url or DEFAULT_ANTHROPIC_BASE_URL).strip().rstrip("/")
    if cleaned.endswith("/v1"):
        cleaned = cleaned[:-3].rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid Anthropic base URL: {base_url!r}")
    return cleaned


def _normalize_anthropic_model_entry(entry: dict[str, Any]) -> dict[str, Any]:
    model_id = str(entry.get("id") or entry.get("name") or "").strip()
    display_name = str(entry.get("display_name") or entry.get("name") or model_id)
    description = str(entry.get("description") or "")
    low = model_id.lower()
    supports_vision = not any(bad in low for bad in ("embed", "instant-1", "claude-2"))
    return {
        "id": model_id,
        "display_name": display_name,
        "description": description,
        "supports_vision": bool(supports_vision),
        "supports_image_gen": False,
    }


class AnthropicCloudTransport:
    """Native Anthropic Messages API cloud transport using httpx (zero extra SDK dependencies)."""

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_ANTHROPIC_BASE_URL,
        *,
        http_client: httpx.Client | None = None,
        timeout: float = 120.0,
    ) -> None:
        if not api_key or not api_key.strip():
            raise CloudGuardrailError(
                "CLOUD_API_KEY_MISSING",
                "Anthropic API key is not configured.",
            )
        self._api_key = api_key.strip()
        self._base_url = _normalize_anthropic_base_url(base_url)
        self._http_client = http_client
        self._timeout = float(timeout)

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": self._api_key,
            "anthropic-version": _ANTHROPIC_API_VERSION,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response:
        url = f"{self._base_url}{path}"
        eff_timeout = self._timeout if timeout is None else float(timeout)
        if self._http_client is not None:
            return self._http_client.request(
                method,
                url,
                headers=self._headers(),
                json=json_body,
                timeout=eff_timeout,
            )
        with httpx.Client(timeout=eff_timeout) as client:
            return client.request(
                method,
                url,
                headers=self._headers(),
                json=json_body,
                timeout=eff_timeout,
            )

    def generate_json(
        self,
        model_id: str,
        prompt: str,
        images: list[tuple[bytes, str]],
        response_schema: dict[str, Any],
    ) -> CloudJsonResponse:
        user_content: list[dict[str, Any]] = []
        for img_bytes, mime in images:
            b64 = base64.b64encode(img_bytes).decode("ascii")
            user_content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": mime,
                        "data": b64,
                    },
                }
            )
        user_content.append({"type": "text", "text": prompt})

        # Primary attempt: forced tool_use enforces exact JSON schema across all Claude 3.5+/4.x models.
        tool_payload: dict[str, Any] = {
            "model": model_id,
            "max_tokens": 4096,
            "temperature": 0.2,
            "system": (
                "You are a precise vision analysis assistant. "
                "Always call the emit_structured_response tool with a single valid JSON object "
                "matching the requested schema."
            ),
            "tools": [
                {
                    "name": "emit_structured_response",
                    "description": "Return the structured JSON analysis response matching the schema.",
                    "input_schema": response_schema,
                }
            ],
            "tool_choice": {"type": "tool", "name": "emit_structured_response"},
            "messages": [{"role": "user", "content": user_content}],
        }

        resp = self._request("POST", "/v1/messages", json_body=tool_payload)
        used_tool_mode = True

        # Fallback if a schema feature is rejected with 400/422: ask directly for strict JSON text
        if resp.status_code in (400, 422):
            used_tool_mode = False
            fallback_payload: dict[str, Any] = {
                "model": model_id,
                "max_tokens": 4096,
                "temperature": 0.2,
                "system": (
                    "You are a precise vision analysis assistant. "
                    "Respond strictly with a single valid JSON object (no markdown fences) "
                    f"matching this JSON schema: {json.dumps(response_schema, separators=(',', ':'))}"
                ),
                "messages": [{"role": "user", "content": user_content}],
            }
            resp = self._request("POST", "/v1/messages", json_body=fallback_payload)

        if resp.status_code != 200:
            raise RuntimeError(
                f"Anthropic endpoint returned HTTP {resp.status_code}: {resp.text[:300]}"
            )

        resp_json = resp.json()
        blocks = resp_json.get("content") or []
        parsed: dict[str, Any] | None = None
        if used_tool_mode and isinstance(blocks, list):
            for block in blocks:
                if (
                    isinstance(block, dict)
                    and block.get("type") == "tool_use"
                    and isinstance(block.get("input"), dict)
                ):
                    parsed = dict(block["input"])
                    break

        if parsed is None:
            text_parts = [
                str(block.get("text", ""))
                for block in blocks
                if isinstance(block, dict) and block.get("type") == "text"
            ]
            cleaned = _extract_json_content("".join(text_parts))
            parsed = _coerce_json_object(json.loads(cleaned), provider_label="Anthropic")

        usage = resp_json.get("usage") if isinstance(resp_json.get("usage"), dict) else {}
        in_tok = int(usage.get("input_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or 0)
        return CloudJsonResponse(
            data=parsed,
            input_tokens=in_tok,
            output_tokens=out_tok,
            http_status=resp.status_code,
        )

    def generate_image_cleanup(
        self,
        model_id: str,
        instruction: str,
        image_bytes: bytes,
        mime_type: str,
        output_resolution: str,
        reference_images: list[tuple[bytes, str]] | None = None,
    ) -> CloudImageResponse:
        raise CloudGuardrailError(
            "CLOUD_PROVIDER_UNSUPPORTED",
            "Generative image cleanup requires Google Gemini (Nano Banana 3).",
        )

    def generate_image_synthesis(
        self,
        *,
        model_id: str,
        instruction: str,
        images: list[tuple[bytes, str]],
        output_resolution: str = "2K",
        reference_images: list[tuple[bytes, str]] | None = None,
    ) -> CloudImageResponse:
        raise CloudGuardrailError(
            "CLOUD_PROVIDER_UNSUPPORTED",
            "Multi-frame Best Take synthesis requires Google Gemini (Nano Banana 3).",
        )

    def list_models(self) -> list[dict[str, Any]]:
        resp = self._request("GET", "/v1/models", timeout=15.0)
        if resp.status_code != 200:
            raise RuntimeError(
                f"Failed to list models from {self._base_url}/v1/models "
                f"(HTTP {resp.status_code}): {resp.text[:240]}"
            )
        payload = resp.json()
        raw_items = payload.get("data") if isinstance(payload, dict) else []
        if not isinstance(raw_items, list):
            raw_items = []
        models: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("id") or "").strip()
            if not mid or mid in seen:
                continue
            seen.add(mid)
            models.append(_normalize_anthropic_model_entry(item))
        return models

    def test_key(self) -> tuple[bool, str]:
        try:
            resp = self._request("GET", "/v1/models", timeout=15.0)
        except Exception as exc:
            return False, f"Connection failed: {exc}"

        if resp.status_code in (401, 403):
            return False, f"Authentication rejected (HTTP {resp.status_code})"
        if resp.status_code != 200:
            return False, f"Endpoint returned HTTP {resp.status_code}: {resp.text[:160]}"

        try:
            payload = resp.json()
            raw_list = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(raw_list, list):
                return True, f"Anthropic API key verified ({len(raw_list)} models available)"
        except ValueError:
            pass
        return True, "Anthropic API key verified"


def build_cloud_transport(
    provider: str,
    api_key: str,
    *,
    base_url: str | None = None,
    http_client: httpx.Client | None = None,
) -> CloudTransport:
    """Construct the provider-appropriate CloudTransport ('gemini', 'openai_compat', or 'anthropic')."""
    normalized = normalize_cloud_provider(provider)
    if normalized == "openai_compat":
        return OpenAICompatCloudTransport(
            api_key,
            base_url=base_url or DEFAULT_OPENAI_COMPAT_BASE_URL,
            http_client=http_client,
        )
    if normalized == "anthropic":
        return AnthropicCloudTransport(
            api_key,
            base_url=base_url or DEFAULT_ANTHROPIC_BASE_URL,
            http_client=http_client,
        )
    return GoogleGenAITransport(api_key)


def test_cloud_api_key(
    provider: str,
    api_key: str,
    *,
    base_url: str | None = None,
    transport: CloudTransport | None = None,
    http_client: httpx.Client | None = None,
) -> tuple[bool, str]:
    """Verify a cloud provider API key via transport."""
    t = (
        transport
        if transport is not None
        else build_cloud_transport(provider, api_key, base_url=base_url, http_client=http_client)
    )
    return t.test_key()


test_cloud_api_key.__test__ = False  # type: ignore[attr-defined]


def list_cloud_models(
    provider: str,
    api_key: str,
    *,
    base_url: str | None = None,
    transport: CloudTransport | None = None,
    http_client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """List available models for 'gemini' or 'openai_compat' via transport."""
    normalized = normalize_cloud_provider(provider)
    t = (
        transport
        if transport is not None
        else build_cloud_transport(normalized, api_key, base_url=base_url, http_client=http_client)
    )
    raw_models = t.list_models()
    if normalized == "openai_compat":
        return [_normalize_openai_model_entry(m) for m in raw_models]
    if normalized == "anthropic":
        return [_normalize_anthropic_model_entry(m) for m in raw_models]
    return [_normalize_model_entry(m) for m in raw_models]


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


def load_stripped_face_crop_bytes(
    db: Database,
    config: BootstrapConfig,
    face_id: int,
) -> tuple[bytes, str]:
    """Load local 160x160 face crop and strip ALL metadata via pyvips(..., strip=True)."""
    crop_path = ensure_face_crop(db, config, face_id)
    img = pyvips.Image.thumbnail(
        str(crop_path),
        160,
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
    return jpeg_bytes, "image/jpeg"


def _transport_accepts_kwarg(fn: Any, kwarg: str) -> bool:
    """Return True if callable `fn` accepts keyword argument `kwarg` or `**kwargs`."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == kwarg:
            return True
    return False


def _resolve_and_load_likeness_references(
    db: Database,
    config: BootstrapConfig,
    asset_ids: list[int],
    payload: dict[str, Any],
) -> tuple[list[int], list[tuple[bytes, str]], str]:
    """Resolve likeness reference crops, load strictly EXIF-stripped 160x160 bytes & identity-lock prompt."""
    if not bool(payload.get("attach_likeness_refs", True)):
        return [], [], ""

    raw_ref_ids = payload.get("reference_face_ids")
    with db.read_conn() as rconn:
        if raw_ref_ids is not None:
            explicit_ids = [int(x) for x in raw_ref_ids]
            refs = resolve_likeness_references_by_face_ids(rconn, explicit_ids)
        else:
            refs = select_likeness_references(rconn, asset_ids)

    if not refs:
        return [], [], ""

    loaded_ids: list[int] = []
    ref_images: list[tuple[bytes, str]] = []
    for ref in refs:
        try:
            crop_bytes, crop_mime = load_stripped_face_crop_bytes(db, config, ref.face_id)
        except Exception as exc:
            logger.warning("Skipping likeness reference face_id=%d: %s", ref.face_id, exc)
            continue
        loaded_ids.append(ref.face_id)
        ref_images.append((crop_bytes, crop_mime))

    if not loaded_ids:
        return [], [], ""

    guidance = (
        f"Identity-lock guidance: {len(loaded_ids)} verified likeness reference face crop(s) "
        "are attached alongside the target photo(s). Preserve exact facial geometry, eyes, skin tone, "
        "and authentic identity of every pictured subject without altering or hallucinating likeness."
    )
    return loaded_ids, ref_images, guidance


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

_EDIT_RECIPE_SCHEMA: dict[str, Any] = {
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
        "lut_id": {"type": ["string", "null"]},
        "lut_strength": {"type": "number"},
    },
}

_EDIT_PROPOSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["options"],
    "properties": {
        "options": {
            "type": "array",
            "minItems": 2,
            "maxItems": 3,
            "items": {
                "type": "object",
                "required": ["title", "rationale", "recipe"],
                "properties": {
                    "title": {"type": "string"},
                    "rationale": {"type": "string"},
                    "recipe": _EDIT_RECIPE_SCHEMA,
                },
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


_BOOK_CURATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["narrative_arc_summary", "spreads"],
    "properties": {
        "narrative_arc_summary": {"type": "string"},
        "spreads": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["template", "slots"],
                "properties": {
                    "template": {
                        "type": "string",
                        "enum": [
                            "cover",
                            "title",
                            "chapter_opener",
                            "1up_full_bleed",
                            "2up_asymmetric",
                            "4up_grid",
                        ],
                    },
                    "chapter_title": {"type": "string"},
                    "caption": {"type": "string"},
                    "slots": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["slot_index", "asset_id"],
                            "properties": {
                                "slot_index": {"type": "integer"},
                                "asset_id": {"type": "integer"},
                                "caption": {"type": "string"},
                            },
                        },
                    },
                },
            },
        },
    },
}


def _person_label(index: int) -> str:
    """Deterministic pseudonym label: 0 -> 'Person_A', 25 -> 'Person_Z', 26 -> 'Person_AA'."""
    chars: list[str] = []
    n = index
    while True:
        n, rem = divmod(n, 26)
        chars.append(chr(ord("A") + rem))
        if n == 0:
            break
        n -= 1
    return f"Person_{''.join(reversed(chars))}"


def build_pseudonym_maps(
    primary_names: list[str],
    extra_names: list[str] | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Build deterministic forward (real -> Person_X) and reverse (Person_X -> real) maps."""
    primary_unique = sorted(
        {n.strip() for n in primary_names if isinstance(n, str) and n.strip()},
        key=lambda s: (s.lower(), s),
    )
    seen_lower = {n.lower() for n in primary_unique}
    extra_unique = sorted(
        {
            n.strip()
            for n in (extra_names or [])
            if isinstance(n, str) and n.strip() and n.strip().lower() not in seen_lower
        },
        key=lambda s: (s.lower(), s),
    )
    ordered = primary_unique + extra_unique

    forward: dict[str, str] = {}
    reverse: dict[str, str] = {}
    first_token_counts: dict[str, int] = {}
    for real_name in ordered:
        parts = real_name.split()
        if len(parts) > 1 and len(parts[0]) >= 3:
            key = parts[0].lower()
            first_token_counts[key] = first_token_counts.get(key, 0) + 1

    for idx, real_name in enumerate(ordered):
        label = _person_label(idx)
        forward[real_name] = label
        reverse[label] = real_name
        parts = real_name.split()
        if (
            len(parts) > 1
            and len(parts[0]) >= 3
            and first_token_counts.get(parts[0].lower(), 0) == 1
            and parts[0] not in forward
        ):
            forward[parts[0]] = label

    return forward, reverse


def apply_text_replacements(text: str, mapping: dict[str, str]) -> str:
    """Case-insensitive whole-word/phrase replacement, longest keys first."""
    if not text or not mapping:
        return text
    out = text
    for src in sorted(mapping.keys(), key=len, reverse=True):
        dst = mapping[src]
        pattern = re.compile(rf"(?<!\w){re.escape(src)}(?!\w)", re.IGNORECASE)
        out = pattern.sub(lambda _m, rep=dst: rep, out)
    return out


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

            blocked_provider = normalize_cloud_provider(
                str((approval or {}).get("provider") or payload.get("provider") or "gemini")
            )
            record_ai_usage(
                wconn,
                approval_id=valid_fk_approval_id,
                asset_id=valid_fk_asset_id,
                job_id=valid_fk_job_id,
                provider=blocked_provider,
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
    provider = normalize_cloud_provider(
        str(approval.get("provider") or payload.get("provider") or "gemini")
    )
    model_id = str(approval["model_id"])
    proxy_tier = str(approval["proxy_tier"])
    max_edge = min(int(approval["max_proxy_long_edge"]), MAX_CLOUD_PROXY_LONG_EDGE)
    est_cost = float(approval["estimated_cost_usd"])

    # Prevent duplicate cloud spend if this photo was already tagged while queued
    # (unless force_retag is explicitly requested).
    if job_type == "cloud_vlm_tag" and asset_ids and not bool(payload.get("force_retag", False)):
        target_asset_id = asset_ids[0]
        with db.read_conn() as rconn:
            existing_ann = rconn.execute(
                "SELECT id FROM vlm_annotations WHERE asset_id = ? AND is_active = 1 LIMIT 1",
                (target_asset_id,),
            ).fetchone()
        if existing_ann is not None:
            logger.info(
                "Skipping cloud_vlm_tag for asset %d (already has active VLM annotation %d); $0.00 spent",
                target_asset_id,
                int(existing_ann["id"]),
            )
            total_approved_assets = max(1, int(approval["asset_count"]))
            with db.write_tx() as wconn:
                if total_approved_assets <= 1:
                    mark_approval_consumed(wconn, approval_id)
                else:
                    has_remaining = wconn.execute(
                        """
                        SELECT 1
                        FROM jobs
                        WHERE approval_id = ?
                          AND job_type = 'cloud_vlm_tag'
                          AND status IN ('queued', 'leased', 'running', 'paused')
                          AND (? IS NULL OR id != ?)
                        LIMIT 1
                        """,
                        (approval_id, job_id, job_id),
                    ).fetchone()
                    if has_remaining is None:
                        mark_approval_consumed(wconn, approval_id)
            return {
                "operation_type": job_type,
                "asset_id": target_asset_id,
                "provider": provider,
                "model_id": model_id,
                "skipped": True,
                "reason": "already_tagged",
                "annotation_id": int(existing_ann["id"]),
            }

    # Resolve transport (injectable mock or provider-agnostic transport with write-only secret)
    active_transport = transport
    if active_transport is None:
        secret_name = secret_name_for_provider(provider)
        api_key = get_secret(
            secret_name,
            data_dir=config.data_dir,
            use_keyring=use_keyring,
        )
        if not api_key:
            missing_label = provider_display_name(provider)
            with db.write_tx() as wconn:
                record_ai_usage(
                    wconn,
                    approval_id=approval_id,
                    asset_id=asset_ids[0] if asset_ids else None,
                    job_id=job_id,
                    provider=provider,
                    model_id=model_id,
                    operation_type=job_type,
                    status="blocked_unapproved",
                    estimated_cost_usd=0.0,
                    error_message=f"{missing_label} API key not configured",
                )
            raise CloudGuardrailError(
                "CLOUD_API_KEY_MISSING",
                f"{missing_label} API key is not configured.",
            )
        base_url: str | None = None
        if provider == "openai_compat":
            base_url = str(payload.get("base_url") or "").strip() or None
            if not base_url:
                with db.read_conn() as rconn:
                    base_url = (
                        get_setting(rconn, "openai_compat_base_url", DEFAULT_OPENAI_COMPAT_BASE_URL)
                        or DEFAULT_OPENAI_COMPAT_BASE_URL
                    ).strip()
        active_transport = build_cloud_transport(provider, api_key, base_url=base_url)

    # Layer 5: Load strictly EXIF/GPS-stripped resized proxies (NEVER originals)
    # For cloud_book_curate, support up to 250 pre-filtered candidates in rich metadata
    # while attaching up to 60 micro_320 proxy thumbnails to respect multimodal limits.
    if job_type == "cloud_book_curate" and len(asset_ids) > MAX_CLOUD_BOOK_CURATE_CANDIDATES:
        asset_ids = asset_ids[:MAX_CLOUD_BOOK_CURATE_CANDIDATES]
    proxy_target_ids = asset_ids[:60] if job_type == "cloud_book_curate" else asset_ids
    proxy_blobs: list[tuple[int, bytes, int, int, str]] = []
    for aid in proxy_target_ids:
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
                "Evaluate these candidate photos for sharpness, eyes open, facial expression, lighting, and composition. "
                f"Candidate asset_ids in order: {asset_ids}. "
                "Return JSON choosing the single best_asset_id from the candidate list, a clear 1-3 sentence pick_reason "
                "explaining why it wins over the other shots, and frame_scores (asset_id, score 0-10, short notes) for each candidate."
            )
            resp = active_transport.generate_json(
                model_id,
                prompt,
                [(b[1], b[4]) for b in proxy_blobs],
                _BURST_SCORE_SCHEMA,
            )
            latency_ms = int((time.monotonic() - t0) * 1000)

            allowed_set = set(asset_ids)
            raw_best = resp.data.get("best_asset_id")
            try:
                best_asset_id = int(raw_best) if raw_best is not None else asset_ids[0]
            except (TypeError, ValueError):
                best_asset_id = asset_ids[0]
            if best_asset_id not in allowed_set:
                best_asset_id = asset_ids[0]

            rationale = str(
                resp.data.get("pick_reason")
                or resp.data.get("rationale")
                or "Selected by AI as the best shot"
            ).strip()[:1000]
            if not rationale:
                rationale = "Selected by AI as the best shot"

            raw_scores = resp.data.get("frame_scores")
            if not isinstance(raw_scores, list):
                raw_scores = resp.data.get("ranking")
            ranking: list[dict[str, Any]] = []
            seen_ranked_ids: set[int] = set()
            if isinstance(raw_scores, list):
                for entry in raw_scores:
                    if not isinstance(entry, dict):
                        continue
                    try:
                        cand_id = int(entry["asset_id"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    if cand_id not in allowed_set or cand_id in seen_ranked_ids:
                        continue
                    seen_ranked_ids.add(cand_id)
                    raw_score = entry.get("score")
                    score_val: float | None = None
                    if raw_score is not None and not isinstance(raw_score, bool):
                        with contextlib.suppress(TypeError, ValueError):
                            score_val = round(float(raw_score), 2)
                    raw_notes = entry.get("notes") or entry.get("reason")
                    notes_val = str(raw_notes).strip()[:300] if raw_notes else None
                    ranking.append(
                        {
                            "asset_id": cand_id,
                            "score": score_val,
                            "notes": notes_val or None,
                        }
                    )
                ranking.sort(
                    key=lambda item: (
                        1 if item["asset_id"] == best_asset_id else 0,
                        item["score"] if item["score"] is not None else -1.0,
                    ),
                    reverse=True,
                )

            with db.write_tx() as wconn:
                target_bg_id = int(burst_group_id) if burst_group_id is not None else None
                if target_bg_id is None and asset_ids:
                    placeholders = ",".join("?" for _ in asset_ids)
                    bg_rows = wconn.execute(
                        f"SELECT id, burst_group_id FROM assets WHERE id IN ({placeholders})",
                        asset_ids,
                    ).fetchall()
                    if len(bg_rows) == len(allowed_set):
                        shared_bgs = {r["burst_group_id"] for r in bg_rows}
                        if len(shared_bgs) == 1:
                            sole_bg = next(iter(shared_bgs))
                            if sole_bg is not None:
                                target_bg_id = int(sole_bg)

                updated_bg_id: int | None = None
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
                            (best_asset_id, best_asset_id, rationale, target_bg_id),
                        )
                        updated_bg_id = target_bg_id

                structured_result: dict[str, Any] = {
                    "best_asset_id": best_asset_id,
                    "rationale": rationale,
                    "ranking": ranking,
                    "asset_ids": list(asset_ids),
                    "model_id": model_id,
                    "provider": provider,
                    "burst_group_id": updated_bg_id,
                }

                _persist_job_cloud_result(
                    wconn,
                    job_id=job_id,
                    approval_id=approval_id,
                    cloud_result=structured_result,
                )

                ledger_id = record_ai_usage(
                    wconn,
                    approval_id=approval_id,
                    asset_id=best_asset_id,
                    job_id=job_id,
                    provider=provider,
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
                "burst_group_id": updated_bg_id,
                "best_asset_id": best_asset_id,
                "pick_reason": rationale,
                "rationale": rationale,
                "ranking": ranking,
                "asset_ids": list(asset_ids),
                "model_id": model_id,
                "provider": provider,
                "usage_ledger_id": ledger_id,
            }

        if job_type == "cloud_edit_propose":
            target_asset_id = asset_ids[0]
            user_hint = str(
                payload.get("instruction_prompt")
                or payload.get("instruction")
                or approval.get("instruction_prompt")
                or ""
            ).strip()

            available_luts = list_available_luts(config.data_dir)
            valid_lut_ids = {lut.id for lut in available_luts}
            builtin_lut_ids = [lut.id for lut in available_luts if lut.is_builtin]

            prompt_parts = [
                "You are a restrained editorial photo finisher.",
                "Propose 2 to 3 distinct, tasteful, subtle parametric edit options in the `options` array "
                "(exposure_ev within [-1.5, 1.5], contrast/vibrance/saturation/whites/blacks/temp_shift within [-35, 35], "
                "tint/clarity within [-25, 25], highlights/shadows within [-50, 50], straighten_deg within [-10, 10], "
                "and normalized crop_x/crop_y/crop_w/crop_h in [0, 1]). Never over-process.",
                f"Optional film look lut_id values (use null unless a film/monochrome look fits): {', '.join(builtin_lut_ids)} "
                "(with lut_strength in [0.0, 1.0]).",
            ]
            if user_hint:
                prompt_parts.append(
                    f"User requested direction: {user_hint!r}. Honor this requested look thoughtfully across 2 to 3 distinct options: "
                    "(1) a faithful realization of the requested look, "
                    "(2) a subtler, more natural variation, and "
                    "(3) a complementary framing or lighting refinement."
                )
            else:
                prompt_parts.append(
                    "Return 2 to 3 thoughtful, distinct parametric options: "
                    "(1) balanced natural editorial enhancement, "
                    "(2) subtle tonal/color mood polish, and "
                    "(3) optional framing/lighting refinement."
                )
            prompt_parts.append(
                "Also include optional distraction `cleanup_suggestions` (e.g., power lines, trash bin, stray clutter) "
                "only if noticeable distractions exist."
            )

            taste_profile = compute_taste_profile(db)
            if taste_profile.ready and taste_profile.style_summary:
                prompt_parts.append(
                    f"User's established personal taste profile ({taste_profile.edit_count} accepted edits): "
                    f"{taste_profile.style_summary}. Respect this restrained personal aesthetic."
                )

            prompt = " ".join(prompt_parts)
            resp = active_transport.generate_json(
                model_id,
                prompt,
                [(proxy_blobs[0][1], proxy_blobs[0][4])],
                _EDIT_PROPOSE_SCHEMA,
            )
            latency_ms = int((time.monotonic() - t0) * 1000)

            raw_options = resp.data.get("options")
            parsed_options: list[tuple[str, str | None, ParametricRecipe]] = []
            if isinstance(raw_options, list):
                for idx, opt in enumerate(raw_options[:3], start=1):
                    if not isinstance(opt, dict):
                        continue
                    raw_recipe = opt.get("recipe")
                    recipe_dict = raw_recipe if isinstance(raw_recipe, dict) else {}
                    clamped_recipe = _parse_and_clamp_recipe(
                        recipe_dict, valid_lut_ids=valid_lut_ids
                    )
                    opt_title = str(
                        opt.get("title") or f"Editorial Option {idx}"
                    ).strip()[:120] or f"Editorial Option {idx}"
                    opt_rationale = str(opt.get("rationale") or "").strip()[:1000] or None
                    parsed_options.append((opt_title, opt_rationale, clamped_recipe))

            if not parsed_options:
                # Backward-compatible single-option response format ({title, rationale, recipe})
                raw_recipe = resp.data.get("recipe")
                recipe_dict = raw_recipe if isinstance(raw_recipe, dict) else {}
                clamped_recipe = _parse_and_clamp_recipe(
                    recipe_dict, valid_lut_ids=valid_lut_ids
                )
                title = (
                    str(resp.data.get("title") or "Tasteful Editorial Balance").strip()[:120]
                    or "Tasteful Editorial Balance"
                )
                rationale = str(resp.data.get("rationale") or "").strip()[:1000] or None
                parsed_options.append((title, rationale, clamped_recipe))

            proposal_ids: list[int] = []
            with db.write_tx() as wconn:
                for opt_title, opt_rationale, opt_recipe in parsed_options:
                    p1 = create_edit_proposal(
                        wconn,
                        asset_id=target_asset_id,
                        track="parametric",
                        source="gemini",
                        title=opt_title,
                        rationale=opt_rationale,
                        approval_id=approval_id,
                        recipe=opt_recipe,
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
                    provider=provider,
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

            ref_face_ids, ref_images, identity_guidance = _resolve_and_load_likeness_references(
                db, config, [target_asset_id], payload
            )
            effective_instruction = (
                f"{instruction} {identity_guidance}".strip() if identity_guidance else instruction
            )
            ref_bytes_total = sum(len(b[0]) for b in ref_images)

            cleanup_fn = active_transport.generate_image_cleanup
            if _transport_accepts_kwarg(cleanup_fn, "reference_images"):
                img_resp = cleanup_fn(
                    model_id,
                    effective_instruction,
                    proxy_blobs[0][1],
                    proxy_blobs[0][4],
                    output_resolution,
                    reference_images=ref_images or None,
                )
            else:
                img_resp = cleanup_fn(
                    model_id,
                    effective_instruction,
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
                    proxy_bytes=total_proxy_bytes + ref_bytes_total,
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
                    reference_face_ids=ref_face_ids or None,
                    is_ai_generated=True,
                    status="accepted",
                    is_active=True,
                )
                structured_result: dict[str, Any] = {
                    "variant_id": variant.id,
                    "variant_url": f"/media/variant/{variant.id}",
                    "asset_id": target_asset_id,
                    "variant_type": "generative_cleanup",
                    "width": w_out,
                    "height": h_out,
                    "model_id": model_id,
                    "provider": "gemini",
                }
                _persist_job_cloud_result(
                    wconn,
                    job_id=job_id,
                    approval_id=approval_id,
                    cloud_result=structured_result,
                )
                mark_approval_consumed(wconn, approval_id)

            return {
                "operation_type": job_type,
                "asset_id": target_asset_id,
                "variant_id": variant.id,
                "variant_url": f"/media/variant/{variant.id}",
                "variant_type": "generative_cleanup",
                "width": w_out,
                "height": h_out,
                "variant_path": str(target_path),
                "reference_face_ids": ref_face_ids,
                "usage_ledger_id": ledger_id,
            }

        if job_type == "cloud_synthesize_best":
            if not (2 <= len(proxy_blobs) <= 6):
                raise CloudGuardrailError(
                    "CLOUD_SYNTHESIS_FRAME_LIMIT",
                    "Best Take synthesis requires between 2 and 6 approved source photos.",
                )
            raw_base = payload.get("base_asset_id")
            base_asset_id = int(raw_base) if raw_base is not None else proxy_blobs[0][0]
            if base_asset_id not in {b[0] for b in proxy_blobs}:
                base_asset_id = proxy_blobs[0][0]

            # Base frame first, followed by donor frames in approved order
            ordered_blobs = [b for b in proxy_blobs if b[0] == base_asset_id] + [
                b for b in proxy_blobs if b[0] != base_asset_id
            ]
            ordered_asset_ids = [b[0] for b in ordered_blobs]
            instruction = str(
                payload.get("instruction")
                or "Combine the sharpest details, open eyes, and best natural expressions from all frames onto the base framing."
            ).strip()
            output_resolution = str(
                payload.get("output_resolution")
                or ("2K" if proxy_tier == "loupe_2560" else "1K")
            )

            ref_face_ids, ref_images, identity_guidance = _resolve_and_load_likeness_references(
                db, config, ordered_asset_ids, payload
            )
            effective_instruction = (
                f"{instruction} {identity_guidance}".strip() if identity_guidance else instruction
            )
            ref_bytes_total = sum(len(b[0]) for b in ref_images)

            synth_fn = active_transport.generate_image_synthesis
            if _transport_accepts_kwarg(synth_fn, "reference_images"):
                img_resp = synth_fn(
                    model_id=model_id,
                    instruction=effective_instruction,
                    images=[(b[1], b[4]) for b in ordered_blobs],
                    output_resolution=output_resolution,
                    reference_images=ref_images or None,
                )
            else:
                img_resp = synth_fn(
                    model_id=model_id,
                    instruction=effective_instruction,
                    images=[(b[1], b[4]) for b in ordered_blobs],
                    output_resolution=output_resolution,
                )
            latency_ms = int((time.monotonic() - t0) * 1000)

            rel_path, target_path, w_out, h_out, byte_size, digest = _write_variant_png_atomic(
                config, img_resp.png_bytes
            )

            with db.write_tx() as wconn:
                ledger_id = record_ai_usage(
                    wconn,
                    approval_id=approval_id,
                    asset_id=base_asset_id,
                    job_id=job_id,
                    provider="gemini",
                    model_id=model_id,
                    operation_type=job_type,
                    proxy_width=ordered_blobs[0][2],
                    proxy_height=ordered_blobs[0][3],
                    proxy_bytes=total_proxy_bytes + ref_bytes_total,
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
                    asset_id=base_asset_id,
                    variant_type="best_take_synthesis",
                    rel_path=rel_path,
                    width=w_out,
                    height=h_out,
                    byte_size=byte_size,
                    sha256=digest,
                    fmt="png",
                    approval_id=approval_id,
                    usage_ledger_id=ledger_id,
                    model_id=model_id,
                    prompt_text=instruction,
                    source_asset_ids=ordered_asset_ids,
                    reference_face_ids=ref_face_ids or None,
                    is_ai_generated=True,
                    status="accepted",
                    is_active=True,
                )
                structured_result = {
                    "variant_id": variant.id,
                    "variant_url": f"/media/variant/{variant.id}",
                    "asset_id": base_asset_id,
                    "variant_type": "best_take_synthesis",
                    "width": w_out,
                    "height": h_out,
                    "model_id": model_id,
                    "provider": "gemini",
                }
                _persist_job_cloud_result(
                    wconn,
                    job_id=job_id,
                    approval_id=approval_id,
                    cloud_result=structured_result,
                )
                mark_approval_consumed(wconn, approval_id)

            return {
                "operation_type": job_type,
                "asset_id": base_asset_id,
                "base_asset_id": base_asset_id,
                "source_asset_ids": ordered_asset_ids,
                "reference_face_ids": ref_face_ids,
                "variant_id": variant.id,
                "variant_url": f"/media/variant/{variant.id}",
                "variant_type": "best_take_synthesis",
                "width": w_out,
                "height": h_out,
                "variant_path": str(target_path),
                "usage_ledger_id": ledger_id,
            }

        if job_type == "cloud_book_curate":
            book_id = int(payload["book_id"]) if payload.get("book_id") is not None else None
            pseudonymize = bool(payload.get("pseudonymize_people", True))
            user_instruction = str(payload.get("instruction") or "").strip()

            book_title = ""
            book_subtitle = ""
            asset_metadata_items: list[dict[str, Any]] = []
            asset_people_names: list[str] = []
            all_catalog_people: list[str] = []

            with db.read_conn() as rconn:
                if book_id is not None:
                    brow = rconn.execute(
                        "SELECT title, subtitle FROM photo_books WHERE id = ?",
                        (book_id,),
                    ).fetchone()
                    if brow is not None:
                        book_title = str(brow["title"] or "")
                        book_subtitle = str(brow["subtitle"] or "")

                if pseudonymize:
                    prows = rconn.execute(
                        """
                        SELECT display_name FROM people
                        WHERE display_name IS NOT NULL AND TRIM(display_name) != ''
                        """
                    ).fetchall()
                    all_catalog_people = [str(r["display_name"]).strip() for r in prows]

                for aid in asset_ids:
                    arow = rconn.execute(
                        """
                        SELECT id, captured_at_utc, rating, user_caption, width, height
                        FROM assets
                        WHERE id = ?
                        """,
                        (aid,),
                    ).fetchone()
                    lrow = rconn.execute(
                        """
                        SELECT display_path, city_name, country_name
                        FROM asset_locations
                        WHERE asset_id = ?
                        LIMIT 1
                        """,
                        (aid,),
                    ).fetchone()
                    vrow = rconn.execute(
                        """
                        SELECT scene_summary, mood_json, dominant_colors_json, aesthetic_tier
                        FROM vlm_annotations
                        WHERE asset_id = ? AND is_active = 1
                        LIMIT 1
                        """,
                        (aid,),
                    ).fetchone()
                    frows = rconn.execute(
                        """
                        SELECT DISTINCT p.display_name
                        FROM face_detections f
                        JOIN people p ON p.id = f.person_id
                        WHERE f.asset_id = ?
                          AND f.assignment_state IN ('user_confirmed', 'auto_assigned')
                          AND p.display_name IS NOT NULL
                          AND TRIM(p.display_name) != ''
                          AND p.is_hidden = 0
                          AND p.merged_into_person_id IS NULL
                        ORDER BY p.display_name ASC
                        """,
                        (aid,),
                    ).fetchall()
                    people_for_asset = [str(fr["display_name"]).strip() for fr in frows]
                    asset_people_names.extend(people_for_asset)

                    meta_item: dict[str, Any] = {"asset_id": aid}
                    if arow is not None:
                        if arow["captured_at_utc"]:
                            meta_item["captured_at_utc"] = str(arow["captured_at_utc"])
                        if arow["rating"]:
                            meta_item["rating"] = int(arow["rating"])
                        if arow["user_caption"]:
                            meta_item["user_caption"] = str(arow["user_caption"])
                        if arow["width"] and arow["height"]:
                            meta_item["orientation"] = (
                                "landscape" if int(arow["width"]) >= int(arow["height"]) else "portrait"
                            )
                    if lrow is not None:
                        loc = lrow["display_path"] or ", ".join(
                            p for p in (lrow["city_name"], lrow["country_name"]) if p
                        )
                        if loc:
                            meta_item["location"] = str(loc)
                    if vrow is not None:
                        if vrow["scene_summary"]:
                            meta_item["scene_summary"] = str(vrow["scene_summary"])
                        if vrow["mood_json"]:
                            with contextlib.suppress(json.JSONDecodeError):
                                meta_item["mood"] = json.loads(str(vrow["mood_json"]))
                        if vrow["dominant_colors_json"]:
                            with contextlib.suppress(json.JSONDecodeError):
                                meta_item["dominant_colors"] = json.loads(
                                    str(vrow["dominant_colors_json"])
                                )
                        if vrow["aesthetic_tier"]:
                            meta_item["aesthetic_tier"] = str(vrow["aesthetic_tier"])
                    if people_for_asset:
                        meta_item["people"] = people_for_asset
                    asset_metadata_items.append(meta_item)

            forward_map: dict[str, str] = {}
            reverse_map: dict[str, str] = {}
            if pseudonymize:
                forward_map, reverse_map = build_pseudonym_maps(
                    asset_people_names, all_catalog_people
                )

            prompt_lines = [
                "You are an editorial photo book designer. Curate these approved photos into a cohesive printed photo book.",
                "Use ONLY the provided approved asset_ids. Do not invent any asset_id.",
                "Available templates: cover (1 slot), title (0 slots), chapter_opener (1 slot), "
                "1up_full_bleed (1 slot), 2up_asymmetric (2 slots), 4up_grid (4 slots).",
                "Return JSON with narrative_arc_summary and spreads (cover first, then story spreads with chapter_title and concise captions).",
            ]
            if book_title:
                prompt_lines.append(f"Book title: {book_title}")
            if book_subtitle:
                prompt_lines.append(f"Book subtitle: {book_subtitle}")
            if user_instruction:
                prompt_lines.append(f"Curator note: {user_instruction}")
            if pseudonymize and forward_map:
                prompt_lines.append(
                    "People are anonymized as Person_A, Person_B, etc. Refer to them ONLY using those exact Person_X tokens."
                )
            prompt_lines.append(
                f"Approved candidate photos metadata JSON: {json.dumps(asset_metadata_items, ensure_ascii=False)}"
            )
            prompt = "\n".join(prompt_lines)
            if pseudonymize and forward_map:
                prompt = apply_text_replacements(prompt, forward_map)

            resp = active_transport.generate_json(
                model_id,
                prompt,
                [(b[1], b[4]) for b in proxy_blobs],
                _BOOK_CURATE_SCHEMA,
            )
            latency_ms = int((time.monotonic() - t0) * 1000)

            raw_arc = str(resp.data.get("narrative_arc_summary") or "").strip()
            unmapped_arc = (
                apply_text_replacements(raw_arc, reverse_map) if (pseudonymize and reverse_map) else raw_arc
            )

            approved_set = set(asset_ids)
            cleaned_spreads: list[dict[str, Any]] = []
            raw_spreads = resp.data.get("spreads")
            if isinstance(raw_spreads, list):
                for sp in raw_spreads:
                    if not isinstance(sp, dict):
                        continue
                    tpl = str(sp.get("template") or "1up_full_bleed")
                    raw_ch = str(sp.get("chapter_title") or "").strip()
                    raw_cap = str(sp.get("caption") or "").strip()
                    if pseudonymize and reverse_map:
                        raw_ch = apply_text_replacements(raw_ch, reverse_map)
                        raw_cap = apply_text_replacements(raw_cap, reverse_map)

                    cleaned_slots: list[dict[str, Any]] = []
                    used_slot_indices: set[int] = set()
                    raw_slots = sp.get("slots")
                    if isinstance(raw_slots, list):
                        for sl in raw_slots:
                            if not isinstance(sl, dict):
                                continue
                            raw_aid = sl.get("asset_id")
                            try:
                                cand_aid = int(raw_aid)  # type: ignore[arg-type]
                            except (TypeError, ValueError):
                                continue
                            if cand_aid not in approved_set:
                                continue
                            raw_idx = sl.get("slot_index")
                            try:
                                s_idx = int(raw_idx)  # type: ignore[arg-type]
                            except (TypeError, ValueError):
                                s_idx = len(cleaned_slots)
                            if s_idx < 0 or s_idx in used_slot_indices:
                                s_idx = len(cleaned_slots)
                            used_slot_indices.add(s_idx)

                            sl_cap = str(sl.get("caption") or "").strip()
                            if pseudonymize and reverse_map and sl_cap:
                                sl_cap = apply_text_replacements(sl_cap, reverse_map)
                            cleaned_slots.append(
                                {
                                    "slot_index": s_idx,
                                    "asset_id": cand_aid,
                                    "caption": sl_cap or None,
                                }
                            )

                    cleaned_spreads.append(
                        {
                            "template": tpl,
                            "chapter_title": raw_ch or None,
                            "caption": raw_cap or None,
                            "slots": cleaned_slots,
                        }
                    )

            with db.write_tx() as wconn:
                if book_id is not None:
                    replace_book_spreads_from_curation(
                        wconn,
                        book_id,
                        narrative_arc_summary=unmapped_arc or None,
                        spreads_spec=cleaned_spreads,
                        approval_id=approval_id,
                    )
                ledger_id = record_ai_usage(
                    wconn,
                    approval_id=approval_id,
                    asset_id=asset_ids[0] if asset_ids else None,
                    job_id=job_id,
                    provider=provider,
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
                "book_id": book_id,
                "spread_count": len(cleaned_spreads),
                "narrative_arc_summary": unmapped_arc or None,
                "pseudonymized": pseudonymize,
                "usage_ledger_id": ledger_id,
            }

        if job_type == "cloud_vlm_tag":
            if not proxy_blobs:
                raise ValueError("cloud_vlm_tag requires at least one approved asset")
            target_asset_id = proxy_blobs[0][0]

            with db.read_conn() as rconn:
                asset_row = rconn.execute(
                    """
                    SELECT a.id, a.captured_year, a.captured_month, a.has_gps,
                           m.camera_make, m.camera_model
                    FROM assets a
                    LEFT JOIN asset_metadata m ON m.asset_id = a.id
                    WHERE a.id = ?
                    """,
                    (target_asset_id,),
                ).fetchone()
                if asset_row is None:
                    raise ValueError(f"Asset {target_asset_id} not found")
                loc_row = rconn.execute(
                    "SELECT source, is_user_locked FROM asset_locations WHERE asset_id = ?",
                    (target_asset_id,),
                ).fetchone()
                infer_missing_gps = (
                    _read_setting_with_aliases(
                        rconn,
                        ("vlm_missing_gps_fallback", "vlm_infer_missing_gps"),
                        "true",
                    )
                    .strip()
                    .lower()
                    == "true"
                )
                try:
                    min_loc_conf = float(
                        _read_setting_with_aliases(
                            rconn, ("vlm_location_min_confidence",), "0.75"
                        )
                    )
                except ValueError:
                    min_loc_conf = 0.75

            gps_known = bool(asset_row["has_gps"]) or (
                loc_row is not None
                and (
                    str(loc_row["source"]) in ("exif_gps", "user_override")
                    or int(loc_row["is_user_locked"]) == 1
                )
            )
            cam_parts = [p for p in (asset_row["camera_make"], asset_row["camera_model"]) if p]
            camera_str = " ".join(str(p) for p in cam_parts) if cam_parts else "unknown"
            captured_month = (
                f"{int(asset_row['captured_year']):04d}-{int(asset_row['captured_month']):02d}"
            )
            prompt = (
                "You analyze personal photographs for a local search catalog. "
                "Output strictly valid JSON matching the schema. Never guess personal names of people. "
                "Only populate inferred_location if GPS_KNOWN is false and visual evidence is strong; "
                "otherwise set inferred_location to null.\n"
                f"Analyze this photo. Metadata context: "
                f"GPS_KNOWN={'true' if gps_known else 'false'}, "
                f"captured_month={captured_month}, camera={camera_str}."
            )
            vlm_schema = VlmPhotoAnalysis.response_format_for_llama()["json_schema"]["schema"]
            resp = active_transport.generate_json(
                model_id,
                prompt,
                [(proxy_blobs[0][1], proxy_blobs[0][4])],
                vlm_schema,
            )
            latency_ms = int((time.monotonic() - t0) * 1000)

            analysis = VlmPhotoAnalysis.from_vlm_payload(resp.data)
            inferred_loc = None if gps_known else analysis.inferred_location
            inferred_loc_json = (
                inferred_loc.model_dump_json() if inferred_loc is not None else None
            )
            inferred_loc_conf = inferred_loc.confidence if inferred_loc is not None else None

            total_approved_assets = max(1, int(approval["asset_count"]))
            per_asset_est_cost = round(est_cost / total_approved_assets, 6)

            with db.write_tx() as wconn:
                wconn.execute(
                    """
                    INSERT INTO ai_model_configs (provider, model_id, task_type, prompt_version, schema_version)
                    VALUES (?, ?, 'vlm_tag', 'v1', 'v1')
                    ON CONFLICT(provider, model_id, task_type, prompt_version, schema_version) DO NOTHING
                    """,
                    (provider, model_id),
                )
                mc_row = wconn.execute(
                    """
                    SELECT id FROM ai_model_configs
                    WHERE provider = ?
                      AND model_id = ?
                      AND task_type = 'vlm_tag'
                      AND prompt_version = 'v1'
                      AND schema_version = 'v1'
                    """,
                    (provider, model_id),
                ).fetchone()
                assert mc_row is not None
                model_config_id = int(mc_row["id"])

                wconn.execute(
                    "UPDATE vlm_annotations SET is_active = 0 WHERE asset_id = ? AND is_active = 1",
                    (target_asset_id,),
                )
                ann_row = wconn.execute(
                    """
                    INSERT INTO vlm_annotations (
                        asset_id, model_config_id, is_active,
                        scene_summary, tags_json, subjects_json, objects_json,
                        setting, lighting, mood_json, dominant_colors_json, ocr_text,
                        inferred_location_json, vlm_location_confidence,
                        quality_sharpness, quality_exposure, quality_framing,
                        is_screenshot_or_doc, aesthetic_tier,
                        raw_response_json, proxy_tier_used, inference_ms,
                        prompt_tokens, completion_tokens
                    )
                    VALUES (
                        ?, ?, 1,
                        ?, ?, ?, '[]',
                        ?, ?, ?, ?, ?,
                        ?, ?,
                        ?, ?, ?,
                        ?, ?,
                        ?, ?, ?,
                        ?, ?
                    )
                    ON CONFLICT(asset_id, model_config_id) DO UPDATE SET
                        is_active               = 1,
                        scene_summary           = excluded.scene_summary,
                        tags_json               = excluded.tags_json,
                        subjects_json           = excluded.subjects_json,
                        setting                 = excluded.setting,
                        lighting                = excluded.lighting,
                        mood_json               = excluded.mood_json,
                        dominant_colors_json    = excluded.dominant_colors_json,
                        ocr_text                = excluded.ocr_text,
                        inferred_location_json  = excluded.inferred_location_json,
                        vlm_location_confidence = excluded.vlm_location_confidence,
                        quality_sharpness       = excluded.quality_sharpness,
                        quality_exposure        = excluded.quality_exposure,
                        quality_framing         = excluded.quality_framing,
                        is_screenshot_or_doc    = excluded.is_screenshot_or_doc,
                        aesthetic_tier          = excluded.aesthetic_tier,
                        raw_response_json       = excluded.raw_response_json,
                        proxy_tier_used         = excluded.proxy_tier_used,
                        inference_ms            = excluded.inference_ms,
                        prompt_tokens           = excluded.prompt_tokens,
                        completion_tokens       = excluded.completion_tokens,
                        created_at              = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    RETURNING id
                    """,
                    (
                        target_asset_id,
                        model_config_id,
                        analysis.scene_summary,
                        json.dumps(analysis.tags),
                        json.dumps(analysis.subjects),
                        analysis.setting,
                        analysis.lighting,
                        json.dumps(analysis.mood),
                        json.dumps(analysis.dominant_colors),
                        analysis.ocr_text,
                        inferred_loc_json,
                        inferred_loc_conf,
                        analysis.quality.sharpness,
                        analysis.quality.exposure,
                        analysis.quality.framing,
                        1 if analysis.quality.is_screenshot_or_doc else 0,
                        analysis.quality.aesthetic_tier,
                        json.dumps(resp.data, separators=(",", ":")),
                        proxy_tier,
                        latency_ms,
                        int(resp.input_tokens),
                        int(resp.output_tokens),
                    ),
                ).fetchone()
                annotation_id = int(ann_row["id"])

                wconn.execute(
                    """
                    UPDATE assets
                    SET has_vlm = 1,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (target_asset_id,),
                )

                # Strict GPS/user precedence: ONLY write vlm_inferred if no exif_gps/user_override
                # exists AND confidence >= min_loc_conf (default 0.75).
                if (
                    not gps_known
                    and infer_missing_gps
                    and inferred_loc is not None
                    and inferred_loc.confidence >= min_loc_conf
                ):
                    display_path = _build_inferred_display_path(
                        inferred_loc.country,
                        inferred_loc.region,
                        inferred_loc.city,
                        inferred_loc.landmark,
                    )
                    if display_path:
                        existing_loc = wconn.execute(
                            "SELECT source, is_user_locked FROM asset_locations WHERE asset_id = ?",
                            (target_asset_id,),
                        ).fetchone()
                        can_write_vlm_loc = existing_loc is None or (
                            str(existing_loc["source"]) == "vlm_inferred"
                            and int(existing_loc["is_user_locked"]) == 0
                        )
                        if can_write_vlm_loc:
                            wconn.execute(
                                """
                                INSERT INTO asset_locations (
                                    asset_id, country_name, admin1_name, city_name,
                                    neighborhood_or_landmark, display_path,
                                    source, confidence, vlm_annotation_id, is_user_locked, updated_at
                                )
                                VALUES (
                                    ?, ?, ?, ?,
                                    ?, ?,
                                    'vlm_inferred', ?, ?, 0, strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                                )
                                ON CONFLICT(asset_id) DO UPDATE SET
                                    country_name             = excluded.country_name,
                                    admin1_name              = excluded.admin1_name,
                                    city_name                = excluded.city_name,
                                    neighborhood_or_landmark = excluded.neighborhood_or_landmark,
                                    display_path             = excluded.display_path,
                                    source                   = 'vlm_inferred',
                                    confidence               = excluded.confidence,
                                    vlm_annotation_id        = excluded.vlm_annotation_id,
                                    updated_at               = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                                WHERE asset_locations.source = 'vlm_inferred'
                                  AND asset_locations.is_user_locked = 0
                                """,
                                (
                                    target_asset_id,
                                    inferred_loc.country,
                                    inferred_loc.region,
                                    inferred_loc.city,
                                    inferred_loc.landmark,
                                    display_path,
                                    inferred_loc.confidence,
                                    annotation_id,
                                ),
                            )

                if sync_asset_search_doc(wconn, target_asset_id):
                    enqueue_job(
                        wconn,
                        lane="ingest_fast",
                        job_type="text_embed",
                        dedupe_key=f"text_embed:{target_asset_id}",
                        priority=80,
                        asset_id=target_asset_id,
                    )

                pet_reid_enabled = (
                    (get_setting(wconn, "pet_reid_enabled", "true") or "true").strip().lower()
                    == "true"
                )
                if pet_reid_enabled and is_pet_tag_list([*analysis.tags, *analysis.subjects]):
                    enqueue_job(
                        wconn,
                        lane="face_cpu",
                        job_type="pet_detect",
                        dedupe_key=f"pet_detect:{target_asset_id}",
                        priority=120,
                        asset_id=target_asset_id,
                    )

                # Cancel any pending queued local vlm_tag job for this asset so Local & Cloud AI
                # never duplicate work on the same photo!
                cancelled_cur = wconn.execute(
                    """
                    UPDATE jobs
                    SET status = 'cancelled',
                        error_code = 'SUPERSEDED_BY_CLOUD_VLM',
                        last_error = 'Cancelled because photo was tagged by Cloud AI',
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE asset_id = ?
                      AND job_type = 'vlm_tag'
                      AND lane = 'vlm_local'
                      AND status = 'queued'
                    """,
                    (target_asset_id,),
                )
                cancelled_local_jobs = int(cancelled_cur.rowcount)

                if resp.input_tokens > 0 or resp.output_tokens > 0:
                    actual_cost = compute_cloud_text_cost_usd(
                        wconn, provider, model_id, resp.input_tokens, resp.output_tokens
                    )
                else:
                    actual_cost = per_asset_est_cost

                ledger_id = record_ai_usage(
                    wconn,
                    approval_id=approval_id,
                    asset_id=target_asset_id,
                    job_id=job_id,
                    provider=provider,
                    model_id=model_id,
                    operation_type=job_type,
                    proxy_width=first_w,
                    proxy_height=first_h,
                    proxy_bytes=total_proxy_bytes,
                    input_tokens=resp.input_tokens,
                    output_tokens=resp.output_tokens,
                    estimated_cost_usd=actual_cost,
                    latency_ms=latency_ms,
                    http_status=resp.http_status,
                    status="succeeded",
                )

                # For bulk cloud_vlm_tag approvals (asset_count > 1), keep approval active until
                # all approved batch jobs finish or expires_at (12-hour TTL).
                if total_approved_assets <= 1:
                    mark_approval_consumed(wconn, approval_id)
                else:
                    has_remaining = wconn.execute(
                        """
                        SELECT 1
                        FROM jobs
                        WHERE approval_id = ?
                          AND job_type = 'cloud_vlm_tag'
                          AND status IN ('queued', 'leased', 'running', 'paused')
                          AND (? IS NULL OR id != ?)
                        LIMIT 1
                        """,
                        (approval_id, job_id, job_id),
                    ).fetchone()
                    if has_remaining is None:
                        mark_approval_consumed(wconn, approval_id)

            return {
                "operation_type": job_type,
                "asset_id": target_asset_id,
                "provider": provider,
                "model_id": model_id,
                "annotation_id": annotation_id,
                "cancelled_local_jobs": cancelled_local_jobs,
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
                provider=provider,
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


def _parse_and_clamp_recipe(
    raw: dict[str, Any],
    *,
    valid_lut_ids: set[str] | None = None,
) -> ParametricRecipe:
    """Safely parse potentially out-of-range LLM numbers and apply restrained AI clamping."""

    def _f(key: str, lo: float, hi: float, default: float = 0.0) -> float:
        val = raw.get(key, default)
        try:
            f = float(val)
        except (TypeError, ValueError):
            f = default
        return max(lo, min(hi, f))

    nested_crop = raw.get("crop")
    if isinstance(nested_crop, dict):
        raw_cx = nested_crop.get("x", nested_crop.get("crop_x", raw.get("crop_x", 0.0)))
        raw_cy = nested_crop.get("y", nested_crop.get("crop_y", raw.get("crop_y", 0.0)))
        raw_cw = nested_crop.get("w", nested_crop.get("crop_w", raw.get("crop_w", 1.0)))
        raw_ch = nested_crop.get("h", nested_crop.get("crop_h", raw.get("crop_h", 1.0)))
    else:
        raw_cx = raw.get("crop_x", 0.0)
        raw_cy = raw.get("crop_y", 0.0)
        raw_cw = raw.get("crop_w", 1.0)
        raw_ch = raw.get("crop_h", 1.0)

    def _f_val(val: Any, lo: float, hi: float, default: float) -> float:
        try:
            f = float(val)
        except (TypeError, ValueError):
            f = default
        return max(lo, min(hi, f))

    cx = _f_val(raw_cx, 0.0, 0.9, 0.0)
    cy = _f_val(raw_cy, 0.0, 0.9, 0.0)
    cw = _f_val(raw_cw, 0.1, 1.0 - cx, 1.0 - cx)
    ch = _f_val(raw_ch, 0.1, 1.0 - cy, 1.0 - cy)

    temp_k_raw = raw.get("temperature_k")
    temp_k: int | None = None
    if temp_k_raw is not None:
        with contextlib.suppress(TypeError, ValueError):
            temp_k = max(2000, min(12000, int(round(float(temp_k_raw)))))

    temp_shift_val = raw.get("temp_shift")
    if temp_shift_val is None and raw.get("temperature") is not None:
        with contextlib.suppress(TypeError, ValueError):
            t_alias = float(raw["temperature"])
            if 2000.0 <= t_alias <= 12000.0 and temp_k is None:
                temp_k = int(round(t_alias))
            else:
                temp_shift_val = t_alias

    lut_id: str | None = None
    raw_lut = raw.get("lut_id")
    if isinstance(raw_lut, str) and raw_lut.strip():
        cand_lut = raw_lut.strip()
        if valid_lut_ids is None or cand_lut in valid_lut_ids:
            lut_id = cand_lut

    raw_lut_strength = raw.get("lut_strength", raw.get("lut_intensity", 0.5))
    lut_strength = _f_val(raw_lut_strength, 0.0, 1.0, 0.5)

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
        temp_shift=_f_val(temp_shift_val, -100.0, 100.0, 0.0),
        tint=_f("tint", -100.0, 100.0, 0.0),
        vibrance=_f("vibrance", -100.0, 100.0, 0.0),
        saturation=_f("saturation", -100.0, 100.0, 0.0),
        clarity=_f("clarity", -100.0, 100.0, 0.0),
        lut_id=lut_id,
        lut_strength=lut_strength,
    )
    return clamp_ai_parametric_recipe(base)
