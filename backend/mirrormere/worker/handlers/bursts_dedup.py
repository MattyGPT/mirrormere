"""Exact duplicate (SHA-256), near-duplicate (pHash/dHash), and deterministic burst grouping handler."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

from mirrormere.db.connection import Database
from mirrormere.db.queries.jobs import current_time_ms, enqueue_job
from mirrormere.db.queries.settings import get_setting

logger = logging.getLogger(__name__)

DEFAULT_NEAR_DUP_HAMMING_THRESHOLD = 10
NEAR_DUP_LSH_BANDS = 8
NEAR_DUP_LSH_MAX_BUCKET_SIZE = 250
DEFAULT_BURST_WINDOW_SECONDS = 3.0
BURST_DHASH_MAX_HAMMING = 16
RAPID_BURST_WINDOW_SECONDS = 3.0
RAPID_BURST_HASH_MAX_HAMMING = 18
RAPID_BURST_MIN_HASH_MAX_HAMMING = 16
BURST_GROUP_DEBOUNCE_MS = 30_000
_WRITE_PAIR_BATCH_SIZE = 250
_WRITE_BURST_BATCH_SIZE = 200
_WRITE_ASSET_BATCH_SIZE = 500


def _chunked[T](items: Sequence[T], size: int) -> Iterable[Sequence[T]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def maybe_enqueue_burst_group(
    conn: sqlite3.Connection,
    library_id: int,
    *,
    priority: int = 250,
    debounce_ms: int = BURST_GROUP_DEBOUNCE_MS,
    now_ms: int | None = None,
) -> tuple[int, bool]:
    """Debounce `burst_group:{library_id}` during bulk thumbnail runs while draining immediately at tail.

    When > 1 `thumb_gen` jobs remain queued on the `thumbs` lane, schedule with `run_after = now + debounce_ms`
    so bulk scans run burst/dedup at most once every ~30s instead of after every single photo.
    When <= 1 `thumb_gen` jobs remain queued (tail or small batch), schedule immediately (`run_after_ms=0`),
    upgrading any previously delayed queued job in-place.
    """
    queued_thumbs = int(
        conn.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT 1
                FROM jobs
                WHERE lane = 'thumbs'
                  AND status = 'queued'
                  AND job_type = 'thumb_gen'
                LIMIT 2
            )
            """
        ).fetchone()[0]
    )
    if queued_thumbs <= 1:
        run_after = 0
    else:
        now = current_time_ms() if now_ms is None else int(now_ms)
        run_after = now + max(0, int(debounce_ms))
    return enqueue_job(
        conn,
        lane="ingest_fast",
        job_type="burst_group",
        dedupe_key=f"burst_group:{int(library_id)}",
        priority=priority,
        payload={"library_id": int(library_id)},
        run_after_ms=run_after,
    )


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


def _plan_exact_duplicates(
    conn: sqlite3.Connection,
    *,
    library_id: int | None,
) -> tuple[int, set[tuple[int, int]], list[tuple[int, int]], list[int]]:
    """Compute exact-duplicate pair diffs on a read-only connection (zero write lock)."""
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

    existing_exact: dict[tuple[int, int], tuple[int, float | None, float | None]] = {}
    if any(len(aids) >= 2 for aids in by_sha.values()):
        for er in conn.execute(
            """
            SELECT id, primary_asset_id, secondary_asset_id, distance, similarity_score
            FROM asset_pairs
            WHERE pair_type = 'exact_duplicate'
            """
        ).fetchall():
            p_id = int(er["primary_asset_id"])
            s_id = int(er["secondary_asset_id"])
            key = (p_id, s_id) if p_id < s_id else (s_id, p_id)
            existing_exact[key] = (
                int(er["id"]),
                float(er["distance"]) if er["distance"] is not None else None,
                float(er["similarity_score"]) if er["similarity_score"] is not None else None,
            )

    created_or_active = 0
    exact_pairs: set[tuple[int, int]] = set()
    to_insert: list[tuple[int, int]] = []
    to_update: list[int] = []

    for asset_ids in by_sha.values():
        if len(asset_ids) < 2:
            continue
        primary_id = asset_ids[0]
        for secondary_id in asset_ids[1:]:
            pair_key = (
                (primary_id, secondary_id)
                if primary_id < secondary_id
                else (secondary_id, primary_id)
            )
            exact_pairs.add(pair_key)

            existing = existing_exact.get(pair_key)
            if existing is None:
                to_insert.append((primary_id, secondary_id))
            else:
                ex_id, ex_dist, ex_sim = existing
                if ex_dist != 0.0 or ex_sim != 1.0:
                    to_update.append(ex_id)
            created_or_active += 1

    return created_or_active, exact_pairs, to_insert, to_update


