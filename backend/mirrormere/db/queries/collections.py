"""Manual & Smart Collections (safe parameterized AST), Trips, and On This Day memories."""

from __future__ import annotations

import base64
import json
import re
import sqlite3
import uuid
from datetime import UTC, datetime
from typing import Any

from mirrormere.db.queries.assets import (
    decode_cursor,
    encode_cursor,
    row_to_summary,
    sanitize_fts_query,
)
from mirrormere.models import (
    AssetListResponse,
    CollectionCreate,
    CollectionOut,
    CollectionUpdate,
    OnThisDayResponse,
    OnThisDayYearGroup,
    SmartQueryAst,
    SmartRule,
)

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")
_MEMORY_KEY_FULL_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_MEMORY_KEY_MD_RE = re.compile(r"^(\d{2})-(\d{2})$")

_NUMERIC_OPS = frozenset({"eq", "neq", "gt", "gte", "lt", "lte", "in"})
_TEXT_OPS = frozenset({"eq", "neq", "contains", "in"})
_ENUM_OPS = frozenset({"eq", "neq", "in"})
_BOOL_OPS = frozenset({"eq", "neq"})

_OP_SQL = {
    "eq": "=",
    "neq": "!=",
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
}

_SMART_ASSET_SELECT = """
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
    a.sharpness_score,
    a.file_size,
    a.aesthetic_score,
    a.is_clutter_candidate,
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
"""

_SMART_ASSET_JOINS = """
    LEFT JOIN burst_groups bg ON bg.id = a.burst_group_id
    LEFT JOIN asset_metadata m ON m.asset_id = a.id
    LEFT JOIN asset_locations l ON l.asset_id = a.id
    LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
"""


def _make_unique_slug(conn: sqlite3.Connection, name: str) -> str:
    base = _SLUG_CLEAN_RE.sub("-", name.strip().lower()).strip("-") or "collection"
    base = base[:64]
    candidate = base
    for attempt in range(20):
        row = conn.execute("SELECT 1 FROM collections WHERE slug = ?", (candidate,)).fetchone()
        if row is None:
            return candidate
        candidate = f"{base}-{attempt + 2}"
    return f"{base}-{uuid.uuid4().hex[:6]}"


def validate_smart_query(ast_or_json: SmartQueryAst | str | dict[str, Any]) -> SmartQueryAst:
    """Strictly validate a Smart Collection query AST (rejecting unknown fields/ops)."""
    if isinstance(ast_or_json, SmartQueryAst):
        return ast_or_json
    if isinstance(ast_or_json, str):
        return SmartQueryAst.model_validate_json(ast_or_json)
    if isinstance(ast_or_json, dict):
        return SmartQueryAst.model_validate(ast_or_json)
    raise ValueError("Smart query must be a SmartQueryAst, JSON string, or dict")


