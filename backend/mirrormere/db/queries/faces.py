"""Deterministic face detection storage, multi-prototype matching, HITL actions & grouped undo."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterable, Sequence
from typing import Any

import numpy as np
from pydantic import Field

from mirrormere.db.queries.assets import (
    decode_cursor,
    encode_cursor,
    row_to_summary,
    sync_asset_search_doc,
    sync_people_names_for_assets,
)
from mirrormere.models import (
    AllSuggestionsResponse,
    AssetListResponse,
    EntityType,
    FaceClusterOut,
    FaceDetectionOut,
    IgnoredClustersResponse,
    LikenessReferenceOut,
    PeopleOverviewResponse,
    PeopleStatsOut,
    PersonDetailOut,
    PersonPrototypeOut,
    PersonSummaryOut,
    PersonUpdateRequest,
    SuggestionPersonSummaryOut,
    UndoResponse,
)

FACE_EMBEDDING_DIM = 512
FACE_EMBEDDING_BYTES = FACE_EMBEDDING_DIM * 4
DEFAULT_AUTO_MAX_DIST = 0.38  # cosine sim >= 0.62
DEFAULT_SUGGEST_MAX_DIST = 0.48  # cosine sim >= 0.52
DEFAULT_MIN_MARGIN = 0.06
DEFAULT_MAX_EXEMPLARS = 5
_MIN_PROTOTYPE_DIVERSITY_DIST = 0.12
_VALID_ENTITY_TYPES = frozenset({"person", "pet"})
_SQLITE_IN_CHUNK_SIZE = 450


def _chunked[T](items: Sequence[T], size: int = _SQLITE_IN_CHUNK_SIZE) -> Iterable[Sequence[T]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _validate_entity_type(entity_type: str) -> EntityType:
    cleaned = str(entity_type).strip().lower()
    if cleaned not in _VALID_ENTITY_TYPES:
        raise ValueError(f"Unsupported entity_type: {entity_type!r} (expected 'person' or 'pet')")
    return cleaned  # type: ignore[return-value]


class ClusterNotFoundError(ValueError):
    """Raised when a face cluster no longer exists and no matching unassigned faces remain."""


class ClusterConflictError(ValueError):
    """Raised when a face cluster was already named, matched, or hidden concurrently."""


class UndoExecutionResult(UndoResponse):
    """UndoResponse carrying changed/deferred asset_ids for internal sync & text_embed (excluded from JSON)."""

    changed_asset_ids: list[int] = Field(default_factory=list, exclude=True)
    deferred_search_asset_ids: list[int] = Field(default_factory=list, exclude=True)


def _normalize_embedding_bytes(embedding_f32: bytes) -> tuple[np.ndarray, bytes]:
    if len(embedding_f32) != FACE_EMBEDDING_BYTES:
        raise ValueError(
            f"Face embedding must be exactly {FACE_EMBEDDING_BYTES} bytes (512 float32), "
            f"got {len(embedding_f32)}"
        )
    vec = np.frombuffer(embedding_f32, dtype=np.float32).copy()
    norm = float(np.linalg.norm(vec))
    if norm > 0.0:
        vec /= np.float32(norm)
    return vec, vec.astype(np.float32, copy=False).tobytes()


def ensure_face_model_config(
    conn: sqlite3.Connection,
    model_id: str = "insightface/buffalo_l",
) -> int:
    """Ensure an ai_model_configs row exists for the local CPU face embedding model."""
    row = conn.execute(
        """
        SELECT id FROM ai_model_configs
        WHERE provider = 'onnx_local'
          AND model_id = ?
          AND task_type = 'face_embed'
          AND prompt_version = 'v1'
          AND schema_version = 'v1'
        """,
        (model_id,),
    ).fetchone()
    if row is not None:
        return int(row["id"])

    cur = conn.execute(
        """
        INSERT INTO ai_model_configs (
            provider, model_id, task_type, prompt_version, schema_version, embedding_dim
        )
        VALUES ('onnx_local', ?, 'face_embed', 'v1', 'v1', ?)
        RETURNING id
        """,
        (model_id, FACE_EMBEDDING_DIM),
    )
    return int(cur.fetchone()["id"])


def _sync_vec_face_row(conn: sqlite3.Connection, face_id: int) -> None:
    row = conn.execute(
        """
        SELECT id, asset_id, embedding_f32, person_id, assignment_state
        FROM face_detections
        WHERE id = ?
        """,
        (face_id,),
    ).fetchone()
    if row is None:
        conn.execute("DELETE FROM vec_face_embeddings WHERE face_id = ?", (face_id,))
        return
    pid = int(row["person_id"]) if row["person_id"] is not None else 0
    cur = conn.execute(
        """
        UPDATE vec_face_embeddings
        SET person_id = ?, assignment_state = ?
        WHERE face_id = ?
        """,
        (pid, str(row["assignment_state"]), face_id),
    )
    if cur.rowcount == 0:
        conn.execute(
            """
            INSERT INTO vec_face_embeddings (face_id, embedding, person_id, assignment_state, asset_id)
            VALUES (?, ?, ?, ?, ?)
            """,
            (face_id, row["embedding_f32"], pid, str(row["assignment_state"]), int(row["asset_id"])),
        )


def _insert_missing_vec_faces(conn: sqlite3.Connection, face_ids: Sequence[int]) -> None:
    """Insert vec_face_embeddings rows for any face_ids missing from the virtual table."""
    if not face_ids:
        return
    for chunk in _chunked(face_ids):
        missing = [
            int(fid)
            for fid in chunk
            if conn.execute(
                "SELECT 1 FROM vec_face_embeddings WHERE face_id = ?",
                (int(fid),),
            ).fetchone()
            is None
        ]
        if not missing:
            continue
        mph = ",".join("?" for _ in missing)
        rows = conn.execute(
            f"""
            SELECT id, asset_id, embedding_f32, person_id, assignment_state
            FROM face_detections
            WHERE id IN ({mph})
            """,
            missing,
        ).fetchall()
        if rows:
            conn.executemany(
                """
                INSERT INTO vec_face_embeddings (face_id, embedding, person_id, assignment_state, asset_id)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (
                        int(r["id"]),
                        r["embedding_f32"],
                        int(r["person_id"]) if r["person_id"] is not None else 0,
                        str(r["assignment_state"]),
                        int(r["asset_id"]),
                    )
                    for r in rows
                ],
            )


def _bulk_update_vec_faces_uniform(
    conn: sqlite3.Connection,
    face_ids: Sequence[int],
    *,
    person_id: int | None,
    assignment_state: str,
) -> None:
    """Fast PK-indexed metadata update on vec_face_embeddings (avoids vec0 full scan on IN (...))."""
    if not face_ids:
        return
    pid = int(person_id) if person_id is not None else 0
    for chunk in _chunked(face_ids):
        params = [(pid, assignment_state, int(fid)) for fid in chunk]
        cur = conn.executemany(
            """
            UPDATE vec_face_embeddings
            SET person_id = ?, assignment_state = ?
            WHERE face_id = ?
            """,
            params,
        )
        if cur.rowcount < len(chunk):
            _insert_missing_vec_faces(conn, chunk)


def _sync_vec_face_rows_bulk(conn: sqlite3.Connection, face_ids: Sequence[int]) -> None:
    """Fast chunked sync of vec_face_embeddings metadata from face_detections (avoids reading BLOBs)."""
    if not face_ids:
        return
    uniq = sorted({int(fid) for fid in face_ids})
    for chunk in _chunked(uniq):
        ph = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT id, person_id, assignment_state
            FROM face_detections
            WHERE id IN ({ph})
            """,
            chunk,
        ).fetchall()
        params = [
            (
                int(r["person_id"]) if r["person_id"] is not None else 0,
                str(r["assignment_state"]),
                int(r["id"]),
            )
            for r in rows
        ]
        if params:
            cur = conn.executemany(
                """
                UPDATE vec_face_embeddings
                SET person_id = ?, assignment_state = ?
                WHERE face_id = ?
                """,
                params,
            )
            if cur.rowcount < len(params):
                _insert_missing_vec_faces(conn, [int(r["id"]) for r in rows])


def upsert_face_detection(
    conn: sqlite3.Connection,
    *,
    asset_id: int,
    bbox_x: float,
    bbox_y: float,
    bbox_w: float,
    bbox_h: float,
    landmarks_5pt: list[list[float]] | str,
    det_score: float,
    quality_score: float,
    embedding_f32: bytes,
    cluster_eligible: bool = True,
    face_pixel_size: int | None = None,
    yaw_deg: float | None = None,
    pitch_deg: float | None = None,
    roll_deg: float | None = None,
    face_crop_rel_path: str | None = None,
    ear_min: float | None = None,
    eye_sharpness: float | None = None,
    smile_score: float | None = None,
    is_blinking: bool = False,
    entity_type: EntityType = "person",
    model_id: str = "insightface/buffalo_l",
    model_config_id: int | None = None,
) -> int:
    """Insert a face detection + L2-normalized 512-d vector into face_detections and vec_face_embeddings."""
    valid_entity_type = _validate_entity_type(entity_type)
    _, norm_bytes = _normalize_embedding_bytes(embedding_f32)
    mc_id = (
        model_config_id
        if model_config_id is not None
        else ensure_face_model_config(conn, model_id)
    )
    lm_json = (
        landmarks_5pt if isinstance(landmarks_5pt, str) else json.dumps(landmarks_5pt, separators=(",", ":"))
    )

    cur = conn.execute(
        """
        INSERT INTO face_detections (
            asset_id, model_config_id,
            bbox_x, bbox_y, bbox_w, bbox_h, landmarks_5pt_json,
            det_score, quality_score, cluster_eligible,
            face_pixel_size, yaw_deg, pitch_deg, roll_deg,
            face_crop_rel_path, embedding_f32,
            ear_min, eye_sharpness, smile_score, is_blinking, entity_type
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        RETURNING id
        """,
        (
            asset_id,
            mc_id,
            float(bbox_x),
            float(bbox_y),
            float(bbox_w),
            float(bbox_h),
            lm_json,
            float(det_score),
            float(quality_score),
            1 if cluster_eligible else 0,
            face_pixel_size,
            yaw_deg,
            pitch_deg,
            roll_deg,
            face_crop_rel_path,
            norm_bytes,
            float(ear_min) if ear_min is not None else None,
            float(eye_sharpness) if eye_sharpness is not None else None,
            float(smile_score) if smile_score is not None else None,
            1 if is_blinking else 0,
            valid_entity_type,
        ),
    )
    face_id = int(cur.fetchone()["id"])
    _sync_vec_face_row(conn, face_id)
    conn.execute(
        """
        UPDATE assets
        SET has_faces = 1,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ? AND has_faces = 0
        """,
        (asset_id,),
    )
    return face_id


def update_face_culling_metrics(
    conn: sqlite3.Connection,
    face_id: int,
    *,
    ear_min: float | None = None,
    eye_sharpness: float | None = None,
    smile_score: float | None = None,
    is_blinking: bool = False,
) -> bool:
    """Update T1.1 eye-open/blink, eye sharpness, and smile culling metrics on a face detection."""
    cur = conn.execute(
        """
        UPDATE face_detections
        SET ear_min = ?,
            eye_sharpness = ?,
            smile_score = ?,
            is_blinking = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (
            float(ear_min) if ear_min is not None else None,
            float(eye_sharpness) if eye_sharpness is not None else None,
            float(smile_score) if smile_score is not None else None,
            1 if is_blinking else 0,
            int(face_id),
        ),
    )
    return cur.rowcount > 0


def _row_to_face_out(row: sqlite3.Row) -> FaceDetectionOut:
    fid = int(row["id"])
    keys = set(row.keys())
    ear_min = row["ear_min"] if "ear_min" in keys else None
    eye_sharpness = row["eye_sharpness"] if "eye_sharpness" in keys else None
    smile_score = row["smile_score"] if "smile_score" in keys else None
    is_blinking = bool(row["is_blinking"]) if "is_blinking" in keys else False
    entity_type: EntityType = (
        row["entity_type"]
        if "entity_type" in keys and row["entity_type"] in _VALID_ENTITY_TYPES
        else "person"
    )
    return FaceDetectionOut(
        id=fid,
        asset_id=int(row["asset_id"]),
        bbox_x=float(row["bbox_x"]),
        bbox_y=float(row["bbox_y"]),
        bbox_w=float(row["bbox_w"]),
        bbox_h=float(row["bbox_h"]),
        det_score=float(row["det_score"]),
        quality_score=float(row["quality_score"]),
        cluster_eligible=bool(row["cluster_eligible"]),
        assignment_state=row["assignment_state"],
        person_id=int(row["person_id"]) if row["person_id"] is not None else None,
        person_name=str(row["person_name"]) if row["person_name"] is not None else None,
        suggested_person_id=(
            int(row["suggested_person_id"]) if row["suggested_person_id"] is not None else None
        ),
        suggested_person_name=(
            str(row["suggested_person_name"]) if row["suggested_person_name"] is not None else None
        ),
        suggestion_confidence=(
            float(row["suggestion_confidence"])
            if row["suggestion_confidence"] is not None
            else None
        ),
        cluster_id=int(row["cluster_id"]) if row["cluster_id"] is not None else None,
        crop_url=f"/media/face/{fid}",
        is_exemplar=bool(row["is_exemplar"]),
        ear_min=float(ear_min) if ear_min is not None else None,
        eye_sharpness=float(eye_sharpness) if eye_sharpness is not None else None,
        smile_score=float(smile_score) if smile_score is not None else None,
        is_blinking=is_blinking,
        entity_type=entity_type,
    )


_FACE_SELECT_SQL = """
    SELECT
        fd.id,
        fd.asset_id,
        fd.bbox_x,
        fd.bbox_y,
        fd.bbox_w,
        fd.bbox_h,
        fd.det_score,
        fd.quality_score,
        fd.cluster_eligible,
        fd.assignment_state,
        fd.person_id,
        p.display_name AS person_name,
        fd.suggested_person_id,
        sp.display_name AS suggested_person_name,
        fd.suggestion_confidence,
        fd.cluster_id,
        fd.is_exemplar,
        fd.ear_min,
        fd.eye_sharpness,
        fd.smile_score,
        fd.is_blinking,
        fd.entity_type
    FROM face_detections fd
    LEFT JOIN people p ON p.id = fd.person_id
    LEFT JOIN people sp ON sp.id = fd.suggested_person_id
"""


def get_face_detection(conn: sqlite3.Connection, face_id: int) -> FaceDetectionOut | None:
    row = conn.execute(f"{_FACE_SELECT_SQL} WHERE fd.id = ?", (face_id,)).fetchone()
    return _row_to_face_out(row) if row is not None else None


def list_asset_faces(
    conn: sqlite3.Connection,
    asset_id: int,
    *,
    entity_type: EntityType | None = None,
) -> list[FaceDetectionOut]:
    if entity_type is not None:
        et = _validate_entity_type(entity_type)
        rows = conn.execute(
            f"""
            {_FACE_SELECT_SQL}
            WHERE fd.asset_id = ?
              AND fd.entity_type = ?
            ORDER BY fd.bbox_x ASC, fd.id ASC
            """,
            (asset_id, et),
        ).fetchall()
    else:
        rows = conn.execute(
            f"""
            {_FACE_SELECT_SQL}
            WHERE fd.asset_id = ?
            ORDER BY fd.bbox_x ASC, fd.id ASC
            """,
            (asset_id,),
        ).fetchall()
    return [_row_to_face_out(r) for r in rows]


def _get_person_summary_row(conn: sqlite3.Connection, person_id: int) -> PersonSummaryOut | None:
    row = conn.execute(
        """
        SELECT
            p.id,
            p.display_name,
            p.entity_type,
            p.cover_face_id,
            p.is_favorite,
            p.created_at,
            (
                SELECT COUNT(*) FROM face_detections fd
                WHERE fd.person_id = p.id
                  AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
            ) AS face_count,
            (
                SELECT COUNT(DISTINCT fd.asset_id) FROM face_detections fd
                JOIN assets a ON a.id = fd.asset_id
                WHERE fd.person_id = p.id
                  AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
                  AND a.status = 'active'
            ) AS asset_count,
            (
                SELECT COUNT(*) FROM face_detections fd
                WHERE fd.suggested_person_id = p.id
                  AND fd.assignment_state = 'auto_suggested'
            ) AS suggestion_count
        FROM people p
        WHERE p.id = ?
        """,
        (person_id,),
    ).fetchone()
    if row is None:
        return None
    cover_id = int(row["cover_face_id"]) if row["cover_face_id"] is not None else None
    et: EntityType = (
        row["entity_type"]
        if row["entity_type"] in _VALID_ENTITY_TYPES
        else "person"
    )
    return PersonSummaryOut(
        id=int(row["id"]),
        name=str(row["display_name"]),
        entity_type=et,
        face_count=int(row["face_count"]),
        asset_count=int(row["asset_count"]),
        suggestion_count=int(row["suggestion_count"]),
        cover_face_id=cover_id,
        cover_crop_url=f"/media/face/{cover_id}" if cover_id is not None else None,
        is_favorite=bool(row["is_favorite"]),
        created_at=str(row["created_at"]),
    )


