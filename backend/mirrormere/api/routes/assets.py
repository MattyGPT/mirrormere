"""Asset timeline, detail, bucket, and rating/flag/caption mutation endpoints."""

from __future__ import annotations

import math
import shutil
from contextlib import suppress
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from mirrormere.api.events import EventHub
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import folders as folders_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import visual_search as visual_q
from mirrormere.models import (
    AssetDetail,
    AssetListResponse,
    AssetUpdateRequest,
    BatchDeleteAssetsRequest,
    BatchDeleteAssetsResponse,
    BatchDeleteFailedItem,
    BatchDeletePreviewRequest,
    BatchDeletePreviewResponse,
    DeleteAssetRequest,
    DeleteAssetResponse,
    FlagValue,
    MediaType,
    SimilarAssetsResponse,
    TimelineBucketsResponse,
)
from mirrormere.worker.handlers.folder_mover import (
    _discover_db_sidecars_for_asset,
    _discover_disk_sidecars_for_asset,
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


def _chunked(seq: list[int], size: int = 400) -> list[list[int]]:
    return [seq[i : i + size] for i in range(0, len(seq), size)]


def _resolve_batch_delete_plan(
    conn,
    payload: BatchDeletePreviewRequest,
) -> dict[str, object]:
    """Resolve primary assets, companions, and safe-to-delete sidecars for batch deletion."""
    primary_rows: list[dict] = []
    if payload.rejected_only and not payload.asset_ids:
        clauses: list[str] = [
            "a.status = 'active'",
            "a.primary_asset_id IS NULL",
            "a.flag = 'reject'",
        ]
        params: list[object] = []
        if payload.library_id is not None:
            clauses.append("a.library_id = ?")
            params.append(int(payload.library_id))
        if payload.folder_path is not None and payload.folder_path.strip():
            norm_path = folders_q.normalize_folder_path(payload.folder_path)
            if norm_path:
                prefix = f"{norm_path}/"
                upper_bound = f"{norm_path}0"
                clauses.append("a.rel_path >= ? AND a.rel_path < ?")
                params.extend([prefix, upper_bound])
                if not payload.include_subfolders:
                    clauses.append("instr(substr(a.rel_path, ?), '/') = 0")
                    params.append(len(prefix) + 1)
        elif payload.folder_path is not None and not payload.include_subfolders:
            clauses.append("instr(a.rel_path, '/') = 0")
        if payload.year is not None:
            clauses.append("a.captured_year = ?")
            params.append(int(payload.year))
        if payload.month is not None:
            clauses.append("a.captured_month = ?")
            params.append(int(payload.month))
        if payload.q is not None and payload.q.strip():
            fts_expr = assets_q.sanitize_fts_query(payload.q)
            if fts_expr:
                clauses.append(
                    "a.id IN (SELECT rowid FROM fts_assets WHERE fts_assets MATCH ?)"
                )
                params.append(fts_expr)

        where_sql = " AND ".join(clauses)
        rows = conn.execute(
            f"""
            SELECT
                a.id, a.library_id, a.rel_path, a.dir_path, a.filename, a.stem,
                a.media_type, a.is_raw, a.flag, a.status, a.file_size,
                l.root_path AS library_root_path, l.role AS library_role
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE {where_sql}
            ORDER BY a.captured_at_utc DESC, a.id DESC
            LIMIT 10000
            """,
            params,
        ).fetchall()
        primary_rows = [dict(r) for r in rows]
    else:
        unique_ids = list(dict.fromkeys(int(aid) for aid in payload.asset_ids if int(aid) > 0))
        if unique_ids:
            by_id: dict[int, dict] = {}
            for chunk in _chunked(unique_ids):
                ph = ",".join("?" for _ in chunk)
                flag_clause = " AND a.flag = 'reject'" if payload.rejected_only else ""
                rows = conn.execute(
                    f"""
                    SELECT
                        a.id, a.library_id, a.rel_path, a.dir_path, a.filename, a.stem,
                        a.media_type, a.is_raw, a.flag, a.status, a.file_size,
                        l.root_path AS library_root_path, l.role AS library_role
                    FROM assets a
                    JOIN libraries l ON l.id = a.library_id
                    WHERE a.id IN ({ph}) AND a.status != 'ignored'{flag_clause}
                    """,
                    chunk,
                ).fetchall()
                for r in rows:
                    by_id[int(r["id"])] = dict(r)
            primary_rows = [by_id[aid] for aid in unique_ids if aid in by_id]

    primary_id_set = {int(r["id"]) for r in primary_rows}
    companion_rows: list[dict] = []
    if payload.include_paired_files and primary_rows:
        for chunk in _chunked(list(primary_id_set)):
            ph = ",".join("?" for _ in chunk)
            comp = conn.execute(
                f"""
                SELECT
                    a.id, a.library_id, a.rel_path, a.dir_path, a.filename, a.stem,
                    a.media_type, a.is_raw, a.status, a.file_size, a.primary_asset_id,
                    l.root_path AS library_root_path, l.role AS library_role
                FROM assets a
                JOIN libraries l ON l.id = a.library_id
                WHERE a.primary_asset_id IN ({ph})
                  AND a.status != 'ignored'
                ORDER BY a.id ASC
                """,
                chunk,
            ).fetchall()
            for r in comp:
                cid = int(r["id"])
                if cid not in primary_id_set:
                    companion_rows.append(dict(r))

    all_targets = [*primary_rows, *companion_rows]
    all_target_ids = {int(r["id"]) for r in all_targets}

    # Pre-check which (library_id, dir_path, lower(stem)) keys still have a surviving active
    # asset on disk so we NEVER delete a shared stem-matched sidecar (e.g. IMG_001.xmp) when
    # a paired JPEG survives deletion of the RAW (or vice versa).
    surviving_stem_keys: set[tuple[int, str, str]] = set()
    if payload.include_sidecars and all_targets:
        by_lib_dir: dict[tuple[int, str], set[str]] = {}
        for item in all_targets:
            stem_low = str(item.get("stem") or Path(str(item["filename"])).stem).lower()
            by_lib_dir.setdefault(
                (int(item["library_id"]), str(item.get("dir_path") or "")),
                set(),
            ).add(stem_low)
        for (lib_id, dir_path), stems in by_lib_dir.items():
            stem_list = list(stems)
            for i in range(0, len(stem_list), 400):
                chunk_stems = stem_list[i : i + 400]
                ph = ",".join("?" for _ in chunk_stems)
                peer_rows = conn.execute(
                    f"""
                    SELECT id, LOWER(stem) AS stem_low
                    FROM assets
                    WHERE library_id = ?
                      AND dir_path = ?
                      AND status != 'ignored'
                      AND LOWER(stem) IN ({ph})
                    """,
                    [lib_id, dir_path, *chunk_stems],
                ).fetchall()
                for pr in peer_rows:
                    if int(pr["id"]) not in all_target_ids:
                        surviving_stem_keys.add((lib_id, dir_path, str(pr["stem_low"])))

    target_entries: list[dict[str, object]] = []
    claimed_sidecar_paths: set[Path] = set()
    total_bytes = 0
    total_sidecars = 0

    for item in all_targets:
        lib_root = Path(str(item["library_root_path"])).resolve()
        source_path = (lib_root / str(item["rel_path"])).resolve()
        valid_path = source_path.is_relative_to(lib_root) and not source_path.is_dir()

        item_bytes = 0
        if valid_path and source_path.is_file():
            with suppress(OSError):
                item_bytes = int(source_path.stat().st_size)
        elif item.get("file_size"):
            item_bytes = int(item["file_size"])
        total_bytes += item_bytes

        sidecars = []
        if payload.include_sidecars and valid_path:
            stem_str = str(item.get("stem") or Path(str(item["filename"])).stem)
            stem_key = (
                int(item["library_id"]),
                str(item.get("dir_path") or ""),
                stem_str.lower(),
            )
            has_surviving_peer = stem_key in surviving_stem_keys

            discovered = [
                *_discover_db_sidecars_for_asset(
                    conn,
                    asset_id=int(item["id"]),
                    source_root=lib_root,
                    filename=str(item["filename"]),
                    stem=stem_str,
                    claimed_paths=claimed_sidecar_paths,
                ),
                *_discover_disk_sidecars_for_asset(
                    asset_id=int(item["id"]),
                    library_id=int(item["library_id"]),
                    source_root=lib_root,
                    source_path=source_path,
                    filename=str(item["filename"]),
                    stem=stem_str,
                    claimed_paths=claimed_sidecar_paths,
                ),
            ]
            for sc in discovered:
                # Only delete stem-matched sidecars when no surviving peer shares that stem
                if sc.match_style == "stem" and has_surviving_peer:
                    continue
                sidecars.append(sc)
                if sc.abs_path.is_file():
                    with suppress(OSError):
                        total_bytes += int(sc.abs_path.stat().st_size)
            total_sidecars += len(sidecars)

        target_entries.append(
            {
                "item": item,
                "source_path": source_path,
                "valid_path": valid_path,
                "item_bytes": item_bytes,
                "sidecars": sidecars,
            }
        )

    raw_count = sum(1 for r in primary_rows if bool(r.get("is_raw")))
    rejected_asset_ids = [
        int(r["id"]) for r in primary_rows if str(r.get("flag") or "") == "reject"
    ]
    sample_filenames = [str(r["filename"]) for r in primary_rows[:6]]

    return {
        "primary_rows": primary_rows,
        "companion_rows": companion_rows,
        "target_entries": target_entries,
        "raw_count": raw_count,
        "rejected_count": len(rejected_asset_ids),
        "rejected_asset_ids": rejected_asset_ids,
        "sidecar_count": total_sidecars,
        "total_bytes": total_bytes,
        "sample_filenames": sample_filenames,
    }


@router.post("/batch-delete/preview", response_model=BatchDeletePreviewResponse)
def preview_batch_delete_endpoint(
    request: Request,
    payload: BatchDeletePreviewRequest,
) -> BatchDeletePreviewResponse:
    """Dry-run summary of a bulk delete or 'Delete All Rejected' scope (counts, RAWs, bytes)."""
    db: Database = request.app.state.db
    try:
        with db.read_conn() as conn:
            plan = _resolve_batch_delete_plan(conn, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    primary_rows: list[dict] = plan["primary_rows"]  # type: ignore[assignment]
    companion_rows: list[dict] = plan["companion_rows"]  # type: ignore[assignment]
    return BatchDeletePreviewResponse(
        asset_ids=[int(r["id"]) for r in primary_rows],
        total_assets=len(primary_rows),
        raw_count=int(plan["raw_count"]),  # type: ignore[arg-type]
        rejected_count=int(plan["rejected_count"]),  # type: ignore[arg-type]
        rejected_asset_ids=list(plan["rejected_asset_ids"]),  # type: ignore[arg-type]
        companion_count=len(companion_rows),
        sidecar_count=int(plan["sidecar_count"]),  # type: ignore[arg-type]
        total_bytes=int(plan["total_bytes"]),  # type: ignore[arg-type]
        sample_filenames=list(plan["sample_filenames"]),  # type: ignore[arg-type]
    )


@router.post("/batch-delete", response_model=BatchDeleteAssetsResponse)
def batch_delete_assets_endpoint(
    request: Request,
    payload: BatchDeleteAssetsRequest,
) -> BatchDeleteAssetsResponse:
    """Delete selected assets (or all rejected assets in scope) via OS Trash or permanent unlink."""
    if getattr(request.app.state, "read_only_mode", False):
        raise HTTPException(
            status_code=503,
            detail="Mirrormere is currently in read-only mode.",
        )
    if not payload.confirm:
        raise HTTPException(
            status_code=400,
            detail="Explicit confirm=true is required to delete assets from disk",
        )
    if not payload.rejected_only and not payload.asset_ids:
        raise HTTPException(
            status_code=400,
            detail="Provide asset_ids or set rejected_only=true",
        )

    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    config = getattr(request.app.state, "config", None)
    trash_fn = getattr(request.app.state, "asset_trash_fn", None)
    trash_dir = getattr(request.app.state, "asset_trash_dir", None)

    try:
        with db.read_conn() as conn:
            plan = _resolve_batch_delete_plan(conn, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    target_entries: list[dict[str, object]] = plan["target_entries"]  # type: ignore[assignment]
    if not target_entries:
        return BatchDeleteAssetsResponse(mode=payload.mode)

    deleted_items: list[dict] = []
    deleted_sidecar_db_ids: list[int] = []
    deleted_sidecars_count = 0
    failed: list[BatchDeleteFailedItem] = []
    trash_paths: list[str] = []
    freed_bytes = 0
    already_missing_count = 0
    touched_library_ids: set[int] = set()

    for entry in target_entries:
        item: dict = entry["item"]  # type: ignore[assignment]
        source_path: Path = entry["source_path"]  # type: ignore[assignment]
        valid_path = bool(entry["valid_path"])
        sidecars = entry["sidecars"]  # type: ignore[assignment]
        aid = int(item["id"])
        fname = str(item.get("filename") or source_path.name)

        if not valid_path:
            failed.append(
                BatchDeleteFailedItem(
                    asset_id=aid,
                    filename=fname,
                    error="Asset path escapes its library root or is a directory",
                )
            )
            continue

        trash_path = ""
        file_bytes = 0
        if source_path.exists():
            with suppress(OSError):
                file_bytes = int(source_path.stat().st_size)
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
                failed.append(
                    BatchDeleteFailedItem(
                        asset_id=aid,
                        filename=fname,
                        error=f"Failed to delete {fname}: {exc}",
                    )
                )
                continue
            freed_bytes += file_bytes
            if trash_path:
                trash_paths.append(trash_path)
        else:
            already_missing_count += 1

        # Clean up owned companion sidecars (.xmp / .aae / .dop)
        for sc in sidecars:
            sc_path: Path = sc.abs_path
            if sc_path.exists():
                sc_bytes = 0
                with suppress(OSError):
                    sc_bytes = int(sc_path.stat().st_size)
                try:
                    if payload.mode == "permanent":
                        sc_path.unlink()
                    else:
                        sc_trash = _trash_file_xdg(
                            sc_path,
                            trash_fn=trash_fn,
                            trash_dir=trash_dir,
                        )
                        if sc_trash:
                            trash_paths.append(sc_trash)
                    freed_bytes += sc_bytes
                    deleted_sidecars_count += 1
                    if sc.db_id is not None:
                        deleted_sidecar_db_ids.append(int(sc.db_id))
                except OSError:
                    # Non-fatal: primary asset was already removed
                    pass
            elif sc.db_id is not None:
                deleted_sidecar_db_ids.append(int(sc.db_id))

        # Prune any hidden replaced-original vault backup for this asset
        if config is not None and getattr(config, "data_dir", None):
            backup_dir = Path(config.data_dir) / "replaced_originals" / str(aid)
            if backup_dir.is_dir():
                with suppress(OSError):
                    shutil.rmtree(backup_dir)

        touched_library_ids.add(int(item["library_id"]))
        deleted_items.append(
            {
                "asset_id": aid,
                "library_id": int(item["library_id"]),
                "rel_path": str(item["rel_path"]),
                "library_role": str(item["library_role"]),
                "trash_path": trash_path,
            }
        )

    deleted_ids: list[int] = []
    if deleted_items:
        with db.write_tx() as conn:
            for i in range(0, len(deleted_items), 400):
                batch_chunk = deleted_items[i : i + 400]
                deleted_ids.extend(assets_q.mark_assets_deleted(conn, deleted_items=batch_chunk))
            if deleted_sidecar_db_ids:
                for chunk in _chunked(deleted_sidecar_db_ids):
                    ph = ",".join("?" for _ in chunk)
                    conn.execute(
                        f"DELETE FROM asset_external_sidecars WHERE id IN ({ph})",
                        chunk,
                    )

        hub.publish(
            "asset_deleted",
            {
                "batch": True,
                "deleted_asset_ids": deleted_ids,
                "deleted_count": len(deleted_ids),
                "library_ids": sorted(touched_library_ids),
                "mode": payload.mode,
                "freed_bytes": freed_bytes,
            },
        )

    return BatchDeleteAssetsResponse(
        deleted_count=len(deleted_ids),
        deleted_asset_ids=deleted_ids,
        failed_count=len(failed),
        failed=failed,
        mode=payload.mode,
        freed_bytes=freed_bytes,
        deleted_sidecars_count=deleted_sidecars_count,
        already_missing_count=already_missing_count,
        trash_paths=trash_paths,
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
