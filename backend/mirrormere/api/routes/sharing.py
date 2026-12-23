"""Multi-channel Sharing Suite & Live Shared Album routes (/api/share/* and /s/{token}*)."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import sharing as sharing_q
from mirrormere.secrets import delete_secret, get_secret, set_secret
from mirrormere.worker.handlers.edit_renderer import sanitize_filename_stem
from mirrormere.worker.handlers.share_renderer import (
    ShareOutputFormat,
    ShareSizePreset,
    _write_bytes_atomic,
    publish_encrypted_gallery_for_assets,
    publish_self_hosted_static_album,
    publish_to_s3_r2,
    render_album_html,
    render_password_prompt_html,
    render_share_image,
)

router = APIRouter(prefix="/api/share", tags=["sharing"])
public_router = APIRouter(prefix="/s", tags=["public-share"])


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


class ShareLinkCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    asset_ids: list[int] = Field(min_length=1)
    strip_metadata: bool = True
    bake_edits: bool = True
    size_preset: ShareSizePreset = "2k"
    allow_download: bool = True
    password: str | None = None
    expires_in_hours: int | None = Field(default=None, ge=1, le=24 * 365 * 5)


class ShareLinkOut(BaseModel):
    id: int
    token: str
    title: str
    provider: str
    status: Literal["active", "revoked", "expired"]
    share_url: str
    asset_count: int
    cover_asset_id: int | None = None
    strip_metadata: bool
    bake_edits: bool
    size_preset: str
    allow_download: bool
    has_password: bool
    expires_at: str | None = None
    view_count: int
    created_at: str
    revoked_at: str | None = None


class ShareLinkListResponse(BaseModel):
    links: list[ShareLinkOut] = Field(default_factory=list)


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


def _build_share_url(request: Request, link: dict[str, Any]) -> str:
    if link.get("external_url"):
        return str(link["external_url"])
    base = str(request.base_url).rstrip("/")
    return f"{base}/s/{link['token']}"


def _to_share_link_out(request: Request, link: dict[str, Any]) -> ShareLinkOut:
    return ShareLinkOut(
        id=int(link["id"]),
        token=str(link["token"]),
        title=str(link["title"]),
        provider=str(link["provider"]),
        status=link["status"],
        share_url=_build_share_url(request, link),
        asset_count=int(link["asset_count"]),
        cover_asset_id=link["cover_asset_id"],
        strip_metadata=bool(link["strip_metadata"]),
        bake_edits=bool(link["bake_edits"]),
        size_preset=str(link["size_preset"]),
        allow_download=bool(link["allow_download"]),
        has_password=bool(link["has_password"]),
        expires_at=link["expires_at"],
        view_count=int(link["view_count"]),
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


def _validate_output_dir(raw_dir: str) -> Path:
    if "\x00" in raw_dir or not raw_dir.strip():
        raise ValueError("Invalid output_dir path")
    target = Path(raw_dir.strip()).expanduser().resolve()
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


def _resolve_active_public_link(db: Database, token: str) -> dict[str, Any]:
    with db.read_conn() as rconn:
        link = sharing_q.get_shared_link_by_token(rconn, token)
    if link is None:
        raise HTTPException(status_code=404, detail="Shared album link not found")
    if link["status"] == "revoked":
        raise HTTPException(status_code=410, detail="This shared album link has been revoked")
    if link["status"] == "expired":
        with db.write_tx() as wconn:
            sharing_q.mark_shared_link_expired(wconn, int(link["id"]))
        raise HTTPException(status_code=410, detail="This shared album link has expired")
    return link


def _is_link_unlocked(
    request: Request,
    link: dict[str, Any],
    query_password: str | None = None,
) -> tuple[bool, bool]:
    """Return ``(unlocked, via_query_password)`` for a shared link."""
    password_hash = link.get("password_hash")
    if not password_hash:
        return True, False

    cookie_val = request.cookies.get(_cookie_name_for_token(str(link["token"])))
    if sharing_q.verify_unlock_cookie_value(
        cookie_val,
        token=str(link["token"]),
        password_hash=str(password_hash),
    ):
        return True, False

    if query_password and sharing_q.verify_share_password(query_password, str(password_hash)):
        return True, True

    return False, False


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


@router.post("/export")
async def share_export_endpoint(
    request: Request,
    body: ShareExportRequest,
) -> Response:
    """Export selected assets as a ZIP download, clean folder, or Google Photos staging handoff."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    asset_ids = _dedupe_asset_ids(body.asset_ids)
    safe_album = sanitize_filename_stem(body.album_name or "mirrormere_share")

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

    if body.mode == "zip_download":
        try:
            rendered_files = await asyncio.to_thread(_render_batch)
        except Exception as exc:
            _raise_for_error(exc)
            raise  # pragma: no cover

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_STORED) as zf:
            for fname, data in rendered_files:
                zf.writestr(fname, data)
        zip_bytes = buf.getvalue()
        zip_filename = f"{safe_album}.zip"
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{zip_filename}"',
                "Cache-Control": "no-store",
            },
        )

    # Folder or Google Photos staging handoff
    utc_stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    try:
        if body.output_dir and body.output_dir.strip():
            target_dir = _validate_output_dir(body.output_dir)
        elif body.mode == "google_photos_handoff":
            target_dir = _validate_output_dir(
                str(config.data_dir / "exports" / "google_photos" / f"{utc_stamp}_{safe_album}")
            )
        else:
            target_dir = _validate_output_dir(
                str(config.data_dir / "exports" / "shared" / f"{utc_stamp}_{safe_album}")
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


@router.post("/links", response_model=ShareLinkOut)
def create_share_link_endpoint(
    request: Request,
    body: ShareLinkCreateRequest,
) -> ShareLinkOut:
    """Create a live share link backed by a cryptographically random token and optional password."""
    db: Database = request.app.state.db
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
                strip_metadata=body.strip_metadata,
                bake_edits=body.bake_edits,
                size_preset=body.size_preset,
                allow_download=body.allow_download,
                password_hash=password_hash,
                expires_at=expires_at,
            )
    except ValueError as exc:
        _raise_for_error(exc)
        raise  # pragma: no cover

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
    return ShareLinkListResponse(links=[_to_share_link_out(request, item) for item in links])


