"""Mobile & Native Android Companion API routes (capabilities, hash dedup, streaming upload)."""

from __future__ import annotations

import hashlib
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from mirrormere import __version__
from mirrormere.db.connection import Database
from mirrormere.db.queries import jobs as jobs_q

router = APIRouter(prefix="/api/mobile", tags=["mobile"])

MAX_UPLOAD_BYTES = 500 * 1024 * 1024  # 500 MB per file (supports 4K phone videos + RAW)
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


class CheckHashesRequest(BaseModel):
    sha256s: list[str] = Field(..., min_length=1, max_length=500)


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

    return {
        "app": "Mirrormere",
        "version": __version__,
        "read_only": read_only,
        "upload_supported": not read_only and inbox_id is not None,
        "max_upload_bytes": MAX_UPLOAD_BYTES,
        "target_library_id": inbox_id,
        "target_library_name": inbox_name,
        "endpoints": {
            "check_hashes": "/api/mobile/check-hashes",
            "upload": "/api/mobile/upload",
            "events": "/api/events",
        },
    }


@router.post("/check-hashes")
def mobile_check_hashes_endpoint(
    payload: CheckHashesRequest,
    request: Request,
) -> dict[str, Any]:
    """Fast SHA-256 deduplication check for background Android camera-roll backup."""
    db: Database = request.app.state.db
    cleaned = [h.strip().lower() for h in payload.sha256s if h and len(h.strip()) == 64]
    if not cleaned:
        return {"existing": [], "missing": []}

    placeholders = ",".join("?" for _ in cleaned)
    with db.read_conn() as conn:
        rows = conn.execute(
            f"SELECT DISTINCT LOWER(sha256) AS h FROM assets WHERE LOWER(sha256) IN ({placeholders})",
            tuple(cleaned),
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
    expected_sha = (sha256 or request.headers.get("x-mirrormere-sha256") or "").strip().lower()

    try:
        safe_name = _sanitize_filename(raw_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Fast pre-check if client provided SHA-256
    if expected_sha and len(expected_sha) == 64:
        with db.read_conn() as conn:
            dup = conn.execute(
                "SELECT id, rel_path FROM assets WHERE LOWER(sha256) = ? LIMIT 1",
                (expected_sha,),
            ).fetchone()
        if dup is not None:
            return {
                "status": "duplicate",
                "asset_id": int(dup["id"]),
                "rel_path": str(dup["rel_path"]),
                "sha256": expected_sha,
            }

    lib_id, target_dir, rel_prefix = _resolve_upload_library(db)
    target_dir.mkdir(parents=True, exist_ok=True)

    # Stream body to a temporary file inside target_dir while hashing
    tmp_path = target_dir / f".upload_{os.urandom(8).hex()}.tmp"
    hasher = hashlib.sha256()
    total_bytes = 0
    try:
        with tmp_path.open("wb") as out:
            async for chunk in request.stream():
                if not chunk:
                    continue
                total_bytes += len(chunk)
                if total_bytes > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="Uploaded file exceeds 500 MB limit.")
                hasher.update(chunk)
                out.write(chunk)
        if total_bytes == 0:
            raise HTTPException(status_code=400, detail="Empty upload body.")

        actual_sha = hasher.hexdigest()
        if expected_sha and actual_sha != expected_sha:
            raise HTTPException(status_code=400, detail="SHA-256 checksum mismatch.")

        # Post-hash dedup check
        with db.read_conn() as conn:
            dup = conn.execute(
                "SELECT id, rel_path FROM assets WHERE LOWER(sha256) = ? LIMIT 1",
                (actual_sha,),
            ).fetchone()
        if dup is not None:
            tmp_path.unlink(missing_ok=True)
            return {
                "status": "duplicate",
                "asset_id": int(dup["id"]),
                "rel_path": str(dup["rel_path"]),
                "sha256": actual_sha,
            }

        # Pick collision-free destination path
        dest = target_dir / safe_name
        stem = dest.stem
        suffix = dest.suffix
        counter = 1
        while dest.exists():
            dest = target_dir / f"{stem}_{counter}{suffix}"
            counter += 1

        tmp_path.replace(dest)

        # Preserve capture timestamp on file mtime if provided
        if raw_captured:
            try:
                dt = datetime.fromisoformat(raw_captured.replace("Z", "+00:00"))
                ts = dt.timestamp()
                os.utime(dest, (ts, ts))
            except Exception:
                pass
    except HTTPException:
        tmp_path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"Upload failed: {exc}") from exc

    # Enqueue immediate scan of the Inbox library so Mirrormere indexes & thumbnails the new photo
    with db.write_tx() as conn:
        jobs_q.enqueue_job(
            conn,
            lane="ingest_fast",
            job_type="scan_dir",
            priority=5,
            dedupe_key=f"scan_dir:{lib_id}",
            payload={"library_id": lib_id, "trigger_source": "mobile_upload"},
        )

    rel_path = f"{rel_prefix}{dest.name}"
    return {
        "status": "uploaded",
        "library_id": lib_id,
        "filename": dest.name,
        "rel_path": rel_path,
        "byte_size": total_bytes,
        "sha256": actual_sha,
    }
