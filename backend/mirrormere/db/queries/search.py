"""Hybrid semantic (sqlite-vec + NumPy BLAS cache) + keyword (FTS5) RRF search and facets."""

from __future__ import annotations

import base64
import ctypes
import glob
import json
import os
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Collection
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

import numpy as np

from mirrormere.db.queries.assets import (
    row_to_summary,
    sanitize_fts_query,
    v5_media_select_clause,
)
from mirrormere.db.queries.video_intel import (
    find_transcript_match_timestamp,
    search_video_keyframes,
)
from mirrormere.db.queries.visual_search import (
    VISUAL_EMBEDDING_DIM,
    search_visual_embeddings,
)
from mirrormere.models import (
    SearchFacetsResponse,
    SearchMode,
    SearchResponse,
    SearchResultItem,
)

_RRF_CANDIDATE_LIMIT = 250
BLAS_CACHE_THRESHOLD = 5_000
_VECTOR_CACHE_MAX_DBS = 2
_EMBEDDING_DIM = 384
_TEXT_EMBEDDING_REV_KEY = "text_embedding_revision"
_SGEMV_CHUNK_ROWS = 8_192
_QUERY_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_QUERY_POSSESSIVE_RE = re.compile(r"(\w)['’]s\b", re.IGNORECASE | re.UNICODE)


def _build_snippet(row: sqlite3.Row, query_tokens: list[str]) -> str | None:
    """Build a compact highlighted snippet on the final page rows without per-hit FTS5 snippet scans."""
    if not query_tokens:
        return None
    candidates = (
        row["doc_vlm_description"],
        row["doc_title_caption"],
        row["doc_transcript_text"],
        row["doc_location_text"],
        row["doc_tags_text"],
        row["doc_ocr_text"],
    )
    pattern = re.compile(
        r"\b(" + "|".join(re.escape(tok) for tok in query_tokens[:8]) + r"[^\W_]*)",
        re.IGNORECASE | re.UNICODE,
    )
    best_text = ""
    for cand in candidates:
        if cand and pattern.search(str(cand)):
            best_text = str(cand).strip()
            break
    if not best_text:
        for cand in candidates:
            if cand and str(cand).strip():
                best_text = str(cand).strip()
                break
    if not best_text:
        return None
    highlighted = pattern.sub(r"[\1]", best_text)
    if len(highlighted) > 160:
        highlighted = highlighted[:157].rstrip() + "..."
    return highlighted


@dataclass(slots=True)
class _VectorCacheEntry:
    stamp: tuple[int, int]  # (text_embedding_revision, row_count)
    asset_ids: np.ndarray  # int64[N], sorted by captured_year ASC
    asset_id_to_idx: dict[int, int]  # asset_id -> row index
    embeddings: np.ndarray  # float16[N, 384], L2-normalized, C-contiguous
    library_ids: np.ndarray  # int64[N]
    captured_years: np.ndarray  # int32[N], sorted ascending for zero-copy BETWEEN slices
    media_types: np.ndarray  # int16[N] dictionary-encoded media_type
    media_type_vocab: dict[str, int]


_VEC_CACHE_LOCK = threading.RLock()
_VEC_CACHE: OrderedDict[str, _VectorCacheEntry] = OrderedDict()
_VEC_LOAD_LOCKS: dict[str, threading.Lock] = {}
_LOCAL_WRITE_GEN: int = 0
_BLAS_THREADS_CONFIGURED: bool = False


def _configure_blas_threads_once() -> None:
    """Cap OpenBLAS worker threads to avoid 24-thread futex tail stalls on compact SGEMV calls."""
    global _BLAS_THREADS_CONFIGURED
    if _BLAS_THREADS_CONFIGURED:
        return
    _BLAS_THREADS_CONFIGURED = True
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


def clear_vector_cache() -> None:
    """Clear the bounded in-memory NumPy vector cache (useful in tests or low-RAM cleanup)."""
    with _VEC_CACHE_LOCK:
        _VEC_CACHE.clear()


def _bump_local_write_gen() -> None:
    global _LOCAL_WRITE_GEN
    with _VEC_CACHE_LOCK:
        _LOCAL_WRITE_GEN += 1


def _get_db_cache_key(conn: sqlite3.Connection) -> str:
    rows = conn.execute("PRAGMA database_list").fetchall()
    for row in rows:
        if row["name"] == "main":
            file_path = str(row["file"] or "")
            if file_path:
                return file_path
    return f":memory:{id(conn)}"


def _get_vec_row_count(conn: sqlite3.Connection) -> int:
    try:
        return int(conn.execute("SELECT COUNT(*) FROM vec_text_embeddings_rowids").fetchone()[0])
    except sqlite3.OperationalError:
        return int(conn.execute("SELECT COUNT(*) FROM vec_text_embeddings").fetchone()[0])


def get_text_embedding_revision(conn: sqlite3.Connection) -> int:
    """Read the explicit monotonic text_embedding_revision from app_settings."""
    try:
        row = conn.execute(
            "SELECT value_json FROM app_settings WHERE key = ?",
            (_TEXT_EMBEDDING_REV_KEY,),
        ).fetchone()
    except sqlite3.OperationalError:
        return 0
    if row is None or row[0] is None:
        return 0
    try:
        return int(str(row[0]).strip().strip('"'))
    except ValueError:
        return 0


