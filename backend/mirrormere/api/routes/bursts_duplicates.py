"""Burst stack inspection/winner selection and non-destructive duplicate review endpoints."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request

from mirrormere.api.events import EventHub
from mirrormere.db.connection import Database
from mirrormere.db.queries import cleanup as cleanup_q
from mirrormere.db.queries import dedup_bursts as dedup_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.models import (
    BurstGroupDetail,
    BurstPickRequest,
    CleanupCategory,
    CleanupItemsResponse,
    CleanupKeepRequest,
    CleanupMutationResponse,
    CleanupReviewAgainRequest,
    CleanupSummaryResponse,
    DuplicateGroupListResponse,
    DuplicateListResponse,
    DuplicatePickBestRequest,
    DuplicatePickBestResponse,
    DuplicateResolveRequest,
    DuplicateResolveResponse,
)

router = APIRouter(tags=["bursts-duplicates"])


@router.get("/api/bursts/{burst_group_id}", response_model=BurstGroupDetail)
def get_burst_group_endpoint(request: Request, burst_group_id: int) -> BurstGroupDetail:
    """Fetch a burst group and all frames with sharpness scores and best-frame indicator."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        detail = dedup_q.get_burst_group_detail(conn, burst_group_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Burst group {burst_group_id} not found")
    return detail


@router.post("/api/bursts/{burst_group_id}/pick", response_model=BurstGroupDetail)
def pick_burst_winner_endpoint(
    request: Request,
    burst_group_id: int,
    body: BurstPickRequest,
) -> BurstGroupDetail:
    """Set the winning frame for a burst group, flag it as pick, and emit asset_updated SSE."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub

    try:
        with db.write_tx() as conn:
            detail = dedup_q.pick_burst_winner(
                conn,
                burst_group_id,
                body.asset_id,
                mark_pick=True,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if detail is None:
        raise HTTPException(status_code=404, detail=f"Burst group {burst_group_id} not found")

    hub.publish(
        "asset_updated",
        {
            "id": body.asset_id,
            "asset_id": body.asset_id,
            "burst_group_id": burst_group_id,
            "flag": "pick",
        },
    )
    return detail


@router.post("/api/bursts/recompute")
async def recompute_bursts_endpoint(
    request: Request,
    sync: Annotated[bool, Query()] = False,
    library_id: Annotated[int | None, Query()] = None,
) -> dict[str, Any]:
    """Enqueue (or run synchronously with ?sync=true) duplicate & burst recomputation."""
    db: Database = request.app.state.db

    if sync:
        try:
            from mirrormere.worker.handlers.bursts_dedup import recompute_duplicates_and_bursts
        except ImportError as exc:
            raise HTTPException(
                status_code=503,
                detail="Burst/duplicate recomputation handler is unavailable",
            ) from exc
        summary = await asyncio.to_thread(
            recompute_duplicates_and_bursts,
            db,
            library_id=library_id,
        )
        return {"status": "completed", "summary": summary}

    dedupe_scope = str(library_id) if library_id is not None else "all"
    with db.write_tx() as conn:
        job_id, created = jobs_q.enqueue_job(
            conn,
            lane="ingest_fast",
            job_type="burst_group",
            dedupe_key=f"burst_group:{dedupe_scope}",
            priority=50,
            payload={"library_id": library_id},
        )
    return {"status": "queued", "job_id": job_id, "created": created}


@router.get("/api/duplicates", response_model=DuplicateListResponse)
def list_duplicates_endpoint(
    request: Request,
    pair_type: Annotated[
        Literal["all", "exact", "near", "exact_duplicate", "near_duplicate"],
        Query(alias="type"),
    ] = "all",
    include_resolved: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DuplicateListResponse:
    """List exact and/or near duplicate pairs for non-destructive catalog review."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        return dedup_q.list_duplicates(
            conn,
            pair_type=pair_type,
            include_resolved=include_resolved,
            limit=limit,
            offset=offset,
        )


