"""Library CRUD and mount-availability guardrail queries."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from mirrormere.models import LibraryCreate, LibraryOut, LibraryUpdate


def _row_to_library(row: sqlite3.Row) -> LibraryOut:
    keys = set(row.keys())
    is_inbox = bool(row["is_inbox"]) if "is_inbox" in keys else False
    raw_role = row["role"] if "role" in keys else None
    role = str(raw_role) if raw_role in ("main", "inbox") else ("inbox" if is_inbox else "main")
    return LibraryOut(
        id=int(row["id"]),
        name=str(row["name"]),
        root_path=str(row["root_path"]),
        is_available=bool(row["is_available"]),
        is_read_only=bool(row["is_read_only"]),
        allow_in_place_xmp=bool(row["allow_in_place_xmp"]),
        include_videos=bool(row["include_videos"]),
        is_inbox=is_inbox or role == "inbox",
        role="inbox" if role == "inbox" else "main",
        settle_seconds=(
            int(row["settle_seconds"])
            if "settle_seconds" in keys and row["settle_seconds"] is not None
            else 5
        ),
        last_scan_at=row["last_scan_at"],
        asset_count=int(row["asset_count"]),
        created_at=str(row["created_at"]),
    )


def _has_inbox_ignored_table(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'inbox_ignored_assets'"
    ).fetchone()
    return row is not None


def list_libraries(conn: sqlite3.Connection) -> list[LibraryOut]:
    """Return all configured libraries with active top-level asset counts."""
    ignored_filter = (
        "AND (lib.role != 'inbox' OR NOT EXISTS (SELECT 1 FROM inbox_ignored_assets ig WHERE ig.asset_id = a.id))"
        if _has_inbox_ignored_table(conn)
        else ""
    )
    rows = conn.execute(
        f"""
        SELECT
            lib.id,
            lib.name,
            lib.root_path,
            lib.is_available,
            lib.is_read_only,
            lib.allow_in_place_xmp,
            lib.include_videos,
            lib.is_inbox,
            lib.role,
            lib.settle_seconds,
            lib.last_scan_at,
            lib.created_at,
            (
                SELECT COUNT(*) FROM assets a
                WHERE a.library_id = lib.id
                  AND a.status = 'active'
                  AND a.primary_asset_id IS NULL
                  {ignored_filter}
            ) AS asset_count
        FROM libraries lib
        ORDER BY lib.id ASC
        """
    ).fetchall()
    return [_row_to_library(r) for r in rows]


def get_library(conn: sqlite3.Connection, library_id: int) -> LibraryOut | None:
    """Fetch a single library by ID."""
    ignored_filter = (
        "AND (lib.role != 'inbox' OR NOT EXISTS (SELECT 1 FROM inbox_ignored_assets ig WHERE ig.asset_id = a.id))"
        if _has_inbox_ignored_table(conn)
        else ""
    )
    row = conn.execute(
        f"""
        SELECT
            lib.id,
            lib.name,
            lib.root_path,
            lib.is_available,
            lib.is_read_only,
            lib.allow_in_place_xmp,
            lib.include_videos,
            lib.is_inbox,
            lib.role,
            lib.settle_seconds,
            lib.last_scan_at,
            lib.created_at,
            (
                SELECT COUNT(*) FROM assets a
                WHERE a.library_id = lib.id
                  AND a.status = 'active'
                  AND a.primary_asset_id IS NULL
                  {ignored_filter}
            ) AS asset_count
        FROM libraries lib
        WHERE lib.id = ?
        """,
        (library_id,),
    ).fetchone()
    return _row_to_library(row) if row is not None else None


def create_library(conn: sqlite3.Connection, data: LibraryCreate) -> LibraryOut:
    """Register a new strictly read-only photo library root."""
    normalized_root = str(Path(data.root_path).expanduser().resolve())
    effective_role = (
        data.role if data.role in ("main", "inbox") else ("inbox" if data.is_inbox else "main")
    )
    effective_is_inbox = 1 if effective_role == "inbox" else 0
    cur = conn.execute(
        """
        INSERT INTO libraries (name, root_path, include_videos, is_inbox, role, settle_seconds)
        VALUES (?, ?, ?, ?, ?, ?)
        RETURNING id
        """,
        (
            data.name.strip(),
            normalized_root,
            1 if data.include_videos else 0,
            effective_is_inbox,
            effective_role,
            max(0, int(data.settle_seconds)),
        ),
    )
    lib_id = int(cur.fetchone()["id"])
    created = get_library(conn, lib_id)
    assert created is not None
    return created


def update_library(
    conn: sqlite3.Connection,
    library_id: int,
    data: LibraryUpdate,
) -> LibraryOut | None:
    """Update mutable metadata and Syncthing/Resilio inbox settings on a configured library."""
    existing = get_library(conn, library_id)
    if existing is None:
        return None

    updates: list[str] = []
    params: list[object] = []

    if data.name is not None:
        cleaned = data.name.strip()
        if not cleaned:
            raise ValueError("Library name must not be empty")
        updates.append("name = ?")
        params.append(cleaned)
    if data.allow_in_place_xmp is not None:
        updates.append("allow_in_place_xmp = ?")
        params.append(1 if data.allow_in_place_xmp else 0)
    if data.include_videos is not None:
        updates.append("include_videos = ?")
        params.append(1 if data.include_videos else 0)
    if data.role is not None:
        role_val = "inbox" if data.role == "inbox" else "main"
        updates.append("role = ?")
        params.append(role_val)
        updates.append("is_inbox = ?")
        params.append(1 if role_val == "inbox" else 0)
    elif data.is_inbox is not None:
        updates.append("is_inbox = ?")
        params.append(1 if data.is_inbox else 0)
        updates.append("role = ?")
        params.append("inbox" if data.is_inbox else "main")
    if data.settle_seconds is not None:
        updates.append("settle_seconds = ?")
        params.append(max(0, int(data.settle_seconds)))

    if not updates:
        return existing

    updates.append("updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')")
    params.append(library_id)
    conn.execute(f"UPDATE libraries SET {', '.join(updates)} WHERE id = ?", params)
    return get_library(conn, library_id)


def list_inbox_libraries(conn: sqlite3.Connection) -> list[LibraryOut]:
    """Return all available libraries marked as Syncthing/Resilio drop-in inboxes."""
    return [lib for lib in list_libraries(conn) if (lib.is_inbox or lib.role == "inbox") and lib.is_available]


def delete_library(conn: sqlite3.Connection, library_id: int) -> bool:
    """Remove a library from the catalog (cascades catalog rows; never touches files on disk)."""
    cur = conn.execute("DELETE FROM libraries WHERE id = ?", (library_id,))
    return cur.rowcount > 0


def set_library_available(
    conn: sqlite3.Connection,
    library_id: int,
    is_available: bool,
) -> bool:
    """Toggle library availability flag (used by >25% mass-vanish mount guardrail)."""
    cur = conn.execute(
        """
        UPDATE libraries
        SET is_available = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (1 if is_available else 0, library_id),
    )
    return cur.rowcount > 0


def set_library_allow_in_place_xmp(
    conn: sqlite3.Connection,
    library_id: int,
    allow_in_place_xmp: bool,
) -> LibraryOut | None:
    """Toggle per-library opt-in allow_in_place_xmp policy (disabled by default)."""
    cur = conn.execute(
        """
        UPDATE libraries
        SET allow_in_place_xmp = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (1 if allow_in_place_xmp else 0, library_id),
    )
    if cur.rowcount == 0:
        return None
    return get_library(conn, library_id)


def touch_library_scan(conn: sqlite3.Connection, library_id: int) -> None:
    """Record current UTC timestamp on libraries.last_scan_at."""
    conn.execute(
        """
        UPDATE libraries
        SET last_scan_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (library_id,),
    )
