"""Local llama-server VLM client, /v1/models prober, polite /slots yield, and strict GPS precedence."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import logging
import re
import sqlite3
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.assets import sync_asset_search_doc
from mirrormere.db.queries.jobs import enqueue_job
from mirrormere.db.queries.settings import get_setting
from mirrormere.models import LlamaModelInfo, LlamaProbeResponse, VlmPhotoAnalysis
from mirrormere.worker.handlers.pets import is_pet_tag_list
from mirrormere.worker.handlers.proxies import ensure_proxy

logger = logging.getLogger(__name__)

DEFAULT_LLAMA_BASE_URL = "http://127.0.0.1:1234"
DEFAULT_FAST_OVERNIGHT_MODEL = "qwen/qwen3.5-4b"
COLD_WAKE_TIMEOUT_S = 120.0

_VISION_NAME_HINTS = (
    "qwen4",
    "qwen3.5",
    "qwen3.8",
    "qwen2.5-vl",
    "qwen2-vl",
    "qwen-vl",
    "gemma-4",
    "gemma-3",
    "llava",
    "pixtral",
    "minicpm-v",
    "internvl",
    "inkling",
    "vision",
    "-vl",
    "_vl",
)

_SYSTEM_PROMPT = (
    "You analyze personal photographs for a local search catalog. "
    "Output strictly valid JSON matching the schema. Never guess personal names of people. "
    "Only populate inferred_location if GPS_KNOWN is false and visual evidence is strong; "
    "otherwise set inferred_location to null."
)


class VlmTransientError(RuntimeError):
    """Raised on transient local llama-server states that should NOT burn job retry attempts."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code


def _is_model_loaded(entry: dict[str, Any]) -> bool:
    status = entry.get("status")
    if isinstance(status, dict):
        return str(status.get("value", "")).strip().lower() == "loaded"
    if isinstance(status, str):
        return status.strip().lower() == "loaded"
    if "loaded" in entry:
        return bool(entry["loaded"])
    # Standard single-model OpenAI /v1/models responses omit `status`; treat listed model as loaded
    return True


def _is_model_vision(entry: dict[str, Any], model_id: str) -> bool:
    status = entry.get("status")
    has_mmproj = False
    if isinstance(status, dict):
        args = status.get("args")
        preset = status.get("preset")
        if isinstance(args, list) and any(str(a) == "--mmproj" for a in args):
            has_mmproj = True
        if isinstance(preset, str) and "mmproj" in preset.lower():
            has_mmproj = True

    meta = entry.get("meta")
    if isinstance(meta, dict) and (meta.get("has_vision") or meta.get("multimodal") or "mmproj" in meta):
        has_mmproj = True

    # Support both top-level `input_modalities` (e.g. mlx-serve) and `architecture.input_modalities` (llama-server)
    arch = entry.get("architecture")
    modality_sources: list[Any] = [entry.get("input_modalities")]
    if isinstance(arch, dict):
        modality_sources.append(arch.get("input_modalities"))
        modality_sources.append(arch.get("modalities"))

    for modalities in modality_sources:
        if isinstance(modalities, list) and modalities:
            lowered_mods = {str(m).strip().lower() for m in modalities}
            if lowered_mods & {"image", "vision", "multimodal"}:
                return True
            if has_mmproj:
                return True
            if lowered_mods == {"text"}:
                return False

    caps = entry.get("capabilities")
    if isinstance(caps, list):
        lowered_caps = {str(c).strip().lower() for c in caps}
        if lowered_caps & {"vision", "image", "multimodal"}:
            return True
    elif isinstance(caps, dict) and (
        caps.get("vision") or caps.get("multimodal") or caps.get("image")
    ):
        return True

    if has_mmproj:
        return True

    lowered_id = model_id.lower()
    return any(hint in lowered_id for hint in _VISION_NAME_HINTS)


