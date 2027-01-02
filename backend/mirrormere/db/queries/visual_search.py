"""512-d image-native visual embeddings (vec_image_embeddings), NumPy BLAS cache & Find Visually Similar."""

from __future__ import annotations

import ctypes
import glob
import os
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Collection
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

import numpy as np

from mirrormere.db.queries.assets import row_to_summary, v5_media_select_clause
from mirrormere.models import SimilarAssetOut, SimilarAssetsResponse

VISUAL_EMBEDDING_DIM = 512
VISUAL_EMBEDDING_BYTES = VISUAL_EMBEDDING_DIM * 4
VISUAL_BLAS_CACHE_THRESHOLD = 5_000
_VISUAL_CACHE_MAX_DBS = 2
_VISUAL_EMBEDDING_REV_KEY = "visual_embedding_revision"
_SGEMV_CHUNK_ROWS = 8_192


@dataclass(slots=True)
class _VisualVectorCacheEntry:
    stamp: tuple[int, int]  # (visual_embedding_revision, row_count)
    asset_ids: np.ndarray  # int64[N], sorted by (captured_year ASC, asset_id ASC)
    asset_id_to_idx: dict[int, int]  # asset_id -> row index in arrays
    embeddings: np.ndarray  # float16[N, 512], L2-normalized, C-contiguous
    library_ids: np.ndarray  # int64[N]
    captured_years: np.ndarray  # int32[N], sorted ascending for zero-copy BETWEEN slices
    media_types: np.ndarray  # int16[N] dictionary-encoded media_type
    media_type_vocab: dict[str, int]


_VISUAL_VEC_CACHE_LOCK = threading.RLock()
_VISUAL_VEC_CACHE: OrderedDict[str, _VisualVectorCacheEntry] = OrderedDict()
_VISUAL_VEC_LOAD_LOCKS: dict[str, threading.Lock] = {}
_VISUAL_LOCAL_WRITE_GEN: int = 0
_VISUAL_BLAS_THREADS_CONFIGURED: bool = False