def _compile_smart_rule(rule: SmartRule) -> tuple[str, list[Any]]:
    """Compile one validated SmartRule into a 100% parameterized SQL predicate."""
    field = rule.field
    op = rule.op
    val = rule.value

    if field in ("rating", "year"):
        if op not in _NUMERIC_OPS:
            raise ValueError(f"Operator {op!r} is not supported for numeric field {field!r}")
        col = "a.rating" if field == "rating" else "a.captured_year"
        if op == "in":
            if not isinstance(val, list) or not val:
                raise ValueError(f"Field {field!r} with op 'in' requires a non-empty list")
            ints = [int(x) for x in val]
            placeholders = ",".join("?" for _ in ints)
            return f"({col} IN ({placeholders}))", ints
        return f"({col} {_OP_SQL[op]} ?)", [int(val)]

    if field == "has_vlm":
        if op not in _BOOL_OPS:
            raise ValueError(f"Operator {op!r} is not supported for boolean field 'has_vlm'")
        if isinstance(val, bool):
            bval = 1 if val else 0
        elif isinstance(val, str):
            bval = 1 if val.strip().lower() in ("1", "true", "yes") else 0
        else:
            bval = 1 if int(val) != 0 else 0
        return f"(a.has_vlm {_OP_SQL[op]} ?)", [bval]

    if field in ("exclude_blinks", "exclude_clutter"):
        if op not in _BOOL_OPS:
            raise ValueError(f"Operator {op!r} is not supported for boolean field {field!r}")
        if isinstance(val, bool):
            flag_bool = val
        elif isinstance(val, str):
            flag_bool = val.strip().lower() in ("1", "true", "yes")
        else:
            flag_bool = int(val) != 0
        effective_exclude = flag_bool if op == "eq" else (not flag_bool)
        if not effective_exclude:
            return "(1 = 1)", []
        if field == "exclude_blinks":
            return (
                "(NOT EXISTS (SELECT 1 FROM face_detections fd_b WHERE fd_b.asset_id = a.id AND fd_b.is_blinking = 1))",
                [],
            )
        return "(COALESCE(a.is_clutter_candidate, 0) = 0)", []

    if field in (
        "flag",
        "media_type",
        "quality_sharpness",
        "quality_exposure",
        "quality_framing",
    ):
        if op not in _ENUM_OPS:
            raise ValueError(f"Operator {op!r} is not supported for enum field {field!r}")
        col_map = {
            "flag": "a.flag",
            "media_type": "a.media_type",
            "quality_sharpness": "v.quality_sharpness",
            "quality_exposure": "v.quality_exposure",
            "quality_framing": "v.quality_framing",
        }
        col = col_map[field]
        if op == "in":
            if not isinstance(val, list) or not val:
                raise ValueError(f"Field {field!r} with op 'in' requires a non-empty list")
            strs = [str(x) for x in val]
            placeholders = ",".join("?" for _ in strs)
            return f"({col} IN ({placeholders}))", strs
        if op == "neq":
            return f"(COALESCE({col}, '') != ?)", [str(val)]
        return f"({col} = ?)", [str(val)]

    if field == "country":
        if op not in _TEXT_OPS:
            raise ValueError(f"Operator {op!r} is not supported for field 'country'")
        if op == "in":
            if not isinstance(val, list) or not val:
                raise ValueError("Field 'country' with op 'in' requires a non-empty list")
            lowers = [str(x).strip().lower() for x in val]
            uppers = [str(x).strip().upper() for x in val]
            ph = ",".join("?" for _ in lowers)
            return (
                f"(l.country_code IN ({ph}) OR LOWER(COALESCE(l.country_name, '')) IN ({ph}))",
                [*uppers, *lowers],
            )
        sval = str(val).strip()
        if op == "contains":
            return "(LOWER(COALESCE(l.country_name, '')) LIKE ?)", [f"%{sval.lower()}%"]
        if op == "neq":
            return (
                "(COALESCE(l.country_code, '') != ? AND LOWER(COALESCE(l.country_name, '')) != LOWER(?))",
                [sval.upper(), sval],
            )
        return (
            "(l.country_code = ? OR LOWER(COALESCE(l.country_name, '')) = LOWER(?))",
            [sval.upper(), sval],
        )

    if field in ("region", "city", "camera_model", "lens_model"):
        if op not in _TEXT_OPS:
            raise ValueError(f"Operator {op!r} is not supported for text field {field!r}")
        col_map = {
            "region": "l.admin1_name",
            "city": "l.city_name",
            "camera_model": "m.camera_model",
            "lens_model": "m.lens_model",
        }
        col = col_map[field]
        if op == "in":
            if not isinstance(val, list) or not val:
                raise ValueError(f"Field {field!r} with op 'in' requires a non-empty list")
            lowers = [str(x).strip().lower() for x in val]
            ph = ",".join("?" for _ in lowers)
            return f"(LOWER(COALESCE({col}, '')) IN ({ph}))", lowers
        sval = str(val).strip()
        if op == "contains":
            return f"(LOWER(COALESCE({col}, '')) LIKE ?)", [f"%{sval.lower()}%"]
        if op == "neq":
            return f"(LOWER(COALESCE({col}, '')) != LOWER(?))", [sval]
        return f"(LOWER(COALESCE({col}, '')) = LOWER(?))", [sval]

    if field == "tag":
        if op not in _TEXT_OPS:
            raise ValueError(f"Operator {op!r} is not supported for field 'tag'")
        if op == "in":
            if not isinstance(val, list) or not val:
                raise ValueError("Field 'tag' with op 'in' requires a non-empty list")
            lowers = [str(x).strip().lower() for x in val]
            ph = ",".join("?" for _ in lowers)
            return (
                f"""(
                    EXISTS (
                        SELECT 1 FROM asset_tags at
                        JOIN tags tg ON tg.id = at.tag_id
                        WHERE at.asset_id = a.id
                          AND (LOWER(tg.slug) IN ({ph}) OR LOWER(tg.display_name) IN ({ph}))
                    )
                    OR EXISTS (
                        SELECT 1 FROM json_each(COALESCE(v.tags_json, '[]')) je
                        WHERE LOWER(CAST(je.value AS TEXT)) IN ({ph})
                    )
                )""",
                [*lowers, *lowers, *lowers],
            )
        sval = str(val).strip().lower()
        if op == "contains":
            like_pat = f"%{sval}%"
            return (
                """(
                    EXISTS (
                        SELECT 1 FROM asset_tags at
                        JOIN tags tg ON tg.id = at.tag_id
                        WHERE at.asset_id = a.id
                          AND (LOWER(tg.slug) LIKE ? OR LOWER(tg.display_name) LIKE ?)
                    )
                    OR EXISTS (
                        SELECT 1 FROM json_each(COALESCE(v.tags_json, '[]')) je
                        WHERE LOWER(CAST(je.value AS TEXT)) LIKE ?
                    )
                )""",
                [like_pat, like_pat, like_pat],
            )
        exists_sql = """(
            EXISTS (
                SELECT 1 FROM asset_tags at
                JOIN tags tg ON tg.id = at.tag_id
                WHERE at.asset_id = a.id
                  AND (LOWER(tg.slug) = ? OR LOWER(tg.display_name) = ?)
            )
            OR EXISTS (
                SELECT 1 FROM json_each(COALESCE(v.tags_json, '[]')) je
                WHERE LOWER(CAST(je.value AS TEXT)) = ?
            )
        )"""
        if op == "neq":
            return f"(NOT {exists_sql})", [sval, sval, sval]
        return exists_sql, [sval, sval, sval]

    if field == "person":
        if op not in _TEXT_OPS:
            raise ValueError(f"Operator {op!r} is not supported for field 'person'")
        if op == "in":
            if not isinstance(val, list) or not val:
                raise ValueError("Field 'person' with op 'in' requires a non-empty list")
            id_vals: list[int] = []
            name_vals: list[str] = []
            for item in val:
                if isinstance(item, int) or (isinstance(item, str) and item.strip().isdigit()):
                    id_vals.append(int(item))
                else:
                    name_vals.append(str(item).strip().lower())
            sub_clauses: list[str] = []
            sub_params: list[Any] = []
            if id_vals:
                ph = ",".join("?" for _ in id_vals)
                sub_clauses.append(f"fd.person_id IN ({ph})")
                sub_params.extend(id_vals)
            if name_vals:
                ph = ",".join("?" for _ in name_vals)
                sub_clauses.append(f"LOWER(p.display_name) IN ({ph})")
                sub_params.extend(name_vals)
            return (
                f"""(EXISTS (
                    SELECT 1 FROM face_detections fd
                    JOIN people p ON p.id = fd.person_id
                    WHERE fd.asset_id = a.id
                      AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
                      AND p.merged_into_person_id IS NULL
                      AND ({' OR '.join(sub_clauses)})
                ))""",
                sub_params,
            )

        if isinstance(val, int) or (isinstance(val, str) and val.strip().isdigit()):
            pid = int(val)
            exists_sql = """(EXISTS (
                SELECT 1 FROM face_detections fd
                WHERE fd.asset_id = a.id
                  AND fd.person_id = ?
                  AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
            ))"""
            return (f"(NOT {exists_sql})" if op == "neq" else exists_sql), [pid]

        sval = str(val).strip().lower()
        if op == "contains":
            return (
                """(EXISTS (
                    SELECT 1 FROM face_detections fd
                    JOIN people p ON p.id = fd.person_id
                    WHERE fd.asset_id = a.id
                      AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
                      AND p.merged_into_person_id IS NULL
                      AND LOWER(p.display_name) LIKE ?
                ))""",
                [f"%{sval}%"],
            )
        exists_name_sql = """(EXISTS (
            SELECT 1 FROM face_detections fd
            JOIN people p ON p.id = fd.person_id
            WHERE fd.asset_id = a.id
              AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
              AND p.merged_into_person_id IS NULL
              AND LOWER(p.display_name) = ?
        ))"""
        return (f"(NOT {exists_name_sql})" if op == "neq" else exists_name_sql), [sval]

    if field == "aesthetic_score":
        if op not in _NUMERIC_OPS:
            raise ValueError(
                f"Operator {op!r} is not supported for numeric field 'aesthetic_score'"
            )
        if op == "in":
            if not isinstance(val, list) or not val:
                raise ValueError("Field 'aesthetic_score' with op 'in' requires a non-empty list")
            floats = [float(x) for x in val]
            placeholders = ",".join("?" for _ in floats)
            return f"(a.aesthetic_score IN ({placeholders}))", floats
        return f"(a.aesthetic_score {_OP_SQL[op]} ?)", [float(val)]

    if field == "bbox":
        if op not in ("eq", "neq"):
            raise ValueError(f"Operator {op!r} is not supported for field 'bbox'")
        if isinstance(val, str):
            parts = [p.strip() for p in val.split(",") if p.strip()]
        elif isinstance(val, (list, tuple)):
            parts = list(val)
        else:
            raise ValueError("Field 'bbox' requires 'min_lat,max_lat,min_lon,max_lon' or 4 floats")
        if len(parts) != 4:
            raise ValueError("Field 'bbox' must have exactly 4 coordinates: min_lat,max_lat,min_lon,max_lon")
        b_min_lat, b_max_lat, b_min_lon, b_max_lon = (float(x) for x in parts)
        if b_min_lat > b_max_lat:
            b_min_lat, b_max_lat = b_max_lat, b_min_lat
        if b_min_lon > b_max_lon:
            b_min_lon, b_max_lon = b_max_lon, b_min_lon
        if not (-90.0 <= b_min_lat <= 90.0 and -90.0 <= b_max_lat <= 90.0):
            raise ValueError("Field 'bbox' latitudes must be within [-90, 90]")
        if not (-180.0 <= b_min_lon <= 180.0 and -180.0 <= b_max_lon <= 180.0):
            raise ValueError("Field 'bbox' longitudes must be within [-180, 180]")
        predicate = """(a.id IN (
            SELECT asset_id FROM rtree_asset_gps
            WHERE max_lat >= ? AND min_lat <= ?
              AND max_lon >= ? AND min_lon <= ?
        ))"""
        if op == "neq":
            return f"(NOT {predicate})", [b_min_lat, b_max_lat, b_min_lon, b_max_lon]
        return predicate, [b_min_lat, b_max_lat, b_min_lon, b_max_lon]

    if field == "text":
        if op not in ("eq", "contains"):
            raise ValueError(f"Operator {op!r} is not supported for field 'text'")
        sval = str(val).strip()
        fts_expr = sanitize_fts_query(sval)
        if not fts_expr:
            return "(1 = 1)", []
        return "(a.id IN (SELECT rowid FROM fts_assets WHERE fts_assets MATCH ?))", [fts_expr]

    raise ValueError(f"Unsupported smart rule field: {field!r}")


