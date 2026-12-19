"""Video Intelligence DB queries: scene keyframes, 512-d keyframe vector search, sprites & transcripts."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Sequence
from typing import Any

import numpy as np

from mirrormere.db.queries.assets import sync_asset_search_doc
from mirrormere.models import (
    VideoIntelligenceOut,
    VideoKeyframeOut,
    VideoTranscriptSegmentOut,
)

KEYFRAME_EMBEDDING_DIM = 512
KEYFRAME_EMBEDDING_BYTES = KEYFRAME_EMBEDDING_DIM * 4
_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


def _normalize_keyframe_vector(vector: bytes | np.ndarray) -> tuple[np.ndarray, bytes]:
    if isinstance(vector, np.ndarray):
        vec = np.asarray(vector, dtype=np.float32).reshape(-1).copy()
        if vec.shape[0] != KEYFRAME_EMBEDDING_DIM:
            raise ValueError(
                f"Expected {KEYFRAME_EMBEDDING_DIM}-d float32 embedding, got {vec.shape[0]}"
            )
    else:
        raw = bytes(vector)
        if len(raw) != KEYFRAME_EMBEDDING_BYTES:
            raise ValueError(
                f"Expected {KEYFRAME_EMBEDDING_BYTES} bytes ({KEYFRAME_EMBEDDING_DIM} float32), "
                f"got {len(raw)}"
            )
        vec = np.frombuffer(raw, dtype=np.float32).copy()
    norm = float(np.linalg.norm(vec))
    if norm > 0.0:
        vec /= np.float32(norm)
    return vec, vec.astype(np.float32, copy=False).tobytes()


def _parse_sprite_meta(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    return None


def _vec_keyframe_row_count(conn: sqlite3.Connection) -> int:
    try:
        return int(conn.execute("SELECT COUNT(*) FROM vec_video_keyframes_rowids").fetchone()[0])
    except sqlite3.OperationalError:
        return int(conn.execute("SELECT COUNT(*) FROM vec_video_keyframes").fetchone()[0])


def upsert_video_keyframes(
    conn: sqlite3.Connection,
    asset_id: int,
    keyframes_spec: Sequence[dict[str, Any]],
    *,
    sprite_rel_path: str | None = None,
    sprite_meta: dict[str, Any] | None = None,
) -> list[VideoKeyframeOut]:
    """Replace keyframes, 512-d keyframe embeddings, and optional hover-scrub sprite metadata for a video."""
    aid = int(asset_id)

    # Clear existing vectors and keyframes cleanly (vec0 delete discipline)
    conn.execute("DELETE FROM vec_video_keyframes WHERE asset_id = ?", (aid,))
    conn.execute("DELETE FROM video_keyframes WHERE asset_id = ?", (aid,))

    ordered_specs = sorted(keyframes_spec, key=lambda s: float(s["timestamp_sec"]))
    results: list[VideoKeyframeOut] = []

    for spec in ordered_specs:
        ts = float(spec["timestamp_sec"])
        rel_path = str(spec["rel_path"])
        width = int(spec.get("width", 0) or 0)
        height = int(spec.get("height", 0) or 0)

        row = conn.execute(
            """
            INSERT INTO video_keyframes (
                asset_id, timestamp_sec, rel_path, width, height, created_at
            )
            VALUES (?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            RETURNING id
            """,
            (aid, ts, rel_path, width, height),
        ).fetchone()
        kf_id = int(row["id"])

        emb = spec.get("embedding")
        if emb is None:
            emb = spec.get("vector_bytes")
        if emb is not None:
            _, norm_bytes = _normalize_keyframe_vector(emb)
            conn.execute(
                """
                INSERT INTO vec_video_keyframes (
                    keyframe_id, asset_id, timestamp_sec, embedding
                )
                VALUES (?, ?, ?, ?)
                """,
                (kf_id, aid, ts, norm_bytes),
            )

        results.append(
            VideoKeyframeOut(
                id=kf_id,
                asset_id=aid,
                timestamp_sec=ts,
                thumb_url=f"/media/video-keyframe/{kf_id}",
            )
        )

    if sprite_rel_path is not None or sprite_meta is not None:
        meta_json = (
            json.dumps(sprite_meta, separators=(",", ":"), ensure_ascii=False)
            if sprite_meta is not None
            else None
        )
        conn.execute(
            """
            UPDATE assets
            SET video_sprite_rel_path = COALESCE(?, video_sprite_rel_path),
                video_sprite_meta_json = COALESCE(?, video_sprite_meta_json),
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (sprite_rel_path, meta_json, aid),
        )

    return results


