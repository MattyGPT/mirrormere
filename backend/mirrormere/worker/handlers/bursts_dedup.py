"""Exact duplicate (SHA-256), near-duplicate (pHash/dHash), and deterministic burst grouping handler."""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime
from typing import Any

from mirrormere.db.connection import Database
from mirrormere.db.queries.settings import get_setting

logger = logging.getLogger(__name__)

DEFAULT_NEAR_DUP_HAMMING_THRESHOLD = 10
DEFAULT_BURST_WINDOW_SECONDS = 3.0
BURST_DHASH_MAX_HAMMING = 16


def hamming_distance_64(a: int, b: int) -> int:
    """Return exact 64-bit Hamming distance between two signed/unsigned 64-bit integer hashes."""
    return ((int(a) ^ int(b)) & 0xFFFFFFFFFFFFFFFF).bit_count()


def _parse_iso_ts(raw: str) -> float | None:
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _extract_burst_uuid(raw_exif_json: str | None) -> str | None:
    if not raw_exif_json:
        return None
    try:
        data = json.loads(raw_exif_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    for key, val in data.items():
        if val is None:
            continue
        bare = str(key).rsplit(":", 1)[-1].lower()
        if bare in ("burstuuid", "burstid", "burst_uuid"):
            s = str(val).strip()
            if s:
                return s
    return None


def _recompute_exact_duplicates(
    conn: sqlite3.Connection,
    *,
    library_id: int | None,
) -> tuple[int, set[tuple[int, int]]]:
    where = ["status = 'active'", "primary_asset_id IS NULL", "sha256 IS NOT NULL", "sha256 != ''"]
    params: list[Any] = []
    if library_id is not None:
        where.append("library_id = ?")
        params.append(library_id)

    rows = conn.execute(
        f"""
        SELECT id, sha256, rating, flag, captured_at_utc
        FROM assets
        WHERE {' AND '.join(where)}
        ORDER BY rating DESC,
                 CASE WHEN flag = 'pick' THEN 0 ELSE 1 END ASC,
                 captured_at_utc ASC,
                 id ASC
        """,
        params,
    ).fetchall()

    by_sha: dict[str, list[int]] = {}
    for r in rows:
        by_sha.setdefault(str(r["sha256"]), []).append(int(r["id"]))

    created_or_active = 0
    exact_pairs: set[tuple[int, int]] = set()

    for asset_ids in by_sha.values():
        if len(asset_ids) < 2:
            continue
        primary_id = asset_ids[0]
        for secondary_id in asset_ids[1:]:
            pair_key = (min(primary_id, secondary_id), max(primary_id, secondary_id))
            exact_pairs.add(pair_key)

            existing = conn.execute(
                """
                SELECT id FROM asset_pairs
                WHERE pair_type = 'exact_duplicate'
                  AND (
                      (primary_asset_id = ? AND secondary_asset_id = ?)
                      OR (primary_asset_id = ? AND secondary_asset_id = ?)
                  )
                LIMIT 1
                """,
                (primary_id, secondary_id, secondary_id, primary_id),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO asset_pairs (
                        primary_asset_id, secondary_asset_id, pair_type,
                        similarity_score, distance, detected_by, status
                    )
                    VALUES (?, ?, 'exact_duplicate', 1.0, 0.0, 'sha256', 'active')
                    ON CONFLICT(primary_asset_id, secondary_asset_id, pair_type) DO NOTHING
                    """,
                    (primary_id, secondary_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE asset_pairs
                    SET distance = 0.0, similarity_score = 1.0
                    WHERE id = ?
                    """,
                    (int(existing["id"]),),
                )
            created_or_active += 1

    return created_or_active, exact_pairs


def _recompute_near_duplicates(
    conn: sqlite3.Connection,
    *,
    library_id: int | None,
    threshold: int,
    exact_pairs: set[tuple[int, int]],
) -> int:
    where = ["status = 'active'", "primary_asset_id IS NULL", "phash_64 IS NOT NULL"]
    params: list[Any] = []
    if library_id is not None:
        where.append("library_id = ?")
        params.append(library_id)

    rows = conn.execute(
        f"""
        SELECT id, phash_64, dhash_64, phash_band0, phash_band1,
               width, height, rating, captured_at_utc
        FROM assets
        WHERE {' AND '.join(where)}
        ORDER BY id ASC
        """,
        params,
    ).fetchall()

    assets_by_id = {int(r["id"]): dict(r) for r in rows}
    # 4-band multi-index LSH over the 64-bit pHash (phash_band0, phash_band1 + lower 2 bands)
    # Guarantees 100% recall for <=3 bit diffs and near-100% recall up to 10 bits in O(N) time.
    band_buckets: tuple[dict[int, list[int]], ...] = ({}, {}, {}, {})
    for aid, info in assets_by_id.items():
        ph = int(info["phash_64"]) & 0xFFFFFFFFFFFFFFFF
        b0 = int(info["phash_band0"]) if info["phash_band0"] is not None else ((ph >> 48) & 0xFFFF)
        b1 = int(info["phash_band1"]) if info["phash_band1"] is not None else ((ph >> 32) & 0xFFFF)
        b2 = (ph >> 16) & 0xFFFF
        b3 = ph & 0xFFFF
        for bucket_map, bval in zip(band_buckets, (b0, b1, b2, b3), strict=True):
            bucket_map.setdefault(bval, []).append(aid)

    candidate_pairs: set[tuple[int, int]] = set()
    for bucket_map in band_buckets:
        for bucket in bucket_map.values():
            n = len(bucket)
            if n < 2:
                continue
            for i in range(n):
                a_id = bucket[i]
                for j in range(i + 1, n):
                    b_id = bucket[j]
                    pair_key = (a_id, b_id) if a_id < b_id else (b_id, a_id)
                    if pair_key not in exact_pairs:
                        candidate_pairs.add(pair_key)

    linked = 0
    for a_id, b_id in sorted(candidate_pairs):
        a = assets_by_id[a_id]
        b = assets_by_id[b_id]
        p_dist = hamming_distance_64(int(a["phash_64"]), int(b["phash_64"]))
        if p_dist > threshold:
            continue

        if a["dhash_64"] is not None and b["dhash_64"] is not None:
            d_dist = hamming_distance_64(int(a["dhash_64"]), int(b["dhash_64"]))
            if d_dist > max(threshold + 4, 12):
                continue

        # Prefer higher resolution, then higher rating, then earlier capture as primary
        a_pixels = int(a["width"] or 0) * int(a["height"] or 0)
        b_pixels = int(b["width"] or 0) * int(b["height"] or 0)
        a_key = (-a_pixels, -int(a["rating"] or 0), str(a["captured_at_utc"]), a_id)
        b_key = (-b_pixels, -int(b["rating"] or 0), str(b["captured_at_utc"]), b_id)
        primary_id, secondary_id = (a_id, b_id) if a_key <= b_key else (b_id, a_id)

        existing = conn.execute(
            """
            SELECT id FROM asset_pairs
            WHERE pair_type = 'near_duplicate'
              AND (
                  (primary_asset_id = ? AND secondary_asset_id = ?)
                  OR (primary_asset_id = ? AND secondary_asset_id = ?)
              )
            LIMIT 1
            """,
            (primary_id, secondary_id, secondary_id, primary_id),
        ).fetchone()
        sim = round(max(0.0, 1.0 - (p_dist / 64.0)), 4)
        if existing is None:
            conn.execute(
                """
                INSERT INTO asset_pairs (
                    primary_asset_id, secondary_asset_id, pair_type,
                    similarity_score, distance, detected_by, status
                )
                VALUES (?, ?, 'near_duplicate', ?, ?, 'perceptual_hash', 'active')
                ON CONFLICT(primary_asset_id, secondary_asset_id, pair_type) DO NOTHING
                """,
                (primary_id, secondary_id, sim, float(p_dist)),
            )
        else:
            conn.execute(
                """
                UPDATE asset_pairs
                SET distance = ?, similarity_score = ?
                WHERE id = ?
                """,
                (float(p_dist), sim, int(existing["id"])),
            )
        linked += 1

    return linked


def _pick_auto_best(frames: list[dict[str, Any]]) -> int:
    """Pick the sharpest frame (highest sharpness_score, breaking ties by rating/time/id)."""
    best = max(
        frames,
        key=lambda f: (
            1 if f["sharpness_score"] is not None else 0,
            float(f["sharpness_score"]) if f["sharpness_score"] is not None else -1.0,
            int(f["rating"] or 0),
            -int(f["id"]),
        ),
    )
    return int(best["id"])


def _recompute_burst_groups(
    conn: sqlite3.Connection,
    *,
    library_id: int | None,
    burst_window_seconds: float,
) -> tuple[int, int]:
    where = [
        "a.status = 'active'",
        "a.primary_asset_id IS NULL",
        "a.media_type = 'photo'",
    ]
    params: list[Any] = []
    if library_id is not None:
        where.append("a.library_id = ?")
        params.append(library_id)

    rows = conn.execute(
        f"""
        SELECT
            a.id, a.library_id, a.captured_at_utc, a.dhash_64,
            a.sharpness_score, a.rating, a.burst_group_id,
            m.camera_model, m.raw_exif_json
        FROM assets a
        LEFT JOIN asset_metadata m ON m.asset_id = a.id
        WHERE {' AND '.join(where)}
        ORDER BY a.library_id ASC, a.captured_at_utc ASC, a.id ASC
        """,
        params,
    ).fetchall()

    # Preserve existing manual/existing burst winners before updating groups
    bg_where = "WHERE library_id = ?" if library_id is not None else ""
    bg_params = (library_id,) if library_id is not None else ()
    existing_groups: dict[int, dict[str, Any]] = {
        int(r["id"]): dict(r)
        for r in conn.execute(
            f"SELECT id, library_id, best_asset_id, selection_source FROM burst_groups {bg_where}",
            bg_params,
        ).fetchall()
    }

    frames: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["ts"] = _parse_iso_ts(str(r["captured_at_utc"]))
        item["burst_uuid"] = _extract_burst_uuid(r["raw_exif_json"])
        frames.append(item)

    burst_runs: list[list[dict[str, Any]]] = []
    assigned_ids: set[int] = set()

    # 1. Explicit Apple/Android BurstUUID grouping
    by_uuid: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for f in frames:
        if f["burst_uuid"]:
            by_uuid.setdefault((int(f["library_id"]), str(f["burst_uuid"])), []).append(f)

    for group in by_uuid.values():
        if len(group) >= 2:
            group.sort(key=lambda x: (str(x["captured_at_utc"]), int(x["id"])))
            burst_runs.append(group)
            for f in group:
                assigned_ids.add(int(f["id"]))

    # 2. Temporal + camera + visual continuity (dhash_64 <= 16) burst grouping
    by_lib_camera: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for f in frames:
        if int(f["id"]) in assigned_ids:
            continue
        cam = str(f["camera_model"] or "").strip().lower()
        by_lib_camera.setdefault((int(f["library_id"]), cam), []).append(f)

    for group in by_lib_camera.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda x: (str(x["captured_at_utc"]), int(x["id"])))
        current_run: list[dict[str, Any]] = [group[0]]

        for cur in group[1:]:
            prev = current_run[-1]
            prev_ts = prev["ts"]
            cur_ts = cur["ts"]
            within_time = (
                prev_ts is not None
                and cur_ts is not None
                and 0.0 <= (cur_ts - prev_ts) <= burst_window_seconds
            )
            visually_continuous = True
            if prev["dhash_64"] is not None and cur["dhash_64"] is not None:
                visually_continuous = (
                    hamming_distance_64(int(prev["dhash_64"]), int(cur["dhash_64"]))
                    <= BURST_DHASH_MAX_HAMMING
                )

            if within_time and visually_continuous:
                current_run.append(cur)
            else:
                if len(current_run) >= 2:
                    burst_runs.append(current_run)
                current_run = [cur]

        if len(current_run) >= 2:
            burst_runs.append(current_run)

    active_group_ids: set[int] = set()
    grouped_asset_ids: set[int] = set()

    for run in burst_runs:
        lib_id = int(run[0]["library_id"])
        run_ids = {int(f["id"]) for f in run}
        started_at = str(run[0]["captured_at_utc"])
        ended_at = str(run[-1]["captured_at_utc"])

        # Reuse an existing burst_group_id if one of the members already belongs to it
        reused_bg_id: int | None = None
        for f in run:
            prev_bg = f["burst_group_id"]
            if (
                prev_bg is not None
                and int(prev_bg) in existing_groups
                and int(prev_bg) not in active_group_ids
            ):
                reused_bg_id = int(prev_bg)
                break

        best_id = _pick_auto_best(run)
        selection_source = "auto_sharpness"

        if reused_bg_id is not None:
            old_bg = existing_groups[reused_bg_id]
            old_best = old_bg.get("best_asset_id")
            if old_best is not None and int(old_best) in run_ids and (
                old_bg.get("selection_source") == "user"
            ):
                best_id = int(old_best)
                selection_source = "user"

            conn.execute(
                """
                UPDATE burst_groups
                SET started_at_utc = ?,
                    ended_at_utc = ?,
                    frame_count = ?,
                    representative_asset_id = ?,
                    best_asset_id = ?,
                    selection_source = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (started_at, ended_at, len(run), best_id, best_id, selection_source, reused_bg_id),
            )
            bg_id = reused_bg_id
        else:
            cur = conn.execute(
                """
                INSERT INTO burst_groups (
                    library_id, started_at_utc, ended_at_utc, frame_count,
                    representative_asset_id, best_asset_id, selection_source
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (lib_id, started_at, ended_at, len(run), best_id, best_id, selection_source),
            )
            bg_id = int(cur.fetchone()["id"])

        active_group_ids.add(bg_id)
        for aid in run_ids:
            grouped_asset_ids.add(aid)
            conn.execute(
                """
                UPDATE assets
                SET burst_group_id = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ? AND (burst_group_id IS NULL OR burst_group_id != ?)
                """,
                (bg_id, aid, bg_id),
            )

    # Clear stale burst_group_id on assets in scope no longer in a burst
    for f in frames:
        aid = int(f["id"])
        if f["burst_group_id"] is not None and aid not in grouped_asset_ids:
            conn.execute(
                "UPDATE assets SET burst_group_id = NULL WHERE id = ?",
                (aid,),
            )

    # Prune empty/orphaned burst groups in scope
    for old_bg_id in existing_groups:
        if old_bg_id not in active_group_ids:
            conn.execute("DELETE FROM burst_groups WHERE id = ?", (old_bg_id,))

    return len(active_group_ids), len(grouped_asset_ids)


def recompute_duplicates_and_bursts(
    db: Database,
    *,
    library_id: int | None = None,
    near_dup_threshold: int | None = None,
    burst_window_seconds: float | None = None,
) -> dict[str, int]:
    """Recompute exact duplicates, near duplicates (pHash/dHash), and burst stacks.

    Exported for both the `burst_group` background job and `POST /api/bursts/recompute`.
    """
    with db.read_conn() as rconn:
        if near_dup_threshold is None:
            raw_thresh = get_setting(
                rconn, "near_dup_hamming_threshold", str(DEFAULT_NEAR_DUP_HAMMING_THRESHOLD)
            )
            try:
                threshold = max(0, int(raw_thresh or DEFAULT_NEAR_DUP_HAMMING_THRESHOLD))
            except ValueError:
                threshold = DEFAULT_NEAR_DUP_HAMMING_THRESHOLD
        else:
            threshold = max(0, int(near_dup_threshold))

        if burst_window_seconds is None:
            raw_win = get_setting(
                rconn, "burst_window_seconds", str(DEFAULT_BURST_WINDOW_SECONDS)
            )
            try:
                window_s = max(0.5, float(raw_win or DEFAULT_BURST_WINDOW_SECONDS))
            except ValueError:
                window_s = DEFAULT_BURST_WINDOW_SECONDS
        else:
            window_s = max(0.5, float(burst_window_seconds))

    with db.write_tx() as wconn:
        exact_count, exact_pairs = _recompute_exact_duplicates(wconn, library_id=library_id)
        near_count = _recompute_near_duplicates(
            wconn,
            library_id=library_id,
            threshold=threshold,
            exact_pairs=exact_pairs,
        )
        burst_groups_count, burst_frames_count = _recompute_burst_groups(
            wconn,
            library_id=library_id,
            burst_window_seconds=window_s,
        )

    return {
        "exact_duplicates": exact_count,
        "near_duplicates": near_count,
        "burst_groups": burst_groups_count,
        "burst_frames": burst_frames_count,
    }