def _compile_smart_where(ast: SmartQueryAst) -> tuple[str, list[Any]]:
    base_where = ["a.status = 'active'", "a.primary_asset_id IS NULL"]
    params: list[Any] = []
    if not ast.rules:
        return " AND ".join(base_where), params

    rule_clauses: list[str] = []
    for rule in ast.rules:
        clause, rparams = _compile_smart_rule(rule)
        rule_clauses.append(clause)
        params.extend(rparams)

    combiner = " AND " if ast.match == "all" else " OR "
    base_where.append(f"({combiner.join(rule_clauses)})")
    return " AND ".join(base_where), params


def evaluate_smart_query(
    conn: sqlite3.Connection,
    ast: SmartQueryAst | str | dict[str, Any],
    *,
    limit: int = 120,
    cursor: str | None = None,
) -> AssetListResponse:
    """Safely evaluate a SmartQueryAst using 100% parameterized SQL and keyset pagination."""
    validated = validate_smart_query(ast)
    clamped_limit = max(1, min(int(limit), 500))
    where_sql, params = _compile_smart_where(validated)

    total_count = int(
        conn.execute(
            f"SELECT COUNT(*) FROM assets a {_SMART_ASSET_JOINS} WHERE {where_sql}",
            params,
        ).fetchone()[0]
    )

    page_where = where_sql
    page_params = list(params)
    if cursor:
        cursor_ts, cursor_id = decode_cursor(cursor)
        page_where = f"({where_sql}) AND (a.captured_at_utc, a.id) < (?, ?)"
        page_params.extend([cursor_ts, cursor_id])

    rows = conn.execute(
        f"""
        SELECT {_SMART_ASSET_SELECT}
        FROM assets a
        {_SMART_ASSET_JOINS}
        WHERE {page_where}
        ORDER BY a.captured_at_utc DESC, a.id DESC
        LIMIT ?
        """,
        [*page_params, clamped_limit + 1],
    ).fetchall()

    has_more = len(rows) > clamped_limit
    page_rows = rows[:clamped_limit]
    items = [row_to_summary(r) for r in page_rows]
    next_cursor = (
        encode_cursor(str(page_rows[-1]["captured_at_utc"]), int(page_rows[-1]["id"]))
        if has_more and page_rows
        else None
    )
    return AssetListResponse(items=items, next_cursor=next_cursor, total_count=total_count)


