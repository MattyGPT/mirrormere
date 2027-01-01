"""Database queries for the Phone Inbox & Smart Filing Engine."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.models import LibraryCreate

LibraryRole = Literal["main", "inbox"]

EVENT_GROUP_GAP_SECONDS = 6 * 3600  # 6 hours


def _parse_iso_utc(raw: str) -> datetime | None:
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _parse_json_str_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()]
    except json.JSONDecodeError:
        pass
    return []


def _format_inbox_location(
    city_name: str | None,
    admin1_name: str | None,
    country_name: str | None,
    display_path: str | None,
) -> str | None:
    if city_name and admin1_name:
        return f"{city_name}, {admin1_name}"
    if city_name and country_name:
        return f"{city_name}, {country_name}"
    if city_name:
        return city_name
    if admin1_name and country_name:
        return f"{admin1_name}, {country_name}"
    if country_name:
        return country_name
    return display_path


def _format_human_date(date_label: str) -> str:
    try:
        dt = datetime.strptime(date_label, "%Y-%m-%d")
        return f"{dt.strftime('%b')} {dt.day}, {dt.year}"
    except ValueError:
        return date_label


def _row_to_inbox_library(row: sqlite3.Row) -> dict[str, Any]:
    role = str(row["role"]) if row["role"] in ("main", "inbox") else "main"
    return {
        "id": int(row["id"]),
        "name": str(row["name"]),
        "root_path": str(row["root_path"]),
        "role": role,
        "asset_count": int(row["asset_count"]),
        "indexed_count": int(row["indexed_count"]),
    }


def _ensure_inbox_ignored_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS inbox_ignored_assets (
            asset_id INTEGER PRIMARY KEY,
            ignored_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        )
        """
    )


def _inbox_ignored_table_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'inbox_ignored_assets'"
    ).fetchone()
    return row is not None


def ignore_inbox_assets(conn: sqlite3.Connection, asset_ids: list[int]) -> int:
    """Mark specific inbox assets as ignored (hidden from default Inbox queue)."""
    unique_ids = list(dict.fromkeys(int(a) for a in asset_ids))
    if not unique_ids:
        return 0
    _ensure_inbox_ignored_table(conn)
    ph = ",".join("?" for _ in unique_ids)
    valid_rows = conn.execute(
        f"""
        SELECT a.id
        FROM assets a
        JOIN libraries lib ON lib.id = a.library_id
        WHERE lib.role = 'inbox'
          AND a.status = 'active'
          AND a.id IN ({ph})
        """,
        unique_ids,
    ).fetchall()
    valid_ids = [int(r["id"]) for r in valid_rows]
    if not valid_ids:
        return 0
    conn.executemany(
        "INSERT OR IGNORE INTO inbox_ignored_assets (asset_id) VALUES (?)",
        [(aid,) for aid in valid_ids],
    )
    return len(valid_ids)


def ignore_all_inbox_assets(
    conn: sqlite3.Connection,
    *,
    library_id: int | None = None,
) -> int:
    """Mark all currently un-ignored active inbox assets (optionally for one inbox library) as ignored."""
    _ensure_inbox_ignored_table(conn)
    if library_id is not None:
        lib = get_inbox_library(conn, library_id)
        if lib is None:
            raise LookupError(f"Library {library_id} not found")
        if lib["role"] != "inbox":
            raise ValueError(f"Library {library_id} is not configured with role='inbox'")
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO inbox_ignored_assets (asset_id)
            SELECT a.id
            FROM assets a
            WHERE a.library_id = ?
              AND a.status = 'active'
              AND a.primary_asset_id IS NULL
            """,
            (int(library_id),),
        )
        return int(cur.rowcount or 0)

    cur = conn.execute(
        """
        INSERT OR IGNORE INTO inbox_ignored_assets (asset_id)
        SELECT a.id
        FROM assets a
        JOIN libraries lib ON lib.id = a.library_id
        WHERE lib.role = 'inbox'
          AND a.status = 'active'
          AND a.primary_asset_id IS NULL
        """
    )
    return int(cur.rowcount or 0)


def unignore_inbox_assets(conn: sqlite3.Connection, asset_ids: list[int]) -> int:
    """Restore ignored inbox assets back into the default Inbox queue."""
    unique_ids = list(dict.fromkeys(int(a) for a in asset_ids))
    if not unique_ids:
        return 0
    _ensure_inbox_ignored_table(conn)
    ph = ",".join("?" for _ in unique_ids)
    cur = conn.execute(
        f"DELETE FROM inbox_ignored_assets WHERE asset_id IN ({ph})",
        unique_ids,
    )
    return int(cur.rowcount or 0)


def count_ignored_inbox_assets(
    conn: sqlite3.Connection,
    target_lib_ids: list[int] | None = None,
) -> int:
    """Count active top-level inbox assets currently marked as ignored."""
    if not _inbox_ignored_table_exists(conn):
        return 0
    if target_lib_ids is not None:
        if not target_lib_ids:
            return 0
        ph = ",".join("?" for _ in target_lib_ids)
        row = conn.execute(
            f"""
            SELECT COUNT(*) AS cnt
            FROM assets a
            JOIN inbox_ignored_assets ig ON ig.asset_id = a.id
            WHERE a.library_id IN ({ph})
              AND a.status = 'active'
              AND a.primary_asset_id IS NULL
            """,
            target_lib_ids,
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM assets a
            JOIN libraries lib ON lib.id = a.library_id
            JOIN inbox_ignored_assets ig ON ig.asset_id = a.id
            WHERE lib.role = 'inbox'
              AND a.status = 'active'
              AND a.primary_asset_id IS NULL
            """
        ).fetchone()
    return int(row["cnt"]) if row is not None else 0


