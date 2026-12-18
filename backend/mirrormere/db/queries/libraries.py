"""Library CRUD and mount-availability guardrail queries."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from mirrormere.models import LibraryCreate, LibraryOut


def _row_to_library(row: sqlite3.Row) -> LibraryOut:
    return LibraryOut(
        id=int(row["id"]),
        name=str(row["name"]),
        root_path=str(row["root_path"]),
        is_available=bool(row["is_available"]),
        is_read_only=bool(row["is_read_only"]),
        allow_in_place_xmp=bool(row["allow_in_place_xmp"]),
        include_videos=bool(row["include_videos"]),
        last_scan_at=row["last_scan_at"],
        asset_count=int(row["asset_count"]),
        created_at=str(row["created_at"]),
    )


def list_libraries(conn: sqlite3.Connection) -> list[LibraryOut]:
    """Return all configured libraries with active top-level asset counts."""
    rows = conn.execute(
        """
        SELECT
            lib.id,
            lib.name,
            lib.root_path,
            lib.is_available,
            lib.is_read_only,
            lib.allow_in_place_xmp,
            lib.include_videos,
            lib.last_scan_at,
            lib.created_at,
            (
                SELECT COUNT(*) FROM assets a
                WHERE a.library_id = lib.id
                  AND a.status = 'active'
                  AND a.primary_asset_id IS NULL
            ) AS asset_count
        FROM libraries lib
        ORDER BY lib.id ASC
        """
    ).fetchall()
    return [_row_to_library(r) for r in rows]


def get_library(conn: sqlite3.Connection, library_id: int) -> LibraryOut | None:
    """Fetch a single library by ID."""
    row = conn.execute(
        """
        SELECT
            lib.id,
            lib.name,
            lib.root_path,
            lib.is_available,
            lib.is_read_only,
            lib.allow_in_place_xmp,
            lib.include_videos,
            lib.last_scan_at,
            lib.created_at,
            (
                SELECT COUNT(*) FROM assets a
                WHERE a.library_id = lib.id
                  AND a.status = 'active'
                  AND a.primary_asset_id IS NULL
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
    cur = conn.execute(
        """
        INSERT INTO libraries (name, root_path, include_videos)
        VALUES (?, ?, ?)
        RETURNING id
        """,
        (data.name.strip(), normalized_root, 1 if data.include_videos else 0),
    )
    lib_id = int(cur.fetchone()["id"])
    created = get_library(conn, lib_id)
    assert created is not None
    return created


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