def _get_person_summary_rows(
    conn: sqlite3.Connection,
    person_ids: Sequence[int],
) -> list[PersonSummaryOut]:
    """Fetch PersonSummaryOut rows for multiple person IDs in chunked batched queries."""
    uniq = sorted({int(pid) for pid in person_ids})
    if not uniq:
        return []
    summaries: list[PersonSummaryOut] = []
    for chunk in _chunked(uniq):
        ph = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            WITH face_stats AS (
                SELECT
                    fd.person_id,
                    COUNT(*) AS face_count,
                    COUNT(DISTINCT CASE WHEN a.status = 'active' THEN fd.asset_id END) AS asset_count
                FROM face_detections fd
                JOIN assets a ON a.id = fd.asset_id
                WHERE fd.person_id IN ({ph})
                  AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
                GROUP BY fd.person_id
            ),
            sug_stats AS (
                SELECT
                    suggested_person_id AS person_id,
                    COUNT(*) AS suggestion_count
                FROM face_detections
                WHERE suggested_person_id IN ({ph})
                  AND assignment_state = 'auto_suggested'
                GROUP BY suggested_person_id
            )
            SELECT
                p.id,
                p.display_name,
                p.entity_type,
                p.cover_face_id,
                p.is_favorite,
                p.created_at,
                COALESCE(fs.face_count, 0) AS face_count,
                COALESCE(fs.asset_count, 0) AS asset_count,
                COALESCE(ss.suggestion_count, 0) AS suggestion_count
            FROM people p
            LEFT JOIN face_stats fs ON fs.person_id = p.id
            LEFT JOIN sug_stats ss ON ss.person_id = p.id
            WHERE p.id IN ({ph})
            ORDER BY p.is_favorite DESC, (p.confirmed_face_count + p.auto_face_count) DESC, p.sort_name ASC, p.id ASC
            """,
            [*chunk, *chunk, *chunk],
        ).fetchall()
        for r in rows:
            cover_id = int(r["cover_face_id"]) if r["cover_face_id"] is not None else None
            et: EntityType = (
                r["entity_type"]
                if r["entity_type"] in _VALID_ENTITY_TYPES
                else "person"
            )
            summaries.append(
                PersonSummaryOut(
                    id=int(r["id"]),
                    name=str(r["display_name"]),
                    entity_type=et,
                    face_count=int(r["face_count"]),
                    asset_count=int(r["asset_count"]),
                    suggestion_count=int(r["suggestion_count"]),
                    cover_face_id=cover_id,
                    cover_crop_url=f"/media/face/{cover_id}" if cover_id is not None else None,
                    is_favorite=bool(r["is_favorite"]),
                    created_at=str(r["created_at"]),
                )
            )
    return summaries


def _refresh_person_counts(conn: sqlite3.Connection, person_id: int) -> None:
    row = conn.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN assignment_state = 'user_confirmed' THEN 1 ELSE 0 END), 0) AS conf_cnt,
            COALESCE(SUM(CASE WHEN assignment_state = 'auto_assigned' THEN 1 ELSE 0 END), 0) AS auto_cnt
        FROM face_detections
        WHERE person_id = ?
        """,
        (person_id,),
    ).fetchone()
    conf_cnt = int(row["conf_cnt"]) if row else 0
    auto_cnt = int(row["auto_cnt"]) if row else 0

    person = conn.execute(
        "SELECT cover_face_id FROM people WHERE id = ?",
        (person_id,),
    ).fetchone()
    if person is None:
        return

    cover_face_id = person["cover_face_id"]
    if cover_face_id is not None:
        valid = conn.execute(
            """
            SELECT 1 FROM face_detections
            WHERE id = ? AND person_id = ?
              AND assignment_state IN ('user_confirmed', 'auto_assigned')
            """,
            (cover_face_id, person_id),
        ).fetchone()
        if valid is None:
            cover_face_id = None

    if cover_face_id is None:
        best = conn.execute(
            """
            SELECT id FROM face_detections
            WHERE person_id = ?
              AND assignment_state IN ('user_confirmed', 'auto_assigned')
            ORDER BY is_exemplar DESC, quality_score DESC, id ASC
            LIMIT 1
            """,
            (person_id,),
        ).fetchone()
        cover_face_id = int(best["id"]) if best is not None else None

    conn.execute(
        """
        UPDATE people
        SET confirmed_face_count = ?,
            auto_face_count = ?,
            cover_face_id = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (conf_cnt, auto_cnt, cover_face_id, person_id),
    )


def rebuild_person_prototypes(
    conn: sqlite3.Connection,
    person_id: int,
    *,
    max_exemplars: int = DEFAULT_MAX_EXEMPLARS,
) -> int:
    """Rebuild primary centroid + up to max_exemplars diverse era/pinned prototypes for a person."""
    old_proto_ids = [
        int(r["id"])
        for r in conn.execute(
            "SELECT id FROM person_prototypes WHERE person_id = ?", (person_id,)
        ).fetchall()
    ]
    if old_proto_ids:
        for chunk in _chunked(old_proto_ids):
            ph = ",".join("?" for _ in chunk)
            conn.execute(f"DELETE FROM vec_person_centroids WHERE prototype_id IN ({ph})", chunk)
    conn.execute("DELETE FROM person_prototypes WHERE person_id = ?", (person_id,))

    person_row = conn.execute(
        "SELECT id, merged_into_person_id, is_hidden FROM people WHERE id = ?",
        (person_id,),
    ).fetchone()
    if (
        person_row is None
        or person_row["merged_into_person_id"] is not None
        or bool(person_row["is_hidden"])
    ):
        _refresh_person_counts(conn, person_id)
        return 0

    rows = conn.execute(
        """
        SELECT
            fd.id,
            fd.embedding_f32,
            fd.assignment_state,
            fd.is_exemplar,
            fd.quality_score,
            a.captured_year
        FROM face_detections fd
        JOIN assets a ON a.id = fd.asset_id
        WHERE fd.person_id = ?
          AND fd.assignment_state IN ('user_confirmed', 'auto_assigned')
        ORDER BY fd.is_exemplar DESC, fd.quality_score DESC, fd.id ASC
        """,
        (person_id,),
    ).fetchall()

    _refresh_person_counts(conn, person_id)
    if not rows:
        conn.execute(
            """
            UPDATE people
            SET centroid_updated_at = NULL,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (person_id,),
        )
        return 0

    n_rows = len(rows)
    years: list[int] = [int(r["captured_year"]) for r in rows]
    face_ids: list[int] = [int(r["id"]) for r in rows]
    pinned_indices: list[int] = [idx for idx, r in enumerate(rows) if bool(r["is_exemplar"])]
    confirmed_indices: list[int] = [
        idx for idx, r in enumerate(rows) if r["assignment_state"] == "user_confirmed"
    ]

    # Single contiguous NumPy decode + vectorized L2 normalization across all embeddings
    raw_buf = b"".join(r["embedding_f32"] for r in rows)
    if len(raw_buf) != n_rows * FACE_EMBEDDING_BYTES:
        for r in rows:
            _normalize_embedding_bytes(r["embedding_f32"])
    mat = np.frombuffer(raw_buf, dtype=np.float32).reshape(n_rows, FACE_EMBEDDING_DIM).copy()
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    nonzero = norms[:, 0] > 0.0
    if np.any(nonzero):
        mat[nonzero] /= norms[nonzero]

    if confirmed_indices and len(confirmed_indices) < n_rows:
        mean_vec = mat[confirmed_indices].mean(axis=0, dtype=np.float32)
        centroid_sample_count = len(confirmed_indices)
    else:
        mean_vec = mat.mean(axis=0, dtype=np.float32)
        centroid_sample_count = n_rows
    mean_norm = float(np.linalg.norm(mean_vec))
    if mean_norm > 0.0:
        mean_vec = (mean_vec / np.float32(mean_norm)).astype(np.float32)

    protos_to_insert: list[tuple[str, int | None, int | None, int | None, int, bytes]] = [
        (
            "primary_centroid",
            None,
            min(years),
            max(years),
            centroid_sample_count,
            mean_vec.tobytes(),
        )
    ]
    selected_face_idx: set[int] = set()

    # 1. Include user-pinned exemplars first
    for idx in pinned_indices[:max_exemplars]:
        selected_face_idx.add(idx)
        protos_to_insert.append(
            (
                "user_exemplar",
                face_ids[idx],
                years[idx],
                years[idx],
                1,
                mat[idx].tobytes(),
            )
        )

    # 2. Fill remaining slots with deterministic O(M) incremental farthest-point era sub-prototypes
    remaining_slots = max(0, max_exemplars - len(selected_face_idx))
    if remaining_slots > 0 and n_rows > 1:
        min_dists = 1.0 - (mat @ mean_vec)
        for idx in selected_face_idx:
            np.minimum(min_dists, 1.0 - (mat @ mat[idx]), out=min_dists)
        for idx in selected_face_idx:
            min_dists[idx] = -1.0

        for _ in range(remaining_slots):
            best_idx = int(np.argmax(min_dists))
            if float(min_dists[best_idx]) < _MIN_PROTOTYPE_DIVERSITY_DIST:
                break
            selected_face_idx.add(best_idx)
            protos_to_insert.append(
                (
                    "era_subcentroid",
                    face_ids[best_idx],
                    years[best_idx],
                    years[best_idx],
                    1,
                    mat[best_idx].tobytes(),
                )
            )
            np.minimum(min_dists, 1.0 - (mat @ mat[best_idx]), out=min_dists)
            for idx in selected_face_idx:
                min_dists[idx] = -1.0

    inserted = 0
    for ptype, src_fid, y_start, y_end, sample_cnt, emb_bytes in protos_to_insert:
        cur = conn.execute(
            """
            INSERT INTO person_prototypes (
                person_id, prototype_type, source_face_id,
                era_year_start, era_year_end, sample_count, embedding_f32
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (person_id, ptype, src_fid, y_start, y_end, sample_cnt, emb_bytes),
        )
        proto_id = int(cur.fetchone()["id"])
        conn.execute(
            """
            INSERT INTO vec_person_centroids (prototype_id, embedding, person_id, prototype_type)
            VALUES (?, ?, ?, ?)
            """,
            (proto_id, emb_bytes, person_id, ptype),
        )
        inserted += 1

    conn.execute(
        """
        UPDATE people
        SET centroid_updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (person_id,),
    )
    return inserted


def match_face_to_people(
    conn: sqlite3.Connection,
    face_id: int,
    *,
    auto_max_dist: float = DEFAULT_AUTO_MAX_DIST,
    suggest_max_dist: float = DEFAULT_SUGGEST_MAX_DIST,
    min_margin: float = DEFAULT_MIN_MARGIN,
) -> dict[str, Any]:
    """Match a face detection against multi-prototype person centroids respecting negative constraints."""
    face = conn.execute(
        """
        SELECT id, asset_id, embedding_f32, assignment_state, cluster_eligible,
               person_id, suggested_person_id, entity_type
        FROM face_detections
        WHERE id = ?
        """,
        (face_id,),
    ).fetchone()
    if face is None:
        raise ValueError(f"Face {face_id} not found")

    face_entity_type: EntityType = (
        face["entity_type"]
        if face["entity_type"] in _VALID_ENTITY_TYPES
        else "person"
    )
    state = str(face["assignment_state"])
    if state in ("user_confirmed", "ignored_non_face") or not bool(face["cluster_eligible"]):
        return {
            "face_id": face_id,
            "state": state,
            "person_id": face["person_id"],
            "suggested_person_id": None,
            "changed_asset_ids": [],
        }

    # Check if any prototypes exist for this entity_type before querying
    typed_proto_count = int(
        conn.execute(
            """
            SELECT COUNT(*)
            FROM person_prototypes pp
            JOIN people p ON p.id = pp.person_id
            WHERE p.entity_type = ?
              AND p.merged_into_person_id IS NULL
              AND p.is_hidden = 0
            """,
            (face_entity_type,),
        ).fetchone()[0]
    )
    if typed_proto_count == 0:
        return {
            "face_id": face_id,
            "state": state,
            "person_id": None,
            "suggested_person_id": None,
            "changed_asset_ids": [],
        }

    total_proto_count = int(conn.execute("SELECT COUNT(*) FROM person_prototypes").fetchone()[0])
    if total_proto_count <= 64:
        k_probe = max(total_proto_count, 1)
        rows = conn.execute(
            """
            WITH centroid_hits AS MATERIALIZED (
                SELECT prototype_id, person_id, distance
                FROM vec_person_centroids
                WHERE embedding MATCH ?
                  AND k = ?
                ORDER BY distance ASC
            )
            SELECT
                ch.person_id,
                MIN(ch.distance) AS best_dist
            FROM centroid_hits ch
            JOIN people p ON p.id = ch.person_id
            WHERE p.entity_type = ?
              AND p.merged_into_person_id IS NULL
              AND p.is_hidden = 0
              AND NOT EXISTS (
                  SELECT 1 FROM person_negative_constraints neg
                  WHERE neg.face_id = ? AND neg.rejected_person_id = ch.person_id
              )
            GROUP BY ch.person_id
            ORDER BY best_dist ASC
            LIMIT 2
            """,
            (face["embedding_f32"], k_probe, face_entity_type, face_id),
        ).fetchall()
        ranked_hits: list[tuple[int, float]] = [
            (int(r["person_id"]), float(r["best_dist"])) for r in rows
        ]
    else:
        # Exact cosine scan filtered strictly by entity_type (prevents cross-entity truncation)
        q_vec, _ = _normalize_embedding_bytes(face["embedding_f32"])
        proto_rows = conn.execute(
            """
            SELECT pp.person_id, pp.embedding_f32
            FROM person_prototypes pp
            JOIN people p ON p.id = pp.person_id
            WHERE p.entity_type = ?
              AND p.merged_into_person_id IS NULL
              AND p.is_hidden = 0
              AND NOT EXISTS (
                  SELECT 1 FROM person_negative_constraints neg
                  WHERE neg.face_id = ? AND neg.rejected_person_id = pp.person_id
              )
            """,
            (face_entity_type, face_id),
        ).fetchall()
        best_by_person: dict[int, float] = {}
        for pr in proto_rows:
            p_vec, _ = _normalize_embedding_bytes(pr["embedding_f32"])
            dist = float(max(0.0, 1.0 - float(np.dot(q_vec, p_vec))))
            pid = int(pr["person_id"])
            prev = best_by_person.get(pid)
            if prev is None or dist < prev:
                best_by_person[pid] = dist
        ranked_hits = sorted(best_by_person.items(), key=lambda kv: (kv[1], kv[0]))[:2]

    asset_id = int(face["asset_id"])
    old_person_id = int(face["person_id"]) if face["person_id"] is not None else None
    old_suggested_id = (
        int(face["suggested_person_id"]) if face["suggested_person_id"] is not None else None
    )
    changed_asset_ids: list[int] = []

    if not ranked_hits:
        if state != "unassigned" or old_person_id is not None or old_suggested_id is not None:
            conn.execute(
                """
                UPDATE face_detections
                SET person_id = NULL,
                    assignment_state = 'unassigned',
                    assignment_confidence = NULL,
                    suggested_person_id = NULL,
                    suggestion_confidence = NULL,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (face_id,),
            )
            _sync_vec_face_row(conn, face_id)
        if old_person_id is not None:
            _refresh_person_counts(conn, old_person_id)
            if sync_asset_search_doc(conn, asset_id):
                changed_asset_ids.append(asset_id)
        return {
            "face_id": face_id,
            "state": "unassigned",
            "person_id": None,
            "suggested_person_id": None,
            "changed_asset_ids": changed_asset_ids,
        }

    best_person, best_dist = ranked_hits[0]
    second_dist = ranked_hits[1][1] if len(ranked_hits) > 1 else 2.0
    margin = second_dist - best_dist
    confidence = round(max(0.0, min(1.0, 1.0 - best_dist)), 4)

    if best_dist <= auto_max_dist and margin >= min_margin:
        conn.execute(
            """
            UPDATE face_detections
            SET person_id = ?,
                assignment_state = 'auto_assigned',
                assignment_confidence = ?,
                suggested_person_id = NULL,
                suggestion_confidence = NULL,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (best_person, confidence, face_id),
        )
        _sync_vec_face_row(conn, face_id)
        _refresh_person_counts(conn, best_person)
        if old_person_id is not None and old_person_id != best_person:
            _refresh_person_counts(conn, old_person_id)
        if sync_asset_search_doc(conn, asset_id):
            changed_asset_ids.append(asset_id)
        return {
            "face_id": face_id,
            "state": "auto_assigned",
            "person_id": best_person,
            "suggested_person_id": None,
            "confidence": confidence,
            "margin": round(margin, 4),
            "changed_asset_ids": changed_asset_ids,
        }

    if best_dist <= suggest_max_dist:
        conn.execute(
            """
            UPDATE face_detections
            SET person_id = NULL,
                assignment_state = 'auto_suggested',
                assignment_confidence = NULL,
                suggested_person_id = ?,
                suggestion_confidence = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (best_person, confidence, face_id),
        )
        _sync_vec_face_row(conn, face_id)
        if old_person_id is not None:
            _refresh_person_counts(conn, old_person_id)
            if sync_asset_search_doc(conn, asset_id):
                changed_asset_ids.append(asset_id)
        return {
            "face_id": face_id,
            "state": "auto_suggested",
            "person_id": None,
            "suggested_person_id": best_person,
            "confidence": confidence,
            "margin": round(margin, 4),
            "changed_asset_ids": changed_asset_ids,
        }

    if state != "unassigned" or old_person_id is not None or old_suggested_id is not None:
        conn.execute(
            """
            UPDATE face_detections
            SET person_id = NULL,
                assignment_state = 'unassigned',
                assignment_confidence = NULL,
                suggested_person_id = NULL,
                suggestion_confidence = NULL,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (face_id,),
        )
        _sync_vec_face_row(conn, face_id)
    if old_person_id is not None:
        _refresh_person_counts(conn, old_person_id)
        if sync_asset_search_doc(conn, asset_id):
            changed_asset_ids.append(asset_id)
    return {
        "face_id": face_id,
        "state": "unassigned",
        "person_id": None,
        "suggested_person_id": None,
        "changed_asset_ids": changed_asset_ids,
    }


# ============================================================================
# Audit Snapshot & Grouped Transactional Undo
# ============================================================================


def _snapshot_faces(conn: sqlite3.Connection, face_ids: list[int]) -> list[dict[str, Any]]:
    if not face_ids:
        return []
    uniq = sorted({int(x) for x in face_ids})
    out: list[dict[str, Any]] = []
    for chunk in _chunked(uniq):
        ph = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT id, asset_id, cluster_id, person_id, assignment_state,
                   assignment_confidence, suggested_person_id, suggestion_confidence, is_exemplar,
                   entity_type
            FROM face_detections
            WHERE id IN ({ph})
            ORDER BY id ASC
            """,
            chunk,
        ).fetchall()
        out.extend(dict(r) for r in rows)
    return out


def _snapshot_people(conn: sqlite3.Connection, person_ids: list[int]) -> list[dict[str, Any]]:
    if not person_ids:
        return []
    uniq = sorted({int(x) for x in person_ids})
    out: list[dict[str, Any]] = []
    for chunk in _chunked(uniq):
        ph = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT id, display_name, sort_name, cover_face_id, is_hidden,
                   is_favorite, merged_into_person_id, entity_type
            FROM people
            WHERE id IN ({ph})
            ORDER BY id ASC
            """,
            chunk,
        ).fetchall()
        out.extend(dict(r) for r in rows)
    return out