def list_inbox_and_main_libraries(
    conn: sqlite3.Connection,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (inbox_libraries, main_libraries) with active and indexed asset counts."""
    has_ignored = _inbox_ignored_table_exists(conn)
    ignored_filter = (
        "AND (lib.role != 'inbox' OR NOT EXISTS (SELECT 1 FROM inbox_ignored_assets ig WHERE ig.asset_id = a.id))"
        if has_ignored
        else ""
    )
    rows = conn.execute(
        f"""
        SELECT
            lib.id,
            lib.name,
            lib.root_path,
            lib.role,
            (
                SELECT COUNT(*)
                FROM assets a
                WHERE a.library_id = lib.id
                  AND a.status = 'active'
                  AND a.primary_asset_id IS NULL
                  {ignored_filter}
            ) AS asset_count,
            (
                SELECT COUNT(*)
                FROM assets a
                WHERE a.library_id = lib.id
                  AND a.status = 'active'
                  AND a.primary_asset_id IS NULL
                  {ignored_filter}
                  AND (
                      EXISTS (SELECT 1 FROM asset_proxies ap WHERE ap.asset_id = a.id)
                      OR EXISTS (SELECT 1 FROM asset_metadata am WHERE am.asset_id = a.id)
                      OR a.has_vlm = 1
                      OR a.has_faces = 1
                  )
            ) AS indexed_count
        FROM libraries lib
        ORDER BY lib.id ASC
        """
    ).fetchall()

    inbox_libs: list[dict[str, Any]] = []
    main_libs: list[dict[str, Any]] = []
    for row in rows:
        item = _row_to_inbox_library(row)
        if item["role"] == "inbox":
            inbox_libs.append(item)
        else:
            main_libs.append(item)
    return inbox_libs, main_libs


def get_inbox_library(conn: sqlite3.Connection, library_id: int) -> dict[str, Any] | None:
    """Return a single library with inbox role and indexing counts."""
    has_ignored = _inbox_ignored_table_exists(conn)
    ignored_filter = (
        "AND (lib.role != 'inbox' OR NOT EXISTS (SELECT 1 FROM inbox_ignored_assets ig WHERE ig.asset_id = a.id))"
        if has_ignored
        else ""
    )
    row = conn.execute(
        f"""
        SELECT
            lib.id,
            lib.name,
            lib.root_path,
            lib.role,
            (
                SELECT COUNT(*)
                FROM assets a
                WHERE a.library_id = lib.id
                  AND a.status = 'active'
                  AND a.primary_asset_id IS NULL
                  {ignored_filter}
            ) AS asset_count,
            (
                SELECT COUNT(*)
                FROM assets a
                WHERE a.library_id = lib.id
                  AND a.status = 'active'
                  AND a.primary_asset_id IS NULL
                  {ignored_filter}
                  AND (
                      EXISTS (SELECT 1 FROM asset_proxies ap WHERE ap.asset_id = a.id)
                      OR EXISTS (SELECT 1 FROM asset_metadata am WHERE am.asset_id = a.id)
                      OR a.has_vlm = 1
                      OR a.has_faces = 1
                  )
            ) AS indexed_count
        FROM libraries lib
        WHERE lib.id = ?
        """,
        (int(library_id),),
    ).fetchone()
    return _row_to_inbox_library(row) if row is not None else None


def configure_inbox_library(
    conn: sqlite3.Connection,
    *,
    library_id: int | None = None,
    root_path: str | None = None,
    name: str | None = None,
    role: LibraryRole = "inbox",
) -> dict[str, Any]:
    """Update an existing library's role or register a new library with the specified role."""
    is_inbox_flag = 1 if role == "inbox" else 0

    if library_id is not None:
        existing = get_inbox_library(conn, library_id)
        if existing is None:
            raise LookupError(f"Library {library_id} not found")

        if name is not None and name.strip():
            conn.execute(
                """
                UPDATE libraries
                SET role = ?,
                    is_inbox = ?,
                    name = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (role, is_inbox_flag, name.strip(), int(library_id)),
            )
        else:
            conn.execute(
                """
                UPDATE libraries
                SET role = ?,
                    is_inbox = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (role, is_inbox_flag, int(library_id)),
            )
        updated = get_inbox_library(conn, library_id)
        assert updated is not None
        return updated

    if not root_path or not root_path.strip():
        raise ValueError("Either library_id or root_path must be provided")

    normalized_root = str(Path(root_path).expanduser().resolve())
    existing_by_path = conn.execute(
        "SELECT id FROM libraries WHERE root_path = ?",
        (normalized_root,),
    ).fetchone()

    if existing_by_path is not None:
        return configure_inbox_library(
            conn,
            library_id=int(existing_by_path["id"]),
            name=name,
            role=role,
        )

    resolved_name = (name or "").strip() or Path(normalized_root).name or "Inbox"
    created = libs_q.create_library(
        conn,
        LibraryCreate(
            name=resolved_name,
            root_path=normalized_root,
            is_inbox=(role == "inbox"),
        ),
    )
    conn.execute(
        """
        UPDATE libraries
        SET role = ?,
            is_inbox = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (role, is_inbox_flag, created.id),
    )
    result = get_inbox_library(conn, created.id)
    assert result is not None
    return result


def _fetch_people_by_asset(
    conn: sqlite3.Connection,
    asset_ids: list[int],
) -> dict[int, list[str]]:
    if not asset_ids:
        return {}
    placeholders = ",".join("?" for _ in asset_ids)
    rows = conn.execute(
        f"""
        SELECT DISTINCT fd.asset_id, p.display_name
        FROM face_detections fd
        JOIN people p ON p.id = fd.person_id
        WHERE fd.asset_id IN ({placeholders})
          AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
          AND p.is_hidden = 0
          AND p.merged_into_person_id IS NULL
        ORDER BY p.display_name COLLATE NOCASE ASC
        """,
        asset_ids,
    ).fetchall()
    result: dict[int, list[str]] = {}
    for row in rows:
        result.setdefault(int(row["asset_id"]), []).append(str(row["display_name"]))
    return result


def _fetch_asset_tags_by_asset(
    conn: sqlite3.Connection,
    asset_ids: list[int],
) -> dict[int, list[str]]:
    if not asset_ids:
        return {}
    placeholders = ",".join("?" for _ in asset_ids)
    rows = conn.execute(
        f"""
        SELECT at.asset_id, t.display_name
        FROM asset_tags at
        JOIN tags t ON t.id = at.tag_id
        WHERE at.asset_id IN ({placeholders})
        ORDER BY at.confidence DESC, t.display_name COLLATE NOCASE ASC
        """,
        asset_ids,
    ).fetchall()
    result: dict[int, list[str]] = {}
    for row in rows:
        result.setdefault(int(row["asset_id"]), []).append(str(row["display_name"]))
    return result


def _fetch_main_duplicates_by_sha(
    conn: sqlite3.Connection,
    sha256_values: list[str],
) -> dict[str, dict[str, Any]]:
    unique_shas = sorted({s for s in sha256_values if s})
    if not unique_shas:
        return {}
    placeholders = ",".join("?" for _ in unique_shas)
    rows = conn.execute(
        f"""
        SELECT a.id, a.rel_path, a.sha256
        FROM assets a
        JOIN libraries lib ON lib.id = a.library_id
        WHERE lib.role = 'main'
          AND a.status = 'active'
          AND a.sha256 IN ({placeholders})
        ORDER BY a.id ASC
        """,
        unique_shas,
    ).fetchall()
    matches: dict[str, dict[str, Any]] = {}
    for row in rows:
        sha = str(row["sha256"])
        if sha not in matches:
            matches[sha] = {
                "asset_id": int(row["id"]),
                "rel_path": str(row["rel_path"]),
                "match_type": "exact",
            }
    return matches


def get_inbox_overview(
    conn: sqlite3.Connection,
    *,
    library_id: int | None = None,
    limit: int = 120,
    offset: int = 0,
    show_ignored: bool = False,
) -> dict[str, Any]:
    """Return event-grouped inbox items, indexing readiness counts, and cross-library duplicates."""
    inbox_libs, main_libs = list_inbox_and_main_libraries(conn)
    clamped_limit = max(1, min(int(limit), 500))
    clamped_offset = max(0, int(offset))

    if library_id is not None:
        lib = get_inbox_library(conn, library_id)
        if lib is None:
            raise LookupError(f"Library {library_id} not found")
        if lib["role"] != "inbox":
            raise ValueError(f"Library {library_id} is not configured with role='inbox'")
        target_lib_ids = [int(library_id)]
    else:
        target_lib_ids = [int(lib["id"]) for lib in inbox_libs]

    empty_summary = {
        "total": 0,
        "thumbs_done": 0,
        "exif_done": 0,
        "faces_done": 0,
        "vlm_done": 0,
        "duplicates_in_main": 0,
    }
    if not target_lib_ids:
        return {
            "inbox_libraries": inbox_libs,
            "main_libraries": main_libs,
            "total_items": 0,
            "ignored_count": 0,
            "indexed_summary": empty_summary,
            "groups": [],
            "has_more": False,
            "next_offset": None,
        }

    has_ignored_table = _inbox_ignored_table_exists(conn)
    ignored_count = count_ignored_inbox_assets(conn, target_lib_ids)
    if show_ignored and not has_ignored_table:
        return {
            "inbox_libraries": inbox_libs,
            "main_libraries": main_libs,
            "total_items": 0,
            "ignored_count": 0,
            "indexed_summary": empty_summary,
            "groups": [],
            "has_more": False,
            "next_offset": None,
        }

    if has_ignored_table:
        ignore_clause = (
            "AND EXISTS (SELECT 1 FROM inbox_ignored_assets ig WHERE ig.asset_id = a.id)"
            if show_ignored
            else "AND NOT EXISTS (SELECT 1 FROM inbox_ignored_assets ig WHERE ig.asset_id = a.id)"
        )
    else:
        ignore_clause = ""

    lib_placeholders = ",".join("?" for _ in target_lib_ids)

    summary_row = conn.execute(
        f"""
        SELECT
            COUNT(*) AS total,
            COALESCE(SUM(CASE
                WHEN EXISTS (SELECT 1 FROM asset_proxies ap WHERE ap.asset_id = a.id)
                THEN 1 ELSE 0
            END), 0) AS thumbs_done,
            COALESCE(SUM(CASE
                WHEN EXISTS (SELECT 1 FROM asset_metadata am WHERE am.asset_id = a.id)
                THEN 1 ELSE 0
            END), 0) AS exif_done,
            COALESCE(SUM(CASE
                WHEN a.has_faces = 1
                  OR EXISTS (SELECT 1 FROM face_detections fd WHERE fd.asset_id = a.id)
                  OR EXISTS (
                      SELECT 1 FROM jobs j
                      WHERE j.asset_id = a.id
                        AND j.job_type = 'face_detect'
                        AND j.status = 'succeeded'
                  )
                THEN 1 ELSE 0
            END), 0) AS faces_done,
            COALESCE(SUM(CASE
                WHEN a.has_vlm = 1
                  OR EXISTS (SELECT 1 FROM vlm_annotations v WHERE v.asset_id = a.id AND v.is_active = 1)
                THEN 1 ELSE 0
            END), 0) AS vlm_done,
            COALESCE(SUM(CASE
                WHEN a.sha256 IS NOT NULL AND a.sha256 != '' AND EXISTS (
                    SELECT 1
                    FROM assets m
                    JOIN libraries ml ON ml.id = m.library_id
                    WHERE ml.role = 'main'
                      AND m.status = 'active'
                      AND m.sha256 = a.sha256
                )
                THEN 1 ELSE 0
            END), 0) AS duplicates_in_main
        FROM assets a
        WHERE a.library_id IN ({lib_placeholders})
          AND a.status = 'active'
          AND a.primary_asset_id IS NULL
          {ignore_clause}
        """,
        target_lib_ids,
    ).fetchone()

    total_items = int(summary_row["total"]) if summary_row is not None else 0
    indexed_summary = {
        "total": total_items,
        "thumbs_done": int(summary_row["thumbs_done"]) if summary_row is not None else 0,
        "exif_done": int(summary_row["exif_done"]) if summary_row is not None else 0,
        "faces_done": int(summary_row["faces_done"]) if summary_row is not None else 0,
        "vlm_done": int(summary_row["vlm_done"]) if summary_row is not None else 0,
        "duplicates_in_main": (
            int(summary_row["duplicates_in_main"]) if summary_row is not None else 0
        ),
    }

    rows = conn.execute(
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
            a.captured_year,
            a.captured_month,
            a.captured_day,
            a.rating,
            a.flag,
            a.duration_ms,
            a.burst_group_id,
            COALESCE(bg.frame_count, 1) AS burst_count,
            a.sharpness_score,
            a.file_size,
            a.aesthetic_score,
            a.is_clutter_candidate,
            a.video_sprite_rel_path,
            a.video_sprite_meta_json,
            a.sha256,
            a.has_parametric_edits,
            a.has_generative_variants,
            l.city_name,
            l.admin1_name,
            l.country_name,
            l.display_path,
            v.scene_summary,
            v.dominant_colors_json,
            v.tags_json,
            EXISTS (
                SELECT 1 FROM asset_edit_stacks es
                WHERE es.asset_id = a.id AND es.is_active = 1
            ) AS has_active_edit_stack,
            EXISTS (
                SELECT 1 FROM asset_variants av
                WHERE av.asset_id = a.id AND av.status != 'deleted'
            ) AS has_active_variant,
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
        WHERE a.library_id IN ({lib_placeholders})
          AND a.status = 'active'
          AND a.primary_asset_id IS NULL
          {ignore_clause}
        ORDER BY a.captured_at_utc DESC, a.id DESC
        LIMIT ? OFFSET ?
        """,
        [*target_lib_ids, clamped_limit + 1, clamped_offset],
    ).fetchall()

    has_more = len(rows) > clamped_limit
    page_rows = rows[:clamped_limit]
    next_offset = (clamped_offset + len(page_rows)) if has_more else None

    asset_ids = [int(r["id"]) for r in page_rows]
    people_by_asset = _fetch_people_by_asset(conn, asset_ids)
    extra_tags_by_asset = _fetch_asset_tags_by_asset(conn, asset_ids)
    main_dups_by_sha = _fetch_main_duplicates_by_sha(
        conn,
        [str(r["sha256"]) for r in page_rows if r["sha256"]],
    )

    enriched_items: list[tuple[dict[str, Any], datetime | None, str, str | None]] = []
    for row in page_rows:
        aid = int(row["id"])
        summary = assets_q.row_to_summary(row)
        vlm_tags = _parse_json_str_list(row["tags_json"])
        if not vlm_tags and aid in extra_tags_by_asset:
            vlm_tags = extra_tags_by_asset[aid][:12]
        loc_label = _format_inbox_location(
            row["city_name"],
            row["admin1_name"],
            row["country_name"],
            row["display_path"],
        )
        short_city = str(row["city_name"]) if row["city_name"] else loc_label
        sha = str(row["sha256"]) if row["sha256"] else ""
        dup_match = main_dups_by_sha.get(sha) if sha else None

        captured_raw = str(row["captured_at_utc"])
        captured_dt = _parse_iso_utc(captured_raw)
        cy = row["captured_year"]
        cm = row["captured_month"]
        cd = row["captured_day"]
        tz_off = row["captured_tz_offset_min"]
        if cy is not None and cm is not None and cd is not None:
            date_label = f"{int(cy):04d}-{int(cm):02d}-{int(cd):02d}"
        elif captured_dt is not None and tz_off is not None:
            local_dt = captured_dt + timedelta(minutes=int(tz_off))
            date_label = local_dt.strftime("%Y-%m-%d")
        else:
            date_label = captured_raw[:10] if len(captured_raw) >= 10 else "unknown"

        item_dict = {
            "asset": summary,
            "library_id": int(row["library_id"]),
            "rel_path": str(row["rel_path"]),
            "people_names": people_by_asset.get(aid, []),
            "location_label": loc_label,
            "vlm_tags": vlm_tags,
            "has_edits": bool(row["has_parametric_edits"]) or bool(row["has_active_edit_stack"]),
            "has_variants": (
                bool(row["has_generative_variants"]) or bool(row["has_active_variant"])
            ),
            "duplicate_in_main": dup_match,
        }
        enriched_items.append((item_dict, captured_dt, date_label, short_city))

    # Group items into coherent shoot/event batches (gap <= 6 hours)
    raw_groups: list[list[tuple[dict[str, Any], datetime | None, str, str | None]]] = []
    max_gap = timedelta(seconds=EVENT_GROUP_GAP_SECONDS)
    for entry in enriched_items:
        if not raw_groups:
            raw_groups.append([entry])
            continue
        prev_entry = raw_groups[-1][-1]
        prev_dt = prev_entry[1]
        cur_dt = entry[1]
        if prev_dt is not None and cur_dt is not None:
            same_batch = abs(prev_dt - cur_dt) <= max_gap
        else:
            same_batch = prev_entry[2] == entry[2]
        if same_batch:
            raw_groups[-1].append(entry)
        else:
            raw_groups.append([entry])

    date_group_counters: Counter[str] = Counter()
    groups_out: list[dict[str, Any]] = []
    for batch in raw_groups:
        primary_date = batch[0][2]
        seq = date_group_counters[primary_date]
        date_group_counters[primary_date] += 1
        group_id = f"{primary_date}_{seq}"

        loc_counts: Counter[str] = Counter()
        city_counts: Counter[str] = Counter()
        people_counts: Counter[str] = Counter()
        items_list: list[dict[str, Any]] = []

        for item_dict, _dt, _dlabel, short_city in batch:
            items_list.append(item_dict)
            if item_dict["location_label"]:
                loc_counts[item_dict["location_label"]] += 1
            if short_city:
                city_counts[short_city] += 1
            for pname in item_dict["people_names"]:
                people_counts[pname] += 1

        group_location = loc_counts.most_common(1)[0][0] if loc_counts else None
        title_place = city_counts.most_common(1)[0][0] if city_counts else None
        human_date = _format_human_date(primary_date)
        title = f"{human_date} · {title_place}" if title_place else human_date

        sorted_people = [
            name for name, _cnt in sorted(people_counts.items(), key=lambda kv: (-kv[1], kv[0].casefold()))
        ]

        groups_out.append(
            {
                "group_id": group_id,
                "title": title,
                "date_label": primary_date,
                "location_label": group_location,
                "people_names": sorted_people,
                "item_count": len(items_list),
                "items": items_list,
            }
        )

    return {
        "inbox_libraries": inbox_libs,
        "main_libraries": main_libs,
        "total_items": total_items,
        "ignored_count": ignored_count,
        "indexed_summary": indexed_summary,
        "groups": groups_out,
        "has_more": has_more,
        "next_offset": next_offset,
    }


@dataclass(slots=True)
class FolderProfile:
    folder: str
    asset_count: int = 0
    years: Counter[int] = field(default_factory=Counter)
    year_months: Counter[tuple[int, int]] = field(default_factory=Counter)
    people: Counter[str] = field(default_factory=Counter)
    cities: Counter[str] = field(default_factory=Counter)
    admin1s: Counter[str] = field(default_factory=Counter)
    countries: Counter[str] = field(default_factory=Counter)
    tags: Counter[str] = field(default_factory=Counter)


@dataclass(slots=True)
class AssetSuggestionSignals:
    asset_id: int
    library_id: int
    rel_path: str
    filename: str
    captured_at_utc: str
    captured_year: int
    captured_month: int
    captured_day: int
    city_name: str | None = None
    admin1_name: str | None = None
    country_name: str | None = None
    people: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)