def _hydrate_collection_row(conn: sqlite3.Connection, row: sqlite3.Row) -> CollectionOut:
    cid = int(row["id"])
    kind = str(row["collection_type"])
    smart_json = row["smart_query_json"]

    if kind == "smart" and smart_json:
        try:
            ast = validate_smart_query(str(smart_json))
            where_sql, params = _compile_smart_where(ast)
            asset_count = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM assets a {_SMART_ASSET_JOINS} WHERE {where_sql}",
                    params,
                ).fetchone()[0]
            )
            cover_rows = conn.execute(
                f"""
                SELECT a.id FROM assets a
                {_SMART_ASSET_JOINS}
                WHERE {where_sql}
                ORDER BY a.captured_at_utc DESC, a.id DESC
                LIMIT 4
                """,
                params,
            ).fetchall()
            cover_urls = [f"/media/proxy/{int(r['id'])}/micro_320" for r in cover_rows]
        except Exception:
            asset_count = 0
            cover_urls = []
    else:
        asset_count = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM collection_assets ca
                JOIN assets a ON a.id = ca.asset_id
                WHERE ca.collection_id = ? AND a.status = 'active'
                """,
                (cid,),
            ).fetchone()[0]
        )
        cover_rows = conn.execute(
            """
            SELECT a.id
            FROM collection_assets ca
            JOIN assets a ON a.id = ca.asset_id
            WHERE ca.collection_id = ? AND a.status = 'active'
            ORDER BY ca.sort_order ASC, a.captured_at_utc ASC, a.id ASC
            LIMIT 4
            """,
            (cid,),
        ).fetchall()
        cover_urls = [f"/media/proxy/{int(r['id'])}/micro_320" for r in cover_rows]

    return CollectionOut(
        id=cid,
        name=str(row["title"]),
        description=row["description"],
        kind=row["collection_type"],
        smart_query_json=smart_json,
        asset_count=asset_count,
        cover_urls=cover_urls,
        trip_start_utc=row["date_start_utc"],
        trip_end_utc=row["date_end_utc"],
        trip_location_label=row["primary_location_text"],
        updated_at=str(row["updated_at"]),
    )


def list_collections(
    conn: sqlite3.Connection,
    *,
    kind: str | None = None,
) -> list[CollectionOut]:
    """List collections optionally filtered by kind ('manual', 'smart', 'trip', 'ai_curated')."""
    if kind is not None and kind.strip():
        rows = conn.execute(
            """
            SELECT * FROM collections
            WHERE collection_type = ?
            ORDER BY is_pinned DESC, COALESCE(date_start_utc, updated_at) DESC, id DESC
            """,
            (kind.strip(),),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM collections
            ORDER BY is_pinned DESC, updated_at DESC, id DESC
            """
        ).fetchall()
    return [_hydrate_collection_row(conn, r) for r in rows]