def _snapshot_clusters(conn: sqlite3.Connection, cluster_ids: list[int]) -> list[dict[str, Any]]:
    if not cluster_ids:
        return []
    uniq = sorted({int(x) for x in cluster_ids})
    out: list[dict[str, Any]] = []
    for chunk in _chunked(uniq):
        ph = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT id, person_id, status, face_count, suggested_person_id, suggestion_confidence,
                   entity_type
            FROM face_clusters
            WHERE id IN ({ph})
            ORDER BY id ASC
            """,
            chunk,
        ).fetchall()
        out.extend(dict(r) for r in rows)
    return out


def _record_audit_snapshot(
    conn: sqlite3.Connection,
    *,
    batch_uuid: str,
    db_action: str,
    action_type: str,
    snapshot: dict[str, Any],
    after_summary: dict[str, Any],
    target_person_id: int | None = None,
    target_cluster_id: int | None = None,
    target_face_id: int | None = None,
) -> int:
    full_snapshot = {"action_type": action_type, **snapshot}
    snap_json = json.dumps(full_snapshot, separators=(",", ":"))
    after_json = json.dumps(after_summary, separators=(",", ":"))
    cur = conn.execute(
        """
        INSERT INTO face_audit_log (
            batch_uuid, action, actor,
            target_person_id, target_cluster_id, target_face_id,
            before_state_json, after_state_json, snapshot_json
        )
        VALUES (?, ?, 'user', ?, ?, ?, ?, ?, ?)
        RETURNING id
        """,
        (
            batch_uuid,
            db_action,
            target_person_id,
            target_cluster_id,
            target_face_id,
            snap_json,
            after_json,
            snap_json,
        ),
    )
    return int(cur.fetchone()["id"])


def _sync_assets_search_docs(conn: sqlite3.Connection, asset_ids: set[int]) -> list[int]:
    if not asset_ids:
        return []
    return sync_people_names_for_assets(conn, asset_ids)


def _sync_or_defer_assets_search_docs(
    conn: sqlite3.Connection,
    asset_ids: set[int],
    sync_search_threshold: int | None,
) -> tuple[list[int], list[int]]:
    """Sync search docs inline when below threshold, else return sorted IDs for background chunking."""
    if not asset_ids:
        return [], []
    if sync_search_threshold is not None and len(asset_ids) > sync_search_threshold:
        return [], sorted(asset_ids)
    return _sync_assets_search_docs(conn, asset_ids), []


def _create_person_row(
    conn: sqlite3.Connection,
    name: str,
    *,
    entity_type: EntityType = "person",
) -> int:
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("Person name must not be empty")
    valid_et = _validate_entity_type(entity_type)
    cur = conn.execute(
        """
        INSERT INTO people (display_name, sort_name, entity_type)
        VALUES (?, ?, ?)
        RETURNING id
        """,
        (cleaned, cleaned.lower(), valid_et),
    )
    return int(cur.fetchone()["id"])


def create_person(
    conn: sqlite3.Connection,
    name: str,
    *,
    entity_type: EntityType = "person",
) -> PersonSummaryOut:
    pid = _create_person_row(conn, name, entity_type=entity_type)
    summary = _get_person_summary_row(conn, pid)
    assert summary is not None
    return summary


# ============================================================================
# Overview & Detail Queries
# ============================================================================


def list_people_overview(
    conn: sqlite3.Connection,
    *,
    entity_type: EntityType | None = None,
    clusters_limit: int | None = None,
    clusters_offset: int = 0,
) -> PeopleOverviewResponse:
    """Return active named people/pets, unreviewed clusters, latest undo batch, and aggregate stats."""
    et_filter = _validate_entity_type(entity_type) if entity_type is not None else None
    safe_offset = max(0, int(clusters_offset))
    safe_limit = max(0, int(clusters_limit)) if clusters_limit is not None else None

    people_filter_sql = "AND p.entity_type = ?" if et_filter is not None else ""
    people_params: tuple[Any, ...] = (et_filter,) if et_filter is not None else ()
    person_rows = conn.execute(
        f"""
        WITH face_stats AS (
            SELECT
                fd.person_id,
                COUNT(*) AS face_count,
                COUNT(DISTINCT CASE WHEN a.status = 'active' THEN fd.asset_id END) AS asset_count
            FROM face_detections fd
            JOIN assets a ON a.id = fd.asset_id
            WHERE fd.person_id IS NOT NULL
              AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
            GROUP BY fd.person_id
        ),
        sug_stats AS (
            SELECT
                suggested_person_id AS person_id,
                COUNT(*) AS suggestion_count
            FROM face_detections
            WHERE suggested_person_id IS NOT NULL
              AND assignment_state = 'auto_suggested'
            GROUP BY suggested_person_id
        )
        SELECT
            p.id,
            p.display_name,
            p.entity_type,
            p.cover_face_id,
            p.is_favorite,
            p.created_at,
            COALESCE(fs.face_count, 0) AS face_count,
            COALESCE(fs.asset_count, 0) AS asset_count,
            COALESCE(ss.suggestion_count, 0) AS suggestion_count
        FROM people p
        LEFT JOIN face_stats fs ON fs.person_id = p.id
        LEFT JOIN sug_stats ss ON ss.person_id = p.id
        WHERE p.is_hidden = 0
          AND p.merged_into_person_id IS NULL
          {people_filter_sql}
        ORDER BY p.is_favorite DESC, (p.confirmed_face_count + p.auto_face_count) DESC, p.sort_name ASC, p.id ASC
        """,
        people_params,
    ).fetchall()
    people: list[PersonSummaryOut] = []
    for r in person_rows:
        cover_id = int(r["cover_face_id"]) if r["cover_face_id"] is not None else None
        et: EntityType = (
            r["entity_type"]
            if r["entity_type"] in _VALID_ENTITY_TYPES
            else "person"
        )
        people.append(
            PersonSummaryOut(
                id=int(r["id"]),
                name=str(r["display_name"]),
                entity_type=et,
                face_count=int(r["face_count"]),
                asset_count=int(r["asset_count"]),
                suggestion_count=int(r["suggestion_count"]),
                cover_face_id=cover_id,
                cover_crop_url=f"/media/face/{cover_id}" if cover_id is not None else None,
                is_favorite=bool(r["is_favorite"]),
                created_at=str(r["created_at"]),
            )
        )

    cluster_filter_sql = "AND fc.entity_type = ?" if et_filter is not None else ""
    cluster_params: tuple[Any, ...] = (et_filter,) if et_filter is not None else ()

    cluster_rows = conn.execute(
        f"""
        SELECT
            fc.id,
            fc.entity_type,
            fc.face_count,
            fc.representative_face_id,
            fc.suggested_person_id,
            sp.display_name AS suggested_person_name,
            fc.suggestion_confidence
        FROM face_clusters fc
        LEFT JOIN people sp ON sp.id = fc.suggested_person_id
        WHERE fc.status = 'unreviewed'
          AND fc.person_id IS NULL
          {cluster_filter_sql}
        ORDER BY fc.face_count DESC, fc.id ASC
        """,
        cluster_params,
    ).fetchall()

    # Single batched window-function query replaces 2*N per-cluster queries
    samples_by_cluster: dict[int, list[FaceDetectionOut]] = {}
    live_count_by_cluster: dict[int, int] = {}
    if cluster_rows:
        batched_rows = conn.execute(
            f"""
            WITH active_cluster_faces AS (
                SELECT
                    fd.id,
                    fd.asset_id,
                    fd.bbox_x,
                    fd.bbox_y,
                    fd.bbox_w,
                    fd.bbox_h,
                    fd.det_score,
                    fd.quality_score,
                    fd.cluster_eligible,
                    fd.assignment_state,
                    fd.person_id,
                    fd.suggested_person_id,
                    fd.suggestion_confidence,
                    fd.cluster_id,
                    fd.is_exemplar,
                    fd.ear_min,
                    fd.eye_sharpness,
                    fd.smile_score,
                    fd.is_blinking,
                    fd.entity_type,
                    ROW_NUMBER() OVER (
                        PARTITION BY fd.cluster_id
                        ORDER BY fd.quality_score DESC, fd.id ASC
                    ) AS rn,
                    COUNT(*) OVER (PARTITION BY fd.cluster_id) AS live_count
                FROM face_detections fd
                JOIN face_clusters fc ON fc.id = fd.cluster_id
                WHERE fc.status = 'unreviewed'
                  AND fc.person_id IS NULL
                  {cluster_filter_sql}
                  AND fd.assignment_state NOT IN ('ignored_non_face', 'user_confirmed', 'auto_assigned')
            )
            SELECT
                acf.id,
                acf.asset_id,
                acf.bbox_x,
                acf.bbox_y,
                acf.bbox_w,
                acf.bbox_h,
                acf.det_score,
                acf.quality_score,
                acf.cluster_eligible,
                acf.assignment_state,
                acf.person_id,
                p.display_name AS person_name,
                acf.suggested_person_id,
                sp.display_name AS suggested_person_name,
                acf.suggestion_confidence,
                acf.cluster_id,
                acf.is_exemplar,
                acf.ear_min,
                acf.eye_sharpness,
                acf.smile_score,
                acf.is_blinking,
                acf.entity_type,
                acf.live_count
            FROM active_cluster_faces acf
            LEFT JOIN people p ON p.id = acf.person_id
            LEFT JOIN people sp ON sp.id = acf.suggested_person_id
            WHERE acf.rn <= 6
            ORDER BY acf.cluster_id ASC, acf.rn ASC
            """,
            cluster_params,
        ).fetchall()
        for sr in batched_rows:
            cid = int(sr["cluster_id"])
            live_count_by_cluster[cid] = int(sr["live_count"])
            samples_by_cluster.setdefault(cid, []).append(_row_to_face_out(sr))

    all_live_clusters: list[FaceClusterOut] = []
    for cr in cluster_rows:
        cid = int(cr["id"])
        live_count = live_count_by_cluster.get(cid, 0)
        if live_count == 0:
            continue
        cluster_et: EntityType = (
            cr["entity_type"]
            if cr["entity_type"] in _VALID_ENTITY_TYPES
            else "person"
        )
        all_live_clusters.append(
            FaceClusterOut(
                id=cid,
                entity_type=cluster_et,
                face_count=live_count,
                representative_face_id=(
                    int(cr["representative_face_id"])
                    if cr["representative_face_id"] is not None
                    else None
                ),
                sample_faces=samples_by_cluster.get(cid, []),
                suggested_person_id=(
                    int(cr["suggested_person_id"])
                    if cr["suggested_person_id"] is not None
                    else None
                ),
                suggested_person_name=(
                    str(cr["suggested_person_name"])
                    if cr["suggested_person_name"] is not None
                    else None
                ),
                suggestion_confidence=(
                    float(cr["suggestion_confidence"])
                    if cr["suggestion_confidence"] is not None
                    else None
                ),
            )
        )

    total_unnamed_clusters = len(all_live_clusters)
    if safe_limit is not None:
        clusters = all_live_clusters[safe_offset : safe_offset + safe_limit]
    elif safe_offset > 0:
        clusters = all_live_clusters[safe_offset:]
    else:
        clusters = all_live_clusters

    undo_row = conn.execute(
        """
        SELECT batch_uuid FROM face_audit_log
        WHERE undone_at IS NULL AND action != 'undo'
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    latest_undo = str(undo_row["batch_uuid"]) if undo_row is not None else None

    if et_filter is not None:
        counts = conn.execute(
            """
            SELECT
                COUNT(*) AS total_faces,
                COALESCE(SUM(CASE WHEN assignment_state IN ('auto_assigned', 'user_confirmed') THEN 1 ELSE 0 END), 0) AS assigned_faces,
                COALESCE(SUM(CASE WHEN assignment_state = 'auto_suggested' THEN 1 ELSE 0 END), 0) AS suggested_faces
            FROM face_detections
            WHERE assignment_state != 'ignored_non_face'
              AND entity_type = ?
            """,
            (et_filter,),
        ).fetchone()
    else:
        counts = conn.execute(
            """
            SELECT
                COUNT(*) AS total_faces,
                COALESCE(SUM(CASE WHEN assignment_state IN ('auto_assigned', 'user_confirmed') THEN 1 ELSE 0 END), 0) AS assigned_faces,
                COALESCE(SUM(CASE WHEN assignment_state = 'auto_suggested' THEN 1 ELSE 0 END), 0) AS suggested_faces
            FROM face_detections
            WHERE assignment_state != 'ignored_non_face'
            """
        ).fetchone()

    ignored_cluster_count = int(
        conn.execute(
            f"""
            SELECT COUNT(*)
            FROM face_clusters fc
            WHERE fc.status = 'ignored'
              AND fc.person_id IS NULL
              {cluster_filter_sql}
              AND EXISTS (
                  SELECT 1 FROM face_detections fd
                  WHERE fd.cluster_id = fc.id
                    AND fd.assignment_state = 'ignored_non_face'
              )
            """,
            cluster_params,
        ).fetchone()[0]
    )

    stats = PeopleStatsOut(
        total_faces=int(counts["total_faces"]),
        assigned_faces=int(counts["assigned_faces"]),
        suggested_faces=int(counts["suggested_faces"]),
        unnamed_clusters=total_unnamed_clusters,
        named_people=len(people),
        ignored_clusters=ignored_cluster_count,
    )

    return PeopleOverviewResponse(
        people=people,
        clusters=clusters,
        ignored_cluster_count=ignored_cluster_count,
        latest_undo_batch_uuid=latest_undo,
        stats=stats,
    )


def list_ignored_clusters(
    conn: sqlite3.Connection,
    *,
    entity_type: EntityType | None = None,
    limit: int = 24,
    offset: int = 0,
) -> IgnoredClustersResponse:
    """Return paginated hidden (ignored) face clusters with sample portraits in one batched query."""
    et_filter = _validate_entity_type(entity_type) if entity_type is not None else None
    safe_limit = max(1, min(int(limit), 500))
    safe_offset = max(0, int(offset))

    cluster_filter_sql = "AND fc.entity_type = ?" if et_filter is not None else ""
    cluster_params: tuple[Any, ...] = (et_filter,) if et_filter is not None else ()

    cluster_rows = conn.execute(
        f"""
        SELECT
            fc.id,
            fc.entity_type,
            fc.representative_face_id,
            fc.suggested_person_id,
            sp.display_name AS suggested_person_name,
            fc.suggestion_confidence,
            COUNT(fd.id) AS live_count
        FROM face_clusters fc
        JOIN face_detections fd
          ON fd.cluster_id = fc.id
         AND fd.assignment_state = 'ignored_non_face'
        LEFT JOIN people sp ON sp.id = fc.suggested_person_id
        WHERE fc.status = 'ignored'
          AND fc.person_id IS NULL
          {cluster_filter_sql}
        GROUP BY fc.id
        ORDER BY live_count DESC, fc.id ASC
        """,
        cluster_params,
    ).fetchall()

    total_count = len(cluster_rows)
    page_rows = cluster_rows[safe_offset : safe_offset + safe_limit]

    samples_by_cluster: dict[int, list[FaceDetectionOut]] = {}
    if page_rows:
        page_cids = [int(r["id"]) for r in page_rows]
        ph = ",".join("?" for _ in page_cids)
        batched_rows = conn.execute(
            f"""
            WITH ignored_cluster_faces AS (
                SELECT
                    fd.id,
                    fd.asset_id,
                    fd.bbox_x,
                    fd.bbox_y,
                    fd.bbox_w,
                    fd.bbox_h,
                    fd.det_score,
                    fd.quality_score,
                    fd.cluster_eligible,
                    fd.assignment_state,
                    fd.person_id,
                    fd.suggested_person_id,
                    fd.suggestion_confidence,
                    fd.cluster_id,
                    fd.is_exemplar,
                    fd.ear_min,
                    fd.eye_sharpness,
                    fd.smile_score,
                    fd.is_blinking,
                    fd.entity_type,
                    ROW_NUMBER() OVER (
                        PARTITION BY fd.cluster_id
                        ORDER BY fd.quality_score DESC, fd.id ASC
                    ) AS rn
                FROM face_detections fd
                WHERE fd.cluster_id IN ({ph})
                  AND fd.assignment_state = 'ignored_non_face'
            )
            SELECT
                icf.id,
                icf.asset_id,
                icf.bbox_x,
                icf.bbox_y,
                icf.bbox_w,
                icf.bbox_h,
                icf.det_score,
                icf.quality_score,
                icf.cluster_eligible,
                icf.assignment_state,
                icf.person_id,
                p.display_name AS person_name,
                icf.suggested_person_id,
                sp.display_name AS suggested_person_name,
                icf.suggestion_confidence,
                icf.cluster_id,
                icf.is_exemplar,
                icf.ear_min,
                icf.eye_sharpness,
                icf.smile_score,
                icf.is_blinking,
                icf.entity_type
            FROM ignored_cluster_faces icf
            LEFT JOIN people p ON p.id = icf.person_id
            LEFT JOIN people sp ON sp.id = icf.suggested_person_id
            WHERE icf.rn <= 6
            ORDER BY icf.cluster_id ASC, icf.rn ASC
            """,
            page_cids,
        ).fetchall()
        for sr in batched_rows:
            cid = int(sr["cluster_id"])
            samples_by_cluster.setdefault(cid, []).append(_row_to_face_out(sr))

    clusters: list[FaceClusterOut] = []
    for cr in page_rows:
        cid = int(cr["id"])
        cluster_et: EntityType = (
            cr["entity_type"]
            if cr["entity_type"] in _VALID_ENTITY_TYPES
            else "person"
        )
        clusters.append(
            FaceClusterOut(
                id=cid,
                entity_type=cluster_et,
                face_count=int(cr["live_count"]),
                representative_face_id=(
                    int(cr["representative_face_id"])
                    if cr["representative_face_id"] is not None
                    else None
                ),
                sample_faces=samples_by_cluster.get(cid, []),
                suggested_person_id=(
                    int(cr["suggested_person_id"])
                    if cr["suggested_person_id"] is not None
                    else None
                ),
                suggested_person_name=(
                    str(cr["suggested_person_name"])
                    if cr["suggested_person_name"] is not None
                    else None
                ),
                suggestion_confidence=(
                    float(cr["suggestion_confidence"])
                    if cr["suggestion_confidence"] is not None
                    else None
                ),
            )
        )

    return IgnoredClustersResponse(
        clusters=clusters,
        total_count=total_count,
        limit=safe_limit,
        offset=safe_offset,
    )