def _configure_blas_threads_once() -> None:
    """Cap OpenBLAS worker threads to avoid 24-thread futex tail stalls on compact SGEMV calls."""
    global _VISUAL_BLAS_THREADS_CONFIGURED
    if _VISUAL_BLAS_THREADS_CONFIGURED:
        return
    _VISUAL_BLAS_THREADS_CONFIGURED = True
    target_threads = min(8, max(2, (os.cpu_count() or 4) // 2))
    try:
        np_dir = os.path.dirname(np.__file__)
        libs = glob.glob(os.path.join(np_dir, "..", "numpy.libs", "*openblas*.so*"))
        if not libs:
            return
        lib = ctypes.CDLL(libs[0])
        for sym in (
            "scipy_openblas_set_num_threads64_",
            "scipy_openblas_set_num_threads_64_",
            "openblas_set_num_threads",
        ):
            fn = getattr(lib, sym, None)
            if fn is not None:
                fn.argtypes = [ctypes.c_int]
                fn(int(target_threads))
                return
    except Exception:
        return


def clear_visual_vector_cache() -> None:
    """Clear the bounded in-memory NumPy visual vector cache."""
    with _VISUAL_VEC_CACHE_LOCK:
        _VISUAL_VEC_CACHE.clear()


def _bump_visual_local_write_gen() -> None:
    global _VISUAL_LOCAL_WRITE_GEN
    with _VISUAL_VEC_CACHE_LOCK:
        _VISUAL_LOCAL_WRITE_GEN += 1


def _get_db_cache_key(conn: sqlite3.Connection) -> str:
    rows = conn.execute("PRAGMA database_list").fetchall()
    for row in rows:
        if row["name"] == "main":
            file_path = str(row["file"] or "")
            if file_path:
                return file_path
    return f":memory:{id(conn)}"


def _get_visual_vec_row_count(conn: sqlite3.Connection) -> int:
    try:
        return int(conn.execute("SELECT COUNT(*) FROM vec_image_embeddings_rowids").fetchone()[0])
    except sqlite3.OperationalError:
        return int(conn.execute("SELECT COUNT(*) FROM vec_image_embeddings").fetchone()[0])


def get_visual_embedding_revision(conn: sqlite3.Connection) -> int:
    """Read the explicit monotonic visual_embedding_revision from app_settings."""
    try:
        row = conn.execute(
            "SELECT value_json FROM app_settings WHERE key = ?",
            (_VISUAL_EMBEDDING_REV_KEY,),
        ).fetchone()
    except sqlite3.OperationalError:
        return 0
    if row is None or row[0] is None:
        return 0
    try:
        return int(str(row[0]).strip().strip('"'))
    except ValueError:
        return 0


def bump_visual_embedding_revision(conn: sqlite3.Connection) -> int:
    """Atomically increment visual_embedding_revision in app_settings and local write gen."""
    next_rev = get_visual_embedding_revision(conn) + 1
    with suppress(sqlite3.OperationalError):
        conn.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_at)
            VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            """,
            (_VISUAL_EMBEDDING_REV_KEY, str(next_rev)),
        )
    _bump_visual_local_write_gen()
    return next_rev


def delete_image_embeddings(conn: sqlite3.Connection, asset_ids: Collection[int]) -> None:
    """Delete matching rows from vec_image_embeddings and bump visual_embedding_revision."""
    unique_ids = [int(aid) for aid in dict.fromkeys(asset_ids)]
    if not unique_ids:
        return
    for start in range(0, len(unique_ids), 900):
        chunk = unique_ids[start : start + 900]
        ph = ",".join("?" for _ in chunk)
        try:
            conn.execute(f"DELETE FROM vec_image_embeddings WHERE asset_id IN ({ph})", chunk)
        except sqlite3.OperationalError:
            return
    bump_visual_embedding_revision(conn)


def _chunked_dot_f16(
    embs_f16: np.ndarray,
    q_f32: np.ndarray,
    *,
    chunk_rows: int = _SGEMV_CHUNK_ROWS,
) -> np.ndarray:
    """Compute float32 cosine dot products over a float16 matrix using bounded transient RAM."""
    n = embs_f16.shape[0]
    if n == 0:
        return np.empty(0, dtype=np.float32)
    if n <= chunk_rows:
        return embs_f16.astype(np.float32, copy=False) @ q_f32
    out = np.empty(n, dtype=np.float32)
    buf = np.empty((chunk_rows, embs_f16.shape[1]), dtype=np.float32)
    for start in range(0, n, chunk_rows):
        end = min(start + chunk_rows, n)
        if end - start == chunk_rows:
            np.copyto(buf, embs_f16[start:end], casting="unsafe")
            np.matmul(buf, q_f32, out=out[start:end])
        else:
            sub = embs_f16[start:end].astype(np.float32, copy=False)
            np.matmul(sub, q_f32, out=out[start:end])
    return out


def _normalize_visual_vector(vector_bytes: bytes) -> tuple[np.ndarray, bytes]:
    if len(vector_bytes) != VISUAL_EMBEDDING_BYTES:
        raise ValueError(
            f"Expected {VISUAL_EMBEDDING_BYTES} bytes ({VISUAL_EMBEDDING_DIM} float32), "
            f"got {len(vector_bytes)}"
        )
    vec = np.frombuffer(vector_bytes, dtype=np.float32).copy()
    norm = float(np.linalg.norm(vec))
    if norm > 0.0:
        vec /= np.float32(norm)
    return vec, vec.astype(np.float32, copy=False).tobytes()


def _load_visual_cache_entry(
    conn: sqlite3.Connection,
    stamp: tuple[int, int],
) -> _VisualVectorCacheEntry:
    rows = conn.execute(
        """
        SELECT asset_id, embedding, library_id, captured_year, media_type
        FROM vec_image_embeddings
        ORDER BY captured_year ASC, asset_id ASC
        """
    ).fetchall()
    n = len(rows)
    if n == 0:
        return _VisualVectorCacheEntry(
            stamp=stamp,
            asset_ids=np.empty(0, dtype=np.int64),
            asset_id_to_idx={},
            embeddings=np.empty((0, VISUAL_EMBEDDING_DIM), dtype=np.float16),
            library_ids=np.empty(0, dtype=np.int64),
            captured_years=np.empty(0, dtype=np.int32),
            media_types=np.empty(0, dtype=np.int16),
            media_type_vocab={},
        )

    asset_ids = np.empty(n, dtype=np.int64)
    asset_id_to_idx: dict[int, int] = {}
    embeddings = np.empty((n, VISUAL_EMBEDDING_DIM), dtype=np.float16)
    library_ids = np.empty(n, dtype=np.int64)
    captured_years = np.empty(n, dtype=np.int32)
    media_types = np.empty(n, dtype=np.int16)
    vocab: dict[str, int] = {}

    for idx, row in enumerate(rows):
        aid = int(row[0])
        asset_ids[idx] = aid
        asset_id_to_idx[aid] = idx
        vec = np.frombuffer(row[1], dtype=np.float32)
        if vec.shape[0] == VISUAL_EMBEDDING_DIM:
            norm = float(np.linalg.norm(vec))
            if norm > 0.0:
                embeddings[idx] = (vec / np.float32(norm)).astype(np.float16)
            else:
                embeddings[idx] = 0.0
        else:
            embeddings[idx] = 0.0
        library_ids[idx] = int(row[2]) if row[2] is not None else 0
        captured_years[idx] = int(row[3]) if row[3] is not None else 0
        mt = str(row[4] or "")
        mt_id = vocab.get(mt)
        if mt_id is None:
            mt_id = len(vocab)
            vocab[mt] = mt_id
        media_types[idx] = mt_id

    return _VisualVectorCacheEntry(
        stamp=stamp,
        asset_ids=asset_ids,
        asset_id_to_idx=asset_id_to_idx,
        embeddings=np.ascontiguousarray(embeddings, dtype=np.float16),
        library_ids=library_ids,
        captured_years=captured_years,
        media_types=media_types,
        media_type_vocab=vocab,
    )


def _get_visual_blas_cache_entry(
    conn: sqlite3.Connection,
    *,
    threshold: int | None = None,
) -> _VisualVectorCacheEntry | None:
    """Return an up-to-date float16 NumPy BLAS cache entry with singleflight reload protection."""
    effective_threshold = VISUAL_BLAS_CACHE_THRESHOLD if threshold is None else threshold
    row_count = _get_visual_vec_row_count(conn)
    if row_count <= effective_threshold:
        return None

    db_key = _get_db_cache_key(conn)
    emb_rev = get_visual_embedding_revision(conn)
    stamp = (emb_rev, row_count)
    with _VISUAL_VEC_CACHE_LOCK:
        cached = _VISUAL_VEC_CACHE.get(db_key)
        if cached is not None and cached.stamp == stamp:
            _VISUAL_VEC_CACHE.move_to_end(db_key)
            return cached
        load_lock = _VISUAL_VEC_LOAD_LOCKS.get(db_key)
        if load_lock is None:
            load_lock = threading.Lock()
            _VISUAL_VEC_LOAD_LOCKS[db_key] = load_lock

    with load_lock:
        fresh_row_count = _get_visual_vec_row_count(conn)
        if fresh_row_count <= effective_threshold:
            return None
        fresh_stamp = (get_visual_embedding_revision(conn), fresh_row_count)
        with _VISUAL_VEC_CACHE_LOCK:
            cached = _VISUAL_VEC_CACHE.get(db_key)
            if cached is not None and cached.stamp == fresh_stamp:
                _VISUAL_VEC_CACHE.move_to_end(db_key)
                return cached

        entry = _load_visual_cache_entry(conn, fresh_stamp)
        _configure_blas_threads_once()
        with _VISUAL_VEC_CACHE_LOCK:
            _VISUAL_VEC_CACHE[db_key] = entry
            _VISUAL_VEC_CACHE.move_to_end(db_key)
            while len(_VISUAL_VEC_CACHE) > _VISUAL_CACHE_MAX_DBS:
                _VISUAL_VEC_CACHE.popitem(last=False)
        return entry


def _visual_blas_top_k(
    entry: _VisualVectorCacheEntry,
    query_unit: np.ndarray,
    *,
    top_k: int = 250,
    library_id: int | None = None,
    year_min: int | None = None,
    year_max: int | None = None,
    media_type: str | None = None,
    allowed_asset_ids: Collection[int] | None = None,
) -> list[tuple[int, float]]:
    """Compute cosine similarity top-k via chunked float16->float32 SGEMV + pre-topK masking."""
    n = entry.asset_ids.shape[0]
    if n == 0 or top_k <= 0:
        return []

    lo = (
        int(np.searchsorted(entry.captured_years, year_min, side="left"))
        if year_min is not None
        else 0
    )
    hi = (
        int(np.searchsorted(entry.captured_years, year_max, side="right"))
        if year_max is not None
        else n
    )
    if lo >= hi:
        return []

    mt_id: int | None = None
    if media_type is not None and media_type.strip():
        mt_id = entry.media_type_vocab.get(media_type.strip())
        if mt_id is None:
            return []

    if allowed_asset_ids is not None:
        if len(allowed_asset_ids) == 0:
            return []
        slice_len = hi - lo
        if len(allowed_asset_ids) * 8 <= slice_len:
            idx_map = entry.asset_id_to_idx
            libs = entry.library_ids
            mts = entry.media_types
            matched_indices: list[int] = []
            for aid in allowed_asset_ids:
                idx = idx_map.get(int(aid))
                if idx is None or idx < lo or idx >= hi:
                    continue
                if library_id is not None and int(libs[idx]) != library_id:
                    continue
                if mt_id is not None and int(mts[idx]) != mt_id:
                    continue
                matched_indices.append(idx)
            if not matched_indices:
                return []
            valid_global = np.asarray(matched_indices, dtype=np.int64)
            sims_valid = _chunked_dot_f16(entry.embeddings[valid_global], query_unit)
            valid_count = sims_valid.shape[0]
            k_eff = min(top_k, valid_count)
            if k_eff < valid_count:
                local_idx = np.argpartition(sims_valid, -k_eff)[-k_eff:]
            else:
                local_idx = np.arange(valid_count)
            order = local_idx[np.argsort(-sims_valid[local_idx], kind="stable")]
            return [
                (int(entry.asset_ids[valid_global[i]]), max(0.0, min(1.0, float(sims_valid[i]))))
                for i in order
            ]

    sub_ids = entry.asset_ids[lo:hi]
    sub_embs = entry.embeddings[lo:hi]
    sub_libs = entry.library_ids[lo:hi]
    sub_mts = entry.media_types[lo:hi]

    mask: np.ndarray | None = None
    if library_id is not None:
        mask = sub_libs == library_id
    if mt_id is not None:
        mt_mask = sub_mts == mt_id
        mask = mt_mask if mask is None else (mask & mt_mask)
    if allowed_asset_ids is not None:
        allowed_arr = np.fromiter(
            (int(a) for a in allowed_asset_ids),
            dtype=np.int64,
            count=len(allowed_asset_ids),
        )
        allowed_mask = np.isin(sub_ids, allowed_arr)
        mask = allowed_mask if mask is None else (mask & allowed_mask)

    if mask is None:
        sims = _chunked_dot_f16(sub_embs, query_unit)
        valid_count = sims.shape[0]
        if valid_count == 0:
            return []
        k_eff = min(top_k, valid_count)
        if k_eff < valid_count:
            cand_idx = np.argpartition(sims, -k_eff)[-k_eff:]
        else:
            cand_idx = np.arange(valid_count)
        order = cand_idx[np.argsort(-sims[cand_idx], kind="stable")]
        return [(int(sub_ids[i]), max(0.0, min(1.0, float(sims[i])))) for i in order]

    valid_idx = np.flatnonzero(mask)
    valid_count = valid_idx.shape[0]
    if valid_count == 0:
        return []

    if valid_count < int(sub_embs.shape[0] * 0.55):
        sims_valid = _chunked_dot_f16(sub_embs[valid_idx], query_unit)
        k_eff = min(top_k, valid_count)
        if k_eff < valid_count:
            local_idx = np.argpartition(sims_valid, -k_eff)[-k_eff:]
        else:
            local_idx = np.arange(valid_count)
        order = local_idx[np.argsort(-sims_valid[local_idx], kind="stable")]
        return [
            (int(sub_ids[valid_idx[i]]), max(0.0, min(1.0, float(sims_valid[i])))) for i in order
        ]

    sims = _chunked_dot_f16(sub_embs, query_unit)
    sims[~mask] = -2.0
    k_eff = min(top_k, valid_count)
    if k_eff < sims.shape[0]:
        cand_idx = np.argpartition(sims, -k_eff)[-k_eff:]
    else:
        cand_idx = np.arange(sims.shape[0])
    order = cand_idx[np.argsort(-sims[cand_idx], kind="stable")]
    return [
        (int(sub_ids[i]), max(0.0, min(1.0, float(sims[i])))) for i in order if sims[i] > -1.5
    ]


def upsert_image_embedding(
    conn: sqlite3.Connection,
    *,
    asset_id: int,
    model_id: str,
    vector_bytes: bytes,
    captured_year: int,
    library_id: int,
    media_type: str = "photo",
    aesthetic_score: float | None = None,
    clutter_score: float | None = None,
    is_clutter_candidate: bool = False,
) -> None:
    """Atomically upsert a 512-d visual embedding into vec_image_embeddings and update asset scores."""
    _, norm_bytes = _normalize_visual_vector(vector_bytes)

    # vec0 upsert discipline: DELETE then INSERT inside the same transaction
    conn.execute("DELETE FROM vec_image_embeddings WHERE asset_id = ?", (asset_id,))
    conn.execute(
        """
        INSERT INTO vec_image_embeddings (
            asset_id, library_id, captured_year, media_type, embedding
        )
        VALUES (?, ?, ?, ?, ?)
        """,
        (asset_id, int(library_id), int(captured_year), str(media_type), norm_bytes),
    )

    conn.execute(
        """
        UPDATE assets
        SET aesthetic_score = COALESCE(?, aesthetic_score),
            clutter_score = COALESCE(?, clutter_score),
            is_clutter_candidate = ?,
            visual_embedded_model = ?,
            visual_embedded_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (
            float(aesthetic_score) if aesthetic_score is not None else None,
            float(clutter_score) if clutter_score is not None else None,
            1 if is_clutter_candidate else 0,
            str(model_id),
            asset_id,
        ),
    )
    bump_visual_embedding_revision(conn)


