"""Multi-channel Sharing Suite & Live Shared Album routes (/api/share/* and /s/{token}*)."""

from __future__ import annotations

import asyncio
import contextlib
import io
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from pydantic import BaseModel, Field, model_validator
from starlette.background import BackgroundTask

from mirrormere.api.routes import analytics as analytics_routes
from mirrormere.api.routes.media import STREAM_CHUNK_BYTES, _parse_single_range
from mirrormere.api.security import TEST_HOSTNAMES, _parse_host_header, is_loopback_host
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import sharing as sharing_q
from mirrormere.secrets import delete_secret, get_secret, set_secret
from mirrormere.worker.handlers.share_edge import (
    build_share_bundle,
    clear_pending_edge_revocation,
    get_oci_edge_config,
    load_edge_manifest,
    mark_bundle_revoked_locally,
    record_pending_edge_revocation,
    retry_pending_edge_revocations,
    sync_share_bundle_to_oci,
)
from mirrormere.worker.handlers.share_gallery_html import (
    SHARE_STATIC_ASSET_MIME_TYPES,
    get_share_static_dir,
    render_password_prompt_html,
)
from mirrormere.worker.handlers.share_gallery_html import (
    render_editorial_album_html as render_album_html,
)

logger = logging.getLogger(__name__)

ShareSizePreset = Literal["original", "4k", "2k", "compact"]
ShareOutputFormat = Literal["jpeg", "png", "webp"]

router = APIRouter(prefix="/api/share", tags=["sharing"])
public_router = APIRouter(prefix="/s", tags=["public-share"])
_VISITOR_COOKIE_NAME = "mm_share_visitor"
_UNSAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._ -]+")


def sanitize_filename_stem(stem: str) -> str:
    """Return a clean, filesystem-safe filename stem without path separators or control chars."""
    cleaned = _UNSAFE_FILENAME_RE.sub("_", (stem or "").strip()).strip(" ._")
    return cleaned[:140] or "photo"


# ============================================================================
# Self-Contained Request & Response Models
# ============================================================================


class ClipboardShareRequest(BaseModel):
    asset_id: int
    strip_metadata: bool = True
    bake_edits: bool = True
    size_preset: ShareSizePreset = "2k"


class ClipboardShareResponse(BaseModel):
    copied: bool
    method: str
    byte_size: int
    filename: str
    message: str


class ShareExportRequest(BaseModel):
    asset_ids: list[int] = Field(min_length=1)
    mode: Literal["zip_download", "folder", "google_photos_handoff"]
    output_dir: str | None = None
    album_name: str | None = None
    strip_metadata: bool = True
    bake_edits: bool = True
    size_preset: ShareSizePreset = "2k"
    output_format: ShareOutputFormat = "jpeg"


class ShareExportFileRequest(BaseModel):
    asset_id: int
    strip_metadata: bool = True
    bake_edits: bool = True
    size_preset: ShareSizePreset = "2k"
    output_format: ShareOutputFormat = "jpeg"


class ShareExportFolderResponse(BaseModel):
    exported_count: int
    output_dir: str
    files: list[str]
    total_bytes: int
    handoff_url: str | None = None


class RevealPathRequest(BaseModel):
    path: str = Field(min_length=1)


class RevealPathResponse(BaseModel):
    opened: bool
    path: str


ShareGalleryTheme = Literal["obsidian", "paper", "cinema"]


class ShareLinkCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    asset_ids: list[int] = Field(min_length=1)
    strip_metadata: bool = True
    bake_edits: bool = True
    size_preset: ShareSizePreset = "2k"
    allow_download: bool = True
    allow_favorites: bool = True
    password: str | None = None
    expires_in_hours: int | None = Field(default=None, ge=1, le=24 * 365 * 5)
    slug: str | None = Field(default=None, max_length=72)
    description: str | None = Field(default=None, max_length=600)
    theme: ShareGalleryTheme = "obsidian"
    cover_asset_id: int | None = None
    publish_to_edge: bool = True
    pick_goal_count: int | None = Field(default=None, ge=1, le=5000)


class ShareLinkOut(BaseModel):
    id: int
    token: str
    slug: str | None = None
    title: str
    description: str | None = None
    theme: str = "obsidian"
    provider: str
    status: Literal["active", "revoked", "expired"]
    share_url: str
    asset_count: int
    cover_asset_id: int | None = None
    strip_metadata: bool
    bake_edits: bool
    size_preset: str
    allow_download: bool
    allow_favorites: bool = True
    pick_goal_count: int | None = None
    has_password: bool
    expires_at: str | None = None
    view_count: int
    favorite_count: int = 0
    edge_status: str = "local"
    edge_sync_status: str | None = None
    edge_synced_at: str | None = None
    edge_error: str | None = None
    warning: str | None = None
    bundle_version: str | None = None
    created_at: str
    revoked_at: str | None = None


class ShareLinkListResponse(BaseModel):
    links: list[ShareLinkOut] = Field(default_factory=list)


class ShareRevocationRetryResponse(BaseModel):
    attempted: int
    succeeded: int
    failed: int
    pending_tokens: list[str] = Field(default_factory=list)


class ShareEdgeStatusResponse(BaseModel):
    public_origin: str
    oci_configured: bool
    oci_host: str | None = None
    oci_shares_dir: str


class ShareGuestNoteOut(BaseModel):
    id: int
    share_link_id: int
    asset_id: int
    guest_name: str = ""
    note_text: str
    created_at: str
    filename: str | None = None


class ShareLinkNotesResponse(BaseModel):
    link_id: int
    pick_goal_count: int | None = None
    notes: list[ShareGuestNoteOut] = Field(default_factory=list)


class PublicGuestNoteCreateRequest(BaseModel):
    asset_id: int
    guest_name: str | None = Field(default=None, max_length=80)
    note_text: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="before")
    @classmethod
    def _accept_guest_note_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            copied = dict(data)
            if copied.get("guest_name") is None and copied.get("visitor_name") is not None:
                copied["guest_name"] = copied.get("visitor_name")
            if copied.get("note_text") is None and copied.get("note") is not None:
                copied["note_text"] = copied.get("note")
            return copied
        return data


class ShareLinkFavoriteItemOut(BaseModel):
    asset_id: int
    filename: str
    stem: str
    captured_at_utc: str
    count: int
    visitors: list[str] = Field(default_factory=list)
    notes: list[ShareGuestNoteOut] = Field(default_factory=list)


class ShareLinkFavoritesResponse(BaseModel):
    link_id: int
    total_favorites: int
    pick_goal_count: int | None = None
    items: list[ShareLinkFavoriteItemOut] = Field(default_factory=list)
    notes: list[ShareGuestNoteOut] = Field(default_factory=list)


class PublicFavoriteToggleRequest(BaseModel):
    asset_id: int
    visitor_name: str | None = Field(default=None, max_length=80)
    note: str | None = Field(default=None, max_length=300)


class PublicFavoriteNameRequest(BaseModel):
    visitor_name: str = Field(min_length=1, max_length=80)


class ShareDestinationCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    provider: Literal["s3_r2", "self_hosted_static", "encrypted_gallery"]
    config: dict[str, Any] = Field(default_factory=dict)
    is_default: bool = False


class ShareDestinationOut(BaseModel):
    id: int
    name: str
    provider: Literal["tailscale_lan", "encrypted_gallery", "s3_r2", "self_hosted_static"]
    config: dict[str, Any] = Field(default_factory=dict)
    is_default: bool
    created_at: str
    updated_at: str


class ShareDestinationListResponse(BaseModel):
    destinations: list[ShareDestinationOut] = Field(default_factory=list)


class ShareDestinationDeleteResponse(BaseModel):
    deleted: bool


class SharePublishRequest(BaseModel):
    provider: Literal["encrypted_gallery", "self_hosted_static", "s3_r2"]
    title: str = Field(min_length=1, max_length=200)
    asset_ids: list[int] = Field(min_length=1)
    destination_id: int | None = None
    output_dir: str | None = None
    password: str | None = None
    strip_metadata: bool = True
    bake_edits: bool = True
    size_preset: ShareSizePreset = "2k"


class SharePublishResponse(BaseModel):
    provider: str
    published_count: int
    output_dir: str | None = None
    url: str | None = None
    message: str


# ============================================================================
# Internal Helpers
# ============================================================================


