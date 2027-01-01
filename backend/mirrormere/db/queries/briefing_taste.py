"""Sprint 2C local-first Darkroom Briefing (T3.1) and Personal Taste Profile (T3.2) queries."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Any

import numpy as np

from mirrormere.db.queries.assets import row_to_summary
from mirrormere.db.queries.cleanup import get_cleanup_summary
from mirrormere.db.queries.collections import get_on_this_day
from mirrormere.models import AssetSummary, DarkroomBriefingResponse, ParametricRecipe


def _select_moment_diverse(
    items: list[AssetSummary],
    limit: int,
    bin_seconds: int = 300,
) -> list[AssetSummary]:
    """Prefer distinct 5-minute moments before filling spare slots from the same time window."""
    if len(items) <= limit:
        return items
    seen_bins: set[int] = set()
    first: list[AssetSummary] = []
    rest: list[AssetSummary] = []
    for item in items:
        try:
            ts = datetime.fromisoformat(item.captured_at.replace("Z", "+00:00")).timestamp()
            bucket = int(ts // bin_seconds)
        except ValueError:
            first.append(item)
            continue
        if bucket not in seen_bins:
            seen_bins.add(bucket)
            first.append(item)
        else:
            rest.append(item)
    return (first + rest)[:limit]

_BRIEFING_ASSET_SELECT = """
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
    COALESCE(bg_join.frame_count, 1) AS burst_count,
    a.sharpness_score,
    a.file_size,
    a.aesthetic_score,
    a.is_clutter_candidate,
    a.video_sprite_rel_path,
    a.video_sprite_meta_json,
    EXISTS (
        SELECT 1 FROM face_detections fd_b
        WHERE fd_b.asset_id = a.id
          AND fd_b.is_blinking = 1
          AND fd_b.assignment_state != 'ignored_non_face'
    ) AS has_blinking_face,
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
"""

_BRIEFING_ASSET_JOINS = """
    LEFT JOIN burst_groups bg_join ON bg_join.id = a.burst_group_id
    LEFT JOIN asset_locations l ON l.asset_id = a.id
    LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
"""


def _count_pending_duplicate_groups(conn: sqlite3.Connection) -> int:
    """Count connected components of unresolved active duplicate pairs."""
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
        """
    ).fetchall()
    if not pair_rows:
        return 0

    parent: dict[int, int] = {}

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra = _find(a)
        rb = _find(b)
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

    return len({_find(node) for node in parent})


def get_darkroom_briefing(
    conn: sqlite3.Connection,
    *,
    now_utc: datetime | None = None,
    burst_limit: int = 8,
    rescue_limit: int = 8,
    on_this_day_limit: int = 6,
) -> DarkroomBriefingResponse:
    """100% local SQLite Darkroom Briefing: burst keepers, archival rescues, On This Day & triage counts."""
    now = datetime.now(UTC) if now_utc is None else now_utc.astimezone(UTC)
    clamped_burst = max(1, min(int(burst_limit), 50))
    clamped_rescue = max(1, min(int(rescue_limit), 50))
    clamped_otd = max(1, min(int(on_this_day_limit), 30))

    total_assets = int(
        conn.execute(
            """
            SELECT COUNT(*)
            FROM assets
            WHERE status = 'active'
              AND primary_asset_id IS NULL
            """
        ).fetchone()[0]
    )

    burst_rows = conn.execute(
        f"""
        SELECT {_BRIEFING_ASSET_SELECT}
        FROM burst_groups bg
        JOIN assets a ON a.id = COALESCE(bg.best_asset_id, bg.representative_asset_id)
        {_BRIEFING_ASSET_JOINS}
        WHERE bg.frame_count >= 2
          AND a.status = 'active'
          AND a.primary_asset_id IS NULL
        ORDER BY bg.ended_at_utc DESC, bg.id DESC
        LIMIT ?
        """,
        (min(clamped_burst * 4, 120),),
    ).fetchall()
    recent_burst_keepers: list[AssetSummary] = _select_moment_diverse(
        [row_to_summary(r) for r in burst_rows],
        limit=clamped_burst,
    )

    rescue_rows = conn.execute(
        f"""
        SELECT {_BRIEFING_ASSET_SELECT}
        FROM assets a
        {_BRIEFING_ASSET_JOINS}
        WHERE a.status = 'active'
          AND a.primary_asset_id IS NULL
          AND a.media_type = 'photo'
          AND a.flag != 'reject'
          AND COALESCE(a.is_clutter_candidate, 0) = 0
          AND (a.captured_year <= 2012 OR (a.width IS NOT NULL AND a.width < 1600))
          AND (
              a.has_faces = 1
              OR a.rating >= 1
              OR a.flag = 'pick'
              OR EXISTS (
                  SELECT 1 FROM face_detections fd
                  WHERE fd.asset_id = a.id
                    AND fd.assignment_state != 'ignored_non_face'
              )
          )
        ORDER BY
            CASE WHEN a.flag = 'pick' THEN 0 ELSE 1 END ASC,
            a.rating DESC,
            a.has_faces DESC,
            a.captured_year ASC,
            a.id DESC
        LIMIT ?
        """,
        (clamped_rescue,),
    ).fetchall()
    archival_rescue_candidates: list[AssetSummary] = [row_to_summary(r) for r in rescue_rows]

    otd = get_on_this_day(
        conn,
        month=now.month,
        day=now.day,
        current_year=now.year,
        per_year_limit=clamped_otd,
    )
    on_this_day_count = sum(g.total_count for g in otd.groups)
    on_this_day_preview: list[AssetSummary] = []
    round_idx = 0
    while len(on_this_day_preview) < clamped_otd:
        progressed = False
        for grp in otd.groups:
            if round_idx < len(grp.assets):
                on_this_day_preview.append(grp.assets[round_idx])
                progressed = True
                if len(on_this_day_preview) >= clamped_otd:
                    break
        if not progressed:
            break
        round_idx += 1

    pending_duplicate_groups = _count_pending_duplicate_groups(conn)
    cleanup_summary = get_cleanup_summary(conn)

    unnamed_clusters = int(
        conn.execute(
            """
            SELECT COUNT(*)
            FROM face_clusters fc
            WHERE fc.status = 'unreviewed'
              AND fc.person_id IS NULL
              AND EXISTS (
                  SELECT 1 FROM face_detections fd
                  WHERE fd.cluster_id = fc.id
                    AND fd.assignment_state NOT IN ('ignored_non_face', 'user_confirmed', 'auto_assigned')
              )
            """
        ).fetchone()[0]
    )

    return DarkroomBriefingResponse(
        recent_burst_keepers=recent_burst_keepers,
        archival_rescue_candidates=archival_rescue_candidates,
        on_this_day_count=on_this_day_count,
        on_this_day_preview=on_this_day_preview,
        pending_duplicate_groups=pending_duplicate_groups,
        cleanup_candidate_count=cleanup_summary.total_candidates,
        unnamed_clusters=unnamed_clusters,
        total_assets=total_assets,
    )


