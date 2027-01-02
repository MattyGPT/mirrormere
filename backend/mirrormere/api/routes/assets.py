"""Asset timeline, detail, bucket, and rating/flag/caption mutation endpoints."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from mirrormere.api.events import EventHub
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import visual_search as visual_q
from mirrormere.models import (
    AssetDetail,
    AssetListResponse,
    AssetUpdateRequest,
    DeleteAssetRequest,
    DeleteAssetResponse,
    FlagValue,
    MediaType,
    SimilarAssetsResponse,
    TimelineBucketsResponse,
)
from mirrormere.worker.handlers.inbox_filer import _trash_file_xdg

router = APIRouter(prefix="/api/assets", tags=["assets"])


class BatchAssetPatchRequest(BaseModel):
    asset_ids: list[int] = Field(..., min_length=1, max_length=10_000)
    rating: int | None = Field(default=None, ge=0, le=5)
    flag: FlagValue | None = None


class BatchAssetPatchResponse(BaseModel):
    updated_ids: list[int] = Field(default_factory=list)
    updated_count: int = 0
    rating: int | None = None
    flag: FlagValue | None = None


class AssetIdsResponse(BaseModel):
    asset_ids: list[int] = Field(default_factory=list)
    total_count: int = 0
    truncated: bool = False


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


def parse_bbox_param(raw: str | None) -> tuple[float, float, float, float] | None:
    """Parse a 'min_lat,max_lat,min_lon,max_lon' query string into a validated 4-float tuple."""
    if raw is None or not raw.strip():
        return None
    parts = [token.strip() for token in raw.split(",")]
    if len(parts) != 4 or any(not p for p in parts):
        raise HTTPException(
            status_code=422,
            detail=(
                f"Invalid bbox parameter: {raw!r} "
                "(expected 4 comma-separated floats: min_lat,max_lat,min_lon,max_lon)"
            ),
        )
    try:
        min_lat, max_lat, min_lon, max_lon = (float(p) for p in parts)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Invalid bbox parameter: {raw!r} "
                "(expected 4 comma-separated floats: min_lat,max_lat,min_lon,max_lon)"
            ),
        ) from exc

    coords = (min_lat, max_lat, min_lon, max_lon)
    if not all(math.isfinite(v) for v in coords):
        raise HTTPException(
            status_code=422,
            detail=f"Invalid bbox parameter: {raw!r} (coordinates must be finite numbers)",
        )
    if not (-90.0 <= min_lat <= 90.0 and -90.0 <= max_lat <= 90.0):
        raise HTTPException(
            status_code=422,
            detail=f"Invalid bbox parameter: {raw!r} (latitudes must be within [-90, 90])",
        )
    if not (-180.0 <= min_lon <= 180.0 and -180.0 <= max_lon <= 180.0):
        raise HTTPException(
            status_code=422,
            detail=f"Invalid bbox parameter: {raw!r} (longitudes must be within [-180, 180])",
        )
    if min_lat > max_lat:
        min_lat, max_lat = max_lat, min_lat
    if min_lon > max_lon:
        min_lon, max_lon = max_lon, min_lon
    return (min_lat, max_lat, min_lon, max_lon)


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
    min_aesthetic: Annotated[float | None, Query(ge=0.0, le=10.0)] = None,
    exclude_blinks: Annotated[bool, Query()] = False,
    exclude_clutter: Annotated[bool, Query()] = False,
    bbox: Annotated[str | None, Query()] = None,
) -> AssetListResponse:
    """Return keyset-paginated timeline assets ordered newest-first."""
    parsed_person_ids = parse_person_ids_param(person_ids)
    parsed_bbox = parse_bbox_param(bbox)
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
                min_aesthetic=min_aesthetic,
                exclude_blinks=exclude_blinks,
                exclude_clutter=exclude_clutter,
                bbox=parsed_bbox,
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


@router.get("/ids", response_model=AssetIdsResponse)
def list_asset_ids_endpoint(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=10_000)] = 10_000,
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
    min_aesthetic: Annotated[float | None, Query(ge=0.0, le=10.0)] = None,
    exclude_blinks: Annotated[bool, Query()] = False,
    exclude_clutter: Annotated[bool, Query()] = False,
    bbox: Annotated[str | None, Query()] = None,
    folder_path: Annotated[str | None, Query()] = None,
    include_subfolders: Annotated[bool, Query()] = True,
    collection_id: Annotated[int | None, Query()] = None,
) -> AssetIdsResponse:
    """Return up to 10,000 filtered asset IDs without 80/120 page truncation."""
    parsed_person_ids = parse_person_ids_param(person_ids)
    parsed_bbox = parse_bbox_param(bbox)
    db: Database = request.app.state.db
    try:
        with db.read_conn() as conn:
            ids, total_count, truncated = assets_q.list_asset_ids(
                conn,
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
                min_aesthetic=min_aesthetic,
                exclude_blinks=exclude_blinks,
                exclude_clutter=exclude_clutter,
                bbox=parsed_bbox,
                folder_path=folder_path,
                include_subfolders=include_subfolders,
                collection_id=collection_id,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return AssetIdsResponse(asset_ids=ids, total_count=total_count, truncated=truncated)


@router.patch("/batch", response_model=BatchAssetPatchResponse)
def batch_patch_assets_endpoint(
    request: Request,
    payload: BatchAssetPatchRequest,
) -> BatchAssetPatchResponse:
    """Batch-update rating and/or flag across many assets in a single SQLite write transaction."""
    if payload.rating is None and payload.flag is None:
        raise HTTPException(
            status_code=400,
            detail="Provide at least one of 'rating' or 'flag' to update",
        )
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    try:
        with db.write_tx() as conn:
            updated_ids = assets_q.batch_patch_assets(
                conn,
                payload.asset_ids,
                rating=payload.rating,
                flag=payload.flag,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if updated_ids:
        hub.publish(
            "asset_updated",
            {
                "batch": True,
                "asset_ids": updated_ids,
                "rating": payload.rating,
                "flag": payload.flag,
            },
        )
    return BatchAssetPatchResponse(
        updated_ids=updated_ids,
        updated_count=len(updated_ids),
        rating=payload.rating,
        flag=payload.flag,
    )


@router.get("/{asset_id}/similar", response_model=SimilarAssetsResponse)
def similar_assets_endpoint(
    request: Request,
    asset_id: int,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    exclude_same_day: Annotated[bool, Query()] = False,
    library_id: Annotated[int | None, Query()] = None,
) -> SimilarAssetsResponse:
    """Return visually similar active assets via 512-d cosine similarity."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        exists = conn.execute("SELECT id FROM assets WHERE id = ?", (asset_id,)).fetchone()
        if exists is None:
            raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")
        return visual_q.find_visually_similar(
            conn,
            asset_id,
            limit=limit,
            exclude_same_day=exclude_same_day,
            library_id=library_id,
        )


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


