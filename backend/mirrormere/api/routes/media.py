"""Immutable WebP proxy serving and strictly O_RDONLY HTTP Range original media streaming."""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import os
import re
import sqlite3
import stat
import weakref
from collections.abc import Iterator
from datetime import UTC
from email.utils import formatdate, parsedate_to_datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database, is_sqlite_lock_error
from mirrormere.db.queries import masks as masks_q
from mirrormere.db.queries import video_intel as video_intel_q
from mirrormere.models import MaskType

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/media", tags=["media"])
api_router = APIRouter(tags=["media"])

_SAFE_DOWNLOAD_STEM_RE = re.compile(r"[^A-Za-z0-9._ -]+")
_FORMAT_EXT = {
    "jpeg": "jpg",
    "jpg": "jpg",
    "png": "png",
    "webp": "webp",
    "tiff": "tif",
    "tif": "tif",
}

VALID_PROXY_TIERS = frozenset({"micro_320", "grid_640", "grid_1280", "loupe_2560", "vlm_1024"})
MAX_CONCURRENT_PROXY_GENERATIONS = 4
MAX_CONCURRENT_VIDEO_PROXY_GENERATIONS = 2
PROXY_CACHE_CONTROL = "private, max-age=86400"
PROXY_VERSIONED_CACHE_CONTROL = "private, max-age=31536000, immutable"
STREAM_CHUNK_BYTES = 65_536

_LOOP_PROXY_SEMAPHORES: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, asyncio.Semaphore
] = weakref.WeakKeyDictionary()
_LOOP_VIDEO_PROXY_SEMAPHORES: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, asyncio.Semaphore
] = weakref.WeakKeyDictionary()
_LOOP_VIDEO_PROXY_LOCKS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[int, str], asyncio.Lock]
] = weakref.WeakKeyDictionary()


def _get_proxy_gen_semaphore(request: Request) -> asyncio.Semaphore:
    """Return the per-event-loop asyncio.Semaphore(4) guarding on-demand proxy generation."""
    explicit = getattr(request.app.state, "proxy_gen_semaphore", None)
    if isinstance(explicit, asyncio.Semaphore):
        return explicit
    loop = asyncio.get_running_loop()
    sem = _LOOP_PROXY_SEMAPHORES.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(MAX_CONCURRENT_PROXY_GENERATIONS)
        _LOOP_PROXY_SEMAPHORES[loop] = sem
    return sem


def _get_video_proxy_gen_semaphore(request: Request) -> asyncio.Semaphore:
    """Return the per-event-loop asyncio.Semaphore(2) guarding on-demand ffmpeg video transcodes."""
    explicit = getattr(request.app.state, "video_proxy_gen_semaphore", None)
    if isinstance(explicit, asyncio.Semaphore):
        return explicit
    loop = asyncio.get_running_loop()
    sem = _LOOP_VIDEO_PROXY_SEMAPHORES.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(MAX_CONCURRENT_VIDEO_PROXY_GENERATIONS)
        _LOOP_VIDEO_PROXY_SEMAPHORES[loop] = sem
    return sem


def _get_video_proxy_asset_lock(asset_id: int, fmt: str = "mp4") -> asyncio.Lock:
    """Return a per-(event-loop, asset_id, fmt) singleflight lock to deduplicate concurrent Range probes."""
    loop = asyncio.get_running_loop()
    locks = _LOOP_VIDEO_PROXY_LOCKS.get(loop)
    if locks is None:
        locks = {}
        _LOOP_VIDEO_PROXY_LOCKS[loop] = locks
    key = (int(asset_id), fmt)
    lock = locks.get(key)
    if lock is None:
        if len(locks) > 512:
            # Prune unlocked entries so long-lived servers stay bounded in memory
            for k in [k for k, lk in list(locks.items()) if not lk.locked()]:
                locks.pop(k, None)
        lock = asyncio.Lock()
        locks[key] = lock
    return lock


def _proxy_cache_control(request: Request) -> str:
    """Emit strictly private Cache-Control; mark immutable only when URL carries a ?v= version query."""
    version = request.query_params.get("v")
    if version is not None and version.strip() != "":
        return PROXY_VERSIONED_CACHE_CONTROL
    return PROXY_CACHE_CONTROL

