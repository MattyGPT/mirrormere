"""Offline GeoNames R-tree reverse geocoding and status helpers."""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from mirrormere.models import GeoNamesStatusResponse

_EARTH_RADIUS_KM = 6371.0088
_BBOX_STEPS_DEG = (0.05, 0.25, 1.0)
_CITY_FEATURE_CODES = frozenset({"PPL", "PPLA", "PPLA2", "PPLA3", "PPLA4", "PPLC", "PPLG", "PPLS"})
_LOCALITY_FEATURE_CLASSES = frozenset({"L", "S", "T"})
_CITY_MAX_DIST_KM = 25.0
_LOCALITY_MAX_DIST_KM = 2.0


@dataclass(frozen=True, slots=True)
class GeoMatch:
    geoname_id: int
    country_code: str
    country_name: str
    admin1_name: str | None
    admin2_name: str | None
    city_name: str | None
    neighborhood_or_landmark: str | None
    display_path: str
    resolved_lat: float
    resolved_lon: float
    distance_km: float


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return great-circle distance in kilometers between two WGS-84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * _EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def _build_display_path(
    country_name: str | None,
    admin1_name: str | None,
    city_name: str | None,
    locality: str | None,
) -> str:
    parts: list[str] = []
    for item in (country_name, admin1_name, city_name, locality):
        if item and (not parts or parts[-1].lower() != item.lower()):
            parts.append(item)
    return " > ".join(parts)


def reverse_geocode(conn: sqlite3.Connection, lat: float, lon: float) -> GeoMatch | None:
    """Resolve (lat, lon) against a read-only geonames.db R-tree with cos(lat) scaling."""
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    if lat == 0.0 and lon == 0.0:
        return None

    cos_lat = max(0.1, math.cos(math.radians(lat)))
    candidates: list[sqlite3.Row] = []

    for delta_lat in _BBOX_STEPS_DEG:
        delta_lon = delta_lat / cos_lat
        candidates = conn.execute(
            """
            SELECT
                p.geoname_id,
                p.name,
                p.lat,
                p.lon,
                p.feature_class,
                p.feature_code,
                p.population,
                c.iso_alpha2 AS country_code,
                c.name AS country_name,
                a1.name AS admin1_name,
                a2.name AS admin2_name
            FROM places_rtree r
            JOIN places p       ON p.geoname_id = r.id
            JOIN countries c    ON c.iso_alpha2 = p.country_code
            LEFT JOIN admin1 a1 ON a1.code = p.country_code || '.' || p.admin1_code
            LEFT JOIN admin2 a2 ON a2.code = p.country_code || '.' || p.admin1_code || '.' || p.admin2_code
            WHERE r.min_lat >= ? AND r.max_lat <= ?
              AND r.min_lon >= ? AND r.max_lon <= ?
            """,
            (lat - delta_lat, lat + delta_lat, lon - delta_lon, lon + delta_lon),
        ).fetchall()
        if candidates:
            break

    if not candidates:
        return None

    scored: list[tuple[float, float, sqlite3.Row]] = []
    for row in candidates:
        dist = haversine_km(lat, lon, float(row["lat"]), float(row["lon"]))
        pop = max(int(row["population"] or 0), 100)
        weighted = dist / (1.0 + 0.15 * math.log10(pop))
        scored.append((dist, weighted, row))

    # Nearest populated city within 25 km (population-weighted to prefer major metros over tiny suburbs)
    city_candidates = [
        item
        for item in scored
        if item[2]["feature_code"] in _CITY_FEATURE_CODES and item[0] <= _CITY_MAX_DIST_KM
    ]
    if city_candidates:
        city_candidates.sort(key=lambda x: (x[1], x[0]))
        best_city_dist, _, best_city = city_candidates[0]
        city_name: str | None = str(best_city["name"])
        anchor_row = best_city
        anchor_dist = best_city_dist
    else:
        scored.sort(key=lambda x: x[0])
        anchor_dist, _, anchor_row = scored[0]
        city_name = (
            str(anchor_row["admin2_name"])
            if anchor_row["admin2_name"]
            else str(anchor_row["name"])
        )

    # Nearest neighborhood (PPLX) or landmark (L/S/T) within 2.0 km
    locality_candidates = [
        item
        for item in scored
        if item[0] <= _LOCALITY_MAX_DIST_KM
        and (
            item[2]["feature_code"] == "PPLX"
            or item[2]["feature_class"] in _LOCALITY_FEATURE_CLASSES
        )
    ]
    neighborhood_or_landmark: str | None = None
    if locality_candidates:
        locality_candidates.sort(key=lambda x: x[0])
        loc_dist, _, loc_row = locality_candidates[0]
        loc_name = str(loc_row["name"])
        if city_name is None or loc_name.lower() != city_name.lower():
            neighborhood_or_landmark = loc_name
            anchor_row = loc_row
            anchor_dist = loc_dist

    country_code = str(anchor_row["country_code"])
    country_name = str(anchor_row["country_name"])
    admin1_name = str(anchor_row["admin1_name"]) if anchor_row["admin1_name"] else None
    admin2_name = str(anchor_row["admin2_name"]) if anchor_row["admin2_name"] else None

    display_path = _build_display_path(
        country_name, admin1_name, city_name, neighborhood_or_landmark
    )

    return GeoMatch(
        geoname_id=int(anchor_row["geoname_id"]),
        country_code=country_code,
        country_name=country_name,
        admin1_name=admin1_name,
        admin2_name=admin2_name,
        city_name=city_name,
        neighborhood_or_landmark=neighborhood_or_landmark,
        display_path=display_path,
        resolved_lat=float(anchor_row["lat"]),
        resolved_lon=float(anchor_row["lon"]),
        distance_km=round(anchor_dist, 4),
    )


