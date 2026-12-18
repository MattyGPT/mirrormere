"""Deterministic offline Trip detector over geotagged photos + GeoNames hierarchy."""

from __future__ import annotations

import logging
import math
import re
from collections import Counter
from datetime import datetime
from typing import Any

from mirrormere.db.connection import Database
from mirrormere.db.geonames import haversine_km
from mirrormere.db.queries.collections import (
    add_collection_items,
    get_collection,
)
from mirrormere.models import CollectionOut

logger = logging.getLogger(__name__)

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")
_HOME_CELL_DEG = 0.225  # ~25 km latitude cell


def _parse_iso_dt(raw: str) -> datetime | None:
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _estimate_home_centroid(
    items: list[dict[str, Any]],
) -> tuple[float, float] | None:
    """Estimate home centroid from the densest ~25 km cell across the photo archive."""
    if not items:
        return None

    cells: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for item in items:
        lat = float(item["lat"])
        lon = float(item["lon"])
        cos_lat = max(0.1, math.cos(math.radians(lat)))
        cell_lat = round(lat / _HOME_CELL_DEG)
        cell_lon = round(lon / (_HOME_CELL_DEG / cos_lat))
        cells.setdefault((cell_lat, cell_lon), []).append(item)

    # Pick cell with most distinct calendar days first, then total photo count
    best_cell = max(
        cells.values(),
        key=lambda bucket: (
            len({str(x["captured_at_utc"])[:10] for x in bucket}),
            len(bucket),
        ),
    )
    avg_lat = sum(float(x["lat"]) for x in best_cell) / len(best_cell)
    avg_lon = sum(float(x["lon"]) for x in best_cell) / len(best_cell)
    return avg_lat, avg_lon


def _format_date_range_label(start_dt: datetime, end_dt: datetime) -> str:
    if start_dt.year == end_dt.year and start_dt.month == end_dt.month:
        return start_dt.strftime("%b %Y")
    if start_dt.year == end_dt.year:
        return f"{start_dt.strftime('%b')}–{end_dt.strftime('%b %Y')}"
    return f"{start_dt.strftime('%b %Y')}–{end_dt.strftime('%b %Y')}"


def _build_trip_title_and_label(
    cluster: list[dict[str, Any]],
    start_dt: datetime,
    end_dt: datetime,
) -> tuple[str, str]:
    cities = Counter(
        str(x["city_name"]).strip()
        for x in cluster
        if x.get("city_name") and str(x["city_name"]).strip()
    )
    regions = Counter(
        str(x["admin1_name"]).strip()
        for x in cluster
        if x.get("admin1_name") and str(x["admin1_name"]).strip()
    )
    countries = Counter(
        str(x["country_name"]).strip()
        for x in cluster
        if x.get("country_name") and str(x["country_name"]).strip()
    )

    top_city = cities.most_common(1)[0][0] if cities else None
    top_region = regions.most_common(1)[0][0] if regions else None
    top_country = countries.most_common(1)[0][0] if countries else None

    if top_city and top_region and top_city.lower() != top_region.lower():
        place_title = f"{top_city} & {top_region}"
        location_label = f"{top_city}, {top_region}"
    elif top_city and top_country and top_city.lower() != top_country.lower():
        place_title = f"{top_city}, {top_country}"
        location_label = place_title
    elif top_city:
        place_title = top_city
        location_label = top_city
    elif top_region and top_country:
        place_title = f"{top_region}, {top_country}"
        location_label = place_title
    elif top_country:
        place_title = top_country
        location_label = top_country
    else:
        place_title = "Trip"
        location_label = "Unknown Location"

    date_suffix = _format_date_range_label(start_dt, end_dt)
    return f"{place_title} — {date_suffix}", location_label


def _make_trip_slug(start_dt: datetime, location_label: str) -> str:
    clean = _SLUG_CLEAN_RE.sub("-", location_label.lower()).strip("-") or "trip"
    return f"trip-{start_dt.strftime('%Y-%m-%d')}-{clean[:48]}"


