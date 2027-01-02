"""Printable Photo Calendars CRUD, Holiday/Liturgical Preview, AI Curator & 300-DPI Export routes."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import FileResponse

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import calendars as calendars_q
from mirrormere.db.queries import sharing as sharing_q
from mirrormere.db.queries.calendars import (
    CalendarCreateRequest,
    CalendarExportRequest,
    CalendarExportResult,
    CalendarFromShareRequest,
    CalendarHolidayPreviewResponse,
    CalendarProjectListResponse,
    CalendarProjectOut,
    CalendarUpdateRequest,
)
from mirrormere.worker.handlers.calendar_exporter import export_calendar_project
from mirrormere.worker.handlers.print_curator import (
    PrintCurateRequest,
    PrintCurateResponse,
    PrintCuratorConfigError,
    PrintCuratorOfflineError,
    curate_calendar,
)

router = APIRouter(prefix="/api/calendars", tags=["calendars"])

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


@router.get("", response_model=CalendarProjectListResponse)
def list_calendars_endpoint(request: Request) -> CalendarProjectListResponse:
    """List all printable photo calendar projects (newest updated first)."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        items = calendars_q.list_calendars(conn)
    return CalendarProjectListResponse(items=items)


@router.post("", response_model=CalendarProjectOut, status_code=201)
def create_calendar_endpoint(
    request: Request,
    body: CalendarCreateRequest,
) -> CalendarProjectOut:
    """Create a new printable photo calendar project."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            return calendars_q.create_calendar(conn, body)
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover


@router.get("/holidays/preview", response_model=CalendarHolidayPreviewResponse)
def preview_calendar_holidays_endpoint(
    year: int = Query(default=2027, ge=1970, le=2150),
    holidays_country: str = Query(default="US"),
    include_liturgical: bool = Query(default=False),
) -> CalendarHolidayPreviewResponse:
    """Preview civic and optional Catholic liturgical solemnities & holy days for a year."""
    try:
        holidays = calendars_q.get_holidays_for_year(
            year,
            holidays_country=holidays_country,
            include_liturgical=include_liturgical,
        )
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover
    return CalendarHolidayPreviewResponse(year=year, holidays=holidays)


@router.post("/from-share/{link_id}", response_model=CalendarProjectOut, status_code=201)
def create_calendar_from_share_endpoint(
    request: Request,
    link_id: int,
    body: Annotated[CalendarFromShareRequest | None, Body()] = None,
) -> CalendarProjectOut:
    """Create a Printable Photo Calendar seeded from guest favorites on a shared album link."""
    db: Database = request.app.state.db
    req = body or CalendarFromShareRequest()
    target_year = int(req.year) if req.year is not None else datetime.now(UTC).year
    start_month = int(req.start_month)

    with db.read_conn() as rconn:
        link = sharing_q.get_shared_link_by_id(rconn, link_id)
        if link is None:
            raise HTTPException(status_code=404, detail=f"Share link {link_id} not found")

        fav_items = sharing_q.list_shared_link_favorites_for_owner(rconn, link_id)
        if fav_items:
            ordered_asset_ids = [int(it["asset_id"]) for it in fav_items]
        else:
            share_assets = sharing_q.list_shared_link_assets(rconn, link_id)
            ordered_asset_ids = [int(a["id"]) for a in share_assets]

        notes_by_asset: dict[int, list[str]] = {}
        note_rows = rconn.execute(
            """
            SELECT asset_id, guest_name, note_text
            FROM share_guest_notes
            WHERE share_link_id = ?
            ORDER BY created_at ASC, id ASC
            """,
            (int(link_id),),
        ).fetchall()
        for nr in note_rows:
            aid = int(nr["asset_id"])
            gname = str(nr["guest_name"] or "").strip()
            ntext = str(nr["note_text"] or "").strip()
            if ntext:
                formatted = f"{gname}: {ntext}" if gname else ntext
                notes_by_asset.setdefault(aid, []).append(formatted)

        # Fetch captured_month for smart month matching
        month_by_asset: dict[int, int] = {}
        if ordered_asset_ids:
            ph = ",".join("?" for _ in ordered_asset_ids)
            arows = rconn.execute(
                f"SELECT id, captured_month FROM assets WHERE id IN ({ph}) AND status = 'active'",
                ordered_asset_ids,
            ).fetchall()
            month_by_asset = {int(r["id"]): int(r["captured_month"] or 1) for r in arows}

    title = (req.title or "").strip() or f"{link['title']} {target_year} Calendar"
    cover_id = ordered_asset_ids[0] if ordered_asset_ids else None

    # Populate 12 months: match distinct captured months first, then fill remaining sequentially
    month_pairs = calendars_q.iter_calendar_months(target_year, start_month)
    assigned_by_month: dict[int, int] = {}
    used_for_months: set[int] = set()
    month_candidates = ordered_asset_ids[1:] if len(ordered_asset_ids) > 12 else list(ordered_asset_ids)

    for aid in month_candidates:
        cap_m = month_by_asset.get(aid)
        if cap_m and cap_m not in assigned_by_month:
            assigned_by_month[cap_m] = aid
            used_for_months.add(aid)

    leftover = [aid for aid in month_candidates if aid not in used_for_months]
    for _yr, mo in month_pairs:
        if mo not in assigned_by_month and leftover:
            assigned_by_month[mo] = leftover.pop(0)

    months_spec: list[dict[str, Any]] = []
    for yr, mo in month_pairs:
        aid = assigned_by_month.get(mo)
        cap = " · ".join(notes_by_asset.get(aid, []))[:500] if aid is not None else None
        months_spec.append(
            {
                "month": mo,
                "year": yr,
                "asset_id": aid,
                "caption": cap or None,
            }
        )

    create_req = CalendarCreateRequest(
        title=title[:200],
        year=target_year,
        start_month=start_month,
        cover_asset_id=cover_id,
        months=months_spec,
    )
    try:
        with db.write_tx() as wconn:
            return calendars_q.create_calendar(wconn, create_req)
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover


@router.get("/{calendar_id}", response_model=CalendarProjectOut)
def get_calendar_endpoint(request: Request, calendar_id: int) -> CalendarProjectOut:
    """Fetch complete calendar project detail including 12 monthly slots & custom milestones."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        cal = calendars_q.get_calendar(conn, calendar_id)
    if cal is None:
        raise HTTPException(status_code=404, detail=f"Calendar {calendar_id} not found")
    return cal


