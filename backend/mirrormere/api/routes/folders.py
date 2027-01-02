"""Folder hierarchy tree, fuzzy/semantic folder search, asset browsing, and atomic folder moves."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from mirrormere.db.connection import Database
from mirrormere.db.queries import folders as folders_q
from mirrormere.db.queries.folders import (
    FolderAssetsResponse,
    FolderMatchReason,
    FolderNode,
    FolderSearchHit,
    FolderSearchResponse,
    FolderSort,
    FolderTreeResponse,
    LibraryFolderRoot,
)
from mirrormere.models import FlagValue
from mirrormere.worker.handlers.folder_mover import move_assets_to_folder

__all__ = [
    "FolderAssetsResponse",
    "FolderMatchReason",
    "FolderNode",
    "FolderSearchHit",
    "FolderSearchResponse",
    "FolderSort",
    "FolderTreeResponse",
    "LibraryFolderRoot",
    "MoveAssetError",
    "MoveAssetsRequest",
    "MoveAssetsResponse",
    "MoveUndoEntry",
    "MovedAssetRecord",
    "router",
]

router = APIRouter(prefix="/api/folders", tags=["folders"])


class MoveAssetsRequest(BaseModel):
    asset_ids: list[int] = Field(default_factory=list)
    target_library_id: int = Field(ge=1)
    target_folder_path: str = ""
    create_folder: bool = False
    move_companions: bool = True


class MovedAssetRecord(BaseModel):
    asset_id: int
    old_library_id: int
    old_rel_path: str
    old_dir_path: str
    old_filename: str
    new_library_id: int
    new_rel_path: str
    new_dir_path: str
    new_filename: str
    is_companion: bool = False
    companion_of_asset_id: int | None = None
    moved_sidecars: list[dict[str, str]] = Field(default_factory=list)
    used_cross_fs_copy: bool = False


class MoveAssetError(BaseModel):
    asset_id: int
    error: str


class MoveUndoEntry(BaseModel):
    asset_id: int
    old_library_id: int
    old_dir_path: str
    old_rel_path: str
    old_filename: str


class MoveAssetsResponse(BaseModel):
    moved_count: int = 0
    skipped_count: int = 0
    failed_count: int = 0
    target_library_id: int
    target_folder_path: str
    moved: list[MovedAssetRecord] = Field(default_factory=list)
    errors: list[MoveAssetError] = Field(default_factory=list)
    undo: list[MoveUndoEntry] = Field(default_factory=list)


@router.get("", response_model=FolderSearchResponse)
def list_or_search_folders_endpoint(
    request: Request,
    q: Annotated[str | None, Query()] = None,
    library_id: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> FolderSearchResponse:
    """List folders or search them with multi-token fuzzy + semantic ranking when `q` is provided."""
    db: Database = request.app.state.db
    embedder = getattr(request.app.state, "query_embedder", None)
    with db.read_conn() as conn:
        if q is not None and q.strip():
            return folders_q.search_folders(
                conn,
                q,
                library_id=library_id,
                limit=limit,
                embedder=embedder,
            )
        return folders_q.list_folders_flat(
            conn,
            library_id=library_id,
            limit=limit,
        )


@router.get("/search", response_model=FolderSearchResponse)
def search_folders_endpoint(
    request: Request,
    q: Annotated[str, Query()] = "",
    library_id: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> FolderSearchResponse:
    """Search folders via multi-token fuzzy scoring + cached CPU bge-small semantic RRF."""
    db: Database = request.app.state.db
    embedder = getattr(request.app.state, "query_embedder", None)
    with db.read_conn() as conn:
        return folders_q.search_folders(
            conn,
            q,
            library_id=library_id,
            limit=limit,
            embedder=embedder,
        )


@router.get("/tree", response_model=FolderTreeResponse)
def get_folder_tree_endpoint(request: Request) -> FolderTreeResponse:
    """Return nested folder trees for all configured libraries."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        return folders_q.get_folder_tree(conn)


@router.get("/assets", response_model=FolderAssetsResponse)
def list_folder_assets_endpoint(
    request: Request,
    library_id: Annotated[int, Query(ge=1)],
    folder_path: Annotated[str, Query()] = "",
    include_subfolders: Annotated[bool, Query()] = True,
    sort: Annotated[FolderSort, Query()] = "newest",
    flag: Annotated[FlagValue | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 80,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> FolderAssetsResponse:
    """Return paginated assets inside a library folder, optionally including descendants."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        exists = conn.execute(
            "SELECT id FROM libraries WHERE id = ?",
            (library_id,),
        ).fetchone()
        if exists is None:
            raise HTTPException(status_code=404, detail=f"Library {library_id} not found")
        try:
            return folders_q.list_folder_assets(
                conn,
                library_id=library_id,
                folder_path=folder_path,
                include_subfolders=include_subfolders,
                sort=sort,
                flag=flag,
                limit=limit,
                offset=offset,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/move-assets", response_model=MoveAssetsResponse)
def move_assets_to_folder_endpoint(
    request: Request,
    payload: MoveAssetsRequest,
) -> MoveAssetsResponse:
    """Atomically move selected assets (and optional companions/sidecars) into another folder."""
    if getattr(request.app.state, "read_only_mode", False):
        raise HTTPException(
            status_code=503,
            detail="Mirrormere is currently in read-only mode.",
        )

    db: Database = request.app.state.db
    config = getattr(request.app.state, "config", None)
    event_hub = getattr(request.app.state, "event_hub", None)

    try:
        result = move_assets_to_folder(
            db,
            config,
            asset_ids=payload.asset_ids,
            target_library_id=payload.target_library_id,
            target_folder_path=payload.target_folder_path,
            create_folder=payload.create_folder,
            move_companions=payload.move_companions,
            event_hub=event_hub,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return MoveAssetsResponse(**result)
