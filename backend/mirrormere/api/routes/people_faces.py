"""Deterministic People, Face Clusters, Face HITL actions & transactional Undo endpoints."""

from __future__ import annotations

import asyncio
import sqlite3
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request

from mirrormere.api.events import EventHub
from mirrormere.db.connection import Database
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.models import (
    AssetListResponse,
    ClusterNameRequest,
    FaceAssignRequest,
    FaceDetectionOut,
    FacePinRequest,
    FaceRejectRequest,
    PeopleOverviewResponse,
    PersonDetailOut,
    PersonMergeRequest,
    PersonSplitRequest,
    PersonSummaryOut,
    PersonUpdateRequest,
    UndoRequest,
    UndoResponse,
)

router = APIRouter(tags=["people-faces"])


def _raise_for_value_error(exc: ValueError) -> None:
    msg = str(exc)
    if "not found" in msg.lower():
        raise HTTPException(status_code=404, detail=msg) from exc
    raise HTTPException(status_code=400, detail=msg) from exc


def _enqueue_text_embeds(conn: sqlite3.Connection, changed_asset_ids: list[int]) -> list[int]:
    unique_ids = list(dict.fromkeys(int(aid) for aid in changed_asset_ids))
    for aid in unique_ids:
        jobs_q.enqueue_job(
            conn,
            lane="ingest_fast",
            job_type="text_embed",
            dedupe_key=f"text_embed:{aid}",
            priority=80,
            asset_id=aid,
            payload={"asset_id": aid},
        )
    return unique_ids


def _emit_assets_updated(hub: EventHub, asset_ids: list[int]) -> None:
    for aid in asset_ids:
        hub.publish("asset_updated", {"id": aid, "asset_id": aid})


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
def merge_people_endpoint(request: Request, body: PersonMergeRequest) -> dict[str, Any]:
    """Atomically merge source people into target person with grouped undo snapshot."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    try:
        with db.write_tx() as conn:
            result = faces_q.merge_people(
                conn,
                body.source_person_ids,
                body.target_person_id,
            )
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    _emit_assets_updated(hub, changed)
    target: PersonSummaryOut = result["target_person"]
    return {
        "target_person": target.model_dump(),
        "batch_uuid": result["batch_uuid"],
    }


@router.post("/api/people/undo", response_model=UndoResponse)
def undo_face_action_endpoint(
    request: Request,
    body: UndoRequest | None = None,
) -> UndoResponse:
    """Undo the latest (or specified batch_uuid) face/people action bit-for-bit."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    batch_uuid = body.batch_uuid if body is not None else None
    changed: list[int] = []

    try:
        with db.write_tx() as conn:
            result = faces_q.undo_last_face_action(conn, batch_uuid=batch_uuid)
            changed = _enqueue_text_embeds(conn, result.changed_asset_ids)
    except ValueError as exc:
        _raise_for_value_error(exc)

    _emit_assets_updated(hub, changed)
    return UndoResponse(
        undone_batch_uuid=result.undone_batch_uuid,
        action_type=result.action_type,
        affected_faces=result.affected_faces,
        affected_people=result.affected_people,
    )


@router.post("/api/people/recluster")
async def recluster_faces_endpoint(
    request: Request,
    sync: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    """Enqueue (or run synchronously with ?sync=true) deterministic Chinese Whispers face clustering."""
    db: Database = request.app.state.db

    if sync:
        try:
            from mirrormere.worker.handlers.faces import run_face_clustering
        except ImportError as exc:
            raise HTTPException(
                status_code=503,
                detail="Face clustering handler is unavailable",
            ) from exc
        summary = await asyncio.to_thread(run_face_clustering, db)
        return {"status": "completed", "summary": summary}

    with db.write_tx() as conn:
        job_id, created = jobs_q.enqueue_job(
            conn,
            lane="face_cpu",
            job_type="face_cluster",
            dedupe_key="face_cluster:global",
            priority=50,
            payload={},
        )
    return {"status": "queued", "job_id": job_id, "created": created}


@router.post("/api/people/clusters/{cluster_id}/name")
def name_cluster_endpoint(
    request: Request,
    cluster_id: int,
    body: ClusterNameRequest,
) -> dict[str, Any]:
    """Name an unnamed face cluster as a new person or assign it to an existing person."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    explicit_entity_type = body.entity_type if "entity_type" in body.model_fields_set else None
    try:
        with db.write_tx() as conn:
            result = faces_q.name_cluster(
                conn,
                cluster_id,
                name=body.name,
                person_id=body.person_id,
                entity_type=explicit_entity_type,
            )
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    _emit_assets_updated(hub, changed)
    person: PersonSummaryOut = result["person"]
    return {
        "person": person.model_dump(),
        "batch_uuid": result["batch_uuid"],
    }


@router.post("/api/people/clusters/{cluster_id}/ignore")
def ignore_cluster_endpoint(request: Request, cluster_id: int) -> dict[str, Any]:
    """Ignore an unnamed face cluster as non-faces (reversible via undo)."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    try:
        with db.write_tx() as conn:
            result = faces_q.ignore_cluster(conn, cluster_id)
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    _emit_assets_updated(hub, changed)
    return {"batch_uuid": result["batch_uuid"]}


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
) -> PersonSummaryOut:
    """Rename a person, toggle favorite, or change cover portrait face."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    try:
        with db.write_tx() as conn:
            result = faces_q.update_person(conn, person_id, body)
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    _emit_assets_updated(hub, changed)
    return result["person"]


@router.post("/api/people/{person_id}/split")
def split_person_endpoint(
    request: Request,
    person_id: int,
    body: PersonSplitRequest,
) -> dict[str, Any]:
    """Split selected faces out of a person (optionally into a new person + negative constraint)."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    try:
        with db.write_tx() as conn:
            result = faces_q.split_person_faces(
                conn,
                person_id,
                body.face_ids,
                new_person_name=body.new_person_name,
                add_negative_constraint=body.add_negative_constraint,
            )
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    _emit_assets_updated(hub, changed)
    new_person: PersonSummaryOut | None = result.get("new_person")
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


@router.post("/api/people/{person_id}/suggestions/confirm-all")
def confirm_all_person_suggestions_endpoint(
    request: Request,
    person_id: int,
) -> dict[str, Any]:
    """Confirm all pending face suggestions for a person in one atomic undoable batch."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    changed: list[int] = []
    try:
        with db.write_tx() as conn:
            result = faces_q.confirm_all_person_suggestions(conn, person_id)
            changed = _enqueue_text_embeds(conn, result.get("changed_asset_ids", []))
    except ValueError as exc:
        _raise_for_value_error(exc)

    _emit_assets_updated(hub, changed)
    return {
        "confirmed_count": result["confirmed_count"],
        "batch_uuid": result["batch_uuid"],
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

    _emit_assets_updated(hub, changed)
    face_out: FaceDetectionOut = result["face"]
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

    _emit_assets_updated(hub, changed)
    face_out: FaceDetectionOut = result["face"]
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

    _emit_assets_updated(hub, changed)
    face_out: FaceDetectionOut = result["face"]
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

    _emit_assets_updated(hub, changed)
    face_out: FaceDetectionOut = result["face"]
    return {
        "face": face_out.model_dump(),
        "batch_uuid": result["batch_uuid"],
    }