_FORMAT_MIME = {
    "webp": "image/webp",
    "jpeg": "image/jpeg",
    "jpg": "image/jpeg",
    "avif": "image/avif",
    "png": "image/png",
    "tiff": "image/tiff",
    "tif": "image/tiff",
}


def _resolve_safe_path(root_dir: Path, rel_path: str) -> Path:
    """Resolve rel_path strictly inside root_dir; raise 403 on traversal or escaping symlink."""
    if not rel_path or "\x00" in rel_path:
        raise HTTPException(status_code=403, detail="Invalid media path")
    rel = Path(rel_path)
    if rel.is_absolute() or ".." in rel.parts:
        raise HTTPException(status_code=403, detail="Path traversal denied")
    resolved_root = root_dir.expanduser().resolve()
    candidate = (resolved_root / rel).resolve()
    if not candidate.is_relative_to(resolved_root):
        raise HTTPException(status_code=403, detail="Path traversal denied")
    return candidate


def _parse_single_range(range_header: str, file_size: int) -> tuple[int, int] | None:
    """Parse an HTTP Range header ('bytes=start-end', 'bytes=start-', 'bytes=-suffix')."""
    value = range_header.strip()
    if not value.lower().startswith("bytes="):
        return None
    spec = value[6:].strip()
    if not spec or "," in spec or "-" not in spec:
        return None
    if file_size <= 0:
        return None

    start_str, end_str = spec.split("-", 1)
    start_str = start_str.strip()
    end_str = end_str.strip()

    try:
        if start_str == "":
            # Suffix range: bytes=-N
            suffix = int(end_str)
            if suffix <= 0:
                return None
            start = max(0, file_size - suffix)
            end = file_size - 1
        else:
            start = int(start_str)
            end = file_size - 1 if end_str == "" else int(end_str)
    except ValueError:
        return None

    if start < 0 or start >= file_size or end < start:
        return None

    return start, min(end, file_size - 1)


def _build_etag(st: os.stat_result) -> str:
    """Return a strong RFC 9110 ETag derived from inode, size, and nanosecond mtime."""
    return f'"{st.st_ino:x}-{st.st_size:x}-{st.st_mtime_ns:x}"'


def _format_last_modified(mtime: float) -> str:
    """Return an RFC 9110 HTTP-date for Last-Modified."""
    return formatdate(mtime, usegmt=True)


def _if_range_matches(if_range_header: str, *, etag: str, mtime: float) -> bool:
    """Evaluate RFC 9110 §13.1.5 If-Range precondition using strong ETag or exact HTTP-date."""
    raw = if_range_header.strip()
    if not raw:
        return True
    if raw.startswith("W/") or raw.startswith("w/"):
        # RFC 9110 forbids weak entity-tags in If-Range
        return False
    if raw.startswith('"'):
        return raw == etag
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return False
    if dt is None:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(mtime) == int(dt.timestamp())


def _if_none_match_matches(header_val: str, etag: str) -> bool:
    """Return True if If-None-Match matches the current entity tag."""
    raw = header_val.strip()
    if not raw:
        return False
    if raw == "*":
        return True
    for part in raw.split(","):
        candidate = part.strip()
        if candidate == etag:
            return True
        if candidate.startswith(("W/", "w/")) and candidate[2:].strip() == etag:
            return True
    return False


def _iter_file_range(target_path: Path, start: int, length: int) -> Iterator[bytes]:
    """Open O_RDONLY fd lazily inside the generator and stream `length` bytes with guaranteed cleanup."""
    if length <= 0:
        return
    open_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(target_path, open_flags)
    try:
        offset = start
        remaining = length
        while remaining > 0:
            to_read = min(STREAM_CHUNK_BYTES, remaining)
            chunk = os.pread(fd, to_read, offset)
            if not chunk:
                break
            offset += len(chunk)
            remaining -= len(chunk)
            yield chunk
    finally:
        os.close(fd)


