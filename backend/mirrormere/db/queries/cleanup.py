"""Unified Clean Up triage hub queries: deduplicated counts, quality review, date conflicts & Keep dismissals."""

from __future__ import annotations

import sqlite3

from mirrormere.db.queries.assets import row_to_summary
from mirrormere.models import (
    CleanupCategory,
    CleanupItemOut,
    CleanupItemsResponse,
    CleanupMutationResponse,
    CleanupSummaryResponse,
)

_CLEANUP_ASSET_SELECT = """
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
    1 AS burst_count,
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
    0 AS has_blinking_face,
    l.city_name,
    l.admin1_name,
    l.country_name,
    l.display_path,
    v.scene_summary,
    v.dominant_colors_json,
    0 AS has_live_photo,
    0 AS has_raw_pair
"""

_CLEANUP_ASSET_JOINS = """
    LEFT JOIN asset_locations l ON l.asset_id = a.id
    LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
"""

_QUALITY_LABELS: dict[str, str] = {
    "too_dark": "Too dark",
    "too_bright": "Too bright",
    "blurry": "Blurry",
    "low_contrast": "Low contrast",
}

_SCREENSHOT_SQL = """(
    COALESCE(a.is_clutter_candidate, 0) = 1
    OR lower(a.filename) LIKE 'screenshot%'
    OR lower(a.filename) LIKE 'screen shot%'
    OR lower(a.filename) LIKE 'screen_shot%'
    OR lower(a.filename) LIKE 'bildschirmfoto%'
    OR lower(a.filename) LIKE 'capture d%cran%'
    OR lower(a.filename) LIKE 'captura de pantalla%'
)"""


def _is_non_favorite_sql() -> str:
    return "a.rating = 0 AND a.flag != 'pick'"


def _duplicate_redundant_and_groups(conn: sqlite3.Connection) -> tuple[int, set[int]]:
    """Return (unresolved_group_count, set_of_redundant_asset_ids) respecting cleanup_dismissed."""
    pair_rows = conn.execute(
        """
        SELECT ap.primary_asset_id, ap.secondary_asset_id
        FROM asset_pairs ap
        JOIN assets a1 ON a1.id = ap.primary_asset_id
        JOIN assets a2 ON a2.id = ap.secondary_asset_id
        WHERE ap.pair_type IN ('exact_duplicate', 'near_duplicate')
          AND ap.resolved_state = 'unresolved'
          AND ap.status = 'active'
          AND a1.status = 'active'
          AND a2.status = 'active'
          AND COALESCE(a1.cleanup_dismissed, 0) = 0
          AND COALESCE(a2.cleanup_dismissed, 0) = 0
        """
    ).fetchall()
    if not pair_rows:
        return 0, set()

    parent: dict[int, int] = {}

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    for pr in pair_rows:
        p = int(pr["primary_asset_id"])
        s = int(pr["secondary_asset_id"])
        parent.setdefault(p, p)
        parent.setdefault(s, s)
        _union(p, s)

    comps: dict[int, list[int]] = {}
    for node in parent:
        comps.setdefault(_find(node), []).append(node)

    redundant: set[int] = set()
    for members in comps.values():
        if len(members) > 1:
            # Reserve one leader per group; all others count as cleanup candidates
            members_sorted = sorted(members)
            redundant.update(members_sorted[1:])
    return len(comps), redundant


def get_cleanup_summary(conn: sqlite3.Connection) -> CleanupSummaryResponse:
    """Return deduplicated Clean Up counts across duplicates, quality issues, clutter & date conflicts."""
    dup_groups, dup_redundant = _duplicate_redundant_and_groups(conn)

    quality_ids = {
        int(r["id"])
        for r in conn.execute(
            f"""
            SELECT a.id
            FROM assets a
            WHERE a.status = 'active'
              AND a.primary_asset_id IS NULL
              AND a.media_type = 'photo'
              AND COALESCE(a.cleanup_dismissed, 0) = 0
              AND {_is_non_favorite_sql()}
              AND a.quality_issue IS NOT NULL
            """
        ).fetchall()
    }

    clutter_ids = {
        int(r["id"])
        for r in conn.execute(
            f"""
            SELECT a.id
            FROM assets a
            WHERE a.status = 'active'
              AND a.primary_asset_id IS NULL
              AND a.media_type = 'photo'
              AND COALESCE(a.cleanup_dismissed, 0) = 0
              AND {_is_non_favorite_sql()}
              AND {_SCREENSHOT_SQL}
            """
        ).fetchall()
    }

    date_conflict_ids = {
        int(r["id"])
        for r in conn.execute(
            """
            SELECT a.id
            FROM assets a
            WHERE a.status = 'active'
              AND a.primary_asset_id IS NULL
              AND COALESCE(a.cleanup_dismissed, 0) = 0
              AND (a.date_conflict_year IS NOT NULL OR a.date_origin = 'mtime')
            """
        ).fetchall()
    }

    dismissed_count = int(
        conn.execute(
            """
            SELECT COUNT(*)
            FROM assets
            WHERE status = 'active'
              AND primary_asset_id IS NULL
              AND COALESCE(cleanup_dismissed, 0) = 1
            """
        ).fetchone()[0]
    )

    # Deduplicated candidate count across all cleanup categories
    distinct_candidates = dup_redundant | quality_ids | clutter_ids | date_conflict_ids
    return CleanupSummaryResponse(
        total_candidates=len(distinct_candidates),
        duplicate_groups=dup_groups,
        duplicate_redundant_assets=len(dup_redundant),
        quality_count=len(quality_ids),
        clutter_count=len(clutter_ids),
        date_conflict_count=len(date_conflict_ids),
        dismissed_count=dismissed_count,
    )


