"""On-demand cached local AI mask queries (Subject, Background, Sky, Depth Foreground/Background)."""

from __future__ import annotations

import sqlite3

from mirrormere.models import AssetMaskOut, MaskType


def _row_to_mask_out(row: sqlite3.Row) -> AssetMaskOut:
    aid = int(row["asset_id"])
    mtype = str(row["mask_type"])
    return AssetMaskOut(
        asset_id=aid,
        mask_type=mtype,  # type: ignore[arg-type]
        mask_url=f"/media/mask/{aid}/{mtype}",
        width=int(row["width"]),
        height=int(row["height"]),
        engine=str(row["engine"]),
        created_at=str(row["created_at"]),
    )


def upsert_asset_mask(
    conn: sqlite3.Connection,
    *,
    asset_id: int,
    mask_type: MaskType,
    rel_path: str,
    width: int,
    height: int,
    engine: str,
) -> AssetMaskOut:
    """Insert or replace a cached 8-bit matte mask for (asset_id, mask_type)."""
    row = conn.execute(
        """
        INSERT INTO asset_masks (
            asset_id, mask_type, rel_path, width, height, engine, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        ON CONFLICT(asset_id, mask_type) DO UPDATE SET
            rel_path = excluded.rel_path,
            width = excluded.width,
            height = excluded.height,
            engine = excluded.engine,
            created_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        RETURNING *
        """,
        (int(asset_id), str(mask_type), str(rel_path), int(width), int(height), str(engine)),
    ).fetchone()
    return _row_to_mask_out(row)


def list_asset_masks(conn: sqlite3.Connection, asset_id: int) -> list[AssetMaskOut]:
    """Return all cached AI masks for an asset ordered by mask_type."""
    rows = conn.execute(
        """
        SELECT * FROM asset_masks
        WHERE asset_id = ?
        ORDER BY mask_type ASC
        """,
        (int(asset_id),),
    ).fetchall()
    return [_row_to_mask_out(r) for r in rows]


def get_asset_mask(
    conn: sqlite3.Connection,
    asset_id: int,
    mask_type: MaskType,
) -> AssetMaskOut | None:
    """Return a single cached AI mask for (asset_id, mask_type) if present."""
    row = conn.execute(
        """
        SELECT * FROM asset_masks
        WHERE asset_id = ? AND mask_type = ?
        """,
        (int(asset_id), str(mask_type)),
    ).fetchone()
    return _row_to_mask_out(row) if row is not None else None


def get_asset_mask_rel_path(
    conn: sqlite3.Connection,
    asset_id: int,
    mask_type: MaskType,
) -> str | None:
    """Return the cached relative file path for a mask matte, or None."""
    row = conn.execute(
        """
        SELECT rel_path FROM asset_masks
        WHERE asset_id = ? AND mask_type = ?
        """,
        (int(asset_id), str(mask_type)),
    ).fetchone()
    return str(row["rel_path"]) if row is not None else None