@router.delete("/links/{link_id}", response_model=ShareLinkOut)
def revoke_share_link_endpoint(
    request: Request,
    link_id: int,
) -> ShareLinkOut:
    """Immediately revoke a shared link so public access is invalidated."""
    db: Database = request.app.state.db
    with db.write_tx() as wconn:
        revoked = sharing_q.revoke_shared_link(wconn, link_id)
    if revoked is None:
        raise HTTPException(status_code=404, detail=f"Share link {link_id} not found")
    return _to_share_link_out(request, revoked)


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
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    use_keyring = bool(getattr(request.app.state, "use_keyring", True))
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


@public_router.get("/{token}", response_class=HTMLResponse)
def public_shared_album_page(
    request: Request,
    token: str,
    p: str | None = Query(default=None),
) -> HTMLResponse:
    """Render public dark-mode shared album HTML (or sleek password prompt if locked)."""
    db: Database = request.app.state.db
    link = _resolve_active_public_link(db, token)
    unlocked, via_query_pw = _is_link_unlocked(request, link, query_password=p)

    if not unlocked:
        error_msg = "Incorrect password. Please try again." if p is not None else None
        prompt_html = render_password_prompt_html(
            title=str(link["title"]),
            unlock_action=f"/s/{link['token']}/unlock",
            error_message=error_msg,
        )
        return HTMLResponse(
            content=prompt_html,
            status_code=200,
            headers={"Cache-Control": "no-store"},
        )

    with db.write_tx() as wconn:
        sharing_q.increment_shared_link_views(wconn, int(link["id"]))
        assets = sharing_q.list_shared_link_assets(wconn, int(link["id"]))

    items: list[dict[str, Any]] = []
    for asset in assets:
        aid = int(asset["id"])
        stem = sanitize_filename_stem(str(asset.get("stem") or f"photo_{aid}"))
        fname = f"{stem}.jpg"
        date_str = str(asset.get("captured_at_utc") or "")[:10]
        caption = str(asset.get("user_caption") or date_str or fname)
        media_base = f"/s/{link['token']}/media/{aid}"
        items.append(
            {
                "src": media_base,
                "download_src": f"{media_base}?download=1",
                "filename": fname,
                "caption": caption,
                "date": date_str,
            }
        )

    album_html = render_album_html(
        title=str(link["title"]),
        items=items,
        allow_download=bool(link["allow_download"]),
        strip_metadata=bool(link["strip_metadata"]),
    )
    resp = HTMLResponse(
        content=album_html,
        status_code=200,
        headers={"Cache-Control": "no-store"},
    )
    if via_query_pw and link.get("password_hash"):
        resp.set_cookie(
            key=_cookie_name_for_token(str(link["token"])),
            value=sharing_q.make_unlock_cookie_value(
                str(link["token"]),
                str(link["password_hash"]),
            ),
            path=f"/s/{link['token']}",
            httponly=True,
            samesite="lax",
            secure=(request.url.scheme == "https"),
        )
    return resp