def _scan_lsh_bucket(
    bucket: list[tuple[int, int]],
    *,
    threshold: int,
    exact_pairs: set[tuple[int, int]],
    matched_pairs: dict[tuple[int, int], int],
) -> None:
    """Compare all pairs inside a bounded LSH bucket and retain only Hamming <= threshold."""
    n = len(bucket)
    for i in range(n):
        a_id, ph_a = bucket[i]
        for j in range(i + 1, n):
            b_id, ph_b = bucket[j]
            dist = (ph_a ^ ph_b).bit_count()
            if dist > threshold:
                continue
            pair_key = (a_id, b_id) if a_id < b_id else (b_id, a_id)
            if pair_key not in exact_pairs and pair_key not in matched_pairs:
                matched_pairs[pair_key] = dist


def _plan_near_duplicates(
    conn: sqlite3.Connection,
    *,
    library_id: int | None,
    threshold: int,
    exact_pairs: set[tuple[int, int]],
    max_bucket_size: int = NEAR_DUP_LSH_MAX_BUCKET_SIZE,
) -> tuple[int, list[tuple[int, int, float, float]], list[tuple[float, float, int]]]:
    """Compute near-duplicate 8x8-bit multi-band LSH pair diffs on a read-only connection."""
    where = ["status = 'active'", "primary_asset_id IS NULL", "phash_64 IS NOT NULL"]
    params: list[Any] = []
    if library_id is not None:
        where.append("library_id = ?")
        params.append(library_id)

    rows = conn.execute(
        f"""
        SELECT id, phash_64, dhash_64,
               width, height, rating, captured_at_utc
        FROM assets
        WHERE {' AND '.join(where)}
        ORDER BY id ASC
        """,
        params,
    ).fetchall()

    assets_by_id = {int(r["id"]): dict(r) for r in rows}
    # 8x8-bit multi-band LSH over the 64-bit pHash (8 bands of 8 bits = 256 buckets/band).
    # Guarantees 100% recall for Hamming distance <= 7 (pigeonhole principle) and >94% recall
    # at distance 10, with a per-bucket cardinality guard preventing quadratic blowup on
    # uniform dark/blank frames.
    band_buckets: list[list[list[tuple[int, int]]]] = [
        [[] for _ in range(256)] for _ in range(NEAR_DUP_LSH_BANDS)
    ]
    for aid, info in assets_by_id.items():
        ph = int(info["phash_64"]) & 0xFFFFFFFFFFFFFFFF
        entry = (aid, ph)
        for band_idx in range(NEAR_DUP_LSH_BANDS):
            band_buckets[band_idx][(ph >> (band_idx * 8)) & 0xFF].append(entry)

    bucket_cap = max(2, int(max_bucket_size))
    matched_pairs: dict[tuple[int, int], int] = {}
    skipped_oversized = 0

    for band_idx, buckets in enumerate(band_buckets):
        next_shift = ((band_idx + 1) % NEAR_DUP_LSH_BANDS) * 8
        for bucket in buckets:
            n = len(bucket)
            if n < 2:
                continue
            if n <= bucket_cap:
                _scan_lsh_bucket(
                    bucket,
                    threshold=threshold,
                    exact_pairs=exact_pairs,
                    matched_pairs=matched_pairs,
                )
            else:
                # Sub-partition crowded 8-bit bucket by the next 8-bit band (16-bit key) so
                # large diverse libraries keep recall while uniform dark/blank frames still
                # exceed bucket_cap and are safely skipped without quadratic blowup.
                sub_buckets: dict[int, list[tuple[int, int]]] = {}
                for item in bucket:
                    sub_key = (item[1] >> next_shift) & 0xFF
                    sub_buckets.setdefault(sub_key, []).append(item)
                for sub_bucket in sub_buckets.values():
                    sub_n = len(sub_bucket)
                    if sub_n < 2:
                        continue
                    if sub_n > bucket_cap:
                        skipped_oversized += 1
                        continue
                    _scan_lsh_bucket(
                        sub_bucket,
                        threshold=threshold,
                        exact_pairs=exact_pairs,
                        matched_pairs=matched_pairs,
                    )

    if skipped_oversized > 0:
        logger.debug(
            "Near-dup LSH skipped %d overcrowded sub-bucket(s) (>%d identical-band frames)",
            skipped_oversized,
            bucket_cap,
        )

    existing_near: dict[tuple[int, int], tuple[int, float | None, float | None]] = {}
    if matched_pairs:
        for er in conn.execute(
            """
            SELECT id, primary_asset_id, secondary_asset_id, distance, similarity_score
            FROM asset_pairs
            WHERE pair_type = 'near_duplicate'
            """
        ).fetchall():
            p_id = int(er["primary_asset_id"])
            s_id = int(er["secondary_asset_id"])
            key = (p_id, s_id) if p_id < s_id else (s_id, p_id)
            existing_near[key] = (
                int(er["id"]),
                float(er["distance"]) if er["distance"] is not None else None,
                float(er["similarity_score"]) if er["similarity_score"] is not None else None,
            )

    linked = 0
    to_insert: list[tuple[int, int, float, float]] = []
    to_update: list[tuple[float, float, int]] = []

    for a_id, b_id in sorted(matched_pairs):
        a = assets_by_id[a_id]
        b = assets_by_id[b_id]
        p_dist = matched_pairs[(a_id, b_id)]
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

        pair_key = (a_id, b_id)
        sim = round(max(0.0, 1.0 - (p_dist / 64.0)), 4)
        dist_f = float(p_dist)
        existing = existing_near.get(pair_key)
        if existing is None:
            to_insert.append((primary_id, secondary_id, sim, dist_f))
        else:
            ex_id, ex_dist, ex_sim = existing
            if ex_dist != dist_f or ex_sim != sim:
                to_update.append((dist_f, sim, ex_id))
        linked += 1

    return linked, to_insert, to_update