def _lookup_proxy_row(
    db: Database, asset_id: int, tier: str
) -> tuple[bool, tuple[str, str] | None]:
    with db.read_conn() as conn:
        asset_row = conn.execute(
            "SELECT id, is_raw, width, height, edit_proxy_rev FROM assets WHERE id = ?",
            (asset_id,),
        ).fetchone()
        if asset_row is None:
            return False, None
        proxy_row = conn.execute(
            "SELECT rel_path, format, width, height FROM asset_proxies WHERE asset_id = ? AND tier = ?",
            (asset_id, tier),
        ).fetchone()
    if proxy_row is None:
        return True, None
    # Self-heal legacy sideways unedited RAW proxies on demand
    if (
        bool(asset_row["is_raw"])
        and int(asset_row["edit_proxy_rev"] or 0) == 0
        and asset_row["width"]
        and asset_row["height"]
        and proxy_row["width"]
        and proxy_row["height"]
        and (
            (int(asset_row["width"]) < int(asset_row["height"]) and int(proxy_row["width"]) > int(proxy_row["height"]))
            or (int(asset_row["width"]) > int(asset_row["height"]) and int(proxy_row["width"]) < int(proxy_row["height"]))
        )
    ):
        return True, None
    return True, (str(proxy_row["rel_path"]), str(proxy_row["format"]))


@router.get("/proxy/{asset_id}/{tier}")
async def get_media_proxy(
    request: Request,
    asset_id: int,
    tier: str,
    base: bool = Query(default=False),
) -> FileResponse:
    """Serve cached WebP proxy with private Cache-Control, building on-demand behind Semaphore(4).

    When `base=true`, always returns the strictly unedited, uncropped original proxy (cached
    under `proxies/base/` when the asset has baked edits) so WebGL2 Darkroom and Interactive
    Crop never double-apply saved crops or tone adjustments.
    """
    if tier not in VALID_PROXY_TIERS:
        raise HTTPException(status_code=400, detail=f"Invalid proxy tier: {tier!r}")

    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config

    if base:
        try:
            from mirrormere.worker.handlers.proxies import ensure_base_proxy
        except ImportError as exc:
            raise HTTPException(
                status_code=503,
                detail="Proxy generator is not available yet",
            ) from exc

        try:
            async with _get_proxy_gen_semaphore(request):
                generated = await asyncio.to_thread(ensure_base_proxy, db, config, asset_id, tier)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=404 if "not found" in str(exc).lower() else 400, detail=str(exc)) from exc
        return FileResponse(
            path=generated,
            media_type="image/webp",
            headers={
                "Cache-Control": "private, max-age=3600",
                "X-Content-Type-Options": "nosniff",
            },
        )

    exists, proxy_info = await asyncio.to_thread(_lookup_proxy_row, db, asset_id, tier)
    if not exists:
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")

    proxy_path: Path | None = None
    media_type = "image/webp"

    if proxy_info is not None:
        rel_path_str, fmt_raw = proxy_info
        candidate = _resolve_safe_path(config.proxies_dir, rel_path_str)
        if candidate.is_file() and candidate.stat().st_size > 0:
            proxy_path = candidate
            media_type = _FORMAT_MIME.get(fmt_raw.lower(), "image/webp")

    if proxy_path is None:
        try:
            from mirrormere.worker.handlers.proxies import ensure_proxy
        except ImportError as exc:
            raise HTTPException(
                status_code=503,
                detail="Proxy generator is not available yet",
            ) from exc

        try:
            async with _get_proxy_gen_semaphore(request):
                generated = await asyncio.to_thread(ensure_proxy, db, config, asset_id, tier)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except sqlite3.OperationalError as exc:
            if is_sqlite_lock_error(exc):
                logger.warning(
                    "SQLite busy while generating %s proxy for asset %d: %s",
                    tier,
                    asset_id,
                    exc,
                )
                raise HTTPException(
                    status_code=503,
                    detail="Catalog temporarily busy generating proxy; please retry",
                    headers={"Retry-After": "1"},
                ) from exc
            logger.exception("SQLite error generating %s proxy for asset %d", tier, asset_id)
            raise HTTPException(status_code=500, detail="Catalog error generating proxy") from exc
        except Exception as exc:
            logger.exception("Failed to generate %s proxy for asset %d", tier, asset_id)
            raise HTTPException(
                status_code=502,
                detail=f"Failed to generate {tier} proxy",
            ) from exc

        resolved_proxies = config.proxies_dir.expanduser().resolve()
        candidate = Path(generated).expanduser().resolve()
        if (
            not candidate.is_relative_to(resolved_proxies)
            or not candidate.is_file()
            or candidate.stat().st_size <= 0
        ):
            raise HTTPException(status_code=404, detail="Generated proxy could not be located")
        proxy_path = candidate
        media_type = _FORMAT_MIME.get(proxy_path.suffix.lstrip(".").lower(), "image/webp")

    return FileResponse(
        path=proxy_path,
        media_type=media_type,
        headers={"Cache-Control": _proxy_cache_control(request)},
    )


