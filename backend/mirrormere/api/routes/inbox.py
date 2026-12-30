"""FastAPI routes for Phone Inbox & Smart Filing Engine."""

from __future__ import annotations

import sqlite3
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from mirrormere.api.routes.libraries import validate_readable_library_dir
from mirrormere.db.connection import Database
from mirrormere.db.queries import inbox as inbox_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.models import AssetSummary
from mirrormere.worker.handlers.inbox_filer import (
    FileInstruction,
    file_inbox_assets,
    suggest_folders_for_assets,
    trash_inbox_assets,
)

router = APIRouter(prefix="/api/inbox", tags=["inbox"])


# ---------------------------------------------------------------------------
# Self-contained Pydantic v2 DTOs (exact contract shared with inbox-frontend)
# ---------------------------------------------------------------------------


class InboxLibraryOut(BaseModel):
    id: int
    name: str
    root_path: str
    role: Literal["main", "inbox"]
    asset_count: int = 0
    indexed_count: int = 0


class InboxLibrariesResponse(BaseModel):
    inbox_libraries: list[InboxLibraryOut] = Field(default_factory=list)
    main_libraries: list[InboxLibraryOut] = Field(default_factory=list)


class InboxLibraryConfigureRequest(BaseModel):
    root_path: str | None = None
    name: str | None = None
    library_id: int | None = None
    role: Literal["inbox", "main"] = "inbox"
    auto_scan: bool = True


class InboxIndexedSummaryOut(BaseModel):
    total: int = 0
    thumbs_done: int = 0
    exif_done: int = 0
    faces_done: int = 0
    vlm_done: int = 0
    duplicates_in_main: int = 0


class InboxDuplicateMatchOut(BaseModel):
    asset_id: int
    rel_path: str
    match_type: Literal["exact"] = "exact"


class InboxItemOut(BaseModel):
    asset: AssetSummary
    library_id: int
    rel_path: str
    people_names: list[str] = Field(default_factory=list)
    location_label: str | None = None
    vlm_tags: list[str] = Field(default_factory=list)
    has_edits: bool = False
    has_variants: bool = False
    duplicate_in_main: InboxDuplicateMatchOut | None = None


class InboxEventGroupOut(BaseModel):
    group_id: str
    title: str
    date_label: str
    location_label: str | None = None
    people_names: list[str] = Field(default_factory=list)
    item_count: int = 0
    items: list[InboxItemOut] = Field(default_factory=list)


class InboxOverviewResponse(BaseModel):
    inbox_libraries: list[InboxLibraryOut] = Field(default_factory=list)
    main_libraries: list[InboxLibraryOut] = Field(default_factory=list)
    total_items: int = 0
    ignored_count: int = 0
    indexed_summary: InboxIndexedSummaryOut = Field(default_factory=InboxIndexedSummaryOut)
    groups: list[InboxEventGroupOut] = Field(default_factory=list)
    has_more: bool = False
    next_offset: int | None = None


class InboxIgnoreRequest(BaseModel):
    asset_ids: list[int] = Field(default_factory=list)
    ignore_all: bool = False
    library_id: int | None = None


class InboxIgnoreResponse(BaseModel):
    count: int = 0
    ignored_count: int = 0


class SuggestFoldersRequest(BaseModel):
    asset_ids: list[int] = Field(default_factory=list)
    target_library_id: int | None = None


class FolderAlternativeOut(BaseModel):
    folder: str
    is_new_folder: bool = False
    confidence: float
    reason: str


class FolderSuggestionOut(BaseModel):
    asset_id: int
    suggested_folder: str
    is_new_folder: bool = False
    confidence: float
    reason: str
    alternatives: list[FolderAlternativeOut] = Field(default_factory=list)


class SuggestFoldersResponse(BaseModel):
    target_library_id: int
    existing_folders: list[str] = Field(default_factory=list)
    suggestions: list[FolderSuggestionOut] = Field(default_factory=list)