def load_main_library_folder_profiles(
    conn: sqlite3.Connection,
    target_library_id: int,
) -> tuple[list[str], dict[str, FolderProfile], Counter[str]]:
    """Build per-folder metadata profiles for all active folders in target_library_id.

    Returns (sorted_existing_folders, profiles_by_folder, library_city_counts).
    """
    profiles: dict[str, FolderProfile] = {}
    city_totals: Counter[str] = Counter()

    # 1. Folder counts + year/month distributions
    ym_rows = conn.execute(
        """
        SELECT dir_path, captured_year, captured_month, COUNT(*) AS cnt
        FROM assets
        WHERE library_id = ?
          AND status = 'active'
          AND primary_asset_id IS NULL
          AND dir_path != ''
        GROUP BY dir_path, captured_year, captured_month
        """,
        (int(target_library_id),),
    ).fetchall()

    for row in ym_rows:
        folder = str(row["dir_path"]).strip("/")
        if not folder:
            continue
        prof = profiles.setdefault(folder, FolderProfile(folder=folder))
        cnt = int(row["cnt"])
        yr = int(row["captured_year"])
        mo = int(row["captured_month"])
        prof.asset_count += cnt
        prof.years[yr] += cnt
        prof.year_months[(yr, mo)] += cnt

    if not profiles:
        return [], {}, city_totals

    # 2. Named people per folder
    people_rows = conn.execute(
        """
        SELECT a.dir_path, p.display_name, COUNT(DISTINCT a.id) AS cnt
        FROM assets a
        JOIN face_detections fd ON fd.asset_id = a.id
        JOIN people p ON p.id = fd.person_id
        WHERE a.library_id = ?
          AND a.status = 'active'
          AND a.primary_asset_id IS NULL
          AND a.dir_path != ''
          AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
          AND p.is_hidden = 0
          AND p.merged_into_person_id IS NULL
        GROUP BY a.dir_path, p.display_name
        """,
        (int(target_library_id),),
    ).fetchall()
    for row in people_rows:
        folder = str(row["dir_path"]).strip("/")
        prof = profiles.get(folder)
        if prof is not None:
            prof.people[str(row["display_name"])] += int(row["cnt"])

    # 3. Locations per folder
    loc_rows = conn.execute(
        """
        SELECT a.dir_path, l.city_name, l.admin1_name, l.country_name, COUNT(*) AS cnt
        FROM assets a
        JOIN asset_locations l ON l.asset_id = a.id
        WHERE a.library_id = ?
          AND a.status = 'active'
          AND a.primary_asset_id IS NULL
          AND a.dir_path != ''
        GROUP BY a.dir_path, l.city_name, l.admin1_name, l.country_name
        """,
        (int(target_library_id),),
    ).fetchall()
    for row in loc_rows:
        folder = str(row["dir_path"]).strip("/")
        prof = profiles.get(folder)
        if prof is None:
            continue
        cnt = int(row["cnt"])
        if row["city_name"]:
            city = str(row["city_name"]).strip()
            prof.cities[city] += cnt
            city_totals[city] += cnt
        if row["admin1_name"]:
            prof.admin1s[str(row["admin1_name"]).strip()] += cnt
        if row["country_name"]:
            prof.countries[str(row["country_name"]).strip()] += cnt

    # 4. VLM tags & subjects per folder
    vlm_rows = conn.execute(
        """
        SELECT a.dir_path, v.tags_json, v.subjects_json, v.setting
        FROM assets a
        JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
        WHERE a.library_id = ?
          AND a.status = 'active'
          AND a.primary_asset_id IS NULL
          AND a.dir_path != ''
        """,
        (int(target_library_id),),
    ).fetchall()
    for row in vlm_rows:
        folder = str(row["dir_path"]).strip("/")
        prof = profiles.get(folder)
        if prof is None:
            continue
        tokens = set(_parse_json_str_list(row["tags_json"]))
        tokens.update(_parse_json_str_list(row["subjects_json"]))
        if row["setting"]:
            tokens.add(str(row["setting"]).strip())
        for tok in tokens:
            cleaned = tok.casefold()
            if cleaned:
                prof.tags[cleaned] += 1

    # Also include explicit asset_tags
    tag_rows = conn.execute(
        """
        SELECT a.dir_path, LOWER(t.display_name) AS tag_name, COUNT(DISTINCT a.id) AS cnt
        FROM assets a
        JOIN asset_tags at ON at.asset_id = a.id
        JOIN tags t ON t.id = at.tag_id
        WHERE a.library_id = ?
          AND a.status = 'active'
          AND a.primary_asset_id IS NULL
          AND a.dir_path != ''
        GROUP BY a.dir_path, LOWER(t.display_name)
        """,
        (int(target_library_id),),
    ).fetchall()
    for row in tag_rows:
        folder = str(row["dir_path"]).strip("/")
        prof = profiles.get(folder)
        if prof is not None and row["tag_name"]:
            prof.tags[str(row["tag_name"]).strip()] += int(row["cnt"])

    existing_folders = sorted(profiles.keys(), key=lambda p: p.casefold())
    return existing_folders, profiles, city_totals