def probe_llama_server(
    base_url: str,
    timeout: float = 5.0,
    *,
    client: httpx.Client | None = None,
) -> LlamaProbeResponse:
    """Query `GET <base_url>/v1/models` and parse loaded & vision capabilities."""
    url = f"{base_url.rstrip('/')}/v1/models"
    own_client = client is None
    http = client if client is not None else httpx.Client(timeout=timeout)
    try:
        resp = http.get(url, timeout=timeout)
        if resp.status_code != 200:
            return LlamaProbeResponse(
                reachable=False,
                models=[],
                error=f"HTTP {resp.status_code} from {url}",
            )
        payload = resp.json()
    except Exception as exc:
        return LlamaProbeResponse(reachable=False, models=[], error=str(exc))
    finally:
        if own_client:
            http.close()

    raw_items: list[Any] = []
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            raw_items = payload["data"]
        elif isinstance(payload.get("models"), list):
            raw_items = payload["models"]
    elif isinstance(payload, list):
        raw_items = payload

    models: list[LlamaModelInfo] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or item.get("name") or "").strip()
        if not mid:
            continue
        models.append(
            LlamaModelInfo(
                id=mid,
                loaded=_is_model_loaded(item),
                is_vision=_is_model_vision(item, mid),
            )
        )

    return LlamaProbeResponse(reachable=True, models=models, error=None)


def _read_setting_with_aliases(
    conn: sqlite3.Connection,
    keys: tuple[str, ...],
    default: str,
) -> str:
    """Read the most recently updated value among aliased app_settings keys."""
    placeholders = ",".join("?" for _ in keys)
    rows = conn.execute(
        f"SELECT key, value_json, updated_at FROM app_settings WHERE key IN ({placeholders})",
        keys,
    ).fetchall()
    if not rows:
        return default
    if len(rows) == 1:
        return str(rows[0]["value_json"])
    # Pick the row with the newest updated_at; break ties by order in `keys` (later alias wins if non-default)
    by_key = {str(r["key"]): (str(r["value_json"]), str(r["updated_at"])) for r in rows}
    best_key = max(
        by_key.keys(),
        key=lambda k: (by_key[k][1], 1 if by_key[k][0] != default else 0, keys.index(k)),
    )
    return by_key[best_key][0]


def _check_slots_busy(
    base_url: str,
    *,
    client: httpx.Client,
    timeout: float = 3.0,
    loaded_models: Sequence[str] | None = None,
) -> None:
    """Politely check `GET /slots`; raise VlmTransientError if busy or offline.

    In llama-server router mode, `GET /slots` without `?model=` returns HTTP 400.
    When zero models are loaded (`loaded_models == []`), the router is idle so we
    skip `/slots` entirely (never triggering accidental autoload). When a model is
    loaded and `/slots` returns 400, we query `/slots?model=<loaded_model>` only
    for an already-loaded model.
    """
    if loaded_models is not None and len(loaded_models) == 0:
        return

    url = f"{base_url.rstrip('/')}/slots"
    try:
        resp = client.get(url, timeout=timeout)
        if resp.status_code == 400 and loaded_models:
            # llama-server router mode requires ?model=<already_loaded_model>
            resp = client.get(url, params={"model": loaded_models[0]}, timeout=timeout)
    except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError) as exc:
        raise VlmTransientError("LLAMA_OFFLINE", f"llama-server unreachable on /slots: {exc}") from exc
    except httpx.HTTPError:
        return

    if resp.status_code in (400, 404, 405, 501):
        # /slots endpoint disabled, unsupported, or router has no active model context
        return
    if resp.status_code in (503, 429):
        raise VlmTransientError("LLAMA_BUSY", f"llama-server /slots returned HTTP {resp.status_code}")
    if resp.status_code >= 500:
        raise VlmTransientError("LLAMA_OFFLINE", f"llama-server /slots error HTTP {resp.status_code}")
    if resp.status_code != 200:
        return

    try:
        slots = resp.json()
    except ValueError:
        return

    if isinstance(slots, list) and slots:
        processing_flags: list[bool] = []
        for s in slots:
            if not isinstance(s, dict):
                continue
            if "is_processing" in s:
                processing_flags.append(bool(s["is_processing"]))
            elif "state" in s and isinstance(s["state"], int):
                processing_flags.append(s["state"] != 0)
        if processing_flags and all(processing_flags):
            raise VlmTransientError("LLAMA_BUSY", "All llama-server inference slots are currently busy")