def detect_trips(
    db: Database,
    *,
    library_id: int | None = None,
    min_photos: int = 5,
    gap_hours: float = 48.0,
    min_distance_km: float = 50.0,
) -> list[CollectionOut]:
    """Detect away-from-home multi-photo trips offline and idempotently upsert trip collections.

    Exported for `POST /api/trips/detect`.
    """
    where = [
        "a.status = 'active'",
        "a.primary_asset_id IS NULL",
        "(COALESCE(m.gps_lat, l.resolved_lat) IS NOT NULL AND COALESCE(m.gps_lon, l.resolved_lon) IS NOT NULL)",
    ]
    params: list[Any] = []
    if library_id is not None:
        where.append("a.library_id = ?")
        params.append(library_id)

    with db.read_conn() as rconn:
        rows = rconn.execute(
            f"""
            SELECT
                a.id,
                a.captured_at_utc,
                a.rating,
                COALESCE(m.gps_lat, l.resolved_lat) AS lat,
                COALESCE(m.gps_lon, l.resolved_lon) AS lon,
                l.country_name,
                l.admin1_name,
                l.city_name,
                l.display_path
            FROM assets a
            LEFT JOIN asset_metadata m ON m.asset_id = a.id
            LEFT JOIN asset_locations l ON l.asset_id = a.id
            WHERE {' AND '.join(where)}
            ORDER BY a.captured_at_utc ASC, a.id ASC
            """,
            params,
        ).fetchall()

    items: list[dict[str, Any]] = []
    for r in rows:
        dt = _parse_iso_dt(str(r["captured_at_utc"]))
        if dt is None:
            continue
        item = dict(r)
        item["dt"] = dt
        items.append(item)

    if len(items) < min_photos:
        return []

    home = _estimate_home_centroid(items)
    if home is None:
        return []
    home_lat, home_lon = home

    away_items = [
        item
        for item in items
        if haversine_km(float(item["lat"]), float(item["lon"]), home_lat, home_lon)
        >= min_distance_km
    ]
    if len(away_items) < min_photos:
        return []

    gap_seconds = gap_hours * 3600.0
    clusters: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = [away_items[0]]

    for item in away_items[1:]:
        prev = current[-1]
        time_delta = (item["dt"] - prev["dt"]).total_seconds()
        dist_jump = haversine_km(
            float(prev["lat"]), float(prev["lon"]), float(item["lat"]), float(item["lon"])
        )
        if time_delta >= gap_seconds or dist_jump >= min_distance_km:
            if len(current) >= min_photos:
                clusters.append(current)
            current = [item]
        else:
            current.append(item)

    if len(current) >= min_photos:
        clusters.append(current)

    if not clusters:
        return []

    detected: list[CollectionOut] = []
    with db.write_tx() as wconn:
        for cluster in clusters:
            start_dt = cluster[0]["dt"]
            end_dt = cluster[-1]["dt"]
            start_utc = str(cluster[0]["captured_at_utc"])
            end_utc = str(cluster[-1]["captured_at_utc"])
            title, location_label = _build_trip_title_and_label(cluster, start_dt, end_dt)
            slug = _make_trip_slug(start_dt, location_label)
            centroid_lat = round(sum(float(x["lat"]) for x in cluster) / len(cluster), 6)
            centroid_lon = round(sum(float(x["lon"]) for x in cluster) / len(cluster), 6)

            cover_item = max(cluster, key=lambda x: (int(x["rating"] or 0), -int(x["id"])))
            cover_asset_id = int(cover_item["id"])
            asset_ids = [int(x["id"]) for x in cluster]

            existing = wconn.execute(
                """
                SELECT id FROM collections
                WHERE collection_type = 'trip' AND slug = ?
                LIMIT 1
                """,
                (slug,),
            ).fetchone()

            if existing is not None:
                cid = int(existing["id"])
                wconn.execute(
                    """
                    UPDATE collections
                    SET title = ?,
                        cover_asset_id = ?,
                        date_start_utc = ?,
                        date_end_utc = ?,
                        primary_location_text = ?,
                        trip_centroid_lat = ?,
                        trip_centroid_lon = ?,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (
                        title,
                        cover_asset_id,
                        start_utc,
                        end_utc,
                        location_label,
                        centroid_lat,
                        centroid_lon,
                        cid,
                    ),
                )
            else:
                cur = wconn.execute(
                    """
                    INSERT INTO collections (
                        slug, title, description, collection_type,
                        cover_asset_id, date_start_utc, date_end_utc,
                        primary_location_text, trip_centroid_lat, trip_centroid_lon,
                        sort_mode
                    )
                    VALUES (?, ?, ?, 'trip', ?, ?, ?, ?, ?, ?, 'captured_asc')
                    RETURNING id
                    """,
                    (
                        slug,
                        title,
                        f"Auto-detected trip ({len(asset_ids)} photos)",
                        cover_asset_id,
                        start_utc,
                        end_utc,
                        location_label,
                        centroid_lat,
                        centroid_lon,
                    ),
                )
                cid = int(cur.fetchone()["id"])

            # Idempotently synchronize trip members
            add_collection_items(wconn, cid, asset_ids, added_by="trip_detector")
            placeholders = ",".join("?" for _ in asset_ids)
            wconn.execute(
                f"""
                DELETE FROM collection_assets
                WHERE collection_id = ?
                  AND added_by = 'trip_detector'
                  AND asset_id NOT IN ({placeholders})
                """,
                [cid, *asset_ids],
            )

            hydrated = get_collection(wconn, cid)
            if hydrated is not None:
                detected.append(hydrated)

    return detected