def list_all_suggestions(
    conn: sqlite3.Connection,
    *,
    entity_type: EntityType | None = None,
    person_id: int | None = None,
    sort: str = "confidence_desc",
    limit: int = 60,
    offset: int = 0,
) -> AllSuggestionsResponse:
    """Return paginated pending auto_suggested faces across all active people/pets."""
    et_filter = _validate_entity_type(entity_type) if entity_type is not None else None
    safe_limit = max(1, min(int(limit), 200))
    safe_offset = max(0, int(offset))

    et_sql = "AND sp.entity_type = ?" if et_filter is not None else ""
    et_params: list[Any] = [et_filter] if et_filter is not None else []

    people_rows = conn.execute(
        f"""
        SELECT
            sp.id AS person_id,
            sp.display_name,
            sp.entity_type,
            sp.cover_face_id,
            COUNT(*) AS suggestion_count
        FROM face_detections fd
        JOIN people sp ON sp.id = fd.suggested_person_id
        WHERE fd.assignment_state = 'auto_suggested'
          AND fd.suggested_person_id IS NOT NULL
          AND sp.is_hidden = 0
          AND sp.merged_into_person_id IS NULL
          {et_sql}
        GROUP BY sp.id, sp.display_name, sp.entity_type, sp.cover_face_id
        ORDER BY suggestion_count DESC, sp.sort_name ASC, sp.id ASC
        """,
        et_params,
    ).fetchall()

    people_summaries: list[SuggestionPersonSummaryOut] = []
    global_total_count = 0
    for pr in people_rows:
        cnt = int(pr["suggestion_count"])
        global_total_count += cnt
        cover_id = int(pr["cover_face_id"]) if pr["cover_face_id"] is not None else None
        pet_et: EntityType = (
            pr["entity_type"]
            if pr["entity_type"] in _VALID_ENTITY_TYPES
            else "person"
        )
        people_summaries.append(
            SuggestionPersonSummaryOut(
                person_id=int(pr["person_id"]),
                name=str(pr["display_name"]),
                entity_type=pet_et,
                cover_face_id=cover_id,
                cover_crop_url=f"/media/face/{cover_id}" if cover_id is not None else None,
                suggestion_count=cnt,
            )
        )

    where_clauses = [
        "fd.assignment_state = 'auto_suggested'",
        "fd.suggested_person_id IS NOT NULL",
        "sp.is_hidden = 0",
        "sp.merged_into_person_id IS NULL",
    ]
    query_params: list[Any] = []
    if et_filter is not None:
        where_clauses.append("sp.entity_type = ?")
        query_params.append(et_filter)
    if person_id is not None:
        where_clauses.append("fd.suggested_person_id = ?")
        query_params.append(int(person_id))

    where_sql = " AND ".join(where_clauses)
    total_count = int(
        conn.execute(
            f"""
            SELECT COUNT(*)
            FROM face_detections fd
            JOIN people sp ON sp.id = fd.suggested_person_id
            WHERE {where_sql}
            """,
            query_params,
        ).fetchone()[0]
    )

    if sort == "confidence_asc":
        order_sql = "COALESCE(fd.suggestion_confidence, 0.0) ASC, fd.id DESC"
        sug_rows = conn.execute(
            f"""
            {_FACE_SELECT_SQL}
            WHERE {where_sql}
            ORDER BY {order_sql}
            LIMIT ? OFFSET ?
            """,
            [*query_params, safe_limit, safe_offset],
        ).fetchall()
    elif sort == "person":
        sug_rows = conn.execute(
            f"""
            WITH person_sug_counts AS (
                SELECT
                    fd2.suggested_person_id AS pid,
                    COUNT(*) AS sug_cnt
                FROM face_detections fd2
                WHERE fd2.assignment_state = 'auto_suggested'
                  AND fd2.suggested_person_id IS NOT NULL
                GROUP BY fd2.suggested_person_id
            )
            SELECT
                fd.id,
                fd.asset_id,
                fd.bbox_x,
                fd.bbox_y,
                fd.bbox_w,
                fd.bbox_h,
                fd.det_score,
                fd.quality_score,
                fd.cluster_eligible,
                fd.assignment_state,
                fd.person_id,
                p.display_name AS person_name,
                fd.suggested_person_id,
                sp.display_name AS suggested_person_name,
                fd.suggestion_confidence,
                fd.cluster_id,
                fd.is_exemplar,
                fd.ear_min,
                fd.eye_sharpness,
                fd.smile_score,
                fd.is_blinking,
                fd.entity_type
            FROM face_detections fd
            LEFT JOIN people p ON p.id = fd.person_id
            JOIN people sp ON sp.id = fd.suggested_person_id
            LEFT JOIN person_sug_counts psc ON psc.pid = fd.suggested_person_id
            WHERE {where_sql}
            ORDER BY COALESCE(psc.sug_cnt, 0) DESC, sp.sort_name ASC, COALESCE(fd.suggestion_confidence, 0.0) DESC, fd.id DESC
            LIMIT ? OFFSET ?
            """,
            [*query_params, safe_limit, safe_offset],
        ).fetchall()
    else:
        order_sql = "COALESCE(fd.suggestion_confidence, 0.0) DESC, fd.id DESC"
        sug_rows = conn.execute(
            f"""
            {_FACE_SELECT_SQL}
            WHERE {where_sql}
            ORDER BY {order_sql}
            LIMIT ? OFFSET ?
            """,
            [*query_params, safe_limit, safe_offset],
        ).fetchall()

    return AllSuggestionsResponse(
        suggestions=[_row_to_face_out(r) for r in sug_rows],
        people=people_summaries,
        total_count=total_count,
        global_total_count=global_total_count,
        limit=safe_limit,
        offset=safe_offset,
    )


def get_person_detail(conn: sqlite3.Connection, person_id: int) -> PersonDetailOut | None:
    summary = _get_person_summary_row(conn, person_id)
    if summary is None:
        return None

    proto_rows = conn.execute(
        """
        SELECT id, person_id, prototype_type, source_face_id,
               era_year_start, era_year_end, sample_count, updated_at
        FROM person_prototypes
        WHERE person_id = ?
        ORDER BY CASE prototype_type
            WHEN 'primary_centroid' THEN 0
            WHEN 'user_exemplar' THEN 1
            ELSE 2
        END ASC, id ASC
        """,
        (person_id,),
    ).fetchall()
    prototypes = [
        PersonPrototypeOut(
            id=int(r["id"]),
            person_id=int(r["person_id"]),
            prototype_type=r["prototype_type"],
            source_face_id=int(r["source_face_id"]) if r["source_face_id"] is not None else None,
            era_year_start=int(r["era_year_start"]) if r["era_year_start"] is not None else None,
            era_year_end=int(r["era_year_end"]) if r["era_year_end"] is not None else None,
            sample_count=int(r["sample_count"]),
            crop_url=(
                f"/media/face/{int(r['source_face_id'])}"
                if r["source_face_id"] is not None
                else None
            ),
            updated_at=str(r["updated_at"]),
        )
        for r in proto_rows
    ]

    sug_rows = conn.execute(
        f"""
        {_FACE_SELECT_SQL}
        WHERE fd.suggested_person_id = ?
          AND fd.assignment_state = 'auto_suggested'
        ORDER BY fd.suggestion_confidence DESC, fd.id DESC
        LIMIT 500
        """,
        (person_id,),
    ).fetchall()

    recent_rows = conn.execute(
        f"""
        {_FACE_SELECT_SQL}
        JOIN assets a ON a.id = fd.asset_id
        WHERE fd.person_id = ?
          AND fd.assignment_state IN ('user_confirmed', 'auto_assigned')
        ORDER BY fd.is_exemplar DESC, a.captured_at_utc DESC, fd.id DESC
        LIMIT 200
        """,
        (person_id,),
    ).fetchall()

    return PersonDetailOut(
        **summary.model_dump(),
        prototypes=prototypes,
        suggestions=[_row_to_face_out(r) for r in sug_rows],
        recent_faces=[_row_to_face_out(r) for r in recent_rows],
    )