def _select_vision_model(
    probe: LlamaProbeResponse,
    *,
    policy: str,
    pinned_model: str,
    allow_model_swap: bool,
    model_override: str | None = None,
) -> str:
    loaded_vision = [m for m in probe.models if m.loaded and m.is_vision]
    all_vision = [m for m in probe.models if m.is_vision]
    all_vision_ids = {m.id for m in all_vision}
    loaded_ids = {m.id for m in probe.models if m.loaded}

    if model_override:
        if allow_model_swap or model_override in loaded_ids or not loaded_ids:
            return model_override
        raise VlmTransientError(
            "LLAMA_MODEL_MISMATCH",
            f"Requested model {model_override!r} is not loaded and vlm_allow_model_swap=false",
        )

    if policy == "fast_overnight":
        target = pinned_model or DEFAULT_FAST_OVERNIGHT_MODEL
        if allow_model_swap or target in loaded_ids or not loaded_ids:
            return target
        raise VlmTransientError(
            "LLAMA_MODEL_MISMATCH",
            f"Overnight model {target!r} is not loaded and vlm_allow_model_swap=false",
        )

    if policy in ("pinned", "pinned_model") and pinned_model:
        if allow_model_swap or pinned_model in loaded_ids or not loaded_ids:
            return pinned_model
        raise VlmTransientError(
            "LLAMA_MODEL_MISMATCH",
            f"Pinned model {pinned_model!r} is not loaded and vlm_allow_model_swap=false",
        )

    # Default policy: prefer_loaded_vision
    if loaded_vision:
        return loaded_vision[0].id

    # When zero models are loaded (e.g. llama-server router slept after sleep-idle-seconds),
    # waking a vision model never evicts an active interactive model.
    if not loaded_ids:
        if pinned_model and (not probe.models or pinned_model in all_vision_ids):
            return pinned_model
        if all_vision:
            return all_vision[0].id

    if allow_model_swap:
        if pinned_model:
            return pinned_model
        if all_vision:
            return all_vision[0].id

    raise VlmTransientError(
        "LLAMA_MODEL_MISMATCH",
        "No vision model currently loaded on llama-server and vlm_allow_model_swap=false",
    )


def _proxy_to_jpeg_data_uri(proxy_path: Path) -> str:
    """Convert cached proxy WebP to stripped JPEG base64 data URI in memory."""
    with Image.open(proxy_path) as img:
        rgb = img.convert("RGB")
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=85)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


_THINK_BLOCK_RE = re.compile(r"<think\b[^>]*>.*?</think>", re.IGNORECASE | re.DOTALL)
_UNCLOSED_THINK_RE = re.compile(r"^\s*<think\b[^>]*>", re.IGNORECASE)
_STRAY_CLOSE_THINK_RE = re.compile(r"</think>", re.IGNORECASE)


def _extract_json_content(raw_content: Any) -> str:
    if isinstance(raw_content, list):
        parts = [
            str(part.get("text", ""))
            for part in raw_content
            if isinstance(part, dict) and part.get("type") == "text"
        ]
        text = "".join(parts).strip()
    else:
        text = str(raw_content or "").strip()

    # Strip closed <think>...</think> blocks (case-insensitive, multiline)
    text = _THINK_BLOCK_RE.sub("", text).strip()

    # Strip unclosed leading <think> preamble before a fenced block or JSON object
    if _UNCLOSED_THINK_RE.match(text):
        fence_idx = text.find("```")
        brace_idx = text.find("{")
        if fence_idx != -1 and (brace_idx == -1 or fence_idx < brace_idx):
            text = text[fence_idx:].strip()
        elif brace_idx != -1:
            text = text[brace_idx:].strip()

    # Strip orphaned leading ...</think> preamble if the template injected <think> in prompt
    close_match = _STRAY_CLOSE_THINK_RE.search(text)
    if close_match is not None:
        brace_idx = text.find("{")
        if brace_idx == -1 or close_match.end() <= brace_idx:
            text = text[close_match.end() :].strip()

    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()
    return text


def _build_inferred_display_path(
    country: str | None,
    region: str | None,
    city: str | None,
    landmark: str | None,
) -> str:
    parts: list[str] = []
    for item in (country, region, city, landmark):
        if item and item.strip():
            cleaned = item.strip()
            if not parts or parts[-1].lower() != cleaned.lower():
                parts.append(cleaned)
    return " > ".join(parts)