@router.get("/api/duplicates/groups", response_model=DuplicateGroupListResponse)
def list_duplicate_groups_endpoint(
    request: Request,
    pair_type: Annotated[
        Literal["all", "exact", "near", "exact_duplicate", "near_duplicate"],
        Query(alias="type"),
    ] = "all",
    include_resolved: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DuplicateGroupListResponse:
    """List multi-photo exact/near duplicate connected-component groups with recommended-best ranking."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        return dedup_q.list_duplicate_groups(
            conn,
            pair_type=pair_type,
            include_resolved=include_resolved,
            limit=limit,
            offset=offset,
        )


@router.post("/api/duplicates/groups/pick-best", response_model=DuplicatePickBestResponse)
def pick_best_in_duplicate_group_endpoint(
    request: Request,
    body: DuplicatePickBestRequest,
) -> DuplicatePickBestResponse:
    """Non-destructively pick the best photo in a duplicate group and optionally hide redundant copies."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub

    try:
        with db.write_tx() as conn:
            result = dedup_q.pick_best_in_duplicate_group(
                conn,
                body.asset_ids,
                body.best_asset_id,
                hide_others=body.hide_others,
                mark_pick=body.mark_pick,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    hub.publish(
        "asset_updated",
        {
            "id": result.best_asset_id,
            "asset_id": result.best_asset_id,
            "flag": "pick" if body.mark_pick else None,
        },
    )
    for hidden_id in result.hidden_asset_ids:
        hub.publish(
            "asset_updated",
            {
                "id": hidden_id,
                "asset_id": hidden_id,
                "status": "hidden_in_app",
            },
        )
    return result


@router.post("/api/duplicates/{pair_id}/resolve", response_model=DuplicateResolveResponse)
def resolve_duplicate_endpoint(
    request: Request,
    pair_id: int,
    body: DuplicateResolveRequest,
) -> DuplicateResolveResponse:
    """Non-destructively resolve a duplicate pair (catalog metadata only; originals untouched)."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            result = dedup_q.resolve_duplicate(conn, pair_id, body.action)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if result is None:
        raise HTTPException(status_code=404, detail=f"Duplicate pair {pair_id} not found")
    return result


@router.get("/api/cleanup/summary", response_model=CleanupSummaryResponse)
def get_cleanup_summary_endpoint(request: Request) -> CleanupSummaryResponse:
    """Return deduplicated Clean Up counts across duplicates, quality issues, clutter & date conflicts."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        return cleanup_q.get_cleanup_summary(conn)


@router.get("/api/cleanup/items", response_model=CleanupItemsResponse)
def list_cleanup_items_endpoint(
    request: Request,
    category: Annotated[CleanupCategory, Query()] = "quality",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CleanupItemsResponse:
    """List paginated actionable Clean Up items for quality, clutter, date_conflicts, or dismissed."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        return cleanup_q.list_cleanup_items(
            conn,
            category=category,
            limit=limit,
            offset=offset,
        )


@router.post("/api/cleanup/keep", response_model=CleanupMutationResponse)
def keep_cleanup_items_endpoint(
    request: Request,
    body: CleanupKeepRequest,
) -> CleanupMutationResponse:
    """Hide assets from Clean Up suggestions without marking them as favorites/picks."""
    db: Database = request.app.state.db
    with db.write_tx() as conn:
        return cleanup_q.mark_cleanup_keep(conn, body.asset_ids)


@router.post("/api/cleanup/review-again", response_model=CleanupMutationResponse)
def review_cleanup_again_endpoint(
    request: Request,
    body: CleanupReviewAgainRequest | None = None,
) -> CleanupMutationResponse:
    """Restore kept/dismissed assets back into Clean Up review."""
    db: Database = request.app.state.db
    asset_ids = body.asset_ids if body is not None else None
    with db.write_tx() as conn:
        return cleanup_q.review_cleanup_again(conn, asset_ids=asset_ids)