def load_assets_for_suggestion(
    conn: sqlite3.Connection,
    asset_ids: list[int],
) -> list[AssetSuggestionSignals]:
    """Load capture timestamp, location, people, and VLM tag signals for candidate assets."""
    clean_ids = list(dict.fromkeys(int(aid) for aid in asset_ids))
    if not clean_ids:
        return []

    placeholders = ",".join("?" for _ in clean_ids)
    rows = conn.execute(
        f"""
        SELECT
            a.id,
            a.library_id,
            a.rel_path,
            a.filename,
            a.captured_at_utc,
            a.captured_year,
            a.captured_month,
            a.captured_day,
            l.city_name,
            l.admin1_name,
            l.country_name,
            v.tags_json,
            v.subjects_json,
            v.setting
        FROM assets a
        LEFT JOIN asset_locations l ON l.asset_id = a.id
        LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
        WHERE a.id IN ({placeholders})
          AND a.status = 'active'
        """,
        clean_ids,
    ).fetchall()

    by_id = {int(r["id"]): r for r in rows}
    people_map = _fetch_people_by_asset(conn, list(by_id.keys()))
    extra_tags_map = _fetch_asset_tags_by_asset(conn, list(by_id.keys()))

    results: list[AssetSuggestionSignals] = []
    for aid in clean_ids:
        row = by_id.get(aid)
        if row is None:
            continue
        tags_set: list[str] = []
        seen_tags: set[str] = set()
        for raw_tag in (
            _parse_json_str_list(row["tags_json"])
            + _parse_json_str_list(row["subjects_json"])
            + ([str(row["setting"])] if row["setting"] else [])
            + extra_tags_map.get(aid, [])
        ):
            lowered = raw_tag.strip().casefold()
            if lowered and lowered not in seen_tags:
                seen_tags.add(lowered)
                tags_set.append(lowered)

        results.append(
            AssetSuggestionSignals(
                asset_id=aid,
                library_id=int(row["library_id"]),
                rel_path=str(row["rel_path"]),
                filename=str(row["filename"]),
                captured_at_utc=str(row["captured_at_utc"]),
                captured_year=int(row["captured_year"]),
                captured_month=int(row["captured_month"]),
                captured_day=int(row["captured_day"]),
                city_name=str(row["city_name"]).strip() if row["city_name"] else None,
                admin1_name=str(row["admin1_name"]).strip() if row["admin1_name"] else None,
                country_name=str(row["country_name"]).strip() if row["country_name"] else None,
                people=people_map.get(aid, []),
                tags=tags_set,
            )
        )
    return results