def process_vlm_tag(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    model_override: str | None = None,
    prompt_version: str = "v1",
    force_retag: bool = False,
    http_client: httpx.Client | None = None,
    cold_wake_timeout_s: float = COLD_WAKE_TIMEOUT_S,
) -> int:
    """Run local llama-server VLM analysis for an asset and persist versioned annotations.

    Respects `vlm_allow_model_swap`, polite `/slots` yielding, strict GBNF JSON schema validation,
    and strict GPS/user location precedence (VLM inferred_location only written when no
    `exif_gps` or `user_override` exists AND confidence >= threshold).
    """
    with db.read_conn() as rconn:
        asset = rconn.execute(
            """
            SELECT a.id, a.captured_year, a.captured_month, a.has_gps,
                   m.camera_make, m.camera_model
            FROM assets a
            LEFT JOIN asset_metadata m ON m.asset_id = a.id
            WHERE a.id = ?
            """,
            (asset_id,),
        ).fetchone()
        if asset is None:
            raise ValueError(f"Asset {asset_id} not found")

        # Skip redundant VLM inference when asset already has an active annotation
        # (e.g. already tagged by Cloud AI or prior Local AI before an EXIF GPS write re-scan),
        # unless the caller explicitly requested a re-tag or a specific model override.
        if not force_retag and model_override is None:
            existing_vlm = rconn.execute(
                "SELECT id FROM vlm_annotations WHERE asset_id = ? AND is_active = 1 LIMIT 1",
                (asset_id,),
            ).fetchone()
            if existing_vlm is not None:
                logger.info(
                    "Skipping redundant VLM inference for asset %d (active annotation %d already exists)",
                    asset_id,
                    int(existing_vlm["id"]),
                )
                return 0

        # Skip redundant VLM inference on secondary exact duplicates when primary already has VLM
        if not force_retag and model_override is None:
            dup_primary = rconn.execute(
                """
                SELECT ap.primary_asset_id
                FROM asset_pairs ap
                JOIN vlm_annotations v
                  ON v.asset_id = ap.primary_asset_id AND v.is_active = 1
                WHERE ap.secondary_asset_id = ?
                  AND ap.pair_type = 'exact_duplicate'
                  AND ap.status = 'active'
                LIMIT 1
                """,
                (asset_id,),
            ).fetchone()
            if dup_primary is not None:
                logger.info(
                    "Skipping redundant VLM inference for exact duplicate asset %d (primary %d already tagged)",
                    asset_id,
                    int(dup_primary["primary_asset_id"]),
                )
                return 0

        loc_row = rconn.execute(
            "SELECT source, is_user_locked FROM asset_locations WHERE asset_id = ?",
            (asset_id,),
        ).fetchone()

        base_url = _read_setting_with_aliases(
            rconn, ("vlm_base_url", "llama_base_url"), DEFAULT_LLAMA_BASE_URL
        ).strip()
        policy = _read_setting_with_aliases(
            rconn, ("vlm_backfill_policy",), "prefer_loaded_vision"
        ).strip()
        pinned_model = _read_setting_with_aliases(
            rconn, ("vlm_pinned_model", "vlm_backfill_model"), "qwen/qwen3.5-4b"
        ).strip()
        allow_model_swap = (
            _read_setting_with_aliases(rconn, ("vlm_allow_model_swap",), "false").strip().lower()
            == "true"
        )
        yield_on_busy = (
            _read_setting_with_aliases(rconn, ("vlm_yield_on_busy",), "true").strip().lower()
            == "true"
        )
        infer_missing_gps = (
            _read_setting_with_aliases(
                rconn, ("vlm_missing_gps_fallback", "vlm_infer_missing_gps"), "true"
            )
            .strip()
            .lower()
            == "true"
        )
        try:
            min_loc_conf = float(
                _read_setting_with_aliases(rconn, ("vlm_location_min_confidence",), "0.75")
            )
        except ValueError:
            min_loc_conf = 0.75

    gps_known = bool(asset["has_gps"]) or (
        loc_row is not None
        and (
            str(loc_row["source"]) in ("exif_gps", "user_override")
            or int(loc_row["is_user_locked"]) == 1
        )
    )

    own_client = http_client is None
    client = http_client if http_client is not None else httpx.Client(timeout=cold_wake_timeout_s)
    try:
        # 1. Probe /v1/models
        probe = probe_llama_server(base_url, timeout=5.0, client=client)
        if not probe.reachable:
            raise VlmTransientError(
                "LLAMA_OFFLINE", probe.error or f"llama-server unreachable at {base_url}"
            )

        selected_model = _select_vision_model(
            probe,
            policy=policy,
            pinned_model=pinned_model,
            allow_model_swap=allow_model_swap,
            model_override=model_override,
        )

        # 2. Polite /slots check before committing inference
        loaded_models = [m.id for m in probe.models if m.loaded]
        if yield_on_busy:
            _check_slots_busy(
                base_url,
                client=client,
                timeout=3.0,
                loaded_models=loaded_models,
            )

        # 3. Ensure vlm_1024 proxy exists (strictly proxy cache, never original file)
        proxy_path = ensure_proxy(db, config, asset_id, "vlm_1024")
        data_uri = _proxy_to_jpeg_data_uri(proxy_path)

        # 4. Build metadata context & strict JSON schema request
        cam_parts = [p for p in (asset["camera_make"], asset["camera_model"]) if p]
        camera_str = " ".join(str(p) for p in cam_parts) if cam_parts else "unknown"
        captured_month = f"{int(asset['captured_year']):04d}-{int(asset['captured_month']):02d}"
        user_text = (
            f"Analyze this photo. Metadata context: "
            f"GPS_KNOWN={'true' if gps_known else 'false'}, "
            f"captured_month={captured_month}, camera={camera_str}."
        )

        strict_rf = VlmPhotoAnalysis.response_format_for_llama()
        base_messages = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_text},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            },
        ]
        schema_json_hint = json.dumps(
            strict_rf["json_schema"]["schema"], separators=(",", ":")
        )
        fallback_messages = [
            {
                "role": "system",
                "content": (
                    f"{_SYSTEM_PROMPT} Respond with a single JSON object matching this schema: "
                    f"{schema_json_hint}"
                ),
            },
            base_messages[1],
        ]

        # Graceful fallback ladder for local OpenAI-compatible servers (llama-server, mlx-serve,
        # LM Studio, mlx_vlm) that may reject `chat_template_kwargs` or `json_schema` with HTTP 400/422.
        request_attempts: list[dict[str, Any]] = [
            {
                "model": selected_model,
                "temperature": 0.1,
                "max_tokens": 1536,
                "chat_template_kwargs": {"enable_thinking": False},
                "messages": base_messages,
                "response_format": strict_rf,
            },
            {
                "model": selected_model,
                "temperature": 0.1,
                "max_tokens": 1536,
                "messages": base_messages,
                "response_format": strict_rf,
            },
            {
                "model": selected_model,
                "temperature": 0.1,
                "max_tokens": 1536,
                "messages": fallback_messages,
                "response_format": {"type": "json_object"},
            },
            {
                "model": selected_model,
                "temperature": 0.1,
                "max_tokens": 1536,
                "messages": fallback_messages,
            },
        ]

        t0 = time.monotonic()
        chat_url = f"{base_url.rstrip('/')}/v1/chat/completions"
        resp: httpx.Response | None = None
        for idx, attempt_body in enumerate(request_attempts):
            try:
                resp = client.post(chat_url, json=attempt_body, timeout=cold_wake_timeout_s)
            except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError) as exc:
                raise VlmTransientError("LLAMA_OFFLINE", f"llama-server request failed: {exc}") from exc
            if resp.status_code not in (400, 422) or idx == len(request_attempts) - 1:
                break
            logger.info(
                "Local VLM endpoint returned HTTP %d on attempt %d; retrying with relaxed payload",
                resp.status_code,
                idx + 1,
            )
        assert resp is not None

        inference_ms = int((time.monotonic() - t0) * 1000)

        if resp.status_code in (503, 429):
            raise VlmTransientError("LLAMA_BUSY", f"llama-server returned HTTP {resp.status_code}")
        if resp.status_code >= 500:
            raise VlmTransientError(
                "LLAMA_OFFLINE", f"llama-server server error HTTP {resp.status_code}"
            )
        if resp.status_code != 200:
            raise RuntimeError(
                f"llama-server returned HTTP {resp.status_code}: {resp.text[:300]}"
            )

        resp_json = resp.json()
    finally:
        if own_client:
            client.close()

    choices = resp_json.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        raise ValueError("llama-server response missing choices[0]")
    raw_content = choices[0].get("message", {}).get("content")
    json_str = _extract_json_content(raw_content)
    parsed = json.loads(json_str)
    if isinstance(parsed, str):
        with contextlib.suppress(ValueError):
            parsed = json.loads(parsed)
    if isinstance(parsed, list) and len(parsed) == 1 and isinstance(parsed[0], dict):
        parsed = parsed[0]
    if not isinstance(parsed, dict):
        raise ValueError(
            f"llama-server JSON response must be a JSON object (got {type(parsed).__name__})"
        )
    analysis = VlmPhotoAnalysis.from_vlm_payload(parsed)

    usage = resp_json.get("usage") if isinstance(resp_json.get("usage"), dict) else {}
    prompt_tokens = usage.get("prompt_tokens")
    completion_tokens = usage.get("completion_tokens")

    # Enforce rule: never persist inferred_location when GPS is known
    inferred_loc = None if gps_known else analysis.inferred_location
    inferred_loc_json = (
        inferred_loc.model_dump_json() if inferred_loc is not None else None
    )
    inferred_loc_conf = inferred_loc.confidence if inferred_loc is not None else None

    with db.write_tx() as wconn:
        # Ensure ai_model_configs row exists
        wconn.execute(
            """
            INSERT INTO ai_model_configs (provider, model_id, task_type, prompt_version, schema_version)
            VALUES ('llama_server', ?, 'vlm_tag', ?, 'v1')
            ON CONFLICT(provider, model_id, task_type, prompt_version, schema_version) DO NOTHING
            """,
            (selected_model, prompt_version),
        )
        mc_row = wconn.execute(
            """
            SELECT id FROM ai_model_configs
            WHERE provider = 'llama_server'
              AND model_id = ?
              AND task_type = 'vlm_tag'
              AND prompt_version = ?
              AND schema_version = 'v1'
            """,
            (selected_model, prompt_version),
        ).fetchone()
        assert mc_row is not None
        model_config_id = int(mc_row["id"])

        # Deactivate any prior active annotation for this asset before activating new version
        wconn.execute(
            "UPDATE vlm_annotations SET is_active = 0 WHERE asset_id = ? AND is_active = 1",
            (asset_id,),
        )

        cur = wconn.execute(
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
                ?, 'vlm_1024', ?,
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
                inference_ms            = excluded.inference_ms,
                prompt_tokens           = excluded.prompt_tokens,
                completion_tokens       = excluded.completion_tokens,
                created_at              = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            RETURNING id
            """,
            (
                asset_id,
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
                json.dumps(resp_json, separators=(",", ":")),
                inference_ms,
                int(prompt_tokens) if prompt_tokens is not None else None,
                int(completion_tokens) if completion_tokens is not None else None,
            ),
        )
        annotation_id = int(cur.fetchone()["id"])

        wconn.execute(
            """
            UPDATE assets
            SET has_vlm = 1,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (asset_id,),
        )

        # Cancel any pending queued cloud_vlm_tag jobs for this asset so Cloud AI
        # never spends API credits re-tagging a photo already tagged by Local AI.
        wconn.execute(
            """
            UPDATE jobs
            SET status = 'cancelled',
                worker_id = NULL,
                leased_at = NULL,
                lease_expires_at = NULL,
                error_code = 'SUPERSEDED_BY_LOCAL_VLM',
                last_error = 'Cancelled because photo was tagged by Local AI',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE asset_id = ?
              AND job_type = 'cloud_vlm_tag'
              AND lane = 'cloud_optin'
              AND status = 'queued'
            """,
            (asset_id,),
        )

        # Strict GPS/user precedence: ONLY write vlm_inferred when no exif_gps/user_override exists
        # AND confidence >= min_loc_conf (default 0.75).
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
                    (asset_id,),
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
                            asset_id,
                            inferred_loc.country,
                            inferred_loc.region,
                            inferred_loc.city,
                            inferred_loc.landmark,
                            display_path,
                            inferred_loc.confidence,
                            annotation_id,
                        ),
                    )

        if sync_asset_search_doc(wconn, asset_id):
            enqueue_job(
                wconn,
                lane="ingest_fast",
                job_type="text_embed",
                dedupe_key=f"text_embed:{asset_id}",
                priority=80,
                asset_id=asset_id,
            )

        pet_reid_enabled = (
            (get_setting(wconn, "pet_reid_enabled", "true") or "true").strip().lower() == "true"
        )
        if pet_reid_enabled and is_pet_tag_list([*analysis.tags, *analysis.subjects]):
            enqueue_job(
                wconn,
                lane="face_cpu",
                job_type="pet_detect",
                dedupe_key=f"pet_detect:{asset_id}",
                priority=120,
                asset_id=asset_id,
            )

    return annotation_id