def get_collection(conn: sqlite3.Connection, collection_id: int) -> CollectionOut | None:
    row = conn.execute("SELECT * FROM collections WHERE id = ?", (collection_id,)).fetchone()
    return _hydrate_collection_row(conn, row) if row is not None else None


def create_collection(
    conn: sqlite3.Connection,
    data: CollectionCreate,
    *,
    trip_start_utc: str | None = None,
    trip_end_utc: str | None = None,
    trip_location_label: str | None = None,
    trip_centroid_lat: float | None = None,
    trip_centroid_lon: float | None = None,
) -> CollectionOut:
    """Create a manual, smart, or trip collection (validates smart_query_json strictly)."""
    normalized_smart_json: str | None = None
    if data.kind == "smart" or data.smart_query_json is not None:
        raw_ast = data.smart_query_json if data.smart_query_json is not None else '{"match":"all","rules":[]}'
        validated = validate_smart_query(raw_ast)
        normalized_smart_json = validated.model_dump_json()

    slug = _make_unique_slug(conn, data.name)
    sort_mode = "manual" if data.kind == "manual" else "captured_asc"
    cur = conn.execute(
        """
        INSERT INTO collections (
            slug, title, description, collection_type, smart_query_json,
            date_start_utc, date_end_utc, primary_location_text,
            trip_centroid_lat, trip_centroid_lon, sort_mode
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        RETURNING id
        """,
        (
            slug,
            data.name.strip(),
            data.description,
            data.kind,
            normalized_smart_json,
            trip_start_utc,
            trip_end_utc,
            trip_location_label,
            trip_centroid_lat,
            trip_centroid_lon,
            sort_mode,
        ),
    )
    cid = int(cur.fetchone()["id"])
    created = get_collection(conn, cid)
    assert created is not None
    return created


