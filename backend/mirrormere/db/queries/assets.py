"""Keyset-paginated timeline, asset detail, rating/flag/caption updates, and FTS5 sync."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sqlite3
import threading
from collections import OrderedDict
from collections.abc import Iterable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any

from mirrormere.models import (
    AssetDetail,
    AssetListResponse,
    AssetLocationOut,
    AssetMetadataOut,
    AssetPairOut,
    AssetSummary,
    AssetUpdateRequest,
    AssetVlmOut,
    BurstGroupOut,
    TimelineBucket,
)

_FTS_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_POSSESSIVE_RE = re.compile(r"(\w)['’]s\b", re.IGNORECASE | re.UNICODE)
_FOLDER_SEP_RE = re.compile(r"[/\\_\-]+")
_APOSTROPHE_RE = re.compile(r"['’`]")
_VALID_FLAGS = frozenset({"none", "pick", "reject"})
MAX_ASSET_IDS_LIMIT = 10_000


def encode_cursor(
    captured_at_utc: str,
    asset_id: int,
    total_count: int | None = None,
) -> str:
    """Encode a keyset pagination cursor for (captured_at_utc, id) with optional cached count."""
    obj: dict[str, Any] = {"t": captured_at_utc, "id": asset_id}
    if total_count is not None:
        obj["c"] = int(total_count)
    payload = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii")


def _decode_cursor_with_count(cursor: str) -> tuple[str, int, int | None]:
    """Decode cursor into (captured_at_utc, asset_id, optional_total_count)."""
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        ts = str(data["t"])
        aid = int(data["id"])
        cached_count = int(data["c"]) if "c" in data and data["c"] is not None else None
        return ts, aid, cached_count
    except Exception as exc:
        raise ValueError(f"Invalid pagination cursor: {cursor!r}") from exc


def decode_cursor(cursor: str) -> tuple[str, int]:
    """Decode a keyset pagination cursor back into (captured_at_utc, asset_id)."""
    ts, aid, _ = _decode_cursor_with_count(cursor)
    return ts, aid


def sanitize_fts_query(raw_query: str) -> str | None:
    """Convert arbitrary user search text into a safe FTS5 prefix MATCH expression."""
    cleaned = _POSSESSIVE_RE.sub(r"\1", raw_query.strip())
    tokens = _FTS_TOKEN_RE.findall(cleaned)
    if not tokens:
        return None
    return " AND ".join(f'"{tok}"*' for tok in tokens[:12])


def _normalize_folder_search_text(dir_path: str | None, rel_path: str | None = None) -> str:
    """Normalize folder directory names for FTS5 + semantic search (handles /, _, -, and apostrophes)."""
    raw_dir = (dir_path or "").strip()
    if not raw_dir and rel_path and "/" in rel_path:
        raw_dir = rel_path.rsplit("/", 1)[0].strip()
    if not raw_dir:
        return ""
    spaced = " ".join(_FOLDER_SEP_RE.sub(" ", raw_dir).split())
    if not spaced:
        return ""
    parts: list[str] = [spaced]
    if _APOSTROPHE_RE.search(spaced):
        no_possessive = " ".join(_POSSESSIVE_RE.sub(r"\1", spaced).split())
        no_apos = " ".join(_APOSTROPHE_RE.sub("", spaced).split())
        for variant in (no_possessive, no_apos):
            if variant and variant not in parts:
                parts.append(variant)
    return " ".join(parts)


_ASSETS_V5_COLS_CACHE_MAX = 256
_ASSETS_V5_COLS_CACHE: OrderedDict[tuple[str, int], bool] = OrderedDict()
_ASSETS_V5_COLS_LOCK = threading.Lock()

V5_MEDIA_SELECT_SQL = (
    "a.edit_proxy_rev, a.video_proxy_rel_path, a.motion_photo_offset"
)
V5_MEDIA_FALLBACK_SELECT_SQL = (
    "0 AS edit_proxy_rev, NULL AS video_proxy_rel_path, NULL AS motion_photo_offset"
)


def _schema_cache_key(conn: sqlite3.Connection) -> tuple[str, int]:
    db_file = ""
    for row in conn.execute("PRAGMA database_list").fetchall():
        if row["name"] == "main":
            db_file = str(row["file"] or "")
            break
    schema_ver = int(conn.execute("PRAGMA schema_version").fetchone()[0])
    return (db_file or f":memory:{id(conn)}", schema_ver)


def assets_has_v5_media_cols(conn: sqlite3.Connection) -> bool:
    """Return True if `assets` has migration 0017 v5 media columns (cached per DB & schema_version)."""
    conn_key = _schema_cache_key(conn)
    with _ASSETS_V5_COLS_LOCK:
        cached = _ASSETS_V5_COLS_CACHE.get(conn_key)
        if cached is not None:
            _ASSETS_V5_COLS_CACHE.move_to_end(conn_key)
            return cached

    cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(assets)").fetchall()}
    has_v5 = {"edit_proxy_rev", "video_proxy_rel_path", "motion_photo_offset"}.issubset(cols)
    with _ASSETS_V5_COLS_LOCK:
        _ASSETS_V5_COLS_CACHE[conn_key] = has_v5
        _ASSETS_V5_COLS_CACHE.move_to_end(conn_key)
        while len(_ASSETS_V5_COLS_CACHE) > _ASSETS_V5_COLS_CACHE_MAX:
            _ASSETS_V5_COLS_CACHE.popitem(last=False)
    return has_v5


def v5_media_select_clause(conn: sqlite3.Connection) -> str:
    """Return v5 media column SELECT fragment compatible with both v17+ and pre-0017 schemas."""
    return V5_MEDIA_SELECT_SQL if assets_has_v5_media_cols(conn) else V5_MEDIA_FALLBACK_SELECT_SQL


def _versioned_proxy_url(asset_id: int, tier: str, edit_proxy_rev: int) -> str:
    base = f"/media/proxy/{asset_id}/{tier}"
    return f"{base}?v={edit_proxy_rev}" if edit_proxy_rev > 0 else base


def _extract_v5_media_fields(row: sqlite3.Row, asset_id: int) -> dict[str, Any]:
    """Extract v5 edit_proxy_rev, video_proxy_url, and Android Motion Photo fields from an asset row."""
    keys = set(row.keys())
    raw_rev = row["edit_proxy_rev"] if "edit_proxy_rev" in keys and row["edit_proxy_rev"] is not None else 0
    edit_proxy_rev = max(0, int(raw_rev))
    raw_video_proxy_rel = row["video_proxy_rel_path"] if "video_proxy_rel_path" in keys else None
    video_proxy_url = f"/media/video-proxy/{asset_id}" if raw_video_proxy_rel else None
    raw_motion_offset = row["motion_photo_offset"] if "motion_photo_offset" in keys else None
    has_motion_photo = bool(raw_motion_offset is not None and int(raw_motion_offset) > 0)
    motion_video_url = f"/media/motion-video/{asset_id}" if has_motion_photo else None
    return {
        "edit_proxy_rev": edit_proxy_rev,
        "micro_url": _versioned_proxy_url(asset_id, "micro_320", edit_proxy_rev),
        "grid_url": _versioned_proxy_url(asset_id, "grid_640", edit_proxy_rev),
        "loupe_url": _versioned_proxy_url(asset_id, "loupe_2560", edit_proxy_rev),
        "video_proxy_url": video_proxy_url,
        "has_motion_photo": has_motion_photo,
        "motion_video_url": motion_video_url,
    }


def _parse_json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(item) for item in parsed]
    except json.JSONDecodeError:
        pass
    return []


def _format_location_short(
    city_name: str | None,
    admin1_name: str | None,
    country_name: str | None,
    display_path: str | None,
) -> str | None:
    if city_name and country_name:
        return f"{city_name}, {country_name}"
    if admin1_name and country_name:
        return f"{admin1_name}, {country_name}"
    if country_name:
        return country_name
    return display_path


def _first_color(dominant_colors_json: str | None) -> str | None:
    colors = _parse_json_list(dominant_colors_json)
    return colors[0] if colors else None


def _parse_json_dict(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    return None


def format_captured_at_iso(
    captured_at_utc: str,
    tz_offset_min: int | None = None,
) -> str:
    """Format a UTC capture timestamp in its camera-local RFC-3339 offset when known.

    When ``tz_offset_min`` is None (e.g. older cameras that wrote naive local EXIF),
    returns ``captured_at_utc`` unchanged. When ``tz_offset_min`` is known (e.g. -300
    for EST), shifts the UTC instant to the camera's local wall-clock time with the
    explicit ``±HH:MM`` offset (e.g. ``2026-12-31T20:57:35.130-05:00``) so all UI views
    and date slices agree on the local calendar date and time while preserving the exact
    instant in time.
    """
    if tz_offset_min is None or tz_offset_min == 0:
        return captured_at_utc
    try:
        raw = captured_at_utc.strip()
        dt_utc = datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith("Z") else raw)
        if dt_utc.tzinfo is None:
            dt_utc = dt_utc.replace(tzinfo=UTC)
        offset_int = int(tz_offset_min)
        local_dt = dt_utc.astimezone(UTC) + timedelta(minutes=offset_int)
        sign = "+" if offset_int >= 0 else "-"
        abs_min = abs(offset_int)
        hh, mm = divmod(abs_min, 60)
        ms = local_dt.microsecond // 1000
        return f"{local_dt.strftime('%Y-%m-%dT%H:%M:%S')}.{ms:03d}{sign}{hh:02d}:{mm:02d}"
    except Exception:
        return captured_at_utc


def row_to_summary(row: sqlite3.Row) -> AssetSummary:
    """Hydrate an AssetSummary DTO from a standard joined asset row."""
    asset_id = int(row["id"])
    keys = set(row.keys())
    burst_group_id = row["burst_group_id"] if "burst_group_id" in keys else None
    raw_burst_count = row["burst_count"] if "burst_count" in keys else None
    burst_count = int(raw_burst_count) if raw_burst_count is not None else 1
    sharpness_score = row["sharpness_score"] if "sharpness_score" in keys else None
    raw_size = (
        row["file_size"]
        if "file_size" in keys
        else (row["byte_size"] if "byte_size" in keys else None)
    )
    raw_aesthetic = row["aesthetic_score"] if "aesthetic_score" in keys else None
    is_clutter = bool(row["is_clutter_candidate"]) if "is_clutter_candidate" in keys else False
    has_blinking = bool(row["has_blinking_face"]) if "has_blinking_face" in keys else False
    raw_sprite_rel = row["video_sprite_rel_path"] if "video_sprite_rel_path" in keys else None
    video_sprite_url = f"/media/video-sprite/{asset_id}" if raw_sprite_rel else None
    raw_sprite_meta = row["video_sprite_meta_json"] if "video_sprite_meta_json" in keys else None
    video_sprite_meta = _parse_json_dict(raw_sprite_meta)
    raw_matched_ts = row["matched_timestamp_sec"] if "matched_timestamp_sec" in keys else None
    matched_timestamp_sec = float(raw_matched_ts) if raw_matched_ts is not None else None
    raw_precision = row["date_precision"] if "date_precision" in keys and row["date_precision"] else "time"
    raw_origin = (
        row["date_origin"]
        if "date_origin" in keys and row["date_origin"]
        else (row["date_source"] if "date_source" in keys else None)
    )
    raw_conflict = row["date_conflict_year"] if "date_conflict_year" in keys else None
    raw_quality = row["quality_issue"] if "quality_issue" in keys else None
    raw_dismissed = bool(row["cleanup_dismissed"]) if "cleanup_dismissed" in keys else False
    v5_media = _extract_v5_media_fields(row, asset_id)
    return AssetSummary(
        id=asset_id,
        library_id=int(row["library_id"]),
        rel_path=str(row["rel_path"]),
        filename=str(row["filename"]),
        media_type=row["media_type"],
        width=row["width"],
        height=row["height"],
        aspect_ratio=row["aspect_ratio"],
        captured_at=format_captured_at_iso(
            str(row["captured_at_utc"]),
            int(row["captured_tz_offset_min"])
            if "captured_tz_offset_min" in keys and row["captured_tz_offset_min"] is not None
            else None,
        ),
        rating=int(row["rating"]),
        flag=row["flag"],
        has_live_photo=bool(row["has_live_photo"]),
        has_raw_pair=bool(row["has_raw_pair"]),
        location_short=_format_location_short(
            row["city_name"],
            row["admin1_name"],
            row["country_name"],
            row["display_path"],
        ),
        scene_summary=row["scene_summary"],
        blurhash_or_color=_first_color(row["dominant_colors_json"]),
        micro_url=v5_media["micro_url"],
        grid_url=v5_media["grid_url"],
        edit_proxy_rev=v5_media["edit_proxy_rev"],
        video_proxy_url=v5_media["video_proxy_url"],
        has_motion_photo=v5_media["has_motion_photo"],
        motion_video_url=v5_media["motion_video_url"],
        duration_ms=row["duration_ms"],
        duration_sec=(
            round(row["duration_ms"] / 1000.0, 2) if row["duration_ms"] is not None else None
        ),
        burst_group_id=int(burst_group_id) if burst_group_id is not None else None,
        burst_count=burst_count,
        sharpness_score=float(sharpness_score) if sharpness_score is not None else None,
        byte_size=int(raw_size) if raw_size is not None else None,
        aesthetic_score=float(raw_aesthetic) if raw_aesthetic is not None else None,
        is_clutter_candidate=is_clutter,
        has_blinking_face=has_blinking,
        video_sprite_url=video_sprite_url,
        video_sprite_meta=video_sprite_meta,
        matched_timestamp_sec=matched_timestamp_sec,
        date_precision=raw_precision,
        date_source=str(raw_origin) if raw_origin is not None else None,
        date_conflict_year=int(raw_conflict) if raw_conflict is not None else None,
        quality_issue=raw_quality,
        cleanup_dismissed=raw_dismissed,
    )


_row_to_summary = row_to_summary


def list_assets(
    conn: sqlite3.Connection,
    *,
    cursor: str | None = None,
    limit: int = 120,
    library_id: int | None = None,
    media_type: str | None = None,
    min_rating: int | None = None,
    flag: str | None = None,
    country: str | None = None,
    region: str | None = None,
    city: str | None = None,
    q: str | None = None,
    year: int | None = None,
    month: int | None = None,
    include_hidden: bool = False,
    collapse_bursts: bool = False,
    person_ids: list[int] | None = None,
    min_aesthetic: float | None = None,
    exclude_blinks: bool = False,
    exclude_clutter: bool = False,
    bbox: tuple[float, float, float, float] | None = None,
) -> AssetListResponse:
    """Return keyset-paginated timeline assets ordered by (captured_at_utc DESC, id DESC)."""
    clamped_limit = max(1, min(int(limit), 500))

    base_where: list[str] = ["a.primary_asset_id IS NULL"]
    base_params: list[Any] = []

    if include_hidden:
        base_where.append("a.status IN ('active', 'hidden_in_app')")
    else:
        base_where.append("a.status = 'active'")

    if library_id is not None:
        base_where.append("a.library_id = ?")
        base_params.append(library_id)

    if media_type is not None:
        base_where.append("a.media_type = ?")
        base_params.append(media_type)

    if min_rating is not None:
        base_where.append("a.rating >= ?")
        base_params.append(min_rating)

    if flag is not None:
        base_where.append("a.flag = ?")
        base_params.append(flag)

    if year is not None:
        base_where.append("a.captured_year = ?")
        base_params.append(year)

    if month is not None:
        base_where.append("a.captured_month = ?")
        base_params.append(month)

    need_location_join = any(x is not None for x in (country, region, city))
    if country is not None:
        base_where.append("(l.country_code = ? OR LOWER(l.country_name) = LOWER(?))")
        base_params.extend([country.upper(), country])

    if region is not None:
        base_where.append("LOWER(l.admin1_name) = LOWER(?)")
        base_params.append(region)

    if city is not None:
        base_where.append("LOWER(l.city_name) = LOWER(?)")
        base_params.append(city)

    if collapse_bursts:
        base_where.append(
            "(a.burst_group_id IS NULL OR a.id = COALESCE(bg.best_asset_id, bg.representative_asset_id, a.id))"
        )

    clean_person_ids = [int(pid) for pid in dict.fromkeys(person_ids or [])]
    for pid in clean_person_ids:
        base_where.append(
            """EXISTS (
                SELECT 1 FROM face_detections fd
                WHERE fd.asset_id = a.id
                  AND fd.person_id = ?
                  AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
            )"""
        )
        base_params.append(pid)

    if q is not None and q.strip():
        fts_expr = sanitize_fts_query(q)
        if fts_expr:
            base_where.append(
                "a.id IN (SELECT rowid FROM fts_assets WHERE fts_assets MATCH ?)"
            )
            base_params.append(fts_expr)
        else:
            base_where.append("a.filename LIKE ?")
            base_params.append(f"%{q.strip()}%")

    if min_aesthetic is not None:
        base_where.append("a.aesthetic_score >= ?")
        base_params.append(float(min_aesthetic))

    if exclude_blinks:
        base_where.append(
            "NOT EXISTS (SELECT 1 FROM face_detections fd_b WHERE fd_b.asset_id = a.id AND fd_b.is_blinking = 1)"
        )

    if exclude_clutter:
        base_where.append("a.is_clutter_candidate = 0")

    if bbox is not None:
        b_min_lat, b_max_lat, b_min_lon, b_max_lon = bbox
        if b_min_lat > b_max_lat:
            b_min_lat, b_max_lat = b_max_lat, b_min_lat
        if b_min_lon > b_max_lon:
            b_min_lon, b_max_lon = b_max_lon, b_min_lon
        base_where.append(
            """a.id IN (
                SELECT asset_id FROM rtree_asset_gps
                WHERE max_lat >= ? AND min_lat <= ?
                  AND max_lon >= ? AND min_lon <= ?
            )"""
        )
        base_params.extend([float(b_min_lat), float(b_max_lat), float(b_min_lon), float(b_max_lon)])

    cursor_ts: str | None = None
    cursor_id: int | None = None
    cached_total_count: int | None = None
    if cursor:
        cursor_ts, cursor_id, cached_total_count = _decode_cursor_with_count(cursor)

    if cached_total_count is not None:
        total_count = cached_total_count
    else:
        is_unfiltered_active = (
            not include_hidden
            and not collapse_bursts
            and not clean_person_ids
            and library_id is None
            and media_type is None
            and min_rating is None
            and flag is None
            and year is None
            and month is None
            and not need_location_join
            and not (q is not None and q.strip())
            and min_aesthetic is None
            and not exclude_blinks
            and not exclude_clutter
            and bbox is None
        )
        if is_unfiltered_active:
            count_sql = (
                "SELECT COUNT(*) FROM assets a INDEXED BY idx_assets_timeline_active "
                "WHERE a.status = 'active' AND a.primary_asset_id IS NULL"
            )
            total_count = int(conn.execute(count_sql).fetchone()[0])
        else:
            joins: list[str] = []
            if need_location_join:
                joins.append("LEFT JOIN asset_locations l ON l.asset_id = a.id")
            if collapse_bursts:
                joins.append("LEFT JOIN burst_groups bg ON bg.id = a.burst_group_id")
            count_sql = f"SELECT COUNT(*) FROM assets a {' '.join(joins)} WHERE {' AND '.join(base_where)}"
            total_count = int(conn.execute(count_sql, base_params).fetchone()[0])

    # Compute live rejected_count across the active scope (ignoring quick-filter flag/rating/media)
    # on first-page loads only (zero overhead during infinite scroll pagination).
    rejected_count: int | None = None
    if cursor is None:
        if (
            flag == "reject"
            and media_type is None
            and min_rating is None
            and not collapse_bursts
            and not clean_person_ids
            and min_aesthetic is None
            and not exclude_blinks
            and not exclude_clutter
            and bbox is None
            and not need_location_join
        ):
            rejected_count = total_count
        else:
            rej_clauses: list[str] = [
                "a.primary_asset_id IS NULL",
                "a.status IN ('active', 'hidden_in_app')" if include_hidden else "a.status = 'active'",
                "a.flag = 'reject'",
            ]
            rej_params: list[Any] = []
            if library_id is not None:
                rej_clauses.append("a.library_id = ?")
                rej_params.append(library_id)
            if year is not None:
                rej_clauses.append("a.captured_year = ?")
                rej_params.append(year)
            if month is not None:
                rej_clauses.append("a.captured_month = ?")
                rej_params.append(month)
            if q is not None and q.strip():
                fts_expr = sanitize_fts_query(q)
                if fts_expr:
                    rej_clauses.append(
                        "a.id IN (SELECT rowid FROM fts_assets WHERE fts_assets MATCH ?)"
                    )
                    rej_params.append(fts_expr)
                else:
                    rej_clauses.append("a.filename LIKE ?")
                    rej_params.append(f"%{q.strip()}%")
            rejected_count = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM assets a WHERE {' AND '.join(rej_clauses)}",
                    rej_params,
                ).fetchone()[0]
            )

    page_where = list(base_where)
    page_params = list(base_params)
    if cursor_ts is not None and cursor_id is not None:
        page_where.append("(a.captured_at_utc, a.id) < (?, ?)")
        page_params.extend([cursor_ts, cursor_id])

    page_params.append(clamped_limit + 1)

    v5_select_sql = v5_media_select_clause(conn)
    query_sql = f"""
        SELECT
            a.id,
            a.library_id,
            a.rel_path,
            a.filename,
            a.media_type,
            a.width,
            a.height,
            a.aspect_ratio,
            a.captured_at_utc,
            a.captured_tz_offset_min,
            a.rating,
            a.flag,
            a.duration_ms,
            a.burst_group_id,
            COALESCE(bg.frame_count, 1) AS burst_count,
            bg.best_asset_id AS bg_best_asset_id,
            bg.representative_asset_id AS bg_representative_asset_id,
            bg.started_at_utc AS bg_started_at_utc,
            bg.ended_at_utc AS bg_ended_at_utc,
            bg.selection_source AS bg_selection_source,
            bg.gemini_rationale AS bg_gemini_rationale,
            a.sharpness_score,
            a.file_size,
            a.aesthetic_score,
            a.is_clutter_candidate,
            a.date_precision,
            a.date_origin,
            a.date_conflict_year,
            a.quality_issue,
            a.cleanup_dismissed,
            a.video_sprite_rel_path,
            a.video_sprite_meta_json,
            {v5_select_sql},
            l.city_name,
            l.admin1_name,
            l.country_name,
            l.display_path,
            v.scene_summary,
            v.dominant_colors_json,
            EXISTS (
                SELECT 1 FROM face_detections fd_b
                WHERE fd_b.asset_id = a.id AND fd_b.is_blinking = 1
            ) AS has_blinking_face,
            EXISTS (
                SELECT 1 FROM asset_pairs ap
                WHERE ap.primary_asset_id = a.id
                  AND ap.pair_type = 'live_photo'
                  AND ap.status = 'active'
            ) AS has_live_photo,
            (
                EXISTS (
                    SELECT 1 FROM asset_pairs ap
                    WHERE ap.primary_asset_id = a.id
                      AND ap.pair_type = 'raw_jpeg'
                      AND ap.status = 'active'
                )
                OR EXISTS (
                    SELECT 1 FROM asset_pairs ap
                    WHERE ap.secondary_asset_id = a.id
                      AND ap.pair_type = 'raw_jpeg'
                      AND ap.status = 'active'
                )
            ) AS has_raw_pair
        FROM assets a
        LEFT JOIN burst_groups bg ON bg.id = a.burst_group_id
        LEFT JOIN asset_locations l ON l.asset_id = a.id
        LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
        WHERE {' AND '.join(page_where)}
        ORDER BY a.captured_at_utc DESC, a.id DESC
        LIMIT ?
    """
    rows = conn.execute(query_sql, page_params).fetchall()

    has_more = len(rows) > clamped_limit
    page_rows = rows[:clamped_limit]
    items = [_row_to_summary(row) for row in page_rows]

    next_cursor: str | None = None
    if has_more and page_rows:
        last = page_rows[-1]
        next_cursor = encode_cursor(
            str(last["captured_at_utc"]),
            int(last["id"]),
            total_count=total_count,
        )

    return AssetListResponse(
        items=items,
        next_cursor=next_cursor,
        total_count=total_count,
        rejected_count=rejected_count,
    )


def list_asset_ids(
    conn: sqlite3.Connection,
    *,
    limit: int = MAX_ASSET_IDS_LIMIT,
    library_id: int | None = None,
    media_type: str | None = None,
    min_rating: int | None = None,
    flag: str | None = None,
    country: str | None = None,
    region: str | None = None,
    city: str | None = None,
    q: str | None = None,
    year: int | None = None,
    month: int | None = None,
    include_hidden: bool = False,
    collapse_bursts: bool = False,
    person_ids: list[int] | None = None,
    min_aesthetic: float | None = None,
    exclude_blinks: bool = False,
    exclude_clutter: bool = False,
    bbox: tuple[float, float, float, float] | None = None,
    folder_path: str | None = None,
    include_subfolders: bool = True,
    collection_id: int | None = None,
) -> tuple[list[int], int, bool]:
    """Return up to 10,000 filtered active asset IDs without pagination truncation.

    Returns `(asset_ids, total_count, truncated)`.
    """
    clamped_limit = max(1, min(int(limit), MAX_ASSET_IDS_LIMIT))

    base_where: list[str] = ["a.primary_asset_id IS NULL"]
    base_params: list[Any] = []

    if include_hidden:
        base_where.append("a.status IN ('active', 'hidden_in_app')")
    else:
        base_where.append("a.status = 'active'")

    if library_id is not None:
        base_where.append("a.library_id = ?")
        base_params.append(library_id)

    if media_type is not None:
        base_where.append("a.media_type = ?")
        base_params.append(media_type)

    if min_rating is not None:
        base_where.append("a.rating >= ?")
        base_params.append(min_rating)

    if flag is not None:
        base_where.append("a.flag = ?")
        base_params.append(flag)

    if year is not None:
        base_where.append("a.captured_year = ?")
        base_params.append(year)

    if month is not None:
        base_where.append("a.captured_month = ?")
        base_params.append(month)

    need_location_join = any(x is not None for x in (country, region, city))
    if country is not None:
        base_where.append("(l.country_code = ? OR LOWER(l.country_name) = LOWER(?))")
        base_params.extend([country.upper(), country])

    if region is not None:
        base_where.append("LOWER(l.admin1_name) = LOWER(?)")
        base_params.append(region)

    if city is not None:
        base_where.append("LOWER(l.city_name) = LOWER(?)")
        base_params.append(city)

    if collapse_bursts:
        base_where.append(
            "(a.burst_group_id IS NULL OR a.id = COALESCE(bg.best_asset_id, bg.representative_asset_id, a.id))"
        )

    clean_person_ids = [int(pid) for pid in dict.fromkeys(person_ids or [])]
    for pid in clean_person_ids:
        base_where.append(
            """EXISTS (
                SELECT 1 FROM face_detections fd
                WHERE fd.asset_id = a.id
                  AND fd.person_id = ?
                  AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
            )"""
        )
        base_params.append(pid)

    if q is not None and q.strip():
        fts_expr = sanitize_fts_query(q)
        if fts_expr:
            base_where.append(
                "a.id IN (SELECT rowid FROM fts_assets WHERE fts_assets MATCH ?)"
            )
            base_params.append(fts_expr)
        else:
            base_where.append("a.filename LIKE ?")
            base_params.append(f"%{q.strip()}%")

    if min_aesthetic is not None:
        base_where.append("a.aesthetic_score >= ?")
        base_params.append(float(min_aesthetic))

    if exclude_blinks:
        base_where.append(
            "NOT EXISTS (SELECT 1 FROM face_detections fd_b WHERE fd_b.asset_id = a.id AND fd_b.is_blinking = 1)"
        )

    if exclude_clutter:
        base_where.append("a.is_clutter_candidate = 0")

    if bbox is not None:
        b_min_lat, b_max_lat, b_min_lon, b_max_lon = bbox
        if b_min_lat > b_max_lat:
            b_min_lat, b_max_lat = b_max_lat, b_min_lat
        if b_min_lon > b_max_lon:
            b_min_lon, b_max_lon = b_max_lon, b_min_lon
        base_where.append(
            """a.id IN (
                SELECT asset_id FROM rtree_asset_gps
                WHERE max_lat >= ? AND min_lat <= ?
                  AND max_lon >= ? AND min_lon <= ?
            )"""
        )
        base_params.extend([float(b_min_lat), float(b_max_lat), float(b_min_lon), float(b_max_lon)])

    if folder_path is not None:
        norm_folder = folder_path.replace("\\", "/").strip("/")
        if ".." in norm_folder.split("/"):
            raise ValueError("Invalid folder_path")
        if norm_folder == "":
            if not include_subfolders:
                base_where.append("a.dir_path = ''")
        elif include_subfolders:
            escaped = (
                norm_folder.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            )
            base_where.append("(a.dir_path = ? OR a.dir_path LIKE ? ESCAPE '\\')")
            base_params.extend([norm_folder, f"{escaped}/%"])
        else:
            base_where.append("a.dir_path = ?")
            base_params.append(norm_folder)

    if collection_id is not None:
        col_row = conn.execute(
            "SELECT collection_type, smart_query_json FROM collections WHERE id = ?",
            (int(collection_id),),
        ).fetchone()
        if col_row is None:
            return [], 0, False
        if str(col_row["collection_type"]) == "smart":
            from mirrormere.db.queries.collections import evaluate_smart_query

            smart_page = evaluate_smart_query(
                conn,
                col_row["smart_query_json"] or '{"match":"all","rules":[]}',
                limit=MAX_ASSET_IDS_LIMIT,
            )
            smart_ids = [item.id for item in smart_page.items]
            if not smart_ids:
                return [], 0, False
            ph = ",".join("?" for _ in smart_ids)
            base_where.append(f"a.id IN ({ph})")
            base_params.extend(smart_ids)
        else:
            base_where.append(
                "EXISTS (SELECT 1 FROM collection_assets ca WHERE ca.collection_id = ? AND ca.asset_id = a.id)"
            )
            base_params.append(int(collection_id))

    joins: list[str] = []
    if need_location_join:
        joins.append("LEFT JOIN asset_locations l ON l.asset_id = a.id")
    if collapse_bursts:
        joins.append("LEFT JOIN burst_groups bg ON bg.id = a.burst_group_id")
    joins_sql = " ".join(joins)
    where_sql = " AND ".join(base_where)

    total_count = int(
        conn.execute(
            f"SELECT COUNT(*) FROM assets a {joins_sql} WHERE {where_sql}",
            base_params,
        ).fetchone()[0]
    )
    if total_count == 0:
        return [], 0, False

    rows = conn.execute(
        f"""
        SELECT a.id
        FROM assets a
        {joins_sql}
        WHERE {where_sql}
        ORDER BY a.captured_at_utc DESC, a.id DESC
        LIMIT ?
        """,
        [*base_params, clamped_limit],
    ).fetchall()
    ids = [int(r["id"]) for r in rows]
    return ids, total_count, total_count > len(ids)


def get_timeline_buckets(
    conn: sqlite3.Connection,
    *,
    library_id: int | None = None,
) -> list[TimelineBucket]:
    """Return year/month asset counts for the right-edge timeline date scrubber."""
    where = ["status = 'active'", "primary_asset_id IS NULL"]
    params: list[Any] = []
    if library_id is not None:
        where.append("library_id = ?")
        params.append(library_id)

    rows = conn.execute(
        f"""
        SELECT captured_year, captured_month, COUNT(*) AS cnt
        FROM assets
        WHERE {' AND '.join(where)}
        GROUP BY captured_year, captured_month
        ORDER BY captured_year DESC, captured_month DESC
        """,
        params,
    ).fetchall()
    return [
        TimelineBucket(
            year=int(r["captured_year"]),
            month=int(r["captured_month"]),
            count=int(r["cnt"]),
        )
        for r in rows
    ]


def get_asset_detail(conn: sqlite3.Connection, asset_id: int) -> AssetDetail | None:
    """Fetch complete asset detail including metadata, location, active VLM, and pairs."""
    v5_select_sql = v5_media_select_clause(conn)
    row = conn.execute(
        f"""
        SELECT
            a.id,
            a.library_id,
            a.rel_path,
            a.filename,
            a.media_type,
            a.width,
            a.height,
            a.aspect_ratio,
            a.captured_at_utc,
            a.captured_tz_offset_min,
            a.rating,
            a.flag,
            a.duration_ms,
            a.burst_group_id,
            COALESCE(bg.frame_count, 1) AS burst_count,
            bg.best_asset_id AS bg_best_asset_id,
            bg.representative_asset_id AS bg_representative_asset_id,
            bg.started_at_utc AS bg_started_at_utc,
            bg.ended_at_utc AS bg_ended_at_utc,
            bg.selection_source AS bg_selection_source,
            bg.gemini_rationale AS bg_gemini_rationale,
            a.sharpness_score,
            a.file_size,
            a.aesthetic_score,
            a.is_clutter_candidate,
            a.date_precision,
            a.date_origin,
            a.date_conflict_year,
            a.quality_issue,
            a.cleanup_dismissed,
            a.video_sprite_rel_path,
            a.video_sprite_meta_json,
            {v5_select_sql},
            a.user_caption,
            a.status,
            l.city_name,
            l.admin1_name,
            l.country_name,
            l.display_path,
            v.scene_summary,
            v.dominant_colors_json
        FROM assets a
        LEFT JOIN burst_groups bg ON bg.id = a.burst_group_id
        LEFT JOIN asset_locations l ON l.asset_id = a.id
        LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
        WHERE a.id = ?
        """,
        (asset_id,),
    ).fetchone()
    if row is None:
        return None

    meta_row = conn.execute(
        """
        SELECT
            camera_make, camera_model, lens_model, focal_length_mm,
            aperture_fnumber, shutter_display, shutter_speed_sec, iso,
            gps_lat, gps_lon, date_source
        FROM asset_metadata
        WHERE asset_id = ?
        """,
        (asset_id,),
    ).fetchone()
    metadata: AssetMetadataOut | None = None
    if meta_row is not None:
        shutter = meta_row["shutter_display"]
        if shutter is None and meta_row["shutter_speed_sec"] is not None:
            shutter = f"{meta_row['shutter_speed_sec']}s"
        metadata = AssetMetadataOut(
            camera_make=meta_row["camera_make"],
            camera_model=meta_row["camera_model"],
            lens_model=meta_row["lens_model"],
            focal_length_mm=meta_row["focal_length_mm"],
            aperture=meta_row["aperture_fnumber"],
            shutter_speed=shutter,
            iso=meta_row["iso"],
            gps_lat=meta_row["gps_lat"],
            gps_lon=meta_row["gps_lon"],
            date_source=meta_row["date_source"],
        )

    loc_row = conn.execute(
        """
        SELECT
            country_name, admin1_name, city_name, neighborhood_or_landmark,
            source, display_path, confidence
        FROM asset_locations
        WHERE asset_id = ?
        """,
        (asset_id,),
    ).fetchone()
    location: AssetLocationOut | None = None
    if loc_row is not None:
        location = AssetLocationOut(
            country=loc_row["country_name"],
            region=loc_row["admin1_name"],
            city=loc_row["city_name"],
            locality=loc_row["neighborhood_or_landmark"],
            source=loc_row["source"],
            display_path=loc_row["display_path"],
            confidence=loc_row["confidence"],
        )

    vlm_row = conn.execute(
        """
        SELECT
            mc.model_id,
            v.scene_summary,
            v.tags_json,
            v.subjects_json,
            v.objects_json,
            v.setting,
            v.lighting,
            v.mood_json,
            v.dominant_colors_json,
            v.quality_sharpness,
            v.quality_exposure,
            v.quality_framing,
            v.aesthetic_tier,
            v.is_screenshot_or_doc,
            v.ocr_text
        FROM vlm_annotations v
        JOIN ai_model_configs mc ON mc.id = v.model_config_id
        WHERE v.asset_id = ? AND v.is_active = 1
        """,
        (asset_id,),
    ).fetchone()
    vlm: AssetVlmOut | None = None
    if vlm_row is not None:
        vlm = AssetVlmOut(
            model_id=str(vlm_row["model_id"]),
            scene_summary=str(vlm_row["scene_summary"]),
            tags=_parse_json_list(vlm_row["tags_json"]),
            subjects=_parse_json_list(vlm_row["subjects_json"]),
            objects=_parse_json_list(vlm_row["objects_json"]),
            setting=vlm_row["setting"],
            lighting=vlm_row["lighting"],
            mood=_parse_json_list(vlm_row["mood_json"]),
            dominant_colors=_parse_json_list(vlm_row["dominant_colors_json"]),
            quality_sharpness=vlm_row["quality_sharpness"],
            quality_exposure=vlm_row["quality_exposure"],
            quality_framing=vlm_row["quality_framing"],
            aesthetic_tier=vlm_row["aesthetic_tier"],
            is_screenshot_or_doc=bool(vlm_row["is_screenshot_or_doc"]),
            ocr_text=vlm_row["ocr_text"],
        )

    pair_rows = conn.execute(
        """
        SELECT
            ap.id,
            ap.pair_type,
            ap.primary_asset_id,
            ap.secondary_asset_id,
            CASE WHEN ap.primary_asset_id = ? THEN s.id ELSE p.id END AS partner_id,
            CASE WHEN ap.primary_asset_id = ? THEN s.rel_path ELSE p.rel_path END AS partner_rel_path,
            CASE WHEN ap.primary_asset_id = ? THEN s.media_type ELSE p.media_type END AS partner_media_type
        FROM asset_pairs ap
        JOIN assets p ON p.id = ap.primary_asset_id
        JOIN assets s ON s.id = ap.secondary_asset_id
        WHERE (ap.primary_asset_id = ? OR ap.secondary_asset_id = ?)
          AND ap.status = 'active'
        ORDER BY ap.id ASC
        """,
        (asset_id, asset_id, asset_id, asset_id, asset_id),
    ).fetchall()

    pairs: list[AssetPairOut] = []
    has_live_photo = False
    has_raw_pair = False
    live_video_url: str | None = None

    for pr in pair_rows:
        pair_out = AssetPairOut(
            id=int(pr["id"]),
            pair_type=pr["pair_type"],
            primary_asset_id=int(pr["primary_asset_id"]),
            secondary_asset_id=int(pr["secondary_asset_id"]),
            partner_asset_id=int(pr["partner_id"]),
            partner_rel_path=str(pr["partner_rel_path"]),
            partner_media_type=pr["partner_media_type"],
        )
        pairs.append(pair_out)
        if pair_out.pair_type == "live_photo" and pair_out.primary_asset_id == asset_id:
            has_live_photo = True
            live_video_url = f"/media/original/{pair_out.secondary_asset_id}"
        if pair_out.pair_type == "raw_jpeg":
            has_raw_pair = True

    from mirrormere.db.queries.edits_cloud import (
        get_active_edit_stack,
        list_asset_variants,
        list_edit_proposals,
    )
    from mirrormere.db.queries.faces import list_asset_faces
    from mirrormere.db.queries.masks import list_asset_masks
    from mirrormere.db.queries.video_intel import get_video_intelligence

    asset_faces = list_asset_faces(conn, asset_id)
    active_edit_stack = get_active_edit_stack(conn, asset_id)
    variants = list_asset_variants(conn, asset_id)
    edit_proposals = list_edit_proposals(conn, asset_id)
    available_masks = list_asset_masks(conn, asset_id)

    video_sprite_url = f"/media/video-sprite/{asset_id}" if row["video_sprite_rel_path"] else None
    video_sprite_meta = _parse_json_dict(row["video_sprite_meta_json"])
    video_intelligence = (
        get_video_intelligence(conn, asset_id)
        if row["media_type"] == "video" or video_sprite_url is not None
        else None
    )

    ocr_row = conn.execute(
        "SELECT full_text, blocks_json FROM asset_ocr WHERE asset_id = ?",
        (asset_id,),
    ).fetchone()
    ocr_full_text: str | None = None
    ocr_blocks: list[dict[str, Any]] = []
    if ocr_row is not None:
        ocr_full_text = str(ocr_row["full_text"])
        try:
            parsed_blocks = json.loads(ocr_row["blocks_json"] or "[]")
            if isinstance(parsed_blocks, list):
                ocr_blocks = [b for b in parsed_blocks if isinstance(b, dict)]
        except json.JSONDecodeError:
            ocr_blocks = []

    has_blinking_face = any(f.is_blinking for f in asset_faces)

    burst_group: BurstGroupOut | None = None
    if row["burst_group_id"] is not None:
        bg_best_raw = (
            row["bg_best_asset_id"]
            if row["bg_best_asset_id"] is not None
            else row["bg_representative_asset_id"]
        )
        bg_best_int = int(bg_best_raw) if bg_best_raw is not None else None
        burst_group = BurstGroupOut(
            id=int(row["burst_group_id"]),
            best_asset_id=bg_best_int,
            frame_count=int(row["burst_count"]),
            captured_start_utc=str(row["bg_started_at_utc"] or row["captured_at_utc"]),
            captured_end_utc=str(row["bg_ended_at_utc"] or row["captured_at_utc"]),
            cover_micro_url=f"/media/proxy/{bg_best_int}/micro_320" if bg_best_int is not None else None,
            selection_source=str(row["bg_selection_source"]) if row["bg_selection_source"] else None,
            gemini_rationale=str(row["bg_gemini_rationale"]) if row["bg_gemini_rationale"] else None,
        )

    v5_media = _extract_v5_media_fields(row, asset_id)

    return AssetDetail(
        id=asset_id,
        library_id=int(row["library_id"]),
        rel_path=str(row["rel_path"]),
        filename=str(row["filename"]),
        media_type=row["media_type"],
        width=row["width"],
        height=row["height"],
        aspect_ratio=row["aspect_ratio"],
        captured_at=format_captured_at_iso(
            str(row["captured_at_utc"]),
            int(row["captured_tz_offset_min"])
            if row["captured_tz_offset_min"] is not None
            else None,
        ),
        rating=int(row["rating"]),
        flag=row["flag"],
        has_live_photo=has_live_photo,
        has_raw_pair=has_raw_pair,
        location_short=_format_location_short(
            row["city_name"],
            row["admin1_name"],
            row["country_name"],
            row["display_path"],
        ),
        scene_summary=row["scene_summary"],
        blurhash_or_color=_first_color(row["dominant_colors_json"]),
        micro_url=v5_media["micro_url"],
        grid_url=v5_media["grid_url"],
        edit_proxy_rev=v5_media["edit_proxy_rev"],
        video_proxy_url=v5_media["video_proxy_url"],
        has_motion_photo=v5_media["has_motion_photo"],
        motion_video_url=v5_media["motion_video_url"],
        duration_ms=row["duration_ms"],
        duration_sec=(
            round(row["duration_ms"] / 1000.0, 2) if row["duration_ms"] is not None else None
        ),
        burst_group_id=(
            int(row["burst_group_id"]) if row["burst_group_id"] is not None else None
        ),
        burst_count=int(row["burst_count"]),
        sharpness_score=(
            float(row["sharpness_score"]) if row["sharpness_score"] is not None else None
        ),
        aesthetic_score=(
            float(row["aesthetic_score"]) if row["aesthetic_score"] is not None else None
        ),
        is_clutter_candidate=bool(row["is_clutter_candidate"]),
        has_blinking_face=has_blinking_face,
        video_sprite_url=video_sprite_url,
        video_sprite_meta=video_sprite_meta,
        loupe_url=v5_media["loupe_url"],
        original_url=f"/media/original/{asset_id}",
        live_video_url=live_video_url,
        byte_size=int(row["file_size"]),
        metadata=metadata,
        location=location,
        vlm=vlm,
        pairs=pairs,
        faces=asset_faces,
        active_edit_stack=active_edit_stack,
        variants=variants,
        edit_proposals=edit_proposals,
        user_caption=row["user_caption"],
        status=str(row["status"]),
        ocr_full_text=ocr_full_text,
        ocr_blocks=ocr_blocks,
        video_intelligence=video_intelligence,
        available_masks=available_masks,
        burst_group=burst_group,
    )


def sync_asset_search_doc(conn: sqlite3.Connection, asset_id: int) -> bool:
    """Rebuild asset_search_docs for an asset so FTS5 stays transactionally consistent.

    Returns True iff the composed doc_sha256 changed (or the row was newly inserted),
    allowing callers to enqueue incremental `text_embed` jobs only when text changes.
    """
    asset = conn.execute(
        "SELECT id, rel_path, dir_path, filename, user_caption FROM assets WHERE id = ?",
        (asset_id,),
    ).fetchone()
    if asset is None:
        return False

    meta = conn.execute(
        """
        SELECT title, caption, camera_make, camera_model, lens_model, keywords_json
        FROM asset_metadata
        WHERE asset_id = ?
        """,
        (asset_id,),
    ).fetchone()

    loc = conn.execute(
        """
        SELECT display_path, country_name, admin1_name, city_name, neighborhood_or_landmark
        FROM asset_locations
        WHERE asset_id = ?
        """,
        (asset_id,),
    ).fetchone()

    vlm = conn.execute(
        """
        SELECT scene_summary, tags_json, subjects_json, objects_json, mood_json, ocr_text
        FROM vlm_annotations
        WHERE asset_id = ? AND is_active = 1
        """,
        (asset_id,),
    ).fetchone()

    tag_rows = conn.execute(
        """
        SELECT DISTINCT t.display_name
        FROM asset_tags at
        JOIN tags t ON t.id = at.tag_id
        WHERE at.asset_id = ?
        ORDER BY t.display_name ASC
        """,
        (asset_id,),
    ).fetchall()

    people_rows = conn.execute(
        """
        SELECT DISTINCT p.display_name
        FROM face_detections fd
        JOIN people p ON p.id = fd.person_id
        WHERE fd.asset_id = ?
          AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
          AND p.merged_into_person_id IS NULL
          AND p.is_hidden = 0
        ORDER BY p.display_name ASC
        """,
        (asset_id,),
    ).fetchall()

    title_parts = [
        asset["user_caption"],
        meta["title"] if meta else None,
        meta["caption"] if meta else None,
    ]
    title_caption = " ".join(p.strip() for p in title_parts if p and p.strip())

    vlm_description = str(vlm["scene_summary"]).strip() if vlm and vlm["scene_summary"] else ""

    tag_items: list[str] = [str(r["display_name"]) for r in tag_rows]
    if meta and meta["keywords_json"]:
        tag_items.extend(_parse_json_list(meta["keywords_json"]))
    if vlm:
        tag_items.extend(_parse_json_list(vlm["tags_json"]))
        tag_items.extend(_parse_json_list(vlm["subjects_json"]))
        tag_items.extend(_parse_json_list(vlm["objects_json"]))
        tag_items.extend(_parse_json_list(vlm["mood_json"]))
    folder_search_text = _normalize_folder_search_text(
        asset["dir_path"],
        asset["rel_path"],
    )
    if folder_search_text:
        tag_items.append(folder_search_text)
    tags_text = " ".join(dict.fromkeys(t.strip() for t in tag_items if t and t.strip()))

    people_names = " ".join(str(r["display_name"]).strip() for r in people_rows)

    loc_parts: list[str] = []
    if loc:
        for col in (
            "display_path",
            "country_name",
            "admin1_name",
            "city_name",
            "neighborhood_or_landmark",
        ):
            val = loc[col]
            if val and str(val).strip():
                loc_parts.append(str(val).strip())
    location_text = " ".join(dict.fromkeys(loc_parts))

    cam_parts: list[str] = []
    if meta:
        for col in ("camera_make", "camera_model", "lens_model"):
            val = meta[col]
            if val and str(val).strip():
                cam_parts.append(str(val).strip())
    camera_text = " ".join(dict.fromkeys(cam_parts))

    path_parts = [str(asset["rel_path"] or ""), str(asset["filename"] or "")]
    if folder_search_text:
        path_parts.append(folder_search_text)
    path_text = " ".join(p.strip() for p in path_parts if p and p.strip())
    ocr_row = conn.execute(
        "SELECT full_text FROM asset_ocr WHERE asset_id = ?",
        (asset_id,),
    ).fetchone()
    ocr_parts: list[str] = []
    if ocr_row and ocr_row["full_text"] and str(ocr_row["full_text"]).strip():
        ocr_parts.append(str(ocr_row["full_text"]).strip())
    if vlm and vlm["ocr_text"] and str(vlm["ocr_text"]).strip():
        vlm_ocr = str(vlm["ocr_text"]).strip()
        if vlm_ocr not in ocr_parts:
            ocr_parts.append(vlm_ocr)
    ocr_text = "\n".join(ocr_parts)

    transcript_rows = conn.execute(
        """
        SELECT text
        FROM video_transcripts
        WHERE asset_id = ?
        ORDER BY start_sec ASC, id ASC
        """,
        (asset_id,),
    ).fetchall()
    transcript_text = " ".join(
        str(r["text"]).strip() for r in transcript_rows if r["text"] and str(r["text"]).strip()
    )

    composed = "\n".join(
        (
            title_caption,
            vlm_description,
            tags_text,
            people_names,
            location_text,
            camera_text,
            path_text,
            ocr_text,
            transcript_text,
        )
    )
    doc_sha256 = hashlib.sha256(composed.encode("utf-8")).hexdigest()

    existing_doc = conn.execute(
        "SELECT doc_sha256 FROM asset_search_docs WHERE asset_id = ?",
        (asset_id,),
    ).fetchone()
    if existing_doc is not None and str(existing_doc["doc_sha256"]) == doc_sha256:
        return False

    conn.execute(
        """
        INSERT INTO asset_search_docs (
            asset_id, title_caption, vlm_description, tags_text,
            people_names, location_text, camera_text, path_text, ocr_text,
            transcript_text, doc_sha256, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        ON CONFLICT(asset_id) DO UPDATE SET
            title_caption = excluded.title_caption,
            vlm_description = excluded.vlm_description,
            tags_text = excluded.tags_text,
            people_names = excluded.people_names,
            location_text = excluded.location_text,
            camera_text = excluded.camera_text,
            path_text = excluded.path_text,
            ocr_text = excluded.ocr_text,
            transcript_text = excluded.transcript_text,
            doc_sha256 = excluded.doc_sha256,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        """,
        (
            asset_id,
            title_caption,
            vlm_description,
            tags_text,
            people_names,
            location_text,
            camera_text,
            path_text,
            ocr_text,
            transcript_text,
            doc_sha256,
        ),
    )
    return True


_SEARCH_SYNC_CHUNK_SIZE = 450


def sync_people_names_for_assets(
    conn: sqlite3.Connection,
    asset_ids: Iterable[int],
) -> list[int]:
    """Fast batched update of asset_search_docs.people_names & doc_sha256 for many assets.

    Computes the exact same doc_sha256 as `sync_asset_search_doc` using 2 batched SELECTs
    and 1 executemany UPDATE per chunk (falling back to `sync_asset_search_doc` only for
    assets that do not yet have an `asset_search_docs` row).
    """
    unique_ids = sorted({int(aid) for aid in asset_ids})
    if not unique_ids:
        return []

    changed: list[int] = []
    for start in range(0, len(unique_ids), _SEARCH_SYNC_CHUNK_SIZE):
        chunk = unique_ids[start : start + _SEARCH_SYNC_CHUNK_SIZE]
        ph = ",".join("?" for _ in chunk)

        existing_rows = conn.execute(
            f"""
            SELECT
                asset_id,
                title_caption,
                vlm_description,
                tags_text,
                people_names,
                location_text,
                camera_text,
                path_text,
                ocr_text,
                transcript_text,
                doc_sha256
            FROM asset_search_docs
            WHERE asset_id IN ({ph})
            """,
            chunk,
        ).fetchall()
        existing_by_id = {int(r["asset_id"]): r for r in existing_rows}

        people_rows = conn.execute(
            f"""
            SELECT DISTINCT fd.asset_id, p.display_name
            FROM face_detections fd
            JOIN people p ON p.id = fd.person_id
            WHERE fd.asset_id IN ({ph})
              AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
              AND p.merged_into_person_id IS NULL
              AND p.is_hidden = 0
            ORDER BY fd.asset_id ASC, p.display_name ASC
            """,
            chunk,
        ).fetchall()
        names_by_asset: dict[int, list[str]] = {}
        for pr in people_rows:
            names_by_asset.setdefault(int(pr["asset_id"]), []).append(
                str(pr["display_name"]).strip()
            )

        updates: list[tuple[str, str, int]] = []
        for aid in chunk:
            doc = existing_by_id.get(aid)
            if doc is None:
                if sync_asset_search_doc(conn, aid):
                    changed.append(aid)
                continue

            new_people_names = " ".join(names_by_asset.get(aid, ()))
            composed = "\n".join(
                (
                    str(doc["title_caption"]),
                    str(doc["vlm_description"]),
                    str(doc["tags_text"]),
                    new_people_names,
                    str(doc["location_text"]),
                    str(doc["camera_text"]),
                    str(doc["path_text"]),
                    str(doc["ocr_text"]),
                    str(doc["transcript_text"]),
                )
            )
            new_sha = hashlib.sha256(composed.encode("utf-8")).hexdigest()
            if str(doc["doc_sha256"]) == new_sha and str(doc["people_names"]) == new_people_names:
                continue
            updates.append((new_people_names, new_sha, aid))
            changed.append(aid)

        if updates:
            conn.executemany(
                """
                UPDATE asset_search_docs
                SET people_names = ?,
                    doc_sha256 = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE asset_id = ?
                """,
                updates,
            )

    return changed


def update_asset(
    conn: sqlite3.Connection,
    asset_id: int,
    patch: AssetUpdateRequest,
) -> AssetDetail | None:
    """Update rating, flag, visibility, and/or user_caption on an asset and sync FTS5."""
    existing = conn.execute("SELECT id FROM assets WHERE id = ?", (asset_id,)).fetchone()
    if existing is None:
        return None

    fields_set = patch.model_fields_set
    assignments: list[str] = []
    params: list[Any] = []

    if "rating" in fields_set and patch.rating is not None:
        assignments.append("rating = ?")
        params.append(patch.rating)

    if "flag" in fields_set and patch.flag is not None:
        assignments.append("flag = ?")
        params.append(patch.flag)

    if "is_hidden" in fields_set and patch.is_hidden is not None:
        assignments.append("status = ?")
        params.append("hidden_in_app" if patch.is_hidden else "active")

    if "user_caption" in fields_set:
        assignments.append("user_caption = ?")
        params.append(patch.user_caption)

    if assignments:
        assignments.append("updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')")
        params.append(asset_id)
        conn.execute(f"UPDATE assets SET {', '.join(assignments)} WHERE id = ?", params)
        if "user_caption" in fields_set:
            sync_asset_search_doc(conn, asset_id)

    return get_asset_detail(conn, asset_id)


def batch_patch_assets(
    conn: sqlite3.Connection,
    asset_ids: Iterable[int],
    *,
    rating: int | None = None,
    flag: str | None = None,
) -> list[int]:
    """Batch-update rating and/or flag across many assets inside a single transaction."""
    unique_ids = list(dict.fromkeys(int(aid) for aid in asset_ids))
    if not unique_ids:
        return []

    assignments: list[str] = []
    set_params: list[Any] = []
    if rating is not None:
        r_val = int(rating)
        if not (0 <= r_val <= 5):
            raise ValueError("Rating must be between 0 and 5")
        assignments.append("rating = ?")
        set_params.append(r_val)
    if flag is not None:
        if flag not in _VALID_FLAGS:
            raise ValueError(f"Invalid flag value: {flag!r}")
        assignments.append("flag = ?")
        set_params.append(flag)

    if not assignments:
        return []

    assignments.append("updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')")
    set_sql = ", ".join(assignments)

    existing_ids: set[int] = set()
    for start in range(0, len(unique_ids), 500):
        chunk = unique_ids[start : start + 500]
        ph = ",".join("?" for _ in chunk)
        rows = conn.execute(f"SELECT id FROM assets WHERE id IN ({ph})", chunk).fetchall()
        found = [int(r["id"]) for r in rows]
        if not found:
            continue
        existing_ids.update(found)
        ph_found = ",".join("?" for _ in found)
        conn.execute(
            f"UPDATE assets SET {set_sql} WHERE id IN ({ph_found})",
            [*set_params, *found],
        )

    return [aid for aid in unique_ids if aid in existing_ids]


def get_asset_deletion_context(
    conn: sqlite3.Connection,
    asset_id: int,
    *,
    include_paired_files: bool = True,
) -> dict[str, Any] | None:
    """Return filesystem and catalog context for deleting an asset (and optional Live Photo pair)."""
    row = conn.execute(
        """
        SELECT
            a.id,
            a.library_id,
            a.rel_path,
            a.filename,
            a.status,
            a.burst_group_id,
            a.file_size,
            a.mtime_ns,
            a.inode,
            l.root_path AS library_root_path,
            l.role AS library_role
        FROM assets a
        JOIN libraries l ON l.id = a.library_id
        WHERE a.id = ?
        """,
        (int(asset_id),),
    ).fetchone()
    if row is None:
        return None

    companions: list[dict[str, Any]] = []
    if include_paired_files:
        comp_rows = conn.execute(
            """
            SELECT
                a.id,
                a.library_id,
                a.rel_path,
                a.filename,
                a.status,
                a.burst_group_id,
                l.root_path AS library_root_path,
                l.role AS library_role
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.primary_asset_id = ?
              AND a.status != 'ignored'
            ORDER BY a.id ASC
            """,
            (int(asset_id),),
        ).fetchall()
        companions = [dict(r) for r in comp_rows]

    return {
        "primary": dict(row),
        "companions": companions,
    }


def mark_assets_deleted(
    conn: sqlite3.Connection,
    *,
    deleted_items: list[dict[str, Any]],
) -> list[int]:
    """Mark deleted assets inactive, remove FTS docs, repair bursts/pairs/people, and cancel jobs."""
    deleted_ids: list[int] = [int(item["asset_id"]) for item in deleted_items]
    if not deleted_ids:
        return []

    ph = ",".join("?" for _ in deleted_ids)

    # Record affected burst groups before clearing burst_group_id
    bg_rows = conn.execute(
        f"SELECT DISTINCT burst_group_id FROM assets WHERE id IN ({ph}) AND burst_group_id IS NOT NULL",
        deleted_ids,
    ).fetchall()
    affected_burst_ids = [int(r["burst_group_id"]) for r in bg_rows]

    # Mark assets ignored (hidden from all active & hidden_in_app queries) and detach bursts
    conn.execute(
        f"""
        UPDATE assets
        SET status = 'ignored',
            burst_group_id = NULL,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id IN ({ph})
        """,
        deleted_ids,
    )

    # Remove search docs (FTS5 delete trigger cleans fts_assets automatically)
    conn.execute(
        f"DELETE FROM asset_search_docs WHERE asset_id IN ({ph})",
        deleted_ids,
    )

    # Evict ghost vectors and GPS R-Tree entries so deleted assets never haunt semantic/map searches
    for vec_table in (
        "vec_text_embeddings",
        "vec_image_embeddings",
        "vec_video_keyframes",
        "rtree_asset_gps",
    ):
        with suppress(sqlite3.OperationalError):
            conn.execute(f"DELETE FROM {vec_table} WHERE asset_id IN ({ph})", deleted_ids)

    from mirrormere.db.queries.search import bump_text_embedding_revision
    from mirrormere.db.queries.visual_search import bump_visual_embedding_revision

    bump_text_embedding_revision(conn)
    bump_visual_embedding_revision(conn)

    # Cancel any queued/paused jobs referencing these assets
    conn.execute(
        f"""
        UPDATE jobs
        SET status = 'cancelled',
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE asset_id IN ({ph})
          AND status IN ('queued', 'paused')
        """,
        deleted_ids,
    )

    # Dismiss any active pairs (duplicates / live_photo / raw_jpeg) referencing these assets
    conn.execute(
        f"""
        UPDATE asset_pairs
        SET status = 'dismissed'
        WHERE primary_asset_id IN ({ph}) OR secondary_asset_id IN ({ph})
        """,
        [*deleted_ids, *deleted_ids],
    )

    # Promote any surviving active companion (e.g. a kept JPEG when its paired RAW was deleted
    # with include_paired_files=False) back to top-level visibility instead of leaving it orphaned.
    conn.execute(
        f"""
        UPDATE assets
        SET primary_asset_id = NULL,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE primary_asset_id IN ({ph})
          AND status = 'active'
          AND id NOT IN ({ph})
        """,
        [*deleted_ids, *deleted_ids],
    )

    # Repair people cover_face_id if it pointed to a face on a deleted asset
    affected_people = conn.execute(
        f"""
        SELECT p.id
        FROM people p
        JOIN face_detections fd ON fd.id = p.cover_face_id
        WHERE fd.asset_id IN ({ph})
        """,
        deleted_ids,
    ).fetchall()
    for prow in affected_people:
        pid = int(prow["id"])
        replacement = conn.execute(
            """
            SELECT fd.id
            FROM face_detections fd
            JOIN assets a ON a.id = fd.asset_id
            WHERE fd.person_id = ?
              AND a.status = 'active'
              AND fd.assignment_state IN ('user_confirmed', 'auto_assigned')
            ORDER BY COALESCE(fd.quality_score, 0) DESC, fd.id ASC
            LIMIT 1
            """,
            (pid,),
        ).fetchone()
        conn.execute(
            """
            UPDATE people
            SET cover_face_id = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (int(replacement["id"]) if replacement is not None else None, pid),
        )

    # Repair affected burst groups
    for bg_id in affected_burst_ids:
        remaining = conn.execute(
            """
            SELECT id
            FROM assets
            WHERE burst_group_id = ?
              AND status = 'active'
              AND primary_asset_id IS NULL
            ORDER BY COALESCE(sharpness_score, 0) DESC, id ASC
            """,
            (bg_id,),
        ).fetchall()
        rem_ids = [int(r["id"]) for r in remaining]
        if len(rem_ids) < 2:
            conn.execute(
                "UPDATE assets SET burst_group_id = NULL WHERE burst_group_id = ?",
                (bg_id,),
            )
            conn.execute("DELETE FROM burst_groups WHERE id = ?", (bg_id,))
        else:
            bg_row = conn.execute(
                "SELECT representative_asset_id, best_asset_id FROM burst_groups WHERE id = ?",
                (bg_id,),
            ).fetchone()
            if bg_row is not None:
                rep_id = (
                    int(bg_row["representative_asset_id"])
                    if bg_row["representative_asset_id"] in rem_ids
                    else rem_ids[0]
                )
                best_id = (
                    int(bg_row["best_asset_id"])
                    if bg_row["best_asset_id"] in rem_ids
                    else rem_ids[0]
                )
                conn.execute(
                    """
                    UPDATE burst_groups
                    SET frame_count = ?,
                        representative_asset_id = ?,
                        best_asset_id = ?,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (len(rem_ids), rep_id, best_id, bg_id),
                )

    # Record inbox filing history when deleting an inbox asset
    for item in deleted_items:
        if str(item.get("library_role") or "") == "inbox":
            conn.execute(
                """
                INSERT INTO inbox_filing_history (
                    asset_id, source_library_id, source_rel_path,
                    target_library_id, target_rel_path, action, trash_path
                )
                VALUES (?, ?, ?, ?, '', 'trashed', ?)
                """,
                (
                    int(item["asset_id"]),
                    int(item["library_id"]),
                    str(item["rel_path"]),
                    int(item["library_id"]),
                    str(item.get("trash_path") or ""),
                ),
            )

    return deleted_ids