def search_video_keyframes(
    conn: sqlite3.Connection,
    query_vector_bytes: bytes,
    *,
    top_k: int = 50,
    dedupe_by_asset: bool = True,
) -> list[tuple[int, float, float]]:
    """Search vec_video_keyframes by 512-d cosine similarity.

    Returns list of (asset_id, timestamp_sec, similarity) ordered by similarity descending.
    """
    clamped_k = max(1, min(int(top_k), 2000))
    q_unit, norm_bytes = _normalize_keyframe_vector(query_vector_bytes)
    if float(np.linalg.norm(q_unit)) == 0.0:
        return []

    total_rows = _vec_keyframe_row_count(conn)
    if total_rows == 0:
        return []

    fetch_k = min(total_rows, max(clamped_k * 4, clamped_k) if dedupe_by_asset else clamped_k)
    fetch_k = min(fetch_k, 2000)

    rows = conn.execute(
        """
        SELECT asset_id, timestamp_sec, distance
        FROM vec_video_keyframes
        WHERE embedding MATCH ? AND k = ?
        ORDER BY distance ASC
        """,
        (norm_bytes, fetch_k),
    ).fetchall()

    hits: list[tuple[int, float, float]] = []
    seen_assets: set[int] = set()
    for r in rows:
        aid = int(r["asset_id"])
        if dedupe_by_asset and aid in seen_assets:
            continue
        seen_assets.add(aid)
        ts = float(r["timestamp_sec"])
        sim = max(0.0, min(1.0, 1.0 - float(r["distance"])))
        hits.append((aid, ts, sim))
        if len(hits) >= clamped_k:
            break

    return hits


def replace_video_transcript(
    conn: sqlite3.Connection,
    asset_id: int,
    segments: Sequence[dict[str, Any]],
    *,
    model_version: str = "faster-whisper",
) -> list[VideoTranscriptSegmentOut]:
    """Replace timestamped transcript segments for a video and sync asset_search_docs + FTS5."""
    aid = int(asset_id)
    conn.execute("DELETE FROM video_transcripts WHERE asset_id = ?", (aid,))

    ordered = sorted(segments, key=lambda s: (float(s["start_sec"]), float(s["end_sec"])))
    out: list[VideoTranscriptSegmentOut] = []

    for seg in ordered:
        text = str(seg.get("text", "")).strip()
        if not text:
            continue
        start_sec = float(seg["start_sec"])
        end_sec = float(seg["end_sec"])
        lang_raw = seg.get("language")
        language = str(lang_raw).strip() if lang_raw is not None and str(lang_raw).strip() else None

        row = conn.execute(
            """
            INSERT INTO video_transcripts (
                asset_id, start_sec, end_sec, text, language, model_version, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            RETURNING id
            """,
            (aid, start_sec, end_sec, text, language, str(model_version)),
        ).fetchone()
        out.append(
            VideoTranscriptSegmentOut(
                id=int(row["id"]),
                asset_id=aid,
                start_sec=start_sec,
                end_sec=end_sec,
                text=text,
                language=language,
            )
        )

    sync_asset_search_doc(conn, aid)
    return out