def get_asset_filing_context(
    conn: sqlite3.Connection,
    asset_id: int,
) -> dict[str, Any] | None:
    """Fetch an asset's library role/root, rel_path, capture timestamp, and camera metadata."""
    row = conn.execute(
        """
        SELECT
            a.id,
            a.library_id,
            a.rel_path,
            a.dir_path,
            a.filename,
            a.stem,
            a.ext,
            a.status,
            a.sha256,
            a.captured_at_utc,
            lib.root_path AS library_root_path,
            lib.role AS library_role,
            lib.name AS library_name,
            am.camera_make,
            am.camera_model
        FROM assets a
        JOIN libraries lib ON lib.id = a.library_id
        LEFT JOIN asset_metadata am ON am.asset_id = a.id
        WHERE a.id = ?
        """,
        (int(asset_id),),
    ).fetchone()
    if row is None:
        return None
    return dict(row)


def rel_path_exists_in_library(
    conn: sqlite3.Connection,
    library_id: int,
    rel_path: str,
) -> bool:
    """Return True if any asset row already occupies (library_id, rel_path)."""
    row = conn.execute(
        "SELECT 1 FROM assets WHERE library_id = ? AND rel_path = ? LIMIT 1",
        (int(library_id), rel_path),
    ).fetchone()
    return row is not None