def _search_visual_allowed_subset(
    conn: sqlite3.Connection,
    q_unit: np.ndarray,
    allowed_asset_ids: Collection[int],
    *,
    top_k: int,
    library_id: int | None,
    year_min: int | None,
    year_max: int | None,
    media_type: str | None,
) -> list[tuple[int, float]]:
    """Exact pre-filtered visual cosine top-k over an explicit allowed_asset_ids set (zero starvation)."""
    unique_ids = [int(aid) for aid in dict.fromkeys(allowed_asset_ids)]
    if not unique_ids or top_k <= 0:
        return []
    clean_mt = media_type.strip() if (media_type is not None and media_type.strip()) else None
    matched_ids: list[int] = []
    matched_vecs: list[np.ndarray] = []

    for start in range(0, len(unique_ids), 900):
        chunk = unique_ids[start : start + 900]
        ph = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT asset_id, embedding, library_id, captured_year, media_type
            FROM vec_image_embeddings
            WHERE asset_id IN ({ph})
            """,
            chunk,
        ).fetchall()
        for r in rows:
            if library_id is not None and int(r["library_id"] or 0) != library_id:
                continue
            cy = int(r["captured_year"] or 0)
            if year_min is not None and cy < year_min:
                continue
            if year_max is not None and cy > year_max:
                continue
            if clean_mt is not None and str(r["media_type"] or "") != clean_mt:
                continue
            vec = np.frombuffer(r["embedding"], dtype=np.float32)
            if vec.shape[0] != VISUAL_EMBEDDING_DIM:
                continue
            norm = float(np.linalg.norm(vec))
            if norm <= 0.0:
                continue
            matched_ids.append(int(r["asset_id"]))
            matched_vecs.append(vec / np.float32(norm))

    if not matched_ids:
        return []
    mat = np.vstack(matched_vecs).astype(np.float32, copy=False)
    sims = mat @ q_unit
    n = sims.shape[0]
    k_eff = min(top_k, n)
    cand_idx = np.argpartition(sims, -k_eff)[-k_eff:] if k_eff < n else np.arange(n)
    order = cand_idx[np.argsort(-sims[cand_idx], kind="stable")]
    return [(matched_ids[int(i)], max(0.0, min(1.0, float(sims[i])))) for i in order]


def search_visual_embeddings(
    conn: sqlite3.Connection,
    query_vector_bytes: bytes,
    *,
    top_k: int = 250,
    year_min: int | None = None,
    year_max: int | None = None,
    library_id: int | None = None,
    media_type: str | None = None,
    blas_threshold: int | None = None,
    allowed_asset_ids: Collection[int] | None = None,
) -> list[tuple[int, float]]:
    """Return top-k (asset_id, cosine_similarity) hits from vec_image_embeddings (BLAS >5k or vec0 <=5k)."""
    clamped_k = max(1, min(int(top_k), 2000))
    q_unit, norm_bytes = _normalize_visual_vector(query_vector_bytes)
    if float(np.linalg.norm(q_unit)) == 0.0:
        return []

    if allowed_asset_ids is not None and len(allowed_asset_ids) == 0:
        return []

    blas_entry = _get_visual_blas_cache_entry(conn, threshold=blas_threshold)
    if blas_entry is not None:
        return _visual_blas_top_k(
            blas_entry,
            q_unit,
            top_k=clamped_k,
            library_id=library_id,
            year_min=year_min,
            year_max=year_max,
            media_type=media_type,
            allowed_asset_ids=allowed_asset_ids,
        )

    if allowed_asset_ids is not None:
        return _search_visual_allowed_subset(
            conn,
            q_unit,
            allowed_asset_ids,
            top_k=clamped_k,
            library_id=library_id,
            year_min=year_min,
            year_max=year_max,
            media_type=media_type,
        )

    clauses: list[str] = ["embedding MATCH ?", "k = ?"]
    params: list[Any] = [norm_bytes, clamped_k]
    if library_id is not None:
        clauses.append("library_id = ?")
        params.append(int(library_id))
    if media_type is not None and media_type.strip():
        clauses.append("media_type = ?")
        params.append(media_type.strip())
    if year_min is not None and year_max is not None:
        clauses.append("captured_year BETWEEN ? AND ?")
        params.extend([int(year_min), int(year_max)])
    elif year_min is not None:
        clauses.append("captured_year >= ?")
        params.append(int(year_min))
    elif year_max is not None:
        clauses.append("captured_year <= ?")
        params.append(int(year_max))

    rows = conn.execute(
        f"""
        SELECT asset_id, distance
        FROM vec_image_embeddings
        WHERE {' AND '.join(clauses)}
        ORDER BY distance
        """,
        params,
    ).fetchall()
    return [
        (int(r["asset_id"]), max(0.0, min(1.0, 1.0 - float(r["distance"]))))
        for r in rows
    ]


_SIMILAR_ASSET_SELECT = """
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


