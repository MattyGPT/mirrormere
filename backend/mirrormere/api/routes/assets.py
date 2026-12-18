"""Asset timeline, detail, bucket, and rating/flag/caption mutation endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request

from mirrormere.api.events import EventHub
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.models import (
    AssetDetail,
    AssetListResponse,
    AssetUpdateRequest,
    FlagValue,
    MediaType,
    TimelineBucketsResponse,
)

router = APIRouter(prefix="/api/assets", tags=["assets"])


def parse_person_ids_param(raw: str | None) -> list[int] | None:
    """Parse a comma-separated person_ids query string (e.g. '1,2') into validated ints."""
    if raw is None or not raw.strip():
        return None
    parsed: list[int] = []
    for token in raw.split(","):
        cleaned = token.strip()
        if not cleaned:
            continue
        try:
            pid = int(cleaned)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid person_ids parameter: {raw!r} (expected comma-separated integers)",
            ) from exc
        if pid <= 0:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid person_ids parameter: {raw!r} (IDs must be positive integers)",
            )
        if pid not in parsed:
            parsed.append(pid)
    return parsed or None


@router.get("", response_model=AssetListResponse)
def list_assets_endpoint(
    request: Request,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 120,
    library_id: Annotated[int | None, Query()] = None,
    media_type: Annotated[MediaType | None, Query()] = None,
    min_rating: Annotated[int | None, Query(ge=0, le=5)] = None,
    flag: Annotated[FlagValue | None, Query()] = None,
    country: Annotated[str | None, Query()] = None,
    region: Annotated[str | None, Query()] = None,
    city: Annotated[str | None, Query()] = None,
    q: Annotated[str | None, Query()] = None,
    year: Annotated[int | None, Query()] = None,
    month: Annotated[int | None, Query(ge=1, le=12)] = None,
    include_hidden: Annotated[bool, Query()] = False,
    collapse_bursts: Annotated[bool, Query()] = False,
    person_ids: Annotated[str | None, Query()] = None,
) -> AssetListResponse:
    """Return keyset-paginated timeline assets ordered newest-first."""
    parsed_person_ids = parse_person_ids_param(person_ids)
    db: Database = request.app.state.db
    try:
        with db.read_conn() as conn:
            return assets_q.list_assets(
                conn,
                cursor=cursor,
                limit=limit,
                library_id=library_id,
                media_type=media_type,
                min_rating=min_rating,
                flag=flag,
                country=country,
                region=region,
                city=city,
                q=q,
                year=year,
                month=month,
                include_hidden=include_hidden,
                collapse_bursts=collapse_bursts,
                person_ids=parsed_person_ids,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/timeline-buckets", response_model=TimelineBucketsResponse)
def timeline_buckets_endpoint(
    request: Request,
    library_id: Annotated[int | None, Query()] = None,
) -> TimelineBucketsResponse:
    """Return year/month asset counts for the right-edge timeline date scrubber."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        buckets = assets_q.get_timeline_buckets(conn, library_id=library_id)
    return TimelineBucketsResponse(buckets=buckets)


@router.get("/{asset_id}", response_model=AssetDetail)
def get_asset_endpoint(request: Request, asset_id: int) -> AssetDetail:
    """Fetch complete asset detail including EXIF metadata, location, active VLM, and pairs."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        detail = assets_q.get_asset_detail(conn, asset_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")
    return detail


@router.patch("/{asset_id}", response_model=AssetDetail)
def patch_asset_endpoint(
    request: Request,
    asset_id: int,
    patch: AssetUpdateRequest,
) -> AssetDetail:
    """Update rating, flag, visibility, and/or user caption on an asset and broadcast SSE."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    with db.write_tx() as conn:
        prev_row = conn.execute(
            "SELECT doc_sha256 FROM asset_search_docs WHERE asset_id = ?",
            (asset_id,),
        ).fetchone()
        prev_sha = str(prev_row["doc_sha256"]) if prev_row is not None else None

        updated = assets_q.update_asset(conn, asset_id, patch)
        if updated is not None and "user_caption" in patch.model_fields_set:
            new_row = conn.execute(
                "SELECT doc_sha256 FROM asset_search_docs WHERE asset_id = ?",
                (asset_id,),
            ).fetchone()
            new_sha = str(new_row["doc_sha256"]) if new_row is not None else None
            if new_sha is not None and new_sha != prev_sha:
                jobs_q.enqueue_job(
                    conn,
                    lane="ingest_fast",
                    job_type="text_embed",
                    dedupe_key=f"text_embed:{asset_id}",
                    priority=80,
                    asset_id=asset_id,
                    payload={"asset_id": asset_id},
                )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")

    hub.publish(
        "asset_updated",
        {
            "id": updated.id,
            "asset_id": updated.id,
            "rating": updated.rating,
            "flag": updated.flag,
            "user_caption": updated.user_caption,
            "status": updated.status,
        },
    )
    return updated