@router.get("/face/{face_id}")
def get_media_face_crop(request: Request, face_id: int) -> FileResponse:
    """Serve cached 160x160 face crop WebP with private Cache-Control, building on-demand if absent."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config

    # Zero-SQLite, zero-write fast path: serve deterministic canonical crop directly from disk.
    if face_id > 0:
        canonical_rel = f"faces/{face_id % 256:02x}/{face_id}.webp"
        canonical_candidate = _resolve_safe_path(config.cache_dir, canonical_rel)
        if canonical_candidate.is_file() and canonical_candidate.stat().st_size > 0:
            return FileResponse(
                path=canonical_candidate,
                media_type="image/webp",
                headers={"Cache-Control": _proxy_cache_control(request)},
            )

    with db.read_conn() as conn:
        face_row = conn.execute(
            "SELECT id, face_crop_rel_path FROM face_detections WHERE id = ?",
            (face_id,),
        ).fetchone()
    if face_row is None:
        raise HTTPException(status_code=404, detail=f"Face {face_id} not found")

    crop_path: Path | None = None
    rel_crop = face_row["face_crop_rel_path"]
    if rel_crop:
        rel_str = str(rel_crop)
        # Support paths stored relative to CACHE_DIR (e.g. 'faces/01/1.webp') or face_crops_dir
        for base_dir in (config.cache_dir, config.face_crops_dir, config.cache_dir / "faces"):
            try:
                candidate = _resolve_safe_path(base_dir, rel_str)
            except HTTPException:
                continue
            if candidate.is_file() and candidate.stat().st_size > 0:
                crop_path = candidate
                break

    if crop_path is None:
        try:
            from mirrormere.worker.handlers.faces import ensure_face_crop
        except ImportError as exc:
            raise HTTPException(
                status_code=503,
                detail="Face crop generator is not available yet",
            ) from exc

        try:
            generated = ensure_face_crop(db, config, face_id, update_db=False)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            msg = str(exc)
            status_code = 404 if "not found" in msg.lower() else 400
            raise HTTPException(status_code=status_code, detail=msg) from exc
        except sqlite3.OperationalError as exc:
            if is_sqlite_lock_error(exc):
                logger.warning("SQLite busy while generating face crop %d: %s", face_id, exc)
                raise HTTPException(
                    status_code=503,
                    detail="Catalog temporarily busy generating face crop; please retry",
                    headers={"Retry-After": "1"},
                ) from exc
            logger.exception("SQLite error generating face crop %d", face_id)
            raise HTTPException(status_code=500, detail="Catalog error generating face crop") from exc

        resolved_cache = config.cache_dir.expanduser().resolve()
        candidate = Path(generated).expanduser().resolve()
        if (
            not candidate.is_relative_to(resolved_cache)
            or not candidate.is_file()
            or candidate.stat().st_size <= 0
        ):
            raise HTTPException(status_code=404, detail="Generated face crop could not be located")
        crop_path = candidate

    media_type = _FORMAT_MIME.get(crop_path.suffix.lstrip(".").lower(), "image/webp")
    return FileResponse(
        path=crop_path,
        media_type=media_type,
        headers={"Cache-Control": _proxy_cache_control(request)},
    )


@router.get("/variant/{variant_id}")
def get_media_variant(request: Request, variant_id: int) -> FileResponse:
    """Serve a non-destructive generative/rendered variant strictly from DATA_DIR/variants/."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config

    with db.read_conn() as conn:
        row = conn.execute(
            """
            SELECT id, rel_path, format
            FROM asset_variants
            WHERE id = ? AND status != 'deleted'
            """,
            (variant_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Variant {variant_id} not found")

    rel_str = str(row["rel_path"]).lstrip("/")
    if rel_str.startswith("variants/"):
        rel_str = rel_str[len("variants/") :]

    variant_path = _resolve_safe_path(config.variants_dir, rel_str)
    if not variant_path.is_file():
        raise HTTPException(status_code=404, detail="Variant file not found on disk")

    fmt = str(row["format"] or variant_path.suffix.lstrip(".")).lower()
    media_type = _FORMAT_MIME.get(fmt, "image/png")
    return FileResponse(
        path=variant_path,
        media_type=media_type,
        headers={"Cache-Control": _proxy_cache_control(request)},
    )


@api_router.get("/api/variants/{variant_id}/download")
def download_variant_endpoint(request: Request, variant_id: int) -> FileResponse:
    """Download a rendered or AI variant file as an attachment with a clean filename."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config

    with db.read_conn() as conn:
        row = conn.execute(
            """
            SELECT v.id, v.rel_path, v.format, v.variant_type, a.stem AS asset_stem
            FROM asset_variants v
            JOIN assets a ON a.id = v.asset_id
            WHERE v.id = ? AND v.status != 'deleted'
            """,
            (variant_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Variant {variant_id} not found")

    rel_str = str(row["rel_path"]).lstrip("/")
    if rel_str.startswith("variants/"):
        rel_str = rel_str[len("variants/") :]

    variant_path = _resolve_safe_path(config.variants_dir, rel_str)
    if not variant_path.is_file():
        raise HTTPException(status_code=404, detail="Variant file not found on disk")

    fmt = str(row["format"] or variant_path.suffix.lstrip(".")).lower()
    media_type = _FORMAT_MIME.get(fmt, "application/octet-stream")
    ext = _FORMAT_EXT.get(fmt, variant_path.suffix.lstrip(".").lower() or "jpg")

    raw_stem = str(row["asset_stem"] or f"variant_{variant_id}")
    safe_stem = _SAFE_DOWNLOAD_STEM_RE.sub("_", raw_stem.strip()).strip(" ._")[:120] or f"photo_{variant_id}"
    vtype = str(row["variant_type"] or "rendered_export")
    if vtype == "generative_cleanup":
        suffix = "_Mirrormere_Cleanup"
    elif vtype == "best_take_synthesis":
        suffix = "_Mirrormere_BestTake"
    else:
        suffix = "_Mirrormere"
    clean_name = f"{safe_stem}{suffix}.{ext}"

    return FileResponse(
        path=variant_path,
        media_type=media_type,
        filename=clean_name,
        headers={
            "Content-Disposition": f'attachment; filename="{clean_name}"',
            "Cache-Control": "private, no-cache",
        },
    )


def _strip_subdir_prefix(rel_path: str, subdir_name: str) -> str:
    prefix = f"{subdir_name}/"
    if rel_path.startswith(prefix):
        return rel_path[len(prefix) :]
    return rel_path


@router.get("/video-sprite/{asset_id}")
@router.get("/video_sprite/{asset_id}", include_in_schema=False)
def get_media_video_sprite(request: Request, asset_id: int) -> FileResponse:
    """Serve cached immutable WebP hover-scrub sprite strictly from CACHE_DIR/video_sprites/."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config

    with db.read_conn() as conn:
        rel_path = video_intel_q.get_video_sprite_rel_path(conn, asset_id)
    if not rel_path:
        raise HTTPException(status_code=404, detail=f"Video sprite for asset {asset_id} not found")

    rel_clean = _strip_subdir_prefix(rel_path, "video_sprites")
    sprite_path = _resolve_safe_path(config.cache_dir / "video_sprites", rel_clean)
    if not sprite_path.is_file():
        raise HTTPException(status_code=404, detail="Video sprite file not found on disk")

    media_type = _FORMAT_MIME.get(sprite_path.suffix.lstrip(".").lower(), "image/webp")
    return FileResponse(
        path=sprite_path,
        media_type=media_type,
        headers={"Cache-Control": _proxy_cache_control(request)},
    )


@router.get("/video-keyframe/{keyframe_id}")
@router.get("/video_keyframe/{keyframe_id}", include_in_schema=False)
def get_media_video_keyframe(request: Request, keyframe_id: int) -> FileResponse:
    """Serve cached private WebP keyframe thumbnail strictly from CACHE_DIR/video_keyframes/."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config

    with db.read_conn() as conn:
        rel_path = video_intel_q.get_video_keyframe_rel_path(conn, keyframe_id)
    if not rel_path:
        raise HTTPException(status_code=404, detail=f"Video keyframe {keyframe_id} not found")

    rel_clean = _strip_subdir_prefix(rel_path, "video_keyframes")
    keyframe_path = _resolve_safe_path(config.cache_dir / "video_keyframes", rel_clean)
    if not keyframe_path.is_file():
        raise HTTPException(status_code=404, detail="Video keyframe file not found on disk")

    media_type = _FORMAT_MIME.get(keyframe_path.suffix.lstrip(".").lower(), "image/webp")
    return FileResponse(
        path=keyframe_path,
        media_type=media_type,
        headers={"Cache-Control": _proxy_cache_control(request)},
    )


@router.get("/mask/{asset_id}/{mask_type}")
def get_media_mask(request: Request, asset_id: int, mask_type: MaskType) -> FileResponse:
    """Serve cached private 8-bit PNG alpha matte strictly from CACHE_DIR/masks/."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config

    with db.read_conn() as conn:
        rel_path = masks_q.get_asset_mask_rel_path(conn, asset_id, mask_type)
    if not rel_path:
        raise HTTPException(
            status_code=404,
            detail=f"Mask {mask_type!r} for asset {asset_id} not found",
        )

    rel_clean = _strip_subdir_prefix(rel_path, "masks")
    mask_path = _resolve_safe_path(config.cache_dir / "masks", rel_clean)
    if not mask_path.is_file():
        raise HTTPException(status_code=404, detail="Mask file not found on disk")

    media_type = _FORMAT_MIME.get(mask_path.suffix.lstrip(".").lower(), "image/png")
    return FileResponse(
        path=mask_path,
        media_type=media_type,
        headers={"Cache-Control": _proxy_cache_control(request)},
    )


def _serve_file_slice_with_range(
    request: Request,
    target_path: Path,
    *,
    mime_type: str,
    cache_control: str = "private, max-age=3600",
    base_offset: int = 0,
    slice_length: int | None = None,
    missing_detail: str = "Media file not found on disk",
) -> Response:
    """Serve (or HEAD) a file or byte slice strictly O_RDONLY with HTTP Range, ETag, Last-Modified, and If-Range."""
    open_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    try:
        stat_fd = os.open(target_path, open_flags)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=missing_detail) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="Media file is not readable") from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Failed to open media file: {exc}") from exc

    try:
        st = os.fstat(stat_fd)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Failed to stat media file: {exc}") from exc
    finally:
        # Close stat descriptor immediately before constructing any response (eliminates FD leak window)
        os.close(stat_fd)

    if not stat.S_ISREG(st.st_mode):
        raise HTTPException(status_code=404, detail="Media path is not a regular file")

    raw_size = int(st.st_size)
    if base_offset < 0 or base_offset > raw_size or (base_offset > 0 and base_offset >= raw_size):
        raise HTTPException(status_code=404, detail="Requested media slice offset is out of range")
    max_avail = raw_size - base_offset
    if slice_length is None:
        effective_size = max_avail
    else:
        if slice_length <= 0 or slice_length > max_avail:
            raise HTTPException(status_code=404, detail="Requested media slice length is invalid")
        effective_size = int(slice_length)

    base_etag = _build_etag(st)
    etag = (
        f'"{st.st_ino:x}-{st.st_size:x}-{st.st_mtime_ns:x}-o{base_offset:x}"'
        if base_offset > 0
        else base_etag
    )
    last_modified = _format_last_modified(st.st_mtime)
    base_headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": cache_control,
        "ETag": etag,
        "Last-Modified": last_modified,
    }
    is_head = request.method.upper() == "HEAD"

    range_header = request.headers.get("range")
    if_range_header = request.headers.get("if-range")
    honor_range = bool(range_header)
    if honor_range and if_range_header:
        honor_range = _if_range_matches(if_range_header, etag=etag, mtime=st.st_mtime)

    if honor_range and range_header:
        parsed_range = _parse_single_range(range_header, effective_size)
        if parsed_range is None:
            return Response(
                status_code=416,
                headers={
                    **base_headers,
                    "Content-Range": f"bytes */{effective_size}",
                },
            )
        start, end = parsed_range
        content_length = end - start + 1
        partial_headers = {
            **base_headers,
            "Content-Range": f"bytes {start}-{end}/{effective_size}",
            "Content-Length": str(content_length),
        }
        if is_head:
            return Response(
                content=b"",
                status_code=206,
                media_type=mime_type,
                headers=partial_headers,
            )
        return StreamingResponse(
            _iter_file_range(target_path, base_offset + start, content_length),
            status_code=206,
            media_type=mime_type,
            headers=partial_headers,
        )

    if not range_header:
        if_none_match = request.headers.get("if-none-match")
        if if_none_match and _if_none_match_matches(if_none_match, etag):
            return Response(status_code=304, headers=base_headers)

    full_headers = {
        **base_headers,
        "Content-Length": str(effective_size),
    }
    if is_head:
        return Response(
            content=b"",
            status_code=200,
            media_type=mime_type,
            headers=full_headers,
        )
    return StreamingResponse(
        _iter_file_range(target_path, base_offset, effective_size),
        status_code=200,
        media_type=mime_type,
        headers=full_headers,
    )


