"""Read-only photo library CRUD and non-destructive scan trigger routes."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response

from mirrormere.api.events import EventHub
from mirrormere.db.connection import Database
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.models import LibraryCreate, LibraryOut, LibraryUpdate

router = APIRouter(prefix="/api/libraries", tags=["libraries"])


def validate_readable_library_dir(root_path: str) -> Path:
    """Verify root_path exists, is a directory, and is readable without ever writing to it."""
    expanded = Path(root_path).expanduser()
    if not expanded.exists() or not expanded.is_dir():
        raise HTTPException(
            status_code=400,
            detail=f"Library path does not exist or is not a directory: {root_path}",
        )
    resolved = expanded.resolve()
    if not os.access(resolved, os.R_OK | os.X_OK):
        raise HTTPException(
            status_code=403,
            detail=f"Library directory is not readable: {resolved}",
        )
    try:
        with os.scandir(resolved):
            pass
    except OSError as exc:
        raise HTTPException(
            status_code=403,
            detail=f"Cannot read library directory {resolved}: {exc}",
        ) from exc
    return resolved


@router.get("", response_model=list[LibraryOut])
def list_libraries_endpoint(request: Request) -> list[LibraryOut]:
    """List all registered read-only photo libraries."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        return libs_q.list_libraries(conn)


@router.post("", response_model=LibraryOut, status_code=201)
def create_library_endpoint(request: Request, payload: LibraryCreate) -> LibraryOut:
    """Register a read-only library folder (never writes to it) and enqueue an initial scan."""
    resolved = validate_readable_library_dir(payload.root_path)
    normalized_payload = LibraryCreate(
        name=payload.name.strip(),
        root_path=str(resolved),
        include_videos=payload.include_videos,
        is_inbox=payload.is_inbox,
        settle_seconds=payload.settle_seconds,
    )

    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub

    try:
        with db.write_tx() as conn:
            created = libs_q.create_library(conn, normalized_payload)
            job_id, job_created = jobs_q.enqueue_job(
                conn,
                lane="ingest_fast",
                job_type="scan_dir",
                dedupe_key=f"scan_dir:{created.id}",
                priority=10,
                payload={"library_id": created.id, "trigger_source": "manual"},
            )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"A library already exists for path: {resolved}",
        ) from exc

    hub.publish(
        "scan_progress",
        {
            "library_id": created.id,
            "status": "queued",
            "job_id": job_id,
            "queued": 1 if job_created else 0,
        },
    )
    return created


@router.patch("/{library_id}", response_model=LibraryOut)
def update_library_endpoint(
    request: Request,
    library_id: int,
    payload: LibraryUpdate,
) -> LibraryOut:
    """Update per-library metadata and opt-in flags (allow_in_place_xmp, is_inbox, settle_seconds)."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            updated = libs_q.update_library(conn, library_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Library {library_id} not found")
    return updated


@router.delete("/{library_id}", status_code=204)
def delete_library_endpoint(request: Request, library_id: int) -> Response:
    """Remove a library from the catalog (source files on disk are never touched)."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub

    with db.write_tx() as conn:
        deleted = libs_q.delete_library(conn, library_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Library {library_id} not found")

    hub.publish("scan_progress", {"library_id": library_id, "status": "deleted"})
    return Response(status_code=204)


@router.post("/{library_id}/scan")
def scan_library_endpoint(request: Request, library_id: int) -> dict[str, Any]:
    """Enqueue a non-destructive directory reconciliation scan for the library."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub

    with db.write_tx() as conn:
        lib = libs_q.get_library(conn, library_id)
        if lib is None:
            raise HTTPException(status_code=404, detail=f"Library {library_id} not found")
        job_id, created = jobs_q.enqueue_job(
            conn,
            lane="ingest_fast",
            job_type="scan_dir",
            dedupe_key=f"scan_dir:{library_id}",
            priority=10,
            payload={"library_id": library_id, "trigger_source": "manual"},
        )

    event_payload = {
        "library_id": library_id,
        "status": "queued",
        "job_id": job_id,
        "queued": 1 if created else 0,
    }
    hub.publish("scan_progress", event_payload)
    return event_payload
