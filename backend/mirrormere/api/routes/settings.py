"""Settings CRUD with alias normalization, write-only secrets, llama-server probe, and GeoNames status."""

from __future__ import annotations

import ipaddress
import socket
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from mirrormere import auth as auth_core
from mirrormere.api.events import EventHub
from mirrormere.api.security import is_request_remote
from mirrormere.config import BootstrapConfig, detect_hardware_profile
from mirrormere.db.connection import Database
from mirrormere.db.geonames import get_geonames_status
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import (
    AnthropicKeyRequest,
    GeoNamesStatusResponse,
    HardwareProfileOut,
    LlamaModelInfo,
    LlamaProbeResponse,
    OpenAICompatKeyRequest,
    SecretStatus,
    SettingsExportPayload,
    SettingsImportRequest,
    SettingsImportResponse,
    SettingsPatch,
    SettingsResponse,
)
from mirrormere.secrets import (
    ANTHROPIC_API_KEY_NAME,
    GEMINI_API_KEY_NAME,
    OPENAI_COMPAT_API_KEY_NAME,
    delete_secret,
    get_secret_status,
    set_secret,
)

router = APIRouter(prefix="/api/settings", tags=["settings"])

# Bidirectional key aliases keeping frontend SettingsView and DB seed keys 100% consistent
SETTING_KEY_ALIASES: tuple[tuple[str, str], ...] = (
    ("llama_base_url", "vlm_base_url"),
    ("xmp_export_default_mode", "xmp_export_mode"),
    ("cloud_model_reasoning", "cloud_model_default"),
    ("cloud_model_image", "cloud_model_cleanup"),
    ("vlm_backfill_model", "vlm_pinned_model"),
    ("vlm_infer_missing_gps", "vlm_missing_gps_fallback"),
)

_ALIAS_MAP: dict[str, str] = {}
for _fe_key, _db_key in SETTING_KEY_ALIASES:
    _ALIAS_MAP[_fe_key] = _db_key
    _ALIAS_MAP[_db_key] = _fe_key

# Strict allowlist of safe mutable runtime settings accepted by PATCH /api/settings & POST /api/settings/import.
# Explicitly FORBIDS oci_share_host, oci_share_dir, oci_share_ssh_key, share_public_origin,
# secrets, auth tokens, and internal worker/schema keys.
ALLOWED_MUTABLE_SETTINGS_KEYS: frozenset[str] = frozenset(
    {
        # General / UI / Offline / Theme
        "offline_mode",
        "theme_mode",
        "omarchy_theme_sync",
        "grid_density",
        "live_photo_stacking",
        "map_online_tiles",
        "geonames_enrich_landmarks",
        # Performance / Thermal / Storage / Backups
        "performance_profile",
        "pause_on_battery",
        "proxy_cache_max_gib",
        "disk_warn_free_gib",
        "backup_keep_daily",
        "backup_keep_weekly",
        "thermal_guard_enabled",
        "thermal_max_cpu_gpu_c",
        "thermal_max_nvme_c",
        "vlm_cooldown_seconds",
        # Per-lane concurrency overrides
        "lane_ui_urgent_concurrency",
        "lane_ingest_fast_concurrency",
        "lane_thumbs_concurrency",
        "lane_visual_embed_cpu_concurrency",
        "lane_face_cpu_concurrency",
        "lane_ocr_cpu_concurrency",
        "lane_audio_cpu_concurrency",
        "lane_vlm_local_concurrency",
        "lane_cloud_optin_concurrency",
        # Local AI / VLM / Embeddings / OCR / Audio / Pets
        "llama_base_url",
        "vlm_base_url",
        "vlm_backfill_policy",
        "vlm_backfill_model",
        "vlm_pinned_model",
        "vlm_allow_model_swap",
        "vlm_yield_on_busy",
        "vlm_infer_missing_gps",
        "vlm_missing_gps_fallback",
        "vlm_location_min_confidence",
        "text_embed_model",
        "visual_embed_model",
        "visual_text_model",
        "ocr_enabled",
        "audio_transcription_enabled",
        "whisper_model",
        "pet_reid_enabled",
        # Bursts / Duplicates / Faces
        "burst_window_seconds",
        "near_dup_hamming_threshold",
        "face_det_min_score",
        "face_auto_assign_threshold",
        "face_suggest_threshold",
        "face_min_margin",
        "face_cpu_threads",
        # XMP / Edits
        "xmp_export_default_mode",
        "xmp_export_mode",
        "xmp_naming_style",
        "xmp_ai_provenance",
        "likeness_refs_default",
        # Cloud AI (non-secret provider/model/budget configuration)
        "cloud_provider",
        "cloud_provider_tagging",
        "cloud_provider_reasoning",
        "cloud_monthly_budget_usd",
        "cloud_max_proxy_long_edge",
        "cloud_model_reasoning",
        "cloud_model_default",
        "cloud_model_image",
        "cloud_model_cleanup",
        "cloud_tag_model",
        "cloud_concurrency",
        "gemini_reasoning_model",
        "gemini_tag_model",
        "openai_compat_base_url",
        "openai_compat_model",
        "openai_compat_reasoning_model",
        "openai_compat_input_price_per_m",
        "openai_compat_output_price_per_m",
        "anthropic_model",
        "anthropic_reasoning_model",
    }
)