def _lookup_video_proxy_asset(
    db: Database, asset_id: int
) -> tuple[str | None, str | None, str | None] | None:
    with db.read_conn() as conn:
        row = conn.execute(
            "SELECT media_type, status, video_proxy_rel_path FROM assets WHERE id = ?",
            (asset_id,),
        ).fetchone()
    if row is None:
        return None
    return (
        str(row["media_type"] or ""),
        str(row["status"] or ""),
        str(row["video_proxy_rel_path"]) if row["video_proxy_rel_path"] else None,
    )


@router.api_route("/video-proxy/{asset_id}", methods=["GET", "HEAD"])
async def get_media_video_proxy(
    request: Request,
    asset_id: int,
    format: str = Query("mp4"),
) -> Response:
    """Serve cached video proxy (`mp4` H.264/AAC or `webm` VP9/Opus), transcoding on-demand when absent."""
    fmt = format.strip().lower()
    if fmt not in ("mp4", "webm"):
        raise HTTPException(status_code=400, detail=f"Unsupported video proxy format: {format!r}")

    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    proxies_root = config.cache_dir / "video_proxies"
    mime_type = "video/webm" if fmt == "webm" else "video/mp4"

    info = await asyncio.to_thread(_lookup_video_proxy_asset, db, asset_id)
    if info is None:
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")
    media_type, status, rel_path = info

    def _resolve_cached_proxy(db_rel: str | None) -> Path | None:
        if fmt == "webm":
            shard = f"{int(asset_id) % 256:02x}"
            cand = _resolve_safe_path(proxies_root, f"{shard}/{int(asset_id)}.webm")
            if cand.is_file() and cand.stat().st_size > 0:
                return cand
            return None
        if db_rel:
            rel_clean = _strip_subdir_prefix(db_rel, "video_proxies")
            cand = _resolve_safe_path(proxies_root, rel_clean)
            if cand.is_file() and cand.stat().st_size > 0:
                return cand
        return None

    proxy_path = _resolve_cached_proxy(rel_path)

    if proxy_path is None:
        if (
            getattr(request.app.state, "read_only_mode", False)
            or status != "active"
            or media_type not in ("video", "live_photo_motion")
        ):
            raise HTTPException(
                status_code=404,
                detail=f"Video proxy for asset {asset_id} not found",
            )

        asset_lock = _get_video_proxy_asset_lock(asset_id, fmt)
        async with asset_lock:
            # Re-check disk cache in case a sibling Range request already finished transcoding
            refreshed = await asyncio.to_thread(_lookup_video_proxy_asset, db, asset_id)
            proxy_path = _resolve_cached_proxy(refreshed[2] if refreshed is not None else None)

            if proxy_path is None:
                try:
                    from mirrormere.worker.handlers.video_intel import generate_video_proxy
                except ImportError as exc:
                    raise HTTPException(
                        status_code=404,
                        detail="Video proxy generator is not available",
                    ) from exc

                try:
                    async with _get_video_proxy_gen_semaphore(request):
                        result = await asyncio.to_thread(
                            generate_video_proxy, db, config, asset_id, fmt=fmt
                        )
                except FileNotFoundError as exc:
                    raise HTTPException(status_code=404, detail=str(exc)) from exc
                except ValueError as exc:
                    raise HTTPException(status_code=404, detail=str(exc)) from exc
                except Exception as exc:
                    logger.warning(
                        "On-demand %s video proxy transcode failed for asset %d: %s",
                        fmt,
                        asset_id,
                        exc,
                    )
                    raise HTTPException(
                        status_code=404,
                        detail=f"Video proxy unavailable for asset {asset_id}",
                    ) from exc

                gen_rel = result.get("video_proxy_rel_path") if isinstance(result, dict) else None
                if not gen_rel:
                    raise HTTPException(
                        status_code=404,
                        detail=f"Video proxy skipped for asset {asset_id}",
                    )
                rel_clean = _strip_subdir_prefix(str(gen_rel), "video_proxies")
                candidate = _resolve_safe_path(proxies_root, rel_clean)
                if not candidate.is_file() or candidate.stat().st_size <= 0:
                    raise HTTPException(
                        status_code=404,
                        detail="Generated video proxy file not found on disk",
                    )
                proxy_path = candidate

    return _serve_file_slice_with_range(
        request,
        proxy_path,
        mime_type=mime_type,
        cache_control=_proxy_cache_control(request),
        missing_detail="Video proxy file not found on disk",
    )