def _update_vec_library_id(
    conn: sqlite3.Connection,
    asset_id: int,
    target_library_id: int,
) -> None:
    """Preserve sqlite-vec rows in-place with updated library_id metadata (zero re-embedding)."""
    try:
        txt_row = conn.execute(
            """
            SELECT embedding, captured_year, media_type, model_config_id
            FROM vec_text_embeddings
            WHERE asset_id = ?
            """,
            (int(asset_id),),
        ).fetchone()
        if txt_row is not None:
            conn.execute("DELETE FROM vec_text_embeddings WHERE asset_id = ?", (int(asset_id),))
            conn.execute(
                """
                INSERT INTO vec_text_embeddings (
                    asset_id, embedding, library_id, captured_year, media_type, model_config_id
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    int(asset_id),
                    txt_row["embedding"],
                    int(target_library_id),
                    int(txt_row["captured_year"]),
                    str(txt_row["media_type"]),
                    int(txt_row["model_config_id"]),
                ),
            )
    except sqlite3.OperationalError:
        pass

    try:
        img_row = conn.execute(
            """
            SELECT embedding, captured_year, media_type
            FROM vec_image_embeddings
            WHERE asset_id = ?
            """,
            (int(asset_id),),
        ).fetchone()
        if img_row is not None:
            conn.execute("DELETE FROM vec_image_embeddings WHERE asset_id = ?", (int(asset_id),))
            conn.execute(
                """
                INSERT INTO vec_image_embeddings (
                    asset_id, library_id, captured_year, media_type, embedding
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    int(asset_id),
                    int(target_library_id),
                    int(img_row["captured_year"]),
                    str(img_row["media_type"]),
                    img_row["embedding"],
                ),
            )
    except sqlite3.OperationalError:
        pass


