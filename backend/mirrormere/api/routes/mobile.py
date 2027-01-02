"""Mobile & Native Android Companion API routes (capabilities, hash dedup, streaming upload)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import shutil
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Query, Request
from pydantic import BaseModel, Field

from mirrormere import __version__
from mirrormere.api.routes import analytics as analytics_routes
from mirrormere.db.connection import Database
from mirrormere.db.queries import jobs as jobs_q

router = APIRouter(prefix="/api/mobile", tags=["mobile"])

MAX_UPLOAD_BYTES = 500 * 1024 * 1024  # 500 MB per single-shot upload
MAX_CHUNKED_UPLOAD_BYTES = 16 * 1024 * 1024 * 1024  # 16 GiB resumable chunked upload (4K60 videos)
MAX_SINGLE_CHUNK_BYTES = 64 * 1024 * 1024  # 64 MiB max per PATCH chunk
DEFAULT_CHUNK_SIZE = 8 * 1024 * 1024  # 8 MiB recommended chunk size
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_SESSION_LOCKS = [threading.Lock() for _ in range(64)]
ALLOWED_EXTENSIONS = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".heic",
        ".heif",
        ".avif",
        ".dng",
        ".arw",
        ".cr2",
        ".cr3",
        ".nef",
        ".raf",
        ".orf",
        ".rw2",
        ".mp4",
        ".mov",
        ".m4v",
        ".webm",
        ".mkv",
    }
)


def _normalize_sha256(raw: str | None) -> str:
    cleaned = (raw or "").strip().lower()
    if cleaned and _SHA256_HEX_RE.fullmatch(cleaned):
        return cleaned
    return ""


def _session_lock(session_id: str) -> threading.Lock:
    return _SESSION_LOCKS[hash(session_id) % len(_SESSION_LOCKS)]


def _sanitize_filename(raw_name: str) -> str:
    base = Path(raw_name.replace("\\", "/")).name.strip()
    base = re.sub(r"[^A-Za-z0-9._ -]+", "_", base).strip(" .")
    if not base:
        base = f"upload_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}.jpg"
    ext = Path(base).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f"Unsupported file extension: {ext or '(none)'}")
    return base


def _resolve_upload_library(db: Database) -> tuple[int, Path, str]:
    """Return (library_id, target_dir, rel_prefix) preferring an Inbox library."""
    with db.read_conn() as conn:
        row = conn.execute(
            """
            SELECT id, name, root_path, role, is_inbox
            FROM libraries
            ORDER BY CASE WHEN is_inbox = 1 OR role = 'inbox' THEN 0 ELSE 1 END, id ASC
            LIMIT 1
            """
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=400, detail="No photo library configured on server.")
    lib_id = int(row["id"])
    root = Path(str(row["root_path"])).expanduser().resolve()
    is_inbox = bool(row["is_inbox"]) or str(row["role"]) == "inbox"
    if is_inbox:
        return lib_id, root, ""
    target = root / "Mobile Uploads"
    return lib_id, target, "Mobile Uploads/"


def _find_duplicate_by_sha256(db: Database, sha256_lower: str) -> tuple[int, str] | None:
    """Index-backed SHA-256 lookup (`idx_assets_sha256`) without LOWER() full table scan."""
    if not sha256_lower:
        return None
    with db.read_conn() as conn:
        dup = conn.execute(
            "SELECT id, rel_path FROM assets WHERE sha256 = ? LIMIT 1",
            (sha256_lower,),
        ).fetchone()
    if dup is None:
        return None
    return int(dup["id"]), str(dup["rel_path"])


def _enqueue_upload_scan(db: Database, lib_id: int, trigger_source: str = "watcher_reconcile") -> None:
    with db.write_tx() as conn:
        jobs_q.enqueue_job(
            conn,
            lane="ingest_fast",
            job_type="scan_dir",
            priority=5,
            dedupe_key=f"scan_dir:{lib_id}",
            payload={"library_id": lib_id, "trigger_source": trigger_source},
        )


def _finalize_uploaded_file(
    tmp_path: Path,
    target_dir: Path,
    safe_name: str,
    raw_captured: str | None,
) -> Path:
    """Atomically place uploaded file at a collision-free path and preserve capture mtime."""
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / safe_name
    stem = dest.stem
    suffix = dest.suffix
    counter = 1
    while dest.exists():
        dest = target_dir / f"{stem}_{counter}{suffix}"
        counter += 1

    try:
        tmp_path.replace(dest)
    except OSError:
        shutil.move(str(tmp_path), str(dest))

    if raw_captured:
        try:
            dt = datetime.fromisoformat(raw_captured.replace("Z", "+00:00"))
            ts = dt.timestamp()
            os.utime(dest, (ts, ts))
        except Exception:
            pass
    return dest


def _get_sessions_meta_dir(request: Request, fallback_target_dir: Path | None = None) -> Path:
    cfg = getattr(request.app.state, "config", None)
    if cfg is not None and getattr(cfg, "cache_dir", None) is not None:
        meta_dir = Path(cfg.cache_dir) / "mobile_uploads"
        meta_dir.mkdir(parents=True, exist_ok=True)
        return meta_dir
    if fallback_target_dir is not None:
        meta_dir = fallback_target_dir / ".mirrormere_uploads"
        meta_dir.mkdir(parents=True, exist_ok=True)
        return meta_dir
    raise HTTPException(status_code=500, detail="Upload session storage is not configured.")


def _validate_session_id(session_id: str) -> str:
    cleaned = session_id.strip()
    if not _SESSION_ID_RE.fullmatch(cleaned):
        raise HTTPException(status_code=400, detail="Invalid upload session_id.")
    return cleaned


def _session_meta_path(meta_dir: Path, session_id: str) -> Path:
    return meta_dir / f"{session_id}.json"


def _write_session_meta_atomic(meta_path: Path, data: dict[str, Any]) -> None:
    tmp = meta_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    tmp.replace(meta_path)


def _load_session_meta(meta_dir: Path, session_id: str) -> dict[str, Any]:
    meta_path = _session_meta_path(meta_dir, session_id)
    if not meta_path.is_file():
        raise HTTPException(status_code=404, detail=f"Upload session {session_id!r} not found.")
    try:
        parsed = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("Invalid session metadata")
        return parsed
    except Exception as exc:
        raise HTTPException(status_code=500, detail="Corrupt upload session metadata.") from exc


def _hash_file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            buf = fh.read(1024 * 1024)
            if not buf:
                break
            hasher.update(buf)
    return hasher.hexdigest()


class CheckHashesRequest(BaseModel):
    sha256s: list[str] = Field(..., min_length=1, max_length=500)


class ChunkedUploadInitRequest(BaseModel):
    filename: str = Field(..., min_length=1, max_length=260)
    total_bytes: int = Field(..., gt=0, le=MAX_CHUNKED_UPLOAD_BYTES)
    sha256: str | None = None
    captured_at: str | None = None
    chunk_size: int | None = Field(default=None, ge=1024, le=MAX_SINGLE_CHUNK_BYTES)


class ChunkedUploadCompleteRequest(BaseModel):
    sha256: str | None = None
    captured_at: str | None = None


@router.get("/capabilities")
def mobile_capabilities_endpoint(request: Request) -> dict[str, Any]:
    """Handshake endpoint for native Android / PWA mobile companions."""
    db: Database = request.app.state.db
    read_only = bool(getattr(request.app.state, "read_only_mode", False))
    inbox_name: str | None = None
    inbox_id: int | None = None
    with db.read_conn() as conn:
        row = conn.execute(
            """
            SELECT id, name FROM libraries
            ORDER BY CASE WHEN is_inbox = 1 OR role = 'inbox' THEN 0 ELSE 1 END, id ASC
            LIMIT 1
            """
        ).fetchone()
        if row is not None:
            inbox_id = int(row["id"])
            inbox_name = str(row["name"])

    analytics_routes.record_request_event(
        request,
        surface="mobile",
        event_type="page_view",
        path="mobile:/api/mobile/sync",
        client_kind_override="android",
        dedup_window_sec=300,
    )
    return {
        "app": "Mirrormere",
        "version": __version__,
        "read_only": read_only,
        "upload_supported": not read_only and inbox_id is not None,
        "max_upload_bytes": MAX_UPLOAD_BYTES,
        "max_chunked_upload_bytes": MAX_CHUNKED_UPLOAD_BYTES,
        "chunk_size": DEFAULT_CHUNK_SIZE,
        "target_library_id": inbox_id,
        "target_library_name": inbox_name,
        "endpoints": {
            "check_hashes": "/api/mobile/check-hashes",
            "upload": "/api/mobile/upload",
            "uploads_init": "/api/mobile/uploads/init",
            "events": "/api/events",
        },
    }


@router.post("/check-hashes")
def mobile_check_hashes_endpoint(
    payload: CheckHashesRequest,
    request: Request,
) -> dict[str, Any]:
    """Fast index-backed SHA-256 deduplication check for background camera-roll backup."""
    db: Database = request.app.state.db
    cleaned = [h for raw in payload.sha256s if (h := _normalize_sha256(raw))]
    if not cleaned:
        return {"existing": [], "missing": []}

    unique_cleaned = list(dict.fromkeys(cleaned))
    placeholders = ",".join("?" for _ in unique_cleaned)
    with db.read_conn() as conn:
        rows = conn.execute(
            f"SELECT DISTINCT sha256 AS h FROM assets WHERE sha256 IN ({placeholders})",
            tuple(unique_cleaned),
        ).fetchall()
    existing_set = {str(r["h"]) for r in rows}
    return {
        "existing": [h for h in cleaned if h in existing_set],
        "missing": [h for h in cleaned if h not in existing_set],
    }


@router.post("/upload")
async def mobile_upload_endpoint(
    request: Request,
    filename: str | None = Query(None),
    captured_at: str | None = Query(None),
    sha256: str | None = Query(None),
) -> dict[str, Any]:
    """Stream a mobile photo/video straight into the Inbox library with SHA-256 dedup.

    Send raw binary body (`Content-Type: application/octet-stream` or image/*) with
    `X-Mirrormere-Filename` header (or `?filename=`).
    """
    db: Database = request.app.state.db
    raw_name = filename or request.headers.get("x-mirrormere-filename") or ""
    raw_captured = captured_at or request.headers.get("x-mirrormere-captured-at")
    expected_sha = _normalize_sha256(sha256 or request.headers.get("x-mirrormere-sha256"))

    try:
        safe_name = _sanitize_filename(raw_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Fast index-backed pre-check off the asyncio loop
    if expected_sha:
        dup = await asyncio.to_thread(_find_duplicate_by_sha256, db, expected_sha)
        if dup is not None:
            return {
                "status": "duplicate",
                "asset_id": dup[0],
                "rel_path": dup[1],
                "sha256": expected_sha,
            }

    lib_id, target_dir, rel_prefix = await asyncio.to_thread(_resolve_upload_library, db)
    await asyncio.to_thread(target_dir.mkdir, parents=True, exist_ok=True)

    # Stream body to a temporary file inside target_dir while hashing off the asyncio loop
    tmp_path = target_dir / f".upload_{os.urandom(8).hex()}.tmp"
    hasher = hashlib.sha256()
    total_bytes = 0
    fd = await asyncio.to_thread(
        os.open,
        tmp_path,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_CLOEXEC", 0),
        0o600,
    )

    def _write_chunk(data: bytes) -> None:
        hasher.update(data)
        view = memoryview(data)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])

    try:
        try:
            async for chunk in request.stream():
                if not chunk:
                    continue
                total_bytes += len(chunk)
                if total_bytes > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="Uploaded file exceeds 500 MB limit.")
                await asyncio.to_thread(_write_chunk, chunk)
        finally:
            await asyncio.to_thread(os.close, fd)

        if total_bytes == 0:
            raise HTTPException(status_code=400, detail="Empty upload body.")

        actual_sha = hasher.hexdigest()
        if expected_sha and actual_sha != expected_sha:
            raise HTTPException(status_code=400, detail="SHA-256 checksum mismatch.")

        # Post-hash index-backed dedup check off the asyncio loop
        dup = await asyncio.to_thread(_find_duplicate_by_sha256, db, actual_sha)
        if dup is not None:
            await asyncio.to_thread(tmp_path.unlink, missing_ok=True)
            return {
                "status": "duplicate",
                "asset_id": dup[0],
                "rel_path": dup[1],
                "sha256": actual_sha,
            }

        dest = await asyncio.to_thread(
            _finalize_uploaded_file, tmp_path, target_dir, safe_name, raw_captured
        )
    except HTTPException:
        await asyncio.to_thread(tmp_path.unlink, missing_ok=True)
        raise
    except Exception as exc:
        await asyncio.to_thread(tmp_path.unlink, missing_ok=True)
        raise HTTPException(status_code=500, detail=f"Upload failed: {exc}") from exc

    # Enqueue immediate scan of the Inbox library off the asyncio loop
    await asyncio.to_thread(_enqueue_upload_scan, db, lib_id, "watcher_reconcile")

    rel_path = f"{rel_prefix}{dest.name}"
    return {
        "status": "uploaded",
        "library_id": lib_id,
        "filename": dest.name,
        "rel_path": rel_path,
        "byte_size": total_bytes,
        "sha256": actual_sha,
    }


@router.post("/uploads/init")
async def mobile_chunked_upload_init_endpoint(
    payload: ChunkedUploadInitRequest,
    request: Request,
) -> dict[str, Any]:
    """Initialize a resumable chunked upload session supporting multi-GB 4K60 phone videos."""
    db: Database = request.app.state.db
    try:
        safe_name = _sanitize_filename(payload.filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    expected_sha = _normalize_sha256(payload.sha256)
    if payload.sha256 and not expected_sha:
        raise HTTPException(status_code=400, detail="Invalid sha256 hex digest (expected 64 hex chars).")

    if expected_sha:
        dup = await asyncio.to_thread(_find_duplicate_by_sha256, db, expected_sha)
        if dup is not None:
            return {
                "status": "duplicate",
                "asset_id": dup[0],
                "rel_path": dup[1],
                "sha256": expected_sha,
            }

    lib_id, target_dir, rel_prefix = await asyncio.to_thread(_resolve_upload_library, db)
    chunk_size = int(payload.chunk_size or DEFAULT_CHUNK_SIZE)
    session_id = secrets.token_urlsafe(24)

    def _create_session() -> dict[str, Any]:
        target_dir.mkdir(parents=True, exist_ok=True)
        staging_dir = target_dir / ".mirrormere_uploads"
        staging_dir.mkdir(parents=True, exist_ok=True)
        part_path = staging_dir / f"{session_id}.part"
        part_path.write_bytes(b"")

        meta_dir = _get_sessions_meta_dir(request, fallback_target_dir=target_dir)
        meta = {
            "session_id": session_id,
            "library_id": lib_id,
            "target_dir": str(target_dir),
            "rel_prefix": rel_prefix,
            "part_path": str(part_path),
            "filename": safe_name,
            "total_bytes": int(payload.total_bytes),
            "received_bytes": 0,
            "chunk_size": chunk_size,
            "expected_sha256": expected_sha,
            "captured_at": payload.captured_at,
            "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        _write_session_meta_atomic(_session_meta_path(meta_dir, session_id), meta)
        return meta

    meta = await asyncio.to_thread(_create_session)
    return {
        "status": "initialized",
        "session_id": meta["session_id"],
        "library_id": lib_id,
        "filename": meta["filename"],
        "total_bytes": meta["total_bytes"],
        "received_bytes": 0,
        "chunk_size": chunk_size,
        "upload_url": f"/api/mobile/uploads/{session_id}",
        "complete_url": f"/api/mobile/uploads/{session_id}/complete",
    }


@router.get("/uploads/{session_id}")
async def mobile_chunked_upload_status_endpoint(
    session_id: str,
    request: Request,
) -> dict[str, Any]:
    """Query current received byte offset of a resumable chunked upload session."""
    clean_sid = _validate_session_id(session_id)

    def _read_status() -> dict[str, Any]:
        meta_dir = _get_sessions_meta_dir(request)
        with _session_lock(clean_sid):
            meta = _load_session_meta(meta_dir, clean_sid)
        received = int(meta["received_bytes"])
        total = int(meta["total_bytes"])
        return {
            "status": "uploading",
            "session_id": clean_sid,
            "filename": str(meta["filename"]),
            "received_bytes": received,
            "total_bytes": total,
            "remaining_bytes": max(0, total - received),
            "complete": received == total,
        }

    return await asyncio.to_thread(_read_status)


@router.patch("/uploads/{session_id}")
async def mobile_chunked_upload_patch_endpoint(
    session_id: str,
    request: Request,
    offset: int | None = Query(None, ge=0),
) -> dict[str, Any]:
    """Append a binary chunk to an active resumable upload session (offloaded off asyncio loop)."""
    clean_sid = _validate_session_id(session_id)

    raw_offset_hdr = request.headers.get("x-upload-offset") or request.headers.get("upload-offset")
    req_offset = offset
    if req_offset is None and raw_offset_hdr is not None and raw_offset_hdr.strip():
        try:
            req_offset = int(raw_offset_hdr.strip())
            if req_offset < 0:
                raise ValueError
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid upload offset header.") from exc

    # Read chunk stream with hard per-chunk cap so a single PATCH cannot exhaust RAM
    chunk_parts: list[bytes] = []
    chunk_len = 0
    async for part in request.stream():
        if not part:
            continue
        chunk_len += len(part)
        if chunk_len > MAX_SINGLE_CHUNK_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Single chunk exceeds {MAX_SINGLE_CHUNK_BYTES} byte limit.",
            )
        chunk_parts.append(part)
    if chunk_len == 0:
        raise HTTPException(status_code=400, detail="Empty upload chunk.")
    chunk_bytes = b"".join(chunk_parts)

    def _append_chunk() -> dict[str, Any]:
        meta_dir = _get_sessions_meta_dir(request)
        with _session_lock(clean_sid):
            meta = _load_session_meta(meta_dir, clean_sid)
            received = int(meta["received_bytes"])
            total = int(meta["total_bytes"])
            part_path = Path(str(meta["part_path"]))
            if not part_path.is_file():
                raise HTTPException(status_code=404, detail="Upload staging file missing.")

            effective_offset = received if req_offset is None else req_offset
            if effective_offset != received:
                raise HTTPException(
                    status_code=409,
                    detail=f"Offset mismatch: expected {received}, got {effective_offset}.",
                    headers={"X-Upload-Offset": str(received)},
                )
            if received + len(chunk_bytes) > total:
                raise HTTPException(
                    status_code=413,
                    detail=f"Chunk overflows declared total_bytes ({total}).",
                )

            fd = os.open(part_path, os.O_WRONLY | getattr(os, "O_CLOEXEC", 0))
            try:
                view = memoryview(chunk_bytes)
                written = 0
                while written < len(view):
                    written += os.pwrite(fd, view[written:], effective_offset + written)
            finally:
                os.close(fd)

            new_received = received + len(chunk_bytes)
            meta["received_bytes"] = new_received
            _write_session_meta_atomic(_session_meta_path(meta_dir, clean_sid), meta)
            return {
                "status": "uploading",
                "session_id": clean_sid,
                "received_bytes": new_received,
                "total_bytes": total,
                "remaining_bytes": max(0, total - new_received),
                "complete": new_received == total,
            }

    return await asyncio.to_thread(_append_chunk)


@router.post("/uploads/{session_id}/complete")
async def mobile_chunked_upload_complete_endpoint(
    session_id: str,
    request: Request,
    payload: Annotated[ChunkedUploadCompleteRequest | None, Body()] = None,
) -> dict[str, Any]:
    """Verify full byte length & SHA-256, deduplicate, atomically commit file, and enqueue scan."""
    db: Database = request.app.state.db
    clean_sid = _validate_session_id(session_id)

    override_sha_raw = (
        (payload.sha256 if payload is not None else None)
        or request.headers.get("x-mirrormere-sha256")
    )
    override_sha = _normalize_sha256(override_sha_raw)
    if override_sha_raw and not override_sha:
        raise HTTPException(status_code=400, detail="Invalid sha256 hex digest (expected 64 hex chars).")
    override_captured = (
        (payload.captured_at if payload is not None else None)
        or request.headers.get("x-mirrormere-captured-at")
    )

    def _complete() -> dict[str, Any]:
        meta_dir = _get_sessions_meta_dir(request)
        meta_path = _session_meta_path(meta_dir, clean_sid)
        with _session_lock(clean_sid):
            meta = _load_session_meta(meta_dir, clean_sid)
            received = int(meta["received_bytes"])
            total = int(meta["total_bytes"])
            part_path = Path(str(meta["part_path"]))
            if received != total:
                raise HTTPException(
                    status_code=400,
                    detail=f"Upload incomplete: received {received} of {total} bytes.",
                )
            if not part_path.is_file() or part_path.stat().st_size != total:
                raise HTTPException(
                    status_code=400,
                    detail="Staged file size does not match declared total_bytes.",
                )

            actual_sha = _hash_file_sha256(part_path)
            expected_sha = override_sha or str(meta.get("expected_sha256") or "")
            if expected_sha and actual_sha != expected_sha:
                part_path.unlink(missing_ok=True)
                meta_path.unlink(missing_ok=True)
                raise HTTPException(status_code=400, detail="SHA-256 checksum mismatch.")

            dup = _find_duplicate_by_sha256(db, actual_sha)
            if dup is not None:
                part_path.unlink(missing_ok=True)
                meta_path.unlink(missing_ok=True)
                return {
                    "status": "duplicate",
                    "session_id": clean_sid,
                    "asset_id": dup[0],
                    "rel_path": dup[1],
                    "sha256": actual_sha,
                }

            target_dir = Path(str(meta["target_dir"]))
            safe_name = str(meta["filename"])
            raw_captured = override_captured or meta.get("captured_at")
            dest = _finalize_uploaded_file(part_path, target_dir, safe_name, raw_captured)
            meta_path.unlink(missing_ok=True)

            lib_id = int(meta["library_id"])
            _enqueue_upload_scan(db, lib_id, "watcher_reconcile")
            rel_prefix = str(meta.get("rel_prefix") or "")
            return {
                "status": "uploaded",
                "session_id": clean_sid,
                "library_id": lib_id,
                "filename": dest.name,
                "rel_path": f"{rel_prefix}{dest.name}",
                "byte_size": total,
                "sha256": actual_sha,
            }

    res = await asyncio.to_thread(_complete)
    if isinstance(res, dict) and res.get("status") == "uploaded":
        analytics_routes.record_request_event(
            request,
            surface="mobile",
            event_type="mobile_upload",
            path="mobile:/api/mobile/upload",
            client_kind_override="android",
            meta={"byte_size": res.get("byte_size")},
        )
    return res


@router.delete("/uploads/{session_id}")
async def mobile_chunked_upload_abort_endpoint(
    session_id: str,
    request: Request,
) -> dict[str, Any]:
    """Cancel an in-progress chunked upload and clean up its staged `.part` file."""
    clean_sid = _validate_session_id(session_id)

    def _abort() -> dict[str, Any]:
        meta_dir = _get_sessions_meta_dir(request)
        meta_path = _session_meta_path(meta_dir, clean_sid)
        with _session_lock(clean_sid):
            meta = _load_session_meta(meta_dir, clean_sid)
            Path(str(meta["part_path"])).unlink(missing_ok=True)
            meta_path.unlink(missing_ok=True)
        return {"status": "aborted", "session_id": clean_sid}

    return await asyncio.to_thread(_abort)
