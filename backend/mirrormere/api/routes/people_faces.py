"""Deterministic People, Face Clusters, Face HITL actions & transactional Undo endpoints."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request, Response

from mirrormere.api.events import EventHub
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.models import (
    AllSuggestionsResponse,
    AssetListResponse,
    ClusterIgnoreRequest,
    ClusterNameRequest,
    ClusterUnignoreRequest,
    ConfirmAllSuggestionsRequest,
    FaceAssignRequest,
    FaceDetectionOut,
    FacePinRequest,
    FaceRejectRequest,
    GlobalSuggestionsBatchRequest,
    IgnoredClustersResponse,
    PeopleOverviewResponse,
    PersonDetailOut,
    PersonMergeRequest,
    PersonSplitRequest,
    PersonSuggestionsBatchRequest,
    PersonSummaryOut,
    PersonUpdateRequest,
    UndoRequest,
    UndoResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["people-faces"])

# Keep small face mutations (<= 25 assets) 100% synchronous for deterministic immediate search,
# while offloading bulk search-doc FTS5 sync + text_embed enqueueing to chunked BackgroundTasks.
_INLINE_SEARCH_SYNC_LIMIT = 25
_DEFERRED_SYNC_CHUNK_SIZE = 150
_SSE_PER_ASSET_EVENT_LIMIT = 25


def _raise_for_value_error(exc: ValueError) -> None:
    if isinstance(exc, faces_q.ClusterConflictError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, faces_q.ClusterNotFoundError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    msg = str(exc)
    if "not found" in msg.lower():
        raise HTTPException(status_code=404, detail=msg) from exc
    raise HTTPException(status_code=400, detail=msg) from exc


def _enqueue_text_embeds(conn: sqlite3.Connection, changed_asset_ids: list[int]) -> list[int]:
    return jobs_q.enqueue_text_embed_jobs(conn, changed_asset_ids)


def _run_deferred_search_sync_and_embed(db: Database, asset_ids: list[int]) -> None:
    """Sync asset_search_docs.people_names & enqueue text_embed jobs in short chunked write_txs."""
    unique_ids = sorted({int(aid) for aid in asset_ids})
    if not unique_ids:
        return
    try:
        for start in range(0, len(unique_ids), _DEFERRED_SYNC_CHUNK_SIZE):
            chunk = unique_ids[start : start + _DEFERRED_SYNC_CHUNK_SIZE]
            with db.write_tx() as conn:
                changed = assets_q.sync_people_names_for_assets(conn, chunk)
                if changed:
                    jobs_q.enqueue_text_embed_jobs(conn, changed)
    except Exception:
        logger.exception(
            "Deferred people search-doc sync failed for %d assets",
            len(unique_ids),
        )


def _emit_face_mutation_events(
    hub: EventHub,
    changed_asset_ids: list[int],
    *,
    action: str,
    person_id: int | None = None,
    deferred_asset_ids: list[int] | None = None,
) -> None:
    total_assets = len(deferred_asset_ids) if deferred_asset_ids else len(changed_asset_ids)
    hub.publish(
        "people_updated",
        {
            "action": action,
            "person_id": person_id,
            "asset_count": total_assets,
        },
    )
    if not deferred_asset_ids and 0 < len(changed_asset_ids) <= _SSE_PER_ASSET_EVENT_LIMIT:
        for aid in changed_asset_ids:
            hub.publish("asset_updated", {"id": aid, "asset_id": aid})


def _post_face_mutation(
    db: Database,
    hub: EventHub,
    background_tasks: BackgroundTasks | None,
    *,
    action: str,
    person_id: int | None = None,
    changed_asset_ids: list[int] | None = None,
    deferred_asset_ids: list[int] | None = None,
) -> None:
    changed = list(changed_asset_ids or ())
    deferred = list(deferred_asset_ids or ())
    if deferred and background_tasks is not None:
        background_tasks.add_task(_run_deferred_search_sync_and_embed, db, deferred)
    elif deferred:
        _run_deferred_search_sync_and_embed(db, deferred)
    _emit_face_mutation_events(
        hub,
        changed,
        action=action,
        person_id=person_id,
        deferred_asset_ids=deferred,
    )


# ----------------------------------------------------------------------------
# People Overview & Static Sub-Paths (registered before /api/people/{person_id})
# ----------------------------------------------------------------------------


@router.get("/api/people", response_model=PeopleOverviewResponse)
def list_people_overview_endpoint(
    request: Request,
    entity_type: Annotated[Literal["all", "person", "pet"], Query()] = "all",
    clusters_limit: Annotated[int | None, Query(ge=1, le=5000)] = None,
    clusters_offset: Annotated[int, Query(ge=0)] = 0,
) -> PeopleOverviewResponse:
    """List named people/pets, unnamed clusters, latest undo batch, and aggregate face stats."""
    db: Database = request.app.state.db
    resolved_entity_type = None if entity_type == "all" else entity_type
    with db.read_conn() as conn:
        return faces_q.list_people_overview(
            conn,
            entity_type=resolved_entity_type,
            clusters_limit=clusters_limit,
            clusters_offset=clusters_offset,
        )


@router.post("/api/people/merge")
def merge_people_endpoint(
    request: Request,
    body: PersonMergeRequest,
    background_tasks: BackgroundTasks,
) -> dict[str, Any]:
    """Atomically merge source people into target person with grouped undo snapshot."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    deferred: list[int] = []
    try:
        with db.write_tx() as conn:
            result = faces_q.merge_people(
                conn,
                body.source_person_ids,
                body.target_person_id,
                sync_search_threshold=_INLINE_SEARCH_SYNC_LIMIT,
            )
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
            deferred = list(result.get("deferred_search_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    target: PersonSummaryOut = result["target_person"]
    _post_face_mutation(
        db,
        hub,
        background_tasks,
        action="merge_people",
        person_id=target.id,
        changed_asset_ids=changed,
        deferred_asset_ids=deferred,
    )
    return {
        "target_person": target.model_dump(),
        "batch_uuid": result["batch_uuid"],
    }


@router.post("/api/people/undo", response_model=UndoResponse)
def undo_face_action_endpoint(
    request: Request,
    background_tasks: BackgroundTasks,
    body: UndoRequest | None = None,
) -> UndoResponse:
    """Undo the latest (or specified batch_uuid) face/people action bit-for-bit."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    batch_uuid = body.batch_uuid if body is not None else None
    changed: list[int] = []
    deferred: list[int] = []

    try:
        with db.write_tx() as conn:
            result = faces_q.undo_last_face_action(
                conn,
                batch_uuid=batch_uuid,
                sync_search_threshold=_INLINE_SEARCH_SYNC_LIMIT,
            )
            changed = _enqueue_text_embeds(conn, result.changed_asset_ids)
            deferred = list(result.deferred_search_asset_ids)
    except ValueError as exc:
        _raise_for_value_error(exc)

    _post_face_mutation(
        db,
        hub,
        background_tasks,
        action="undo",
        changed_asset_ids=changed,
        deferred_asset_ids=deferred,
    )
    return UndoResponse(
        undone_batch_uuid=result.undone_batch_uuid,
        action_type=result.action_type,
        affected_faces=result.affected_faces,
        affected_people=result.affected_people,
    )


@router.get("/api/people/suggestions", response_model=AllSuggestionsResponse)
def list_all_suggestions_endpoint(
    request: Request,
    entity_type: Annotated[Literal["all", "person", "pet"], Query()] = "all",
    person_id: Annotated[int | None, Query(ge=1)] = None,
    sort: Annotated[Literal["confidence_desc", "confidence_asc", "person"], Query()] = "confidence_desc",
    limit: Annotated[int, Query(ge=1, le=200)] = 60,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AllSuggestionsResponse:
    """List paginated pending face suggestions across all active people/pets."""
    db: Database = request.app.state.db
    resolved_entity_type = None if entity_type == "all" else entity_type
    with db.read_conn() as conn:
        return faces_q.list_all_suggestions(
            conn,
            entity_type=resolved_entity_type,
            person_id=person_id,
            sort=sort,
            limit=limit,
            offset=offset,
        )


@router.post("/api/people/suggestions/confirm")
def confirm_global_suggestions_endpoint(
    request: Request,
    body: GlobalSuggestionsBatchRequest,
    background_tasks: BackgroundTasks,
) -> dict[str, Any]:
    """Confirm selected pending face suggestions across one or more people in one undoable batch."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    deferred: list[int] = []
    try:
        with db.write_tx() as conn:
            result = faces_q.confirm_global_suggestions(
                conn,
                body.face_ids,
                sync_search_threshold=_INLINE_SEARCH_SYNC_LIMIT,
            )
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
            deferred = list(result.get("deferred_search_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    if result["confirmed_count"] > 0:
        _post_face_mutation(
            db,
            hub,
            background_tasks,
            action="confirm_suggestions",
            person_id=(
                result["affected_person_ids"][0]
                if len(result["affected_person_ids"]) == 1
                else None
            ),
            changed_asset_ids=changed,
            deferred_asset_ids=deferred,
        )
    updated_people: list[PersonSummaryOut] = result.get("updated_people", [])
    return {
        "confirmed_count": result["confirmed_count"],
        "confirmed_face_ids": result.get("confirmed_face_ids", []),
        "affected_people_count": result["affected_people_count"],
        "affected_person_ids": result["affected_person_ids"],
        "batch_uuid": result["batch_uuid"],
        "updated_people": [p.model_dump() for p in updated_people],
    }


@router.post("/api/people/suggestions/reject")
def reject_global_suggestions_endpoint(
    request: Request,
    body: GlobalSuggestionsBatchRequest,
    background_tasks: BackgroundTasks,
) -> dict[str, Any]:
    """Reject selected pending face suggestions across one or more people in one undoable batch."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    try:
        with db.write_tx() as conn:
            result = faces_q.reject_global_suggestions(
                conn,
                body.face_ids,
                sync_search_threshold=_INLINE_SEARCH_SYNC_LIMIT,
            )
    except ValueError as exc:
        _raise_for_value_error(exc)

    if result["rejected_count"] > 0:
        _post_face_mutation(
            db,
            hub,
            background_tasks,
            action="reject_suggestions",
            person_id=(
                result["affected_person_ids"][0]
                if len(result["affected_person_ids"]) == 1
                else None
            ),
            changed_asset_ids=[],
            deferred_asset_ids=[],
        )
    updated_people: list[PersonSummaryOut] = result.get("updated_people", [])
    return {
        "rejected_count": result["rejected_count"],
        "rejected_face_ids": result.get("rejected_face_ids", []),
        "affected_people_count": result["affected_people_count"],
        "affected_person_ids": result["affected_person_ids"],
        "batch_uuid": result["batch_uuid"],
        "updated_people": [p.model_dump() for p in updated_people],
    }


@router.post("/api/people/suggestions/confirm-all")
def confirm_all_suggestions_endpoint(
    request: Request,
    background_tasks: BackgroundTasks,
    body: ConfirmAllSuggestionsRequest | None = None,
) -> dict[str, Any]:
    """Confirm all pending face suggestions across all active people/pets in one undoable batch."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    requested_entity_type = body.entity_type if body is not None else "all"
    resolved_entity_type = None if requested_entity_type == "all" else requested_entity_type
    changed: list[int] = []
    deferred: list[int] = []
    try:
        with db.write_tx() as conn:
            result = faces_q.confirm_all_suggestions(
                conn,
                entity_type=resolved_entity_type,
                sync_search_threshold=_INLINE_SEARCH_SYNC_LIMIT,
            )
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
            deferred = list(result.get("deferred_search_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    if result["confirmed_count"] > 0:
        _post_face_mutation(
            db,
            hub,
            background_tasks,
            action="confirm_all_suggestions",
            person_id=None,
            changed_asset_ids=changed,
            deferred_asset_ids=deferred,
        )
    updated_people: list[PersonSummaryOut] = result.get("updated_people", [])
    return {
        "confirmed_count": result["confirmed_count"],
        "affected_people_count": result["affected_people_count"],
        "affected_person_ids": result["affected_person_ids"],
        "batch_uuid": result["batch_uuid"],
        "updated_people": [p.model_dump() for p in updated_people],
    }


def _enqueue_recluster_job(db: Database) -> tuple[int, bool]:
    with db.write_tx() as conn:
        return jobs_q.enqueue_job(
            conn,
            lane="face_cpu",
            job_type="face_cluster",
            dedupe_key="face_cluster:global",
            priority=50,
            payload={},
            run_after_ms=0,
        )


@router.post("/api/people/recluster")
async def recluster_faces_endpoint(
    request: Request,
    sync: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    """Enqueue (or run synchronously with ?sync=true) deterministic Chinese Whispers face clustering."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub

    if sync:
        try:
            from mirrormere.worker.handlers.faces import (
                FACE_CLUSTER_REVISION_KEY,
                run_face_clustering,
            )
        except ImportError as exc:
            raise HTTPException(
                status_code=503,
                detail="Face clustering handler is unavailable",
            ) from exc
        summary = await asyncio.to_thread(run_face_clustering, db, event_hub=hub)
        with db.read_conn() as rconn:
            rev_row = rconn.execute(
                "SELECT value_json FROM app_settings WHERE key = ?",
                (FACE_CLUSTER_REVISION_KEY,),
            ).fetchone()
            if rev_row is not None:
                request.app.state.last_face_cluster_revision = str(rev_row["value_json"])
        return {"status": "completed", "summary": summary}

    job_id, created = await asyncio.to_thread(_enqueue_recluster_job, db)
    return {"status": "queued", "job_id": job_id, "created": created}


@router.get("/api/people/clusters/ignored", response_model=IgnoredClustersResponse)
def list_ignored_clusters_endpoint(
    request: Request,
    entity_type: Annotated[Literal["all", "person", "pet"], Query()] = "all",
    limit: Annotated[int, Query(ge=1, le=500)] = 24,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> IgnoredClustersResponse:
    """Return paginated hidden (ignored) face clusters with sample face portraits."""
    db: Database = request.app.state.db
    resolved_entity_type = None if entity_type == "all" else entity_type
    with db.read_conn() as conn:
        return faces_q.list_ignored_clusters(
            conn,
            entity_type=resolved_entity_type,
            limit=limit,
            offset=offset,
        )


@router.post("/api/people/clusters/{cluster_id}/name")
def name_cluster_endpoint(
    request: Request,
    response: Response,
    cluster_id: int,
    body: ClusterNameRequest,
    background_tasks: BackgroundTasks,
) -> dict[str, Any]:
    """Name an unnamed face cluster as a new person or assign it to an existing person."""
    t_total = time.perf_counter()
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    deferred: list[int] = []
    explicit_entity_type = body.entity_type if "entity_type" in body.model_fields_set else None
    lock_wait_ms = 0.0
    t_tx_body = 0.0
    try:
        with db.write_tx() as conn:
            lock_wait_ms = db.last_write_lock_wait_ms
            t_tx_body = time.perf_counter()
            result = faces_q.name_cluster(
                conn,
                cluster_id,
                name=body.name,
                person_id=body.person_id,
                entity_type=explicit_entity_type,
                sample_face_ids=body.sample_face_ids,
                sync_search_threshold=_INLINE_SEARCH_SYNC_LIMIT,
            )
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
            deferred = list(result.get("deferred_search_asset_ids", []))
        db_tx_ms = (time.perf_counter() - t_tx_body) * 1000.0
    except ValueError as exc:
        _raise_for_value_error(exc)

    person: PersonSummaryOut = result["person"]
    resolved_cluster_id: int | None = result.get("resolved_cluster_id")
    _post_face_mutation(
        db,
        hub,
        background_tasks,
        action="name_cluster",
        person_id=person.id,
        changed_asset_ids=changed,
        deferred_asset_ids=deferred,
    )
    total_ms = (time.perf_counter() - t_total) * 1000.0
    response.headers["Server-Timing"] = (
        f"lock_wait;dur={lock_wait_ms:.1f}, db_tx;dur={db_tx_ms:.1f}, total;dur={total_ms:.1f}"
    )
    logger.info(
        "name_cluster cluster_id=%d resolved_cluster_id=%s person_id=%d faces=%d lock_wait_ms=%.1f db_tx_ms=%.1f total_ms=%.1f deferred_assets=%d",
        cluster_id,
        resolved_cluster_id,
        person.id,
        person.face_count,
        lock_wait_ms,
        db_tx_ms,
        total_ms,
        len(deferred),
    )
    return {
        "person": person.model_dump(),
        "batch_uuid": result["batch_uuid"],
        "cluster_id": cluster_id,
        "resolved_cluster_id": resolved_cluster_id,
    }


@router.post("/api/people/clusters/{cluster_id}/ignore")
def ignore_cluster_endpoint(
    request: Request,
    cluster_id: int,
    body: ClusterIgnoreRequest | None = None,
) -> dict[str, Any]:
    """Ignore an unnamed face cluster as non-faces (reversible via undo)."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    sample_face_ids = body.sample_face_ids if body is not None else None
    try:
        with db.write_tx() as conn:
            result = faces_q.ignore_cluster(
                conn,
                cluster_id,
                sample_face_ids=sample_face_ids,
            )
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    _post_face_mutation(
        db,
        hub,
        None,
        action="ignore_cluster",
        changed_asset_ids=changed,
    )
    return {
        "batch_uuid": result["batch_uuid"],
        "cluster_id": cluster_id,
        "resolved_cluster_id": result.get("resolved_cluster_id"),
    }


@router.post("/api/people/clusters/{cluster_id}/unignore")
def unignore_cluster_endpoint(
    request: Request,
    cluster_id: int,
    body: ClusterUnignoreRequest | None = None,
) -> dict[str, Any]:
    """Restore a hidden (ignored) face cluster back to Unnamed Face Groups (reversible via undo)."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    sample_face_ids = body.sample_face_ids if body is not None else None
    try:
        with db.write_tx() as conn:
            result = faces_q.unignore_cluster(
                conn,
                cluster_id,
                sample_face_ids=sample_face_ids,
            )
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    _post_face_mutation(
        db,
        hub,
        None,
        action="unignore_cluster",
        changed_asset_ids=changed,
    )
    restored_cluster = result.get("cluster")
    return {
        "cluster": restored_cluster.model_dump() if restored_cluster is not None else None,
        "batch_uuid": result["batch_uuid"],
        "cluster_id": cluster_id,
        "resolved_cluster_id": result.get("resolved_cluster_id"),
        "restored_faces": result.get("restored_faces", 0),
    }


# ----------------------------------------------------------------------------
# Individual Person Routes
# ----------------------------------------------------------------------------


@router.get("/api/people/{person_id}", response_model=PersonDetailOut)
def get_person_detail_endpoint(request: Request, person_id: int) -> PersonDetailOut:
    """Return person detail including era prototypes, pending suggestions, and recent faces."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        detail = faces_q.get_person_detail(conn, person_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Person {person_id} not found")
    return detail


@router.get("/api/people/{person_id}/assets", response_model=AssetListResponse)
def get_person_assets_endpoint(
    request: Request,
    person_id: int,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 120,
) -> AssetListResponse:
    """Return keyset-paginated photos featuring this person."""
    db: Database = request.app.state.db
    try:
        with db.read_conn() as conn:
            exists = conn.execute("SELECT 1 FROM people WHERE id = ?", (person_id,)).fetchone()
            if exists is None:
                raise HTTPException(status_code=404, detail=f"Person {person_id} not found")
            return faces_q.get_person_assets(conn, person_id, cursor=cursor, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/api/people/{person_id}", response_model=PersonSummaryOut)
def update_person_endpoint(
    request: Request,
    person_id: int,
    body: PersonUpdateRequest,
    background_tasks: BackgroundTasks,
) -> PersonSummaryOut:
    """Rename a person, toggle favorite, or change cover portrait face."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    deferred: list[int] = []
    try:
        with db.write_tx() as conn:
            result = faces_q.update_person(
                conn,
                person_id,
                body,
                sync_search_threshold=_INLINE_SEARCH_SYNC_LIMIT,
            )
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
            deferred = list(result.get("deferred_search_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    person: PersonSummaryOut = result["person"]
    _post_face_mutation(
        db,
        hub,
        background_tasks,
        action="update_person",
        person_id=person.id,
        changed_asset_ids=changed,
        deferred_asset_ids=deferred,
    )
    return person


@router.post("/api/people/{person_id}/split")
def split_person_endpoint(
    request: Request,
    person_id: int,
    body: PersonSplitRequest,
    background_tasks: BackgroundTasks,
) -> dict[str, Any]:
    """Split selected faces out of a person (optionally into a new person + negative constraint)."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    deferred: list[int] = []
    try:
        with db.write_tx() as conn:
            result = faces_q.split_person_faces(
                conn,
                person_id,
                body.face_ids,
                new_person_name=body.new_person_name,
                add_negative_constraint=body.add_negative_constraint,
                sync_search_threshold=_INLINE_SEARCH_SYNC_LIMIT,
            )
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
            deferred = list(result.get("deferred_search_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    new_person: PersonSummaryOut | None = result.get("new_person")
    _post_face_mutation(
        db,
        hub,
        background_tasks,
        action="split_person",
        person_id=new_person.id if new_person is not None else person_id,
        changed_asset_ids=changed,
        deferred_asset_ids=deferred,
    )
    return {
        "new_person": new_person.model_dump() if new_person is not None else None,
        "batch_uuid": result["batch_uuid"],
    }


@router.post("/api/people/{person_id}/prototypes/pin", response_model=PersonDetailOut)
def pin_person_exemplar_endpoint(
    request: Request,
    person_id: int,
    body: FacePinRequest,
) -> PersonDetailOut:
    """Pin a face as an era exemplar prototype (and optionally set as cover portrait)."""
    db: Database = request.app.state.db
    try:
        with db.write_tx() as conn:
            result = faces_q.pin_person_exemplar(
                conn,
                person_id,
                body.face_id,
                set_as_cover=body.set_as_cover,
            )
    except ValueError as exc:
        _raise_for_value_error(exc)
    return result["person"]


@router.post("/api/people/{person_id}/suggestions/confirm")
def confirm_person_suggestions_endpoint(
    request: Request,
    person_id: int,
    background_tasks: BackgroundTasks,
    body: PersonSuggestionsBatchRequest | None = None,
) -> dict[str, Any]:
    """Confirm selected (or all, when face_ids omitted) pending suggestions in one atomic undoable batch."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    face_ids = body.face_ids if body is not None else None
    changed: list[int] = []
    deferred: list[int] = []
    try:
        with db.write_tx() as conn:
            result = faces_q.confirm_person_suggestions(
                conn,
                person_id,
                face_ids=face_ids,
                sync_search_threshold=_INLINE_SEARCH_SYNC_LIMIT,
            )
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
            deferred = list(result.get("deferred_search_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    if result["confirmed_count"] > 0:
        _post_face_mutation(
            db,
            hub,
            background_tasks,
            action="confirm_suggestions" if face_ids is not None else "confirm_all_suggestions",
            person_id=person_id,
            changed_asset_ids=changed,
            deferred_asset_ids=deferred,
        )
    person_out = result.get("person")
    return {
        "confirmed_count": result["confirmed_count"],
        "confirmed_face_ids": result.get("confirmed_face_ids", []),
        "batch_uuid": result["batch_uuid"],
        "person": person_out.model_dump() if person_out is not None else None,
    }


@router.post("/api/people/{person_id}/suggestions/reject")
def reject_person_suggestions_endpoint(
    request: Request,
    person_id: int,
    background_tasks: BackgroundTasks,
    body: PersonSuggestionsBatchRequest | None = None,
) -> dict[str, Any]:
    """Reject selected (or all, when face_ids omitted) pending suggestions with negative constraints & undo."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    face_ids = body.face_ids if body is not None else None
    try:
        with db.write_tx() as conn:
            result = faces_q.reject_person_suggestions(
                conn,
                person_id,
                face_ids=face_ids,
                sync_search_threshold=_INLINE_SEARCH_SYNC_LIMIT,
            )
    except ValueError as exc:
        _raise_for_value_error(exc)

    if result["rejected_count"] > 0:
        _post_face_mutation(
            db,
            hub,
            background_tasks,
            action="reject_suggestions" if face_ids is not None else "reject_all_suggestions",
            person_id=person_id,
            changed_asset_ids=[],
            deferred_asset_ids=[],
        )
    person_out = result.get("person")
    return {
        "rejected_count": result["rejected_count"],
        "rejected_face_ids": result.get("rejected_face_ids", []),
        "batch_uuid": result["batch_uuid"],
        "person": person_out.model_dump() if person_out is not None else None,
    }


@router.post("/api/people/{person_id}/suggestions/confirm-all")
def confirm_all_person_suggestions_endpoint(
    request: Request,
    person_id: int,
    background_tasks: BackgroundTasks,
) -> dict[str, Any]:
    """Confirm all pending face suggestions for a person in one atomic undoable batch."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    deferred: list[int] = []
    try:
        with db.write_tx() as conn:
            result = faces_q.confirm_all_person_suggestions(
                conn,
                person_id,
                sync_search_threshold=_INLINE_SEARCH_SYNC_LIMIT,
            )
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
            deferred = list(result.get("deferred_search_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    if result["confirmed_count"] > 0:
        _post_face_mutation(
            db,
            hub,
            background_tasks,
            action="confirm_all_suggestions",
            person_id=person_id,
            changed_asset_ids=changed,
            deferred_asset_ids=deferred,
        )
    person_out = result.get("person")
    return {
        "confirmed_count": result["confirmed_count"],
        "confirmed_face_ids": result.get("confirmed_face_ids", []),
        "batch_uuid": result["batch_uuid"],
        "person": person_out.model_dump() if person_out is not None else None,
    }


# ----------------------------------------------------------------------------
# Asset Faces & Individual Face HITL Actions
# ----------------------------------------------------------------------------


@router.get("/api/assets/{asset_id}/faces")
def list_asset_faces_endpoint(request: Request, asset_id: int) -> dict[str, list[FaceDetectionOut]]:
    """Return all face detections on an asset for the Loupe face bounding-box overlay."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        exists = conn.execute("SELECT 1 FROM assets WHERE id = ?", (asset_id,)).fetchone()
        if exists is None:
            raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")
        faces = faces_q.list_asset_faces(conn, asset_id)
    return {"faces": faces}


@router.post("/api/faces/{face_id}/assign")
def assign_face_endpoint(
    request: Request,
    face_id: int,
    body: FaceAssignRequest,
) -> dict[str, Any]:
    """Assign an individual face to an existing person or create a new named person."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    explicit_entity_type = body.entity_type if "entity_type" in body.model_fields_set else None
    try:
        with db.write_tx() as conn:
            result = faces_q.assign_face(
                conn,
                face_id,
                person_id=body.person_id,
                new_person_name=body.new_person_name,
                entity_type=explicit_entity_type,
            )
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    face_out: FaceDetectionOut = result["face"]
    _post_face_mutation(
        db,
        hub,
        None,
        action="assign_face",
        person_id=face_out.person_id,
        changed_asset_ids=changed,
    )
    return {
        "face": face_out.model_dump(),
        "batch_uuid": result["batch_uuid"],
    }


@router.post("/api/faces/{face_id}/confirm")
def confirm_face_endpoint(request: Request, face_id: int) -> dict[str, Any]:
    """Confirm a face's suggested or auto-assigned person identity."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    try:
        with db.write_tx() as conn:
            result = faces_q.confirm_face_suggestion(conn, face_id)
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    face_out: FaceDetectionOut = result["face"]
    _post_face_mutation(
        db,
        hub,
        None,
        action="confirm_face",
        person_id=face_out.person_id,
        changed_asset_ids=changed,
    )
    return {
        "face": face_out.model_dump(),
        "batch_uuid": result["batch_uuid"],
    }


@router.post("/api/faces/{face_id}/reject")
def reject_face_endpoint(
    request: Request,
    face_id: int,
    body: FaceRejectRequest | None = None,
) -> dict[str, Any]:
    """Reject a face assignment/suggestion ('Not This Person') and persist permanent negative constraint."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    person_id = body.person_id if body is not None else None
    changed: list[int] = []
    try:
        with db.write_tx() as conn:
            result = faces_q.reject_face(conn, face_id, person_id=person_id)
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    face_out: FaceDetectionOut = result["face"]
    _post_face_mutation(
        db,
        hub,
        None,
        action="reject_face",
        person_id=person_id,
        changed_asset_ids=changed,
    )
    return {
        "face": face_out.model_dump(),
        "batch_uuid": result["batch_uuid"],
    }


@router.post("/api/faces/{face_id}/ignore")
def ignore_face_endpoint(request: Request, face_id: int) -> dict[str, Any]:
    """Mark a detection as ignored_non_face (hidden from Loupe overlay & clustering)."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    try:
        with db.write_tx() as conn:
            result = faces_q.ignore_face(conn, face_id)
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    face_out: FaceDetectionOut = result["face"]
    _post_face_mutation(
        db,
        hub,
        None,
        action="ignore_face",
        changed_asset_ids=changed,
    )
    return {
        "face": face_out.model_dump(),
        "batch_uuid": result["batch_uuid"],
    }