def get_video_intelligence(
    conn: sqlite3.Connection,
    asset_id: int,
) -> VideoIntelligenceOut:
    """Return sprite metadata, scene keyframes, and transcript segments for an asset."""
    aid = int(asset_id)
    asset_row = conn.execute(
        "SELECT video_sprite_rel_path, video_sprite_meta_json FROM assets WHERE id = ?",
        (aid,),
    ).fetchone()

    sprite_url: str | None = None
    sprite_meta: dict[str, Any] | None = None
    if asset_row is not None:
        if asset_row["video_sprite_rel_path"]:
            sprite_url = f"/media/video-sprite/{aid}"
        sprite_meta = _parse_sprite_meta(asset_row["video_sprite_meta_json"])

    kf_rows = conn.execute(
        """
        SELECT id, asset_id, timestamp_sec
        FROM video_keyframes
        WHERE asset_id = ?
        ORDER BY timestamp_sec ASC, id ASC
        """,
        (aid,),
    ).fetchall()
    keyframes = [
        VideoKeyframeOut(
            id=int(r["id"]),
            asset_id=int(r["asset_id"]),
            timestamp_sec=float(r["timestamp_sec"]),
            thumb_url=f"/media/video-keyframe/{int(r['id'])}",
        )
        for r in kf_rows
    ]

    tr_rows = conn.execute(
        """
        SELECT id, asset_id, start_sec, end_sec, text, language
        FROM video_transcripts
        WHERE asset_id = ?
        ORDER BY start_sec ASC, id ASC
        """,
        (aid,),
    ).fetchall()
    transcript_segments = [
        VideoTranscriptSegmentOut(
            id=int(r["id"]),
            asset_id=int(r["asset_id"]),
            start_sec=float(r["start_sec"]),
            end_sec=float(r["end_sec"]),
            text=str(r["text"]),
            language=r["language"],
        )
        for r in tr_rows
    ]

    return VideoIntelligenceOut(
        asset_id=aid,
        sprite_url=sprite_url,
        sprite_meta=sprite_meta,
        keyframes=keyframes,
        transcript_segments=transcript_segments,
    )


def find_transcript_match_timestamp(
    conn: sqlite3.Connection,
    asset_id: int,
    query: str,
) -> float | None:
    """Return the best matching transcript segment start_sec for a query on a video, or None."""
    clean_q = (query or "").strip()
    if not clean_q:
        return None
    tokens = list(dict.fromkeys(tok.lower() for tok in _TOKEN_RE.findall(clean_q)))
    if not tokens:
        return None

    rows = conn.execute(
        """
        SELECT start_sec, text
        FROM video_transcripts
        WHERE asset_id = ?
        ORDER BY start_sec ASC, id ASC
        """,
        (int(asset_id),),
    ).fetchall()
    if not rows:
        return None

    phrase_lower = clean_q.lower()
    prefix_patterns = [
        re.compile(r"\b" + re.escape(tok), re.IGNORECASE | re.UNICODE) for tok in tokens
    ]

    best_score = 0
    best_ts: float | None = None
    for row in rows:
        seg_text = str(row["text"])
        seg_lower = seg_text.lower()
        score = 0
        if len(tokens) > 1 and phrase_lower in seg_lower:
            score += 100
        for tok, pat in zip(tokens, prefix_patterns, strict=True):
            if pat.search(seg_text):
                score += 10
            elif tok in seg_lower:
                score += 5
        if score > best_score:
            best_score = score
            best_ts = float(row["start_sec"])

    return best_ts


def get_video_keyframe_rel_path(conn: sqlite3.Connection, keyframe_id: int) -> str | None:
    """Return cached relative path for a video keyframe thumbnail."""
    row = conn.execute(
        "SELECT rel_path FROM video_keyframes WHERE id = ?",
        (int(keyframe_id),),
    ).fetchone()
    return str(row["rel_path"]) if row is not None else None


def get_video_sprite_rel_path(conn: sqlite3.Connection, asset_id: int) -> str | None:
    """Return cached relative path for a video hover-scrub sprite sheet."""
    row = conn.execute(
        "SELECT video_sprite_rel_path FROM assets WHERE id = ?",
        (int(asset_id),),
    ).fetchone()
    if row is None or not row["video_sprite_rel_path"]:
        return None
    return str(row["video_sprite_rel_path"])