def bump_text_embedding_revision(conn: sqlite3.Connection) -> int:
    """Atomically increment text_embedding_revision in app_settings and local write gen."""
    next_rev = get_text_embedding_revision(conn) + 1
    with suppress(sqlite3.OperationalError):
        conn.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_at)
            VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            """,
            (_TEXT_EMBEDDING_REV_KEY, str(next_rev)),
        )
    _bump_local_write_gen()
    return next_rev


def delete_text_embeddings(conn: sqlite3.Connection, asset_ids: Collection[int]) -> None:
    """Delete matching rows from vec_text_embeddings and bump text_embedding_revision."""
    unique_ids = [int(aid) for aid in dict.fromkeys(asset_ids)]
    if not unique_ids:
        return
    for start in range(0, len(unique_ids), 900):
        chunk = unique_ids[start : start + 900]
        ph = ",".join("?" for _ in chunk)
        try:
            conn.execute(f"DELETE FROM vec_text_embeddings WHERE asset_id IN ({ph})", chunk)
        except sqlite3.OperationalError:
            return
    bump_text_embedding_revision(conn)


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


def _load_vector_cache_entry(
    conn: sqlite3.Connection,
    stamp: tuple[int, int],
) -> _VectorCacheEntry:
    rows = conn.execute(
        """
        SELECT asset_id, embedding, library_id, captured_year, media_type
        FROM vec_text_embeddings
        ORDER BY captured_year ASC, asset_id ASC
        """
    ).fetchall()
    n = len(rows)
    if n == 0:
        return _VectorCacheEntry(
            stamp=stamp,
            asset_ids=np.empty(0, dtype=np.int64),
            asset_id_to_idx={},
            embeddings=np.empty((0, _EMBEDDING_DIM), dtype=np.float16),
            library_ids=np.empty(0, dtype=np.int64),
            captured_years=np.empty(0, dtype=np.int32),
            media_types=np.empty(0, dtype=np.int16),
            media_type_vocab={},
        )

    asset_ids = np.empty(n, dtype=np.int64)
    asset_id_to_idx: dict[int, int] = {}
    embeddings = np.empty((n, _EMBEDDING_DIM), dtype=np.float16)
    library_ids = np.empty(n, dtype=np.int64)
    captured_years = np.empty(n, dtype=np.int32)
    media_types = np.empty(n, dtype=np.int16)
    vocab: dict[str, int] = {}

    for idx, row in enumerate(rows):
        aid = int(row[0])
        asset_ids[idx] = aid
        asset_id_to_idx[aid] = idx
        emb_raw = row[1]
        vec = np.frombuffer(emb_raw, dtype=np.float32)
        if vec.shape[0] == _EMBEDDING_DIM:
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

    return _VectorCacheEntry(
        stamp=stamp,
        asset_ids=asset_ids,
        asset_id_to_idx=asset_id_to_idx,
        embeddings=np.ascontiguousarray(embeddings, dtype=np.float16),
        library_ids=library_ids,
        captured_years=captured_years,
        media_types=media_types,
        media_type_vocab=vocab,
    )


def _get_blas_cache_entry(
    conn: sqlite3.Connection,
    *,
    threshold: int | None = None,
) -> _VectorCacheEntry | None:
    """Return an up-to-date float16 NumPy BLAS cache entry with singleflight reload protection."""
    effective_threshold = BLAS_CACHE_THRESHOLD if threshold is None else threshold
    row_count = _get_vec_row_count(conn)
    if row_count <= effective_threshold:
        return None

    db_key = _get_db_cache_key(conn)
    emb_rev = get_text_embedding_revision(conn)
    stamp = (emb_rev, row_count)
    with _VEC_CACHE_LOCK:
        cached = _VEC_CACHE.get(db_key)
        if cached is not None and cached.stamp == stamp:
            _VEC_CACHE.move_to_end(db_key)
            return cached
        load_lock = _VEC_LOAD_LOCKS.get(db_key)
        if load_lock is None:
            load_lock = threading.Lock()
            _VEC_LOAD_LOCKS[db_key] = load_lock

    with load_lock:
        fresh_row_count = _get_vec_row_count(conn)
        if fresh_row_count <= effective_threshold:
            return None
        fresh_stamp = (get_text_embedding_revision(conn), fresh_row_count)
        with _VEC_CACHE_LOCK:
            cached = _VEC_CACHE.get(db_key)
            if cached is not None and cached.stamp == fresh_stamp:
                _VEC_CACHE.move_to_end(db_key)
                return cached

        entry = _load_vector_cache_entry(conn, fresh_stamp)
        _configure_blas_threads_once()
        with _VEC_CACHE_LOCK:
            _VEC_CACHE[db_key] = entry
            _VEC_CACHE.move_to_end(db_key)
            while len(_VEC_CACHE) > _VECTOR_CACHE_MAX_DBS:
                _VEC_CACHE.popitem(last=False)
        return entry


def _blas_top_k(
    entry: _VectorCacheEntry,
    query_vector: bytes,
    *,
    k: int = _RRF_CANDIDATE_LIMIT,
    library_id: int | None = None,
    year_min: int | None = None,
    year_max: int | None = None,
    media_type: str | None = None,
    allowed_asset_ids: Collection[int] | None = None,
) -> list[tuple[int, float, int]]:
    """Compute cosine top-k via chunked float16->float32 SGEMV + pre-topK masking (0 MiB VRAM).

    Returns list of (asset_id, cosine_distance, 1_based_rank).
    """
    n = entry.asset_ids.shape[0]
    if n == 0 or k <= 0:
        return []

    q_vec = np.frombuffer(query_vector, dtype=np.float32)
    if q_vec.shape[0] != _EMBEDDING_DIM:
        raise ValueError(f"Expected {_EMBEDDING_DIM}-d float32 query vector, got {q_vec.shape[0]}")
    q_norm_val = float(np.linalg.norm(q_vec))
    if q_norm_val == 0.0:
        return []
    q_unit = (q_vec / np.float32(q_norm_val)).astype(np.float32, copy=False)

    # Zero-copy contiguous slice for captured_year BETWEEN [year_min, year_max]
    lo = int(np.searchsorted(entry.captured_years, year_min, side="left")) if year_min is not None else 0
    hi = int(np.searchsorted(entry.captured_years, year_max, side="right")) if year_max is not None else n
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
            sims_valid = _chunked_dot_f16(entry.embeddings[valid_global], q_unit)
            valid_count = sims_valid.shape[0]
            top_k = min(k, valid_count)
            if top_k < valid_count:
                local_idx = np.argpartition(sims_valid, -top_k)[-top_k:]
            else:
                local_idx = np.arange(valid_count)
            order = local_idx[np.argsort(-sims_valid[local_idx], kind="stable")]
            return [
                (int(entry.asset_ids[valid_global[i]]), max(0.0, 1.0 - float(sims_valid[i])), rank)
                for rank, i in enumerate(order, start=1)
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
        sims = _chunked_dot_f16(sub_embs, q_unit)
        valid_count = sims.shape[0]
        if valid_count == 0:
            return []
        top_k = min(k, valid_count)
        if top_k < valid_count:
            cand_idx = np.argpartition(sims, -top_k)[-top_k:]
        else:
            cand_idx = np.arange(valid_count)
        order = cand_idx[np.argsort(-sims[cand_idx], kind="stable")]
        return [
            (int(sub_ids[i]), max(0.0, 1.0 - float(sims[i])), rank)
            for rank, i in enumerate(order, start=1)
        ]

    valid_idx = np.flatnonzero(mask)
    valid_count = valid_idx.shape[0]
    if valid_count == 0:
        return []

    if valid_count < int(sub_embs.shape[0] * 0.55):
        sims_valid = _chunked_dot_f16(sub_embs[valid_idx], q_unit)
        top_k = min(k, valid_count)
        if top_k < valid_count:
            local_idx = np.argpartition(sims_valid, -top_k)[-top_k:]
        else:
            local_idx = np.arange(valid_count)
        order = local_idx[np.argsort(-sims_valid[local_idx], kind="stable")]
        return [
            (int(sub_ids[valid_idx[i]]), max(0.0, 1.0 - float(sims_valid[i])), rank)
            for rank, i in enumerate(order, start=1)
        ]

    sims = _chunked_dot_f16(sub_embs, q_unit)
    sims[~mask] = -2.0
    top_k = min(k, valid_count)
    if top_k < sims.shape[0]:
        cand_idx = np.argpartition(sims, -top_k)[-top_k:]
    else:
        cand_idx = np.arange(sims.shape[0])
    order = cand_idx[np.argsort(-sims[cand_idx], kind="stable")]
    return [
        (int(sub_ids[i]), max(0.0, 1.0 - float(sims[i])), rank)
        for rank, i in enumerate(order, start=1)
        if sims[i] > -1.5
    ]


def _encode_offset_cursor(offset: int) -> str:
    payload = json.dumps({"o": int(offset)}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii")


def _decode_offset_cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        return max(0, int(data["o"]))
    except Exception as exc:
        raise ValueError(f"Invalid search cursor: {cursor!r}") from exc


def _build_filter_clauses(
    *,
    library_id: int | None = None,
    year_min: int | None = None,
    year_max: int | None = None,
    camera: str | None = None,
    lens: str | None = None,
    country: str | None = None,
    region: str | None = None,
    city: str | None = None,
    min_rating: int | None = None,
    flag: str | None = None,
    media_type: str | None = None,
    quality_sharpness: str | None = None,
    quality_exposure: str | None = None,
    quality_framing: str | None = None,
    tag: str | None = None,
    person_ids: list[int] | None = None,
    min_aesthetic: float | None = None,
    exclude_blinks: bool = False,
    exclude_clutter: bool = False,
    bbox: tuple[float, float, float, float] | None = None,
) -> tuple[list[str], list[Any]]:
    where: list[str] = ["a.status = 'active'", "a.primary_asset_id IS NULL"]
    params: list[Any] = []

    if library_id is not None:
        where.append("a.library_id = ?")
        params.append(library_id)

    if year_min is not None and year_max is not None:
        where.append("a.captured_year BETWEEN ? AND ?")
        params.extend([year_min, year_max])
    elif year_min is not None:
        where.append("a.captured_year >= ?")
        params.append(year_min)
    elif year_max is not None:
        where.append("a.captured_year <= ?")
        params.append(year_max)

    if camera is not None and camera.strip():
        where.append("LOWER(COALESCE(m.camera_model, '')) = LOWER(?)")
        params.append(camera.strip())

    if lens is not None and lens.strip():
        where.append("LOWER(COALESCE(m.lens_model, '')) = LOWER(?)")
        params.append(lens.strip())

    if country is not None and country.strip():
        c = country.strip()
        where.append("(l.country_code = ? OR LOWER(COALESCE(l.country_name, '')) = LOWER(?))")
        params.extend([c.upper(), c])

    if region is not None and region.strip():
        where.append("LOWER(COALESCE(l.admin1_name, '')) = LOWER(?)")
        params.append(region.strip())

    if city is not None and city.strip():
        where.append("LOWER(COALESCE(l.city_name, '')) = LOWER(?)")
        params.append(city.strip())

    if min_rating is not None:
        where.append("a.rating >= ?")
        params.append(min_rating)

    if flag is not None and flag.strip():
        where.append("a.flag = ?")
        params.append(flag.strip())

    if media_type is not None and media_type.strip():
        where.append("a.media_type = ?")
        params.append(media_type.strip())

    if quality_sharpness is not None and quality_sharpness.strip():
        where.append("v.quality_sharpness = ?")
        params.append(quality_sharpness.strip())

    if quality_exposure is not None and quality_exposure.strip():
        where.append("v.quality_exposure = ?")
        params.append(quality_exposure.strip())

    if quality_framing is not None and quality_framing.strip():
        where.append("v.quality_framing = ?")
        params.append(quality_framing.strip())

    if tag is not None and tag.strip():
        t_clean = tag.strip().lower()
        where.append(
            """(
                EXISTS (
                    SELECT 1 FROM asset_tags at
                    JOIN tags tg ON tg.id = at.tag_id
                    WHERE at.asset_id = a.id
                      AND (LOWER(tg.slug) = ? OR LOWER(tg.display_name) = ?)
                )
                OR EXISTS (
                    SELECT 1 FROM json_each(COALESCE(v.tags_json, '[]')) je
                    WHERE LOWER(CAST(je.value AS TEXT)) = ?
                )
            )"""
        )
        params.extend([t_clean, t_clean, t_clean])

    for pid in dict.fromkeys(int(p) for p in (person_ids or [])):
        where.append(
            """EXISTS (
                SELECT 1 FROM face_detections fd
                WHERE fd.asset_id = a.id
                  AND fd.person_id = ?
                  AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
            )"""
        )
        params.append(pid)

    if min_aesthetic is not None:
        where.append("a.aesthetic_score >= ?")
        params.append(float(min_aesthetic))

    if exclude_blinks:
        where.append(
            "NOT EXISTS (SELECT 1 FROM face_detections fd_b WHERE fd_b.asset_id = a.id AND fd_b.is_blinking = 1)"
        )

    if exclude_clutter:
        where.append("a.is_clutter_candidate = 0")

    if bbox is not None:
        b_min_lat, b_max_lat, b_min_lon, b_max_lon = bbox
        if b_min_lat > b_max_lat:
            b_min_lat, b_max_lat = b_max_lat, b_min_lat
        if b_min_lon > b_max_lon:
            b_min_lon, b_max_lon = b_max_lon, b_min_lon
        where.append(
            """a.id IN (
                SELECT asset_id FROM rtree_asset_gps
                WHERE max_lat >= ? AND min_lat <= ?
                  AND max_lon >= ? AND min_lon <= ?
            )"""
        )
        params.extend([float(b_min_lat), float(b_max_lat), float(b_min_lon), float(b_max_lon)])

    return where, params


def _build_vec_where(
    *,
    library_id: int | None,
    year_min: int | None,
    year_max: int | None,
    media_type: str | None,
) -> tuple[str, list[Any]]:
    clauses: list[str] = ["embedding MATCH ?", "k = ?"]
    params: list[Any] = []
    if library_id is not None:
        clauses.append("library_id = ?")
        params.append(library_id)
    if media_type is not None and media_type.strip():
        clauses.append("media_type = ?")
        params.append(media_type.strip())
    if year_min is not None and year_max is not None:
        clauses.append("captured_year BETWEEN ? AND ?")
        params.extend([year_min, year_max])
    elif year_min is not None:
        clauses.append("captured_year >= ?")
        params.append(year_min)
    elif year_max is not None:
        clauses.append("captured_year <= ?")
        params.append(year_max)
    return " AND ".join(clauses), params


def _search_text_vec_allowed_subset(
    conn: sqlite3.Connection,
    query_vector: bytes,
    allowed_asset_ids: Collection[int],
    *,
    k: int = _RRF_CANDIDATE_LIMIT,
    library_id: int | None = None,
    year_min: int | None = None,
    year_max: int | None = None,
    media_type: str | None = None,
) -> list[tuple[int, float, int]]:
    """Exact pre-filtered text cosine top-k over allowed_asset_ids when below BLAS threshold."""
    unique_ids = [int(aid) for aid in dict.fromkeys(allowed_asset_ids)]
    if not unique_ids or k <= 0:
        return []
    q_vec = np.frombuffer(query_vector, dtype=np.float32)
    if q_vec.shape[0] != _EMBEDDING_DIM:
        raise ValueError(f"Expected {_EMBEDDING_DIM}-d float32 query vector, got {q_vec.shape[0]}")
    q_norm = float(np.linalg.norm(q_vec))
    if q_norm == 0.0:
        return []
    q_unit = (q_vec / np.float32(q_norm)).astype(np.float32, copy=False)

    clean_mt = media_type.strip() if (media_type is not None and media_type.strip()) else None
    matched_ids: list[int] = []
    matched_vecs: list[np.ndarray] = []

    for start in range(0, len(unique_ids), 900):
        chunk = unique_ids[start : start + 900]
        ph = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT asset_id, embedding, library_id, captured_year, media_type
            FROM vec_text_embeddings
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
            if vec.shape[0] != _EMBEDDING_DIM:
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
    top_k = min(k, n)
    cand_idx = np.argpartition(sims, -top_k)[-top_k:] if top_k < n else np.arange(n)
    order = cand_idx[np.argsort(-sims[cand_idx], kind="stable")]
    return [
        (matched_ids[int(i)], max(0.0, 1.0 - float(sims[i])), rank)
        for rank, i in enumerate(order, start=1)
    ]


def _search_video_keyframes_allowed_subset(
    conn: sqlite3.Connection,
    visual_query_vector: bytes,
    allowed_asset_ids: Collection[int],
    *,
    top_k: int = _RRF_CANDIDATE_LIMIT,
) -> list[tuple[int, float, float]]:
    """Exact pre-filtered video keyframe cosine search over allowed_asset_ids (zero starvation)."""
    unique_ids = [int(aid) for aid in dict.fromkeys(allowed_asset_ids)]
    if not unique_ids or top_k <= 0:
        return []
    q_vec = np.frombuffer(visual_query_vector, dtype=np.float32)
    if q_vec.shape[0] != VISUAL_EMBEDDING_DIM:
        return []
    q_norm = float(np.linalg.norm(q_vec))
    if q_norm == 0.0:
        return []
    q_unit = (q_vec / np.float32(q_norm)).astype(np.float32, copy=False)

    best_by_asset: dict[int, tuple[float, float]] = {}  # aid -> (sim, ts)
    for start in range(0, len(unique_ids), 900):
        chunk = unique_ids[start : start + 900]
        ph = ",".join("?" for _ in chunk)
        try:
            rows = conn.execute(
                f"""
                SELECT asset_id, timestamp_sec, embedding
                FROM vec_video_keyframes
                WHERE asset_id IN ({ph})
                """,
                chunk,
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        for r in rows:
            vec = np.frombuffer(r["embedding"], dtype=np.float32)
            if vec.shape[0] != VISUAL_EMBEDDING_DIM:
                continue
            norm = float(np.linalg.norm(vec))
            if norm <= 0.0:
                continue
            sim = max(0.0, min(1.0, float(np.dot(vec / np.float32(norm), q_unit))))
            aid = int(r["asset_id"])
            ts = float(r["timestamp_sec"])
            prev = best_by_asset.get(aid)
            if prev is None or sim > prev[0]:
                best_by_asset[aid] = (sim, ts)

    ordered = sorted(best_by_asset.items(), key=lambda kv: (-kv[1][0], kv[0]))[:top_k]
    return [(aid, ts, sim) for aid, (sim, ts) in ordered]


def _build_vec_hits_cte(
    conn: sqlite3.Connection,
    query_vector: bytes,
    *,
    library_id: int | None,
    year_min: int | None,
    year_max: int | None,
    media_type: str | None,
    allowed_asset_ids: Collection[int] | None = None,
) -> tuple[str, list[Any]]:
    """Return (vec_hits_cte_body_sql, params) using BLAS cache (>5k), filtered subset, or native vec0."""
    blas_entry = _get_blas_cache_entry(conn)
    if blas_entry is not None:
        hits = _blas_top_k(
            blas_entry,
            query_vector,
            k=_RRF_CANDIDATE_LIMIT,
            library_id=library_id,
            year_min=year_min,
            year_max=year_max,
            media_type=media_type,
            allowed_asset_ids=allowed_asset_ids,
        )
        if not hits:
            return (
                "vec_hits(asset_id, distance, sem_rnk) AS ("
                "SELECT NULL, NULL, NULL WHERE 0"
                ")",
                [],
            )
        placeholders = ",".join("(?, ?, ?)" for _ in hits)
        params: list[Any] = []
        for aid, dist, rank in hits:
            params.extend([aid, dist, rank])
        return (
            f"vec_hits(asset_id, distance, sem_rnk) AS (VALUES {placeholders})",
            params,
        )

    if allowed_asset_ids is not None:
        hits = _search_text_vec_allowed_subset(
            conn,
            query_vector,
            allowed_asset_ids,
            k=_RRF_CANDIDATE_LIMIT,
            library_id=library_id,
            year_min=year_min,
            year_max=year_max,
            media_type=media_type,
        )
        if not hits:
            return (
                "vec_hits(asset_id, distance, sem_rnk) AS ("
                "SELECT NULL, NULL, NULL WHERE 0"
                ")",
                [],
            )
        placeholders = ",".join("(?, ?, ?)" for _ in hits)
        params = []
        for aid, dist, rank in hits:
            params.extend([aid, dist, rank])
        return (
            f"vec_hits(asset_id, distance, sem_rnk) AS (VALUES {placeholders})",
            params,
        )

    vec_where, vec_meta_params = _build_vec_where(
        library_id=library_id,
        year_min=year_min,
        year_max=year_max,
        media_type=media_type,
    )
    cte = f"""vec_hits AS (
                SELECT
                    asset_id,
                    distance,
                    ROW_NUMBER() OVER (ORDER BY distance ASC) AS sem_rnk
                FROM vec_text_embeddings
                WHERE {vec_where}
            )"""
    return cte, [query_vector, _RRF_CANDIDATE_LIMIT, *vec_meta_params]


def _build_visual_hits_cte(
    conn: sqlite3.Connection,
    visual_query_vector: bytes,
    *,
    library_id: int | None,
    year_min: int | None,
    year_max: int | None,
    media_type: str | None,
    allowed_asset_ids: Collection[int] | None = None,
) -> tuple[str, list[Any], dict[int, float]]:
    """Return (vis_hits_cte_body_sql, params, video_matched_timestamps) from vec_image_embeddings + vec_video_keyframes."""
    photo_hits = search_visual_embeddings(
        conn,
        visual_query_vector,
        top_k=_RRF_CANDIDATE_LIMIT,
        year_min=year_min,
        year_max=year_max,
        library_id=library_id,
        media_type=media_type,
        allowed_asset_ids=allowed_asset_ids,
    )

    video_matched_ts: dict[int, float] = {}
    best_sim_by_asset: dict[int, float] = {aid: sim for aid, sim in photo_hits}

    clean_media = media_type.strip() if (media_type is not None and media_type.strip()) else None
    if clean_media is None or clean_media == "video":
        if allowed_asset_ids is not None:
            kf_hits = _search_video_keyframes_allowed_subset(
                conn,
                visual_query_vector,
                allowed_asset_ids,
                top_k=_RRF_CANDIDATE_LIMIT,
            )
        else:
            kf_hits = search_video_keyframes(
                conn,
                visual_query_vector,
                top_k=_RRF_CANDIDATE_LIMIT,
            )
        for aid, ts, sim in kf_hits:
            video_matched_ts[aid] = ts
            prev_sim = best_sim_by_asset.get(aid)
            if prev_sim is None or sim > prev_sim:
                best_sim_by_asset[aid] = sim

    if not best_sim_by_asset:
        return (
            "vis_hits(asset_id, vis_sim, vis_rnk) AS (SELECT NULL, NULL, NULL WHERE 0)",
            [],
            video_matched_ts,
        )

    merged_hits = sorted(
        best_sim_by_asset.items(),
        key=lambda item: (-item[1], -item[0]),
    )[:_RRF_CANDIDATE_LIMIT]

    placeholders = ",".join("(?, ?, ?)" for _ in merged_hits)
    params: list[Any] = []
    for rank, (aid, sim) in enumerate(merged_hits, start=1):
        params.extend([aid, sim, rank])
    return (
        f"vis_hits(asset_id, vis_sim, vis_rnk) AS (VALUES {placeholders})",
        params,
        video_matched_ts,
    )


_ASSET_SELECT_COLS = """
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
    d.vlm_description AS doc_vlm_description,
    d.title_caption AS doc_title_caption,
    d.location_text AS doc_location_text,
    d.tags_text AS doc_tags_text,
    d.ocr_text AS doc_ocr_text,
    d.transcript_text AS doc_transcript_text,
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