class FileItemRequest(BaseModel):
    asset_id: int
    target_library_id: int
    target_folder: str
    normalize_filename: bool | None = None


class FileAssetsRequest(BaseModel):
    items: list[FileItemRequest] = Field(default_factory=list)
    normalize_filenames: bool = False


class FileAssetResultOut(BaseModel):
    asset_id: int
    status: Literal["moved", "failed"]
    target_rel_path: str | None = None
    error: str | None = None


class FileAssetsResponse(BaseModel):
    moved_count: int = 0
    failed_count: int = 0
    results: list[FileAssetResultOut] = Field(default_factory=list)


class TrashAssetsRequest(BaseModel):
    asset_ids: list[int] = Field(default_factory=list)
    confirm: bool = False


class TrashAssetResultOut(BaseModel):
    asset_id: int
    status: Literal["trashed", "failed"]
    trash_path: str | None = None
    error: str | None = None


class TrashAssetsResponse(BaseModel):
    trashed_count: int = 0
    failed_count: int = 0
    results: list[TrashAssetResultOut] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("/libraries", response_model=InboxLibrariesResponse)
def list_inbox_libraries_endpoint(request: Request) -> InboxLibrariesResponse:
    """List libraries partitioned into inbox_libraries and main_libraries."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        inbox_libs, main_libs = inbox_q.list_inbox_and_main_libraries(conn)
    return InboxLibrariesResponse(
        inbox_libraries=[InboxLibraryOut(**lib) for lib in inbox_libs],
        main_libraries=[InboxLibraryOut(**lib) for lib in main_libs],
    )


@router.post("/libraries", response_model=InboxLibraryOut)
def configure_inbox_library_endpoint(
    request: Request,
    payload: InboxLibraryConfigureRequest,
) -> InboxLibraryOut:
    """Add an inbox/main library or update an existing library's role, optionally enqueueing scan."""
    if payload.library_id is None and (not payload.root_path or not payload.root_path.strip()):
        raise HTTPException(
            status_code=400,
            detail="Either library_id or root_path must be provided",
        )

    resolved_root: str | None = None
    if payload.library_id is None and payload.root_path is not None:
        resolved_root = str(validate_readable_library_dir(payload.root_path))

    db: Database = request.app.state.db
    hub = getattr(request.app.state, "event_hub", None)
    scan_job_id: int | None = None
    scan_job_created = False

    try:
        with db.write_tx() as conn:
            lib = inbox_q.configure_inbox_library(
                conn,
                library_id=payload.library_id,
                root_path=resolved_root,
                name=payload.name,
                role=payload.role,
            )
            if payload.auto_scan:
                scan_job_id, scan_job_created = jobs_q.enqueue_job(
                    conn,
                    lane="ingest_fast",
                    job_type="scan_dir",
                    dedupe_key=f"scan_dir:{lib['id']}",
                    priority=10,
                    payload={"library_id": lib["id"], "trigger_source": "manual"},
                )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if hub is not None and scan_job_id is not None:
        hub.publish(
            "scan_progress",
            {
                "library_id": lib["id"],
                "status": "queued",
                "job_id": scan_job_id,
                "queued": 1 if scan_job_created else 0,
            },
        )

    return InboxLibraryOut(**lib)