@public_router.post("/{token}/unlock")
async def public_shared_album_unlock(
    request: Request,
    token: str,
) -> Response:
    """Verify shared album password with constant-time compare and set scoped HttpOnly cookie."""
    db: Database = request.app.state.db
    link = _resolve_active_public_link(db, token)

    raw_body = await request.body()
    content_type = (request.headers.get("content-type") or "").lower()
    wants_json = "application/json" in content_type or "application/json" in (
        request.headers.get("accept") or ""
    ).lower()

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
        if wants_json:
            return JSONResponse(
                content={"unlocked": False, "detail": "Incorrect password"},
                status_code=401,
                headers={"Cache-Control": "no-store"},
            )
        prompt_html = render_password_prompt_html(
            title=str(link["title"]),
            unlock_action=f"/s/{link['token']}/unlock",
            error_message="Incorrect password. Please try again.",
        )
        return HTMLResponse(
            content=prompt_html,
            status_code=401,
            headers={"Cache-Control": "no-store"},
        )

    resp: Response
    if wants_json:
        resp = JSONResponse(
            content={"unlocked": True},
            status_code=200,
            headers={"Cache-Control": "no-store"},
        )
    else:
        resp = RedirectResponse(url=f"/s/{link['token']}", status_code=303)

    if password_hash:
        resp.set_cookie(
            key=_cookie_name_for_token(str(link["token"])),
            value=sharing_q.make_unlock_cookie_value(
                str(link["token"]),
                str(password_hash),
            ),
            path=f"/s/{link['token']}",
            httponly=True,
            samesite="lax",
            secure=(request.url.scheme == "https"),
        )
    return resp


@public_router.get("/{token}/media/{asset_id}")
async def public_shared_album_media(
    request: Request,
    token: str,
    asset_id: int,
    download: bool = Query(default=False),
    p: str | None = Query(default=None),
) -> Response:
    """Serve a privacy-rendered photo strictly if asset_id belongs to the active shared link."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    link = _resolve_active_public_link(db, token)

    unlocked, _ = _is_link_unlocked(request, link, query_password=p)
    if not unlocked:
        raise HTTPException(status_code=401, detail="Password required to view this album")

    with db.read_conn() as rconn:
        belongs = sharing_q.is_asset_in_shared_link(rconn, int(link["id"]), int(asset_id))
    if not belongs:
        raise HTTPException(status_code=404, detail="Asset not found in shared album")

    if download and not bool(link["allow_download"]):
        raise HTTPException(status_code=403, detail="Downloads are disabled for this shared album")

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
        "Cache-Control": "no-store" if link["has_password"] else "private, max-age=300",
        "X-Content-Type-Options": "nosniff",
    }
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    else:
        headers["Content-Disposition"] = f'inline; filename="{filename}"'

    return Response(content=img_bytes, media_type=mime_type, headers=headers)
