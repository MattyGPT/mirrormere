"""Folder hierarchy tree, multi-token fuzzy/semantic folder search, and folder asset browsing queries."""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import threading
import unicodedata
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, Field

from mirrormere.db.queries.assets import row_to_summary
from mirrormere.models import AssetSummary, FlagValue

logger = logging.getLogger(__name__)

FolderSort = Literal["newest", "oldest", "filename"]
FolderMatchReason = Literal["exact", "tokens", "fuzzy", "semantic"]

_NATURAL_SPLIT_RE = re.compile(r"(\d+)")
_CAMEL_LOWER_UPPER_RE = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_ACRONYM_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_APOSTROPHE_RE = re.compile(r"[\u2018\u2019\u02bc\u2032`]")
_RAW_TOKEN_RE = re.compile(r"[^\W_]+(?:'[^\W_]*)*", re.UNICODE)

_MAX_TREE_CACHE_ENTRIES = 8
_TREE_CACHE_LOCK = threading.Lock()
_TREE_CACHE: OrderedDict[tuple[Any, ...], FolderTreeResponse] = OrderedDict()

_MAX_EMBED_CACHE_ENTRIES = 8
_SEARCH_EMBED_LOCK = threading.Lock()
_SEARCH_EMBED_CACHE: OrderedDict[tuple[Any, ...], _FolderEmbeddingCacheEntry] = OrderedDict()

_MAX_INDEX_CACHE_ENTRIES = 8
_SEARCH_INDEX_LOCK = threading.Lock()
_SEARCH_INDEX_CACHE: OrderedDict[
    tuple[int, int | None],
    tuple[FolderTreeResponse, tuple[_IndexedFolderEntry, ...]],
] = OrderedDict()

_RRF_K = 60.0
_DEFAULT_SEMANTIC_MIN_COSINE = 0.58
_CUSTOM_SEMANTIC_MIN_COSINE = 0.45


class FolderNode(BaseModel):
    path: str
    name: str
    direct_count: int = 0
    total_count: int = 0
    cover_asset_id: int | None = None
    children: list[FolderNode] = Field(default_factory=list)


FolderNode.model_rebuild()


class LibraryFolderRoot(BaseModel):
    library_id: int
    library_name: str
    root_path: str
    direct_count: int = 0
    total_count: int = 0
    cover_asset_id: int | None = None
    children: list[FolderNode] = Field(default_factory=list)


class FolderTreeResponse(BaseModel):
    libraries: list[LibraryFolderRoot] = Field(default_factory=list)


class FolderAssetsResponse(BaseModel):
    items: list[AssetSummary] = Field(default_factory=list)
    total: int = 0
    rejected_count: int = 0
    has_more: bool = False
    next_offset: int | None = None


class FolderSearchHit(BaseModel):
    library_id: int
    library_name: str
    folder_path: str
    leaf_name: str
    asset_count: int = 0
    direct_count: int = 0
    cover_asset_id: int | None = None
    cover_url: str | None = None
    score: float
    match_reason: FolderMatchReason


class FolderSearchResponse(BaseModel):
    query: str
    items: list[FolderSearchHit] = Field(default_factory=list)
    total: int = 0
    used_semantic: bool = False


@dataclass(slots=True)
class _MutableFolderNode:
    path: str
    name: str
    direct_count: int = 0
    total_count: int = 0
    cover_rank: str | None = None
    children_map: dict[str, _MutableFolderNode] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _FlatFolderEntry:
    library_id: int
    library_name: str
    folder_path: str
    leaf_name: str
    asset_count: int
    direct_count: int
    cover_asset_id: int | None


@dataclass(frozen=True, slots=True)
class _IndexedFolderEntry:
    entry: _FlatFolderEntry
    leaf_tok: _TokenizedText
    path_tok: _TokenizedText
    parent_variants: tuple[frozenset[str], ...]
    leaf_variant_pos: dict[str, int]
    path_variant_pos: dict[str, int]
    leaf_flat_tokens: tuple[tuple[str, int, frozenset[str]], ...]
    parent_flat_tokens: tuple[tuple[str, int, frozenset[str]], ...]
    display_text: str


@dataclass(slots=True)
class _FolderEmbeddingCacheEntry:
    texts: tuple[str, ...]
    text_to_idx: dict[str, int]
    matrix: np.ndarray  # float32[M, D], L2-normalized, C-contiguous
    embedder_ref: Any = None


def clear_folder_search_cache() -> None:
    """Clear the process-local in-memory folder search index and embedding caches."""
    with _SEARCH_EMBED_LOCK:
        _SEARCH_EMBED_CACHE.clear()
    with _SEARCH_INDEX_LOCK:
        _SEARCH_INDEX_CACHE.clear()


def clear_folder_tree_cache() -> None:
    """Clear the process-local in-memory folder tree and folder search embedding caches."""
    with _TREE_CACHE_LOCK:
        _TREE_CACHE.clear()
    clear_folder_search_cache()


def normalize_folder_path(raw: str | None) -> str:
    """Normalize a relative POSIX folder path while preserving spaces and special characters.

    Raises ValueError on null bytes or parent-traversal ('..') segments.
    """
    if not raw:
        return ""
    if "\x00" in raw:
        raise ValueError("Invalid folder_path: null byte not allowed")

    normalized = raw.replace("\\", "/").strip("/")
    if not normalized or normalized == ".":
        return ""

    parts: list[str] = []
    for part in normalized.split("/"):
        if part == "" or part == ".":
            continue
        if part == "..":
            raise ValueError("Invalid folder_path: path traversal segment '..' not allowed")
        parts.append(part)
    return "/".join(parts)