_ASSET_JOINS = """
    LEFT JOIN burst_groups bg ON bg.id = a.burst_group_id
    LEFT JOIN asset_metadata m ON m.asset_id = a.id
    LEFT JOIN asset_locations l ON l.asset_id = a.id
    LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
    LEFT JOIN asset_search_docs d ON d.asset_id = a.id
"""


def hybrid_search(
    conn: sqlite3.Connection,
    *,
    q: str | None = None,
    mode: str = "hybrid",
    query_vector: bytes | None = None,
    visual_query_vector: bytes | None = None,
    year_min: int | None = None,
    year_max: int | None = None,
    camera: str | None = None,
    lens: str | None = None,
    country: str | None = None,
    region: str | None = None,
    city: str | None = None,
    min_rating: int | None = None,
    flag: str | None = None,
    media_type: str | None = None,
    quality_sharpness: str | None = None,
    quality_exposure: str | None = None,
    quality_framing: str | None = None,
    tag: str | None = None,
    library_id: int | None = None,
    person_ids: list[int] | None = None,
    min_aesthetic: float | None = None,
    exclude_blinks: bool = False,
    exclude_clutter: bool = False,
    bbox: tuple[float, float, float, float] | None = None,
    limit: int = 120,
    cursor: str | None = None,
    k_rrf: float = 60.0,
) -> SearchResponse:
    """Execute single-pass RRF hybrid search (FTS5 BM25 + text vector + 512-d visual vector + SQL filters)."""
    t0 = time.perf_counter()
    clamped_limit = max(1, min(int(limit), 500))
    offset = _decode_offset_cursor(cursor)

    fts_expr = sanitize_fts_query(q) if (q and q.strip()) else None
    cleaned_q_for_tokens = _QUERY_POSSESSIVE_RE.sub(r"\1", q.strip()) if (q and q.strip()) else ""
    query_tokens = _QUERY_TOKEN_RE.findall(cleaned_q_for_tokens) if cleaned_q_for_tokens else []
    has_text_vec = query_vector is not None and len(query_vector) > 0
    has_visual_vec = visual_query_vector is not None and len(visual_query_vector) > 0
    has_any_vec = has_text_vec or has_visual_vec

    req_mode = mode if mode in ("hybrid", "keyword", "semantic") else "hybrid"
    effective_mode: SearchMode
    if req_mode == "semantic":
        effective_mode = "semantic" if has_any_vec else ("keyword" if fts_expr else "filter")
    elif req_mode == "keyword":
        effective_mode = "keyword" if fts_expr else "filter"
    else:
        if fts_expr and has_any_vec:
            effective_mode = "hybrid"
        elif has_any_vec:
            effective_mode = "semantic"
        elif fts_expr:
            effective_mode = "keyword"
        else:
            effective_mode = "filter"

    filter_where, filter_params = _build_filter_clauses(
        library_id=library_id,
        year_min=year_min,
        year_max=year_max,
        camera=camera,
        lens=lens,
        country=country,
        region=region,
        city=city,
        min_rating=min_rating,
        flag=flag,
        media_type=media_type,
        quality_sharpness=quality_sharpness,
        quality_exposure=quality_exposure,
        quality_framing=quality_framing,
        tag=tag,
        person_ids=person_ids,
        min_aesthetic=min_aesthetic,
        exclude_blinks=exclude_blinks,
        exclude_clutter=exclude_clutter,
        bbox=bbox,
    )
    where_sql = " AND ".join(filter_where)

    filter_joins: list[str] = []
    if camera is not None and camera.strip() or lens is not None and lens.strip():
        filter_joins.append("LEFT JOIN asset_metadata m ON m.asset_id = a.id")
    if (
        (country is not None and country.strip())
        or (region is not None and region.strip())
        or (city is not None and city.strip())
    ):
        filter_joins.append("LEFT JOIN asset_locations l ON l.asset_id = a.id")
    if (
        (quality_sharpness is not None and quality_sharpness.strip())
        or (quality_exposure is not None and quality_exposure.strip())
        or (quality_framing is not None and quality_framing.strip())
        or (tag is not None and tag.strip())
    ):
        filter_joins.append("LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1")
    filter_joins_sql = "\n            ".join(filter_joins)

    has_selective_sql_filters = bool(
        (person_ids and len(person_ids) > 0)
        or (country is not None and country.strip())
        or (region is not None and region.strip())
        or (city is not None and city.strip())
        or (camera is not None and camera.strip())
        or (lens is not None and lens.strip())
        or min_rating is not None
        or (flag is not None and flag.strip())
        or (tag is not None and tag.strip())
        or bbox is not None
        or min_aesthetic is not None
        or exclude_blinks
        or exclude_clutter
        or (quality_sharpness is not None and quality_sharpness.strip())
        or (quality_exposure is not None and quality_exposure.strip())
        or (quality_framing is not None and quality_framing.strip())
    )

    allowed_asset_ids: set[int] | None = None
    if has_selective_sql_filters and effective_mode in ("hybrid", "semantic"):
        allowed_rows = conn.execute(
            f"""
            SELECT a.id
            FROM assets a
            {filter_joins_sql}
            WHERE {where_sql}
            """,
            filter_params,
        ).fetchall()
        allowed_asset_ids = {int(r[0]) for r in allowed_rows}
        if not allowed_asset_ids:
            return SearchResponse(
                items=[],
                total_count=0,
                mode=effective_mode,
                query_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                next_cursor=None,
            )

    visual_matched_ts: dict[int, float] = {}
    asset_select_cols = f"{_ASSET_SELECT_COLS},\n    {v5_media_select_clause(conn)}"

    if effective_mode == "hybrid":
        assert fts_expr is not None
        extra_ctes: list[str] = []
        extra_params: list[Any] = []
        union_branches: list[str] = [
            "SELECT asset_id, kw_rnk AS rnk, kw_rnk, NULL AS sem_rnk, NULL AS vis_rnk FROM fts_hits"
        ]
        if has_text_vec and query_vector is not None:
            vec_cte, vec_params = _build_vec_hits_cte(
                conn,
                query_vector,
                library_id=library_id,
                year_min=year_min,
                year_max=year_max,
                media_type=media_type,
                allowed_asset_ids=allowed_asset_ids,
            )
            extra_ctes.append(vec_cte)
            extra_params.extend(vec_params)
            union_branches.append(
                "SELECT asset_id, sem_rnk AS rnk, NULL AS kw_rnk, sem_rnk, NULL AS vis_rnk FROM vec_hits"
            )
        if has_visual_vec and visual_query_vector is not None:
            vis_cte, vis_params, visual_matched_ts = _build_visual_hits_cte(
                conn,
                visual_query_vector,
                library_id=library_id,
                year_min=year_min,
                year_max=year_max,
                media_type=media_type,
                allowed_asset_ids=allowed_asset_ids,
            )
            extra_ctes.append(vis_cte)
            extra_params.extend(vis_params)
            union_branches.append(
                "SELECT asset_id, vis_rnk AS rnk, NULL AS kw_rnk, NULL AS sem_rnk, vis_rnk FROM vis_hits"
            )
        extra_ctes_sql = ",\n            ".join(extra_ctes)
        union_sql = "\n                    UNION ALL\n                    ".join(union_branches)
        if has_selective_sql_filters:
            fts_raw_sql = f"""
            WITH fts_raw AS (
                SELECT
                    fts_assets.rowid AS asset_id,
                    bm25(fts_assets, 4.0, 2.5, 3.0, 5.0, 3.5, 1.5, 1.0, 1.5, 2.0) AS bm25_score
                FROM fts_assets
                JOIN assets a ON a.id = fts_assets.rowid
                {filter_joins_sql}
                WHERE fts_assets MATCH ?
                  AND {where_sql}
                ORDER BY bm25_score ASC
                LIMIT {_RRF_CANDIDATE_LIMIT}
            ),"""
            fts_params: list[Any] = [fts_expr, *filter_params]
        else:
            fts_raw_sql = f"""
            WITH fts_raw AS (
                SELECT
                    rowid AS asset_id,
                    bm25(fts_assets, 4.0, 2.5, 3.0, 5.0, 3.5, 1.5, 1.0, 1.5, 2.0) AS bm25_score
                FROM fts_assets
                WHERE fts_assets MATCH ?
                ORDER BY bm25_score ASC
                LIMIT {_RRF_CANDIDATE_LIMIT}
            ),"""
            fts_params = [fts_expr]
        page_sql = f"""
            {fts_raw_sql}
            fts_hits AS (
                SELECT
                    asset_id,
                    ROW_NUMBER() OVER (ORDER BY bm25_score ASC, asset_id DESC) AS kw_rnk
                FROM fts_raw
            ),
            {extra_ctes_sql},
            fused AS (
                SELECT
                    asset_id,
                    SUM(1.0 / (? + rnk)) AS rrf_score,
                    MIN(kw_rnk) AS keyword_rank,
                    MIN(sem_rnk) AS semantic_rank,
                    MIN(vis_rnk) AS visual_rank
                FROM (
                    {union_sql}
                )
                GROUP BY asset_id
            ),
            page_hits AS (
                SELECT
                    f.asset_id,
                    f.rrf_score AS score,
                    f.keyword_rank,
                    f.semantic_rank,
                    f.visual_rank,
                    a.captured_at_utc,
                    COUNT(*) OVER() AS _total_count
                FROM fused f
                JOIN assets a ON a.id = f.asset_id
                {filter_joins_sql}
                WHERE {where_sql}
                ORDER BY f.rrf_score DESC, a.captured_at_utc DESC, a.id DESC
                LIMIT ? OFFSET ?
            )
            SELECT
                {asset_select_cols},
                ph.score,
                ph.keyword_rank,
                ph.semantic_rank,
                ph.visual_rank,
                ph._total_count
            FROM page_hits ph
            JOIN assets a ON a.id = ph.asset_id
            {_ASSET_JOINS}
            ORDER BY ph.score DESC, a.captured_at_utc DESC, a.id DESC
        """
        rows = conn.execute(
            page_sql,
            [*fts_params, *extra_params, float(k_rrf), *filter_params, clamped_limit + 1, offset],
        ).fetchall()

    elif effective_mode == "keyword":
        assert fts_expr is not None
        if has_selective_sql_filters:
            kw_fts_raw = f"""
            WITH fts_raw AS (
                SELECT
                    fts_assets.rowid AS asset_id,
                    bm25(fts_assets, 4.0, 2.5, 3.0, 5.0, 3.5, 1.5, 1.0, 1.5, 2.0) AS bm25_score
                FROM fts_assets
                JOIN assets a ON a.id = fts_assets.rowid
                {filter_joins_sql}
                WHERE fts_assets MATCH ?
                  AND {where_sql}
                ORDER BY bm25_score ASC
                LIMIT {_RRF_CANDIDATE_LIMIT}
            ),"""
            kw_fts_params: list[Any] = [fts_expr, *filter_params]
        else:
            kw_fts_raw = f"""
            WITH fts_raw AS (
                SELECT
                    rowid AS asset_id,
                    bm25(fts_assets, 4.0, 2.5, 3.0, 5.0, 3.5, 1.5, 1.0, 1.5, 2.0) AS bm25_score
                FROM fts_assets
                WHERE fts_assets MATCH ?
                ORDER BY bm25_score ASC
                LIMIT {_RRF_CANDIDATE_LIMIT}
            ),"""
            kw_fts_params = [fts_expr]
        page_sql = f"""
            {kw_fts_raw}
            fts_hits AS (
                SELECT
                    asset_id,
                    ROW_NUMBER() OVER (ORDER BY bm25_score ASC, asset_id DESC) AS kw_rnk
                FROM fts_raw
            ),
            page_hits AS (
                SELECT
                    f.asset_id,
                    (1.0 / (? + f.kw_rnk)) AS score,
                    f.kw_rnk AS keyword_rank,
                    NULL AS semantic_rank,
                    NULL AS visual_rank,
                    COUNT(*) OVER() AS _total_count
                FROM fts_hits f
                JOIN assets a ON a.id = f.asset_id
                {filter_joins_sql}
                WHERE {where_sql}
                ORDER BY f.kw_rnk ASC, a.captured_at_utc DESC, a.id DESC
                LIMIT ? OFFSET ?
            )
            SELECT
                {asset_select_cols},
                ph.score,
                ph.keyword_rank,
                ph.semantic_rank,
                ph.visual_rank,
                ph._total_count
            FROM page_hits ph
            JOIN assets a ON a.id = ph.asset_id
            {_ASSET_JOINS}
            ORDER BY ph.keyword_rank ASC, a.captured_at_utc DESC, a.id DESC
        """
        rows = conn.execute(
            page_sql,
            [*kw_fts_params, float(k_rrf), *filter_params, clamped_limit + 1, offset],
        ).fetchall()

    elif effective_mode == "semantic":
        if has_text_vec and has_visual_vec:
            assert query_vector is not None and visual_query_vector is not None
            vec_cte, vec_params = _build_vec_hits_cte(
                conn,
                query_vector,
                library_id=library_id,
                year_min=year_min,
                year_max=year_max,
                media_type=media_type,
                allowed_asset_ids=allowed_asset_ids,
            )
            vis_cte, vis_params, visual_matched_ts = _build_visual_hits_cte(
                conn,
                visual_query_vector,
                library_id=library_id,
                year_min=year_min,
                year_max=year_max,
                media_type=media_type,
                allowed_asset_ids=allowed_asset_ids,
            )
            page_sql = f"""
                WITH {vec_cte},
                {vis_cte},
                fused AS (
                    SELECT
                        asset_id,
                        SUM(1.0 / (? + rnk)) AS rrf_score,
                        MIN(sem_rnk) AS semantic_rank,
                        MIN(vis_rnk) AS visual_rank
                    FROM (
                        SELECT asset_id, sem_rnk AS rnk, sem_rnk, NULL AS vis_rnk FROM vec_hits
                        UNION ALL
                        SELECT asset_id, vis_rnk AS rnk, NULL AS sem_rnk, vis_rnk FROM vis_hits
                    )
                    GROUP BY asset_id
                ),
                page_hits AS (
                    SELECT
                        f.asset_id,
                        f.rrf_score AS score,
                        NULL AS keyword_rank,
                        f.semantic_rank,
                        f.visual_rank,
                        COUNT(*) OVER() AS _total_count
                    FROM fused f
                    JOIN assets a ON a.id = f.asset_id
                    {filter_joins_sql}
                    WHERE {where_sql}
                    ORDER BY f.rrf_score DESC, a.captured_at_utc DESC, a.id DESC
                    LIMIT ? OFFSET ?
                )
                SELECT
                    {asset_select_cols},
                    ph.score,
                    ph.keyword_rank,
                    ph.semantic_rank,
                    ph.visual_rank,
                    ph._total_count
                FROM page_hits ph
                JOIN assets a ON a.id = ph.asset_id
                {_ASSET_JOINS}
                ORDER BY ph.score DESC, a.captured_at_utc DESC, a.id DESC
            """
            rows = conn.execute(
                page_sql,
                [*vec_params, *vis_params, float(k_rrf), *filter_params, clamped_limit + 1, offset],
            ).fetchall()
        elif has_text_vec:
            assert query_vector is not None
            vec_cte, vec_params = _build_vec_hits_cte(
                conn,
                query_vector,
                library_id=library_id,
                year_min=year_min,
                year_max=year_max,
                media_type=media_type,
                allowed_asset_ids=allowed_asset_ids,
            )
            page_sql = f"""
                WITH {vec_cte},
                page_hits AS (
                    SELECT
                        vh.asset_id,
                        vh.distance,
                        MAX(0.0, 1.0 - vh.distance) AS score,
                        NULL AS keyword_rank,
                        vh.sem_rnk AS semantic_rank,
                        NULL AS visual_rank,
                        COUNT(*) OVER() AS _total_count
                    FROM vec_hits vh
                    JOIN assets a ON a.id = vh.asset_id
                    {filter_joins_sql}
                    WHERE {where_sql}
                    ORDER BY vh.distance ASC, a.captured_at_utc DESC, a.id DESC
                    LIMIT ? OFFSET ?
                )
                SELECT
                    {asset_select_cols},
                    ph.score,
                    ph.keyword_rank,
                    ph.semantic_rank,
                    ph.visual_rank,
                    ph._total_count
                FROM page_hits ph
                JOIN assets a ON a.id = ph.asset_id
                {_ASSET_JOINS}
                ORDER BY ph.distance ASC, a.captured_at_utc DESC, a.id DESC
            """
            rows = conn.execute(
                page_sql,
                [*vec_params, *filter_params, clamped_limit + 1, offset],
            ).fetchall()
        else:
            assert visual_query_vector is not None
            vis_cte, vis_params, visual_matched_ts = _build_visual_hits_cte(
                conn,
                visual_query_vector,
                library_id=library_id,
                year_min=year_min,
                year_max=year_max,
                media_type=media_type,
                allowed_asset_ids=allowed_asset_ids,
            )
            page_sql = f"""
                WITH {vis_cte},
                page_hits AS (
                    SELECT
                        vh.asset_id,
                        vh.vis_sim AS score,
                        NULL AS keyword_rank,
                        NULL AS semantic_rank,
                        vh.vis_rnk AS visual_rank,
                        COUNT(*) OVER() AS _total_count
                    FROM vis_hits vh
                    JOIN assets a ON a.id = vh.asset_id
                    {filter_joins_sql}
                    WHERE {where_sql}
                    ORDER BY vh.vis_rnk ASC, a.captured_at_utc DESC, a.id DESC
                    LIMIT ? OFFSET ?
                )
                SELECT
                    {asset_select_cols},
                    ph.score,
                    ph.keyword_rank,
                    ph.semantic_rank,
                    ph.visual_rank,
                    ph._total_count
                FROM page_hits ph
                JOIN assets a ON a.id = ph.asset_id
                {_ASSET_JOINS}
                ORDER BY ph.visual_rank ASC, a.captured_at_utc DESC, a.id DESC
            """
            rows = conn.execute(
                page_sql,
                [*vis_params, *filter_params, clamped_limit + 1, offset],
            ).fetchall()

    else:
        page_sql = f"""
            SELECT
                {asset_select_cols},
                1.0 AS score,
                NULL AS keyword_rank,
                NULL AS semantic_rank,
                NULL AS visual_rank,
                COUNT(*) OVER() AS _total_count
            FROM assets a
            {_ASSET_JOINS}
            WHERE {where_sql}
            ORDER BY a.captured_at_utc DESC, a.id DESC
            LIMIT ? OFFSET ?
        """
        rows = conn.execute(page_sql, [*filter_params, clamped_limit + 1, offset]).fetchall()

    total_count = int(rows[0]["_total_count"]) if rows else 0
    has_more = len(rows) > clamped_limit
    page_rows = rows[:clamped_limit]

    items: list[SearchResultItem] = []
    for row in page_rows:
        summary = row_to_summary(row)
        kw_rank = int(row["keyword_rank"]) if row["keyword_rank"] is not None else None
        vis_rank = int(row["visual_rank"]) if row["visual_rank"] is not None else None

        matched_ts: float | None = None
        vis_ts = visual_matched_ts.get(summary.id)
        tr_ts: float | None = None
        if summary.media_type == "video" and q and q.strip() and kw_rank is not None:
            tr_ts = find_transcript_match_timestamp(conn, summary.id, q)
        if vis_ts is not None and tr_ts is not None:
            matched_ts = (
                tr_ts if (vis_rank is None or (kw_rank is not None and kw_rank <= vis_rank)) else vis_ts
            )
        elif tr_ts is not None:
            matched_ts = tr_ts
        elif vis_ts is not None:
            matched_ts = vis_ts

        summary_data = summary.model_dump()
        if matched_ts is not None:
            summary_data["matched_timestamp_sec"] = matched_ts

        items.append(
            SearchResultItem(
                **summary_data,
                score=round(float(row["score"]), 6) if row["score"] is not None else 0.0,
                keyword_rank=kw_rank,
                semantic_rank=(
                    int(row["semantic_rank"]) if row["semantic_rank"] is not None else None
                ),
                visual_rank=vis_rank,
                snippet=_build_snippet(row, query_tokens) if kw_rank is not None else None,
            )
        )

    next_cursor = _encode_offset_cursor(offset + clamped_limit) if has_more else None
    query_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    return SearchResponse(
        items=items,
        total_count=total_count,
        mode=effective_mode,
        query_ms=query_ms,
        next_cursor=next_cursor,
    )


