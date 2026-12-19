"""Offline Map R-Tree viewport clustering, Trip Route polylines, and Local CPU OCR storage."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from mirrormere.db.queries.assets import _format_location_short, sync_asset_search_doc
from mirrormere.models import (
    AssetOcrResponse,
    MapClusterOut,
    MapClustersResponse,
    TripRoutePointOut,
    TripRouteResponse,
)

_HIGH_ZOOM_PIN_THRESHOLD = 14
_MAX_HIGH_ZOOM_PINS = 500


def _parse_blocks_json(raw: str | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    except json.JSONDecodeError:
        pass
    return []


def upsert_asset_gps_rtree(
    conn: sqlite3.Connection,
    asset_id: int,
    lat: float,
    lon: float,
) -> None:
    """Insert or update an asset's GPS point in the rtree_asset_gps virtual R-Tree index."""
    lat_f = float(lat)
    lon_f = float(lon)
    if not (-90.0 <= lat_f <= 90.0):
        raise ValueError(f"Latitude out of range [-90, 90]: {lat_f}")
    if not (-180.0 <= lon_f <= 180.0):
        raise ValueError(f"Longitude out of range [-180, 180]: {lon_f}")
    conn.execute(
        """
        INSERT OR REPLACE INTO rtree_asset_gps (asset_id, min_lat, max_lat, min_lon, max_lon)
        VALUES (?, ?, ?, ?, ?)
        """,
        (int(asset_id), lat_f, lat_f, lon_f, lon_f),
    )


def delete_asset_gps_rtree(conn: sqlite3.Connection, asset_id: int) -> None:
    """Remove an asset's GPS entry from rtree_asset_gps."""
    conn.execute("DELETE FROM rtree_asset_gps WHERE asset_id = ?", (int(asset_id),))


def _build_asset_filter_sql(
    *,
    library_id: int | None,
    year_min: int | None,
    year_max: int | None,
) -> tuple[list[str], list[Any]]:
    where = ["a.status = 'active'", "a.primary_asset_id IS NULL"]
    params: list[Any] = []
    if library_id is not None:
        where.append("a.library_id = ?")
        params.append(int(library_id))
    if year_min is not None and year_max is not None:
        where.append("a.captured_year BETWEEN ? AND ?")
        params.extend([int(year_min), int(year_max)])
    elif year_min is not None:
        where.append("a.captured_year >= ?")
        params.append(int(year_min))
    elif year_max is not None:
        where.append("a.captured_year <= ?")
        params.append(int(year_max))
    return where, params


def _fetch_place_labels(
    conn: sqlite3.Connection,
    asset_ids: list[int],
) -> dict[int, str | None]:
    if not asset_ids:
        return {}
    unique_ids = list(dict.fromkeys(int(aid) for aid in asset_ids))
    placeholders = ",".join("?" for _ in unique_ids)
    rows = conn.execute(
        f"""
        SELECT asset_id, city_name, admin1_name, country_name, display_path
        FROM asset_locations
        WHERE asset_id IN ({placeholders})
        """,
        unique_ids,
    ).fetchall()
    return {
        int(r["asset_id"]): _format_location_short(
            r["city_name"],
            r["admin1_name"],
            r["country_name"],
            r["display_path"],
        )
        for r in rows
    }