_PRIMARY_FACE_AREA_RATIO = 0.35


def _load_burst_face_metrics(
    conn: sqlite3.Connection,
    asset_ids: list[int],
) -> dict[int, dict[str, Any]]:
    """Load per-asset primary-face blink & eye-sharpness stats from face_detections."""
    if not asset_ids:
        return {}

    unique_ids = list(dict.fromkeys(int(aid) for aid in asset_ids))
    faces_by_asset: dict[int, list[dict[str, Any]]] = {}
    chunk_size = 500
    for start in range(0, len(unique_ids), chunk_size):
        chunk = unique_ids[start : start + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT asset_id, bbox_w, bbox_h, is_blinking, eye_sharpness, smile_score
            FROM face_detections
            WHERE asset_id IN ({placeholders})
              AND assignment_state != 'ignored_non_face'
            """,
            chunk,
        ).fetchall()
        for r in rows:
            aid = int(r["asset_id"])
            faces_by_asset.setdefault(aid, []).append(
                {
                    "area": max(0.0, float(r["bbox_w"]) * float(r["bbox_h"])),
                    "is_blinking": bool(r["is_blinking"]),
                    "eye_sharpness": (
                        float(r["eye_sharpness"]) if r["eye_sharpness"] is not None else None
                    ),
                    "smile_score": (
                        float(r["smile_score"]) if r["smile_score"] is not None else None
                    ),
                }
            )

    summary: dict[int, dict[str, Any]] = {}
    for aid, flist in faces_by_asset.items():
        max_area = max((f["area"] for f in flist), default=0.0)
        area_floor = max_area * _PRIMARY_FACE_AREA_RATIO
        primary = [f for f in flist if f["area"] >= area_floor] if max_area > 0.0 else flist
        if not primary:
            primary = flist
        has_primary_blink = any(f["is_blinking"] for f in primary)
        eye_vals = [f["eye_sharpness"] for f in primary if f["eye_sharpness"] is not None]
        avg_eye_sharpness = (sum(eye_vals) / len(eye_vals)) if eye_vals else None
        summary[aid] = {
            "face_count": len(primary),
            "has_primary_blink": has_primary_blink,
            "avg_eye_sharpness": avg_eye_sharpness,
        }
    return summary


def _pick_auto_best(frames: list[dict[str, Any]]) -> int:
    """Pick best burst keeper: penalize blinking primary faces and factor avg(eye_sharpness)."""

    def _frame_score_key(f: dict[str, Any]) -> tuple[int, int, float, float, int, int]:
        has_blink = bool(f.get("has_primary_blink", False))
        not_blinking = 0 if has_blink else 1

        frame_sharp = (
            float(f["sharpness_score"]) if f.get("sharpness_score") is not None else None
        )
        eye_sharp = (
            float(f["avg_eye_sharpness"]) if f.get("avg_eye_sharpness") is not None else None
        )
        has_sharp = 1 if (eye_sharp is not None or frame_sharp is not None) else 0

        if eye_sharp is not None and frame_sharp is not None:
            composite_sharp = 0.75 * eye_sharp + 0.25 * frame_sharp
        elif eye_sharp is not None:
            composite_sharp = eye_sharp
        elif frame_sharp is not None:
            composite_sharp = frame_sharp
        else:
            composite_sharp = -1.0

        if has_blink and composite_sharp > 0.0:
            composite_sharp *= 0.25

        return (
            not_blinking,
            has_sharp,
            composite_sharp,
            frame_sharp if frame_sharp is not None else -1.0,
            int(f["rating"] or 0),
            -int(f["id"]),
        )

    best = max(frames, key=_frame_score_key)
    return int(best["id"])


def _plan_burst_groups(
    conn: sqlite3.Connection,
    *,
    library_id: int | None,
    burst_window_seconds: float,
) -> dict[str, Any]:
    """Compute burst-group diffs entirely on a read-only connection (zero write lock)."""
    where = [
        "a.status = 'active'",
        "a.primary_asset_id IS NULL",
        "a.media_type = 'photo'",
    ]
    params: list[Any] = []
    if library_id is not None:
        where.append("a.library_id = ?")
        params.append(library_id)

    # Only transfer/parse raw_exif_json when it actually contains 'burst' (~<1% of photos),
    # eliminating >100k redundant json.loads() calls on large libraries.
    rows = conn.execute(
        f"""
        SELECT
            a.id, a.library_id, a.captured_at_utc, a.phash_64, a.dhash_64,
            a.sharpness_score, a.rating, a.burst_group_id,
            a.date_precision, a.date_origin,
            m.camera_model,
            CASE
                WHEN m.raw_exif_json IS NOT NULL
                 AND instr(lower(m.raw_exif_json), 'burst') > 0
                THEN m.raw_exif_json
                ELSE NULL
            END AS raw_exif_json
        FROM assets a
        LEFT JOIN asset_metadata m ON m.asset_id = a.id
        WHERE {' AND '.join(where)}
        ORDER BY a.library_id ASC, a.captured_at_utc ASC, a.id ASC
        """,
        params,
    ).fetchall()

    bg_where = "WHERE library_id = ?" if library_id is not None else ""
    bg_params = (library_id,) if library_id is not None else ()
    existing_groups: dict[int, dict[str, Any]] = {
        int(r["id"]): dict(r)
        for r in conn.execute(
            f"""
            SELECT
                id, library_id, started_at_utc, ended_at_utc, frame_count,
                representative_asset_id, best_asset_id, selection_source
            FROM burst_groups
            {bg_where}
            """,
            bg_params,
        ).fetchall()
    }

    frames: list[dict[str, Any]] = []
    asset_cur_bg: dict[int, int | None] = {}
    for r in rows:
        item = dict(r)
        aid = int(r["id"])
        asset_cur_bg[aid] = int(r["burst_group_id"]) if r["burst_group_id"] is not None else None
        item["ts"] = _parse_iso_ts(str(r["captured_at_utc"]))
        raw_exif = r["raw_exif_json"]
        item["burst_uuid"] = _extract_burst_uuid(raw_exif) if raw_exif is not None else None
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

    # 2. Temporal + camera + visual continuity burst grouping
    # Exclude estimated / clockless timestamps (mtime, folder-year, or date-only scans)
    # so copied EXIF-less files never collapse into false bursts.
    # For rapid shots (<= 3.0s apart, same camera & library), allow slight scene changes
    # (e.g. a passerby stepping out of frame): accept when min(phash_dist, dhash_dist) <= 16
    # OR both phash_dist <= 18 and dhash_dist <= 18.
    by_lib_camera: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for f in frames:
        if int(f["id"]) in assigned_ids:
            continue
        if str(f.get("date_precision") or "time") != "time" or str(f.get("date_origin") or "camera") in ("mtime", "folder"):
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
            delta_s = (cur_ts - prev_ts) if (prev_ts is not None and cur_ts is not None) else None
            within_time = delta_s is not None and 0.0 <= delta_s <= burst_window_seconds

            p_dist = (
                hamming_distance_64(int(prev["phash_64"]), int(cur["phash_64"]))
                if prev.get("phash_64") is not None and cur.get("phash_64") is not None
                else None
            )
            d_dist = (
                hamming_distance_64(int(prev["dhash_64"]), int(cur["dhash_64"]))
                if prev.get("dhash_64") is not None and cur.get("dhash_64") is not None
                else None
            )

            visually_continuous = True
            if delta_s is not None and delta_s <= RAPID_BURST_WINDOW_SECONDS:
                if p_dist is not None and d_dist is not None:
                    visually_continuous = (
                        min(p_dist, d_dist) <= RAPID_BURST_MIN_HASH_MAX_HAMMING
                        or (
                            p_dist <= RAPID_BURST_HASH_MAX_HAMMING
                            and d_dist <= RAPID_BURST_HASH_MAX_HAMMING
                        )
                    )
                elif d_dist is not None:
                    visually_continuous = d_dist <= RAPID_BURST_HASH_MAX_HAMMING
                elif p_dist is not None:
                    visually_continuous = p_dist <= RAPID_BURST_HASH_MAX_HAMMING
            elif d_dist is not None:
                visually_continuous = d_dist <= BURST_DHASH_MAX_HAMMING
            elif p_dist is not None:
                visually_continuous = p_dist <= BURST_DHASH_MAX_HAMMING

            if within_time and visually_continuous:
                current_run.append(cur)
            else:
                if len(current_run) >= 2:
                    burst_runs.append(current_run)
                current_run = [cur]

        if len(current_run) >= 2:
            burst_runs.append(current_run)

    active_reused_ids: set[int] = set()
    grouped_asset_ids: set[int] = set()

    # Preload primary-face blink & eye-sharpness metrics for all assets inside burst runs
    run_asset_ids = [int(f["id"]) for run in burst_runs for f in run]
    face_metrics_by_asset = _load_burst_face_metrics(conn, run_asset_ids)

    groups_to_update: list[tuple[str, str, int, int, int, str, int]] = []
    groups_to_insert: list[tuple[int, str, str, int, int, str, list[int]]] = []
    asset_links_existing: list[tuple[int, int, int]] = []

    for run in burst_runs:
        lib_id = int(run[0]["library_id"])
        run_ids = {int(f["id"]) for f in run}
        started_at = str(run[0]["captured_at_utc"])
        ended_at = str(run[-1]["captured_at_utc"])
        frame_count = len(run)

        for f in run:
            fm = face_metrics_by_asset.get(int(f["id"]))
            if fm is not None:
                f["face_count"] = fm["face_count"]
                f["has_primary_blink"] = fm["has_primary_blink"]
                f["avg_eye_sharpness"] = fm["avg_eye_sharpness"]
            else:
                f["face_count"] = 0
                f["has_primary_blink"] = False
                f["avg_eye_sharpness"] = None

        reused_bg_id: int | None = None
        for f in run:
            prev_bg = f["burst_group_id"]
            if (
                prev_bg is not None
                and int(prev_bg) in existing_groups
                and int(prev_bg) not in active_reused_ids
            ):
                reused_bg_id = int(prev_bg)
                break

        best_id = _pick_auto_best(run)
        selection_source = "auto_sharpness"

        if reused_bg_id is not None:
            old_bg = existing_groups[reused_bg_id]
            old_best = old_bg.get("best_asset_id")
            old_source = str(old_bg.get("selection_source") or "")
            if old_best is not None and int(old_best) in run_ids and (
                old_source in ("user", "gemini_burst_score")
            ):
                best_id = int(old_best)
                selection_source = old_source

            # Diff-only: skip UPDATE when nothing on this burst group changed
            changed = (
                str(old_bg.get("started_at_utc") or "") != started_at
                or str(old_bg.get("ended_at_utc") or "") != ended_at
                or int(old_bg.get("frame_count") or 0) != frame_count
                or (
                    int(old_bg["representative_asset_id"])
                    if old_bg.get("representative_asset_id") is not None
                    else None
                )
                != best_id
                or (int(old_best) if old_best is not None else None) != best_id
                or str(old_bg.get("selection_source") or "") != selection_source
            )
            if changed:
                groups_to_update.append(
                    (started_at, ended_at, frame_count, best_id, best_id, selection_source, reused_bg_id)
                )

            active_reused_ids.add(reused_bg_id)
            for aid in run_ids:
                grouped_asset_ids.add(aid)
                if asset_cur_bg.get(aid) != reused_bg_id:
                    asset_links_existing.append((reused_bg_id, aid, reused_bg_id))
        else:
            groups_to_insert.append(
                (lib_id, started_at, ended_at, frame_count, best_id, selection_source, sorted(run_ids))
            )
            grouped_asset_ids.update(run_ids)

    assets_to_clear = [
        aid for aid, cur_bg in asset_cur_bg.items() if cur_bg is not None and aid not in grouped_asset_ids
    ]
    groups_to_delete = [
        old_bg_id for old_bg_id in existing_groups if old_bg_id not in active_reused_ids
    ]

    return {
        "burst_groups_count": len(active_reused_ids) + len(groups_to_insert),
        "burst_frames_count": len(grouped_asset_ids),
        "groups_to_update": groups_to_update,
        "groups_to_insert": groups_to_insert,
        "asset_links_existing": asset_links_existing,
        "assets_to_clear": assets_to_clear,
        "groups_to_delete": groups_to_delete,
    }


def _apply_duplicate_and_burst_plan(
    db: Database,
    *,
    exact_to_insert: list[tuple[int, int]],
    exact_to_update: list[int],
    near_to_insert: list[tuple[int, int, float, float]],
    near_to_update: list[tuple[float, float, int]],
    burst_plan: dict[str, Any],
) -> None:
    """Apply only changed duplicate/burst rows in short chunked write_tx() batches (<30ms each)."""
    for chunk in _chunked(exact_to_insert, _WRITE_PAIR_BATCH_SIZE):
        with db.write_tx() as wconn:
            wconn.executemany(
                """
                INSERT INTO asset_pairs (
                    primary_asset_id, secondary_asset_id, pair_type,
                    similarity_score, distance, detected_by, status
                )
                VALUES (?, ?, 'exact_duplicate', 1.0, 0.0, 'sha256', 'active')
                ON CONFLICT(primary_asset_id, secondary_asset_id, pair_type) DO NOTHING
                """,
                chunk,
            )

    for chunk in _chunked(exact_to_update, _WRITE_PAIR_BATCH_SIZE):
        with db.write_tx() as wconn:
            wconn.executemany(
                """
                UPDATE asset_pairs
                SET distance = 0.0, similarity_score = 1.0
                WHERE id = ?
                """,
                [(pid,) for pid in chunk],
            )

    for chunk in _chunked(near_to_insert, _WRITE_PAIR_BATCH_SIZE):
        with db.write_tx() as wconn:
            wconn.executemany(
                """
                INSERT INTO asset_pairs (
                    primary_asset_id, secondary_asset_id, pair_type,
                    similarity_score, distance, detected_by, status
                )
                VALUES (?, ?, 'near_duplicate', ?, ?, 'perceptual_hash', 'active')
                ON CONFLICT(primary_asset_id, secondary_asset_id, pair_type) DO NOTHING
                """,
                chunk,
            )

    for chunk in _chunked(near_to_update, _WRITE_PAIR_BATCH_SIZE):
        with db.write_tx() as wconn:
            wconn.executemany(
                """
                UPDATE asset_pairs
                SET distance = ?, similarity_score = ?
                WHERE id = ?
                """,
                chunk,
            )

    # Update changed existing burst groups (preserving any concurrent manual user pick)
    groups_to_update: list[tuple[str, str, int, int, int, str, int]] = burst_plan["groups_to_update"]
    for chunk in _chunked(groups_to_update, _WRITE_BURST_BATCH_SIZE):
        with db.write_tx() as wconn:
            wconn.executemany(
                """
                UPDATE burst_groups
                SET started_at_utc = ?,
                    ended_at_utc = ?,
                    frame_count = ?,
                    representative_asset_id = CASE
                        WHEN selection_source IN ('user', 'gemini_burst_score') THEN representative_asset_id
                        ELSE ?
                    END,
                    best_asset_id = CASE
                        WHEN selection_source IN ('user', 'gemini_burst_score') THEN best_asset_id
                        ELSE ?
                    END,
                    selection_source = CASE
                        WHEN selection_source IN ('user', 'gemini_burst_score') THEN selection_source
                        ELSE ?
                    END,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                chunk,
            )

    # Insert brand-new burst groups and link their member assets in short chunks
    groups_to_insert: list[tuple[int, str, str, int, int, str, list[int]]] = burst_plan[
        "groups_to_insert"
    ]
    for chunk in _chunked(groups_to_insert, _WRITE_BURST_BATCH_SIZE):
        with db.write_tx() as wconn:
            new_asset_links: list[tuple[int, int, int]] = []
            for lib_id, started_at, ended_at, frame_count, best_id, selection_source, run_ids in chunk:
                cur = wconn.execute(
                    """
                    INSERT INTO burst_groups (
                        library_id, started_at_utc, ended_at_utc, frame_count,
                        representative_asset_id, best_asset_id, selection_source
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    RETURNING id
                    """,
                    (lib_id, started_at, ended_at, frame_count, best_id, best_id, selection_source),
                )
                bg_id = int(cur.fetchone()["id"])
                for aid in run_ids:
                    new_asset_links.append((bg_id, aid, bg_id))
            if new_asset_links:
                wconn.executemany(
                    """
                    UPDATE assets
                    SET burst_group_id = ?,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ? AND (burst_group_id IS NULL OR burst_group_id != ?)
                    """,
                    new_asset_links,
                )

    asset_links_existing: list[tuple[int, int, int]] = burst_plan["asset_links_existing"]
    for chunk in _chunked(asset_links_existing, _WRITE_ASSET_BATCH_SIZE):
        with db.write_tx() as wconn:
            wconn.executemany(
                """
                UPDATE assets
                SET burst_group_id = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ? AND (burst_group_id IS NULL OR burst_group_id != ?)
                """,
                chunk,
            )

    assets_to_clear: list[int] = burst_plan["assets_to_clear"]
    for chunk in _chunked(assets_to_clear, _WRITE_ASSET_BATCH_SIZE):
        with db.write_tx() as wconn:
            wconn.executemany(
                "UPDATE assets SET burst_group_id = NULL WHERE id = ?",
                [(aid,) for aid in chunk],
            )

    groups_to_delete: list[int] = burst_plan["groups_to_delete"]
    for chunk in _chunked(groups_to_delete, _WRITE_BURST_BATCH_SIZE):
        with db.write_tx() as wconn:
            wconn.executemany(
                "DELETE FROM burst_groups WHERE id = ?",
                [(bg_id,) for bg_id in chunk],
            )