def update_asset_in_place_after_move(
    conn: sqlite3.Connection,
    *,
    asset_id: int,
    source_library_id: int,
    source_rel_path: str,
    target_library_id: int,
    new_rel_path: str,
    new_dir_path: str,
    new_filename: str,
    new_stem: str,
    new_ext: str,
    file_size: int,
    mtime_ns: int,
    ctime_ns: int | None,
    dev_id: int | None,
    inode: int | None,
    sha256: str,
) -> int:
    """Update assets row in-place on move so all edits, faces, tags & embeddings transfer intact."""
    conn.execute(
        """
        UPDATE assets
        SET library_id = ?,
            rel_path = ?,
            dir_path = ?,
            filename = ?,
            stem = ?,
            ext = ?,
            file_size = ?,
            mtime_ns = ?,
            ctime_ns = ?,
            dev_id = ?,
            inode = ?,
            sha256 = ?,
            last_seen_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (
            int(target_library_id),
            new_rel_path,
            new_dir_path,
            new_filename,
            new_stem,
            new_ext,
            int(file_size),
            int(mtime_ns),
            int(ctime_ns) if ctime_ns is not None else None,
            int(dev_id) if dev_id is not None else None,
            int(inode) if inode is not None else None,
            sha256,
            int(asset_id),
        ),
    )

    if _inbox_ignored_table_exists(conn):
        conn.execute("DELETE FROM inbox_ignored_assets WHERE asset_id = ?", (int(asset_id),))

    # Keep existing cached proxies valid without regeneration.
    conn.execute(
        "UPDATE asset_proxies SET source_mtime_ns = ? WHERE asset_id = ?",
        (int(mtime_ns), int(asset_id)),
    )

    _update_vec_library_id(conn, asset_id, target_library_id)
    assets_q.sync_asset_search_doc(conn, asset_id)

    cur = conn.execute(
        """
        INSERT INTO inbox_filing_history (
            asset_id, source_library_id, source_rel_path,
            target_library_id, target_rel_path, action, trash_path
        )
        VALUES (?, ?, ?, ?, ?, 'moved', NULL)
        RETURNING id
        """,
        (
            int(asset_id),
            int(source_library_id),
            source_rel_path,
            int(target_library_id),
            new_rel_path,
        ),
    )
    return int(cur.fetchone()["id"])


def mark_asset_trashed(
    conn: sqlite3.Connection,
    *,
    asset_id: int,
    source_library_id: int,
    source_rel_path: str,
    trash_path: str,
) -> int:
    """Mark a trashed inbox asset inactive ('ignored') and record it in inbox_filing_history."""
    conn.execute(
        """
        UPDATE assets
        SET status = 'ignored',
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (int(asset_id),),
    )
    if _inbox_ignored_table_exists(conn):
        conn.execute("DELETE FROM inbox_ignored_assets WHERE asset_id = ?", (int(asset_id),))
    cur = conn.execute(
        """
        INSERT INTO inbox_filing_history (
            asset_id, source_library_id, source_rel_path,
            target_library_id, target_rel_path, action, trash_path
        )
        VALUES (?, ?, ?, ?, '', 'trashed', ?)
        RETURNING id
        """,
        (
            int(asset_id),
            int(source_library_id),
            source_rel_path,
            int(source_library_id),
            trash_path,
        ),
    )
    return int(cur.fetchone()["id"])