def _natural_sort_key(name: str) -> tuple[tuple[tuple[int, int | str], ...], str, str]:
    folded = name.casefold()
    chunks: list[tuple[int, int | str]] = []
    for token in _NATURAL_SPLIT_RE.split(folded):
        if not token:
            continue
        if token.isdigit():
            chunks.append((0, int(token)))
        else:
            chunks.append((1, token))
    return (tuple(chunks), folded, name)


def _extract_cover_asset_id(cover_rank: str | None) -> int | None:
    if not cover_rank:
        return None
    try:
        return int(cover_rank.rsplit("|", 1)[1])
    except (IndexError, ValueError):
        return None


def _pick_better_rank(current: str | None, candidate: str | None) -> str | None:
    if candidate is None:
        return current
    if current is None or candidate > current:
        return candidate
    return current


def _database_identity(conn: sqlite3.Connection) -> str:
    row = conn.execute("PRAGMA database_list").fetchone()
    if row is not None:
        db_file = str(row["file"] or "")
        if db_file:
            return db_file
    return f"memory:{id(conn)}"


def _finalize_subtree(root: _MutableFolderNode) -> list[FolderNode]:
    """Roll up total_count and cover_asset_id bottom-up and materialize sorted FolderNodes."""
    # Iterative post-order traversal avoids recursion limits on very deep trees.
    post_order: list[_MutableFolderNode] = []
    stack: list[_MutableFolderNode] = [root]
    while stack:
        node = stack.pop()
        post_order.append(node)
        stack.extend(node.children_map.values())

    built_children: dict[int, list[FolderNode]] = {}
    for node in reversed(post_order):
        sorted_children = sorted(
            node.children_map.values(),
            key=lambda child: _natural_sort_key(child.name),
        )
        total = node.direct_count
        best_rank = node.cover_rank
        materialized: list[FolderNode] = []

        for child in sorted_children:
            total += child.total_count
            best_rank = _pick_better_rank(best_rank, child.cover_rank)
            materialized.append(
                FolderNode(
                    path=child.path,
                    name=child.name,
                    direct_count=child.direct_count,
                    total_count=child.total_count,
                    cover_asset_id=_extract_cover_asset_id(child.cover_rank),
                    children=built_children.pop(id(child), []),
                )
            )

        node.total_count = total
        node.cover_rank = best_rank
        built_children[id(node)] = materialized

    return built_children.get(id(root), [])


def get_folder_tree(conn: sqlite3.Connection) -> FolderTreeResponse:
    """Return nested folder hierarchy for all libraries using a single SQL pass + fingerprint cache."""
    lib_rows = conn.execute(
        """
        SELECT id, name, root_path, updated_at
        FROM libraries
        ORDER BY id ASC
        """
    ).fetchall()

    sig_row = conn.execute(
        """
        SELECT
            COUNT(*) AS total_active,
            COALESCE(MAX(id), 0) AS max_asset_id,
            COALESCE(MAX(updated_at), '') AS max_updated_at
        FROM assets
        WHERE status = 'active' AND primary_asset_id IS NULL
        """
    ).fetchone()

    total_active = int(sig_row["total_active"]) if sig_row is not None else 0
    max_asset_id = int(sig_row["max_asset_id"]) if sig_row is not None else 0
    max_updated_at = str(sig_row["max_updated_at"]) if sig_row is not None else ""

    libs_sig = tuple(
        (int(r["id"]), str(r["name"]), str(r["root_path"]), str(r["updated_at"]))
        for r in lib_rows
    )
    cache_key = (
        _database_identity(conn),
        libs_sig,
        total_active,
        max_asset_id,
        max_updated_at,
    )

    with _TREE_CACHE_LOCK:
        cached = _TREE_CACHE.get(cache_key)
        if cached is not None:
            _TREE_CACHE.move_to_end(cache_key)
            return cached

    roots_by_lib: dict[int, _MutableFolderNode] = {}
    lib_meta: list[tuple[int, str, str]] = []
    for lib in lib_rows:
        lid = int(lib["id"])
        lname = str(lib["name"])
        lroot = str(lib["root_path"])
        lib_meta.append((lid, lname, lroot))
        roots_by_lib[lid] = _MutableFolderNode(path="", name=lname)

    if total_active > 0 and roots_by_lib:
        dir_rows = conn.execute(
            """
            SELECT
                library_id,
                dir_path,
                COUNT(*) AS direct_count,
                MAX(
                    CASE WHEN media_type = 'photo' THEN '1|' ELSE '0|' END
                    || captured_at_utc || '|'
                    || printf('%020d', id)
                ) AS cover_rank
            FROM assets
            WHERE status = 'active' AND primary_asset_id IS NULL
            GROUP BY library_id, dir_path
            """
        ).fetchall()

        for row in dir_rows:
            lid = int(row["library_id"])
            root_node = roots_by_lib.get(lid)
            if root_node is None:
                continue

            raw_dir = str(row["dir_path"] or "")
            try:
                norm_dir = normalize_folder_path(raw_dir)
            except ValueError:
                continue

            count = int(row["direct_count"])
            cover_rank = str(row["cover_rank"]) if row["cover_rank"] is not None else None

            if not norm_dir:
                root_node.direct_count += count
                root_node.cover_rank = _pick_better_rank(root_node.cover_rank, cover_rank)
                continue

            current = root_node
            parts = norm_dir.split("/")
            prefix_parts: list[str] = []
            for segment in parts:
                prefix_parts.append(segment)
                child = current.children_map.get(segment)
                if child is None:
                    child = _MutableFolderNode(
                        path="/".join(prefix_parts),
                        name=segment,
                    )
                    current.children_map[segment] = child
                current = child

            current.direct_count += count
            current.cover_rank = _pick_better_rank(current.cover_rank, cover_rank)

    libraries_out: list[LibraryFolderRoot] = []
    for lid, lname, lroot in lib_meta:
        root_node = roots_by_lib[lid]
        children = _finalize_subtree(root_node)
        libraries_out.append(
            LibraryFolderRoot(
                library_id=lid,
                library_name=lname,
                root_path=lroot,
                direct_count=root_node.direct_count,
                total_count=root_node.total_count,
                cover_asset_id=_extract_cover_asset_id(root_node.cover_rank),
                children=children,
            )
        )

    result = FolderTreeResponse(libraries=libraries_out)

    with _TREE_CACHE_LOCK:
        _TREE_CACHE[cache_key] = result
        _TREE_CACHE.move_to_end(cache_key)
        while len(_TREE_CACHE) > _MAX_TREE_CACHE_ENTRIES:
            _TREE_CACHE.popitem(last=False)

    return result