def update_collection(
    conn: sqlite3.Connection,
    collection_id: int,
    patch: CollectionUpdate,
) -> CollectionOut | None:
    """Update collection name, description, and/or smart_query_json."""
    existing = conn.execute("SELECT id FROM collections WHERE id = ?", (collection_id,)).fetchone()
    if existing is None:
        return None

    fields = patch.model_fields_set
    assignments: list[str] = []
    params: list[Any] = []

    if "name" in fields and patch.name is not None:
        assignments.append("title = ?")
        params.append(patch.name.strip())

    if "description" in fields:
        assignments.append("description = ?")
        params.append(patch.description)

    if "smart_query_json" in fields and patch.smart_query_json is not None:
        validated = validate_smart_query(patch.smart_query_json)
        assignments.append("smart_query_json = ?")
        params.append(validated.model_dump_json())

    if assignments:
        assignments.append("updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')")
        params.append(collection_id)
        conn.execute(f"UPDATE collections SET {', '.join(assignments)} WHERE id = ?", params)

    return get_collection(conn, collection_id)


def delete_collection(conn: sqlite3.Connection, collection_id: int) -> bool:
    cur = conn.execute("DELETE FROM collections WHERE id = ?", (collection_id,))
    return cur.rowcount > 0


def add_collection_items(
    conn: sqlite3.Connection,
    collection_id: int,
    asset_ids: list[int],
    *,
    added_by: str = "user",
) -> int:
    """Add assets to a collection using monotonically increasing fractional sort_order."""
    row = conn.execute(
        "SELECT COALESCE(MAX(sort_order), 0.0) AS max_ord FROM collection_assets WHERE collection_id = ?",
        (collection_id,),
    ).fetchone()
    next_ord = float(row["max_ord"]) + 1000.0
    added = 0
    for aid in dict.fromkeys(int(x) for x in asset_ids):
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO collection_assets (collection_id, asset_id, sort_order, added_by)
            VALUES (?, ?, ?, ?)
            """,
            (collection_id, aid, next_ord, added_by),
        )
        if cur.rowcount > 0:
            added += 1
            next_ord += 1000.0

    if added > 0:
        conn.execute(
            "UPDATE collections SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE id = ?",
            (collection_id,),
        )
    return added


def remove_collection_items(
    conn: sqlite3.Connection,
    collection_id: int,
    asset_ids: list[int],
) -> int:
    """Remove specified assets from a manual/trip collection."""
    unique_ids = [int(x) for x in dict.fromkeys(asset_ids)]
    if not unique_ids:
        return 0
    placeholders = ",".join("?" for _ in unique_ids)
    cur = conn.execute(
        f"DELETE FROM collection_assets WHERE collection_id = ? AND asset_id IN ({placeholders})",
        [collection_id, *unique_ids],
    )
    if cur.rowcount > 0:
        conn.execute(
            "UPDATE collections SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE id = ?",
            (collection_id,),
        )
    return cur.rowcount


def _rebalance_collection_sort_orders(conn: sqlite3.Connection, collection_id: int) -> None:
    rows = conn.execute(
        """
        SELECT asset_id FROM collection_assets
        WHERE collection_id = ?
        ORDER BY sort_order ASC, asset_id ASC
        """,
        (collection_id,),
    ).fetchall()
    for idx, r in enumerate(rows, start=1):
        conn.execute(
            "UPDATE collection_assets SET sort_order = ? WHERE collection_id = ? AND asset_id = ?",
            (float(idx * 1000), collection_id, int(r["asset_id"])),
        )


def reorder_collection_item(
    conn: sqlite3.Connection,
    collection_id: int,
    *,
    asset_id: int,
    before_asset_id: int | None = None,
    after_asset_id: int | None = None,
) -> float:
    """Reorder one asset inside a collection via fractional sort_order (auto-rebalancing if dense)."""
    target = conn.execute(
        "SELECT sort_order FROM collection_assets WHERE collection_id = ? AND asset_id = ?",
        (collection_id, asset_id),
    ).fetchone()
    if target is None:
        raise ValueError(f"Asset {asset_id} is not in collection {collection_id}")

    before_ord: float | None = None
    after_ord: float | None = None

    if before_asset_id is not None:
        r = conn.execute(
            "SELECT sort_order FROM collection_assets WHERE collection_id = ? AND asset_id = ?",
            (collection_id, before_asset_id),
        ).fetchone()
        if r is not None:
            before_ord = float(r["sort_order"])

    if after_asset_id is not None:
        r = conn.execute(
            "SELECT sort_order FROM collection_assets WHERE collection_id = ? AND asset_id = ?",
            (collection_id, after_asset_id),
        ).fetchone()
        if r is not None:
            after_ord = float(r["sort_order"])

    if before_ord is not None and after_ord is not None:
        if abs(before_ord - after_ord) < 1e-6:
            _rebalance_collection_sort_orders(conn, collection_id)
            return reorder_collection_item(
                conn,
                collection_id,
                asset_id=asset_id,
                before_asset_id=before_asset_id,
                after_asset_id=after_asset_id,
            )
        new_ord = (before_ord + after_ord) / 2.0
    elif before_ord is not None:
        prev = conn.execute(
            """
            SELECT MAX(sort_order) AS prev_ord FROM collection_assets
            WHERE collection_id = ? AND sort_order < ? AND asset_id != ?
            """,
            (collection_id, before_ord, asset_id),
        ).fetchone()
        if prev is not None and prev["prev_ord"] is not None:
            new_ord = (float(prev["prev_ord"]) + before_ord) / 2.0
        else:
            new_ord = before_ord - 1000.0
    elif after_ord is not None:
        nxt = conn.execute(
            """
            SELECT MIN(sort_order) AS next_ord FROM collection_assets
            WHERE collection_id = ? AND sort_order > ? AND asset_id != ?
            """,
            (collection_id, after_ord, asset_id),
        ).fetchone()
        if nxt is not None and nxt["next_ord"] is not None:
            new_ord = (after_ord + float(nxt["next_ord"])) / 2.0
        else:
            new_ord = after_ord + 1000.0
    else:
        max_row = conn.execute(
            "SELECT COALESCE(MAX(sort_order), 0.0) AS m FROM collection_assets WHERE collection_id = ?",
            (collection_id,),
        ).fetchone()
        new_ord = float(max_row["m"]) + 1000.0

    conn.execute(
        """
        UPDATE collection_assets
        SET sort_order = ?
        WHERE collection_id = ? AND asset_id = ?
        """,
        (new_ord, collection_id, asset_id),
    )
    conn.execute(
        "UPDATE collections SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE id = ?",
        (collection_id,),
    )
    return new_ord


def _encode_col_offset(offset: int) -> str:
    return base64.urlsafe_b64encode(json.dumps({"o": offset}).encode("utf-8")).decode("ascii")


def _decode_col_offset(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8"))
        return max(0, int(data["o"]))
    except Exception as exc:
        raise ValueError(f"Invalid collection cursor: {cursor!r}") from exc


def get_collection_assets(
    conn: sqlite3.Connection,
    collection_id: int,
    *,
    limit: int = 120,
    cursor: str | None = None,
) -> AssetListResponse | None:
    """Return paginated assets for a manual, trip, or smart collection."""
    col = conn.execute(
        "SELECT id, collection_type, smart_query_json FROM collections WHERE id = ?",
        (collection_id,),
    ).fetchone()
    if col is None:
        return None

    if str(col["collection_type"]) == "smart":
        raw_ast = col["smart_query_json"] or '{"match":"all","rules":[]}'
        return evaluate_smart_query(conn, str(raw_ast), limit=limit, cursor=cursor)

    clamped_limit = max(1, min(int(limit), 500))
    offset = _decode_col_offset(cursor)

    total_count = int(
        conn.execute(
            """
            SELECT COUNT(*)
            FROM collection_assets ca
            JOIN assets a ON a.id = ca.asset_id
            WHERE ca.collection_id = ? AND a.status = 'active'
            """,
            (collection_id,),
        ).fetchone()[0]
    )

    rows = conn.execute(
        f"""
        SELECT {_SMART_ASSET_SELECT}
        FROM collection_assets ca
        JOIN assets a ON a.id = ca.asset_id
        {_SMART_ASSET_JOINS}
        WHERE ca.collection_id = ? AND a.status = 'active'
        ORDER BY ca.sort_order ASC, a.captured_at_utc ASC, a.id ASC
        LIMIT ? OFFSET ?
        """,
        (collection_id, clamped_limit + 1, offset),
    ).fetchall()

    has_more = len(rows) > clamped_limit
    page_rows = rows[:clamped_limit]
    items = [row_to_summary(r) for r in page_rows]
    next_cursor = _encode_col_offset(offset + clamped_limit) if has_more else None
    return AssetListResponse(items=items, next_cursor=next_cursor, total_count=total_count)


def get_on_this_day(
    conn: sqlite3.Connection,
    *,
    month: int | None = None,
    day: int | None = None,
    current_year: int | None = None,
    per_year_limit: int = 24,
) -> OnThisDayResponse:
    """Return prior-year On This Day memory groups using idx_assets_on_this_day, respecting dismissals."""
    now = datetime.now(UTC)
    target_month = now.month if month is None else int(month)
    target_day = now.day if day is None else int(day)
    ref_year = now.year if current_year is None else int(current_year)
    md_str = f"{target_month:02d}-{target_day:02d}"

    # Check if entire MM-DD is dismissed
    whole_day_muted = conn.execute(
        """
        SELECT 1 FROM memory_dismissals
        WHERE (month_day = ? AND year IS NULL)
           OR memory_key = ?
        LIMIT 1
        """,
        (md_str, md_str),
    ).fetchone()
    if whole_day_muted is not None:
        return OnThisDayResponse(month=target_month, day=target_day, groups=[])

    year_rows = conn.execute(
        """
        SELECT a.captured_year, COUNT(*) AS cnt
        FROM assets a
        WHERE a.status = 'active'
          AND a.primary_asset_id IS NULL
          AND a.captured_month = ?
          AND a.captured_day = ?
          AND a.captured_year < ?
          AND NOT EXISTS (
              SELECT 1 FROM memory_dismissals md
              WHERE (md.month_day = ? AND md.year = a.captured_year)
                 OR md.memory_key = printf('%04d-%02d-%02d', a.captured_year, ?, ?)
          )
        GROUP BY a.captured_year
        ORDER BY a.captured_year DESC
        """,
        (target_month, target_day, ref_year, md_str, target_month, target_day),
    ).fetchall()

    groups: list[OnThisDayYearGroup] = []
    for yr in year_rows:
        y = int(yr["captured_year"])
        cnt = int(yr["cnt"])
        mem_key = f"{y:04d}-{target_month:02d}-{target_day:02d}"
        asset_rows = conn.execute(
            f"""
            SELECT {_SMART_ASSET_SELECT}
            FROM assets a
            {_SMART_ASSET_JOINS}
            WHERE a.status = 'active'
              AND a.primary_asset_id IS NULL
              AND a.captured_month = ?
              AND a.captured_day = ?
              AND a.captured_year = ?
              AND NOT EXISTS (
                  SELECT 1 FROM memory_dismissals md
                  WHERE md.asset_id = a.id
              )
            ORDER BY a.rating DESC, a.id DESC
            LIMIT ?
            """,
            (target_month, target_day, y, per_year_limit),
        ).fetchall()
        summaries = [row_to_summary(r) for r in asset_rows]
        if summaries:
            groups.append(
                OnThisDayYearGroup(
                    year=y,
                    years_ago=max(1, ref_year - y),
                    memory_key=mem_key,
                    assets=summaries,
                    total_count=cnt,
                )
            )

    return OnThisDayResponse(month=target_month, day=target_day, groups=groups)


def dismiss_memory(conn: sqlite3.Connection, memory_key: str) -> bool:
    """Idempotently record a memory_dismissals entry for a memory_key (e.g. '2023-12-18')."""
    cleaned = memory_key.strip()
    if not cleaned:
        raise ValueError("memory_key must not be empty")

    year: int | None = None
    month_day: str | None = None
    full_m = _MEMORY_KEY_FULL_RE.match(cleaned)
    if full_m:
        year = int(full_m.group(1))
        month_day = f"{full_m.group(2)}-{full_m.group(3)}"
    else:
        md_m = _MEMORY_KEY_MD_RE.match(cleaned)
        if md_m:
            month_day = f"{md_m.group(1)}-{md_m.group(2)}"

    conn.execute(
        """
        INSERT OR IGNORE INTO memory_dismissals (month_day, year, memory_key)
        VALUES (?, ?, ?)
        """,
        (month_day, year, cleaned),
    )
    return True


def undismiss_memory(conn: sqlite3.Connection, memory_key: str) -> bool:
    """Remove a previously dismissed On This Day memory_key cleanly (idempotent)."""
    cleaned = memory_key.strip()
    if not cleaned:
        raise ValueError("memory_key must not be empty")

    full_m = _MEMORY_KEY_FULL_RE.match(cleaned)
    if full_m:
        year = int(full_m.group(1))
        month_day = f"{full_m.group(2)}-{full_m.group(3)}"
        cur = conn.execute(
            """
            DELETE FROM memory_dismissals
            WHERE memory_key = ?
               OR (month_day = ? AND year = ?)
            """,
            (cleaned, month_day, year),
        )
        return cur.rowcount > 0

    md_m = _MEMORY_KEY_MD_RE.match(cleaned)
    if md_m:
        month_day = f"{md_m.group(1)}-{md_m.group(2)}"
        cur = conn.execute(
            """
            DELETE FROM memory_dismissals
            WHERE memory_key = ?
               OR (month_day = ? AND year IS NULL)
            """,
            (cleaned, month_day),
        )
        return cur.rowcount > 0

    cur = conn.execute(
        "DELETE FROM memory_dismissals WHERE memory_key = ?",
        (cleaned,),
    )
    return cur.rowcount > 0