def search_places(
    conn: sqlite3.Connection,
    query: str,
    *,
    limit: int = 12,
) -> list[GeoMatch]:
    """Offline forward search for cities, towns, and landmarks in geonames.db."""
    cleaned = query.strip()
    if len(cleaned) < 2:
        return []
    safe_limit = max(1, min(50, int(limit)))

    # Support queries like "Pittsburgh, PA" or "Wexford Pennsylvania" by splitting on comma first
    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    primary = parts[0]
    secondary = parts[1].lower() if len(parts) > 1 else None

    primary_lower = primary.lower()
    prefix_pat = f"{primary}%"
    substr_pat = f"%{primary}%"

    rows = conn.execute(
        """
        SELECT
            p.geoname_id,
            p.name,
            p.lat,
            p.lon,
            p.feature_class,
            p.feature_code,
            p.population,
            c.iso_alpha2 AS country_code,
            c.name AS country_name,
            a1.name AS admin1_name,
            a2.name AS admin2_name
        FROM places p
        JOIN countries c    ON c.iso_alpha2 = p.country_code
        LEFT JOIN admin1 a1 ON a1.code = p.country_code || '.' || p.admin1_code
        LEFT JOIN admin2 a2 ON a2.code = p.country_code || '.' || p.admin1_code || '.' || p.admin2_code
        WHERE p.name LIKE ? COLLATE NOCASE
           OR p.name LIKE ? COLLATE NOCASE
        ORDER BY
            CASE
                WHEN lower(p.name) = ? THEN 0
                WHEN p.name LIKE ? COLLATE NOCASE THEN 1
                ELSE 2
            END ASC,
            COALESCE(p.population, 0) DESC,
            p.geoname_id ASC
        LIMIT ?
        """,
        (prefix_pat, substr_pat, primary_lower, prefix_pat, safe_limit * 4),
    ).fetchall()

    results: list[GeoMatch] = []
    seen_keys: set[tuple[str, str | None, str]] = set()
    for row in rows:
        name = str(row["name"])
        country_name = str(row["country_name"])
        admin1_name = str(row["admin1_name"]) if row["admin1_name"] else None
        admin2_name = str(row["admin2_name"]) if row["admin2_name"] else None
        country_code = str(row["country_code"])

        if secondary:
            haystack = " ".join(
                s.lower()
                for s in (country_name, country_code, admin1_name or "", admin2_name or "")
                if s
            )
            if secondary not in haystack:
                continue

        is_locality = (
            row["feature_code"] == "PPLX"
            or row["feature_class"] in _LOCALITY_FEATURE_CLASSES
        )
        city_name = admin2_name if is_locality and admin2_name else (None if is_locality else name)
        landmark = name if is_locality else None
        display_path = _build_display_path(country_name, admin1_name, city_name, landmark)
        dedupe_key = (name.lower(), (admin1_name or "").lower(), country_code.lower())
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)

        results.append(
            GeoMatch(
                geoname_id=int(row["geoname_id"]),
                country_code=country_code,
                country_name=country_name,
                admin1_name=admin1_name,
                admin2_name=admin2_name,
                city_name=city_name,
                neighborhood_or_landmark=landmark,
                display_path=display_path,
                resolved_lat=float(row["lat"]),
                resolved_lon=float(row["lon"]),
                distance_km=0.0,
            )
        )
        if len(results) >= safe_limit:
            break

    return results


def get_geonames_status(geonames_db_path: Path) -> GeoNamesStatusResponse:
    """Inspect an offline geonames.db file and return installation and landmark status."""
    path_str = str(geonames_db_path)
    if not geonames_db_path.is_file():
        return GeoNamesStatusResponse(
            installed=False,
            path=path_str,
            place_count=0,
            has_landmarks=False,
        )

    conn = sqlite3.connect(f"file:{geonames_db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        place_count = int(conn.execute("SELECT COUNT(*) FROM places").fetchone()[0])
        meta: dict[str, str] = {}
        has_meta = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='geonames_meta'"
        ).fetchone()
        if has_meta:
            for row in conn.execute("SELECT key, value FROM geonames_meta"):
                meta[str(row["key"])] = str(row["value"])

        if "has_landmarks" in meta:
            has_landmarks = meta["has_landmarks"].lower() == "true"
        else:
            lm_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM places WHERE feature_class IN ('L', 'S', 'T')"
                ).fetchone()[0]
            )
            has_landmarks = lm_count > 0

        return GeoNamesStatusResponse(
            installed=place_count > 0,
            path=path_str,
            place_count=place_count,
            has_landmarks=has_landmarks,
        )
    except sqlite3.Error:
        return GeoNamesStatusResponse(
            installed=False,
            path=path_str,
            place_count=0,
            has_landmarks=False,
        )
    finally:
        conn.close()
