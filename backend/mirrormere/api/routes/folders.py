"""Read-only folder hierarchy tree and folder asset browsing endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request

from mirrormere.db.connection import Database
from mirrormere.db.queries import folders as folders_q
from mirrormere.db.queries.folders import (
    FolderAssetsResponse,
    FolderNode,
    FolderSort,
    FolderTreeResponse,
    LibraryFolderRoot,
)

__all__ = [
    "FolderAssetsResponse",
    "FolderNode",
    "FolderSort",
    "FolderTreeResponse",
    "LibraryFolderRoot",
    "router",
]

router = APIRouter(prefix="/api/folders", tags=["folders"])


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
                limit=limit,
                offset=offset,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