def _raise_for_error(exc: Exception) -> None:
    if isinstance(exc, FileNotFoundError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, PermissionError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    msg = str(exc)
    if "not found" in msg.lower():
        raise HTTPException(status_code=404, detail=msg) from exc
    raise HTTPException(status_code=400, detail=msg) from exc


def _cookie_name_for_token(token: str) -> str:
    return f"mm_share_{token[:12]}"


def _resolve_public_origin(request: Request) -> str:
    db: Database | None = getattr(request.app.state, "db", None)
    edge_cfg = get_oci_edge_config(db)
    if edge_cfg.public_origin:
        return edge_cfg.public_origin.rstrip("/")
    return str(request.base_url).rstrip("/")


def _public_identifier(link: dict[str, Any]) -> str:
    slug = link.get("slug")
    if isinstance(slug, str) and slug.strip():
        return slug.strip()
    return str(link["token"])


def _build_share_url(request: Request, link: dict[str, Any]) -> str:
    if link.get("external_url"):
        return str(link["external_url"])
    base = _resolve_public_origin(request)
    return f"{base}/s/{_public_identifier(link)}"


def _to_share_link_out(
    request: Request,
    link: dict[str, Any],
    *,
    warning: str | None = None,
) -> ShareLinkOut:
    edge_status = str(link.get("edge_status") or "local")
    edge_error = link.get("edge_error")
    edge_sync_status = link.get("edge_sync_status")
    if not edge_sync_status:
        if (
            link.get("status") == "revoked"
            and isinstance(edge_error, str)
            and edge_error.startswith("pending_revoke:")
        ):
            edge_sync_status = "pending_revoke"
        else:
            edge_sync_status = edge_status

    return ShareLinkOut(
        id=int(link["id"]),
        token=str(link["token"]),
        slug=link.get("slug"),
        title=str(link["title"]),
        description=link.get("description"),
        theme=str(link.get("theme") or "obsidian"),
        provider=str(link["provider"]),
        status=link["status"],
        share_url=_build_share_url(request, link),
        asset_count=int(link["asset_count"]),
        cover_asset_id=link["cover_asset_id"],
        strip_metadata=bool(link["strip_metadata"]),
        bake_edits=bool(link["bake_edits"]),
        size_preset=str(link["size_preset"]),
        allow_download=bool(link["allow_download"]),
        allow_favorites=bool(link.get("allow_favorites", True)),
        pick_goal_count=(
            int(link["pick_goal_count"])
            if isinstance(link.get("pick_goal_count"), int) and int(link["pick_goal_count"]) > 0
            else None
        ),
        has_password=bool(link["has_password"]),
        expires_at=link["expires_at"],
        view_count=int(link["view_count"]),
        favorite_count=int(link.get("favorite_count", 0)),
        edge_status=edge_status,
        edge_sync_status=str(edge_sync_status),
        edge_synced_at=link.get("edge_synced_at"),
        edge_error=edge_error,
        warning=warning,
        bundle_version=link.get("bundle_version"),
        created_at=str(link["created_at"]),
        revoked_at=link["revoked_at"],
    )


def _dedupe_asset_ids(asset_ids: list[int]) -> list[int]:
    deduped: list[int] = []
    seen: set[int] = set()
    for raw_id in asset_ids:
        aid = int(raw_id)
        if aid not in seen:
            seen.add(aid)
            deduped.append(aid)
    return deduped


def _unique_export_filename(suggested: str, used: set[str]) -> str:
    if suggested not in used:
        used.add(suggested)
        return suggested
    stem, ext = suggested.rsplit(".", 1) if "." in suggested else (suggested, "jpg")
    for idx in range(2, 100_000):
        candidate = f"{stem}_{idx}.{ext}"
        if candidate not in used:
            used.add(candidate)
            return candidate
    raise RuntimeError("Unable to allocate unique export filename")


class ShareUnlockRateLimiter:
    """Thread-safe bounded sliding-window per-IP + per-token rate limiter for /s/{token}/unlock."""

    def __init__(
        self,
        *,
        max_per_ip_token: int = 10,
        max_per_ip: int = 30,
        max_per_token: int = 100,
        window_sec: float = 300.0,
        max_buckets: int = 4096,
    ) -> None:
        self.max_per_ip_token = max_per_ip_token
        self.max_per_ip = max_per_ip
        self.max_per_token = max_per_token
        self.window_sec = window_sec
        self.max_buckets = max_buckets
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def _prune_locked(self, now: float) -> None:
        cutoff = now - self.window_sec
        expired = [k for k, q in self._buckets.items() if not q or q[-1] <= cutoff]
        for k in expired:
            self._buckets.pop(k, None)
        while len(self._buckets) > self.max_buckets:
            oldest_key = min(self._buckets, key=lambda k: self._buckets[k][-1])
            self._buckets.pop(oldest_key, None)

    def check_and_record(self, *, client_ip: str, token: str) -> tuple[bool, int]:
        """Record an unlock attempt across (ip, token), (ip), and (token) buckets."""
        now = time.monotonic()
        cutoff = now - self.window_sec
        checks = (
            (f"ipt:{client_ip}:{token}", self.max_per_ip_token),
            (f"ip:{client_ip}", self.max_per_ip),
            (f"tok:{token}", self.max_per_token),
        )
        with self._lock:
            if len(self._buckets) >= self.max_buckets:
                self._prune_locked(now)

            retry_after = 0
            for key, limit in checks:
                q = self._buckets.get(key)
                if q is not None:
                    while q and q[0] <= cutoff:
                        q.popleft()
                    if not q:
                        self._buckets.pop(key, None)
                        q = None
                if q is not None and len(q) >= limit:
                    wait = max(1, int(self.window_sec - (now - q[0])))
                    retry_after = max(retry_after, wait)

            if retry_after > 0:
                return False, retry_after

            for key, _limit in checks:
                q = self._buckets.get(key)
                if q is None:
                    q = deque()
                    self._buckets[key] = q
                q.append(now)
            return True, 0

    def reset_ip_token(self, *, client_ip: str, token: str) -> None:
        with self._lock:
            self._buckets.pop(f"ipt:{client_ip}:{token}", None)


def _get_share_unlock_limiter(request: Request) -> ShareUnlockRateLimiter:
    limiter = getattr(request.app.state, "share_unlock_limiter", None)
    if limiter is None:
        limiter = ShareUnlockRateLimiter()
        request.app.state.share_unlock_limiter = limiter
    return limiter


def _is_trusted_proxy_peer(peer_host: str) -> bool:
    cleaned = peer_host.strip().lower().strip("[]")
    if cleaned in ("testclient", "localhost", "127.0.0.1", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(cleaned)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return False


def _extract_public_client_ip(request: Request) -> str:
    peer_host = request.client.host if request.client and request.client.host else "127.0.0.1"
    if _is_trusted_proxy_peer(peer_host):
        cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
        if cf_ip:
            return cf_ip[:64]
        xff = (request.headers.get("x-forwarded-for") or "").strip()
        if xff:
            first = xff.split(",")[0].strip()
            if first:
                return first[:64]
    return peer_host[:64]


def _is_remote_request(request: Request) -> bool:
    """Return True when a request originates from a remote / edge client rather than local desktop."""
    if (request.headers.get("x-mirrormere-edge") or "").strip() == "1":
        return True

    peer_host = request.client.host if request.client and request.client.host else ""
    if peer_host and peer_host != "testclient" and not is_loopback_host(peer_host):
        return True

    raw_host = request.headers.get("host") or ""
    if raw_host:
        parsed = _parse_host_header(raw_host)
        if parsed is None:
            return True
        hostname = parsed[0]
        if not is_loopback_host(hostname) and hostname not in TEST_HOSTNAMES:
            return True

    return False


def _unlink_temp_file(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


def _validate_output_dir(
    raw_dir: str,
    *,
    config: BootstrapConfig | None = None,
    is_remote: bool = False,
) -> Path:
    if "\x00" in raw_dir or not raw_dir.strip():
        raise ValueError("Invalid output_dir path")
    target = Path(raw_dir.strip()).expanduser().resolve()
    if is_remote:
        if config is None:
            raise PermissionError("Remote export directory validation requires config")
        exports_root = (config.data_dir / "exports").expanduser().resolve()
        if not target.is_relative_to(exports_root):
            raise PermissionError(
                f"Remote exports are restricted to Mirrormere's exports directory ({exports_root})"
            )
    if target.exists() and not target.is_dir():
        raise ValueError(f"output_dir is not a directory: {target}")
    target.mkdir(parents=True, exist_ok=True)
    if not os.access(target, os.W_OK):
        raise PermissionError(f"Output directory is not writable: {target}")
    return target


def _copy_png_to_system_clipboard(
    png_bytes: bytes,
    *,
    clipboard_runner: Any | None = None,
    which_fn: Any | None = None,
) -> tuple[bool, str, str]:
    """Pipe PNG bytes into Wayland wl-copy (falling back to xclip); never crashes."""
    resolve_bin = which_fn if which_fn is not None else shutil.which

    def _run_cmd(cmd: list[str]) -> bool:
        if clipboard_runner is not None:
            result = clipboard_runner(cmd, png_bytes)
            if isinstance(result, bool):
                return result
            if isinstance(result, int):
                return result == 0
            return getattr(result, "returncode", 1) == 0
        try:
            proc = subprocess.run(
                cmd,
                input=png_bytes,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5.0,
                check=False,
            )
            return proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    candidates: list[tuple[str, list[str]]] = []
    wl_copy = resolve_bin("wl-copy")
    if wl_copy:
        candidates.append(("wl-copy", [wl_copy, "--type", "image/png"]))
    xclip = resolve_bin("xclip")
    if xclip:
        candidates.append(("xclip", [xclip, "-selection", "clipboard", "-t", "image/png"]))

    for method_name, cmd in candidates:
        if _run_cmd(cmd):
            return True, method_name, f"Copied image to clipboard via {method_name}."

    return (
        False,
        "none",
        "No desktop clipboard binary (wl-copy or xclip) available in this environment.",
    )


def _validate_reveal_path(raw_path: str, config: BootstrapConfig) -> Path:
    if "\x00" in raw_path or not raw_path.strip():
        raise HTTPException(status_code=400, detail="Invalid path")
    resolved = Path(raw_path.strip()).expanduser().resolve()
    if not resolved.exists():
        raise HTTPException(status_code=404, detail=f"Path does not exist: {resolved}")

    allowed_roots = [
        config.data_dir.expanduser().resolve(),
        config.cache_dir.expanduser().resolve(),
    ]
    with contextlib.suppress(RuntimeError, OSError):
        allowed_roots.append(Path.home().resolve())

    if not any(resolved.is_relative_to(root) for root in allowed_roots):
        raise HTTPException(
            status_code=403,
            detail="Refusing to open path outside user home or Mirrormere data directory",
        )
    return resolved


def _resolve_active_public_link(
    request: Request,
    token_or_slug: str,
) -> tuple[dict[str, Any], Path | None, bool]:
    """Resolve an active shared link from DB and/or on-disk OCI edge bundle.

    Returns ``(link_or_manifest, bundle_dir_or_None, from_edge_manifest)``.
    In read-only standby mode (OCI), on-disk ``manifest.json`` takes precedence so newly
    pushed albums work immediately even before ``catalog.db`` is next synced.
    """
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    read_only = bool(getattr(request.app.state, "read_only_mode", False))

    edge_loaded = load_edge_manifest(config.shares_dir, token_or_slug)
    edge_manifest = edge_loaded[0] if edge_loaded is not None else None
    edge_dir = edge_loaded[1] if edge_loaded is not None else None

    db_link: dict[str, Any] | None = None
    with contextlib.suppress(Exception), db.read_conn() as rconn:
        db_link = sharing_q.get_shared_link_by_token(rconn, token_or_slug)

    if read_only and edge_manifest is not None:
        link = edge_manifest
        from_edge = True
    elif db_link is not None:
        link = db_link
        from_edge = False
    elif edge_manifest is not None:
        link = edge_manifest
        from_edge = True
    else:
        raise HTTPException(status_code=404, detail="Shared album link not found")

    if link["status"] == "revoked":
        raise HTTPException(status_code=410, detail="This shared album link has been revoked")
    if link["status"] == "expired":
        if not read_only and db_link is not None:
            with contextlib.suppress(Exception), db.write_tx() as wconn:
                sharing_q.mark_shared_link_expired(wconn, int(db_link["id"]))
        raise HTTPException(status_code=410, detail="This shared album link has expired")

    # Ensure bundle_dir matches the resolved token
    if edge_dir is None:
        tok_loaded = load_edge_manifest(config.shares_dir, str(link["token"]))
        if tok_loaded is not None:
            edge_dir = tok_loaded[1]
            if edge_manifest is None:
                edge_manifest = tok_loaded[0]

    # Attach bundle_items onto link dict for zero-DB rendering when available
    if edge_manifest is not None and isinstance(edge_manifest.get("items"), list):
        link = {**link, "_bundle_manifest": edge_manifest}

    return link, edge_dir, from_edge


def _stream_file_range(
    path: Path,
    *,
    media_type: str,
    range_header: str | None,
    extra_headers: dict[str, str],
) -> Response:
    """Serve a static file with strict O_RDONLY HTTP Range support (for instant video seeking)."""
    file_size = path.stat().st_size
    if not range_header:
        return FileResponse(
            path=path,
            media_type=media_type,
            headers={"Accept-Ranges": "bytes", **extra_headers},
        )

    parsed = _parse_single_range(range_header, file_size)
    if parsed is None:
        return Response(
            status_code=416,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes */{file_size}",
                **extra_headers,
            },
        )
    start, end = parsed
    length = end - start + 1

    def _iter_slice():
        open_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(path, open_flags)
        try:
            offset = start
            remaining = length
            while remaining > 0:
                chunk = os.pread(fd, min(STREAM_CHUNK_BYTES, remaining), offset)
                if not chunk:
                    break
                offset += len(chunk)
                remaining -= len(chunk)
                yield chunk
        finally:
            os.close(fd)

    return StreamingResponse(
        _iter_slice(),
        status_code=206,
        media_type=media_type,
        headers={
            "Accept-Ranges": "bytes",
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Content-Length": str(length),
            **extra_headers,
        },
    )


async def _push_bundle_if_configured(
    request: Request,
    *,
    db: Database,
    config: BootstrapConfig,
    token: str,
) -> tuple[bool, str, bool]:
    """Push share bundle to OCI Edge via custom test hook or rsync.

    Returns ``(attempted, message, ok)``.
    """
    hook = getattr(request.app.state, "oci_edge_publisher", None)
    if hook is not None:
        res = await asyncio.to_thread(hook, config, token)
        if isinstance(res, tuple) and len(res) == 2:
            return True, str(res[1]), bool(res[0])
        return True, "Synced via edge publisher hook", bool(res)

    edge_cfg = get_oci_edge_config(db)
    if not edge_cfg.is_push_configured:
        return False, "OCI Edge push not configured", False

    ok, msg = await asyncio.to_thread(
        sync_share_bundle_to_oci,
        config,
        token=token,
        edge_cfg=edge_cfg,
    )
    return True, msg, ok


def _is_link_unlocked(
    request: Request,
    link: dict[str, Any],
) -> bool:
    """Return True if a shared link is unlocked via a verified server-secret HttpOnly cookie."""
    password_hash = link.get("password_hash")
    if not password_hash:
        return True

    config: BootstrapConfig = request.app.state.config
    read_only = bool(getattr(request.app.state, "read_only_mode", False))
    cookie_val = request.cookies.get(_cookie_name_for_token(str(link["token"])))
    return sharing_q.verify_unlock_cookie_value(
        cookie_val,
        token=str(link["token"]),
        password_hash=str(password_hash),
        data_dir=config.data_dir,
        read_only=read_only,
    )


def _secret_key_name(dest_id: int, field_name: str) -> str:
    return f"share_dest_{int(dest_id)}_{field_name.strip().lower()}"


# ============================================================================
# Instant Desktop & Export Endpoints (/api/share/*)
# ============================================================================


@router.post("/clipboard", response_model=ClipboardShareResponse)
async def share_clipboard_endpoint(
    request: Request,
    body: ClipboardShareRequest,
) -> ClipboardShareResponse:
    """Render privacy-controlled PNG bytes and pipe into Wayland wl-copy (or xclip fallback)."""
    from mirrormere.worker.handlers.share_renderer import render_share_image

    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config

    try:
        png_bytes, _mime, filename = await asyncio.to_thread(
            render_share_image,
            db,
            body.asset_id,
            strip_metadata=body.strip_metadata,
            bake_edits=body.bake_edits,
            size_preset=body.size_preset,
            output_format="png",
            config=config,
        )
    except Exception as exc:
        _raise_for_error(exc)
        raise  # pragma: no cover

    clipboard_runner = getattr(request.app.state, "clipboard_runner", None)
    clipboard_which = getattr(request.app.state, "clipboard_which", None)
    copied, method, message = await asyncio.to_thread(
        _copy_png_to_system_clipboard,
        png_bytes,
        clipboard_runner=clipboard_runner,
        which_fn=clipboard_which,
    )
    return ClipboardShareResponse(
        copied=copied,
        method=method,
        byte_size=len(png_bytes),
        filename=filename,
        message=message,
    )


@router.post("/export-file")
async def share_export_file_endpoint(
    request: Request,
    body: ShareExportFileRequest,
) -> Response:
    """Render a single privacy-controlled share copy and stream bytes for browser-direct folder/clipboard export."""
    from mirrormere.worker.handlers.share_renderer import render_share_image

    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    try:
        img_bytes, mime, filename = await asyncio.to_thread(
            render_share_image,
            db,
            body.asset_id,
            strip_metadata=body.strip_metadata,
            bake_edits=body.bake_edits,
            size_preset=body.size_preset,
            output_format=body.output_format,
            config=config,
        )
    except Exception as exc:
        _raise_for_error(exc)
        raise  # pragma: no cover

    safe_name = filename.replace('"', "_").replace("\r", "").replace("\n", "")
    return Response(
        content=img_bytes,
        media_type=mime,
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "X-Mirrormere-Filename": safe_name,
            "Cache-Control": "no-store",
        },
    )


@router.post("/export")
async def share_export_endpoint(
    request: Request,
    body: ShareExportRequest,
) -> Response:
    """Export selected assets as a streaming ZIP download, clean folder, or Google Photos staging handoff."""
    from mirrormere.worker.handlers.share_renderer import _write_bytes_atomic, render_share_image

    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    is_remote = _is_remote_request(request)
    asset_ids = _dedupe_asset_ids(body.asset_ids)
    safe_album = sanitize_filename_stem(body.album_name or "mirrormere_share")

    if body.mode == "zip_download":
        def _build_export_zip_file() -> Path:
            with tempfile.NamedTemporaryFile(
                prefix="mm_export_zip_",
                suffix=".zip",
                delete=False,
            ) as tmp_fh:
                tmp_path = Path(tmp_fh.name)
            try:
                used_names: set[str] = set()
                with zipfile.ZipFile(
                    tmp_path,
                    mode="w",
                    compression=zipfile.ZIP_STORED,
                    allowZip64=True,
                ) as zf:
                    for aid in asset_ids:
                        img_bytes, _mime, suggested = render_share_image(
                            db,
                            aid,
                            strip_metadata=body.strip_metadata,
                            bake_edits=body.bake_edits,
                            size_preset=body.size_preset,
                            output_format=body.output_format,
                            config=config,
                        )
                        unique_name = _unique_export_filename(suggested, used_names)
                        zf.writestr(unique_name, img_bytes)
                return tmp_path
            except Exception:
                _unlink_temp_file(tmp_path)
                raise

        try:
            zip_tmp_path = await asyncio.to_thread(_build_export_zip_file)
        except Exception as exc:
            _raise_for_error(exc)
            raise  # pragma: no cover

        zip_filename = f"{safe_album}.zip"
        return FileResponse(
            path=zip_tmp_path,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{zip_filename}"',
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
            background=BackgroundTask(_unlink_temp_file, zip_tmp_path),
        )

    def _render_batch() -> list[tuple[str, bytes]]:
        rendered: list[tuple[str, bytes]] = []
        used_names: set[str] = set()
        for aid in asset_ids:
            img_bytes, _mime, suggested = render_share_image(
                db,
                aid,
                strip_metadata=body.strip_metadata,
                bake_edits=body.bake_edits,
                size_preset=body.size_preset,
                output_format=body.output_format,
                config=config,
            )
            unique_name = _unique_export_filename(suggested, used_names)
            rendered.append((unique_name, img_bytes))
        return rendered

    # Folder or Google Photos staging handoff
    utc_stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    try:
        if body.output_dir and body.output_dir.strip():
            target_dir = _validate_output_dir(
                body.output_dir,
                config=config,
                is_remote=is_remote,
            )
        elif body.mode == "google_photos_handoff":
            target_dir = _validate_output_dir(
                str(config.data_dir / "exports" / "google_photos" / f"{utc_stamp}_{safe_album}"),
                config=config,
                is_remote=is_remote,
            )
        else:
            target_dir = _validate_output_dir(
                str(config.data_dir / "exports" / "shared" / f"{utc_stamp}_{safe_album}"),
                config=config,
                is_remote=is_remote,
            )
        rendered_files = await asyncio.to_thread(_render_batch)
    except Exception as exc:
        _raise_for_error(exc)
        raise  # pragma: no cover

    def _write_batch() -> tuple[list[str], int]:
        written_paths: list[str] = []
        total = 0
        for fname, data in rendered_files:
            dest = (target_dir / fname).resolve()
            if not dest.is_relative_to(target_dir):
                raise ValueError("Export filename escaped target directory")
            _write_bytes_atomic(dest, data)
            written_paths.append(str(dest))
            total += len(data)
        return written_paths, total

    written_paths, total_bytes = await asyncio.to_thread(_write_batch)
    handoff_url = "https://photos.google.com" if body.mode == "google_photos_handoff" else None
    payload = ShareExportFolderResponse(
        exported_count=len(written_paths),
        output_dir=str(target_dir),
        files=written_paths,
        total_bytes=total_bytes,
        handoff_url=handoff_url,
    )
    return JSONResponse(content=payload.model_dump())


@router.post("/reveal", response_model=RevealPathResponse)
async def share_reveal_endpoint(
    request: Request,
    body: RevealPathRequest,
) -> RevealPathResponse:
    """Safely open an exported file or folder in the desktop file manager (non-blocking)."""
    config: BootstrapConfig = request.app.state.config
    resolved = _validate_reveal_path(body.path, config)

    reveal_opener = getattr(request.app.state, "reveal_opener", None)
    if reveal_opener is not None:
        opened = bool(await asyncio.to_thread(reveal_opener, resolved))
        return RevealPathResponse(opened=opened, path=str(resolved))

    opener_bin = (
        shutil.which("open") if sys.platform == "darwin" else shutil.which("xdg-open")
    )
    if not opener_bin:
        return RevealPathResponse(opened=False, path=str(resolved))

    try:
        subprocess.Popen(
            [opener_bin, str(resolved)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return RevealPathResponse(opened=True, path=str(resolved))
    except OSError:
        return RevealPathResponse(opened=False, path=str(resolved))


# ============================================================================
# Live Tailscale / LAN Share Links Management (/api/share/links)
# ============================================================================


@router.get("/edge-status", response_model=ShareEdgeStatusResponse)
def get_share_edge_status_endpoint(request: Request) -> ShareEdgeStatusResponse:
    """Report resolved public origin and OCI Edge publishing availability."""
    db: Database = request.app.state.db
    edge_cfg = get_oci_edge_config(db)
    return ShareEdgeStatusResponse(
        public_origin=_resolve_public_origin(request),
        oci_configured=edge_cfg.is_push_configured,
        oci_host=edge_cfg.oci_host,
        oci_shares_dir=edge_cfg.oci_shares_dir,
    )


@router.post("/links", response_model=ShareLinkOut)
async def create_share_link_endpoint(
    request: Request,
    body: ShareLinkCreateRequest,
) -> ShareLinkOut:
    """Create a polished share gallery link, pre-render tiered WebP/OG/download assets, and push to OCI Edge."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    password_hash = (
        sharing_q.hash_share_password(body.password.strip())
        if body.password and body.password.strip()
        else None
    )
    expires_at = sharing_q.compute_expires_at_iso(body.expires_in_hours)

    try:
        with db.write_tx() as wconn:
            created = sharing_q.create_shared_link(
                wconn,
                title=body.title,
                asset_ids=body.asset_ids,
                provider="tailscale_lan",
                slug=body.slug,
                description=body.description,
                theme=body.theme,
                cover_asset_id=body.cover_asset_id,
                strip_metadata=body.strip_metadata,
                bake_edits=body.bake_edits,
                size_preset=body.size_preset,
                allow_download=body.allow_download,
                allow_favorites=body.allow_favorites,
                password_hash=password_hash,
                expires_at=expires_at,
            )
            if body.pick_goal_count is not None:
                wconn.execute(
                    "UPDATE shared_links SET pick_goal_count = ? WHERE id = ?",
                    (int(body.pick_goal_count), int(created["id"])),
                )
                created["pick_goal_count"] = int(body.pick_goal_count)
    except ValueError as exc:
        _raise_for_error(exc)
        raise  # pragma: no cover

    link_id = int(created["id"])
    token = str(created["token"])

    # Pre-render immutable tiered WebP / JPEG / MP4 / OG cover bundle
    try:
        manifest = await asyncio.to_thread(build_share_bundle, db, config, link_id)
        if body.pick_goal_count is not None:
            manifest["pick_goal_count"] = int(body.pick_goal_count)
            manifest_path = config.shares_dir / token / "manifest.json"
            if manifest_path.is_file():
                from mirrormere.worker.handlers.share_renderer import _write_bytes_atomic

                await asyncio.to_thread(
                    _write_bytes_atomic,
                    manifest_path,
                    json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
                )
            created["pick_goal_count"] = int(body.pick_goal_count)
        edge_status = "bundled"
        edge_synced_at: str | None = None
        edge_error: str | None = None
        provider_out: str | None = None

        if body.publish_to_edge:
            attempted, msg, ok = await _push_bundle_if_configured(
                request,
                db=db,
                config=config,
                token=token,
            )
            if attempted:
                if ok:
                    edge_status = "synced"
                    edge_synced_at = sharing_q.utc_now_iso()
                    provider_out = "oci_edge"
                else:
                    edge_status = "error"
                    edge_error = msg

        with db.write_tx() as wconn:
            updated = sharing_q.update_shared_link_edge_state(
                wconn,
                link_id,
                edge_status=edge_status,
                edge_synced_at=edge_synced_at,
                edge_error=edge_error,
                bundle_version=str(manifest.get("bundle_version") or created.get("bundle_version")),
                provider=provider_out,
            )
            if updated is not None:
                created = updated
                if body.pick_goal_count is not None:
                    created["pick_goal_count"] = int(body.pick_goal_count)
    except Exception as exc:
        logger.warning("Share bundle build failed for link %s: %s", link_id, exc)
        with contextlib.suppress(Exception), db.write_tx() as wconn:
            updated = sharing_q.update_shared_link_edge_state(
                wconn,
                link_id,
                edge_status="error",
                edge_error=str(exc)[:240],
            )
            if updated is not None:
                created = updated
                if body.pick_goal_count is not None:
                    created["pick_goal_count"] = int(body.pick_goal_count)

    return _to_share_link_out(request, created)


@router.get("/links", response_model=ShareLinkListResponse)
def list_share_links_endpoint(
    request: Request,
    status: Literal["active", "revoked", "expired"] | None = Query(default=None),
) -> ShareLinkListResponse:
    """List all created shared links (newest first)."""
    db: Database = request.app.state.db
    with db.read_conn() as rconn:
        links = sharing_q.list_shared_links(rconn, status=status)
        if links:
            goal_rows = rconn.execute(
                "SELECT id, pick_goal_count FROM shared_links WHERE pick_goal_count IS NOT NULL"
            ).fetchall()
            goal_by_id = {int(r["id"]): int(r["pick_goal_count"]) for r in goal_rows}
            for item in links:
                lid = int(item["id"])
                if lid in goal_by_id:
                    item["pick_goal_count"] = goal_by_id[lid]
    return ShareLinkListResponse(links=[_to_share_link_out(request, item) for item in links])


@router.post("/links/retry-revocations", response_model=ShareRevocationRetryResponse)
async def retry_pending_revocations_endpoint(
    request: Request,
) -> ShareRevocationRetryResponse:
    """Retry any pending OCI edge revocations recorded after transient network/SSH errors."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    publisher = getattr(request.app.state, "oci_edge_publisher", None)
    result = await asyncio.to_thread(
        retry_pending_edge_revocations,
        db,
        config,
        publisher=publisher,
    )
    return ShareRevocationRetryResponse(**result)


@router.post("/links/{link_id}/sync-edge", response_model=ShareLinkOut)
async def sync_share_link_edge_endpoint(
    request: Request,
    link_id: int,
) -> ShareLinkOut:
    """Rebuild pre-rendered bundle (or re-push revocation) directly to OCI Edge."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    with db.read_conn() as rconn:
        existing = sharing_q.get_shared_link_by_id(rconn, link_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Share link {link_id} not found")

    token = str(existing["token"])
    if existing["status"] == "revoked":
        await asyncio.to_thread(
            mark_bundle_revoked_locally,
            config,
            token=token,
            slug=existing.get("slug"),
        )
        attempted, msg, ok = await _push_bundle_if_configured(
            request,
            db=db,
            config=config,
            token=token,
        )
        if not attempted:
            raise HTTPException(
                status_code=400,
                detail="OCI Edge push is not configured (set MIRRORMERE_OCI_HOST).",
            )
        if ok:
            await asyncio.to_thread(clear_pending_edge_revocation, config.shares_dir, token)
            with db.write_tx() as wconn:
                updated = sharing_q.update_shared_link_edge_state(
                    wconn,
                    link_id,
                    edge_status="synced",
                    edge_synced_at=sharing_q.utc_now_iso(),
                    edge_error=None,
                )
            assert updated is not None
            return _to_share_link_out(request, updated)

        await asyncio.to_thread(
            record_pending_edge_revocation,
            config.shares_dir,
            link_id=link_id,
            token=token,
            slug=existing.get("slug"),
            error=msg,
        )
        with db.write_tx() as wconn:
            sharing_q.update_shared_link_edge_state(
                wconn,
                link_id,
                edge_status="error",
                edge_error=f"pending_revoke: {msg[:200]}",
            )
        raise HTTPException(status_code=502, detail=msg)

    if existing["status"] != "active":
        raise HTTPException(status_code=400, detail="Only active or revoked share links can be synced to OCI Edge")

    try:
        manifest = await asyncio.to_thread(build_share_bundle, db, config, link_id)
    except Exception as exc:
        _raise_for_error(exc)
        raise  # pragma: no cover

    attempted, msg, ok = await _push_bundle_if_configured(
        request,
        db=db,
        config=config,
        token=token,
    )
    if not attempted:
        raise HTTPException(
            status_code=400,
            detail="OCI Edge push is not configured (set MIRRORMERE_OCI_HOST).",
        )

    with db.write_tx() as wconn:
        updated = sharing_q.update_shared_link_edge_state(
            wconn,
            link_id,
            edge_status="synced" if ok else "error",
            edge_synced_at=sharing_q.utc_now_iso() if ok else None,
            edge_error=None if ok else msg,
            bundle_version=str(manifest.get("bundle_version") or existing.get("bundle_version")),
            provider="oci_edge" if ok else None,
        )
    assert updated is not None
    if not ok:
        raise HTTPException(status_code=502, detail=msg)
    return _to_share_link_out(request, updated)


def _fetch_share_link_pick_goal_and_notes(
    conn: Any,
    link_id: int,
) -> tuple[int | None, list[ShareGuestNoteOut]]:
    goal_row = conn.execute(
        "SELECT pick_goal_count FROM shared_links WHERE id = ?",
        (int(link_id),),
    ).fetchone()
    raw_goal = goal_row["pick_goal_count"] if goal_row is not None else None
    pick_goal_count = int(raw_goal) if isinstance(raw_goal, int) and int(raw_goal) > 0 else None

    note_rows = conn.execute(
        """
        SELECT n.id, n.share_link_id, n.asset_id, n.guest_name, n.note_text, n.created_at, a.filename
        FROM share_guest_notes n
        LEFT JOIN assets a ON a.id = n.asset_id
        WHERE n.share_link_id = ?
        ORDER BY n.created_at DESC, n.id DESC
        """,
        (int(link_id),),
    ).fetchall()
    notes = [
        ShareGuestNoteOut(
            id=int(r["id"]),
            share_link_id=int(r["share_link_id"]),
            asset_id=int(r["asset_id"]),
            guest_name=str(r["guest_name"] or ""),
            note_text=str(r["note_text"]),
            created_at=str(r["created_at"]),
            filename=str(r["filename"]) if r["filename"] is not None else None,
        )
        for r in note_rows
    ]
    return pick_goal_count, notes


@router.get("/links/{link_id}/notes", response_model=ShareLinkNotesResponse)
def get_share_link_notes_endpoint(
    request: Request,
    link_id: int,
) -> ShareLinkNotesResponse:
    """Return guest proofing notes and pick goal count for a shared album link."""
    db: Database = request.app.state.db
    with db.read_conn() as rconn:
        existing = sharing_q.get_shared_link_by_id(rconn, link_id)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Share link {link_id} not found")
        pick_goal_count, notes = _fetch_share_link_pick_goal_and_notes(rconn, link_id)
    return ShareLinkNotesResponse(
        link_id=link_id,
        pick_goal_count=pick_goal_count,
        notes=notes,
    )


@router.get("/links/{link_id}/favorites", response_model=ShareLinkFavoritesResponse)
def get_share_link_favorites_endpoint(
    request: Request,
    link_id: int,
) -> ShareLinkFavoritesResponse:
    """Return grouped guest favorites (hearts, visitor names, proofing notes & pick goal) for a shared album."""
    db: Database = request.app.state.db
    with db.read_conn() as rconn:
        existing = sharing_q.get_shared_link_by_id(rconn, link_id)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Share link {link_id} not found")
        items = sharing_q.list_shared_link_favorites_for_owner(rconn, link_id)
        pick_goal_count, notes = _fetch_share_link_pick_goal_and_notes(rconn, link_id)

    notes_by_asset: dict[int, list[ShareGuestNoteOut]] = {}
    for note in notes:
        notes_by_asset.setdefault(note.asset_id, []).append(note)

    total = sum(int(it["count"]) for it in items)
    return ShareLinkFavoritesResponse(
        link_id=link_id,
        total_favorites=total,
        pick_goal_count=pick_goal_count,
        items=[
            ShareLinkFavoriteItemOut(**it, notes=notes_by_asset.get(int(it["asset_id"]), []))
            for it in items
        ],
        notes=notes,
    )


@router.delete("/links/{link_id}", response_model=ShareLinkOut)
async def revoke_share_link_endpoint(
    request: Request,
    link_id: int,
) -> ShareLinkOut:
    """Immediately revoke a shared link, purge local bundle media, and durably sync revocation to OCI Edge."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    with db.read_conn() as rconn:
        prior = sharing_q.get_shared_link_by_id(rconn, link_id)
    if prior is None:
        raise HTTPException(status_code=404, detail=f"Share link {link_id} not found")

    was_synced_to_edge = (
        str(prior.get("edge_status") or "") == "synced"
        or str(prior.get("provider") or "") == "oci_edge"
    )

    with db.write_tx() as wconn:
        revoked = sharing_q.revoke_shared_link(wconn, link_id)
    if revoked is None:
        raise HTTPException(status_code=404, detail=f"Share link {link_id} not found")

    token = str(revoked["token"])
    bundle_dir = await asyncio.to_thread(
        mark_bundle_revoked_locally,
        config,
        token=token,
        slug=revoked.get("slug"),
    )

    warning_msg: str | None = None
    if bundle_dir is not None or was_synced_to_edge:
        try:
            attempted, push_msg, ok = await _push_bundle_if_configured(
                request,
                db=db,
                config=config,
                token=token,
            )
        except Exception as exc:
            attempted = True
            ok = False
            push_msg = str(exc) or exc.__class__.__name__

        if attempted and ok:
            await asyncio.to_thread(clear_pending_edge_revocation, config.shares_dir, token)
            with db.write_tx() as wconn:
                updated = sharing_q.update_shared_link_edge_state(
                    wconn,
                    link_id,
                    edge_status="synced",
                    edge_synced_at=sharing_q.utc_now_iso(),
                    edge_error=None,
                )
                if updated is not None:
                    revoked = updated
        elif attempted or was_synced_to_edge:
            fail_reason = push_msg if push_msg else "OCI Edge invalidation failed"
            logger.error(
                "OCI Edge revocation push failed for link %d (token=%s): %s",
                link_id,
                token,
                fail_reason,
            )
            await asyncio.to_thread(
                record_pending_edge_revocation,
                config.shares_dir,
                link_id=link_id,
                token=token,
                slug=revoked.get("slug"),
                error=fail_reason,
            )
            with db.write_tx() as wconn:
                updated = sharing_q.update_shared_link_edge_state(
                    wconn,
                    link_id,
                    edge_status="error",
                    edge_error=f"pending_revoke: {fail_reason[:200]}",
                )
                if updated is not None:
                    revoked = updated
            warning_msg = (
                "Link revoked locally, but OCI Edge invalidation failed and is queued "
                f"for retry (pending_revoke): {fail_reason}"
            )

    return _to_share_link_out(request, revoked, warning=warning_msg)


# ============================================================================
# Pluggable Hosted Publisher Endpoints (/api/share/destinations, /api/share/publish)
# ============================================================================


@router.get("/destinations", response_model=ShareDestinationListResponse)
def list_share_destinations_endpoint(request: Request) -> ShareDestinationListResponse:
    """List configured share destinations (all secret fields stripped/masked)."""
    db: Database = request.app.state.db
    with db.read_conn() as rconn:
        destinations = sharing_q.list_share_destinations(rconn)
    return ShareDestinationListResponse(
        destinations=[ShareDestinationOut(**item) for item in destinations]
    )


@router.post("/destinations", response_model=ShareDestinationOut)
def create_share_destination_endpoint(
    request: Request,
    body: ShareDestinationCreateRequest,
) -> ShareDestinationOut:
    """Create a share destination, storing any secret keys in OS keyring/0600 store and masking output."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    use_keyring = bool(getattr(request.app.state, "use_keyring", True))

    if _is_remote_request(request):
        raw_out = body.config.get("output_dir")
        if isinstance(raw_out, str) and raw_out.strip():
            try:
                _validate_output_dir(raw_out, config=config, is_remote=True)
            except Exception as exc:
                _raise_for_error(exc)
                raise  # pragma: no cover

    raw_secrets: dict[str, str] = {}
    for key, val in body.config.items():
        if sharing_q.is_secret_config_key(str(key)) and isinstance(val, str) and val.strip():
            raw_secrets[str(key)] = val.strip()

    try:
        with db.write_tx() as wconn:
            created = sharing_q.create_share_destination(
                wconn,
                name=body.name,
                provider=body.provider,
                config=body.config,
                is_default=body.is_default,
            )
    except ValueError as exc:
        _raise_for_error(exc)
        raise  # pragma: no cover

    dest_id = int(created["id"])
    for key, secret_val in raw_secrets.items():
        set_secret(
            _secret_key_name(dest_id, key),
            secret_val,
            data_dir=config.data_dir,
            use_keyring=use_keyring,
        )

    return ShareDestinationOut(**created)


@router.delete("/destinations/{dest_id}", response_model=ShareDestinationDeleteResponse)
def delete_share_destination_endpoint(
    request: Request,
    dest_id: int,
) -> ShareDestinationDeleteResponse:
    """Delete a saved share destination and clean up any stored credentials."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    use_keyring = bool(getattr(request.app.state, "use_keyring", True))

    with db.write_tx() as wconn:
        existing = sharing_q.get_share_destination(wconn, dest_id)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Share destination {dest_id} not found")
        deleted = sharing_q.delete_share_destination(wconn, dest_id)

    for cfg_key in list(existing.get("config", {}).keys()):
        if cfg_key.endswith("_configured"):
            base_key = cfg_key[: -len("_configured")]
            delete_secret(
                _secret_key_name(dest_id, base_key),
                data_dir=config.data_dir,
                use_keyring=use_keyring,
            )

    return ShareDestinationDeleteResponse(deleted=deleted)


@router.post("/publish", response_model=SharePublishResponse)
async def publish_share_endpoint(
    request: Request,
    body: SharePublishRequest,
) -> SharePublishResponse:
    """Publish selected photos via Encrypted Gallery, Self-Hosted Static Album, or S3 / R2."""
    from mirrormere.worker.handlers.share_renderer import (
        publish_encrypted_gallery_for_assets,
        publish_self_hosted_static_album,
        publish_to_s3_r2,
    )

    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    use_keyring = bool(getattr(request.app.state, "use_keyring", True))
    is_remote = _is_remote_request(request)
    asset_ids = _dedupe_asset_ids(body.asset_ids)

    dest: dict[str, Any] | None = None
    if body.destination_id is not None:
        with db.read_conn() as rconn:
            dest = sharing_q.get_share_destination(rconn, body.destination_id)
        if dest is None:
            raise HTTPException(
                status_code=404,
                detail=f"Share destination {body.destination_id} not found",
            )
    elif body.provider == "s3_r2":
        with db.read_conn() as rconn:
            all_dests = sharing_q.list_share_destinations(rconn)
        dest = next((d for d in all_dests if d["provider"] == "s3_r2"), None)

    dest_cfg: dict[str, Any] = dest["config"] if dest is not None else {}

    if body.provider == "encrypted_gallery":
        effective_out = body.output_dir or (
            str(dest_cfg["output_dir"]) if dest_cfg.get("output_dir") else None
        )
        if effective_out is not None:
            try:
                effective_out = str(
                    _validate_output_dir(effective_out, config=config, is_remote=is_remote)
                )
            except Exception as exc:
                _raise_for_error(exc)
                raise  # pragma: no cover
        try:
            res = await asyncio.to_thread(
                publish_encrypted_gallery_for_assets,
                db,
                config,
                title=body.title,
                asset_ids=asset_ids,
                output_dir=effective_out,
                password=body.password,
                strip_metadata=body.strip_metadata,
                bake_edits=body.bake_edits,
                size_preset=body.size_preset,
            )
        except Exception as exc:
            _raise_for_error(exc)
            raise  # pragma: no cover
        return SharePublishResponse(**res)

    if body.provider == "self_hosted_static":
        effective_out = body.output_dir or (
            str(dest_cfg["output_dir"]) if dest_cfg.get("output_dir") else None
        )
        if effective_out is not None:
            try:
                effective_out = str(
                    _validate_output_dir(effective_out, config=config, is_remote=is_remote)
                )
            except Exception as exc:
                _raise_for_error(exc)
                raise  # pragma: no cover
        public_base = (
            str(dest_cfg["public_base_url"]) if dest_cfg.get("public_base_url") else None
        )
        try:
            res = await asyncio.to_thread(
                publish_self_hosted_static_album,
                db,
                config,
                title=body.title,
                asset_ids=asset_ids,
                output_dir=effective_out,
                public_base_url=public_base,
                strip_metadata=body.strip_metadata,
                bake_edits=body.bake_edits,
                size_preset=body.size_preset,
            )
        except Exception as exc:
            _raise_for_error(exc)
            raise  # pragma: no cover
        return SharePublishResponse(**res)

    # provider == "s3_r2"
    if dest is None:
        raise HTTPException(
            status_code=400,
            detail="An S3/R2 share destination must be configured before publishing.",
        )

    dest_id = int(dest["id"])
    endpoint_url = str(dest_cfg.get("endpoint_url") or "").strip()
    bucket = str(dest_cfg.get("bucket") or "").strip()
    public_base_url = str(dest_cfg.get("public_base_url") or "").strip()
    region = str(dest_cfg.get("region") or "auto").strip()
    key_prefix = str(dest_cfg.get("key_prefix") or "albums").strip()

    access_key_id = str(dest_cfg.get("access_key_id") or "").strip()
    if not access_key_id:
        access_key_id = (
            get_secret(
                _secret_key_name(dest_id, "access_key_id"),
                data_dir=config.data_dir,
                use_keyring=use_keyring,
            )
            or ""
        )
    secret_access_key = (
        get_secret(
            _secret_key_name(dest_id, "secret_access_key"),
            data_dir=config.data_dir,
            use_keyring=use_keyring,
        )
        or ""
    )

    if not endpoint_url or not bucket or not public_base_url:
        raise HTTPException(
            status_code=400,
            detail="S3/R2 destination is missing required config: endpoint_url, bucket, and public_base_url.",
        )
    if not access_key_id or not secret_access_key:
        raise HTTPException(
            status_code=400,
            detail="S3/R2 destination is missing access_key_id or secret_access_key credentials.",
        )

    http_transport = getattr(request.app.state, "share_http_transport", None)
    try:
        res = await asyncio.to_thread(
            publish_to_s3_r2,
            db,
            config,
            title=body.title,
            asset_ids=asset_ids,
            endpoint_url=endpoint_url,
            bucket=bucket,
            public_base_url=public_base_url,
            access_key_id=access_key_id,
            secret_access_key=secret_access_key,
            region=region,
            key_prefix=key_prefix,
            strip_metadata=body.strip_metadata,
            bake_edits=body.bake_edits,
            size_preset=body.size_preset,
            http_transport=http_transport,
        )
    except ValueError as exc:
        _raise_for_error(exc)
        raise  # pragma: no cover
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return SharePublishResponse(**res)


# ============================================================================
# Public Shared Album Routes (/s/{token}*)
# ============================================================================


def _is_https_request(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    return (request.headers.get("x-forwarded-proto") or "").strip().lower() == "https"


def _asset_belongs_to_link(
    db: Database,
    link: dict[str, Any],
    asset_id: int,
) -> dict[str, Any] | None:
    """Verify asset_id belongs to the link (via edge manifest or DB) and return its item dict if available."""
    bundle_manifest = link.get("_bundle_manifest")
    if isinstance(bundle_manifest, dict):
        for item in bundle_manifest.get("items", []):
            if int(item.get("id", -1)) == int(asset_id):
                return item
        return None
    if link.get("id") is not None:
        with db.read_conn() as rconn:
            if sharing_q.is_asset_in_shared_link(rconn, int(link["id"]), int(asset_id)):
                return {"id": int(asset_id)}
    return None


@public_router.get("/static/{asset_name}", include_in_schema=False)
def public_share_static_asset(asset_name: str) -> FileResponse:
    """Serve strictly allowlisted Vite-built JS/CSS bundles for public share & home pages."""
    content_type = SHARE_STATIC_ASSET_MIME_TYPES.get(asset_name)
    if content_type is None:
        raise HTTPException(status_code=404, detail="Static share asset not found")
    static_dir = get_share_static_dir()
    candidate = (static_dir / asset_name).resolve()
    if not candidate.is_relative_to(static_dir) or not candidate.is_file():
        raise HTTPException(status_code=404, detail="Static share asset not found")
    return FileResponse(
        path=candidate,
        media_type=content_type,
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )


@public_router.get("/{token}", response_class=HTMLResponse)
def public_shared_album_page(
    request: Request,
    token: str,
) -> HTMLResponse:
    """Render Mirrormere editorial shared album HTML (or password prompt if locked).

    Works identically on Homelab (read/write) and OCI Edge Standby (read-only + pre-rendered bundles).
    """
    db: Database = request.app.state.db
    read_only = bool(getattr(request.app.state, "read_only_mode", False))
    link, bundle_dir, _from_edge = _resolve_active_public_link(request, token)
    unlocked = _is_link_unlocked(request, link)
    theme = str(link.get("theme") or "obsidian")

    if not unlocked:
        prompt_html = render_password_prompt_html(
            title=str(link["title"]),
            unlock_action=f"/s/{token}/unlock",
            error_message=None,
            theme=theme,
        )
        return HTMLResponse(
            content=prompt_html,
            status_code=200,
            headers={"Cache-Control": "no-store"},
        )

    bundle_manifest = link.get("_bundle_manifest")
    has_pw = bool(link.get("has_password"))
    bundle_ver = str(link.get("bundle_version") or "")
    v_suffix = f"&v={bundle_ver}" if (bundle_ver and not has_pw) else ""

    if not read_only and link.get("id") is not None:
        ev_res = analytics_routes.record_request_event(
            request,
            surface="share",
            event_type="page_view",
            path=f"/s/{token}",
            share_link_id=int(link["id"]),
            share_token=str(link["token"]),
            dedup_window_sec=4,
        )
        if not ev_res.get("is_bot"):
            with contextlib.suppress(Exception), db.write_tx() as wconn:
                sharing_q.increment_shared_link_views(wconn, int(link["id"]))

    items: list[dict[str, Any]] = []
    date_range: str | None = None
    cover_asset_id = link.get("cover_asset_id")

    if isinstance(bundle_manifest, dict) and isinstance(bundle_manifest.get("items"), list):
        date_range = bundle_manifest.get("date_range")
        if cover_asset_id is None:
            cover_asset_id = bundle_manifest.get("cover_asset_id")
        for bitem in bundle_manifest["items"]:
            aid = int(bitem["id"])
            media_base = f"/s/{token}/media/{aid}"
            is_video = str(bitem.get("media_type") or "photo") == "video" and bool(bitem.get("video_rel"))
            items.append(
                {
                    "id": aid,
                    "src": media_base,
                    "src_640": f"{media_base}?tier=640{v_suffix}",
                    "src_1280": f"{media_base}?tier=1280{v_suffix}",
                    "src_2560": f"{media_base}?tier=2560{v_suffix}",
                    "video_src": f"{media_base}?tier=video{v_suffix}" if is_video else None,
                    "download_src": f"{media_base}?download=1",
                    "filename": str(bitem.get("filename") or f"photo_{aid}.jpg"),
                    "caption": str(bitem.get("caption") or ""),
                    "date": str(bitem.get("captured_at") or "")[:10],
                    "width": int(bitem.get("width") or 1600),
                    "height": int(bitem.get("height") or 1067),
                    "aspect_ratio": float(bitem.get("aspect_ratio") or 1.5),
                    "media_type": "video" if is_video else "photo",
                    "duration_sec": bitem.get("duration_sec"),
                    "dominant_color": str(bitem.get("dominant_color") or "#1c2030"),
                    "exif": bitem.get("exif"),
                }
            )
    else:
        with db.read_conn() as rconn:
            assets = sharing_q.list_shared_link_assets(rconn, int(link["id"]))
        for asset in assets:
            aid = int(asset["id"])
            stem = sanitize_filename_stem(str(asset.get("stem") or f"photo_{aid}"))
            fname = f"{stem}.jpg"
            date_str = str(asset.get("captured_at_utc") or "")[:10]
            caption = str(asset.get("user_caption") or "").strip()
            media_base = f"/s/{token}/media/{aid}"
            w = int(asset.get("width") or 1600)
            h = int(asset.get("height") or 1067)
            aspect = float(asset.get("aspect_ratio") or (w / h if h > 0 else 1.5))
            items.append(
                {
                    "id": aid,
                    "src": media_base,
                    "src_640": media_base,
                    "src_1280": media_base,
                    "src_2560": media_base,
                    "video_src": None,
                    "download_src": f"{media_base}?download=1",
                    "filename": fname,
                    "caption": caption,
                    "date": date_str,
                    "width": w,
                    "height": h,
                    "aspect_ratio": aspect,
                    "media_type": "photo",
                    "duration_sec": None,
                    "dominant_color": "#1c2030",
                    "exif": None,
                }
            )

    cover_index = 0
    if cover_asset_id is not None:
        for idx, it in enumerate(items):
            if int(it["id"]) == int(cover_asset_id):
                cover_index = idx
                break

    origin = _resolve_public_origin(request)
    og_url = f"{origin}/s/{token}"
    og_image_url: str | None = None
    if not has_pw and bundle_dir is not None and (bundle_dir / "og_cover.jpg").is_file():
        og_q = f"?v={bundle_ver}" if bundle_ver else ""
        og_image_url = f"{origin}/s/{token}/og.jpg{og_q}"

    allow_dl = bool(link.get("allow_download", True))
    allow_favs = bool(link.get("allow_favorites", True))

    raw_pick_goal = link.get("pick_goal_count")
    if raw_pick_goal is None and isinstance(bundle_manifest, dict):
        raw_pick_goal = bundle_manifest.get("pick_goal_count")
    if raw_pick_goal is None and link.get("id") is not None:
        with contextlib.suppress(Exception), db.read_conn() as rconn:
            grow = rconn.execute(
                "SELECT pick_goal_count FROM shared_links WHERE id = ?",
                (int(link["id"]),),
            ).fetchone()
            if grow is not None:
                raw_pick_goal = grow["pick_goal_count"]
    pick_goal_count = int(raw_pick_goal) if isinstance(raw_pick_goal, int) and raw_pick_goal > 0 else None

    album_html = render_album_html(
        title=str(link["title"]),
        items=items,
        allow_download=allow_dl,
        strip_metadata=bool(link.get("strip_metadata", True)),
        description=link.get("description"),
        date_range=date_range,
        theme=theme,
        allow_favorites=allow_favs,
        favorites_url=f"/s/{token}/favorites" if allow_favs else None,
        download_all_url=f"/s/{token}/download.zip" if allow_dl else None,
        beacon_url=f"/s/{token}/beacon",
        og_url=og_url,
        og_image_url=og_image_url,
        cover_index=cover_index,
        qr_base_url=f"/s/{token}/qr.svg",
        home_url="/about",
        pick_goal_count=pick_goal_count,
    )
    return HTMLResponse(
        content=album_html,
        status_code=200,
        headers={"Cache-Control": "no-store"},
    )


@public_router.post("/{token}/unlock")
async def public_shared_album_unlock(
    request: Request,
    token: str,
) -> Response:
    """Verify shared album password with rate limiting & constant-time compare, setting scoped HttpOnly cookie."""
    config: BootstrapConfig = request.app.state.config
    read_only = bool(getattr(request.app.state, "read_only_mode", False))
    link, _bundle_dir, _from_edge = _resolve_active_public_link(request, token)
    theme = str(link.get("theme") or "obsidian")
    canonical_token = str(link["token"])

    raw_body = await request.body()
    content_type = (request.headers.get("content-type") or "").lower()
    wants_json = "application/json" in content_type or "application/json" in (
        request.headers.get("accept") or ""
    ).lower()

    client_ip = _extract_public_client_ip(request)
    limiter = _get_share_unlock_limiter(request)
    allowed, retry_after = limiter.check_and_record(
        client_ip=client_ip,
        token=canonical_token,
    )
    if not allowed:
        rl_headers = {
            "Cache-Control": "no-store",
            "Retry-After": str(retry_after),
        }
        if wants_json:
            return JSONResponse(
                content={
                    "unlocked": False,
                    "detail": "Too many unlock attempts. Please try again later.",
                },
                status_code=429,
                headers=rl_headers,
            )
        prompt_html = render_password_prompt_html(
            title=str(link["title"]),
            unlock_action=f"/s/{token}/unlock",
            error_message="Too many password attempts. Please wait a few minutes and try again.",
            theme=theme,
        )
        return HTMLResponse(
            content=prompt_html,
            status_code=429,
            headers=rl_headers,
        )

    candidate_password = ""
    if "application/json" in content_type:
        try:
            parsed = json.loads(raw_body.decode("utf-8") or "{}")
            if isinstance(parsed, dict) and isinstance(parsed.get("password"), str):
                candidate_password = parsed["password"]
        except (UnicodeDecodeError, json.JSONDecodeError):
            candidate_password = ""
    else:
        parsed_form = parse_qs(raw_body.decode("utf-8", errors="ignore"), keep_blank_values=True)
        pw_list = parsed_form.get("password") or []
        if pw_list:
            candidate_password = str(pw_list[0])

    password_hash = link.get("password_hash")
    if password_hash and not sharing_q.verify_share_password(
        candidate_password,
        str(password_hash),
    ):
        analytics_routes.record_request_event(
            request,
            surface="share",
            event_type="unlock_fail",
            path=f"/s/{token}",
            share_link_id=int(link["id"]) if link.get("id") is not None else None,
            share_token=canonical_token,
            status_code=401,
        )
        if wants_json:
            return JSONResponse(
                content={"unlocked": False, "detail": "Incorrect password"},
                status_code=401,
                headers={"Cache-Control": "no-store"},
            )
        prompt_html = render_password_prompt_html(
            title=str(link["title"]),
            unlock_action=f"/s/{token}/unlock",
            error_message="Incorrect password. Please try again.",
            theme=theme,
        )
        return HTMLResponse(
            content=prompt_html,
            status_code=401,
            headers={"Cache-Control": "no-store"},
        )

    limiter.reset_ip_token(client_ip=client_ip, token=canonical_token)
    analytics_routes.record_request_event(
        request,
        surface="share",
        event_type="unlock_success",
        path=f"/s/{token}",
        share_link_id=int(link["id"]) if link.get("id") is not None else None,
        share_token=canonical_token,
        status_code=200,
    )

    resp: Response
    if wants_json:
        resp = JSONResponse(
            content={"unlocked": True},
            status_code=200,
            headers={"Cache-Control": "no-store"},
        )
    else:
        resp = RedirectResponse(url=f"/s/{token}", status_code=303)

    if password_hash:
        resp.set_cookie(
            key=_cookie_name_for_token(canonical_token),
            value=sharing_q.make_unlock_cookie_value(
                canonical_token,
                str(password_hash),
                data_dir=config.data_dir,
                read_only=read_only,
            ),
            path=f"/s/{token}",
            httponly=True,
            samesite="lax",
            secure=_is_https_request(request),
        )
    return resp


@public_router.get("/{token}/og.jpg")
async def public_shared_album_og_image(
    request: Request,
    token: str,
) -> Response:
    """Serve the 1200x630 OpenGraph cover JPEG (strictly blocked for password-protected albums)."""
    link, bundle_dir, _from_edge = _resolve_active_public_link(request, token)
    if link.get("has_password"):
        raise HTTPException(status_code=403, detail="OpenGraph preview disabled for protected albums")
    if bundle_dir is None:
        raise HTTPException(status_code=404, detail="OpenGraph cover not available")
    og_path = (bundle_dir / "og_cover.jpg").resolve()
    if not og_path.is_relative_to(bundle_dir) or not og_path.is_file():
        raise HTTPException(status_code=404, detail="OpenGraph cover not found")
    return FileResponse(
        path=og_path,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )


@public_router.get("/{token}/qr.svg")
def public_shared_album_qr_svg(
    request: Request,
    token: str,
    photo: int | None = Query(default=None),
) -> Response:
    """Generate a crisp inline-ready SVG QR code for the shared album (or a specific #photo=ID)."""
    import segno

    _link, _bundle_dir, _from_edge = _resolve_active_public_link(request, token)
    origin = _resolve_public_origin(request)
    target_url = f"{origin}/s/{token}"
    if photo is not None and photo > 0:
        target_url = f"{target_url}#photo={int(photo)}"

    qr = segno.make(target_url, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", xmldecl=False, border=2, dark="#0b0d14", light="#ffffff")
    return Response(
        content=buf.getvalue(),
        media_type="image/svg+xml",
        headers={
            "Cache-Control": "public, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )


@public_router.get("/{token}/download.zip")
async def public_shared_album_download_zip(
    request: Request,
    token: str,
    assets: str | None = Query(default=None),
) -> Response:
    """Stream the entire shared album (or a selected ?assets=1,2,3 subset) as a temp-file ZIP (<2MB RAM)."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    link, bundle_dir, _from_edge = _resolve_active_public_link(request, token)

    if not _is_link_unlocked(request, link):
        raise HTTPException(status_code=401, detail="Password required to download this album")
    if not bool(link.get("allow_download", True)):
        raise HTTPException(status_code=403, detail="Downloads are disabled for this shared album")

    selected_filter: set[int] | None = None
    if assets and assets.strip():
        parsed_ids: set[int] = set()
        for part in assets.split(","):
            part = part.strip()
            if part.isdigit():
                parsed_ids.add(int(part))
        if parsed_ids:
            selected_filter = parsed_ids

    safe_album = sanitize_filename_stem(str(link.get("title") or "mirrormere_album"))
    zip_suffix = "_favorites" if selected_filter is not None else ""
    bundle_manifest = link.get("_bundle_manifest")

    def _build_zip_temp_file() -> Path:
        with tempfile.NamedTemporaryFile(
            prefix="mm_share_zip_",
            suffix=".zip",
            delete=False,
        ) as tmp_fh:
            tmp_path = Path(tmp_fh.name)
        try:
            used_names: set[str] = set()
            with zipfile.ZipFile(
                tmp_path,
                mode="w",
                compression=zipfile.ZIP_STORED,
                allowZip64=True,
            ) as zf:
                if (
                    bundle_dir is not None
                    and isinstance(bundle_manifest, dict)
                    and isinstance(bundle_manifest.get("items"), list)
                ):
                    for item in bundle_manifest["items"]:
                        item_id = int(item.get("id", -1))
                        if selected_filter is not None and item_id not in selected_filter:
                            continue
                        dl_rel = str(item.get("dl_rel") or "")
                        if not dl_rel:
                            continue
                        fpath = (bundle_dir / dl_rel).resolve()
                        if not fpath.is_relative_to(bundle_dir) or not fpath.is_file():
                            continue
                        fname = _unique_export_filename(
                            str(item.get("filename") or fpath.name),
                            used_names,
                        )
                        zf.write(fpath, arcname=fname)
                else:
                    from mirrormere.worker.handlers.share_renderer import render_share_image

                    with db.read_conn() as rconn:
                        db_assets = sharing_q.list_shared_link_assets(rconn, int(link["id"]))
                    for asset in db_assets:
                        aid = int(asset["id"])
                        if selected_filter is not None and aid not in selected_filter:
                            continue
                        img_bytes, _mime, suggested = render_share_image(
                            db,
                            aid,
                            strip_metadata=bool(link["strip_metadata"]),
                            bake_edits=bool(link["bake_edits"]),
                            size_preset=link["size_preset"],
                            output_format="jpeg",
                            config=config,
                        )
                        fname = _unique_export_filename(suggested, used_names)
                        zf.writestr(fname, img_bytes)
            return tmp_path
        except Exception:
            _unlink_temp_file(tmp_path)
            raise

    try:
        zip_tmp_path = await asyncio.to_thread(_build_zip_temp_file)
    except Exception as exc:
        _raise_for_error(exc)
        raise  # pragma: no cover

    analytics_routes.record_request_event(
        request,
        surface="share",
        event_type="zip_download",
        path=f"/s/{token}",
        share_link_id=int(link["id"]) if link.get("id") is not None else None,
        share_token=str(link["token"]),
        meta={
            "favorites_only": selected_filter is not None,
            "selected_count": len(selected_filter) if selected_filter is not None else None,
        },
        dedup_window_sec=5,
    )

    return FileResponse(
        path=zip_tmp_path,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_album}{zip_suffix}.zip"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
        background=BackgroundTask(_unlink_temp_file, zip_tmp_path),
    )


@public_router.post("/{token}/beacon", status_code=204)
async def public_shared_album_view_beacon(
    request: Request,
    token: str,
) -> Response:
    """Non-blocking first-party analytics & view count beacon fired by share pages."""
    db: Database = request.app.state.db
    read_only = bool(getattr(request.app.state, "read_only_mode", False))
    if not read_only:
        payload = await analytics_routes.parse_small_beacon_json(request)
        raw_event = str(payload.get("event_type") or "page_view").strip().lower()
        allowed_share_events = (
            "page_view",
            "engagement",
            "lightbox_open",
            "photo_download",
            "zip_download",
            "share_click",
        )
        if raw_event not in allowed_share_events:
            raw_event = "page_view"

        link_id: int | None = None
        canonical_token = token
        with contextlib.suppress(Exception), db.read_conn() as rconn:
            link = sharing_q.get_shared_link_by_token(rconn, token)
            if link is not None and link["status"] == "active":
                link_id = int(link["id"])
                canonical_token = str(link["token"])

        if link_id is not None:
            raw_asset_id = payload.get("asset_id")
            asset_id = (
                int(raw_asset_id) if isinstance(raw_asset_id, int) and raw_asset_id > 0 else None
            )
            raw_dur = payload.get("duration_ms")
            duration_ms = (
                int(raw_dur) if isinstance(raw_dur, (int, float)) and raw_dur > 0 else None
            )
            meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else None
            dedup_sec = (
                4
                if raw_event == "page_view"
                else (5 if raw_event in ("zip_download", "photo_download") else (10 if raw_event == "lightbox_open" else 0))
            )
            ev_res = analytics_routes.record_request_event(
                request,
                surface="share",
                event_type=raw_event,
                path=f"/s/{canonical_token}",
                share_link_id=link_id,
                share_token=canonical_token,
                asset_id=asset_id,
                referrer=str(payload.get("referrer") or "").strip() or None,
                utm_source=str(payload.get("utm_source") or "").strip() or None,
                utm_medium=str(payload.get("utm_medium") or "").strip() or None,
                utm_campaign=str(payload.get("utm_campaign") or "").strip() or None,
                screen_bucket=str(payload.get("screen_bucket") or "").strip() or None,
                duration_ms=duration_ms,
                meta=meta,
                dedup_window_sec=dedup_sec,
            )
            if raw_event == "page_view" and ev_res.get("recorded") and not ev_res.get("is_bot"):
                with contextlib.suppress(Exception), db.write_tx() as wconn:
                    sharing_q.increment_shared_link_views(wconn, link_id)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@public_router.get("/{token}/favorites")
def public_shared_album_get_favorites(
    request: Request,
    token: str,
) -> JSONResponse:
    """Fetch aggregate favorite counts and this visitor's hearted assets."""
    db: Database = request.app.state.db
    link, _bundle_dir, _from_edge = _resolve_active_public_link(request, token)
    if not _is_link_unlocked(request, link):
        raise HTTPException(status_code=401, detail="Password required to view this album")
    if not bool(link.get("allow_favorites", True)):
        raise HTTPException(status_code=403, detail="Guest favorites are disabled for this album")

    visitor_key = request.cookies.get(_VISITOR_COOKIE_NAME)
    summary: dict[str, Any] = {"counts": {}, "mine": [], "visitor_name": None, "total_favorites": 0}
    if link.get("id") is not None:
        with contextlib.suppress(Exception), db.read_conn() as rconn:
            summary = sharing_q.get_visitor_favorites_summary(
                rconn,
                link_id=int(link["id"]),
                visitor_key=visitor_key,
            )
    return JSONResponse(content=summary, headers={"Cache-Control": "no-store"})


@public_router.post("/{token}/favorites")
def public_shared_album_toggle_favorite(
    request: Request,
    token: str,
    body: PublicFavoriteToggleRequest,
) -> JSONResponse:
    """Toggle a guest favorite heart on an asset inside a shared album."""
    db: Database = request.app.state.db
    read_only = bool(getattr(request.app.state, "read_only_mode", False))
    link, _bundle_dir, _from_edge = _resolve_active_public_link(request, token)
    if not _is_link_unlocked(request, link):
        raise HTTPException(status_code=401, detail="Password required to favorite photos")
    if not bool(link.get("allow_favorites", True)):
        raise HTTPException(status_code=403, detail="Guest favorites are disabled for this album")
    if _asset_belongs_to_link(db, link, body.asset_id) is None:
        raise HTTPException(status_code=404, detail="Asset not found in shared album")
    if read_only or link.get("id") is None:
        raise HTTPException(
            status_code=503,
            detail="Favorites require home server connection and are temporarily paused in standby mode.",
        )

    visitor_key = request.cookies.get(_VISITOR_COOKIE_NAME)
    created_cookie = False
    if not visitor_key or len(visitor_key.strip()) < 8:
        visitor_key = secrets.token_urlsafe(18)
        created_cookie = True

    with db.write_tx() as wconn:
        res = sharing_q.toggle_shared_link_favorite(
            wconn,
            link_id=int(link["id"]),
            asset_id=int(body.asset_id),
            visitor_key=visitor_key,
            visitor_name=body.visitor_name,
        )
        if body.note and body.note.strip():
            clean_note = body.note.strip()[:1000]
            clean_guest = (body.visitor_name or "").strip()[:80]
            wconn.execute(
                """
                INSERT INTO share_guest_notes (share_link_id, asset_id, guest_name, note_text)
                VALUES (?, ?, ?, ?)
                """,
                (int(link["id"]), int(body.asset_id), clean_guest, clean_note),
            )

    if res.get("favorited"):
        analytics_routes.record_request_event(
            request,
            surface="share",
            event_type="favorite",
            path=f"/s/{token}",
            share_link_id=int(link["id"]),
            share_token=str(link["token"]),
            asset_id=int(body.asset_id),
        )
    resp = JSONResponse(content=res, headers={"Cache-Control": "no-store"})
    if created_cookie:
        resp.set_cookie(
            key=_VISITOR_COOKIE_NAME,
            value=visitor_key,
            path="/s",
            max_age=60 * 60 * 24 * 365,
            httponly=True,
            samesite="lax",
            secure=_is_https_request(request),
        )
    return resp


@public_router.patch("/{token}/favorites")
def public_shared_album_set_visitor_name(
    request: Request,
    token: str,
    body: PublicFavoriteNameRequest,
) -> JSONResponse:
    """Attach an optional display name to a guest's hearted picks."""
    db: Database = request.app.state.db
    read_only = bool(getattr(request.app.state, "read_only_mode", False))
    link, _bundle_dir, _from_edge = _resolve_active_public_link(request, token)
    if not _is_link_unlocked(request, link):
        raise HTTPException(status_code=401, detail="Password required")
    visitor_key = request.cookies.get(_VISITOR_COOKIE_NAME)
    if visitor_key and not read_only and link.get("id") is not None:
        with db.write_tx() as wconn:
            wconn.execute(
                """
                UPDATE shared_link_favorites
                SET visitor_name = ?
                WHERE link_id = ? AND visitor_key = ?
                """,
                (body.visitor_name.strip()[:80], int(link["id"]), visitor_key.strip()),
            )
    return JSONResponse(content={"ok": True}, headers={"Cache-Control": "no-store"})


@public_router.post("/{token}/notes", response_model=ShareGuestNoteOut)
def public_shared_album_create_note(
    request: Request,
    token: str,
    body: PublicGuestNoteCreateRequest,
) -> JSONResponse:
    """Persist a guest proofing note on an asset inside a shared album (password-cookie protected)."""
    db: Database = request.app.state.db
    read_only = bool(getattr(request.app.state, "read_only_mode", False))
    link, _bundle_dir, _from_edge = _resolve_active_public_link(request, token)
    if not _is_link_unlocked(request, link):
        raise HTTPException(status_code=401, detail="Password required to add proofing notes")
    if _asset_belongs_to_link(db, link, body.asset_id) is None:
        raise HTTPException(status_code=404, detail="Asset not found in shared album")
    if read_only or link.get("id") is None:
        raise HTTPException(
            status_code=503,
            detail="Guest proofing notes require home server connection and are paused in standby mode.",
        )

    clean_text = body.note_text.strip()
    if not clean_text:
        raise HTTPException(status_code=400, detail="note_text must not be empty")
    clean_guest = (body.guest_name or "").strip()[:80]

    with db.write_tx() as wconn:
        row = wconn.execute(
            """
            INSERT INTO share_guest_notes (share_link_id, asset_id, guest_name, note_text)
            VALUES (?, ?, ?, ?)
            RETURNING id, share_link_id, asset_id, guest_name, note_text, created_at
            """,
            (int(link["id"]), int(body.asset_id), clean_guest, clean_text[:1000]),
        ).fetchone()
    assert row is not None
    payload = ShareGuestNoteOut(
        id=int(row["id"]),
        share_link_id=int(row["share_link_id"]),
        asset_id=int(row["asset_id"]),
        guest_name=str(row["guest_name"] or ""),
        note_text=str(row["note_text"]),
        created_at=str(row["created_at"]),
    )
    analytics_routes.record_request_event(
        request,
        surface="share",
        event_type="note",
        path=f"/s/{token}",
        share_link_id=int(link["id"]),
        share_token=str(link["token"]),
        asset_id=int(body.asset_id),
    )
    return JSONResponse(content=payload.model_dump(), headers={"Cache-Control": "no-store"})


@public_router.get("/{token}/media/{asset_id}")
async def public_shared_album_media(
    request: Request,
    token: str,
    asset_id: int,
    tier: Literal["640", "1280", "2560", "video"] | None = Query(default=None),
    v: str | None = Query(default=None),
    download: bool = Query(default=False),
) -> Response:
    """Serve edge-cached WebP tiers, Range-streamed MP4 videos, or download JPEGs strictly for assets in the link."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    read_only = bool(getattr(request.app.state, "read_only_mode", False))
    link, bundle_dir, _from_edge = _resolve_active_public_link(request, token)

    if not _is_link_unlocked(request, link):
        raise HTTPException(status_code=401, detail="Password required to view this album")

    item_meta = _asset_belongs_to_link(db, link, int(asset_id))
    if item_meta is None:
        raise HTTPException(status_code=404, detail="Asset not found in shared album")

    if download and not bool(link.get("allow_download", True)):
        raise HTTPException(status_code=403, detail="Downloads are disabled for this shared album")

    if download:
        analytics_routes.record_request_event(
            request,
            surface="share",
            event_type="photo_download",
            path=f"/s/{token}",
            share_link_id=int(link["id"]) if link.get("id") is not None else None,
            share_token=str(link["token"]),
            asset_id=int(asset_id),
            dedup_window_sec=5,
        )

    has_pw = bool(link.get("has_password"))
    bundle_ver = str(link.get("bundle_version") or "")
    if has_pw:
        cache_control = "no-store"
    elif not download and v and bundle_ver and v == bundle_ver:
        cache_control = "public, max-age=31536000, immutable"
    else:
        cache_control = "public, max-age=3600"

    base_headers = {
        "Cache-Control": cache_control,
        "X-Content-Type-Options": "nosniff",
    }

    # 1. Fast Path: Serve directly from pre-rendered immutable edge bundle (zero CPU, 24/7 on OCI!)
    if bundle_dir is not None:
        if tier == "video":
            video_rel = str(item_meta.get("video_rel") or f"v/{int(asset_id)}.mp4")
            video_path = (bundle_dir / video_rel).resolve()
            if video_path.is_relative_to(bundle_dir) and video_path.is_file():
                return _stream_file_range(
                    video_path,
                    media_type="video/mp4",
                    range_header=request.headers.get("range"),
                    extra_headers=base_headers,
                )

        if tier in ("640", "1280", "2560") and not download:
            webp_path = (bundle_dir / "m" / f"{int(asset_id)}_{tier}.webp").resolve()
            if webp_path.is_relative_to(bundle_dir) and webp_path.is_file():
                return FileResponse(
                    path=webp_path,
                    media_type="image/webp",
                    headers=base_headers,
                )

        dl_rel = str(item_meta.get("dl_rel") or f"d/{int(asset_id)}.jpg")
        dl_mime = str(item_meta.get("dl_mime") or "image/jpeg")
        dl_fname = str(item_meta.get("filename") or f"photo_{int(asset_id)}.jpg")
        dl_path = (bundle_dir / dl_rel).resolve()
        if dl_path.is_relative_to(bundle_dir) and dl_path.is_file():
            disp = f'attachment; filename="{dl_fname}"' if download else f'inline; filename="{dl_fname}"'
            return FileResponse(
                path=dl_path,
                media_type=dl_mime,
                headers={**base_headers, "Content-Disposition": disp},
            )

    # 2. OCI Read-Only Standby Fallback for legacy unbundled links: serve synced WebP proxy
    if read_only:
        proxies_root = config.proxies_dir.expanduser().resolve()
        with contextlib.suppress(Exception), db.read_conn() as rconn:
            rows = rconn.execute(
                "SELECT tier, rel_path FROM asset_proxies WHERE asset_id = ?",
                (int(asset_id),),
            ).fetchall()
            by_tier = {str(r["tier"]): str(r["rel_path"]) for r in rows}
            order = ("grid_640", "loupe_2560", "micro_320") if tier == "640" else ("loupe_2560", "grid_640", "micro_320")
            for p_tier in order:
                rel = by_tier.get(p_tier)
                if rel:
                    cand = (proxies_root / rel).resolve()
                    if cand.is_relative_to(proxies_root) and cand.is_file():
                        return FileResponse(
                            path=cand,
                            media_type="image/webp",
                            headers=base_headers,
                        )
        raise HTTPException(status_code=404, detail="Pre-rendered share media not synced to edge yet")

    # 3. Legacy on-the-fly fallback when running with originals locally
    from mirrormere.worker.handlers.share_renderer import render_share_image

    try:
        img_bytes, mime_type, filename = await asyncio.to_thread(
            render_share_image,
            db,
            int(asset_id),
            strip_metadata=bool(link["strip_metadata"]),
            bake_edits=bool(link["bake_edits"]),
            size_preset=link["size_preset"],
            output_format="jpeg",
            config=config,
        )
    except Exception as exc:
        _raise_for_error(exc)
        raise  # pragma: no cover

    headers: dict[str, str] = {
        **base_headers,
        "Content-Disposition": (
            f'attachment; filename="{filename}"' if download else f'inline; filename="{filename}"'
        ),
    }
    return Response(content=img_bytes, media_type=mime_type, headers=headers)
