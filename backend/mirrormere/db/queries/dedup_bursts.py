"""Non-destructive duplicate review and burst stack queries."""

from __future__ import annotations

import sqlite3
from typing import Any

from mirrormere.db.queries.assets import row_to_summary
from mirrormere.models import (
    AssetSummary,
    BurstFrameOut,
    BurstGroupDetail,
    BurstGroupOut,
    DuplicateListResponse,
    DuplicatePairOut,
    DuplicateResolveAction,
    DuplicateResolveResponse,
)


def _fetch_summaries_by_ids(
    conn: sqlite3.Connection,
    asset_ids: list[int],
) -> dict[int, AssetSummary]:
    if not asset_ids:
        return {}
    unique_ids = list(dict.fromkeys(asset_ids))
    placeholders = ",".join("?" for _ in unique_ids)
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
            a.rating,
            a.flag,
            a.duration_ms,
            a.burst_group_id,
            COALESCE(bg.frame_count, 1) AS burst_count,
            a.sharpness_score,
            a.file_size,
            l.city_name,
            l.admin1_name,
            l.country_name,
            l.display_path,
            v.scene_summary,
            v.dominant_colors_json,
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
        WHERE a.id IN ({placeholders})
        """,
        unique_ids,
    ).fetchall()
    return {int(r["id"]): row_to_summary(r) for r in rows}


def list_duplicates(
    conn: sqlite3.Connection,
    *,
    pair_type: str = "all",
    include_resolved: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> DuplicateListResponse:
    """List exact and/or near duplicate pairs with hydrated primary and secondary summaries."""
    clamped_limit = max(1, min(int(limit), 200))
    clamped_offset = max(0, int(offset))

    where: list[str] = []
    params: list[Any] = []

    if pair_type in ("exact", "exact_duplicate"):
        where.append("ap.pair_type = 'exact_duplicate'")
    elif pair_type in ("near", "near_duplicate"):
        where.append("ap.pair_type = 'near_duplicate'")
    else:
        where.append("ap.pair_type IN ('exact_duplicate', 'near_duplicate')")

    if not include_resolved:
        where.append("ap.resolved_state = 'unresolved'")
        where.append("ap.status = 'active'")

    where_sql = " AND ".join(where)

    total_count = int(
        conn.execute(
            f"SELECT COUNT(*) FROM asset_pairs ap WHERE {where_sql}",
            params,
        ).fetchone()[0]
    )

    pair_rows = conn.execute(
        f"""
        SELECT
            ap.id,
            ap.pair_type,
            ap.primary_asset_id,
            ap.secondary_asset_id,
            ap.distance,
            ap.similarity_score,
            ap.resolved_state,
            ap.status
        FROM asset_pairs ap
        WHERE {where_sql}
        ORDER BY
            CASE ap.pair_type WHEN 'exact_duplicate' THEN 0 ELSE 1 END ASC,
            COALESCE(ap.distance, 1.0 - COALESCE(ap.similarity_score, 0.0)) ASC,
            ap.id ASC
        LIMIT ? OFFSET ?
        """,
        [*params, clamped_limit, clamped_offset],
    ).fetchall()

    needed_ids: list[int] = []
    for pr in pair_rows:
        needed_ids.append(int(pr["primary_asset_id"]))
        needed_ids.append(int(pr["secondary_asset_id"]))

    summaries = _fetch_summaries_by_ids(conn, needed_ids)

    items: list[DuplicatePairOut] = []
    for pr in pair_rows:
        pid = int(pr["primary_asset_id"])
        sid = int(pr["secondary_asset_id"])
        p_sum = summaries.get(pid)
        s_sum = summaries.get(sid)
        if p_sum is None or s_sum is None:
            continue

        dist: float | None = None
        if pr["distance"] is not None:
            dist = float(pr["distance"])
        elif pr["similarity_score"] is not None:
            dist = round(max(0.0, 1.0 - float(pr["similarity_score"])), 4)

        items.append(
            DuplicatePairOut(
                pair_id=int(pr["id"]),
                pair_type=pr["pair_type"],
                distance=dist,
                primary_asset=p_sum,
                secondary_asset=s_sum,
                status=str(pr["resolved_state"]),
            )
        )

    return DuplicateListResponse(items=items, total_count=total_count)


def resolve_duplicate(
    conn: sqlite3.Connection,
    pair_id: int,
    action: DuplicateResolveAction,
) -> DuplicateResolveResponse | None:
    """Resolve a duplicate pair non-destructively (catalog metadata only; zero disk touches)."""
    row = conn.execute(
        """
        SELECT id, secondary_asset_id
        FROM asset_pairs
        WHERE id = ?
          AND pair_type IN ('exact_duplicate', 'near_duplicate')
        """,
        (pair_id,),
    ).fetchone()
    if row is None:
        return None

    secondary_id = int(row["secondary_asset_id"])

    if action == "hide_secondary":
        new_state = "hidden_secondary"
        conn.execute(
            """
            UPDATE assets
            SET status = 'hidden_in_app',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (secondary_id,),
        )
        conn.execute(
            """
            UPDATE asset_pairs
            SET resolved_state = ?,
                resolved_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (new_state, pair_id),
        )
    elif action == "ignore_pair":
        new_state = "ignored_pair"
        conn.execute(
            """
            UPDATE asset_pairs
            SET status = 'dismissed',
                resolved_state = ?,
                resolved_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (new_state, pair_id),
        )
    elif action == "keep_both":
        new_state = "kept_both"
        conn.execute(
            """
            UPDATE asset_pairs
            SET resolved_state = ?,
                resolved_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (new_state, pair_id),
        )
    else:
        raise ValueError(f"Unsupported duplicate resolution action: {action!r}")

    return DuplicateResolveResponse(pair_id=pair_id, status=new_state)


def get_burst_group_detail(
    conn: sqlite3.Connection,
    burst_group_id: int,
) -> BurstGroupDetail | None:
    """Fetch a burst group and all member frames with sharpness and winner indicators."""
    bg = conn.execute(
        """
        SELECT id, best_asset_id, representative_asset_id, frame_count,
               started_at_utc, ended_at_utc
        FROM burst_groups
        WHERE id = ?
        """,
        (burst_group_id,),
    ).fetchone()
    if bg is None:
        return None

    frame_rows = conn.execute(
        """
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
            a.rating,
            a.flag,
            a.duration_ms,
            a.burst_group_id,
            ? AS burst_count,
            a.sharpness_score,
            a.file_size,
            l.city_name,
            l.admin1_name,
            l.country_name,
            l.display_path,
            v.scene_summary,
            v.dominant_colors_json,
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
        LEFT JOIN asset_locations l ON l.asset_id = a.id
        LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
        WHERE a.burst_group_id = ?
          AND a.status = 'active'
        ORDER BY a.captured_at_utc ASC, a.id ASC
        """,
        (int(bg["frame_count"]), burst_group_id),
    ).fetchall()

    best_id = bg["best_asset_id"] if bg["best_asset_id"] is not None else bg["representative_asset_id"]
    best_id_int = int(best_id) if best_id is not None else None
    if best_id_int is None and frame_rows:
        best_id_int = int(frame_rows[0]["id"])

    frames: list[BurstFrameOut] = []
    for row in frame_rows:
        summary = row_to_summary(row)
        frames.append(
            BurstFrameOut(
                **summary.model_dump(),
                is_best=(summary.id == best_id_int),
            )
        )

    cover_url = f"/media/proxy/{best_id_int}/micro_320" if best_id_int is not None else None
    group_out = BurstGroupOut(
        id=int(bg["id"]),
        best_asset_id=best_id_int,
        frame_count=len(frames) if frames else int(bg["frame_count"]),
        captured_start_utc=str(bg["started_at_utc"]),
        captured_end_utc=str(bg["ended_at_utc"]),
        cover_micro_url=cover_url,
    )
    return BurstGroupDetail(group=group_out, frames=frames)


def pick_burst_winner(
    conn: sqlite3.Connection,
    burst_group_id: int,
    asset_id: int,
    *,
    mark_pick: bool = False,
) -> BurstGroupDetail | None:
    """Update burst_groups.best_asset_id to the user-selected frame (optionally flagging pick)."""
    bg = conn.execute("SELECT id FROM burst_groups WHERE id = ?", (burst_group_id,)).fetchone()
    if bg is None:
        return None

    member = conn.execute(
        "SELECT id FROM assets WHERE id = ? AND burst_group_id = ?",
        (asset_id, burst_group_id),
    ).fetchone()
    if member is None:
        raise ValueError(f"Asset {asset_id} does not belong to burst group {burst_group_id}")

    conn.execute(
        """
        UPDATE burst_groups
        SET best_asset_id = ?,
            representative_asset_id = ?,
            selection_source = 'user',
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (asset_id, asset_id, burst_group_id),
    )

    if mark_pick:
        conn.execute(
            """
            UPDATE assets
            SET flag = 'pick',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (asset_id,),
        )

    return get_burst_group_detail(conn, burst_group_id)