@router.api_route("/motion-video/{asset_id}", methods=["GET", "HEAD"])
def get_media_motion_video(request: Request, asset_id: int) -> Response:
    """Stream embedded Android Motion Photo MP4 starting at assets.motion_photo_offset strictly O_RDONLY."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        row = conn.execute(
            """
            SELECT a.rel_path, a.motion_photo_offset, l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id = ?
            """,
            (asset_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")

    raw_offset = row["motion_photo_offset"]
    if raw_offset is None or int(raw_offset) <= 0:
        raise HTTPException(
            status_code=404,
            detail=f"Asset {asset_id} does not have an embedded motion photo video",
        )
    motion_offset = int(raw_offset)
    target_path = _resolve_safe_path(Path(str(row["root_path"])), str(row["rel_path"]))
    return _serve_file_slice_with_range(
        request,
        target_path,
        mime_type="video/mp4",
        cache_control="private, max-age=3600",
        base_offset=motion_offset,
        missing_detail="Original motion photo file not found on disk",
    )


@router.api_route("/original/{asset_id}", methods=["GET", "HEAD"])
def get_media_original(request: Request, asset_id: int) -> Response:
    """Stream (or HEAD) an original asset file strictly O_RDONLY with anti-traversal, ETag, Last-Modified, and If-Range."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        row = conn.execute(
            """
            SELECT a.rel_path, a.mime_type, a.filename, l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id = ?
            """,
            (asset_id,),
        ).fetchone()

    if row is None:
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")

    target_path = _resolve_safe_path(Path(str(row["root_path"])), str(row["rel_path"]))
    mime_type = str(row["mime_type"] or "").strip()
    if not mime_type:
        guessed, _ = mimetypes.guess_type(str(row["filename"]))
        mime_type = guessed or "application/octet-stream"

    return _serve_file_slice_with_range(
        request,
        target_path,
        mime_type=mime_type,
        cache_control="private, max-age=3600",
        missing_detail="Original file not found on disk",
    )