def get_map_clusters(
    conn: sqlite3.Connection,
    *,
    min_lat: float,
    max_lat: float,
    min_lon: float,
    max_lon: float,
    zoom: int = 4,
    library_id: int | None = None,
    year_min: int | None = None,
    year_max: int | None = None,
) -> MapClustersResponse:
    """Return grid-binned clusters (zoom < 14) or individual photo pins (zoom >= 14) via rtree_asset_gps."""
    lo_lat = max(-90.0, min(90.0, min(float(min_lat), float(max_lat))))
    hi_lat = max(-90.0, min(90.0, max(float(min_lat), float(max_lat))))
    lo_lon = max(-180.0, min(180.0, min(float(min_lon), float(max_lon))))
    hi_lon = max(-180.0, min(180.0, max(float(min_lon), float(max_lon))))
    z = max(0, min(22, int(zoom)))

    base_where, base_params = _build_asset_filter_sql(
        library_id=library_id,
        year_min=year_min,
        year_max=year_max,
    )
    base_where_sql = " AND ".join(base_where)

    total_geotagged = int(
        conn.execute(
            f"""
            SELECT COUNT(*)
            FROM rtree_asset_gps r
            JOIN assets a ON a.id = r.asset_id
            WHERE {base_where_sql}
            """,
            base_params,
        ).fetchone()[0]
    )

    viewport_clauses = [
        "r.max_lat >= ?",
        "r.min_lat <= ?",
        "r.max_lon >= ?",
        "r.min_lon <= ?",
        *base_where,
    ]
    viewport_params: list[Any] = [lo_lat, hi_lat, lo_lon, hi_lon, *base_params]
    viewport_where_sql = " AND ".join(viewport_clauses)

    if z >= _HIGH_ZOOM_PIN_THRESHOLD:
        total_in_viewport = int(
            conn.execute(
                f"""
                SELECT COUNT(*)
                FROM rtree_asset_gps r
                JOIN assets a ON a.id = r.asset_id
                WHERE {viewport_where_sql}
                """,
                viewport_params,
            ).fetchone()[0]
        )
        rows = conn.execute(
            f"""
            SELECT
                a.id AS asset_id,
                r.min_lat AS lat,
                r.min_lon AS lon,
                l.city_name,
                l.admin1_name,
                l.country_name,
                l.display_path
            FROM rtree_asset_gps r
            JOIN assets a ON a.id = r.asset_id
            LEFT JOIN asset_locations l ON l.asset_id = a.id
            WHERE {viewport_where_sql}
            ORDER BY a.rating DESC, a.captured_at_utc DESC, a.id DESC
            LIMIT ?
            """,
            [*viewport_params, _MAX_HIGH_ZOOM_PINS],
        ).fetchall()

        clusters: list[MapClusterOut] = []
        for row in rows:
            aid = int(row["asset_id"])
            lat_v = float(row["lat"])
            lon_v = float(row["lon"])
            place_label = _format_location_short(
                row["city_name"],
                row["admin1_name"],
                row["country_name"],
                row["display_path"],
            )
            clusters.append(
                MapClusterOut(
                    id=f"asset-{aid}",
                    lat=lat_v,
                    lon=lon_v,
                    count=1,
                    is_cluster=False,
                    asset_id=aid,
                    cover_micro_url=f"/media/proxy/{aid}/micro_320",
                    bbox=[lat_v, lat_v, lon_v, lon_v],
                    place_label=place_label,
                )
            )
        return MapClustersResponse(
            clusters=clusters,
            total_in_viewport=total_in_viewport,
            total_geotagged=total_geotagged,
        )

    # Low/medium zoom: fast SQL grid-binned clustering over rtree_asset_gps
    cell_deg = max(0.005, 90.0 / float(1 << z))
    agg_rows = conn.execute(
        f"""
        SELECT
            CAST((r.min_lat + 90.0) / ? AS INTEGER) AS gy,
            CAST((r.min_lon + 180.0) / ? AS INTEGER) AS gx,
            COUNT(*) AS cnt,
            AVG(r.min_lat) AS avg_lat,
            AVG(r.min_lon) AS avg_lon,
            MIN(r.min_lat) AS b_min_lat,
            MAX(r.max_lat) AS b_max_lat,
            MIN(r.min_lon) AS b_min_lon,
            MAX(r.max_lon) AS b_max_lon,
            MAX(a.id) AS cover_asset_id
        FROM rtree_asset_gps r
        JOIN assets a ON a.id = r.asset_id
        WHERE {viewport_where_sql}
        GROUP BY gy, gx
        ORDER BY cnt DESC, gy ASC, gx ASC
        """,
        [cell_deg, cell_deg, *viewport_params],
    ).fetchall()

    cover_ids = [int(r["cover_asset_id"]) for r in agg_rows]
    place_labels = _fetch_place_labels(conn, cover_ids)

    clusters = []
    total_in_viewport = 0
    for row in agg_rows:
        cnt = int(row["cnt"])
        total_in_viewport += cnt
        cover_id = int(row["cover_asset_id"])
        is_cluster = cnt > 1
        clusters.append(
            MapClusterOut(
                id=(
                    f"cluster-{z}-{int(row['gy'])}-{int(row['gx'])}"
                    if is_cluster
                    else f"asset-{cover_id}"
                ),
                lat=round(float(row["avg_lat"]), 6),
                lon=round(float(row["avg_lon"]), 6),
                count=cnt,
                is_cluster=is_cluster,
                asset_id=None if is_cluster else cover_id,
                cover_micro_url=f"/media/proxy/{cover_id}/micro_320",
                bbox=[
                    float(row["b_min_lat"]),
                    float(row["b_max_lat"]),
                    float(row["b_min_lon"]),
                    float(row["b_max_lon"]),
                ],
                place_label=place_labels.get(cover_id),
            )
        )

    return MapClustersResponse(
        clusters=clusters,
        total_in_viewport=total_in_viewport,
        total_geotagged=total_geotagged,
    )