def get_person_assets(
    conn: sqlite3.Connection,
    person_id: int,
    *,
    cursor: str | None = None,
    limit: int = 120,
) -> AssetListResponse:
    """Return keyset-paginated active assets featuring the given person."""
    clamped_limit = max(1, min(int(limit), 500))
    total_count = int(
        conn.execute(
            """
            SELECT COUNT(*)
            FROM assets a
            WHERE a.status = 'active'
              AND a.primary_asset_id IS NULL
              AND EXISTS (
                  SELECT 1 FROM face_detections fd
                  WHERE fd.asset_id = a.id
                    AND fd.person_id = ?
                    AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
              )
            """,
            (person_id,),
        ).fetchone()[0]
    )

    where = [
        "a.status = 'active'",
        "a.primary_asset_id IS NULL",
        """EXISTS (
            SELECT 1 FROM face_detections fd
            WHERE fd.asset_id = a.id
              AND fd.person_id = ?
              AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
        )""",
    ]
    params: list[Any] = [person_id]
    if cursor:
        cursor_ts, cursor_id = decode_cursor(cursor)
        where.append("(a.captured_at_utc, a.id) < (?, ?)")
        params.extend([cursor_ts, cursor_id])

    rows = conn.execute(
        f"""
        SELECT
            a.id, a.library_id, a.rel_path, a.filename, a.media_type,
            a.width, a.height, a.aspect_ratio, a.captured_at_utc, a.captured_tz_offset_min,
            a.rating, a.flag, a.duration_ms, a.burst_group_id,
            COALESCE(bg.frame_count, 1) AS burst_count,
            a.sharpness_score, a.file_size,
            l.city_name, l.admin1_name, l.country_name, l.display_path,
            v.scene_summary, v.dominant_colors_json,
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
        WHERE {' AND '.join(where)}
        ORDER BY a.captured_at_utc DESC, a.id DESC
        LIMIT ?
        """,
        [*params, clamped_limit + 1],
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


# ============================================================================
# Human-in-the-Loop (HITL) Mutations — All Audited & Reversible
# ============================================================================


_ACTIONABLE_CLUSTER_STATES = frozenset({"unassigned", "auto_suggested", "user_rejected"})


def _resolve_cluster_target(
    conn: sqlite3.Connection,
    cluster_id: int,
    *,
    sample_face_ids: Sequence[int] | None,
    for_ignore: bool = False,
) -> tuple[int | None, EntityType, list[sqlite3.Row]]:
    """Resolve a cluster_id to a live unreviewed cluster or fallback unassigned faces.

    If background re-clustering renumbered or retired `cluster_id`, uses `sample_face_ids`
    to find the current unreviewed cluster holding the plurality of those still-actionable
    faces (or operates directly on those faces if they are currently unclustered).
    """
    uniq_sample_ids = list(
        dict.fromkeys(int(fid) for fid in (sample_face_ids or ()) if int(fid) > 0)
    )

    cluster = conn.execute(
        "SELECT id, entity_type, status FROM face_clusters WHERE id = ?",
        (cluster_id,),
    ).fetchone()

    def _load_cluster_faces(cid: int, *, include_ignored: bool = False) -> list[sqlite3.Row]:
        if for_ignore:
            return conn.execute(
                """
                SELECT id, asset_id, person_id, entity_type
                FROM face_detections
                WHERE cluster_id = ?
                  AND assignment_state NOT IN ('user_confirmed', 'auto_assigned', 'ignored_non_face')
                """,
                (cid,),
            ).fetchall()
        if include_ignored:
            return conn.execute(
                """
                SELECT id, asset_id, person_id, entity_type
                FROM face_detections
                WHERE cluster_id = ?
                  AND assignment_state NOT IN ('user_confirmed', 'auto_assigned')
                """,
                (cid,),
            ).fetchall()
        return conn.execute(
            """
            SELECT id, asset_id, person_id, entity_type
            FROM face_detections
            WHERE cluster_id = ?
              AND assignment_state != 'ignored_non_face'
            """,
            (cid,),
        ).fetchall()

    if cluster is not None:
        status = str(cluster["status"])
        cluster_et: EntityType = (
            cluster["entity_type"]
            if cluster["entity_type"] in _VALID_ENTITY_TYPES
            else "person"
        )
        if status == "unreviewed":
            face_rows = _load_cluster_faces(cluster_id)
            if face_rows or not uniq_sample_ids:
                return cluster_id, cluster_et, face_rows
            # Cluster row still exists momentarily during re-clustering, but faces already moved
        elif status == "ignored" and not for_ignore:
            # Allow naming / assigning directly from a hidden (ignored) face group
            face_rows = _load_cluster_faces(cluster_id, include_ignored=True)
            if face_rows or not uniq_sample_ids:
                return cluster_id, cluster_et, face_rows
        elif not uniq_sample_ids:
            if status == "named":
                raise ClusterConflictError(
                    "This face group was already named. The list has been refreshed."
                )
            if status == "ignored":
                raise ClusterConflictError(
                    "This face group was already hidden. The list has been refreshed."
                )
            face_rows = _load_cluster_faces(cluster_id)
            return cluster_id, cluster_et, face_rows

    if not uniq_sample_ids:
        raise ClusterNotFoundError(
            "This face group is no longer available because face groups were refreshed."
        )

    sample_rows: list[sqlite3.Row] = []
    for chunk in _chunked(uniq_sample_ids):
        ph = ",".join("?" for _ in chunk)
        sample_rows.extend(
            conn.execute(
                f"""
                SELECT id, asset_id, person_id, cluster_id, assignment_state, entity_type
                FROM face_detections
                WHERE id IN ({ph})
                """,
                chunk,
            ).fetchall()
        )

    if not sample_rows:
        raise ClusterNotFoundError(
            "This face group is no longer available because face groups were refreshed."
        )

    actionable_rows = [
        r for r in sample_rows if str(r["assignment_state"]) in _ACTIONABLE_CLUSTER_STATES
    ]
    if not actionable_rows:
        ignored_rows = [
            r for r in sample_rows if str(r["assignment_state"]) == "ignored_non_face"
        ]
        if not for_ignore and ignored_rows:
            ignored_counts: dict[int, int] = {}
            for r in ignored_rows:
                if r["cluster_id"] is not None:
                    cid = int(r["cluster_id"])
                    ignored_counts[cid] = ignored_counts.get(cid, 0) + 1
            if ignored_counts:
                cand_cids = sorted(ignored_counts.keys())
                ph = ",".join("?" for _ in cand_cids)
                live_ignored = conn.execute(
                    f"""
                    SELECT id, entity_type, face_count
                    FROM face_clusters
                    WHERE id IN ({ph})
                      AND status = 'ignored'
                      AND person_id IS NULL
                    """,
                    cand_cids,
                ).fetchall()
                if live_ignored:
                    best_ignored = max(
                        live_ignored,
                        key=lambda cr: (
                            ignored_counts.get(int(cr["id"]), 0),
                            int(cr["face_count"]),
                            -int(cr["id"]),
                        ),
                    )
                    resolved_cid = int(best_ignored["id"])
                    resolved_et: EntityType = (
                        best_ignored["entity_type"]
                        if best_ignored["entity_type"] in _VALID_ENTITY_TYPES
                        else "person"
                    )
                    resolved_faces = _load_cluster_faces(resolved_cid, include_ignored=True)
                    if resolved_faces:
                        return resolved_cid, resolved_et, resolved_faces
            pet_votes = sum(1 for r in ignored_rows if r["entity_type"] == "pet")
            direct_et: EntityType = "pet" if pet_votes > len(ignored_rows) / 2 else "person"
            return None, direct_et, ignored_rows

        states = {str(r["assignment_state"]) for r in sample_rows}
        if states & {"user_confirmed", "auto_assigned"}:
            raise ClusterConflictError(
                "This face group was already named or matched while face indexing was running."
            )
        if "ignored_non_face" in states:
            raise ClusterConflictError(
                "This face group was already hidden while face indexing was running."
            )
        raise ClusterNotFoundError(
            "This face group is no longer available because face groups were refreshed."
        )

    # Find the live unreviewed cluster holding the plurality of actionable sample faces
    counts_by_cid: dict[int, int] = {}
    for r in actionable_rows:
        if r["cluster_id"] is not None:
            cid = int(r["cluster_id"])
            counts_by_cid[cid] = counts_by_cid.get(cid, 0) + 1

    if counts_by_cid:
        cand_cids = sorted(counts_by_cid.keys())
        ph = ",".join("?" for _ in cand_cids)
        live_clusters = conn.execute(
            f"""
            SELECT id, entity_type, face_count
            FROM face_clusters
            WHERE id IN ({ph})
              AND status = 'unreviewed'
              AND person_id IS NULL
            """,
            cand_cids,
        ).fetchall()
        if live_clusters:
            best_cluster = max(
                live_clusters,
                key=lambda cr: (
                    counts_by_cid.get(int(cr["id"]), 0),
                    int(cr["face_count"]),
                    -int(cr["id"]),
                ),
            )
            resolved_cid = int(best_cluster["id"])
            resolved_et: EntityType = (
                best_cluster["entity_type"]
                if best_cluster["entity_type"] in _VALID_ENTITY_TYPES
                else "person"
            )
            resolved_faces = _load_cluster_faces(resolved_cid)
            if resolved_faces:
                return resolved_cid, resolved_et, resolved_faces

    # Actionable sample faces exist without a live unreviewed cluster: act directly on them
    pet_votes = sum(1 for r in actionable_rows if r["entity_type"] == "pet")
    direct_et: EntityType = "pet" if pet_votes > len(actionable_rows) / 2 else "person"
    return None, direct_et, actionable_rows


def name_cluster(
    conn: sqlite3.Connection,
    cluster_id: int,
    *,
    name: str | None = None,
    person_id: int | None = None,
    entity_type: EntityType | None = None,
    sample_face_ids: Sequence[int] | None = None,
    sync_search_threshold: int | None = None,
) -> dict[str, Any]:
    """Name an unnamed cluster as a new person/pet or merge it into an existing person/pet."""
    if person_id is None and (not name or not name.strip()):
        raise ValueError("Either name or person_id must be provided")

    resolved_cluster_id, cluster_et, face_rows = _resolve_cluster_target(
        conn,
        cluster_id,
        sample_face_ids=sample_face_ids,
        for_ignore=False,
    )
    effective_et = _validate_entity_type(entity_type) if entity_type is not None else cluster_et

    face_ids = [int(r["id"]) for r in face_rows]
    affected_assets = {int(r["asset_id"]) for r in face_rows}
    old_person_ids = {int(r["person_id"]) for r in face_rows if r["person_id"] is not None}

    created_person_ids: list[int] = []
    people_to_snap = set(old_person_ids)
    if person_id is not None:
        existing = conn.execute(
            "SELECT id, entity_type FROM people WHERE id = ?",
            (person_id,),
        ).fetchone()
        if existing is None:
            raise ValueError(f"Person {person_id} not found")
        existing_et = str(existing["entity_type"])
        if existing_et != effective_et:
            raise ValueError(
                f"Entity type mismatch: cluster is {effective_et!r} but target {person_id} is {existing_et!r}"
            )
        target_person_id = int(person_id)
        people_to_snap.add(target_person_id)
    else:
        assert name is not None
        target_person_id = _create_person_row(conn, name, entity_type=effective_et)
        created_person_ids.append(target_person_id)

    snapshot = {
        "faces": _snapshot_faces(conn, face_ids),
        "people": _snapshot_people(conn, list(people_to_snap)),
        "created_person_ids": created_person_ids,
        "clusters": _snapshot_clusters(
            conn, [resolved_cluster_id] if resolved_cluster_id is not None else []
        ),
        "added_negative_constraints": [],
        "removed_negative_constraints": [],
    }

    if face_ids:
        for chunk in _chunked(face_ids):
            ph = ",".join("?" for _ in chunk)
            conn.execute(
                f"""
                UPDATE face_detections
                SET person_id = ?,
                    entity_type = ?,
                    assignment_state = 'user_confirmed',
                    assignment_confidence = 1.0,
                    suggested_person_id = NULL,
                    suggestion_confidence = NULL,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id IN ({ph})
                """,
                [target_person_id, effective_et, *chunk],
            )
        _bulk_update_vec_faces_uniform(
            conn,
            face_ids,
            person_id=target_person_id,
            assignment_state="user_confirmed",
        )

    if resolved_cluster_id is not None:
        conn.execute(
            """
            UPDATE face_clusters
            SET person_id = ?,
                entity_type = ?,
                status = 'named',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (target_person_id, effective_et, resolved_cluster_id),
        )

    for pid in sorted(old_person_ids | {target_person_id}):
        rebuild_person_prototypes(conn, pid)

    changed_asset_ids, deferred_search_asset_ids = _sync_or_defer_assets_search_docs(
        conn, affected_assets, sync_search_threshold
    )
    batch_uuid = uuid.uuid4().hex
    _record_audit_snapshot(
        conn,
        batch_uuid=batch_uuid,
        db_action="name_cluster",
        action_type="name_cluster",
        snapshot=snapshot,
        after_summary={
            "cluster_id": resolved_cluster_id,
            "requested_cluster_id": cluster_id,
            "person_id": target_person_id,
            "face_count": len(face_ids),
        },
        target_person_id=target_person_id,
        target_cluster_id=resolved_cluster_id,
    )

    person_out = _get_person_summary_row(conn, target_person_id)
    assert person_out is not None
    return {
        "person": person_out,
        "batch_uuid": batch_uuid,
        "cluster_id": cluster_id,
        "resolved_cluster_id": resolved_cluster_id,
        "changed_asset_ids": changed_asset_ids,
        "deferred_search_asset_ids": deferred_search_asset_ids,
    }


def ignore_cluster(
    conn: sqlite3.Connection,
    cluster_id: int,
    *,
    sample_face_ids: Sequence[int] | None = None,
) -> dict[str, Any]:
    """Ignore an unnamed cluster and mark its unassigned faces as ignored_non_face."""
    resolved_cluster_id, _cluster_et, face_rows = _resolve_cluster_target(
        conn,
        cluster_id,
        sample_face_ids=sample_face_ids,
        for_ignore=True,
    )
    face_ids = [int(r["id"]) for r in face_rows]
    snapshot = {
        "faces": _snapshot_faces(conn, face_ids),
        "people": [],
        "created_person_ids": [],
        "clusters": _snapshot_clusters(
            conn, [resolved_cluster_id] if resolved_cluster_id is not None else []
        ),
        "added_negative_constraints": [],
        "removed_negative_constraints": [],
    }

    if face_ids:
        for chunk in _chunked(face_ids):
            ph = ",".join("?" for _ in chunk)
            conn.execute(
                f"""
                UPDATE face_detections
                SET assignment_state = 'ignored_non_face',
                    person_id = NULL,
                    suggested_person_id = NULL,
                    suggestion_confidence = NULL,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id IN ({ph})
                """,
                chunk,
            )
        _bulk_update_vec_faces_uniform(
            conn,
            face_ids,
            person_id=None,
            assignment_state="ignored_non_face",
        )

    if resolved_cluster_id is not None:
        conn.execute(
            """
            UPDATE face_clusters
            SET status = 'ignored',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (resolved_cluster_id,),
        )

    batch_uuid = uuid.uuid4().hex
    _record_audit_snapshot(
        conn,
        batch_uuid=batch_uuid,
        db_action="ignore_face",
        action_type="ignore_cluster",
        snapshot=snapshot,
        after_summary={
            "cluster_id": resolved_cluster_id,
            "requested_cluster_id": cluster_id,
            "ignored_faces": len(face_ids),
        },
        target_cluster_id=resolved_cluster_id,
    )
    return {
        "batch_uuid": batch_uuid,
        "cluster_id": cluster_id,
        "resolved_cluster_id": resolved_cluster_id,
        "changed_asset_ids": [],
        "deferred_search_asset_ids": [],
    }


def _get_unreviewed_cluster_out(
    conn: sqlite3.Connection,
    cluster_id: int,
) -> FaceClusterOut | None:
    cr = conn.execute(
        """
        SELECT
            fc.id,
            fc.entity_type,
            fc.representative_face_id,
            fc.suggested_person_id,
            sp.display_name AS suggested_person_name,
            fc.suggestion_confidence
        FROM face_clusters fc
        LEFT JOIN people sp ON sp.id = fc.suggested_person_id
        WHERE fc.id = ?
        """,
        (cluster_id,),
    ).fetchone()
    if cr is None:
        return None
    live_count = int(
        conn.execute(
            """
            SELECT COUNT(*)
            FROM face_detections
            WHERE cluster_id = ?
              AND assignment_state NOT IN ('ignored_non_face', 'user_confirmed', 'auto_assigned')
            """,
            (cluster_id,),
        ).fetchone()[0]
    )
    if live_count == 0:
        return None
    sample_rows = conn.execute(
        f"""
        {_FACE_SELECT_SQL}
        WHERE fd.cluster_id = ?
          AND fd.assignment_state NOT IN ('ignored_non_face', 'user_confirmed', 'auto_assigned')
        ORDER BY fd.quality_score DESC, fd.id ASC
        LIMIT 6
        """,
        (cluster_id,),
    ).fetchall()
    cluster_et: EntityType = (
        cr["entity_type"] if cr["entity_type"] in _VALID_ENTITY_TYPES else "person"
    )
    return FaceClusterOut(
        id=int(cr["id"]),
        entity_type=cluster_et,
        face_count=live_count,
        representative_face_id=(
            int(cr["representative_face_id"])
            if cr["representative_face_id"] is not None
            else None
        ),
        sample_faces=[_row_to_face_out(sr) for sr in sample_rows],
        suggested_person_id=(
            int(cr["suggested_person_id"]) if cr["suggested_person_id"] is not None else None
        ),
        suggested_person_name=(
            str(cr["suggested_person_name"])
            if cr["suggested_person_name"] is not None
            else None
        ),
        suggestion_confidence=(
            float(cr["suggestion_confidence"])
            if cr["suggestion_confidence"] is not None
            else None
        ),
    )


def _resolve_ignored_cluster_target(
    conn: sqlite3.Connection,
    cluster_id: int,
    *,
    sample_face_ids: Sequence[int] | None,
) -> tuple[int | None, list[sqlite3.Row]]:
    uniq_sample_ids = list(
        dict.fromkeys(int(fid) for fid in (sample_face_ids or ()) if int(fid) > 0)
    )

    cluster = conn.execute(
        "SELECT id, status FROM face_clusters WHERE id = ?",
        (cluster_id,),
    ).fetchone()

    def _load_ignored_faces(cid: int) -> list[sqlite3.Row]:
        return conn.execute(
            """
            SELECT id, asset_id, person_id, entity_type
            FROM face_detections
            WHERE cluster_id = ?
              AND assignment_state = 'ignored_non_face'
            """,
            (cid,),
        ).fetchall()

    if cluster is not None:
        status = str(cluster["status"])
        if status == "ignored":
            face_rows = _load_ignored_faces(cluster_id)
            if face_rows or not uniq_sample_ids:
                return cluster_id, face_rows
        elif not uniq_sample_ids:
            if status == "unreviewed":
                raise ClusterConflictError(
                    "This face group is already visible in Unnamed Face Groups."
                )
            if status == "named":
                raise ClusterConflictError(
                    "This face group was already named. The list has been refreshed."
                )
            raise ClusterNotFoundError(
                "This hidden face group is no longer available."
            )

    if not uniq_sample_ids:
        raise ClusterNotFoundError("This hidden face group is no longer available.")

    sample_rows: list[sqlite3.Row] = []
    for chunk in _chunked(uniq_sample_ids):
        ph = ",".join("?" for _ in chunk)
        sample_rows.extend(
            conn.execute(
                f"""
                SELECT id, asset_id, person_id, cluster_id, assignment_state, entity_type
                FROM face_detections
                WHERE id IN ({ph})
                """,
                chunk,
            ).fetchall()
        )
    if not sample_rows:
        raise ClusterNotFoundError("This hidden face group is no longer available.")

    ignored_rows = [
        r for r in sample_rows if str(r["assignment_state"]) == "ignored_non_face"
    ]
    if not ignored_rows:
        states = {str(r["assignment_state"]) for r in sample_rows}
        if states & {"user_confirmed", "auto_assigned"}:
            raise ClusterConflictError("This face group was already named.")
        if states & _ACTIONABLE_CLUSTER_STATES:
            raise ClusterConflictError(
                "This face group is already visible in Unnamed Face Groups."
            )
        raise ClusterNotFoundError("This hidden face group is no longer available.")

    counts_by_cid: dict[int, int] = {}
    for r in ignored_rows:
        if r["cluster_id"] is not None:
            cid = int(r["cluster_id"])
            counts_by_cid[cid] = counts_by_cid.get(cid, 0) + 1

    if counts_by_cid:
        cand_cids = sorted(counts_by_cid.keys())
        ph = ",".join("?" for _ in cand_cids)
        live_ignored = conn.execute(
            f"""
            SELECT id, face_count
            FROM face_clusters
            WHERE id IN ({ph})
              AND status = 'ignored'
              AND person_id IS NULL
            """,
            cand_cids,
        ).fetchall()
        if live_ignored:
            best_cluster = max(
                live_ignored,
                key=lambda cr: (
                    counts_by_cid.get(int(cr["id"]), 0),
                    int(cr["face_count"]),
                    -int(cr["id"]),
                ),
            )
            resolved_cid = int(best_cluster["id"])
            resolved_faces = _load_ignored_faces(resolved_cid)
            if resolved_faces:
                return resolved_cid, resolved_faces

    return None, ignored_rows


def unignore_cluster(
    conn: sqlite3.Connection,
    cluster_id: int,
    *,
    sample_face_ids: Sequence[int] | None = None,
) -> dict[str, Any]:
    """Restore a hidden (ignored) face cluster back to unreviewed with its faces unassigned."""
    resolved_cluster_id, face_rows = _resolve_ignored_cluster_target(
        conn,
        cluster_id,
        sample_face_ids=sample_face_ids,
    )
    face_ids = [int(r["id"]) for r in face_rows]
    snapshot = {
        "faces": _snapshot_faces(conn, face_ids),
        "people": [],
        "created_person_ids": [],
        "clusters": _snapshot_clusters(
            conn, [resolved_cluster_id] if resolved_cluster_id is not None else []
        ),
        "added_negative_constraints": [],
        "removed_negative_constraints": [],
    }

    if face_ids:
        for chunk in _chunked(face_ids):
            ph = ",".join("?" for _ in chunk)
            conn.execute(
                f"""
                UPDATE face_detections
                SET assignment_state = 'unassigned',
                    person_id = NULL,
                    suggested_person_id = NULL,
                    suggestion_confidence = NULL,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id IN ({ph})
                """,
                chunk,
            )
        _bulk_update_vec_faces_uniform(
            conn,
            face_ids,
            person_id=None,
            assignment_state="unassigned",
        )

    if resolved_cluster_id is not None:
        conn.execute(
            """
            UPDATE face_clusters
            SET status = 'unreviewed',
                person_id = NULL,
                face_count = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (len(face_ids), resolved_cluster_id),
        )

    batch_uuid = uuid.uuid4().hex
    _record_audit_snapshot(
        conn,
        batch_uuid=batch_uuid,
        db_action="ignore_face",
        action_type="unignore_cluster",
        snapshot=snapshot,
        after_summary={
            "cluster_id": resolved_cluster_id,
            "requested_cluster_id": cluster_id,
            "restored_faces": len(face_ids),
        },
        target_cluster_id=resolved_cluster_id,
    )
    restored_cluster = (
        _get_unreviewed_cluster_out(conn, resolved_cluster_id)
        if resolved_cluster_id is not None
        else None
    )
    return {
        "cluster": restored_cluster,
        "batch_uuid": batch_uuid,
        "cluster_id": cluster_id,
        "resolved_cluster_id": resolved_cluster_id,
        "restored_faces": len(face_ids),
        "changed_asset_ids": [],
        "deferred_search_asset_ids": [],
    }


def assign_face(
    conn: sqlite3.Connection,
    face_id: int,
    *,
    person_id: int | None = None,
    new_person_name: str | None = None,
    entity_type: EntityType | None = None,
) -> dict[str, Any]:
    """Assign a single face/pet crop to an existing person/pet or create a new one."""
    face = conn.execute(
        "SELECT id, asset_id, person_id, cluster_id, entity_type FROM face_detections WHERE id = ?",
        (face_id,),
    ).fetchone()
    if face is None:
        raise ValueError(f"Face {face_id} not found")
    if person_id is None and (not new_person_name or not new_person_name.strip()):
        raise ValueError("Either person_id or new_person_name must be provided")

    face_et: EntityType = (
        face["entity_type"]
        if face["entity_type"] in _VALID_ENTITY_TYPES
        else "person"
    )
    effective_et = _validate_entity_type(entity_type) if entity_type is not None else face_et

    old_pid = int(face["person_id"]) if face["person_id"] is not None else None
    created_person_ids: list[int] = []
    people_to_snap = {old_pid} if old_pid is not None else set()

    if person_id is not None:
        existing = conn.execute(
            "SELECT id, entity_type FROM people WHERE id = ?",
            (person_id,),
        ).fetchone()
        if existing is None:
            raise ValueError(f"Person {person_id} not found")
        existing_et = str(existing["entity_type"])
        if existing_et != effective_et:
            raise ValueError(
                f"Entity type mismatch: face is {effective_et!r} but target {person_id} is {existing_et!r}"
            )
        target_pid = int(person_id)
        people_to_snap.add(target_pid)
    else:
        assert new_person_name is not None
        target_pid = _create_person_row(conn, new_person_name, entity_type=effective_et)
        created_person_ids.append(target_pid)

    # If user explicitly assigns to a previously rejected person, remove that negative constraint
    removed_neg: list[list[int]] = []
    neg = conn.execute(
        """
        SELECT 1 FROM person_negative_constraints
        WHERE face_id = ? AND rejected_person_id = ?
        """,
        (face_id, target_pid),
    ).fetchone()
    if neg is not None:
        removed_neg.append([face_id, target_pid])

    snapshot = {
        "faces": _snapshot_faces(conn, [face_id]),
        "people": _snapshot_people(conn, list(people_to_snap)),
        "created_person_ids": created_person_ids,
        "clusters": [],
        "added_negative_constraints": [],
        "removed_negative_constraints": removed_neg,
    }

    if removed_neg:
        conn.execute(
            "DELETE FROM person_negative_constraints WHERE face_id = ? AND rejected_person_id = ?",
            (face_id, target_pid),
        )

    conn.execute(
        """
        UPDATE face_detections
        SET person_id = ?,
            entity_type = ?,
            assignment_state = 'user_confirmed',
            assignment_confidence = 1.0,
            suggested_person_id = NULL,
            suggestion_confidence = NULL,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (target_pid, effective_et, face_id),
    )
    _sync_vec_face_row(conn, face_id)

    for pid in sorted(people_to_snap | {target_pid}):
        rebuild_person_prototypes(conn, pid)

    changed_asset_ids = _sync_assets_search_docs(conn, {int(face["asset_id"])})
    batch_uuid = uuid.uuid4().hex
    _record_audit_snapshot(
        conn,
        batch_uuid=batch_uuid,
        db_action="assign_person",
        action_type="assign_face",
        snapshot=snapshot,
        after_summary={"face_id": face_id, "person_id": target_pid},
        target_person_id=target_pid,
        target_face_id=face_id,
    )

    face_out = get_face_detection(conn, face_id)
    assert face_out is not None
    return {"face": face_out, "batch_uuid": batch_uuid, "changed_asset_ids": changed_asset_ids}


def confirm_face_suggestion(conn: sqlite3.Connection, face_id: int) -> dict[str, Any]:
    """Confirm an auto_suggested or auto_assigned face into user_confirmed."""
    face = conn.execute(
        """
        SELECT id, asset_id, person_id, suggested_person_id, assignment_state
        FROM face_detections
        WHERE id = ?
        """,
        (face_id,),
    ).fetchone()
    if face is None:
        raise ValueError(f"Face {face_id} not found")

    target_pid = (
        int(face["suggested_person_id"])
        if face["suggested_person_id"] is not None
        else (int(face["person_id"]) if face["person_id"] is not None else None)
    )
    if target_pid is None:
        raise ValueError(f"Face {face_id} has no assigned or suggested person to confirm")

    snapshot = {
        "faces": _snapshot_faces(conn, [face_id]),
        "people": _snapshot_people(conn, [target_pid]),
        "created_person_ids": [],
        "clusters": [],
        "added_negative_constraints": [],
        "removed_negative_constraints": [],
    }

    conn.execute(
        """
        UPDATE face_detections
        SET person_id = ?,
            assignment_state = 'user_confirmed',
            assignment_confidence = 1.0,
            suggested_person_id = NULL,
            suggestion_confidence = NULL,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (target_pid, face_id),
    )
    _sync_vec_face_row(conn, face_id)
    rebuild_person_prototypes(conn, target_pid)
    changed_asset_ids = _sync_assets_search_docs(conn, {int(face["asset_id"])})

    batch_uuid = uuid.uuid4().hex
    _record_audit_snapshot(
        conn,
        batch_uuid=batch_uuid,
        db_action="confirm_face",
        action_type="confirm_face",
        snapshot=snapshot,
        after_summary={"face_id": face_id, "person_id": target_pid},
        target_person_id=target_pid,
        target_face_id=face_id,
    )

    face_out = get_face_detection(conn, face_id)
    assert face_out is not None
    return {"face": face_out, "batch_uuid": batch_uuid, "changed_asset_ids": changed_asset_ids}


def confirm_person_suggestions(
    conn: sqlite3.Connection,
    person_id: int,
    face_ids: Sequence[int] | None = None,
    *,
    sync_search_threshold: int | None = None,
) -> dict[str, Any]:
    """Confirm selected (or all, if face_ids is None) pending suggestions for a person in one atomic batch."""
    if conn.execute("SELECT 1 FROM people WHERE id = ?", (person_id,)).fetchone() is None:
        raise ValueError(f"Person {person_id} not found")

    rows: list[sqlite3.Row] = []
    if face_ids is None:
        rows = conn.execute(
            """
            SELECT id, asset_id FROM face_detections
            WHERE suggested_person_id = ? AND assignment_state = 'auto_suggested'
            ORDER BY id ASC
            """,
            (person_id,),
        ).fetchall()
    else:
        dedup_ids = sorted({int(fid) for fid in face_ids})
        if dedup_ids:
            for chunk in _chunked(dedup_ids):
                ph = ",".join("?" for _ in chunk)
                rows.extend(
                    conn.execute(
                        f"""
                        SELECT id, asset_id FROM face_detections
                        WHERE suggested_person_id = ?
                          AND assignment_state = 'auto_suggested'
                          AND id IN ({ph})
                        ORDER BY id ASC
                        """,
                        [person_id, *chunk],
                    ).fetchall()
                )

    if not rows:
        person_summary = _get_person_summary_row(conn, person_id)
        return {
            "confirmed_count": 0,
            "confirmed_face_ids": [],
            "batch_uuid": None,
            "person": person_summary,
            "changed_asset_ids": [],
            "deferred_search_asset_ids": [],
        }

    matched_face_ids = [int(r["id"]) for r in rows]
    asset_ids = {int(r["asset_id"]) for r in rows}

    snapshot = {
        "faces": _snapshot_faces(conn, matched_face_ids),
        "people": _snapshot_people(conn, [person_id]),
        "created_person_ids": [],
        "clusters": [],
        "added_negative_constraints": [],
        "removed_negative_constraints": [],
    }

    for chunk in _chunked(matched_face_ids):
        ph = ",".join("?" for _ in chunk)
        conn.execute(
            f"""
            UPDATE face_detections
            SET person_id = ?,
                assignment_state = 'user_confirmed',
                assignment_confidence = 1.0,
                suggested_person_id = NULL,
                suggestion_confidence = NULL,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id IN ({ph})
            """,
            [person_id, *chunk],
        )
    _bulk_update_vec_faces_uniform(
        conn,
        matched_face_ids,
        person_id=person_id,
        assignment_state="user_confirmed",
    )

    rebuild_person_prototypes(conn, person_id)
    changed_asset_ids, deferred_search_asset_ids = _sync_or_defer_assets_search_docs(
        conn, asset_ids, sync_search_threshold
    )

    action_type = "confirm_all_suggestions" if face_ids is None else "confirm_suggestions"
    batch_uuid = uuid.uuid4().hex
    _record_audit_snapshot(
        conn,
        batch_uuid=batch_uuid,
        db_action="confirm_face",
        action_type=action_type,
        snapshot=snapshot,
        after_summary={"person_id": person_id, "confirmed_count": len(matched_face_ids)},
        target_person_id=person_id,
    )
    person_summary = _get_person_summary_row(conn, person_id)
    return {
        "confirmed_count": len(matched_face_ids),
        "confirmed_face_ids": matched_face_ids,
        "batch_uuid": batch_uuid,
        "person": person_summary,
        "changed_asset_ids": changed_asset_ids,
        "deferred_search_asset_ids": deferred_search_asset_ids,
    }


def confirm_all_person_suggestions(
    conn: sqlite3.Connection,
    person_id: int,
    *,
    sync_search_threshold: int | None = None,
) -> dict[str, Any]:
    """Confirm all pending auto_suggested faces for a person in one undoable batch."""
    return confirm_person_suggestions(
        conn,
        person_id,
        face_ids=None,
        sync_search_threshold=sync_search_threshold,
    )


def confirm_all_suggestions(
    conn: sqlite3.Connection,
    *,
    entity_type: EntityType | None = None,
    sync_search_threshold: int | None = None,
) -> dict[str, Any]:
    """Confirm all pending auto_suggested faces across active people/pets in one atomic undoable batch."""
    et_filter = _validate_entity_type(entity_type) if entity_type is not None else None
    filter_sql = "AND p.entity_type = ?" if et_filter is not None else ""
    params: tuple[Any, ...] = (et_filter,) if et_filter is not None else ()

    rows = conn.execute(
        f"""
        SELECT fd.id, fd.asset_id, fd.suggested_person_id
        FROM face_detections fd
        JOIN people p ON p.id = fd.suggested_person_id
        WHERE fd.assignment_state = 'auto_suggested'
          AND fd.suggested_person_id IS NOT NULL
          AND p.is_hidden = 0
          AND p.merged_into_person_id IS NULL
          {filter_sql}
        ORDER BY fd.id ASC
        """,
        params,
    ).fetchall()

    if not rows:
        return {
            "confirmed_count": 0,
            "affected_people_count": 0,
            "affected_person_ids": [],
            "batch_uuid": None,
            "updated_people": [],
            "changed_asset_ids": [],
            "deferred_search_asset_ids": [],
        }

    matched_face_ids = [int(r["id"]) for r in rows]
    asset_ids = {int(r["asset_id"]) for r in rows}
    faces_by_person: dict[int, list[int]] = {}
    for r in rows:
        pid = int(r["suggested_person_id"])
        faces_by_person.setdefault(pid, []).append(int(r["id"]))
    affected_person_ids = sorted(faces_by_person.keys())

    snapshot = {
        "faces": _snapshot_faces(conn, matched_face_ids),
        "people": _snapshot_people(conn, affected_person_ids),
        "created_person_ids": [],
        "clusters": [],
        "added_negative_constraints": [],
        "removed_negative_constraints": [],
    }

    for chunk in _chunked(matched_face_ids):
        ph = ",".join("?" for _ in chunk)
        conn.execute(
            f"""
            UPDATE face_detections
            SET person_id = suggested_person_id,
                assignment_state = 'user_confirmed',
                assignment_confidence = 1.0,
                suggested_person_id = NULL,
                suggestion_confidence = NULL,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id IN ({ph})
            """,
            chunk,
        )

    for pid, fids in faces_by_person.items():
        _bulk_update_vec_faces_uniform(
            conn,
            fids,
            person_id=pid,
            assignment_state="user_confirmed",
        )

    for pid in affected_person_ids:
        rebuild_person_prototypes(conn, pid)

    changed_asset_ids, deferred_search_asset_ids = _sync_or_defer_assets_search_docs(
        conn, asset_ids, sync_search_threshold
    )

    batch_uuid = uuid.uuid4().hex
    _record_audit_snapshot(
        conn,
        batch_uuid=batch_uuid,
        db_action="confirm_face",
        action_type="confirm_all_suggestions",
        snapshot=snapshot,
        after_summary={
            "confirmed_count": len(matched_face_ids),
            "affected_people_count": len(affected_person_ids),
            "entity_type": et_filter or "all",
        },
        target_person_id=None,
    )

    updated_people = _get_person_summary_rows(conn, affected_person_ids)
    return {
        "confirmed_count": len(matched_face_ids),
        "affected_people_count": len(affected_person_ids),
        "affected_person_ids": affected_person_ids,
        "batch_uuid": batch_uuid,
        "updated_people": updated_people,
        "changed_asset_ids": changed_asset_ids,
        "deferred_search_asset_ids": deferred_search_asset_ids,
    }


def confirm_global_suggestions(
    conn: sqlite3.Connection,
    face_ids: Sequence[int],
    *,
    sync_search_threshold: int | None = None,
) -> dict[str, Any]:
    """Confirm selected pending auto_suggested faces across one or more people in one undoable batch."""
    dedup_ids = sorted({int(fid) for fid in face_ids})
    rows: list[sqlite3.Row] = []
    if dedup_ids:
        for chunk in _chunked(dedup_ids):
            ph = ",".join("?" for _ in chunk)
            rows.extend(
                conn.execute(
                    f"""
                    SELECT fd.id, fd.asset_id, fd.suggested_person_id
                    FROM face_detections fd
                    JOIN people p ON p.id = fd.suggested_person_id
                    WHERE fd.assignment_state = 'auto_suggested'
                      AND fd.suggested_person_id IS NOT NULL
                      AND p.is_hidden = 0
                      AND p.merged_into_person_id IS NULL
                      AND fd.id IN ({ph})
                    ORDER BY fd.id ASC
                    """,
                    chunk,
                ).fetchall()
            )

    if not rows:
        return {
            "confirmed_count": 0,
            "confirmed_face_ids": [],
            "affected_people_count": 0,
            "affected_person_ids": [],
            "batch_uuid": None,
            "updated_people": [],
            "changed_asset_ids": [],
            "deferred_search_asset_ids": [],
        }

    matched_face_ids = [int(r["id"]) for r in rows]
    asset_ids = {int(r["asset_id"]) for r in rows}
    faces_by_person: dict[int, list[int]] = {}
    for r in rows:
        pid = int(r["suggested_person_id"])
        faces_by_person.setdefault(pid, []).append(int(r["id"]))
    affected_person_ids = sorted(faces_by_person.keys())

    snapshot = {
        "faces": _snapshot_faces(conn, matched_face_ids),
        "people": _snapshot_people(conn, affected_person_ids),
        "created_person_ids": [],
        "clusters": [],
        "added_negative_constraints": [],
        "removed_negative_constraints": [],
    }

    for chunk in _chunked(matched_face_ids):
        ph = ",".join("?" for _ in chunk)
        conn.execute(
            f"""
            UPDATE face_detections
            SET person_id = suggested_person_id,
                assignment_state = 'user_confirmed',
                assignment_confidence = 1.0,
                suggested_person_id = NULL,
                suggestion_confidence = NULL,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id IN ({ph})
            """,
            chunk,
        )

    for pid, fids in faces_by_person.items():
        _bulk_update_vec_faces_uniform(
            conn,
            fids,
            person_id=pid,
            assignment_state="user_confirmed",
        )

    for pid in affected_person_ids:
        rebuild_person_prototypes(conn, pid)

    changed_asset_ids, deferred_search_asset_ids = _sync_or_defer_assets_search_docs(
        conn, asset_ids, sync_search_threshold
    )

    batch_uuid = uuid.uuid4().hex
    _record_audit_snapshot(
        conn,
        batch_uuid=batch_uuid,
        db_action="confirm_face",
        action_type="confirm_suggestions",
        snapshot=snapshot,
        after_summary={
            "confirmed_count": len(matched_face_ids),
            "affected_people_count": len(affected_person_ids),
        },
        target_person_id=affected_person_ids[0] if len(affected_person_ids) == 1 else None,
    )

    updated_people = _get_person_summary_rows(conn, affected_person_ids)
    return {
        "confirmed_count": len(matched_face_ids),
        "confirmed_face_ids": matched_face_ids,
        "affected_people_count": len(affected_person_ids),
        "affected_person_ids": affected_person_ids,
        "batch_uuid": batch_uuid,
        "updated_people": updated_people,
        "changed_asset_ids": changed_asset_ids,
        "deferred_search_asset_ids": deferred_search_asset_ids,
    }


def reject_global_suggestions(
    conn: sqlite3.Connection,
    face_ids: Sequence[int],
    *,
    sync_search_threshold: int | None = None,
) -> dict[str, Any]:
    """Reject selected pending auto_suggested faces across one or more people in one undoable batch."""
    dedup_ids = sorted({int(fid) for fid in face_ids})
    rows: list[sqlite3.Row] = []
    if dedup_ids:
        for chunk in _chunked(dedup_ids):
            ph = ",".join("?" for _ in chunk)
            rows.extend(
                conn.execute(
                    f"""
                    SELECT fd.id, fd.asset_id, fd.suggested_person_id
                    FROM face_detections fd
                    JOIN people p ON p.id = fd.suggested_person_id
                    WHERE fd.assignment_state = 'auto_suggested'
                      AND fd.suggested_person_id IS NOT NULL
                      AND p.is_hidden = 0
                      AND p.merged_into_person_id IS NULL
                      AND fd.id IN ({ph})
                    ORDER BY fd.id ASC
                    """,
                    chunk,
                ).fetchall()
            )

    if not rows:
        return {
            "rejected_count": 0,
            "rejected_face_ids": [],
            "affected_people_count": 0,
            "affected_person_ids": [],
            "batch_uuid": None,
            "updated_people": [],
            "changed_asset_ids": [],
            "deferred_search_asset_ids": [],
        }

    matched_face_ids = [int(r["id"]) for r in rows]
    face_to_person = {int(r["id"]): int(r["suggested_person_id"]) for r in rows}
    affected_person_ids = sorted(set(face_to_person.values()))

    existing_neg_pairs: set[tuple[int, int]] = set()
    for chunk in _chunked(matched_face_ids):
        ph = ",".join("?" for _ in chunk)
        for nr in conn.execute(
            f"""
            SELECT face_id, rejected_person_id FROM person_negative_constraints
            WHERE face_id IN ({ph})
            """,
            chunk,
        ).fetchall():
            existing_neg_pairs.add((int(nr["face_id"]), int(nr["rejected_person_id"])))

    added_neg = [
        [fid, pid]
        for fid, pid in face_to_person.items()
        if (fid, pid) not in existing_neg_pairs
    ]

    snapshot = {
        "faces": _snapshot_faces(conn, matched_face_ids),
        "people": _snapshot_people(conn, affected_person_ids),
        "created_person_ids": [],
        "clusters": [],
        "added_negative_constraints": added_neg,
        "removed_negative_constraints": [],
    }

    conn.executemany(
        """
        INSERT OR IGNORE INTO person_negative_constraints (face_id, rejected_person_id)
        VALUES (?, ?)
        """,
        [(fid, pid) for fid, pid in face_to_person.items()],
    )

    for chunk in _chunked(matched_face_ids):
        ph = ",".join("?" for _ in chunk)
        conn.execute(
            f"""
            UPDATE face_detections
            SET suggested_person_id = NULL,
                suggestion_confidence = NULL,
                assignment_state = 'user_rejected',
                assignment_confidence = NULL,
                is_exemplar = 0,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id IN ({ph})
            """,
            chunk,
        )

    _bulk_update_vec_faces_uniform(
        conn,
        matched_face_ids,
        person_id=None,
        assignment_state="user_rejected",
    )

    batch_uuid = uuid.uuid4().hex
    _record_audit_snapshot(
        conn,
        batch_uuid=batch_uuid,
        db_action="reject_face",
        action_type="reject_suggestions",
        snapshot=snapshot,
        after_summary={
            "rejected_count": len(matched_face_ids),
            "affected_people_count": len(affected_person_ids),
        },
        target_person_id=affected_person_ids[0] if len(affected_person_ids) == 1 else None,
    )

    updated_people = _get_person_summary_rows(conn, affected_person_ids)
    return {
        "rejected_count": len(matched_face_ids),
        "rejected_face_ids": matched_face_ids,
        "affected_people_count": len(affected_person_ids),
        "affected_person_ids": affected_person_ids,
        "batch_uuid": batch_uuid,
        "updated_people": updated_people,
        "changed_asset_ids": [],
        "deferred_search_asset_ids": [],
    }


def reject_person_suggestions(
    conn: sqlite3.Connection,
    person_id: int,
    face_ids: Sequence[int] | None = None,
    *,
    sync_search_threshold: int | None = None,
) -> dict[str, Any]:
    """Reject selected (or all, if face_ids is None) pending suggestions with negative constraints & undo."""
    if conn.execute("SELECT 1 FROM people WHERE id = ?", (person_id,)).fetchone() is None:
        raise ValueError(f"Person {person_id} not found")

    rows: list[sqlite3.Row] = []
    if face_ids is None:
        rows = conn.execute(
            """
            SELECT id, asset_id FROM face_detections
            WHERE suggested_person_id = ? AND assignment_state = 'auto_suggested'
            ORDER BY id ASC
            """,
            (person_id,),
        ).fetchall()
    else:
        dedup_ids = sorted({int(fid) for fid in face_ids})
        if dedup_ids:
            for chunk in _chunked(dedup_ids):
                ph = ",".join("?" for _ in chunk)
                rows.extend(
                    conn.execute(
                        f"""
                        SELECT id, asset_id FROM face_detections
                        WHERE suggested_person_id = ?
                          AND assignment_state = 'auto_suggested'
                          AND id IN ({ph})
                        ORDER BY id ASC
                        """,
                        [person_id, *chunk],
                    ).fetchall()
                )

    if not rows:
        person_summary = _get_person_summary_row(conn, person_id)
        return {
            "rejected_count": 0,
            "rejected_face_ids": [],
            "batch_uuid": None,
            "person": person_summary,
            "changed_asset_ids": [],
            "deferred_search_asset_ids": [],
        }

    matched_face_ids = [int(r["id"]) for r in rows]

    existing_neg_ids: set[int] = set()
    for chunk in _chunked(matched_face_ids):
        ph = ",".join("?" for _ in chunk)
        for nr in conn.execute(
            f"""
            SELECT face_id FROM person_negative_constraints
            WHERE rejected_person_id = ? AND face_id IN ({ph})
            """,
            [person_id, *chunk],
        ).fetchall():
            existing_neg_ids.add(int(nr["face_id"]))

    added_neg = [[fid, person_id] for fid in matched_face_ids if fid not in existing_neg_ids]

    snapshot = {
        "faces": _snapshot_faces(conn, matched_face_ids),
        "people": _snapshot_people(conn, [person_id]),
        "created_person_ids": [],
        "clusters": [],
        "added_negative_constraints": added_neg,
        "removed_negative_constraints": [],
    }

    conn.executemany(
        """
        INSERT OR IGNORE INTO person_negative_constraints (face_id, rejected_person_id)
        VALUES (?, ?)
        """,
        [(fid, person_id) for fid in matched_face_ids],
    )

    for chunk in _chunked(matched_face_ids):
        ph = ",".join("?" for _ in chunk)
        conn.execute(
            f"""
            UPDATE face_detections
            SET suggested_person_id = NULL,
                suggestion_confidence = NULL,
                assignment_state = 'user_rejected',
                assignment_confidence = NULL,
                is_exemplar = 0,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id IN ({ph})
            """,
            chunk,
        )

    _bulk_update_vec_faces_uniform(
        conn,
        matched_face_ids,
        person_id=None,
        assignment_state="user_rejected",
    )

    action_type = "reject_all_suggestions" if face_ids is None else "reject_suggestions"
    batch_uuid = uuid.uuid4().hex
    _record_audit_snapshot(
        conn,
        batch_uuid=batch_uuid,
        db_action="reject_face",
        action_type=action_type,
        snapshot=snapshot,
        after_summary={"person_id": person_id, "rejected_count": len(matched_face_ids)},
        target_person_id=person_id,
    )
    person_summary = _get_person_summary_row(conn, person_id)
    return {
        "rejected_count": len(matched_face_ids),
        "rejected_face_ids": matched_face_ids,
        "batch_uuid": batch_uuid,
        "person": person_summary,
        "changed_asset_ids": [],
        "deferred_search_asset_ids": [],
    }


def reject_face(
    conn: sqlite3.Connection,
    face_id: int,
    *,
    person_id: int | None = None,
) -> dict[str, Any]:
    """Reject a face ('Not This Person'): persists permanent person_negative_constraints."""
    face = conn.execute(
        """
        SELECT id, asset_id, person_id, suggested_person_id
        FROM face_detections
        WHERE id = ?
        """,
        (face_id,),
    ).fetchone()
    if face is None:
        raise ValueError(f"Face {face_id} not found")

    rejected_pid = (
        int(person_id)
        if person_id is not None
        else (
            int(face["person_id"])
            if face["person_id"] is not None
            else (
                int(face["suggested_person_id"])
                if face["suggested_person_id"] is not None
                else None
            )
        )
    )
    if rejected_pid is None:
        raise ValueError(f"Face {face_id} has no person_id or suggested_person_id to reject")

    already_neg = conn.execute(
        "SELECT 1 FROM person_negative_constraints WHERE face_id = ? AND rejected_person_id = ?",
        (face_id, rejected_pid),
    ).fetchone()
    added_neg = [] if already_neg is not None else [[face_id, rejected_pid]]

    snapshot = {
        "faces": _snapshot_faces(conn, [face_id]),
        "people": _snapshot_people(conn, [rejected_pid]),
        "created_person_ids": [],
        "clusters": [],
        "added_negative_constraints": added_neg,
        "removed_negative_constraints": [],
    }

    conn.execute(
        """
        INSERT OR IGNORE INTO person_negative_constraints (face_id, rejected_person_id)
        VALUES (?, ?)
        """,
        (face_id, rejected_pid),
    )
    conn.execute(
        """
        UPDATE face_detections
        SET person_id = CASE WHEN person_id = ? THEN NULL ELSE person_id END,
            suggested_person_id = CASE WHEN suggested_person_id = ? THEN NULL ELSE suggested_person_id END,
            suggestion_confidence = CASE WHEN suggested_person_id = ? THEN NULL ELSE suggestion_confidence END,
            assignment_state = 'user_rejected',
            assignment_confidence = NULL,
            is_exemplar = 0,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (rejected_pid, rejected_pid, rejected_pid, face_id),
    )
    _sync_vec_face_row(conn, face_id)
    rebuild_person_prototypes(conn, rejected_pid)
    changed_asset_ids = _sync_assets_search_docs(conn, {int(face["asset_id"])})

    batch_uuid = uuid.uuid4().hex
    _record_audit_snapshot(
        conn,
        batch_uuid=batch_uuid,
        db_action="reject_face",
        action_type="reject_face",
        snapshot=snapshot,
        after_summary={"face_id": face_id, "rejected_person_id": rejected_pid},
        target_person_id=rejected_pid,
        target_face_id=face_id,
    )

    face_out = get_face_detection(conn, face_id)
    assert face_out is not None
    return {"face": face_out, "batch_uuid": batch_uuid, "changed_asset_ids": changed_asset_ids}


def ignore_face(conn: sqlite3.Connection, face_id: int) -> dict[str, Any]:
    """Mark a face detection as ignored_non_face (excluded from clustering and People view)."""
    face = conn.execute(
        "SELECT id, asset_id, person_id FROM face_detections WHERE id = ?",
        (face_id,),
    ).fetchone()
    if face is None:
        raise ValueError(f"Face {face_id} not found")

    old_pid = int(face["person_id"]) if face["person_id"] is not None else None
    snapshot = {
        "faces": _snapshot_faces(conn, [face_id]),
        "people": _snapshot_people(conn, [old_pid] if old_pid is not None else []),
        "created_person_ids": [],
        "clusters": [],
        "added_negative_constraints": [],
        "removed_negative_constraints": [],
    }

    conn.execute(
        """
        UPDATE face_detections
        SET person_id = NULL,
            suggested_person_id = NULL,
            suggestion_confidence = NULL,
            assignment_state = 'ignored_non_face',
            assignment_confidence = NULL,
            is_exemplar = 0,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (face_id,),
    )
    _sync_vec_face_row(conn, face_id)

    if old_pid is not None:
        rebuild_person_prototypes(conn, old_pid)
    changed_asset_ids = _sync_assets_search_docs(conn, {int(face["asset_id"])})

    batch_uuid = uuid.uuid4().hex
    _record_audit_snapshot(
        conn,
        batch_uuid=batch_uuid,
        db_action="ignore_face",
        action_type="ignore_face",
        snapshot=snapshot,
        after_summary={"face_id": face_id, "state": "ignored_non_face"},
        target_person_id=old_pid,
        target_face_id=face_id,
    )

    face_out = get_face_detection(conn, face_id)
    assert face_out is not None
    return {"face": face_out, "batch_uuid": batch_uuid, "changed_asset_ids": changed_asset_ids}


def merge_people(
    conn: sqlite3.Connection,
    source_person_ids: list[int],
    target_person_id: int,
    *,
    sync_search_threshold: int | None = None,
) -> dict[str, Any]:
    """Merge one or more source people/pets into target_person_id in a single undoable batch."""
    sources = [int(pid) for pid in dict.fromkeys(source_person_ids) if int(pid) != int(target_person_id)]
    if not sources:
        raise ValueError("source_person_ids must contain at least one person distinct from target_person_id")
    target_row = conn.execute(
        "SELECT id, entity_type FROM people WHERE id = ?",
        (target_person_id,),
    ).fetchone()
    if target_row is None:
        raise ValueError(f"Target person {target_person_id} not found")
    target_et = str(target_row["entity_type"])

    ph_src = ",".join("?" for _ in sources)
    src_rows = conn.execute(
        f"SELECT id, entity_type FROM people WHERE id IN ({ph_src})",
        sources,
    ).fetchall()
    if len(src_rows) != len(sources):
        raise ValueError("One or more source_person_ids do not exist")
    for sr in src_rows:
        if str(sr["entity_type"]) != target_et:
            raise ValueError(
                f"Cannot merge entity_type={sr['entity_type']!r} (id={sr['id']}) "
                f"into entity_type={target_et!r} (id={target_person_id})"
            )

    all_pids = [int(target_person_id), *sources]
    affected_faces = conn.execute(
        f"""
        SELECT id, asset_id FROM face_detections
        WHERE person_id IN ({ph_src}) OR suggested_person_id IN ({ph_src})
        """,
        [*sources, *sources],
    ).fetchall()
    face_ids = [int(r["id"]) for r in affected_faces]
    affected_assets = {int(r["asset_id"]) for r in affected_faces}

    affected_clusters = [
        int(r["id"])
        for r in conn.execute(
            f"""
            SELECT id FROM face_clusters
            WHERE person_id IN ({ph_src}) OR suggested_person_id IN ({ph_src})
            """,
            [*sources, *sources],
        ).fetchall()
    ]

    snapshot = {
        "faces": _snapshot_faces(conn, face_ids),
        "people": _snapshot_people(conn, all_pids),
        "created_person_ids": [],
        "clusters": _snapshot_clusters(conn, affected_clusters),
        "added_negative_constraints": [],
        "removed_negative_constraints": [],
    }

    conn.execute(
        f"""
        UPDATE face_detections
        SET person_id = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE person_id IN ({ph_src})
        """,
        [target_person_id, *sources],
    )
    conn.execute(
        f"""
        UPDATE face_detections
        SET suggested_person_id = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE suggested_person_id IN ({ph_src})
        """,
        [target_person_id, *sources],
    )
    _sync_vec_face_rows_bulk(conn, face_ids)

    conn.execute(
        f"""
        UPDATE face_clusters
        SET person_id = CASE WHEN person_id IN ({ph_src}) THEN ? ELSE person_id END,
            suggested_person_id = CASE WHEN suggested_person_id IN ({ph_src}) THEN ? ELSE suggested_person_id END,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE person_id IN ({ph_src}) OR suggested_person_id IN ({ph_src})
        """,
        [*sources, target_person_id, *sources, target_person_id, *sources, *sources],
    )

    conn.execute(
        f"""
        UPDATE people
        SET merged_into_person_id = ?,
            is_hidden = 1,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id IN ({ph_src})
        """,
        [target_person_id, *sources],
    )

    for src_pid in sources:
        rebuild_person_prototypes(conn, src_pid)
    rebuild_person_prototypes(conn, target_person_id)
    changed_asset_ids, deferred_search_asset_ids = _sync_or_defer_assets_search_docs(
        conn, affected_assets, sync_search_threshold
    )

    batch_uuid = uuid.uuid4().hex
    _record_audit_snapshot(
        conn,
        batch_uuid=batch_uuid,
        db_action="merge_people",
        action_type="merge_people",
        snapshot=snapshot,
        after_summary={
            "source_person_ids": sources,
            "target_person_id": target_person_id,
            "moved_faces": len(face_ids),
        },
        target_person_id=target_person_id,
    )

    target_out = _get_person_summary_row(conn, target_person_id)
    assert target_out is not None
    return {
        "target_person": target_out,
        "batch_uuid": batch_uuid,
        "changed_asset_ids": changed_asset_ids,
        "deferred_search_asset_ids": deferred_search_asset_ids,
    }


def split_person_faces(
    conn: sqlite3.Connection,
    person_id: int,
    face_ids: list[int],
    *,
    new_person_name: str | None = None,
    add_negative_constraint: bool = True,
    sync_search_threshold: int | None = None,
) -> dict[str, Any]:
    """Split selected faces off person_id into a new person/pet (or unassigned) with optional negative constraint."""
    source_person = conn.execute(
        "SELECT id, entity_type FROM people WHERE id = ?",
        (person_id,),
    ).fetchone()
    if source_person is None:
        raise ValueError(f"Person {person_id} not found")
    source_et: EntityType = (
        source_person["entity_type"]
        if source_person["entity_type"] in _VALID_ENTITY_TYPES
        else "person"
    )
    uniq_fids = sorted({int(f) for f in face_ids})
    if not uniq_fids:
        raise ValueError("face_ids must not be empty")

    rows: list[sqlite3.Row] = []
    for chunk in _chunked(uniq_fids):
        ph = ",".join("?" for _ in chunk)
        rows.extend(
            conn.execute(
                f"SELECT id, asset_id FROM face_detections WHERE id IN ({ph})",
                chunk,
            ).fetchall()
        )
    if len(rows) != len(uniq_fids):
        raise ValueError("One or more face_ids do not exist")
    asset_ids = {int(r["asset_id"]) for r in rows}

    created_person_ids: list[int] = []
    new_pid: int | None = None
    if new_person_name and new_person_name.strip():
        new_pid = _create_person_row(conn, new_person_name, entity_type=source_et)
        created_person_ids.append(new_pid)

    added_neg: list[list[int]] = []
    if add_negative_constraint:
        existing_neg: set[int] = set()
        for chunk in _chunked(uniq_fids):
            ph = ",".join("?" for _ in chunk)
            for nr in conn.execute(
                f"""
                SELECT face_id FROM person_negative_constraints
                WHERE rejected_person_id = ? AND face_id IN ({ph})
                """,
                [person_id, *chunk],
            ).fetchall():
                existing_neg.add(int(nr["face_id"]))
        added_neg = [[fid, person_id] for fid in uniq_fids if fid not in existing_neg]

    snapshot = {
        "faces": _snapshot_faces(conn, uniq_fids),
        "people": _snapshot_people(conn, [person_id]),
        "created_person_ids": created_person_ids,
        "clusters": [],
        "added_negative_constraints": added_neg,
        "removed_negative_constraints": [],
    }

    if add_negative_constraint and added_neg:
        conn.executemany(
            """
            INSERT OR IGNORE INTO person_negative_constraints (face_id, rejected_person_id)
            VALUES (?, ?)
            """,
            [(pair[0], pair[1]) for pair in added_neg],
        )

    if new_pid is not None:
        for chunk in _chunked(uniq_fids):
            ph = ",".join("?" for _ in chunk)
            conn.execute(
                f"""
                UPDATE face_detections
                SET person_id = ?,
                    assignment_state = 'user_confirmed',
                    assignment_confidence = 1.0,
                    suggested_person_id = NULL,
                    suggestion_confidence = NULL,
                    is_exemplar = 0,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id IN ({ph})
                """,
                [new_pid, *chunk],
            )
        _bulk_update_vec_faces_uniform(
            conn,
            uniq_fids,
            person_id=new_pid,
            assignment_state="user_confirmed",
        )
    else:
        for chunk in _chunked(uniq_fids):
            ph = ",".join("?" for _ in chunk)
            conn.execute(
                f"""
                UPDATE face_detections
                SET person_id = NULL,
                    assignment_state = 'unassigned',
                    assignment_confidence = NULL,
                    suggested_person_id = NULL,
                    suggestion_confidence = NULL,
                    is_exemplar = 0,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id IN ({ph})
                """,
                chunk,
            )
        _bulk_update_vec_faces_uniform(
            conn,
            uniq_fids,
            person_id=None,
            assignment_state="unassigned",
        )

    rebuild_person_prototypes(conn, person_id)
    if new_pid is not None:
        rebuild_person_prototypes(conn, new_pid)
    changed_asset_ids, deferred_search_asset_ids = _sync_or_defer_assets_search_docs(
        conn, asset_ids, sync_search_threshold
    )

    batch_uuid = uuid.uuid4().hex
    _record_audit_snapshot(
        conn,
        batch_uuid=batch_uuid,
        db_action="split_cluster",
        action_type="split_person",
        snapshot=snapshot,
        after_summary={"source_person_id": person_id, "new_person_id": new_pid, "face_ids": uniq_fids},
        target_person_id=new_pid or person_id,
    )

    new_person_out = _get_person_summary_row(conn, new_pid) if new_pid is not None else None
    return {
        "new_person": new_person_out,
        "batch_uuid": batch_uuid,
        "changed_asset_ids": changed_asset_ids,
        "deferred_search_asset_ids": deferred_search_asset_ids,
    }


def pin_person_exemplar(
    conn: sqlite3.Connection,
    person_id: int,
    face_id: int,
    *,
    set_as_cover: bool = False,
) -> dict[str, Any]:
    """Pin a face as a user_exemplar prototype for aging/lighting resilience (optionally cover)."""
    face = conn.execute(
        "SELECT id, person_id FROM face_detections WHERE id = ?",
        (face_id,),
    ).fetchone()
    if face is None:
        raise ValueError(f"Face {face_id} not found")
    if face["person_id"] != person_id:
        raise ValueError(f"Face {face_id} is not assigned to person {person_id}")

    snapshot = {
        "faces": _snapshot_faces(conn, [face_id]),
        "people": _snapshot_people(conn, [person_id]),
        "created_person_ids": [],
        "clusters": [],
        "added_negative_constraints": [],
        "removed_negative_constraints": [],
    }

    conn.execute(
        """
        UPDATE face_detections
        SET is_exemplar = 1,
            assignment_state = 'user_confirmed',
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (face_id,),
    )
    if set_as_cover:
        conn.execute(
            """
            UPDATE people
            SET cover_face_id = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (face_id, person_id),
        )

    rebuild_person_prototypes(conn, person_id)
    batch_uuid = uuid.uuid4().hex
    _record_audit_snapshot(
        conn,
        batch_uuid=batch_uuid,
        db_action="pin_exemplar",
        action_type="pin_exemplar",
        snapshot=snapshot,
        after_summary={"person_id": person_id, "face_id": face_id, "set_as_cover": set_as_cover},
        target_person_id=person_id,
        target_face_id=face_id,
    )

    detail = get_person_detail(conn, person_id)
    assert detail is not None
    return {"person": detail, "batch_uuid": batch_uuid, "changed_asset_ids": []}


def rename_person(
    conn: sqlite3.Connection,
    person_id: int,
    name: str,
    *,
    sync_search_threshold: int | None = None,
) -> dict[str, Any]:
    """Rename a person and sync asset_search_docs.people_names across their photos."""
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("Person name must not be empty")
    if conn.execute("SELECT 1 FROM people WHERE id = ?", (person_id,)).fetchone() is None:
        raise ValueError(f"Person {person_id} not found")

    asset_ids = {
        int(r["asset_id"])
        for r in conn.execute(
            """
            SELECT DISTINCT asset_id FROM face_detections
            WHERE person_id = ?
              AND assignment_state IN ('auto_assigned', 'user_confirmed')
            """,
            (person_id,),
        ).fetchall()
    }
    snapshot = {
        "faces": [],
        "people": _snapshot_people(conn, [person_id]),
        "created_person_ids": [],
        "clusters": [],
        "added_negative_constraints": [],
        "removed_negative_constraints": [],
    }

    conn.execute(
        """
        UPDATE people
        SET display_name = ?,
            sort_name = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (cleaned, cleaned.lower(), person_id),
    )
    changed_asset_ids, deferred_search_asset_ids = _sync_or_defer_assets_search_docs(
        conn, asset_ids, sync_search_threshold
    )

    batch_uuid = uuid.uuid4().hex
    _record_audit_snapshot(
        conn,
        batch_uuid=batch_uuid,
        db_action="rename_person",
        action_type="rename_person",
        snapshot=snapshot,
        after_summary={"person_id": person_id, "name": cleaned},
        target_person_id=person_id,
    )

    summary = _get_person_summary_row(conn, person_id)
    assert summary is not None
    return {
        "person": summary,
        "batch_uuid": batch_uuid,
        "changed_asset_ids": changed_asset_ids,
        "deferred_search_asset_ids": deferred_search_asset_ids,
    }


def update_person(
    conn: sqlite3.Connection,
    person_id: int,
    patch: PersonUpdateRequest,
    *,
    sync_search_threshold: int | None = None,
) -> dict[str, Any]:
    """Update person name, favorite status, and/or cover_face_id."""
    if conn.execute("SELECT 1 FROM people WHERE id = ?", (person_id,)).fetchone() is None:
        raise ValueError(f"Person {person_id} not found")

    fields = patch.model_fields_set
    batch_uuid: str | None = None
    changed_asset_ids: list[int] = []
    deferred_search_asset_ids: list[int] = []

    if "name" in fields and patch.name is not None:
        res = rename_person(
            conn,
            person_id,
            patch.name,
            sync_search_threshold=sync_search_threshold,
        )
        batch_uuid = res["batch_uuid"]
        changed_asset_ids = res["changed_asset_ids"]
        deferred_search_asset_ids = res["deferred_search_asset_ids"]

    updates: list[str] = []
    params: list[Any] = []
    if "is_favorite" in fields and patch.is_favorite is not None:
        updates.append("is_favorite = ?")
        params.append(1 if patch.is_favorite else 0)
    if "cover_face_id" in fields and patch.cover_face_id is not None:
        valid = conn.execute(
            "SELECT 1 FROM face_detections WHERE id = ? AND person_id = ?",
            (patch.cover_face_id, person_id),
        ).fetchone()
        if valid is None:
            raise ValueError(f"Face {patch.cover_face_id} does not belong to person {person_id}")
        updates.append("cover_face_id = ?")
        params.append(patch.cover_face_id)

    if updates:
        updates.append("updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')")
        params.append(person_id)
        conn.execute(f"UPDATE people SET {', '.join(updates)} WHERE id = ?", params)

    summary = _get_person_summary_row(conn, person_id)
    assert summary is not None
    return {
        "person": summary,
        "batch_uuid": batch_uuid,
        "changed_asset_ids": changed_asset_ids,
        "deferred_search_asset_ids": deferred_search_asset_ids,
    }


def undo_last_face_action(
    conn: sqlite3.Connection,
    *,
    batch_uuid: str | None = None,
    sync_search_threshold: int | None = None,
) -> UndoExecutionResult:
    """Atomically revert the specified (or most recent) grouped HITL face action bit-for-bit."""
    if batch_uuid:
        row = conn.execute(
            """
            SELECT id, batch_uuid, action, snapshot_json, before_state_json
            FROM face_audit_log
            WHERE batch_uuid = ? AND undone_at IS NULL AND action != 'undo'
            ORDER BY id DESC
            LIMIT 1
            """,
            (batch_uuid,),
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT id, batch_uuid, action, snapshot_json, before_state_json
            FROM face_audit_log
            WHERE undone_at IS NULL AND action != 'undo'
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()

    if row is None:
        raise ValueError("No undoable face action found")

    log_id = int(row["id"])
    target_batch = str(row["batch_uuid"])
    raw_snap = row["snapshot_json"] or row["before_state_json"]
    snap: dict[str, Any] = json.loads(str(raw_snap))
    action_type = str(snap.get("action_type") or row["action"])

    affected_people: set[int] = set()
    affected_assets: set[int] = set()

    # 1. Restore pre-existing people rows (un-merging merged people, restoring names/covers)
    for p in snap.get("people", []):
        pid = int(p["id"])
        affected_people.add(pid)
        conn.execute(
            """
            UPDATE people
            SET display_name = ?,
                sort_name = ?,
                cover_face_id = ?,
                is_hidden = ?,
                is_favorite = ?,
                merged_into_person_id = ?,
                entity_type = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (
                p["display_name"],
                p["sort_name"],
                p["cover_face_id"],
                int(p["is_hidden"]),
                int(p.get("is_favorite", 0)),
                p["merged_into_person_id"],
                p.get("entity_type", "person"),
                pid,
            ),
        )
        # Collect assets currently referencing this person (e.g. for rename_person undo)
        for ar in conn.execute(
            "SELECT DISTINCT asset_id FROM face_detections WHERE person_id = ?", (pid,)
        ).fetchall():
            affected_assets.add(int(ar["asset_id"]))

    # 2. Restore face_clusters rows
    for cl in snap.get("clusters", []):
        conn.execute(
            """
            UPDATE face_clusters
            SET person_id = ?,
                status = ?,
                face_count = ?,
                suggested_person_id = ?,
                suggestion_confidence = ?,
                entity_type = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (
                cl["person_id"],
                cl["status"],
                int(cl["face_count"]),
                cl.get("suggested_person_id"),
                cl.get("suggestion_confidence"),
                cl.get("entity_type", "person"),
                int(cl["id"]),
            ),
        )

    # 3. Restore face_detections rows in bulk and track all affected people/assets
    restored_faces = snap.get("faces", [])
    restored_fids = [int(f["id"]) for f in restored_faces]
    if restored_fids:
        for chunk in _chunked(restored_fids):
            ph = ",".join("?" for _ in chunk)
            for cur_f in conn.execute(
                f"SELECT person_id FROM face_detections WHERE id IN ({ph}) AND person_id IS NOT NULL",
                chunk,
            ).fetchall():
                affected_people.add(int(cur_f["person_id"]))

        face_update_params = []
        for f in restored_faces:
            fid = int(f["id"])
            affected_assets.add(int(f["asset_id"]))
            if f["person_id"] is not None:
                affected_people.add(int(f["person_id"]))
            face_update_params.append(
                (
                    f["cluster_id"],
                    f["person_id"],
                    f["assignment_state"],
                    f["assignment_confidence"],
                    f.get("suggested_person_id"),
                    f.get("suggestion_confidence"),
                    int(f["is_exemplar"]),
                    f.get("entity_type", "person"),
                    fid,
                )
            )
        conn.executemany(
            """
            UPDATE face_detections
            SET cluster_id = ?,
                person_id = ?,
                assignment_state = ?,
                assignment_confidence = ?,
                suggested_person_id = ?,
                suggestion_confidence = ?,
                is_exemplar = ?,
                entity_type = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            face_update_params,
        )
        _sync_vec_face_rows_bulk(conn, restored_fids)

    # 4. Revert negative constraint changes
    added_negs = snap.get("added_negative_constraints", [])
    if added_negs:
        conn.executemany(
            "DELETE FROM person_negative_constraints WHERE face_id = ? AND rejected_person_id = ?",
            [(int(pair[0]), int(pair[1])) for pair in added_negs],
        )
    removed_negs = snap.get("removed_negative_constraints", [])
    if removed_negs:
        conn.executemany(
            "INSERT OR IGNORE INTO person_negative_constraints (face_id, rejected_person_id) VALUES (?, ?)",
            [(int(pair[0]), int(pair[1])) for pair in removed_negs],
        )

    # 5. Delete any people created by the undone action (clean their vec centroids first)
    created_pids = [int(x) for x in snap.get("created_person_ids", [])]
    for cpid in created_pids:
        affected_people.discard(cpid)
        proto_ids = [
            int(pr["id"])
            for pr in conn.execute(
                "SELECT id FROM person_prototypes WHERE person_id = ?", (cpid,)
            ).fetchall()
        ]
        for chunk in _chunked(proto_ids):
            ph = ",".join("?" for _ in chunk)
            conn.execute(f"DELETE FROM vec_person_centroids WHERE prototype_id IN ({ph})", chunk)
        conn.execute("DELETE FROM person_prototypes WHERE person_id = ?", (cpid,))
        conn.execute("DELETE FROM people WHERE id = ?", (cpid,))

    # 6. Rebuild prototypes for all affected surviving people
    for pid in sorted(affected_people):
        rebuild_person_prototypes(conn, pid)

    # 7. Sync asset_search_docs.people_names for all affected assets
    changed_asset_ids, deferred_search_asset_ids = _sync_or_defer_assets_search_docs(
        conn, affected_assets, sync_search_threshold
    )

    # 8. Log undo record and mark original audit entry reverted
    undo_batch = uuid.uuid4().hex
    undo_log_id = int(
        conn.execute(
            """
            INSERT INTO face_audit_log (
                batch_uuid, action, actor, before_state_json, after_state_json
            )
            VALUES (?, 'undo', 'user', ?, ?)
            RETURNING id
            """,
            (
                undo_batch,
                json.dumps({"reverted_batch_uuid": target_batch}, separators=(",", ":")),
                json.dumps({"action_type": action_type, "restored_faces": len(restored_faces)}, separators=(",", ":")),
            ),
        ).fetchone()["id"]
    )
    conn.execute(
        """
        UPDATE face_audit_log
        SET undone_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
            reverted_by_log_id = ?
        WHERE id = ?
        """,
        (undo_log_id, log_id),
    )

    return UndoExecutionResult(
        undone_batch_uuid=target_batch,
        action_type=action_type,
        affected_faces=len(restored_faces),
        affected_people=len(affected_people) + len(created_pids),
        changed_asset_ids=changed_asset_ids,
        deferred_search_asset_ids=deferred_search_asset_ids,
    )


# ============================================================================
# Sprint 2C (T3.1): Likeness-Grounded Nano Banana 3 Reference Crop Selection
# ============================================================================


def _format_likeness_reason(
    *,
    is_exemplar: bool,
    assignment_state: str,
    captured_year: int | None,
    target_year: int | None,
    eye_sharpness: float | None,
    quality_score: float,
) -> str:
    parts: list[str] = []
    if is_exemplar:
        parts.append("Pinned exemplar")
    elif assignment_state == "user_confirmed":
        parts.append("Confirmed likeness")
    else:
        parts.append("Assigned likeness")

    if captured_year is not None and target_year is not None:
        diff = abs(captured_year - target_year)
        if diff == 0:
            parts.append(f"same year ({captured_year})")
        else:
            parts.append(f"age-matched (Δ{diff}y, {captured_year})")
    elif captured_year is not None:
        parts.append(f"year {captured_year}")

    if eye_sharpness is not None:
        parts.append(f"sharp open eyes ({eye_sharpness:.1f})")
    else:
        parts.append(f"open eyes (quality {quality_score:.2f})")
    return ", ".join(parts)


def select_likeness_references(
    conn: sqlite3.Connection,
    asset_ids: list[int],
    *,
    max_per_person: int = 3,
    max_total: int = 5,
) -> list[LikenessReferenceOut]:
    """Select sharpest non-blinking age-matched face crops for confirmed/assigned people in asset_ids."""
    if not asset_ids or max_per_person <= 0 or max_total <= 0:
        return []

    unique_asset_ids = list(dict.fromkeys(int(aid) for aid in asset_ids))
    asset_id_set = set(unique_asset_ids)
    ph = ",".join("?" for _ in unique_asset_ids)

    # 1. Discover confirmed/auto-assigned people/pets appearing in the target asset(s)
    subject_rows = conn.execute(
        f"""
        SELECT
            fd.person_id,
            p.display_name AS person_name,
            a.captured_year,
            fd.assignment_state
        FROM face_detections fd
        JOIN people p ON p.id = fd.person_id
        JOIN assets a ON a.id = fd.asset_id
        WHERE fd.asset_id IN ({ph})
          AND fd.person_id IS NOT NULL
          AND fd.assignment_state IN ('user_confirmed', 'auto_assigned')
          AND p.merged_into_person_id IS NULL
          AND p.is_hidden = 0
        ORDER BY fd.person_id ASC, fd.id ASC
        """,
        unique_asset_ids,
    ).fetchall()

    if not subject_rows:
        return []

    # Aggregate target years & appearance weight per person
    person_years: dict[int, list[int]] = {}
    person_names: dict[int, str] = {}
    person_confirmed_hits: dict[int, int] = {}
    for sr in subject_rows:
        pid = int(sr["person_id"])
        person_names[pid] = str(sr["person_name"])
        if sr["captured_year"] is not None:
            person_years.setdefault(pid, []).append(int(sr["captured_year"]))
        else:
            person_years.setdefault(pid, [])
        if sr["assignment_state"] == "user_confirmed":
            person_confirmed_hits[pid] = person_confirmed_hits.get(pid, 0) + 1

    ordered_person_ids = sorted(
        person_names.keys(),
        key=lambda pid: (
            -len(person_years[pid]),
            -person_confirmed_hits.get(pid, 0),
            pid,
        ),
    )

    # 2. For each person, rank non-blinking age-matched sharp face crops
    per_person_refs: list[list[LikenessReferenceOut]] = []
    for pid in ordered_person_ids:
        years = sorted(person_years.get(pid, []))
        target_year = years[len(years) // 2] if years else None

        cand_rows = conn.execute(
            """
            SELECT
                fd.id AS face_id,
                fd.asset_id,
                fd.person_id,
                p.display_name AS person_name,
                fd.assignment_state,
                fd.is_exemplar,
                fd.quality_score,
                fd.eye_sharpness,
                fd.ear_min,
                fd.is_blinking,
                a.captured_year
            FROM face_detections fd
            JOIN people p ON p.id = fd.person_id
            JOIN assets a ON a.id = fd.asset_id
            WHERE fd.person_id = ?
              AND fd.assignment_state IN ('user_confirmed', 'auto_assigned')
              AND a.status = 'active'
              AND COALESCE(fd.is_blinking, 0) = 0
              AND (fd.ear_min IS NULL OR fd.ear_min >= 0.20)
            """,
            (pid,),
        ).fetchall()

        if not cand_rows:
            continue

        external = [r for r in cand_rows if int(r["asset_id"]) not in asset_id_set]
        pool = external if external else list(cand_rows)

        def _rank_key(
            r: sqlite3.Row,
            *,
            _target_year: int | None = target_year,
        ) -> tuple[int, float, int, int, int, float, int]:
            cand_year = int(r["captured_year"]) if r["captured_year"] is not None else None
            if _target_year is not None and cand_year is not None:
                year_diff = abs(cand_year - _target_year)
            else:
                year_diff = 5
            era_bucket = year_diff // 3
            eye_sharp = r["eye_sharpness"]
            quality = float(r["quality_score"])
            sharp_metric = float(eye_sharp) if eye_sharp is not None else quality * 100.0
            confirmed_rank = 0 if str(r["assignment_state"]) == "user_confirmed" else 1
            exemplar_rank = 0 if bool(r["is_exemplar"]) else 1
            return (
                era_bucket,
                -sharp_metric,
                year_diff,
                confirmed_rank,
                exemplar_rank,
                -quality,
                int(r["face_id"]),
            )

        ranked = sorted(pool, key=_rank_key)
        chosen: list[LikenessReferenceOut] = []
        seen_assets: set[int] = set()
        for r in ranked:
            aid = int(r["asset_id"])
            if aid in seen_assets:
                continue
            seen_assets.add(aid)
            fid = int(r["face_id"])
            cand_year = int(r["captured_year"]) if r["captured_year"] is not None else None
            eye_sharp = float(r["eye_sharpness"]) if r["eye_sharpness"] is not None else None
            chosen.append(
                LikenessReferenceOut(
                    face_id=fid,
                    person_id=pid,
                    person_name=str(r["person_name"]),
                    crop_url=f"/media/face/{fid}",
                    captured_year=cand_year,
                    eye_sharpness=eye_sharp,
                    reason=_format_likeness_reason(
                        is_exemplar=bool(r["is_exemplar"]),
                        assignment_state=str(r["assignment_state"]),
                        captured_year=cand_year,
                        target_year=target_year,
                        eye_sharpness=eye_sharp,
                        quality_score=float(r["quality_score"]),
                    ),
                )
            )
            if len(chosen) >= max_per_person:
                break

        if chosen:
            per_person_refs.append(chosen)

    # 3. Round-robin across detected people so every subject in a group shot gets coverage
    result: list[LikenessReferenceOut] = []
    round_idx = 0
    while len(result) < max_total:
        progressed = False
        for bucket in per_person_refs:
            if round_idx < len(bucket):
                result.append(bucket[round_idx])
                progressed = True
                if len(result) >= max_total:
                    break
        if not progressed:
            break
        round_idx += 1

    return result


def resolve_likeness_references_by_face_ids(
    conn: sqlite3.Connection,
    face_ids: list[int],
) -> list[LikenessReferenceOut]:
    """Hydrate explicit user-selected reference_face_ids into LikenessReferenceOut items."""
    if not face_ids:
        return []
    unique_fids = list(dict.fromkeys(int(fid) for fid in face_ids))
    ph = ",".join("?" for _ in unique_fids)
    rows = conn.execute(
        f"""
        SELECT
            fd.id AS face_id,
            fd.person_id,
            COALESCE(p.display_name, 'Unassigned') AS person_name,
            fd.eye_sharpness,
            a.captured_year
        FROM face_detections fd
        LEFT JOIN people p ON p.id = fd.person_id
        JOIN assets a ON a.id = fd.asset_id
        WHERE fd.id IN ({ph})
        """,
        unique_fids,
    ).fetchall()
    by_id = {int(r["face_id"]): r for r in rows}
    resolved: list[LikenessReferenceOut] = []
    for fid in unique_fids:
        r = by_id.get(fid)
        if r is None:
            continue
        resolved.append(
            LikenessReferenceOut(
                face_id=fid,
                person_id=int(r["person_id"]) if r["person_id"] is not None else 0,
                person_name=str(r["person_name"]),
                crop_url=f"/media/face/{fid}",
                captured_year=int(r["captured_year"]) if r["captured_year"] is not None else None,
                eye_sharpness=(
                    float(r["eye_sharpness"]) if r["eye_sharpness"] is not None else None
                ),
                reason="User-selected likeness reference",
            )
        )
    return resolved