@router.post("/{asset_id}/delete", response_model=DeleteAssetResponse)
def delete_asset_endpoint(
    request: Request,
    asset_id: int,
    payload: DeleteAssetRequest,
) -> DeleteAssetResponse:
    """Delete an asset (and optional Live Photo companion) from disk via Trash or unlink."""
    if not payload.confirm:
        raise HTTPException(
            status_code=400,
            detail="Explicit confirm=true is required to delete an asset from disk",
        )

    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub

    with db.read_conn() as conn:
        ctx = assets_q.get_asset_deletion_context(
            conn,
            asset_id,
            include_paired_files=payload.include_paired_files,
        )

    if ctx is None:
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")

    targets = [ctx["primary"], *ctx["companions"]]
    target_ids = {int(item["id"]) for item in targets}
    survivor_ids = list(dict.fromkeys(int(sid) for sid in payload.survivor_asset_ids))

    # DeletionCheck invariant: survivors must be strictly disjoint from targets
    if survivor_ids and not target_ids.isdisjoint(survivor_ids):
        raise HTTPException(
            status_code=409,
            detail="Refusing to delete: survivor asset overlaps with deletion target",
        )

    def _verify_file_unchanged(item: dict, path: Path, label: str) -> None:
        if not path.is_file():
            raise HTTPException(
                status_code=409,
                detail=f"Refusing to delete: {label} '{path.name}' is no longer present on disk",
            )
        st = path.stat()
        expected_size = item.get("file_size")
        expected_mtime = item.get("mtime_ns")
        if expected_size is not None and int(st.st_size) != int(expected_size):
            raise HTTPException(
                status_code=409,
                detail=f"Refusing to delete: {label} '{path.name}' changed size on disk since last scan",
            )
        if expected_mtime is not None and int(st.st_mtime_ns) != int(expected_mtime):
            raise HTTPException(
                status_code=409,
                detail=f"Refusing to delete: {label} '{path.name}' was modified on disk since last scan",
            )

    resolved_targets: list[tuple[dict, Path]] = []
    for item in targets:
        lib_root = Path(str(item["library_root_path"])).resolve()
        source_path = (lib_root / str(item["rel_path"])).resolve()
        if not source_path.is_relative_to(lib_root):
            raise HTTPException(
                status_code=400,
                detail="Asset path escapes its library root",
            )
        if source_path.is_dir():
            raise HTTPException(
                status_code=400,
                detail="Refusing to delete a directory path",
            )
        if payload.verify_unchanged or survivor_ids:
            _verify_file_unchanged(item, source_path, "target")
        resolved_targets.append((item, source_path))

    # Re-validate every retained survivor on disk before touching a single target file
    if survivor_ids:
        with db.read_conn() as conn:
            ph = ",".join("?" for _ in survivor_ids)
            surv_rows = conn.execute(
                f"""
                SELECT a.id, a.rel_path, a.file_size, a.mtime_ns, a.status,
                       l.root_path AS library_root_path
                FROM assets a
                JOIN libraries l ON l.id = a.library_id
                WHERE a.id IN ({ph})
                """,
                survivor_ids,
            ).fetchall()
        surv_by_id = {int(r["id"]): dict(r) for r in surv_rows}
        for sid in survivor_ids:
            s_item = surv_by_id.get(sid)
            if s_item is None or str(s_item.get("status") or "") != "active":
                raise HTTPException(
                    status_code=409,
                    detail=f"Refusing to delete: retained survivor asset {sid} is not active",
                )
            s_root = Path(str(s_item["library_root_path"])).resolve()
            s_path = (s_root / str(s_item["rel_path"])).resolve()
            if not s_path.is_relative_to(s_root):
                raise HTTPException(
                    status_code=409,
                    detail=f"Refusing to delete: retained survivor asset {sid} path is invalid",
                )
            _verify_file_unchanged(s_item, s_path, "retained survivor")

    trash_fn = getattr(request.app.state, "asset_trash_fn", None)
    trash_dir = getattr(request.app.state, "asset_trash_dir", None)

    deleted_paths: list[str] = []
    trash_paths: list[str] = []
    deleted_items: list[dict] = []
    primary_missing = False

    for idx, (item, source_path) in enumerate(resolved_targets):
        trash_path = ""
        if source_path.exists():
            try:
                if payload.mode == "permanent":
                    source_path.unlink()
                else:
                    trash_path = _trash_file_xdg(
                        source_path,
                        trash_fn=trash_fn,
                        trash_dir=trash_dir,
                    )
            except OSError as exc:
                raise HTTPException(
                    status_code=500,
                    detail=f"Failed to delete {source_path.name} from disk: {exc}",
                ) from exc
            deleted_paths.append(str(source_path))
            if trash_path:
                trash_paths.append(trash_path)
        elif idx == 0:
            primary_missing = True

        deleted_items.append(
            {
                "asset_id": int(item["id"]),
                "library_id": int(item["library_id"]),
                "rel_path": str(item["rel_path"]),
                "library_role": str(item["library_role"]),
                "trash_path": trash_path,
            }
        )

    with db.write_tx() as conn:
        deleted_ids = assets_q.mark_assets_deleted(conn, deleted_items=deleted_items)

    hub.publish(
        "asset_deleted",
        {
            "id": int(asset_id),
            "asset_id": int(asset_id),
            "deleted_asset_ids": deleted_ids,
            "library_id": int(ctx["primary"]["library_id"]),
            "mode": payload.mode,
        },
    )

    return DeleteAssetResponse(
        asset_id=int(asset_id),
        deleted_asset_ids=deleted_ids,
        mode=payload.mode,
        deleted_paths=deleted_paths,
        trash_paths=trash_paths,
        already_missing=primary_missing,
    )