_FORBIDDEN_SETTINGS_KEYS: frozenset[str] = frozenset(
    {
        "oci_share_host",
        "oci_share_dir",
        "oci_share_ssh_key",
    }
)

_BLOCKED_SSRF_HOSTNAMES: frozenset[str] = frozenset(
    {
        "metadata.google.internal",
        "metadata.goog",
        "metadata",
        "instance-data",
    }
)


def _require_admin_request(request: Request) -> None:
    """Require role == 'admin' (defense-in-depth alongside LocalhostSecurityMiddleware)."""
    principal = getattr(request.state, "principal", None)
    if isinstance(principal, auth_core.AuthenticatedPrincipal):
        if principal.role != "admin":
            raise HTTPException(status_code=403, detail="Admin role required.")
        return
    if is_request_remote(request):
        raise HTTPException(status_code=401, detail="Authentication required.")


def _parse_obfuscated_ip(hostname: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse standard, IPv4-mapped IPv6, or decimal/hex/octal IPv4 literal hostnames."""
    cleaned = hostname.strip().lower().strip("[]").rstrip(".")
    if not cleaned:
        return None
    if "%" in cleaned:
        cleaned = cleaned.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(cleaned)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            return addr.ipv4_mapped
        return addr
    except ValueError:
        pass
    try:
        packed = socket.inet_aton(cleaned)
        return ipaddress.IPv4Address(packed)
    except OSError:
        return None


def validate_probe_target_url(
    base_url: str,
    *,
    is_remote: bool = False,
    resolve_dns: bool = False,
    label: str = "base URL",
) -> str:
    """Validate an HTTP(S) probe URL and block SSRF targets (cloud metadata, link-local, bad schemes)."""
    cleaned = base_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise ValueError(f"Invalid {label}: only http:// and https:// URLs are permitted.")
    if parsed.username or parsed.password:
        raise ValueError(f"Invalid {label}: embedded credentials are not permitted.")

    hostname = parsed.hostname.strip().lower().strip("[]").rstrip(".")
    if hostname in _BLOCKED_SSRF_HOSTNAMES:
        raise ValueError(f"Refusing to probe blocked metadata host {hostname!r}.")

    def _check_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
        if addr.is_link_local or addr.is_unspecified or addr.is_multicast or addr.is_reserved:
            raise ValueError(f"Refusing to probe restricted address {addr}.")
        if is_remote and (addr.is_loopback or addr.is_private):
            raise ValueError(f"Refusing to probe private/loopback address {addr} remotely.")

    literal_ip = _parse_obfuscated_ip(hostname)
    if literal_ip is not None:
        _check_ip(literal_ip)
    else:
        if is_remote and (hostname == "localhost" or hostname.endswith(".localhost")):
            raise ValueError(f"Refusing to probe loopback host {hostname!r} remotely.")
        if resolve_dns:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            try:
                infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
            except OSError:
                infos = []
            for info in infos:
                sockaddr = info[4]
                if sockaddr and sockaddr[0]:
                    resolved = _parse_obfuscated_ip(str(sockaddr[0]))
                    if resolved is not None:
                        _check_ip(resolved)

    return cleaned

_VISION_NAME_HINTS = (
    "vl",
    "vision",
    "qwen4",
    "qwen3.5",
    "qwen3.8",
    "gemma-4",
    "gemma4",
    "inkling",
    "llava",
    "pixtral",
    "internvl",
    "minicpm-v",
    "moondream",
)


class SettingsPatchResponse(BaseModel):
    settings_version: int
    settings: dict[str, str]


class GeminiApiKeyUpdate(BaseModel):
    api_key: str = Field(min_length=1, max_length=4096)


class LocalAiProbeRequest(BaseModel):
    base_url: str | None = None


def expand_setting_aliases(
    updates: dict[str, str],
    *,
    reject_disallowed: bool = True,
) -> dict[str, str]:
    """Validate against the safe allowlist and expand frontend/backend aliased keys."""
    expanded: dict[str, str] = {}
    for raw_key, raw_val in updates.items():
        key = str(raw_key).strip()
        if not key:
            continue
        low = key.lower()
        is_secret_like = (
            "api_key" in low
            or "secret" in low
            or "bearer_token" in low
            or "password" in low
            or "ssh_key" in low
            or "private_key" in low
        )
        if key in _FORBIDDEN_SETTINGS_KEYS or key not in ALLOWED_MUTABLE_SETTINGS_KEYS:
            if reject_disallowed:
                raise ValueError(f"Setting key {key!r} is not allowed.")
            continue
        if is_secret_like:
            if reject_disallowed:
                raise ValueError(f"Setting key {key!r} is not allowed.")
            continue
        val = str(raw_val)
        expanded[key] = val
        peer = _ALIAS_MAP.get(key)
        if peer and peer in ALLOWED_MUTABLE_SETTINGS_KEYS and peer not in updates:
            expanded[peer] = val

    # Keep omarchy_theme_sync and theme_mode aligned when only one is toggled
    if "omarchy_theme_sync" in expanded and "theme_mode" not in expanded:
        sync_on = expanded["omarchy_theme_sync"].strip().lower() in ("true", "1")
        expanded["theme_mode"] = "omarchy" if sync_on else "dark"
    elif "theme_mode" in expanded and "omarchy_theme_sync" not in expanded:
        expanded["omarchy_theme_sync"] = (
            "true" if expanded["theme_mode"].strip().lower() == "omarchy" else "false"
        )

    # Normalize Sprint 2A/2B/2C boolean toggles cleanly
    for bool_key in (
        "ocr_enabled",
        "map_online_tiles",
        "audio_transcription_enabled",
        "pet_reid_enabled",
        "likeness_refs_default",
        "xmp_ai_provenance",
        "thermal_guard_enabled",
    ):
        if bool_key in expanded:
            expanded[bool_key] = (
                "true" if expanded[bool_key].strip().lower() in ("true", "1", "yes") else "false"
            )

    if "thermal_max_cpu_gpu_c" in expanded:
        raw_val = expanded["thermal_max_cpu_gpu_c"].strip()
        try:
            parsed_cpu_gpu = float(raw_val)
            int_cpu_gpu = int(parsed_cpu_gpu)
            if parsed_cpu_gpu != float(int_cpu_gpu):
                raise ValueError
        except ValueError as exc:
            raise ValueError(
                "thermal_max_cpu_gpu_c must be an integer between 60 and 95"
            ) from exc
        if not (60 <= int_cpu_gpu <= 95):
            raise ValueError("thermal_max_cpu_gpu_c must be an integer between 60 and 95")
        expanded["thermal_max_cpu_gpu_c"] = str(int_cpu_gpu)

    if "thermal_max_nvme_c" in expanded:
        raw_val = expanded["thermal_max_nvme_c"].strip()
        try:
            parsed_nvme = float(raw_val)
            int_nvme = int(parsed_nvme)
            if parsed_nvme != float(int_nvme):
                raise ValueError
        except ValueError as exc:
            raise ValueError(
                "thermal_max_nvme_c must be an integer between 45 and 70"
            ) from exc
        if not (45 <= int_nvme <= 70):
            raise ValueError("thermal_max_nvme_c must be an integer between 45 and 70")
        expanded["thermal_max_nvme_c"] = str(int_nvme)

    if "vlm_cooldown_seconds" in expanded:
        raw_val = expanded["vlm_cooldown_seconds"].strip()
        try:
            parsed_cd = float(raw_val)
        except ValueError as exc:
            raise ValueError("vlm_cooldown_seconds must be a number between 0.0 and 30.0") from exc
        if not (0.0 <= parsed_cd <= 30.0):
            raise ValueError("vlm_cooldown_seconds must be a number between 0.0 and 30.0")
        expanded["vlm_cooldown_seconds"] = f"{round(parsed_cd, 1):.1f}"

    # Normalize cloud provider & per-task routing + concurrency cleanly
    if "cloud_provider" in expanded:
        norm_provider = expanded["cloud_provider"].strip().lower()
        if norm_provider not in ("gemini", "openai_compat", "anthropic"):
            raise ValueError("cloud_provider must be 'gemini', 'openai_compat', or 'anthropic'")
        expanded["cloud_provider"] = norm_provider

    for task_provider_key in ("cloud_provider_tagging", "cloud_provider_reasoning"):
        if task_provider_key in expanded:
            norm_tp = expanded[task_provider_key].strip().lower()
            if norm_tp not in ("", "gemini", "openai_compat", "anthropic"):
                raise ValueError(
                    f"{task_provider_key} must be '', 'gemini', 'openai_compat', or 'anthropic'"
                )
            expanded[task_provider_key] = norm_tp

    for model_key in ("openai_compat_reasoning_model", "anthropic_model", "anthropic_reasoning_model"):
        if model_key in expanded:
            norm_rm = expanded[model_key].strip()
            if len(norm_rm) > 256 or any(ord(ch) < 32 for ch in norm_rm):
                raise ValueError(
                    f"{model_key} must be a single-line model ID (max 256 chars)"
                )
            expanded[model_key] = norm_rm

    if "openai_compat_base_url" in expanded:
        expanded["openai_compat_base_url"] = validate_probe_target_url(
            expanded["openai_compat_base_url"],
            is_remote=False,
            resolve_dns=False,
            label="openai_compat_base_url",
        )

    if "cloud_concurrency" in expanded:
        raw_cc = expanded["cloud_concurrency"].strip()
        try:
            parsed_cc = float(raw_cc)
            int_cc = int(parsed_cc)
            if parsed_cc != float(int_cc):
                raise ValueError
        except ValueError as exc:
            raise ValueError("cloud_concurrency must be an integer between 1 and 16") from exc
        if not (1 <= int_cc <= 16):
            raise ValueError("cloud_concurrency must be an integer between 1 and 16")
        expanded["cloud_concurrency"] = str(int_cc)

    return expanded


def mirror_setting_aliases(raw_settings: dict[str, str]) -> dict[str, str]:
    """Ensure both frontend and backend setting alias names appear consistently in API responses."""
    mirrored = {
        k: v
        for k, v in raw_settings.items()
        if k not in _FORBIDDEN_SETTINGS_KEYS
        and "api_key" not in k.lower()
        and "secret" not in k.lower()
        and "bearer_token" not in k.lower()
        and "ssh_key" not in k.lower()
    }
    for fe_key, db_key in SETTING_KEY_ALIASES:
        if fe_key not in mirrored and db_key in mirrored:
            mirrored[fe_key] = mirrored[db_key]
        elif db_key not in mirrored and fe_key in mirrored:
            mirrored[db_key] = mirrored[fe_key]

    if "omarchy_theme_sync" not in mirrored:
        theme_mode = mirrored.get("theme_mode", "omarchy").strip().lower()
        mirrored["omarchy_theme_sync"] = "true" if theme_mode == "omarchy" else "false"

    # Sprint 2A/2B/2C defaults when absent from older snapshots
    mirrored.setdefault("ocr_enabled", "true")
    mirrored.setdefault("map_online_tiles", "false")
    mirrored.setdefault("visual_embed_model", "Qdrant/clip-ViT-B-32-vision")
    mirrored.setdefault("visual_text_model", "Qdrant/clip-ViT-B-32-text")
    mirrored.setdefault("audio_transcription_enabled", "false")
    mirrored.setdefault("whisper_model", "large-v3-turbo")
    mirrored.setdefault("pet_reid_enabled", "true")
    mirrored.setdefault("likeness_refs_default", "true")
    mirrored.setdefault("xmp_ai_provenance", "true")
    mirrored.setdefault("cloud_provider", "gemini")
    mirrored.setdefault("cloud_provider_tagging", "")
    mirrored.setdefault("cloud_provider_reasoning", "")
    mirrored.setdefault("openai_compat_base_url", "https://api.openai.com/v1")
    mirrored.setdefault("openai_compat_model", "gpt-4.1-mini")
    mirrored.setdefault("openai_compat_reasoning_model", "")
    mirrored.setdefault("openai_compat_input_price_per_m", "0.40")
    mirrored.setdefault("openai_compat_output_price_per_m", "1.60")
    mirrored.setdefault("anthropic_model", "claude-haiku-4-5")
    mirrored.setdefault("anthropic_reasoning_model", "claude-sonnet-4-6")
    mirrored.setdefault("cloud_tag_model", "gemini-3.8-flash")
    mirrored.setdefault("cloud_concurrency", "4")
    mirrored.setdefault("thermal_guard_enabled", "true")
    mirrored.setdefault("thermal_max_cpu_gpu_c", "85")
    mirrored.setdefault("thermal_max_nvme_c", "58")
    mirrored.setdefault("vlm_cooldown_seconds", "3.0")

    return mirrored


def _model_is_vision(entry: dict[str, Any]) -> bool:
    """Detect whether a /v1/models entry supports image/vision input."""
    meta = entry.get("meta")
    has_mmproj = bool(entry.get("mmproj")) or (
        isinstance(meta, dict) and (meta.get("multimodal") is True or "mmproj" in meta)
    )
    status = entry.get("status")
    if isinstance(status, dict):
        args = status.get("args")
        preset = status.get("preset")
        if isinstance(args, list) and any(str(a) == "--mmproj" for a in args):
            has_mmproj = True
        if isinstance(preset, str) and "mmproj" in preset.lower():
            has_mmproj = True

    # Support both top-level `input_modalities` (mlx-serve) and `architecture.input_modalities` (llama-server)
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
    if isinstance(caps, dict):
        if caps.get("vision") is True or caps.get("multimodal") is True or caps.get("image") is True:
            return True
    elif isinstance(caps, list) and any(
        str(c).lower() in ("vision", "image", "multimodal") for c in caps
    ):
        return True

    if has_mmproj or entry.get("is_vision") is True:
        return True

    model_id = str(entry.get("id", "")).lower()
    return any(hint in model_id for hint in _VISION_NAME_HINTS)


def _model_is_loaded(entry: dict[str, Any], *, total_models: int) -> bool:
    """Detect whether a /v1/models entry is currently loaded in llama-server."""
    status = entry.get("status")
    if isinstance(status, dict):
        return str(status.get("value", "")).lower() == "loaded"
    if isinstance(status, str):
        return status.lower() == "loaded"
    if "loaded" in entry:
        return bool(entry["loaded"])
    # Non-router single-model servers omit status entirely for the active loaded model
    return total_models == 1


def _validate_probe_url(base_url: str, *, is_remote: bool = False) -> str:
    return validate_probe_target_url(
        base_url,
        is_remote=is_remote,
        resolve_dns=is_remote,
        label="llama-server base URL",
    )


async def probe_llama_models(
    base_url: str,
    *,
    timeout: float = 5.0,
    is_remote: bool = False,
) -> LlamaProbeResponse:
    """Query GET <base_url>/v1/models and parse loaded + vision model capabilities."""
    try:
        cleaned = _validate_probe_url(base_url, is_remote=is_remote)
    except ValueError as exc:
        return LlamaProbeResponse(reachable=False, models=[], error=str(exc))

    url = f"{cleaned}/v1/models"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(url, headers={"Accept": "application/json"})
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:
        return LlamaProbeResponse(reachable=False, models=[], error=str(exc))

    raw_models: list[Any] = []
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            raw_models = payload["data"]
        elif isinstance(payload.get("models"), list):
            raw_models = payload["models"]
    elif isinstance(payload, list):
        raw_models = payload

    dict_entries = [m for m in raw_models if isinstance(m, dict) and m.get("id")]
    total = len(dict_entries)
    models = [
        LlamaModelInfo(
            id=str(m["id"]),
            loaded=_model_is_loaded(m, total_models=total),
            is_vision=_model_is_vision(m),
        )
        for m in dict_entries
    ]
    return LlamaProbeResponse(reachable=True, models=models, error=None)


def _get_hardware_profile_out(request: Request) -> HardwareProfileOut:
    cached: HardwareProfileOut | None = getattr(request.app.state, "hardware_profile", None)
    if cached is not None:
        return cached
    config: BootstrapConfig = request.app.state.config
    hw = detect_hardware_profile(config.cache_dir)
    out = HardwareProfileOut(
        cpu_cores=hw.cpu_cores,
        ram_gib=hw.ram_gib,
        gpu_name=hw.gpu_name,
        vram_mib=hw.vram_mib,
        disk_free_gib=hw.disk_free_gib,
        recommended_lanes=dict(hw.recommended_lanes),
        recommended_proxy_cache_gib=hw.recommended_proxy_cache_gib,
    )
    request.app.state.hardware_profile = out
    return out


@router.get("", response_model=SettingsResponse)
def get_settings_endpoint(request: Request) -> SettingsResponse:
    """Return runtime SQLite settings (with mirrored aliases), write-only secret hints, and hardware profile."""
    _require_admin_request(request)
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    use_keyring: bool = bool(getattr(request.app.state, "use_keyring", True))

    with db.read_conn() as conn:
        version = settings_q.get_settings_version(conn)
        raw = settings_q.get_all_settings(conn)

    gemini_status = get_secret_status(
        GEMINI_API_KEY_NAME,
        data_dir=config.data_dir,
        use_keyring=use_keyring,
    )
    openai_compat_status = get_secret_status(
        OPENAI_COMPAT_API_KEY_NAME,
        data_dir=config.data_dir,
        use_keyring=use_keyring,
    )
    anthropic_status = get_secret_status(
        ANTHROPIC_API_KEY_NAME,
        data_dir=config.data_dir,
        use_keyring=use_keyring,
    )

    return SettingsResponse(
        settings_version=version,
        settings=mirror_setting_aliases(raw),
        secrets={
            "gemini_api_key": gemini_status,
            "openai_compat_api_key": openai_compat_status,
            "anthropic_api_key": anthropic_status,
        },
        hardware_profile=_get_hardware_profile_out(request),
    )


def _is_vlm_setting_key(key: str) -> bool:
    return key.startswith("vlm_") or key == "llama_base_url"


def _reset_vlm_circuit_breaker(conn: Any) -> bool:
    """Reset vlm_local circuit breaker to running/closed and clear transient retry delays."""
    cur = conn.execute(
        """
        UPDATE pipeline_lanes
        SET state = CASE WHEN state = 'paused_circuit_breaker' THEN 'running' ELSE state END,
            circuit_state = 'closed',
            circuit_open_until = NULL,
            consecutive_failures = 0,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE lane = 'vlm_local'
          AND (
              state = 'paused_circuit_breaker'
              OR circuit_state != 'closed'
              OR consecutive_failures > 0
          )
        """
    )
    conn.execute(
        """
        UPDATE jobs
        SET run_after = 0,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE lane = 'vlm_local'
          AND status = 'queued'
          AND run_after > 0
          AND error_code IN ('LLAMA_OFFLINE', 'LLAMA_BUSY', 'LLAMA_MODEL_MISMATCH')
        """
    )
    return cur.rowcount > 0


@router.patch("", response_model=SettingsPatchResponse)
def patch_settings_endpoint(request: Request, body: SettingsPatch) -> SettingsPatchResponse:
    """Atomically patch app_settings, bump settings_version, and broadcast settings_updated SSE."""
    _require_admin_request(request)
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub

    try:
        expanded = expand_setting_aliases(body.updates, reject_disallowed=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    touched_vlm = any(_is_vlm_setting_key(k) for k in expanded)
    with db.write_tx() as conn:
        new_version, raw = settings_q.patch_settings(conn, expanded)
        if touched_vlm:
            _reset_vlm_circuit_breaker(conn)

    mirrored = mirror_setting_aliases(raw)
    offline_mode = mirrored.get("offline_mode", "false").strip().lower() == "true"
    map_online_tiles = mirrored.get("map_online_tiles", "false").strip().lower() == "true"

    # Invalidate cached llama status whenever Local AI / llama-server settings change
    if touched_vlm:
        request.app.state.llama_status_cache = {}

    hub.publish(
        "settings_updated",
        {
            "settings_version": new_version,
            "offline_mode": offline_mode,
            "map_online_tiles": map_online_tiles,
            "updated_keys": sorted(expanded.keys()),
        },
    )
    return SettingsPatchResponse(settings_version=new_version, settings=mirrored)


@router.put("/secrets/gemini-api-key", response_model=SecretStatus)
def set_gemini_api_key_endpoint(request: Request, body: GeminiApiKeyUpdate) -> SecretStatus:
    """Store Gemini API key write-only via keyring/0600 fallback; returns masked hint only."""
    _require_admin_request(request)
    config: BootstrapConfig = request.app.state.config
    use_keyring: bool = bool(getattr(request.app.state, "use_keyring", True))
    try:
        return set_secret(
            GEMINI_API_KEY_NAME,
            body.api_key,
            data_dir=config.data_dir,
            use_keyring=use_keyring,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/secrets/gemini-api-key", response_model=SecretStatus)
def delete_gemini_api_key_endpoint(request: Request) -> SecretStatus:
    """Remove stored Gemini API key from keyring and fallback store."""
    _require_admin_request(request)
    config: BootstrapConfig = request.app.state.config
    use_keyring: bool = bool(getattr(request.app.state, "use_keyring", True))
    return delete_secret(
        GEMINI_API_KEY_NAME,
        data_dir=config.data_dir,
        use_keyring=use_keyring,
    )


@router.put("/secrets/openai-compat-api-key", response_model=SecretStatus)
def set_openai_compat_api_key_endpoint(
    request: Request,
    body: OpenAICompatKeyRequest,
) -> SecretStatus:
    """Store OpenAI-compatible API key write-only via keyring/0600 fallback; returns masked hint only."""
    _require_admin_request(request)
    config: BootstrapConfig = request.app.state.config
    use_keyring: bool = bool(getattr(request.app.state, "use_keyring", True))
    try:
        return set_secret(
            OPENAI_COMPAT_API_KEY_NAME,
            body.api_key,
            data_dir=config.data_dir,
            use_keyring=use_keyring,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/secrets/openai-compat-api-key", response_model=SecretStatus)
def delete_openai_compat_api_key_endpoint(request: Request) -> SecretStatus:
    """Remove stored OpenAI-compatible API key from keyring and fallback store."""
    _require_admin_request(request)
    config: BootstrapConfig = request.app.state.config
    use_keyring: bool = bool(getattr(request.app.state, "use_keyring", True))
    return delete_secret(
        OPENAI_COMPAT_API_KEY_NAME,
        data_dir=config.data_dir,
        use_keyring=use_keyring,
    )


@router.put("/secrets/anthropic-api-key", response_model=SecretStatus)
def set_anthropic_api_key_endpoint(
    request: Request,
    body: AnthropicKeyRequest,
) -> SecretStatus:
    """Store Anthropic Claude API key write-only via keyring/0600 fallback; returns masked hint only."""
    _require_admin_request(request)
    config: BootstrapConfig = request.app.state.config
    use_keyring: bool = bool(getattr(request.app.state, "use_keyring", True))
    try:
        return set_secret(
            ANTHROPIC_API_KEY_NAME,
            body.api_key,
            data_dir=config.data_dir,
            use_keyring=use_keyring,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/secrets/anthropic-api-key", response_model=SecretStatus)
def delete_anthropic_api_key_endpoint(request: Request) -> SecretStatus:
    """Remove stored Anthropic API key from keyring and fallback store."""
    _require_admin_request(request)
    config: BootstrapConfig = request.app.state.config
    use_keyring: bool = bool(getattr(request.app.state, "use_keyring", True))
    return delete_secret(
        ANTHROPIC_API_KEY_NAME,
        data_dir=config.data_dir,
        use_keyring=use_keyring,
    )


@router.post("/local-ai/probe", response_model=LlamaProbeResponse)
async def probe_local_ai_endpoint(
    request: Request,
    body: LocalAiProbeRequest | None = None,
) -> LlamaProbeResponse:
    """Probe a local llama-server router's /v1/models endpoint."""
    _require_admin_request(request)
    base_url = body.base_url.strip() if body and body.base_url else None
    if not base_url:
        db: Database = request.app.state.db
        with db.read_conn() as conn:
            base_url = (
                settings_q.get_setting(conn, "llama_base_url")
                or settings_q.get_setting(conn, "vlm_base_url")
                or "http://127.0.0.1:1234"
            )
    return await probe_llama_models(
        base_url,
        timeout=5.0,
        is_remote=is_request_remote(request),
    )


@router.get("/geonames/status", response_model=GeoNamesStatusResponse)
def geonames_status_endpoint(request: Request) -> GeoNamesStatusResponse:
    """Return offline GeoNames database installation and landmark enrichment status."""
    _require_admin_request(request)
    config: BootstrapConfig = request.app.state.config
    return get_geonames_status(config.geonames_db_path)


@router.get("/export", response_model=SettingsExportPayload)
def export_settings_endpoint(request: Request) -> SettingsExportPayload:
    """Export non-secret runtime settings as portable JSON (explicitly excludes all secrets/keys)."""
    _require_admin_request(request)
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        payload = settings_q.export_non_secret_settings(conn)
    return payload.model_copy(update={"settings": mirror_setting_aliases(payload.settings)})


@router.post("/import", response_model=SettingsImportResponse)
def import_settings_endpoint(
    request: Request,
    body: SettingsImportRequest,
) -> SettingsImportResponse:
    """Import non-secret runtime settings JSON (enforces safe allowlist, bumps settings_version & SSE)."""
    _require_admin_request(request)
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub

    try:
        expanded = expand_setting_aliases(body.settings, reject_disallowed=False)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    touched_vlm = any(_is_vlm_setting_key(k) for k in expanded)
    with db.write_tx() as conn:
        imported_count, new_version, updated = settings_q.import_non_secret_settings(
            conn, expanded
        )
        if touched_vlm:
            _reset_vlm_circuit_breaker(conn)

    mirrored = mirror_setting_aliases(updated)
    offline_mode = mirrored.get("offline_mode", "false").strip().lower() == "true"
    map_online_tiles = mirrored.get("map_online_tiles", "false").strip().lower() == "true"
    if touched_vlm:
        request.app.state.llama_status_cache = {}

    hub.publish(
        "settings_updated",
        {
            "settings_version": new_version,
            "offline_mode": offline_mode,
            "map_online_tiles": map_online_tiles,
            "updated_keys": sorted(expanded.keys()),
        },
    )
    return SettingsImportResponse(
        imported_count=imported_count,
        settings_version=new_version,
    )