def get_trip_route(conn: sqlite3.Connection, collection_id: int) -> TripRouteResponse:
    """Return chronologically ordered GPS points for all active geotagged assets in a collection/trip."""
    rows = conn.execute(
        """
        SELECT
            a.id AS asset_id,
            COALESCE(r.min_lat, m.gps_lat) AS lat,
            COALESCE(r.min_lon, m.gps_lon) AS lon,
            a.captured_at_utc,
            l.city_name,
            l.admin1_name,
            l.country_name,
            l.display_path
        FROM collection_assets ca
        JOIN assets a ON a.id = ca.asset_id
        LEFT JOIN rtree_asset_gps r ON r.asset_id = a.id
        LEFT JOIN asset_metadata m ON m.asset_id = a.id
        LEFT JOIN asset_locations l ON l.asset_id = a.id
        WHERE ca.collection_id = ?
          AND a.status = 'active'
          AND COALESCE(r.min_lat, m.gps_lat) IS NOT NULL
          AND COALESCE(r.min_lon, m.gps_lon) IS NOT NULL
        ORDER BY a.captured_at_utc ASC, a.id ASC
        """,
        (int(collection_id),),
    ).fetchall()

    points = [
        TripRoutePointOut(
            asset_id=int(r["asset_id"]),
            lat=float(r["lat"]),
            lon=float(r["lon"]),
            captured_at=str(r["captured_at_utc"]) if r["captured_at_utc"] is not None else None,
            place_label=_format_location_short(
                r["city_name"],
                r["admin1_name"],
                r["country_name"],
                r["display_path"],
            ),
            micro_url=f"/media/proxy/{int(r['asset_id'])}/micro_320",
        )
        for r in rows
    ]
    return TripRouteResponse(collection_id=int(collection_id), points=points)


def upsert_asset_ocr(
    conn: sqlite3.Connection,
    *,
    asset_id: int,
    full_text: str,
    blocks: list[dict[str, Any]],
    model_version: str,
) -> AssetOcrResponse:
    """Upsert local CPU OCR results into asset_ocr and immediately sync asset_search_docs/FTS5."""
    clean_text = (full_text or "").strip()
    clean_blocks = [b for b in (blocks or []) if isinstance(b, dict)]
    blocks_json = json.dumps(clean_blocks, separators=(",", ":"), ensure_ascii=False)

    row = conn.execute(
        """
        INSERT INTO asset_ocr (asset_id, full_text, blocks_json, model_version, updated_at)
        VALUES (?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        ON CONFLICT(asset_id) DO UPDATE SET
            full_text = excluded.full_text,
            blocks_json = excluded.blocks_json,
            model_version = excluded.model_version,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        RETURNING updated_at
        """,
        (int(asset_id), clean_text, blocks_json, str(model_version)),
    ).fetchone()
    updated_at = str(row["updated_at"])

    # Mirror OCR text into asset_search_docs.ocr_text and fire FTS5 sync triggers immediately
    sync_asset_search_doc(conn, int(asset_id))

    return AssetOcrResponse(
        asset_id=int(asset_id),
        full_text=clean_text,
        blocks=clean_blocks,
        model_version=str(model_version),
        updated_at=updated_at,
    )


def get_asset_ocr(conn: sqlite3.Connection, asset_id: int) -> AssetOcrResponse | None:
    """Fetch stored local CPU OCR text and bounding-box blocks for an asset."""
    row = conn.execute(
        """
        SELECT asset_id, full_text, blocks_json, model_version, updated_at
        FROM asset_ocr
        WHERE asset_id = ?
        """,
        (int(asset_id),),
    ).fetchone()
    if row is None:
        return None
    return AssetOcrResponse(
        asset_id=int(row["asset_id"]),
        full_text=str(row["full_text"]),
        blocks=_parse_blocks_json(row["blocks_json"]),
        model_version=str(row["model_version"]),
        updated_at=str(row["updated_at"]),
    )