def get_search_facets(
    conn: sqlite3.Connection,
    *,
    library_id: int | None = None,
) -> SearchFacetsResponse:
    """Return distinct facet values for search filter chips."""
    lib_clause = "AND a.library_id = ?" if library_id is not None else ""
    params: tuple[Any, ...] = (library_id,) if library_id is not None else ()

    cameras = [
        str(r[0])
        for r in conn.execute(
            f"""
            SELECT DISTINCT m.camera_model
            FROM asset_metadata m
            JOIN assets a ON a.id = m.asset_id
            WHERE a.status = 'active' AND a.primary_asset_id IS NULL
              AND m.camera_model IS NOT NULL AND m.camera_model != ''
              {lib_clause}
            ORDER BY m.camera_model ASC
            """,
            params,
        ).fetchall()
    ]

    lenses = [
        str(r[0])
        for r in conn.execute(
            f"""
            SELECT DISTINCT m.lens_model
            FROM asset_metadata m
            JOIN assets a ON a.id = m.asset_id
            WHERE a.status = 'active' AND a.primary_asset_id IS NULL
              AND m.lens_model IS NOT NULL AND m.lens_model != ''
              {lib_clause}
            ORDER BY m.lens_model ASC
            """,
            params,
        ).fetchall()
    ]

    countries = [
        str(r[0])
        for r in conn.execute(
            f"""
            SELECT DISTINCT l.country_name
            FROM asset_locations l
            JOIN assets a ON a.id = l.asset_id
            WHERE a.status = 'active' AND a.primary_asset_id IS NULL
              AND l.country_name IS NOT NULL AND l.country_name != ''
              {lib_clause}
            ORDER BY l.country_name ASC
            """,
            params,
        ).fetchall()
    ]

    regions = [
        str(r[0])
        for r in conn.execute(
            f"""
            SELECT DISTINCT l.admin1_name
            FROM asset_locations l
            JOIN assets a ON a.id = l.asset_id
            WHERE a.status = 'active' AND a.primary_asset_id IS NULL
              AND l.admin1_name IS NOT NULL AND l.admin1_name != ''
              {lib_clause}
            ORDER BY l.admin1_name ASC
            """,
            params,
        ).fetchall()
    ]

    cities = [
        str(r[0])
        for r in conn.execute(
            f"""
            SELECT DISTINCT l.city_name
            FROM asset_locations l
            JOIN assets a ON a.id = l.asset_id
            WHERE a.status = 'active' AND a.primary_asset_id IS NULL
              AND l.city_name IS NOT NULL AND l.city_name != ''
              {lib_clause}
            ORDER BY l.city_name ASC
            """,
            params,
        ).fetchall()
    ]

    tag_set: set[str] = set()
    for r in conn.execute(
        f"""
        SELECT DISTINCT t.display_name
        FROM asset_tags at
        JOIN tags t ON t.id = at.tag_id
        JOIN assets a ON a.id = at.asset_id
        WHERE a.status = 'active' AND a.primary_asset_id IS NULL
          {lib_clause}
        """,
        params,
    ).fetchall():
        if r[0]:
            tag_set.add(str(r[0]))

    for r in conn.execute(
        f"""
        SELECT DISTINCT CAST(je.value AS TEXT) AS tag_val
        FROM vlm_annotations v
        JOIN assets a ON a.id = v.asset_id
        JOIN json_each(COALESCE(v.tags_json, '[]')) je
        WHERE a.status = 'active' AND a.primary_asset_id IS NULL
          AND v.is_active = 1
          {lib_clause}
        LIMIT 250
        """,
        params,
    ).fetchall():
        if r[0]:
            tag_set.add(str(r[0]))

    years = [
        int(r[0])
        for r in conn.execute(
            f"""
            SELECT DISTINCT a.captured_year
            FROM assets a
            WHERE a.status = 'active' AND a.primary_asset_id IS NULL
              {lib_clause}
            ORDER BY a.captured_year DESC
            """,
            params,
        ).fetchall()
    ]

    media_types = [
        str(r[0])
        for r in conn.execute(
            f"""
            SELECT DISTINCT a.media_type
            FROM assets a
            WHERE a.status = 'active' AND a.primary_asset_id IS NULL
              {lib_clause}
            ORDER BY a.media_type ASC
            """,
            params,
        ).fetchall()
    ]

    people_facets = [
        {
            "id": int(r["id"]),
            "name": str(r["display_name"]),
            "asset_count": int(r["asset_count"]),
        }
        for r in conn.execute(
            f"""
            SELECT p.id, p.display_name, COUNT(DISTINCT fd.asset_id) AS asset_count
            FROM people p
            JOIN face_detections fd ON fd.person_id = p.id
            JOIN assets a ON a.id = fd.asset_id
            WHERE p.is_hidden = 0
              AND p.merged_into_person_id IS NULL
              AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
              AND a.status = 'active'
              AND a.primary_asset_id IS NULL
              {lib_clause}
            GROUP BY p.id
            ORDER BY asset_count DESC, p.sort_name ASC
            """,
            params,
        ).fetchall()
    ]

    return SearchFacetsResponse(
        cameras=cameras,
        lenses=lenses,
        countries=countries,
        regions=regions,
        cities=cities,
        tags=sorted(tag_set, key=str.lower),
        years=years,
        media_types=media_types,
        people=people_facets,
    )


