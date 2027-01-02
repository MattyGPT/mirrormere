"""Camera-to-Phone GPX Track Importer & Mirrorless GPS Bridge (100% local/offline).

Parses standard GPX 1.0/1.1 tracks and waypoints safely (defending against XXE / DTD
entity expansion), interpolates coordinates by UTC timestamp with optional camera clock
offset compensation, and bridges non-GPS camera photos (e.g., Sony/Fujifilm/Canon/Nikon
mirrorless bodies) directly from GPS-tagged companion phone photos taken in the same window.
"""

from __future__ import annotations

import contextlib
import re
import sqlite3
import xml.etree.ElementTree as ET
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mirrormere.db.connection import Database
from mirrormere.db.geonames import _build_display_path
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import map_ocr as map_ocr_q
from mirrormere.worker.handlers import geo_tagger

_MAX_GPX_BYTES = 25 * 1024 * 1024  # 25 MB safety limit
_FORBIDDEN_XML_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class GpxTrackPoint:
    """A single UTC-timestamped geographic point from a GPX track or waypoint."""

    lat: float
    lon: float
    timestamp_utc: datetime
    elevation: float | None = None
    name: str | None = None


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


def _parse_utc_timestamp(raw: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime."""
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _validate_lat_lon(lat: float, lon: float) -> bool:
    return -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0


def parse_gpx_track(gpx_xml: str) -> list[GpxTrackPoint]:
    """Safely parse GPX 1.0/1.1 `<trkpt>` and `<wpt>` points sorted chronologically in UTC.

    Defends against XXE / DTD entity expansion and malformed XML.
    """
    if not isinstance(gpx_xml, str) or not gpx_xml.strip():
        raise ValueError("GPX XML content must not be empty")
    raw_bytes = gpx_xml.encode("utf-8", errors="strict")
    if len(raw_bytes) > _MAX_GPX_BYTES:
        raise ValueError("GPX XML exceeds maximum allowed size (25 MB)")
    if _FORBIDDEN_XML_RE.search(gpx_xml):
        raise ValueError("GPX XML must not contain DOCTYPE or ENTITY declarations")

    try:
        root = ET.fromstring(gpx_xml)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed GPX XML: {exc}") from exc

    if _local_tag(root.tag) != "gpx":
        raise ValueError(f"Expected <gpx> root element, got <{_local_tag(root.tag)}>")

    points: list[GpxTrackPoint] = []
    for elem in root.iter():
        tag = _local_tag(elem.tag)
        if tag not in ("trkpt", "wpt", "rtept"):
            continue
        raw_lat = elem.attrib.get("lat")
        raw_lon = elem.attrib.get("lon")
        if raw_lat is None or raw_lon is None:
            continue
        try:
            lat = float(raw_lat)
            lon = float(raw_lon)
        except ValueError:
            continue
        if not _validate_lat_lon(lat, lon):
            continue

        time_str: str | None = None
        ele_val: float | None = None
        name_val: str | None = None
        for child in elem:
            ctag = _local_tag(child.tag)
            ctext = (child.text or "").strip()
            if not ctext:
                continue
            if ctag == "time":
                time_str = ctext
            elif ctag == "ele":
                with contextlib.suppress(ValueError):
                    ele_val = float(ctext)
            elif ctag == "name":
                name_val = ctext

        ts = _parse_utc_timestamp(time_str)
        if ts is None:
            continue
        points.append(
            GpxTrackPoint(
                lat=lat,
                lon=lon,
                timestamp_utc=ts,
                elevation=ele_val,
                name=name_val,
            )
        )

    points.sort(key=lambda p: p.timestamp_utc)
    return points


def _interpolate_with_nearest_index(
    points: Sequence[GpxTrackPoint],
    timestamps: Sequence[float],
    target_utc: datetime | str,
    *,
    max_gap_seconds: float = 1800,
    clock_offset_seconds: float = 0,
) -> tuple[float, float, float, int] | None:
    if not points:
        return None
    if max_gap_seconds < 0:
        raise ValueError("max_gap_seconds must be non-negative")

    if isinstance(target_utc, str):
        parsed = _parse_utc_timestamp(target_utc)
        if parsed is None:
            return None
        target_dt = parsed
    else:
        target_dt = (
            target_utc.replace(tzinfo=UTC)
            if target_utc.tzinfo is None
            else target_utc.astimezone(UTC)
        )

    adjusted_dt = target_dt + timedelta(seconds=float(clock_offset_seconds))
    target_ts = adjusted_dt.timestamp()

    idx = bisect_left(timestamps, target_ts)
    n = len(points)

    if idx == 0:
        gap = timestamps[0] - target_ts
        if gap <= max_gap_seconds:
            return round(points[0].lat, 6), round(points[0].lon, 6), round(gap, 3), 0
        return None

    if idx >= n:
        gap = target_ts - timestamps[-1]
        if gap <= max_gap_seconds:
            return round(points[-1].lat, 6), round(points[-1].lon, 6), round(gap, 3), n - 1
        return None

    p0 = points[idx - 1]
    p1 = points[idx]
    t0 = timestamps[idx - 1]
    t1 = timestamps[idx]

    dt_before = max(0.0, target_ts - t0)
    dt_after = max(0.0, t1 - target_ts)
    nearest_idx = idx - 1 if dt_before <= dt_after else idx
    nearest_gap = min(dt_before, dt_after)

    if nearest_gap > max_gap_seconds:
        return None

    # Interpolate linearly when both bracketing points are within max_gap_seconds
    if dt_before <= max_gap_seconds and dt_after <= max_gap_seconds:
        span = t1 - t0
        if span <= 0.0:
            return round(p0.lat, 6), round(p0.lon, 6), 0.0, idx - 1
        frac = dt_before / span
        lat = p0.lat + frac * (p1.lat - p0.lat)
        dlon = p1.lon - p0.lon
        if dlon > 180.0:
            dlon -= 360.0
        elif dlon < -180.0:
            dlon += 360.0
        lon = ((p0.lon + frac * dlon + 180.0) % 360.0) - 180.0
        return round(lat, 6), round(lon, 6), round(nearest_gap, 3), nearest_idx

    # Otherwise snap to the single side within max_gap_seconds (avoids bridging large track gaps)
    snapped = points[nearest_idx]
    return round(snapped.lat, 6), round(snapped.lon, 6), round(nearest_gap, 3), nearest_idx


def interpolate_gps_at_timestamp(
    points: Sequence[GpxTrackPoint],
    target_utc: datetime | str,
    max_gap_seconds: float = 1800,
    clock_offset_seconds: float = 0,
) -> tuple[float, float, float] | None:
    """Linearly interpolate `(lat, lon, gap_seconds)` at `target_utc` (or snap within `max_gap_seconds`)."""
    if not points:
        return None
    ordered = (
        points
        if all(
            points[i].timestamp_utc <= points[i + 1].timestamp_utc
            for i in range(len(points) - 1)
        )
        else sorted(points, key=lambda p: p.timestamp_utc)
    )
    timestamps = [p.timestamp_utc.timestamp() for p in ordered]
    res = _interpolate_with_nearest_index(
        ordered,
        timestamps,
        target_utc,
        max_gap_seconds=max_gap_seconds,
        clock_offset_seconds=clock_offset_seconds,
    )
    if res is None:
        return None
    lat, lon, gap, _ = res
    return lat, lon, gap


def _apply_bridged_gps_matches(
    db: Database,
    matches: list[dict[str, Any]],
    *,
    source_tag: str,
    geonames_db_path: Path | None = None,
) -> int:
    """Persist bridged GPS coordinates to asset_metadata, asset_locations, rtree_asset_gps & FTS5."""
    if not matches:
        return 0

    # Pre-resolve offline GeoNames outside the write lock
    geo_cache: dict[tuple[float, float], dict[str, Any]] = {}
    resolved_items: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for item in matches:
        lat = float(item["matched_lat"])
        lon = float(item["matched_lon"])
        key = (round(lat, 4), round(lon, 4))
        rev = geo_cache.get(key)
        if rev is None:
            rev = geo_tagger.reverse_geocode_coords(
                lat,
                lon,
                geonames_db_path=geonames_db_path,
                allow_online=False,
            )
            geo_cache[key] = rev
        resolved_items.append((item, rev))

    applied = 0
    with db.write_tx() as wconn:
        for item, rev in resolved_items:
            aid = int(item["asset_id"])
            lat = float(item["matched_lat"])
            lon = float(item["matched_lon"])

            saved = geo_tagger.match_saved_place(wconn, lat, lon)
            landmark = (
                str(saved["name"]) if saved else rev.get("neighborhood_or_landmark")
            )
            city_name = rev.get("city_name")
            display_path = (
                _build_display_path(
                    rev.get("country_name"),
                    rev.get("admin1_name"),
                    city_name,
                    landmark,
                )
                if saved
                else str(rev.get("display_path") or f"{lat:.5f}, {lon:.5f}")
            )
            place_name = str(
                landmark or city_name or rev.get("country_name") or display_path
            )
            item["display_path"] = display_path
            item["place_name"] = place_name

            with contextlib.suppress(sqlite3.OperationalError):
                wconn.execute("DELETE FROM geo_ignored_assets WHERE asset_id = ?", (aid,))

            wconn.execute(
                """
                INSERT INTO asset_metadata (
                    asset_id, gps_lat, gps_lon, raw_exif_json, extractor_version, extracted_at
                )
                VALUES (?, ?, ?, '{}', ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                ON CONFLICT(asset_id) DO UPDATE SET
                    gps_lat = excluded.gps_lat,
                    gps_lon = excluded.gps_lon
                """,
                (aid, lat, lon, source_tag),
            )
            map_ocr_q.upsert_asset_gps_rtree(wconn, aid, lat, lon)

            # asset_locations.source has CHECK (source IN ('exif_gps', 'vlm_inferred', 'user_override'))
            # Use 'user_override' (is_user_locked=1) so bridged GPS takes strict precedence over VLM.
            wconn.execute(
                """
                INSERT INTO asset_locations (
                    asset_id, geoname_id,
                    country_code, country_name, admin1_name, admin2_name,
                    city_name, neighborhood_or_landmark, display_path,
                    resolved_lat, resolved_lon, distance_km,
                    source, confidence, is_user_locked, updated_at
                )
                VALUES (
                    ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    'user_override', 1.0, 1, strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                )
                ON CONFLICT(asset_id) DO UPDATE SET
                    geoname_id = excluded.geoname_id,
                    country_code = excluded.country_code,
                    country_name = excluded.country_name,
                    admin1_name = excluded.admin1_name,
                    admin2_name = excluded.admin2_name,
                    city_name = excluded.city_name,
                    neighborhood_or_landmark = excluded.neighborhood_or_landmark,
                    display_path = excluded.display_path,
                    resolved_lat = excluded.resolved_lat,
                    resolved_lon = excluded.resolved_lon,
                    distance_km = excluded.distance_km,
                    source = 'user_override',
                    confidence = 1.0,
                    is_user_locked = 1,
                    updated_at = excluded.updated_at
                """,
                (
                    aid,
                    rev.get("geoname_id"),
                    rev.get("country_code"),
                    rev.get("country_name"),
                    rev.get("admin1_name"),
                    rev.get("admin2_name"),
                    city_name,
                    landmark,
                    display_path,
                    lat,
                    lon,
                    rev.get("distance_km"),
                ),
            )
            assets_q.sync_asset_search_doc(wconn, aid)
            applied += 1

    return applied


def _enrich_preview_places(
    matches: list[dict[str, Any]],
    *,
    geonames_db_path: Path | None,
) -> None:
    geo_cache: dict[tuple[float, float], dict[str, Any]] = {}
    for item in matches:
        lat = float(item["matched_lat"])
        lon = float(item["matched_lon"])
        key = (round(lat, 4), round(lon, 4))
        rev = geo_cache.get(key)
        if rev is None:
            rev = geo_tagger.reverse_geocode_coords(
                lat,
                lon,
                geonames_db_path=geonames_db_path,
                allow_online=False,
            )
            geo_cache[key] = rev
        item["display_path"] = str(rev.get("display_path") or f"{lat:.5f}, {lon:.5f}")
        item["place_name"] = str(rev.get("place_name") or item["display_path"])


def match_assets_to_gpx(
    db: Database,
    gpx_xml: str,
    *,
    asset_ids: list[int] | None = None,
    max_gap_seconds: int = 1800,
    clock_offset_seconds: int = 0,
    apply: bool = False,
    geonames_db_path: Path | None = None,
) -> dict[str, Any]:
    """Match untagged (or specified) catalog assets to a GPX track by capture timestamp."""
    points = parse_gpx_track(gpx_xml)
    if not points:
        raise ValueError("No timestamped trackpoints or waypoints found in GPX XML")

    timestamps = [p.timestamp_utc.timestamp() for p in points]

    where = [
        "a.status = 'active'",
        "a.primary_asset_id IS NULL",
        "a.captured_at_utc IS NOT NULL",
    ]
    params: list[Any] = []
    if asset_ids is not None and len(asset_ids) > 0:
        unique_ids = list(dict.fromkeys(int(x) for x in asset_ids))
        placeholders = ",".join("?" for _ in unique_ids)
        where.append(f"a.id IN ({placeholders})")
        params.extend(unique_ids)
    else:
        where.append("(m.gps_lat IS NULL OR m.gps_lon IS NULL)")
        where.append("COALESCE(a.date_precision, 'time') = 'time'")

    with db.read_conn() as rconn:
        rows = rconn.execute(
            f"""
            SELECT a.id, a.filename, a.captured_at_utc, m.camera_model
            FROM assets a
            LEFT JOIN asset_metadata m ON m.asset_id = a.id
            WHERE {' AND '.join(where)}
            ORDER BY a.captured_at_utc ASC, a.id ASC
            """,
            params,
        ).fetchall()

    matches: list[dict[str, Any]] = []
    for row in rows:
        captured = str(row["captured_at_utc"])
        res = _interpolate_with_nearest_index(
            points,
            timestamps,
            captured,
            max_gap_seconds=float(max_gap_seconds),
            clock_offset_seconds=float(clock_offset_seconds),
        )
        if res is None:
            continue
        lat, lon, gap_sec, _ = res
        matches.append(
            {
                "asset_id": int(row["id"]),
                "filename": str(row["filename"]),
                "captured_at": captured,
                "camera_model": str(row["camera_model"]) if row["camera_model"] else None,
                "matched_lat": lat,
                "matched_lon": lon,
                "gap_seconds": gap_sec,
                "reference_asset_id": None,
                "source": "gpx_bridge",
                "display_path": None,
                "place_name": None,
            }
        )

    applied_count = 0
    if apply and matches:
        applied_count = _apply_bridged_gps_matches(
            db,
            matches,
            source_tag="gpx_bridge",
            geonames_db_path=geonames_db_path,
        )
    elif matches:
        _enrich_preview_places(matches, geonames_db_path=geonames_db_path)

    return {
        "track_point_count": len(points),
        "track_start_utc": points[0].timestamp_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "track_end_utc": points[-1].timestamp_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "matched_count": len(matches),
        "applied_count": applied_count,
        "applied": bool(apply),
        "source": "gpx_bridge",
        "matches": matches,
    }


def bridge_camera_gps_from_phone(
    db: Database,
    *,
    max_gap_seconds: int = 1800,
    clock_offset_seconds: int = 0,
    library_id: int | None = None,
    apply: bool = False,
    geonames_db_path: Path | None = None,
) -> dict[str, Any]:
    """Bridge non-GPS camera photos using GPS-tagged companion phone photos from the same shoot window."""
    with db.read_conn() as rconn:
        ref_rows = rconn.execute(
            """
            SELECT a.id, a.filename, a.captured_at_utc, m.gps_lat, m.gps_lon, m.camera_model
            FROM assets a
            JOIN asset_metadata m ON m.asset_id = a.id
            WHERE a.status = 'active'
              AND a.primary_asset_id IS NULL
              AND a.captured_at_utc IS NOT NULL
              AND m.gps_lat IS NOT NULL
              AND m.gps_lon IS NOT NULL
            ORDER BY a.captured_at_utc ASC, a.id ASC
            """
        ).fetchall()

        target_where = [
            "a.status = 'active'",
            "a.primary_asset_id IS NULL",
            "a.captured_at_utc IS NOT NULL",
            "(m.gps_lat IS NULL OR m.gps_lon IS NULL)",
            "COALESCE(a.date_precision, 'time') = 'time'",
        ]
        target_params: list[Any] = []
        if library_id is not None:
            target_where.append("a.library_id = ?")
            target_params.append(int(library_id))

        target_rows = rconn.execute(
            f"""
            SELECT a.id, a.filename, a.captured_at_utc, m.camera_model
            FROM assets a
            LEFT JOIN asset_metadata m ON m.asset_id = a.id
            WHERE {' AND '.join(target_where)}
            ORDER BY a.captured_at_utc ASC, a.id ASC
            """,
            target_params,
        ).fetchall()

    ref_pairs: list[tuple[GpxTrackPoint, int]] = []
    for r in ref_rows:
        ts = _parse_utc_timestamp(str(r["captured_at_utc"]))
        if ts is None:
            continue
        lat = float(r["gps_lat"])
        lon = float(r["gps_lon"])
        if not _validate_lat_lon(lat, lon):
            continue
        ref_pairs.append(
            (
                GpxTrackPoint(lat=lat, lon=lon, timestamp_utc=ts, name=str(r["filename"])),
                int(r["id"]),
            )
        )

    ref_pairs.sort(key=lambda pair: (pair[0].timestamp_utc, pair[1]))
    ref_points = [pair[0] for pair in ref_pairs]
    ref_ids = [pair[1] for pair in ref_pairs]
    ref_timestamps = [pt.timestamp_utc.timestamp() for pt in ref_points]

    matches: list[dict[str, Any]] = []
    if ref_points:
        for row in target_rows:
            captured = str(row["captured_at_utc"])
            res = _interpolate_with_nearest_index(
                ref_points,
                ref_timestamps,
                captured,
                max_gap_seconds=float(max_gap_seconds),
                clock_offset_seconds=float(clock_offset_seconds),
            )
            if res is None:
                continue
            lat, lon, gap_sec, nearest_idx = res
            matches.append(
                {
                    "asset_id": int(row["id"]),
                    "filename": str(row["filename"]),
                    "captured_at": captured,
                    "camera_model": str(row["camera_model"]) if row["camera_model"] else None,
                    "matched_lat": lat,
                    "matched_lon": lon,
                    "gap_seconds": gap_sec,
                    "reference_asset_id": ref_ids[nearest_idx],
                    "source": "phone_bridge",
                    "display_path": None,
                    "place_name": None,
                }
            )

    applied_count = 0
    if apply and matches:
        applied_count = _apply_bridged_gps_matches(
            db,
            matches,
            source_tag="phone_bridge",
            geonames_db_path=geonames_db_path,
        )
    elif matches:
        _enrich_preview_places(matches, geonames_db_path=geonames_db_path)

    return {
        "reference_point_count": len(ref_points),
        "matched_count": len(matches),
        "applied_count": applied_count,
        "applied": bool(apply),
        "source": "phone_bridge",
        "matches": matches,
    }
