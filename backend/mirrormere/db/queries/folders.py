"""Read-only folder hierarchy tree and index-backed folder asset browsing queries."""

from __future__ import annotations

import re
import sqlite3
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field

from mirrormere.db.queries.assets import row_to_summary
from mirrormere.models import AssetSummary

FolderSort = Literal["newest", "oldest", "filename"]

_NATURAL_SPLIT_RE = re.compile(r"(\d+)")
_MAX_TREE_CACHE_ENTRIES = 8
_TREE_CACHE_LOCK = threading.Lock()
_TREE_CACHE: OrderedDict[tuple[Any, ...], FolderTreeResponse] = OrderedDict()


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
    has_more: bool = False
    next_offset: int | None = None


@dataclass(slots=True)
class _MutableFolderNode:
    path: str
    name: str
    direct_count: int = 0
    total_count: int = 0
    cover_rank: str | None = None
    children_map: dict[str, _MutableFolderNode] = field(default_factory=dict)


def clear_folder_tree_cache() -> None:
    """Clear the process-local in-memory folder tree cache."""
    with _TREE_CACHE_LOCK:
        _TREE_CACHE.clear()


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
    limit: int = 80,
    offset: int = 0,
) -> FolderAssetsResponse:
    """Return paginated AssetSummary rows inside a library folder using B-tree rel_path range scans."""
    norm_path = normalize_folder_path(folder_path)
    clamped_limit = max(1, min(int(limit), 500))
    clamped_offset = max(0, int(offset))

    where_clauses: list[str] = [
        "a.library_id = ?",
        "a.status = 'active'",
        "a.primary_asset_id IS NULL",
    ]
    params: list[Any] = [int(library_id)]

    if norm_path:
        # ASCII '/' is 47 and '0' is 48, so [prefix, folder + '0') is an exact prefix range
        # using UNIQUE(library_id, rel_path) with zero LIKE wildcard hazards (%, _).
        prefix = f"{norm_path}/"
        upper_bound = f"{norm_path}0"
        where_clauses.append("a.rel_path >= ? AND a.rel_path < ?")
        params.extend([prefix, upper_bound])
        if not include_subfolders:
            where_clauses.append("instr(substr(a.rel_path, ?), '/') = 0")
            params.append(len(prefix) + 1)
    elif not include_subfolders:
        where_clauses.append("instr(a.rel_path, '/') = 0")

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
        has_more=has_more,
        next_offset=next_offset,
    )