def recompute_duplicates_and_bursts(
    db: Database,
    *,
    library_id: int | None = None,
    near_dup_threshold: int | None = None,
    burst_window_seconds: float | None = None,
) -> dict[str, int]:
    """Recompute exact duplicates, near duplicates (pHash/dHash), and burst stacks.

    All full-catalog reads and Python computation execute on a read-only connection with zero
    SQLite write lock; only changed rows are committed in short chunked write transactions so
    concurrent API writes (e.g. naming faces/clusters) never stall.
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

        exact_count, exact_pairs, exact_to_insert, exact_to_update = _plan_exact_duplicates(
            rconn, library_id=library_id
        )
        near_count, near_to_insert, near_to_update = _plan_near_duplicates(
            rconn,
            library_id=library_id,
            threshold=threshold,
            exact_pairs=exact_pairs,
        )
        burst_plan = _plan_burst_groups(
            rconn,
            library_id=library_id,
            burst_window_seconds=window_s,
        )

    _apply_duplicate_and_burst_plan(
        db,
        exact_to_insert=exact_to_insert,
        exact_to_update=exact_to_update,
        near_to_insert=near_to_insert,
        near_to_update=near_to_update,
        burst_plan=burst_plan,
    )

    return {
        "exact_duplicates": exact_count,
        "near_duplicates": near_count,
        "burst_groups": int(burst_plan["burst_groups_count"]),
        "burst_frames": int(burst_plan["burst_frames_count"]),
    }