def _reason_for_row(row: sqlite3.Row, category: CleanupCategory) -> str:
    if category == "quality":
        qi = str(row["quality_issue"] or "")
        return _QUALITY_LABELS.get(qi, "Low quality")
    if category == "clutter":
        fn = str(row["filename"] or "").lower()
        if any(
            fn.startswith(p)
            for p in ("screenshot", "screen shot", "screen_shot", "bildschirmfoto", "captura de pantalla")
        ):
            return "Screenshot"
        return "Clutter / Utility"
    if category == "date_conflicts":
        cy = row["date_conflict_year"]
        if cy is not None:
            return f"Date conflict (metadata says {int(cy)})"
        return "Estimated file timestamp"
    return "Kept (hidden from Clean Up)"


def list_cleanup_items(
    conn: sqlite3.Connection,
    *,
    category: CleanupCategory,
    limit: int = 50,
    offset: int = 0,
) -> CleanupItemsResponse:
    """List paginated actionable Clean Up items for a category."""
    lim = max(1, min(int(limit), 200))
    off = max(0, int(offset))

    if category == "quality":
        where_sql = f"""
            a.status = 'active'
            AND a.primary_asset_id IS NULL
            AND a.media_type = 'photo'
            AND COALESCE(a.cleanup_dismissed, 0) = 0
            AND {_is_non_favorite_sql()}
            AND a.quality_issue IS NOT NULL
        """
    elif category == "clutter":
        where_sql = f"""
            a.status = 'active'
            AND a.primary_asset_id IS NULL
            AND a.media_type = 'photo'
            AND COALESCE(a.cleanup_dismissed, 0) = 0
            AND {_is_non_favorite_sql()}
            AND {_SCREENSHOT_SQL}
        """
    elif category == "date_conflicts":
        where_sql = """
            a.status = 'active'
            AND a.primary_asset_id IS NULL
            AND COALESCE(a.cleanup_dismissed, 0) = 0
            AND (a.date_conflict_year IS NOT NULL OR a.date_origin = 'mtime')
        """
    else:  # dismissed
        where_sql = """
            a.status = 'active'
            AND a.primary_asset_id IS NULL
            AND COALESCE(a.cleanup_dismissed, 0) = 1
        """

    total = int(
        conn.execute(f"SELECT COUNT(*) FROM assets a WHERE {where_sql}").fetchone()[0]
    )
    rows = conn.execute(
        f"""
        SELECT {_CLEANUP_ASSET_SELECT}
        FROM assets a
        {_CLEANUP_ASSET_JOINS}
        WHERE {where_sql}
        ORDER BY a.captured_at_utc DESC, a.id DESC
        LIMIT ? OFFSET ?
        """,
        (lim, off),
    ).fetchall()

    items = [
        CleanupItemOut(
            asset=row_to_summary(r),
            category=category,
            reason=_reason_for_row(r, category),
        )
        for r in rows
    ]
    return CleanupItemsResponse(category=category, items=items, total_count=total)


def mark_cleanup_keep(
    conn: sqlite3.Connection,
    asset_ids: list[int],
) -> CleanupMutationResponse:
    """Hide assets from Clean Up suggestions without marking them as favorites/picks."""
    uniq = list(dict.fromkeys(int(a) for a in asset_ids))
    if not uniq:
        return CleanupMutationResponse(updated_count=0, dismissed_count=0)
    ph = ",".join("?" for _ in uniq)
    cur = conn.execute(
        f"""
        UPDATE assets
        SET cleanup_dismissed = 1,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id IN ({ph}) AND status = 'active'
        """,
        uniq,
    )
    dismissed_count = int(
        conn.execute(
            "SELECT COUNT(*) FROM assets WHERE status = 'active' AND primary_asset_id IS NULL AND cleanup_dismissed = 1"
        ).fetchone()[0]
    )
    return CleanupMutationResponse(
        updated_count=int(cur.rowcount),
        dismissed_count=dismissed_count,
    )


def review_cleanup_again(
    conn: sqlite3.Connection,
    asset_ids: list[int] | None = None,
) -> CleanupMutationResponse:
    """Restore kept/dismissed assets back into Clean Up review (all if asset_ids is None)."""
    if asset_ids:
        uniq = list(dict.fromkeys(int(a) for a in asset_ids))
        ph = ",".join("?" for _ in uniq)
        cur = conn.execute(
            f"""
            UPDATE assets
            SET cleanup_dismissed = 0,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id IN ({ph}) AND status = 'active' AND cleanup_dismissed = 1
            """,
            uniq,
        )
    else:
        cur = conn.execute(
            """
            UPDATE assets
            SET cleanup_dismissed = 0,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE status = 'active' AND cleanup_dismissed = 1
            """
        )
    dismissed_count = int(
        conn.execute(
            "SELECT COUNT(*) FROM assets WHERE status = 'active' AND primary_asset_id IS NULL AND cleanup_dismissed = 1"
        ).fetchone()[0]
    )
    return CleanupMutationResponse(
        updated_count=int(cur.rowcount),
        dismissed_count=dismissed_count,
    )
