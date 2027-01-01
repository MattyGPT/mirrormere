"""Non-destructive duplicate review and burst stack queries."""

from __future__ import annotations

import sqlite3
from typing import Any

from mirrormere.db.queries.assets import row_to_summary
from mirrormere.db.queries.edits_cloud import _row_to_variant
from mirrormere.models import (
    AssetSummary,
    AssetVariantOut,
    BurstFrameOut,
    BurstGroupDetail,
    BurstGroupOut,
    DuplicateGroupListResponse,
    DuplicateGroupMemberOut,
    DuplicateGroupOut,
    DuplicateGroupType,
    DuplicateListResponse,
    DuplicatePairOut,
    DuplicatePickBestResponse,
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
            a.captured_tz_offset_min,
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


def _fetch_face_counts_by_ids(
    conn: sqlite3.Connection,
    asset_ids: list[int],
) -> dict[int, int]:
    if not asset_ids:
        return {}
    unique_ids = list(dict.fromkeys(asset_ids))
    placeholders = ",".join("?" for _ in unique_ids)
    rows = conn.execute(
        f"""
        SELECT asset_id, COUNT(*) AS face_count
        FROM face_detections
        WHERE asset_id IN ({placeholders})
          AND assignment_state != 'ignored_non_face'
        GROUP BY asset_id
        """,
        unique_ids,
    ).fetchall()
    return {int(r["asset_id"]): int(r["face_count"]) for r in rows}


def _fetch_synthesized_variants_by_asset_ids(
    conn: sqlite3.Connection,
    asset_ids: list[int],
) -> dict[int, list[AssetVariantOut]]:
    if not asset_ids:
        return {}
    unique_ids = list(dict.fromkeys(asset_ids))
    placeholders = ",".join("?" for _ in unique_ids)
    rows = conn.execute(
        f"""
        SELECT *
        FROM asset_variants
        WHERE variant_type = 'best_take_synthesis'
          AND status != 'deleted'
          AND asset_id IN ({placeholders})
        ORDER BY created_at DESC, id DESC
        """,
        unique_ids,
    ).fetchall()
    by_asset: dict[int, list[AssetVariantOut]] = {}
    for row in rows:
        variant = _row_to_variant(row)
        by_asset.setdefault(variant.asset_id, []).append(variant)
    return by_asset


def _member_rank_key(summary: AssetSummary) -> tuple[int, int, float, int, int]:
    """Deterministic ranking key: rating -> pixel count -> sharpness -> file size -> lowest ID."""
    pixels = int(summary.width or 0) * int(summary.height or 0)
    sharpness = float(summary.sharpness_score) if summary.sharpness_score is not None else -1.0
    byte_size = int(summary.byte_size or 0)
    return (
        int(summary.rating or 0),
        pixels,
        sharpness,
        byte_size,
        -int(summary.id),
    )


def _compute_recommended_reason(
    winner: AssetSummary,
    runner_up: AssetSummary | None,
) -> str:
    if runner_up is None:
        return "Recommended best"
    w_pixels = int(winner.width or 0) * int(winner.height or 0)
    r_pixels = int(runner_up.width or 0) * int(runner_up.height or 0)
    w_sharp = float(winner.sharpness_score) if winner.sharpness_score is not None else -1.0
    r_sharp = float(runner_up.sharpness_score) if runner_up.sharpness_score is not None else -1.0
    w_size = int(winner.byte_size or 0)
    r_size = int(runner_up.byte_size or 0)

    if int(winner.rating or 0) > int(runner_up.rating or 0):
        return f"Highest rated ({winner.rating}★)"
    if w_pixels > r_pixels and winner.width and winner.height:
        return f"Highest resolution ({winner.width}×{winner.height})"
    if w_sharp > r_sharp and winner.sharpness_score is not None:
        return "Sharpest focus"
    if w_size > r_size:
        return "Largest file size"
    return "Original copy"


def list_duplicate_groups(
    conn: sqlite3.Connection,
    *,
    pair_type: str = "all",
    include_resolved: bool = False,
    limit: int = 30,
    offset: int = 0,
) -> DuplicateGroupListResponse:
    """Group exact/near duplicate pairs into union-find connected components with recommended-best ranking."""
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
        where.append("a1.status = 'active'")
        where.append("a2.status = 'active'")

    where_sql = " AND ".join(where)
    pair_rows = conn.execute(
        f"""
        SELECT
            ap.id,
            ap.pair_type,
            ap.primary_asset_id,
            ap.secondary_asset_id,
            ap.distance,
            ap.similarity_score
        FROM asset_pairs ap
        JOIN assets a1 ON a1.id = ap.primary_asset_id
        JOIN assets a2 ON a2.id = ap.secondary_asset_id
        WHERE {where_sql}
        ORDER BY ap.id ASC
        """,
        params,
    ).fetchall()

    if not pair_rows:
        return DuplicateGroupListResponse(items=[], total_count=0)

    # Disjoint Set Union (Union-Find) to merge transitive duplicate chains into multi-photo groups
    parent: dict[int, int] = {}

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra = _find(a)
        rb = _find(b)
        if ra == rb:
            return
        if ra < rb:
            parent[rb] = ra
        else:
            parent[ra] = rb

    edges: list[tuple[int, str, int, int, float | None]] = []
    for pr in pair_rows:
        pid = int(pr["primary_asset_id"])
        sid = int(pr["secondary_asset_id"])
        parent.setdefault(pid, pid)
        parent.setdefault(sid, sid)
        _union(pid, sid)

        dist: float | None = None
        if pr["distance"] is not None:
            dist = float(pr["distance"])
        elif pr["similarity_score"] is not None:
            dist = round(max(0.0, 1.0 - float(pr["similarity_score"])), 4)
        elif pr["pair_type"] == "exact_duplicate":
            dist = 0.0
        edges.append((int(pr["id"]), str(pr["pair_type"]), pid, sid, dist))

    comp_members: dict[int, set[int]] = {}
    comp_pair_ids: dict[int, list[int]] = {}
    comp_pair_types: dict[int, set[str]] = {}
    comp_distances: dict[int, list[float]] = {}

    for edge_id, ptype, pid, sid, dist in edges:
        root = _find(pid)
        comp_members.setdefault(root, set()).update((pid, sid))
        comp_pair_ids.setdefault(root, []).append(edge_id)
        comp_pair_types.setdefault(root, set()).add(ptype)
        if dist is not None:
            comp_distances.setdefault(root, []).append(dist)

    raw_components: list[tuple[int, float, int, list[int], DuplicateGroupType, float | None, list[int]]] = []
    for root, members_set in comp_members.items():
        if len(members_set) < 2:
            continue
        sorted_ids = sorted(members_set)
        ptypes = comp_pair_types[root]
        gtype: DuplicateGroupType
        type_rank: int
        if ptypes == {"exact_duplicate"}:
            gtype = "exact"
            type_rank = 0
        elif ptypes == {"near_duplicate"}:
            gtype = "near"
            type_rank = 2
        else:
            gtype = "mixed"
            type_rank = 1

        dists = comp_distances.get(root) or []
        min_dist = min(dists) if dists else None
        sort_dist = min_dist if min_dist is not None else 1e9
        raw_components.append(
            (
                type_rank,
                sort_dist,
                sorted_ids[0],
                sorted_ids,
                gtype,
                min_dist,
                sorted(comp_pair_ids[root]),
            )
        )

    raw_components.sort(key=lambda item: (item[0], item[1], item[2]))
    total_count = len(raw_components)
    page_components = raw_components[clamped_offset : clamped_offset + clamped_limit]
    if not page_components:
        return DuplicateGroupListResponse(items=[], total_count=total_count)

    page_asset_ids: list[int] = []
    for comp in page_components:
        page_asset_ids.extend(comp[3])

    summaries = _fetch_summaries_by_ids(conn, page_asset_ids)
    face_counts = _fetch_face_counts_by_ids(conn, page_asset_ids)
    variants_by_asset = _fetch_synthesized_variants_by_asset_ids(conn, page_asset_ids)

    items: list[DuplicateGroupOut] = []
    for _type_rank, _sort_dist, _first_id, member_ids, gtype, min_dist, pair_ids in page_components:
        member_summaries = [summaries[aid] for aid in member_ids if aid in summaries]
        if len(member_summaries) < 2:
            continue

        ranked = sorted(member_summaries, key=_member_rank_key, reverse=True)
        winner = ranked[0]
        runner_up = ranked[1] if len(ranked) > 1 else None
        winner_reason = _compute_recommended_reason(winner, runner_up)

        # Display members chronologically for clean side-by-side comparison
        ordered_summaries = sorted(member_summaries, key=lambda s: (s.captured_at, s.id))
        members_out = [
            DuplicateGroupMemberOut(
                **s.model_dump(),
                face_count=face_counts.get(s.id, 0),
                is_recommended=(s.id == winner.id),
                recommended_reason=winner_reason if s.id == winner.id else None,
            )
            for s in ordered_summaries
        ]

        seen_variant_ids: set[int] = set()
        group_variants: list[AssetVariantOut] = []
        for aid in member_ids:
            for v in variants_by_asset.get(aid, []):
                if v.id not in seen_variant_ids:
                    seen_variant_ids.add(v.id)
                    group_variants.append(v)
        group_variants.sort(key=lambda v: (v.created_at, v.id), reverse=True)

        group_key = "dup-" + "-".join(str(aid) for aid in member_ids)
        items.append(
            DuplicateGroupOut(
                group_key=group_key,
                group_type=gtype,
                min_distance=min_dist,
                recommended_best_id=winner.id,
                members=members_out,
                pair_ids=pair_ids,
                existing_synthesized_variants=group_variants,
            )
        )

    return DuplicateGroupListResponse(items=items, total_count=total_count)


def pick_best_in_duplicate_group(
    conn: sqlite3.Connection,
    asset_ids: list[int],
    best_asset_id: int,
    *,
    hide_others: bool = True,
    mark_pick: bool = True,
) -> DuplicatePickBestResponse:
    """Non-destructively keep best_asset_id in a duplicate group, optionally hiding redundant copies in catalog."""
    unique_ids = list(dict.fromkeys(int(aid) for aid in asset_ids))
    if len(unique_ids) < 2:
        raise ValueError("asset_ids must contain at least 2 distinct assets")
    best_id = int(best_asset_id)
    if best_id not in unique_ids:
        raise ValueError("best_asset_id must be included in asset_ids")

    placeholders = ",".join("?" for _ in unique_ids)
    existing_rows = conn.execute(
        f"SELECT id FROM assets WHERE id IN ({placeholders})",
        unique_ids,
    ).fetchall()
    existing_ids = {int(r["id"]) for r in existing_rows}
    if best_id not in existing_ids:
        raise ValueError(f"Asset {best_id} not found")

    if mark_pick:
        conn.execute(
            """
            UPDATE assets
            SET flag = 'pick',
                status = 'active',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (best_id,),
        )
    else:
        conn.execute(
            """
            UPDATE assets
            SET status = 'active',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (best_id,),
        )

    other_ids = [aid for aid in unique_ids if aid != best_id and aid in existing_ids]
    hidden_asset_ids: list[int] = []
    if hide_others and other_ids:
        other_placeholders = ",".join("?" for _ in other_ids)
        conn.execute(
            f"""
            UPDATE assets
            SET status = 'hidden_in_app',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id IN ({other_placeholders})
            """,
            other_ids,
        )
        hidden_asset_ids = other_ids

    new_resolved_state = "hidden_secondary" if hide_others else "kept_both"
    cur = conn.execute(
        f"""
        UPDATE asset_pairs
        SET resolved_state = ?,
            resolved_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE pair_type IN ('exact_duplicate', 'near_duplicate')
          AND primary_asset_id IN ({placeholders})
          AND secondary_asset_id IN ({placeholders})
        """,
        [new_resolved_state, *unique_ids, *unique_ids],
    )
    resolved_pair_count = int(cur.rowcount) if cur.rowcount is not None and cur.rowcount >= 0 else 0

    return DuplicatePickBestResponse(
        best_asset_id=best_id,
        hidden_asset_ids=hidden_asset_ids,
        resolved_pair_count=resolved_pair_count,
    )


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
               started_at_utc, ended_at_utc, selection_source, gemini_rationale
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
            a.captured_tz_offset_min,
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
        selection_source=str(bg["selection_source"]) if bg["selection_source"] else None,
        gemini_rationale=str(bg["gemini_rationale"]) if bg["gemini_rationale"] else None,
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