def list_folder_assets(
    conn: sqlite3.Connection,
    *,
    library_id: int,
    folder_path: str = "",
    include_subfolders: bool = True,
    sort: FolderSort = "newest",
    flag: FlagValue | None = None,
    limit: int = 80,
    offset: int = 0,
) -> FolderAssetsResponse:
    """Return paginated AssetSummary rows inside a library folder using B-tree rel_path range scans."""
    norm_path = normalize_folder_path(folder_path)
    clamped_limit = max(1, min(int(limit), 500))
    clamped_offset = max(0, int(offset))

    scope_clauses: list[str] = [
        "a.library_id = ?",
        "a.status = 'active'",
        "a.primary_asset_id IS NULL",
    ]
    scope_params: list[Any] = [int(library_id)]

    if norm_path:
        # ASCII '/' is 47 and '0' is 48, so [prefix, folder + '0') is an exact prefix range
        # using UNIQUE(library_id, rel_path) with zero LIKE wildcard hazards (%, _).
        prefix = f"{norm_path}/"
        upper_bound = f"{norm_path}0"
        scope_clauses.append("a.rel_path >= ? AND a.rel_path < ?")
        scope_params.extend([prefix, upper_bound])
        if not include_subfolders:
            scope_clauses.append("instr(substr(a.rel_path, ?), '/') = 0")
            scope_params.append(len(prefix) + 1)
    elif not include_subfolders:
        scope_clauses.append("instr(a.rel_path, '/') = 0")

    scope_where_sql = " AND ".join(scope_clauses)
    rejected_count = int(
        conn.execute(
            f"SELECT COUNT(*) FROM assets a WHERE {scope_where_sql} AND a.flag = 'reject'",
            scope_params,
        ).fetchone()[0]
    )

    where_clauses = list(scope_clauses)
    params = list(scope_params)
    if flag is not None:
        where_clauses.append("a.flag = ?")
        params.append(flag)

    where_sql = " AND ".join(where_clauses)

    total = int(
        conn.execute(
            f"SELECT COUNT(*) FROM assets a WHERE {where_sql}",
            params,
        ).fetchone()[0]
    )

    if sort == "oldest":
        order_sql = "a.captured_at_utc ASC, a.id ASC"
    elif sort == "filename":
        order_sql = "a.filename COLLATE NOCASE ASC, a.rel_path COLLATE NOCASE ASC, a.id ASC"
    else:
        order_sql = "a.captured_at_utc DESC, a.id DESC"

    page_params = [*params, clamped_limit + 1, clamped_offset]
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
        FROM assets a
        LEFT JOIN burst_groups bg ON bg.id = a.burst_group_id
        LEFT JOIN asset_locations l ON l.asset_id = a.id
        LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
        WHERE {where_sql}
        ORDER BY {order_sql}
        LIMIT ? OFFSET ?
        """,
        page_params,
    ).fetchall()

    has_more = len(rows) > clamped_limit
    page_rows = rows[:clamped_limit]
    items = [row_to_summary(row) for row in page_rows]
    next_offset = (clamped_offset + len(items)) if has_more else None

    return FolderAssetsResponse(
        items=items,
        total=total,
        rejected_count=rejected_count,
        has_more=has_more,
        next_offset=next_offset,
    )


# ---------------------------------------------------------------------------
# Multi-Token Fuzzy (Layer 1) + Semantic bge-small (Layer 2) Folder Search
# ---------------------------------------------------------------------------


def _folder_cover_url(cover_asset_id: int | None) -> str | None:
    if cover_asset_id is None:
        return None
    return f"/media/proxy/{cover_asset_id}/micro_320"


def _flatten_folder_tree(
    tree: FolderTreeResponse,
    *,
    library_id: int | None = None,
) -> list[_FlatFolderEntry]:
    """Flatten nested FolderTreeResponse into a list of folder entries across libraries."""
    entries: list[_FlatFolderEntry] = []
    for lib in tree.libraries:
        if library_id is not None and lib.library_id != int(library_id):
            continue
        stack: list[FolderNode] = list(reversed(lib.children))
        while stack:
            node = stack.pop()
            entries.append(
                _FlatFolderEntry(
                    library_id=lib.library_id,
                    library_name=lib.library_name,
                    folder_path=node.path,
                    leaf_name=node.name,
                    asset_count=node.total_count,
                    direct_count=node.direct_count,
                    cover_asset_id=node.cover_asset_id,
                )
            )
            if node.children:
                stack.extend(reversed(node.children))
    return entries


def list_folders_flat(
    conn: sqlite3.Connection,
    *,
    library_id: int | None = None,
    limit: int = 50,
) -> FolderSearchResponse:
    """Return a flat listing of folders (used by GET /api/folders when q is omitted)."""
    clamped_limit = max(1, min(int(limit), 500))
    tree = get_folder_tree(conn)
    entries = _flatten_folder_tree(tree, library_id=library_id)
    hits = [
        FolderSearchHit(
            library_id=entry.library_id,
            library_name=entry.library_name,
            folder_path=entry.folder_path,
            leaf_name=entry.leaf_name,
            asset_count=entry.asset_count,
            direct_count=entry.direct_count,
            cover_asset_id=entry.cover_asset_id,
            cover_url=_folder_cover_url(entry.cover_asset_id),
            score=1.0,
            match_reason="exact",
        )
        for entry in entries[:clamped_limit]
    ]
    return FolderSearchResponse(
        query="",
        items=hits,
        total=len(entries),
        used_semantic=False,
    )


def _normalize_text_for_tokens(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    no_diacritics = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    unified_apos = _APOSTROPHE_RE.sub("'", no_diacritics)
    split_acronyms = _CAMEL_ACRONYM_RE.sub(r"\1 \2", unified_apos)
    split_camel = _CAMEL_LOWER_UPPER_RE.sub(r"\1 \2", split_acronyms)
    return split_camel.casefold()


@dataclass(frozen=True, slots=True)
class _TokenizedText:
    canonical_tokens: tuple[str, ...]
    collapsed_tokens: tuple[str, ...]
    token_variants: tuple[frozenset[str], ...]
    norm_phrase: str
    collapsed_phrase: str


def _tokenize_folder_text(text: str) -> _TokenizedText:
    """Tokenize folder/query text normalizing apostrophes, diacritics, camelCase, and separators."""
    folded = _normalize_text_for_tokens(text)
    raw_tokens = _RAW_TOKEN_RE.findall(folded)
    canonical: list[str] = []
    collapsed_list: list[str] = []
    variants_list: list[frozenset[str]] = []

    for raw in raw_tokens:
        if "'" in raw:
            collapsed = raw.replace("'", "")
            if not collapsed:
                continue
            if raw.endswith("'s") and len(raw) >= 4:
                base = raw[:-2].replace("'", "")
                canon = base if base else collapsed
                variants = frozenset(v for v in (canon, collapsed) if v)
            elif raw.endswith("'"):
                canon = collapsed
                variants = frozenset({canon})
            else:
                canon = collapsed
                parts = [p for p in raw.split("'") if len(p) >= 2]
                variants = frozenset({canon, *parts})
            canonical.append(canon)
            collapsed_list.append(collapsed)
            variants_list.append(variants)
        else:
            canonical.append(raw)
            collapsed_list.append(raw)
            variants_list.append(frozenset({raw}))

    return _TokenizedText(
        canonical_tokens=tuple(canonical),
        collapsed_tokens=tuple(collapsed_list),
        token_variants=tuple(variants_list),
        norm_phrase=" ".join(canonical),
        collapsed_phrase=" ".join(collapsed_list),
    )


def _get_indexed_folders(
    tree: FolderTreeResponse,
    *,
    library_id: int | None = None,
) -> tuple[_IndexedFolderEntry, ...]:
    """Return cached pre-tokenized folder entries for fast (<1 ms) Layer 1 & Layer 2 queries."""
    norm_lib_id = int(library_id) if library_id is not None else None
    cache_key = (id(tree), norm_lib_id)
    with _SEARCH_INDEX_LOCK:
        cached = _SEARCH_INDEX_CACHE.get(cache_key)
        if cached is not None and cached[0] is tree:
            _SEARCH_INDEX_CACHE.move_to_end(cache_key)
            return cached[1]

    flat_entries = _flatten_folder_tree(tree, library_id=norm_lib_id)
    indexed: list[_IndexedFolderEntry] = []
    for entry in flat_entries:
        leaf_tok = _tokenize_folder_text(entry.leaf_name)
        path_tok = _tokenize_folder_text(entry.folder_path)
        parent_len = max(0, len(path_tok.token_variants) - len(leaf_tok.token_variants))
        parent_variants = path_tok.token_variants[:parent_len]

        leaf_variant_pos: dict[str, int] = {}
        leaf_flat_tokens: list[tuple[str, int, frozenset[str]]] = []
        for idx, f_variants in enumerate(leaf_tok.token_variants):
            for ft in f_variants:
                leaf_variant_pos.setdefault(ft, idx)
                leaf_flat_tokens.append((ft, idx, frozenset(ft)))

        path_variant_pos: dict[str, int] = {}
        for idx, f_variants in enumerate(path_tok.token_variants):
            for ft in f_variants:
                path_variant_pos.setdefault(ft, idx)

        parent_flat_tokens: list[tuple[str, int, frozenset[str]]] = []
        for idx, f_variants in enumerate(parent_variants):
            for ft in f_variants:
                parent_flat_tokens.append((ft, idx, frozenset(ft)))

        indexed.append(
            _IndexedFolderEntry(
                entry=entry,
                leaf_tok=leaf_tok,
                path_tok=path_tok,
                parent_variants=parent_variants,
                leaf_variant_pos=leaf_variant_pos,
                path_variant_pos=path_variant_pos,
                leaf_flat_tokens=tuple(leaf_flat_tokens),
                parent_flat_tokens=tuple(parent_flat_tokens),
                display_text=_folder_display_text_for_embed(entry),
            )
        )

    result = tuple(indexed)
    with _SEARCH_INDEX_LOCK:
        _SEARCH_INDEX_CACHE[cache_key] = (tree, result)
        _SEARCH_INDEX_CACHE.move_to_end(cache_key)
        while len(_SEARCH_INDEX_CACHE) > _MAX_INDEX_CACHE_ENTRIES:
            _SEARCH_INDEX_CACHE.popitem(last=False)
    return result


def _damerau_levenshtein_similarity(
    a: str,
    b: str,
    *,
    a_chars: frozenset[str],
    b_chars: frozenset[str],
    min_sim: float,
) -> float:
    """Return fuzzy similarity >= min_sim (or 0.0) using fast length & char-set pruning."""
    if a == b:
        return 1.0
    la, lb = len(a), len(b)
    if la == 0 or lb == 0:
        return 0.0
    max_len = la if la >= lb else lb
    max_dist = int(max_len * (1.0 - min_sim) + 1e-9)
    if max_dist < 1:
        max_dist = 1
    if abs(la - lb) > max_dist:
        return 0.0
    # Lower bound on edit distance from distinct character differences
    if len(a_chars - b_chars) > max_dist or len(b_chars - a_chars) > max_dist:
        return 0.0

    # Optimal string alignment distance (adjacent transposition = cost 1)
    prev_prev = [0] * (lb + 1)
    prev = list(range(lb + 1))
    curr = [0] * (lb + 1)
    for i in range(1, la + 1):
        curr[0] = i
        ai = a[i - 1]
        row_min = i
        for j in range(1, lb + 1):
            cost = 0 if ai == b[j - 1] else 1
            best = prev[j] + 1
            ins = curr[j - 1] + 1
            if ins < best:
                best = ins
            sub = prev[j - 1] + cost
            if sub < best:
                best = sub
            if i > 1 and j > 1 and ai == b[j - 2] and a[i - 2] == b[j - 1]:
                trans = prev_prev[j - 2] + 1
                if trans < best:
                    best = trans
            curr[j] = best
            if best < row_min:
                row_min = best
        if row_min > max_dist + 1:
            return 0.0
        prev_prev, prev, curr = prev, curr, prev_prev

    dl_ratio = 1.0 - (prev[lb] / max_len)
    if dl_ratio >= min_sim:
        return dl_ratio
    sm_ratio = SequenceMatcher(None, a, b).ratio()
    return sm_ratio if sm_ratio >= min_sim else 0.0


def _best_token_match_indexed(
    q_items: tuple[tuple[str, frozenset[str]], ...],
    variant_pos: dict[str, int],
    flat_tokens: tuple[tuple[str, int, frozenset[str]], ...],
) -> tuple[float, str, int]:
    """Return (score, kind, position) for matching one query token against pre-indexed target tokens."""
    # 1. O(1) exact token match (including apostrophe canonical/collapsed variants)
    for qt, _q_chars in q_items:
        pos = variant_pos.get(qt)
        if pos is not None:
            return 1.0, "exact", pos

    # 2. Prefix match (len >= 2)
    best_prefix_score = 0.0
    best_prefix_idx = -1
    for qt, _q_chars in q_items:
        q_len = len(qt)
        if q_len < 2:
            continue
        for ft, idx, _f_chars in flat_tokens:
            f_len = len(ft)
            if f_len > q_len and ft.startswith(qt):
                sc = 0.82 + 0.12 * (q_len / f_len)
                if sc > best_prefix_score:
                    best_prefix_score = sc
                    best_prefix_idx = idx
    if best_prefix_idx >= 0:
        return best_prefix_score, "prefix", best_prefix_idx

    # 3. Fuzzy edit similarity (typos/transpositions) & long internal substring
    best_fuzzy_score = 0.0
    best_fuzzy_idx = -1
    for qt, q_chars in q_items:
        q_len = len(qt)
        if q_len < 3:
            continue
        min_sim = 0.80 if q_len == 3 else 0.74
        for ft, idx, f_chars in flat_tokens:
            f_len = len(ft)
            if f_len < 3:
                continue
            sim = _damerau_levenshtein_similarity(
                qt,
                ft,
                a_chars=q_chars,
                b_chars=f_chars,
                min_sim=min_sim,
            )
            if sim >= min_sim:
                sc = 0.62 + 0.24 * min(1.0, (sim - 0.72) / 0.28)
                if sc > best_fuzzy_score:
                    best_fuzzy_score = sc
                    best_fuzzy_idx = idx
            elif q_len >= 4 and qt in ft and (q_len / f_len) >= 0.45:
                sc = 0.58 + 0.12 * (q_len / f_len)
                if sc > best_fuzzy_score:
                    best_fuzzy_score = sc
                    best_fuzzy_idx = idx

    if best_fuzzy_idx >= 0:
        return best_fuzzy_score, "fuzzy", best_fuzzy_idx
    return 0.0, "none", -1


def _phrase_in_text(needle: str, haystack: str) -> bool:
    if not needle or not haystack:
        return False
    return f" {needle} " in f" {haystack} "


def _score_folder_layer1(
    q_tok: _TokenizedText,
    q_prepared: tuple[tuple[tuple[str, frozenset[str]], ...], ...],
    indexed: _IndexedFolderEntry,
) -> tuple[float, FolderMatchReason | None]:
    """Layer 1 normalized multi-token & fuzzy scoring (<1 ms)."""
    if not q_tok.canonical_tokens:
        return 0.0, None

    leaf_tok = indexed.leaf_tok
    path_tok = indexed.path_tok

    # 1. Exact full leaf/path match
    if (
        q_tok.norm_phrase == leaf_tok.norm_phrase
        or q_tok.collapsed_phrase == leaf_tok.collapsed_phrase
    ):
        return 1.0, "exact"
    if (
        q_tok.norm_phrase == path_tok.norm_phrase
        or q_tok.collapsed_phrase == path_tok.collapsed_phrase
    ):
        return 0.97, "exact"

    # 2. Exact contiguous phrase match inside leaf or path
    if _phrase_in_text(q_tok.norm_phrase, leaf_tok.norm_phrase) or _phrase_in_text(
        q_tok.collapsed_phrase, leaf_tok.collapsed_phrase
    ):
        ratio = min(1.0, len(q_tok.norm_phrase) / max(len(leaf_tok.norm_phrase), 1))
        return round(0.92 + 0.05 * ratio, 4), "exact"

    if _phrase_in_text(q_tok.norm_phrase, path_tok.norm_phrase) or _phrase_in_text(
        q_tok.collapsed_phrase, path_tok.collapsed_phrase
    ):
        ratio = min(1.0, len(q_tok.norm_phrase) / max(len(path_tok.norm_phrase), 1))
        return round(0.89 + 0.03 * ratio, 4), "exact"

    # 3. Token-by-token evaluation: match leaf first, only fall back to parent segments when needed
    q_count = len(q_prepared)
    parent_offset = len(indexed.parent_variants)
    leaf_matches: list[tuple[float, str, int]] = []
    path_matches: list[tuple[float, str, int]] = []

    for q_items in q_prepared:
        lm = _best_token_match_indexed(
            q_items,
            indexed.leaf_variant_pos,
            indexed.leaf_flat_tokens,
        )
        leaf_matches.append(lm)
        if lm[1] == "exact" or not indexed.parent_flat_tokens:
            path_matches.append((lm[0], lm[1], lm[2] + parent_offset if lm[2] >= 0 else -1))
        else:
            # Check parent segments only if leaf wasn't already an exact token match
            pm = _best_token_match_indexed(
                q_items,
                indexed.path_variant_pos,
                indexed.parent_flat_tokens,
            )
            if (pm[1] == "exact" and pm[2] < parent_offset) or pm[0] > lm[0]:
                path_matches.append(pm)
            else:
                path_matches.append((lm[0], lm[1], lm[2] + parent_offset if lm[2] >= 0 else -1))

    # 3a. All query tokens exact-matched in leaf (any order, any intervening words!)
    if all(m[1] == "exact" for m in leaf_matches):
        positions = [m[2] for m in leaf_matches]
        in_order = all(positions[i] <= positions[i + 1] for i in range(len(positions) - 1))
        order_bonus = 0.03 if in_order else 0.0
        compactness = min(1.0, q_count / max(len(leaf_tok.canonical_tokens), 1))
        return round(0.82 + order_bonus + 0.04 * compactness, 4), "tokens"

    # 3b. All query tokens exact-matched across full folder path (e.g., "2025 birthday")
    if all(m[1] == "exact" for m in path_matches):
        positions = [m[2] for m in path_matches]
        in_order = all(positions[i] <= positions[i + 1] for i in range(len(positions) - 1))
        leaf_exact = sum(1 for m in leaf_matches if m[1] == "exact")
        order_bonus = 0.025 if in_order else 0.0
        leaf_bonus = 0.035 * (leaf_exact / q_count)
        return round(0.75 + order_bonus + leaf_bonus, 4), "tokens"

    # 4. Prefix / fuzzy token matches across all tokens
    if all(m[0] > 0.0 for m in leaf_matches):
        avg_sc = sum(m[0] for m in leaf_matches) / q_count
        return round(0.52 + 0.21 * avg_sc, 4), "fuzzy"

    if all(m[0] > 0.0 for m in path_matches):
        avg_sc = sum(m[0] for m in path_matches) / q_count
        leaf_hits = sum(1 for m in leaf_matches if m[0] > 0.0)
        return round(0.48 + 0.19 * avg_sc + 0.03 * (leaf_hits / q_count), 4), "fuzzy"

    # 5. Partial multi-token coverage (>= 50% of query tokens matched, e.g. "evie's birthday party")
    if q_count >= 2:
        matched_scores = [m[0] for m in path_matches if m[0] > 0.0]
        matched_cnt = len(matched_scores)
        coverage = matched_cnt / q_count
        if matched_cnt >= 1 and coverage >= 0.5:
            avg_matched = sum(matched_scores) / matched_cnt
            leaf_hits = sum(1 for m in leaf_matches if m[0] > 0.0)
            leaf_bonus = 0.04 * (leaf_hits / q_count)
            return round(0.26 + 0.26 * coverage * avg_matched + leaf_bonus, 4), "fuzzy"

    return 0.0, None


def _folder_display_text_for_embed(folder: _FlatFolderEntry) -> str:
    """Produce clean, readable folder text for bge-small semantic embedding."""
    cleaned = folder.folder_path.replace("/", " ").replace("_", " ").replace("-", " ")
    return " ".join(cleaned.split()) or folder.leaf_name


def _coerce_normalized_vector(raw: Any) -> np.ndarray | None:
    if raw is None:
        return None
    if isinstance(raw, (bytes, bytearray, memoryview)):
        arr = np.frombuffer(raw, dtype=np.float32).copy()
    else:
        arr = np.asarray(raw, dtype=np.float32).reshape(-1)
    if arr.size == 0 or not np.all(np.isfinite(arr)):
        return None
    norm = float(np.linalg.norm(arr))
    if norm > 0.0:
        arr = arr / norm
    return arr.astype(np.float32, copy=False)


def _embed_texts(
    texts: list[str],
    *,
    embedder: Callable[[str], Any] | Any | None,
) -> tuple[np.ndarray | None, Any]:
    """Embed a batch of texts using injectable embedder or CPU-only fastembed bge-small."""
    if not texts:
        return None, None

    if embedder is not None:
        try:
            if hasattr(embedder, "embed") and callable(embedder.embed):
                raw_vecs = list(embedder.embed(texts))
            elif callable(embedder):
                raw_vecs = [embedder(t) for t in texts]
            else:
                return None, None
        except Exception as exc:
            logger.debug("Injected folder embedder failed, falling back to Layer 1: %s", exc)
            return None, None

        vecs: list[np.ndarray] = []
        expected_dim: int | None = None
        for rv in raw_vecs:
            vec = _coerce_normalized_vector(rv)
            if vec is None:
                return None, None
            if expected_dim is None:
                expected_dim = int(vec.shape[0])
            elif int(vec.shape[0]) != expected_dim:
                return None, None
            vecs.append(vec)
        return np.ascontiguousarray(np.vstack(vecs), dtype=np.float32), embedder

    try:
        from mirrormere.worker.handlers.embeddings import (
            DEFAULT_TEXT_EMBED_MODEL,
            _get_cpu_text_embedder,
        )

        model = _get_cpu_text_embedder(DEFAULT_TEXT_EMBED_MODEL)
        raw_vecs = list(model.embed(texts))
    except Exception as exc:
        logger.debug("Default bge-small folder embedder unavailable, falling back to Layer 1: %s", exc)
        return None, None

    vecs = []
    for rv in raw_vecs:
        vec = _coerce_normalized_vector(rv)
        if vec is None:
            return None, None
        vecs.append(vec)
    if not vecs:
        return None, None
    return np.ascontiguousarray(np.vstack(vecs), dtype=np.float32), None


def _get_or_build_folder_embeddings(
    conn: sqlite3.Connection,
    unique_texts: tuple[str, ...],
    *,
    embedder: Callable[[str], Any] | Any | None,
) -> _FolderEmbeddingCacheEntry | None:
    """Return cached normalized folder embeddings keyed by (db_key, folder_signature, embedder)."""
    if not unique_texts:
        return None

    db_key = _database_identity(conn)
    sig_hash = hashlib.sha256("\n".join(unique_texts).encode("utf-8")).hexdigest()
    embedder_key: tuple[Any, ...] = (
        ("custom", id(embedder)) if embedder is not None else ("default", "bge-small")
    )
    cache_key = (db_key, sig_hash, embedder_key)

    with _SEARCH_EMBED_LOCK:
        cached = _SEARCH_EMBED_CACHE.get(cache_key)
        if cached is not None and (embedder is None or cached.embedder_ref is embedder):
            _SEARCH_EMBED_CACHE.move_to_end(cache_key)
            return cached

    matrix, ref = _embed_texts(list(unique_texts), embedder=embedder)
    if matrix is None:
        return None

    entry = _FolderEmbeddingCacheEntry(
        texts=unique_texts,
        text_to_idx={text: idx for idx, text in enumerate(unique_texts)},
        matrix=matrix,
        embedder_ref=ref,
    )
    with _SEARCH_EMBED_LOCK:
        _SEARCH_EMBED_CACHE[cache_key] = entry
        _SEARCH_EMBED_CACHE.move_to_end(cache_key)
        while len(_SEARCH_EMBED_CACHE) > _MAX_EMBED_CACHE_ENTRIES:
            _SEARCH_EMBED_CACHE.popitem(last=False)
    return entry


def search_folders(
    conn: sqlite3.Connection,
    query: str,
    *,
    library_id: int | None = None,
    limit: int = 50,
    embedder: Callable[[str], Any] | Any | None = None,
) -> FolderSearchResponse:
    """Search folders via Layer 1 normalized multi-token/fuzzy scoring + Layer 2 bge-small RRF."""
    cleaned_query = (query or "").strip()
    clamped_limit = max(1, min(int(limit), 500))
    if not cleaned_query:
        return FolderSearchResponse(query="", items=[], total=0, used_semantic=False)

    tree = get_folder_tree(conn)
    indexed_entries = _get_indexed_folders(tree, library_id=library_id)
    if not indexed_entries:
        return FolderSearchResponse(query=cleaned_query, items=[], total=0, used_semantic=False)
    entries = [ix.entry for ix in indexed_entries]

    q_tok = _tokenize_folder_text(cleaned_query)
    q_prepared = tuple(
        tuple((qt, frozenset(qt)) for qt in qv) for qv in q_tok.token_variants
    )

    # Layer 1: Fast normalized multi-token & fuzzy scoring (<1 ms)
    l1_results: dict[int, tuple[float, FolderMatchReason]] = {}
    for idx, indexed in enumerate(indexed_entries):
        l1_score, l1_reason = _score_folder_layer1(q_tok, q_prepared, indexed)
        if l1_reason is not None and l1_score > 0.0:
            l1_results[idx] = (l1_score, l1_reason)

    l1_ranked_indices = sorted(
        l1_results.keys(),
        key=lambda i: (
            -l1_results[i][0],
            -entries[i].asset_count,
            _natural_sort_key(entries[i].folder_path),
        ),
    )
    l1_ranks = {idx: rank for rank, idx in enumerate(l1_ranked_indices, start=1)}

    # Layer 2: Cached CPU bge-small semantic embedding match + RRF fusion
    used_semantic = False
    l2_scores: dict[int, float] = {}
    l2_ranks: dict[int, int] = {}

    display_texts = [ix.display_text for ix in indexed_entries]
    unique_texts = tuple(dict.fromkeys(display_texts))
    cache_entry = _get_or_build_folder_embeddings(conn, unique_texts, embedder=embedder)

    if cache_entry is not None:
        q_matrix, _ = _embed_texts([cleaned_query], embedder=embedder)
        if q_matrix is not None and q_matrix.shape[1] == cache_entry.matrix.shape[1]:
            used_semantic = True
            q_vec = q_matrix[0]
            sims = cache_entry.matrix @ q_vec
            min_cos = (
                _CUSTOM_SEMANTIC_MIN_COSINE
                if embedder is not None
                else _DEFAULT_SEMANTIC_MIN_COSINE
            )
            for idx, dtext in enumerate(display_texts):
                t_idx = cache_entry.text_to_idx[dtext]
                sim = float(sims[t_idx])
                if sim >= min_cos:
                    l2_scores[idx] = sim

            l2_ranked_indices = sorted(
                l2_scores.keys(),
                key=lambda i: (
                    -l2_scores[i],
                    -entries[i].asset_count,
                    _natural_sort_key(entries[i].folder_path),
                ),
            )
            l2_ranks = {idx: rank for rank, idx in enumerate(l2_ranked_indices, start=1)}

    candidate_indices = set(l1_results.keys()) | set(l2_scores.keys())
    if not candidate_indices:
        return FolderSearchResponse(
            query=cleaned_query,
            items=[],
            total=0,
            used_semantic=used_semantic,
        )

    scored_candidates: list[tuple[float, float, float, int, FolderMatchReason]] = []
    for idx in candidate_indices:
        l1_pair = l1_results.get(idx)
        cos_sim = l2_scores.get(idx, 0.0)

        if not used_semantic:
            assert l1_pair is not None
            final_score = round(l1_pair[0], 4)
            reason: FolderMatchReason = l1_pair[1]
            l1_raw = l1_pair[0]
        else:
            r1 = l1_ranks.get(idx)
            r2 = l2_ranks.get(idx)
            rrf_raw = 0.0
            if l1_pair is not None and r1 is not None:
                l1_raw, reason = l1_pair
                if reason == "exact":
                    w1 = 2.2 + 0.3 * l1_raw
                elif reason == "tokens":
                    w1 = 1.3 + 0.3 * l1_raw
                else:
                    w1 = 0.6 + 0.5 * l1_raw
                rrf_raw += w1 / (_RRF_K + r1)
            else:
                l1_raw = 0.0
                reason = "semantic"

            if r2 is not None:
                w2 = 0.85 * max(0.0, min(1.0, cos_sim))
                rrf_raw += w2 / (_RRF_K + r2)

            # Scale weighted RRF smoothly into (0.0, 1.0]
            final_score = round(min(1.0, max(0.0001, rrf_raw * (_RRF_K + 1.0) / 3.35)), 4)

        scored_candidates.append((final_score, l1_raw, cos_sim, idx, reason))

    scored_candidates.sort(
        key=lambda item: (
            -item[0],
            -item[1],
            -item[2],
            -entries[item[3]].asset_count,
            _natural_sort_key(entries[item[3]].folder_path),
        )
    )

    hits = [
        FolderSearchHit(
            library_id=entries[idx].library_id,
            library_name=entries[idx].library_name,
            folder_path=entries[idx].folder_path,
            leaf_name=entries[idx].leaf_name,
            asset_count=entries[idx].asset_count,
            direct_count=entries[idx].direct_count,
            cover_asset_id=entries[idx].cover_asset_id,
            cover_url=_folder_cover_url(entries[idx].cover_asset_id),
            score=score,
            match_reason=reason,
        )
        for score, _l1, _cos, idx, reason in scored_candidates[:clamped_limit]
    ]

    return FolderSearchResponse(
        query=cleaned_query,
        items=hits,
        total=len(scored_candidates),
        used_semantic=used_semantic,
    )