@router.patch("/{calendar_id}", response_model=CalendarProjectOut)
def update_calendar_endpoint(
    request: Request,
    calendar_id: int,
    body: CalendarUpdateRequest,
) -> CalendarProjectOut:
    """Update calendar settings, holiday/liturgical toggles, custom family events, cover, or month slots."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            cal = calendars_q.update_calendar(conn, calendar_id, body)
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover
    if cal is None:
        raise HTTPException(status_code=404, detail=f"Calendar {calendar_id} not found")
    return cal


@router.delete("/{calendar_id}")
def delete_calendar_endpoint(request: Request, calendar_id: int) -> dict[str, bool]:
    """Delete a calendar project (catalog metadata only; original photos remain untouched)."""
    db: Database = request.app.state.db
    with db.write_tx() as conn:
        deleted = calendars_q.delete_calendar(conn, calendar_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Calendar {calendar_id} not found")
    return {"deleted": True}


@router.post("/{calendar_id}/curate", response_model=PrintCurateResponse)
async def curate_calendar_endpoint(
    request: Request,
    calendar_id: int,
    body: PrintCurateRequest,
) -> PrintCurateResponse:
    """Run prompt-driven Local Smarts or Cloud AI Director curation for a calendar project."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    cloud_transport = getattr(request.app.state, "cloud_transport", None)
    query_embedder = getattr(request.app.state, "query_embedder", None)
    visual_query_embedder = getattr(request.app.state, "visual_query_embedder", None)
    probe_llama = bool(getattr(request.app.state, "probe_llama_in_status", False))
    use_keyring = bool(getattr(request.app.state, "use_keyring", True))

    try:
        return await asyncio.to_thread(
            curate_calendar,
            db,
            config,
            calendar_id,
            body,
            cloud_transport=cloud_transport,
            query_embedder=query_embedder,
            visual_query_embedder=visual_query_embedder,
            probe_llama=probe_llama,
            use_keyring=use_keyring,
        )
    except PrintCuratorOfflineError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except PrintCuratorConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover


@router.post("/{calendar_id}/export", response_model=CalendarExportResult)
async def export_calendar_endpoint(
    request: Request,
    calendar_id: int,
    body: CalendarExportRequest,
) -> CalendarExportResult:
    """Render a 300-DPI vector-typography Calendar PDF or Spread JPEG ZIP strictly O_RDONLY."""
    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    try:
        return await asyncio.to_thread(export_calendar_project, db, config, calendar_id, body)
    except ValueError as exc:
        _raise_for_value_error(exc)
        raise  # pragma: no cover


@router.get("/{calendar_id}/exports/{filename}")
def download_calendar_export_endpoint(
    request: Request,
    calendar_id: int,
    filename: str,
) -> FileResponse:
    """Download a rendered calendar export strictly from DATA_DIR/exports/calendars/{calendar_id}/."""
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
    export_dir = (
        (config.data_dir / "exports" / "calendars" / str(calendar_id)).expanduser().resolve()
    )
    candidate = (export_dir / filename).resolve()
    if not candidate.is_relative_to(export_dir):
        raise HTTPException(status_code=403, detail="Path traversal denied")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Calendar export file not found")

    media_type = _EXPORT_MEDIA_TYPES.get(candidate.suffix.lower(), "application/octet-stream")
    return FileResponse(
        path=candidate,
        media_type=media_type,
        filename=candidate.name,
    )
