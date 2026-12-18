"""Photo Book Builder CRUD, spread/slot layout, DPI warnings & print-ready export routes."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import books as books_q
from mirrormere.models import (
    BookExportRequest,
    BookExportResult,
    PhotoBookCreateRequest,
    PhotoBookDetailOut,
    PhotoBookListResponse,
    PhotoBookUpdateRequest,
    SlotAssignRequest,
    SpreadCreateRequest,
    SpreadReorderRequest,
    SpreadUpdateRequest,
)

router = APIRouter(prefix="/api/books", tags=["books"])

_EXPORT_MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".zip": "application/zip",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}


def _raise_for_value_error(exc: ValueError) -> None:
    msg = str(exc)
    if "not found" in msg.lower():
        raise HTTPException(status_code=404, detail=msg) from exc
    raise HTTPException(status_code=400, detail=msg) from exc


@router.get("", response_model=PhotoBookListResponse)
def list_books_endpoint(request: Request) -> PhotoBookListResponse:
    """List all photo books with cover previews, spread counts, and DPI warning counts."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        items = books_q.list_photo_books(conn)
    return PhotoBookListResponse(items=items)


@router.post("", response_model=PhotoBookDetailOut, status_code=201)
def create_book_endpoint(request: Request, body: PhotoBookCreateRequest) -> PhotoBookDetailOut:
    """Create a new photo book (optionally seeded with spreads from a source collection/trip)."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            return books_q.create_photo_book(conn, body)
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover


@router.get("/{book_id}", response_model=PhotoBookDetailOut)
def get_book_endpoint(request: Request, book_id: int) -> PhotoBookDetailOut:
    """Fetch complete photo book detail including spreads, slots, palettes, and DPI checks."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        detail = books_q.get_photo_book_detail(conn, book_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Photo book {book_id} not found")
    return detail


@router.patch("/{book_id}", response_model=PhotoBookDetailOut)
def update_book_endpoint(
    request: Request,
    book_id: int,
    body: PhotoBookUpdateRequest,
) -> PhotoBookDetailOut:
    """Update photo book title, print format dimensions, bleed, or narrative arc summary."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            detail = books_q.update_photo_book(conn, book_id, body)
    except ValueError as exc:
        _raise_for_value_error(exc)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Photo book {book_id} not found")
    return detail


@router.delete("/{book_id}")
def delete_book_endpoint(request: Request, book_id: int) -> dict[str, bool]:
    """Delete a photo book (catalog metadata only; original photos remain untouched)."""
    db: Database = request.app.state.db
    with db.write_tx() as conn:
        deleted = books_q.delete_photo_book(conn, book_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Photo book {book_id} not found")
    return {"deleted": True}


@router.post("/{book_id}/spreads", response_model=PhotoBookDetailOut)
def add_spread_endpoint(
    request: Request,
    book_id: int,
    body: SpreadCreateRequest,
) -> PhotoBookDetailOut:
    """Append or insert a new spread in a photo book."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            detail = books_q.add_spread(conn, book_id, body)
    except ValueError as exc:
        _raise_for_value_error(exc)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Photo book {book_id} not found")
    return detail


@router.post("/{book_id}/spreads/reorder", response_model=PhotoBookDetailOut)
def reorder_spreads_endpoint(
    request: Request,
    book_id: int,
    body: SpreadReorderRequest,
) -> PhotoBookDetailOut:
    """Reorder all spreads in a photo book."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            detail = books_q.reorder_spreads(conn, book_id, body.spread_ids)
    except ValueError as exc:
        _raise_for_value_error(exc)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Photo book {book_id} not found")
    return detail


@router.patch("/{book_id}/spreads/{spread_id}", response_model=PhotoBookDetailOut)
def update_spread_endpoint(
    request: Request,
    book_id: int,
    spread_id: int,
    body: SpreadUpdateRequest,
) -> PhotoBookDetailOut:
    """Update a spread's template, chapter title, or caption."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            detail = books_q.update_spread(conn, book_id, spread_id, body)
    except ValueError as exc:
        _raise_for_value_error(exc)
    if detail is None:
        raise HTTPException(
            status_code=404,
            detail=f"Spread {spread_id} in photo book {book_id} not found",
        )
    return detail


@router.delete("/{book_id}/spreads/{spread_id}", response_model=PhotoBookDetailOut)
def delete_spread_endpoint(
    request: Request,
    book_id: int,
    spread_id: int,
) -> PhotoBookDetailOut:
    """Delete a spread and compact remaining spread indices."""
    db: Database = request.app.state.db
    with db.write_tx() as conn:
        detail = books_q.delete_spread(conn, book_id, spread_id)
    if detail is None:
        raise HTTPException(
            status_code=404,
            detail=f"Spread {spread_id} in photo book {book_id} not found",
        )
    return detail


@router.put("/{book_id}/spreads/{spread_id}/slots", response_model=PhotoBookDetailOut)
def assign_slot_endpoint(
    request: Request,
    book_id: int,
    spread_id: int,
    body: SlotAssignRequest,
) -> PhotoBookDetailOut:
    """Assign (or clear with asset_id=null) a photo/variant, crop, and caption on a spread slot."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            detail = books_q.upsert_slot(conn, book_id, spread_id, body)
    except ValueError as exc:
        _raise_for_value_error(exc)
    if detail is None:
        raise HTTPException(
            status_code=404,
            detail=f"Spread {spread_id} in photo book {book_id} not found",
        )
    return detail


@router.post("/{book_id}/export", response_model=BookExportResult)
async def export_book_endpoint(
    request: Request,
    book_id: int,
    body: BookExportRequest,
) -> BookExportResult:
    """Render a print-ready PDF or 300-DPI spread JPEG package strictly read-only on originals."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config

    try:
        from mirrormere.worker.handlers.book_exporter import export_photo_book
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail="Photo book exporter is not available yet",
        ) from exc

    try:
        return await asyncio.to_thread(export_photo_book, db, config, book_id, body)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover


@router.get("/{book_id}/exports/{filename}")
def download_book_export_endpoint(
    request: Request,
    book_id: int,
    filename: str,
) -> FileResponse:
    """Download a rendered photo book export strictly from DATA_DIR/exports/books/{book_id}/."""
    if (
        not filename
        or "\x00" in filename
        or "/" in filename
        or "\\" in filename
        or ".." in filename
        or Path(filename).name != filename
    ):
        raise HTTPException(status_code=403, detail="Invalid export filename")

    config: BootstrapConfig = request.app.state.config
    export_dir = (config.data_dir / "exports" / "books" / str(book_id)).expanduser().resolve()
    candidate = (export_dir / filename).resolve()
    if not candidate.is_relative_to(export_dir):
        raise HTTPException(status_code=403, detail="Path traversal denied")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Book export file not found")

    media_type = _EXPORT_MEDIA_TYPES.get(candidate.suffix.lower(), "application/octet-stream")
    return FileResponse(
        path=candidate,
        media_type=media_type,
        filename=candidate.name,
    )