@router.get("/items", response_model=InboxOverviewResponse)
def get_inbox_items_endpoint(
    request: Request,
    library_id: str | None = Query(default=None),
    limit: int = Query(default=120, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    show_ignored: bool = Query(default=False),
) -> InboxOverviewResponse:
    """Return event-grouped inbox assets with indexing status and exact main-library duplicates."""
    parsed_library_id: int | None = None
    if library_id is not None and library_id.strip() != "":
        try:
            parsed_library_id = int(library_id.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="library_id must be an integer") from exc

    db: Database = request.app.state.db
    try:
        with db.read_conn() as conn:
            overview = inbox_q.get_inbox_overview(
                conn,
                library_id=parsed_library_id,
                limit=limit,
                offset=offset,
                show_ignored=show_ignored,
            )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return InboxOverviewResponse(**overview)


@router.post("/suggest-folders", response_model=SuggestFoldersResponse)
def suggest_folders_endpoint(
    request: Request,
    payload: SuggestFoldersRequest,
) -> SuggestFoldersResponse:
    """Recommend destination main-library folders learned from catalog patterns + event consensus."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        if payload.target_library_id is not None:
            target_lib = inbox_q.get_inbox_library(conn, payload.target_library_id)
            if target_lib is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Target library {payload.target_library_id} not found",
                )
            if target_lib["role"] != "main":
                raise HTTPException(
                    status_code=400,
                    detail=f"Target library {payload.target_library_id} must have role='main'",
                )
            resolved_target_id = int(target_lib["id"])
        else:
            _inbox_libs, main_libs = inbox_q.list_inbox_and_main_libraries(conn)
            if not main_libs:
                raise HTTPException(
                    status_code=400,
                    detail="No main library is configured to suggest folders into",
                )
            resolved_target_id = int(main_libs[0]["id"])

        result = suggest_folders_for_assets(
            conn,
            asset_ids=payload.asset_ids,
            target_library_id=resolved_target_id,
        )

    return SuggestFoldersResponse(**result)


@router.post("/file", response_model=FileAssetsResponse)
def file_assets_endpoint(
    request: Request,
    payload: FileAssetsRequest,
) -> FileAssetsResponse:
    """Atomically move inbox assets into main library folders while preserving full catalog rows."""
    db: Database = request.app.state.db
    instructions = [
        FileInstruction(
            asset_id=item.asset_id,
            target_library_id=item.target_library_id,
            target_folder=item.target_folder,
            normalize_filename=(
                item.normalize_filename
                if item.normalize_filename is not None
                else payload.normalize_filenames
            ),
        )
        for item in payload.items
    ]
    result = file_inbox_assets(db, instructions)
    return FileAssetsResponse(**result)


@router.post("/trash", response_model=TrashAssetsResponse)
def trash_assets_endpoint(
    request: Request,
    payload: TrashAssetsRequest,
) -> TrashAssetsResponse:
    """Safely move inbox-only assets to XDG Trash (requires explicit confirm=true)."""
    if payload.confirm is not True:
        raise HTTPException(
            status_code=400,
            detail="Explicit confirm=true is required to move inbox assets to Trash",
        )

    db: Database = request.app.state.db
    trash_fn = getattr(request.app.state, "inbox_trash_fn", None)
    trash_dir = getattr(request.app.state, "inbox_trash_dir", None)
    result = trash_inbox_assets(
        db,
        payload.asset_ids,
        trash_fn=trash_fn,
        trash_dir=trash_dir,
    )
    return TrashAssetsResponse(**result)


@router.post("/ignore", response_model=InboxIgnoreResponse)
def ignore_inbox_assets_endpoint(
    request: Request,
    payload: InboxIgnoreRequest,
) -> InboxIgnoreResponse:
    """Hide selected inbox items (or all remaining inbox items) from the active Inbox queue."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            if payload.ignore_all:
                count = inbox_q.ignore_all_inbox_assets(conn, library_id=payload.library_id)
            else:
                count = inbox_q.ignore_inbox_assets(conn, payload.asset_ids)
            total_ignored = inbox_q.count_ignored_inbox_assets(conn)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return InboxIgnoreResponse(count=count, ignored_count=total_ignored)


@router.post("/unignore", response_model=InboxIgnoreResponse)
def unignore_inbox_assets_endpoint(
    request: Request,
    payload: InboxIgnoreRequest,
) -> InboxIgnoreResponse:
    """Restore ignored inbox items back into the active Inbox queue."""
    db: Database = request.app.state.db
    with db.write_tx() as conn:
        count = inbox_q.unignore_inbox_assets(conn, payload.asset_ids)
        total_ignored = inbox_q.count_ignored_inbox_assets(conn)
    return InboxIgnoreResponse(count=count, ignored_count=total_ignored)