def list_accepted_edit_samples(
    conn: sqlite3.Connection,
    *,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Return active accepted parametric edit stacks joined with visual embeddings & camera metadata."""
    clamped_limit = max(1, min(int(limit), 5000))
    rows = conn.execute(
        """
        SELECT
            aes.id AS stack_id,
            aes.asset_id,
            aes.version,
            aes.source,
            aes.recipe_json,
            aes.created_at,
            a.captured_at_utc,
            a.captured_year,
            am.camera_make,
            am.camera_model,
            am.lens_model,
            am.iso,
            am.focal_length_mm,
            am.aperture_fnumber,
            v.lighting,
            v.setting
        FROM asset_edit_stacks aes
        JOIN assets a ON a.id = aes.asset_id
        LEFT JOIN asset_metadata am ON am.asset_id = a.id
        LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
        WHERE aes.is_active = 1
          AND a.status = 'active'
        ORDER BY aes.created_at DESC, aes.id DESC
        LIMIT ?
        """,
        (clamped_limit,),
    ).fetchall()

    if not rows:
        return []

    asset_ids = list(dict.fromkeys(int(r["asset_id"]) for r in rows))
    embeddings_by_asset: dict[int, bytes] = {}
    chunk_size = 500
    for idx in range(0, len(asset_ids), chunk_size):
        chunk = asset_ids[idx : idx + chunk_size]
        ph = ",".join("?" for _ in chunk)
        emb_rows = conn.execute(
            f"""
            SELECT asset_id, embedding
            FROM vec_image_embeddings
            WHERE asset_id IN ({ph})
            """,
            chunk,
        ).fetchall()
        for er in emb_rows:
            if er["embedding"] is not None:
                embeddings_by_asset[int(er["asset_id"])] = bytes(er["embedding"])

    samples: list[dict[str, Any]] = []
    for r in rows:
        aid = int(r["asset_id"])
        recipe = ParametricRecipe.model_validate_json(str(r["recipe_json"]))
        emb_bytes = embeddings_by_asset.get(aid)
        emb_vec = (
            np.frombuffer(emb_bytes, dtype=np.float32).copy()
            if emb_bytes is not None
            else None
        )
        samples.append(
            {
                "stack_id": int(r["stack_id"]),
                "asset_id": aid,
                "version": int(r["version"]),
                "source": str(r["source"] or "user"),
                "recipe": recipe,
                "recipe_dict": recipe.model_dump(),
                "embedding": emb_vec,
                "embedding_bytes": emb_bytes,
                "camera_make": r["camera_make"],
                "camera_model": r["camera_model"],
                "lens_model": r["lens_model"],
                "iso": int(r["iso"]) if r["iso"] is not None else None,
                "focal_length_mm": (
                    float(r["focal_length_mm"]) if r["focal_length_mm"] is not None else None
                ),
                "aperture_fnumber": (
                    float(r["aperture_fnumber"]) if r["aperture_fnumber"] is not None else None
                ),
                "captured_at_utc": str(r["captured_at_utc"]),
                "captured_year": int(r["captured_year"]),
                "lighting": r["lighting"],
                "setting": r["setting"],
                "created_at": str(r["created_at"]),
            }
        )

    return samples