def _ensure_text_embed_model_config(
    conn: sqlite3.Connection,
    model_id: str,
    embedding_dim: int = _EMBEDDING_DIM,
) -> int:
    row = conn.execute(
        """
        SELECT id FROM ai_model_configs
        WHERE provider = 'onnx_local'
          AND model_id = ?
          AND task_type = 'text_embed'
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
        VALUES ('onnx_local', ?, 'text_embed', 'v1', 'v1', ?)
        RETURNING id
        """,
        (model_id, embedding_dim),
    )
    return int(cur.fetchone()["id"])


def upsert_text_embedding(
    conn: sqlite3.Connection,
    *,
    asset_id: int,
    model_id: str,
    vector_bytes: bytes,
    doc_sha256: str,
    captured_year: int,
    library_id: int,
    media_type: str = "photo",
    model_config_id: int | None = None,
) -> int:
    """Atomically upsert a 384-d text embedding into vec_text_embeddings and track embedded SHA."""
    mc_id = (
        model_config_id
        if model_config_id is not None
        else _ensure_text_embed_model_config(conn, model_id)
    )

    # vec0 upsert discipline: DELETE then INSERT inside the same transaction
    conn.execute("DELETE FROM vec_text_embeddings WHERE asset_id = ?", (asset_id,))
    conn.execute(
        """
        INSERT INTO vec_text_embeddings (
            asset_id, embedding, library_id, captured_year, media_type, model_config_id
        )
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (asset_id, vector_bytes, library_id, captured_year, media_type, mc_id),
    )

    conn.execute(
        """
        INSERT INTO asset_text_embeddings (asset_id, model_config_id, doc_sha256, updated_at)
        VALUES (?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        ON CONFLICT(asset_id) DO UPDATE SET
            model_config_id = excluded.model_config_id,
            doc_sha256 = excluded.doc_sha256,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        """,
        (asset_id, mc_id, doc_sha256),
    )

    conn.execute(
        """
        UPDATE asset_search_docs
        SET embedded_doc_sha256 = ?,
            embedded_model_id = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE asset_id = ?
        """,
        (doc_sha256, model_id, asset_id),
    )
    bump_text_embedding_revision(conn)
    return mc_id