def find_visually_similar(
    conn: sqlite3.Connection,
    asset_id: int,
    *,
    limit: int = 50,
    exclude_same_day: bool = False,
    library_id: int | None = None,
    blas_threshold: int | None = None,
) -> SimilarAssetsResponse:
    """Find visually similar active photos via exact 512-d cosine similarity (<12 ms)."""
    t0 = time.perf_counter()
    clamped_limit = max(1, min(int(limit), 200))

    src_asset = conn.execute(
        "SELECT id, captured_year, captured_month, captured_day FROM assets WHERE id = ?",
        (asset_id,),
    ).fetchone()
    if src_asset is None:
        return SimilarAssetsResponse(
            source_asset_id=asset_id,
            items=[],
            query_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )

    blas_entry = _get_visual_blas_cache_entry(conn, threshold=blas_threshold)
    source_vec_bytes: bytes | None = None
    if blas_entry is not None:
        src_idx = blas_entry.asset_id_to_idx.get(asset_id)
        if src_idx is not None:
            source_vec_bytes = blas_entry.embeddings[src_idx].astype(np.float32).tobytes()

    if source_vec_bytes is None:
        vec_row = conn.execute(
            "SELECT embedding FROM vec_image_embeddings WHERE asset_id = ?",
            (asset_id,),
        ).fetchone()
        if vec_row is None or vec_row["embedding"] is None:
            return SimilarAssetsResponse(
                source_asset_id=asset_id,
                items=[],
                query_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            )
        source_vec_bytes = bytes(vec_row["embedding"])

    candidate_k = (
        max(clamped_limit * 5 + 25, 250) if exclude_same_day else max(clamped_limit + 25, 80)
    )
    hits = search_visual_embeddings(
        conn,
        source_vec_bytes,
        top_k=candidate_k,
        library_id=library_id,
        blas_threshold=blas_threshold,
    )

    filtered_hits = [(aid, sim) for aid, sim in hits if aid != asset_id]
    if not filtered_hits:
        return SimilarAssetsResponse(
            source_asset_id=asset_id,
            items=[],
            query_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )

    hit_ids = [aid for aid, _ in filtered_hits]
    placeholders = ",".join("?" for _ in hit_ids)
    where_clauses = [
        f"a.id IN ({placeholders})",
        "a.status = 'active'",
        "a.primary_asset_id IS NULL",
    ]
    params: list[Any] = list(hit_ids)
    if exclude_same_day:
        where_clauses.append(
            "NOT (a.captured_year = ? AND a.captured_month = ? AND a.captured_day = ?)"
        )
        params.extend(
            [
                int(src_asset["captured_year"]),
                int(src_asset["captured_month"]),
                int(src_asset["captured_day"]),
            ]
        )

    v5_select_sql = v5_media_select_clause(conn)
    rows = conn.execute(
        f"""
        SELECT {_SIMILAR_ASSET_SELECT}, {v5_select_sql}
        FROM assets a
        LEFT JOIN burst_groups bg ON bg.id = a.burst_group_id
        LEFT JOIN asset_locations l ON l.asset_id = a.id
        LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
        WHERE {' AND '.join(where_clauses)}
        """,
        params,
    ).fetchall()
    row_by_id = {int(r["id"]): r for r in rows}

    items: list[SimilarAssetOut] = []
    for aid, sim in filtered_hits:
        row = row_by_id.get(aid)
        if row is None:
            continue
        summary = row_to_summary(row)
        items.append(
            SimilarAssetOut(
                **summary.model_dump(),
                similarity=round(float(sim), 6),
            )
        )
        if len(items) >= clamped_limit:
            break

    return SimilarAssetsResponse(
        source_asset_id=asset_id,
        items=items,
        query_ms=round((time.perf_counter() - t0) * 1000.0, 2),
    )
