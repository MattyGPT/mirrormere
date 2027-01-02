"""GPS Tagging, Place/POI Search, Safe ExifTool Writer, Multi-Signal AI Recommender & Cloud Geolocation."""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.geonames import (
    GeoMatch,
    _build_display_path,
    haversine_km,
    reverse_geocode,
    search_places,
)
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import map_ocr as map_ocr_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.db.queries import visual_search as visual_q
from mirrormere.secrets import get_secret
from mirrormere.worker.handlers.cloud_gemini import (
    build_cloud_transport,
    load_stripped_proxy_bytes,
)

RawExifMode = Literal["sidecar_xmp", "in_place"]

RAW_EXTENSIONS = frozenset(
    {
        ".arw",
        ".cr2",
        ".cr3",
        ".nef",
        ".nrw",
        ".dng",
        ".raf",
        ".orf",
        ".rw2",
        ".pef",
        ".srw",
        ".sr2",
        ".srf",
        ".iiq",
        ".3fr",
        ".x3f",
    }
)

VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".m4v", ".3gp"})

RECENT_LOCATIONS_SETTING_KEY = "geo_recent_locations_json"
SAVED_PLACES_SETTING_KEY = "geo_saved_places_json"
MAX_RECENT_LOCATIONS = 12

_HTTP_USER_AGENT = "Mirrormere/1.0 (Local-First Photo Studio)"
_PLACE_STOPWORDS = frozenset(
    {
        "photos",
        "photo",
        "images",
        "image",
        "camera",
        "uploads",
        "random",
        "misc",
        "trip",
        "vacation",
        "holiday",
        "season",
        "summer",
        "winter",
        "spring",
        "fall",
        "autumn",
        "weekend",
        "family",
        "friends",
        "birthday",
        "christmas",
        "thanksgiving",
        "easter",
        "halloween",
        "new",
        "year",
        "business",
        "travel",
        "work",
        "school",
        "church",
        "party",
        "dinner",
        "lunch",
        "ceremony",
        "grad",
        "graduation",
        "wedding",
        "concert",
        "game",
        "day",
        "night",
        "home",
        "house",
        "indoor",
        "outdoor",
        "portrait",
        "selfie",
        "group",
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
        "jan",
        "feb",
        "mar",
        "apr",
        "jun",
        "jul",
        "aug",
        "sep",
        "oct",
        "nov",
        "dec",
    }
)


def _open_geonames_ro(geonames_db_path: Path | None) -> sqlite3.Connection | None:
    if geonames_db_path is None or not geonames_db_path.is_file():
        return None
    try:
        conn = sqlite3.connect(f"file:{geonames_db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error:
        return None


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _fmt_iso_utc(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _extract_folder_year(dir_path: str | None) -> int | None:
    """Extract a leading or standalone 4-digit year (1900-2099) from a folder path if present."""
    if not dir_path:
        return None
    for part in dir_path.replace("\\", "/").split("/"):
        m = re.match(r"^(19\d{2}|20\d{2})(?:\b|[-_\s/])", part.strip())
        if m:
            return int(m.group(1))
    return None


def _has_folder_year_mismatch(dir_path: str | None, captured_at_utc: str | None) -> bool:
    """Return True when a folder clearly encodes a year that conflicts with the asset's fallback timestamp."""
    folder_year = _extract_folder_year(dir_path)
    if folder_year is None or not captured_at_utc or len(captured_at_utc) < 4:
        return False
    try:
        cap_year = int(captured_at_utc[:4])
    except ValueError:
        return False
    return abs(cap_year - folder_year) >= 1


def _clean_place_label(parts: list[str | None]) -> str:
    out: list[str] = []
    for p in parts:
        if not p:
            continue
        cleaned = p.strip()
        if cleaned and (not out or out[-1].lower() != cleaned.lower()):
            out.append(cleaned)
    return ", ".join(out)


def is_raw_path(path: Path | str) -> bool:
    return Path(path).suffix.lower() in RAW_EXTENSIONS


# ---------------------------------------------------------------------------
# 1. Forward Place / Address / POI Search & Reverse Geocode
# ---------------------------------------------------------------------------


def _search_photon(
    query: str,
    *,
    limit: int = 8,
    bias_lat: float | None = None,
    bias_lon: float | None = None,
    http_client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"q": query, "limit": max(1, min(20, limit)), "lang": "en"}
    if bias_lat is not None and bias_lon is not None:
        params["lat"] = f"{bias_lat:.5f}"
        params["lon"] = f"{bias_lon:.5f}"

    close_client = http_client is None
    client = http_client or httpx.Client(
        timeout=3.5,
        headers={"User-Agent": _HTTP_USER_AGENT},
        follow_redirects=True,
    )
    try:
        resp = client.get("https://photon.komoot.io/api/", params=params)
        resp.raise_for_status()
        data = resp.json()
    finally:
        if close_client:
            client.close()

    results: list[dict[str, Any]] = []
    for feat in data.get("features") or []:
        coords = (feat.get("geometry") or {}).get("coordinates") or []
        if len(coords) < 2:
            continue
        lon_val = float(coords[0])
        lat_val = float(coords[1])
        props = feat.get("properties") or {}
        name = str(props.get("name") or "").strip()
        street = str(props.get("street") or "").strip()
        housenumber = str(props.get("housenumber") or "").strip()
        city = str(props.get("city") or props.get("town") or props.get("village") or "").strip()
        state = str(props.get("state") or "").strip()
        country = str(props.get("country") or "").strip()
        country_code = str(props.get("countrycode") or "").strip().upper() or None
        osm_val = str(props.get("osm_value") or props.get("osm_key") or "").strip() or None

        street_line = f"{housenumber} {street}".strip() if street else ""
        short_name = name or street_line or city or state or country
        if not short_name:
            continue
        subtitle_parts = [
            street_line if street_line and street_line.lower() != short_name.lower() else None,
            city if city and city.lower() != short_name.lower() else None,
            state if state and state.lower() != short_name.lower() else None,
            country if country and country.lower() != short_name.lower() else None,
        ]
        subtitle = _clean_place_label(subtitle_parts)
        display_name = f"{short_name}, {subtitle}" if subtitle else short_name
        results.append(
            {
                "display_name": display_name,
                "short_name": short_name,
                "subtitle": subtitle,
                "lat": round(lat_val, 6),
                "lon": round(lon_val, 6),
                "country_code": country_code,
                "country_name": country or None,
                "admin1_name": state or None,
                "city_name": city or None,
                "landmark_name": name if name and name.lower() != city.lower() else None,
                "category": osm_val,
                "source": "photon",
            }
        )
    return results


def _search_nominatim(
    query: str,
    *,
    limit: int = 8,
    http_client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    params = {
        "q": query,
        "format": "jsonv2",
        "addressdetails": 1,
        "limit": max(1, min(15, limit)),
    }
    close_client = http_client is None
    client = http_client or httpx.Client(
        timeout=4.0,
        headers={"User-Agent": _HTTP_USER_AGENT},
        follow_redirects=True,
    )
    try:
        resp = client.get("https://nominatim.openstreetmap.org/search", params=params)
        resp.raise_for_status()
        rows = resp.json()
    finally:
        if close_client:
            client.close()

    results: list[dict[str, Any]] = []
    for item in rows if isinstance(rows, list) else []:
        try:
            lat_val = float(item["lat"])
            lon_val = float(item["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        addr = item.get("address") or {}
        name = str(item.get("name") or "").strip()
        city = str(
            addr.get("city")
            or addr.get("town")
            or addr.get("village")
            or addr.get("municipality")
            or ""
        ).strip()
        state = str(addr.get("state") or addr.get("region") or "").strip()
        country = str(addr.get("country") or "").strip()
        country_code = str(addr.get("country_code") or "").strip().upper() or None
        display_raw = str(item.get("display_name") or "").strip()
        short_name = name or (display_raw.split(",")[0].strip() if display_raw else city or country)
        subtitle = _clean_place_label(
            [
                city if city and city.lower() != short_name.lower() else None,
                state if state and state.lower() != short_name.lower() else None,
                country if country and country.lower() != short_name.lower() else None,
            ]
        )
        results.append(
            {
                "display_name": display_raw or f"{short_name}, {subtitle}".strip(", "),
                "short_name": short_name,
                "subtitle": subtitle,
                "lat": round(lat_val, 6),
                "lon": round(lon_val, 6),
                "country_code": country_code,
                "country_name": country or None,
                "admin1_name": state or None,
                "city_name": city or None,
                "landmark_name": name if name and name.lower() != city.lower() else None,
                "category": str(item.get("type") or item.get("class") or "").strip() or None,
                "source": "nominatim",
            }
        )
    return results


def search_locations(
    query: str,
    *,
    geonames_db_path: Path | None,
    limit: int = 10,
    allow_online: bool = True,
    bias_lat: float | None = None,
    bias_lon: float | None = None,
    http_client: httpx.Client | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Search places/addresses/POIs using Photon + Nominatim (online) and offline GeoNames."""
    cleaned = query.strip()
    if len(cleaned) < 2:
        return [], False

    # Support direct coordinate paste like "40.4406, -79.9959"
    coord_match = re.match(
        r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*[,;\s]\s*(-?\d{1,3}(?:\.\d+)?)\s*$",
        cleaned,
    )
    if coord_match:
        lat_v = float(coord_match.group(1))
        lon_v = float(coord_match.group(2))
        if -90.0 <= lat_v <= 90.0 and -180.0 <= lon_v <= 180.0:
            rev = reverse_geocode_coords(
                lat_v,
                lon_v,
                geonames_db_path=geonames_db_path,
                allow_online=allow_online,
                http_client=http_client,
            )
            return [
                {
                    "display_name": rev["display_path"] or f"{lat_v:.5f}, {lon_v:.5f}",
                    "short_name": rev["place_name"] or f"{lat_v:.5f}, {lon_v:.5f}",
                    "subtitle": f"{lat_v:.5f}, {lon_v:.5f}",
                    "lat": round(lat_v, 6),
                    "lon": round(lon_v, 6),
                    "country_code": rev["country_code"],
                    "country_name": rev["country_name"],
                    "admin1_name": rev["admin1_name"],
                    "city_name": rev["city_name"],
                    "landmark_name": rev["neighborhood_or_landmark"],
                    "category": "coordinates",
                    "source": rev["source"],
                }
            ], False

    online_used = False
    online_results: list[dict[str, Any]] = []
    if allow_online:
        try:
            online_results = _search_photon(
                cleaned,
                limit=limit,
                bias_lat=bias_lat,
                bias_lon=bias_lon,
                http_client=http_client,
            )
            online_used = True
        except Exception:
            try:
                online_results = _search_nominatim(
                    cleaned,
                    limit=limit,
                    http_client=http_client,
                )
                online_used = True
            except Exception:
                online_results = []

    offline_results: list[dict[str, Any]] = []
    gconn = _open_geonames_ro(geonames_db_path)
    if gconn is not None:
        try:
            for match in search_places(gconn, cleaned, limit=limit):
                short = match.neighborhood_or_landmark or match.city_name or match.country_name
                subtitle = _clean_place_label(
                    [
                        match.city_name if match.neighborhood_or_landmark else None,
                        match.admin1_name,
                        match.country_name,
                    ]
                )
                offline_results.append(
                    {
                        "display_name": match.display_path,
                        "short_name": short,
                        "subtitle": subtitle,
                        "lat": round(match.resolved_lat, 6),
                        "lon": round(match.resolved_lon, 6),
                        "country_code": match.country_code,
                        "country_name": match.country_name,
                        "admin1_name": match.admin1_name,
                        "city_name": match.city_name,
                        "landmark_name": match.neighborhood_or_landmark,
                        "category": "landmark" if match.neighborhood_or_landmark else "city",
                        "source": "geonames",
                    }
                )
        finally:
            gconn.close()

    # Merge & deduplicate close hits (~200m + same short_name)
    merged: list[dict[str, Any]] = []
    for item in [*online_results, *offline_results]:
        is_dup = False
        for existing in merged:
            if (
                existing["short_name"].lower() == item["short_name"].lower()
                and haversine_km(existing["lat"], existing["lon"], item["lat"], item["lon"]) < 1.5
            ):
                is_dup = True
                break
        if not is_dup:
            merged.append(item)
        if len(merged) >= limit:
            break

    return merged, online_used


def reverse_geocode_coords(
    lat: float,
    lon: float,
    *,
    geonames_db_path: Path | None,
    allow_online: bool = False,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Reverse geocode (lat, lon) via offline geonames.db, optionally enriched by Nominatim."""
    geo_match: GeoMatch | None = None
    gconn = _open_geonames_ro(geonames_db_path)
    if gconn is not None:
        try:
            geo_match = reverse_geocode(gconn, lat, lon)
        finally:
            gconn.close()

    result: dict[str, Any] = {
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "geoname_id": geo_match.geoname_id if geo_match else None,
        "country_code": geo_match.country_code if geo_match else None,
        "country_name": geo_match.country_name if geo_match else None,
        "admin1_name": geo_match.admin1_name if geo_match else None,
        "admin2_name": geo_match.admin2_name if geo_match else None,
        "city_name": geo_match.city_name if geo_match else None,
        "neighborhood_or_landmark": geo_match.neighborhood_or_landmark if geo_match else None,
        "display_path": (
            geo_match.display_path if geo_match else f"{lat:.5f}, {lon:.5f}"
        ),
        "place_name": (
            (geo_match.neighborhood_or_landmark or geo_match.city_name or geo_match.country_name)
            if geo_match
            else f"{lat:.5f}, {lon:.5f}"
        ),
        "distance_km": geo_match.distance_km if geo_match else None,
        "source": "geonames" if geo_match else "coordinates",
    }

    if allow_online:
        close_client = http_client is None
        client = http_client or httpx.Client(
            timeout=3.0,
            headers={"User-Agent": _HTTP_USER_AGENT},
            follow_redirects=True,
        )
        try:
            resp = client.get(
                "https://nominatim.openstreetmap.org/reverse",
                params={"lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "format": "jsonv2"},
            )
            if resp.status_code == 200:
                payload = resp.json()
                addr = payload.get("address") or {}
                name = str(payload.get("name") or "").strip()
                road = str(addr.get("road") or "").strip()
                suburb = str(addr.get("suburb") or addr.get("neighbourhood") or "").strip()
                city = str(
                    addr.get("city")
                    or addr.get("town")
                    or addr.get("village")
                    or addr.get("municipality")
                    or result["city_name"]
                    or ""
                ).strip()
                state = str(addr.get("state") or result["admin1_name"] or "").strip()
                country = str(addr.get("country") or result["country_name"] or "").strip()
                cc = str(addr.get("country_code") or result["country_code"] or "").strip().upper()
                landmark = name or suburb or road or result["neighborhood_or_landmark"]
                result["country_code"] = cc or result["country_code"]
                result["country_name"] = country or result["country_name"]
                result["admin1_name"] = state or result["admin1_name"]
                result["city_name"] = city or result["city_name"]
                result["neighborhood_or_landmark"] = landmark or result["neighborhood_or_landmark"]
                result["display_path"] = (
                    _build_display_path(
                        result["country_name"],
                        result["admin1_name"],
                        result["city_name"],
                        result["neighborhood_or_landmark"],
                    )
                    or result["display_path"]
                )
                result["place_name"] = (
                    result["neighborhood_or_landmark"]
                    or result["city_name"]
                    or result["country_name"]
                    or result["place_name"]
                )
                result["source"] = "nominatim"
        except Exception:
            pass
        finally:
            if close_client:
                client.close()

    return result


# ---------------------------------------------------------------------------
# 2. Safe ExifTool GPS Writer & Atomic Catalog Tagging
# ---------------------------------------------------------------------------


def _find_exiftool_bin() -> str | None:
    """Locate exiftool even when /usr/bin/vendor_perl is omitted from service PATH (Arch/Omarchy)."""
    found = shutil.which("exiftool")
    if found:
        return found
    for candidate in (
        "/usr/bin/vendor_perl/exiftool",
        "/usr/bin/site_perl/exiftool",
        "/usr/bin/core_perl/exiftool",
        "/usr/local/bin/exiftool",
        "/usr/bin/exiftool",
    ):
        if Path(candidate).is_file():
            return candidate
    return None


def write_gps_exif(
    source_path: Path,
    *,
    lat: float | None,
    lon: float | None,
    altitude: float | None = None,
    raw_mode: RawExifMode = "sidecar_xmp",
    clear: bool = False,
) -> dict[str, Any]:
    """Write or clear GPS EXIF metadata via ExifTool, preserving mtime (-P).

    Returns dict with keys: target_path, wrote_sidecar, modified_in_place, file_size, mtime_ns, sha256.
    """
    exiftool_bin = _find_exiftool_bin()
    if not exiftool_bin:
        raise RuntimeError("exiftool is not installed on this system")
    if not source_path.is_file():
        raise FileNotFoundError(f"Source file not found: {source_path}")

    ext = source_path.suffix.lower()
    is_raw = ext in RAW_EXTENSIONS
    is_video = ext in VIDEO_EXTENSIONS
    use_sidecar = is_raw and raw_mode == "sidecar_xmp"

    tag_args = _gps_exif_tag_args(
        lat=lat,
        lon=lon,
        altitude=altitude,
        is_video=is_video,
        use_sidecar=use_sidecar,
        clear=clear,
    )

    if use_sidecar:
        sidecar_path = source_path.with_suffix(".xmp")
        if sidecar_path.exists():
            cmd = [exiftool_bin, "-overwrite_original_in_place", "-P", *tag_args, str(sidecar_path)]
        else:
            cmd = [exiftool_bin, "-P", *tag_args, "-o", str(sidecar_path), str(source_path)]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"ExifTool sidecar write failed for {source_path.name}: {err}")
        return {
            "target_path": str(sidecar_path),
            "wrote_sidecar": True,
            "modified_in_place": False,
            "file_size": None,
            "mtime_ns": None,
            "sha256": None,
        }

    cmd = [exiftool_bin, "-overwrite_original_in_place", "-P", *tag_args, str(source_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"ExifTool EXIF write failed for {source_path.name}: {err}")

    st = source_path.stat()
    return {
        "target_path": str(source_path),
        "wrote_sidecar": False,
        "modified_in_place": True,
        "file_size": int(st.st_size),
        "mtime_ns": int(st.st_mtime_ns),
        "sha256": _sha256_file(source_path),
    }


def _gps_exif_tag_args(
    *,
    lat: float | None,
    lon: float | None,
    altitude: float | None = None,
    is_video: bool = False,
    use_sidecar: bool = False,
    clear: bool = False,
) -> list[str]:
    """Build ExifTool GPS write arguments with exact N/S/E/W hemisphere preservation for EXIF & XMP.

    IMPORTANT: XMP `exif:GPSLatitude` / `exif:GPSLongitude` are single signed tags (e.g. `80,0.737W`)
    and IGNORE `EXIF:GPSLongitudeRef`! Passing `abs(lon)` with `-GPSLongitudeRef=W` writes `E`
    (flipping Western Hemisphere coordinates into China!). Always pass signed `-XMP:GPSLatitude`
    and `-XMP:GPSLongitude` for XMP sidecars and XMP blocks.
    """
    tag_args: list[str] = []
    if clear:
        if use_sidecar:
            tag_args.extend(
                [
                    "-XMP:GPSLatitude=",
                    "-XMP:GPSLongitude=",
                    "-XMP:GPSAltitude=",
                    "-XMP:GPSAltitudeRef=",
                ]
            )
        else:
            tag_args.extend(
                [
                    "-GPSLatitude=",
                    "-GPSLatitudeRef=",
                    "-GPSLongitude=",
                    "-GPSLongitudeRef=",
                    "-XMP:GPSLatitude=",
                    "-XMP:GPSLongitude=",
                    "-GPSAltitude=",
                    "-GPSAltitudeRef=",
                ]
            )
        if is_video:
            tag_args.extend(["-Keys:GPSCoordinates=", "-UserData:GPSCoordinates="])
        return tag_args

    assert lat is not None and lon is not None
    lat_ref = "N" if lat >= 0 else "S"
    lon_ref = "E" if lon >= 0 else "W"
    if use_sidecar:
        tag_args.extend(
            [
                "-n",
                f"-XMP:GPSLatitude={lat:.7f}",
                f"-XMP:GPSLongitude={lon:.7f}",
            ]
        )
        if altitude is not None:
            tag_args.extend(
                [
                    f"-XMP:GPSAltitude={abs(altitude):.2f}",
                    f"-XMP:GPSAltitudeRef={1 if altitude < 0 else 0}",
                ]
            )
    elif is_video:
        alt_val = altitude if altitude is not None else 0.0
        tag_args.extend(
            [
                "-n",
                f"-GPSLatitude={abs(lat):.7f}",
                f"-GPSLatitudeRef={lat_ref}",
                f"-GPSLongitude={abs(lon):.7f}",
                f"-GPSLongitudeRef={lon_ref}",
                f"-XMP:GPSLatitude={lat:.7f}",
                f"-XMP:GPSLongitude={lon:.7f}",
                f"-Keys:GPSCoordinates={lat:.7f} {lon:.7f} {alt_val:.2f}",
                f"-UserData:GPSCoordinates={lat:.7f} {lon:.7f} {alt_val:.2f}",
            ]
        )
        if altitude is not None:
            tag_args.extend(
                [
                    f"-GPSAltitude={abs(altitude):.2f}",
                    f"-GPSAltitudeRef={1 if altitude < 0 else 0}",
                ]
            )
    else:
        tag_args.extend(
            [
                "-n",
                f"-EXIF:GPSLatitude={abs(lat):.7f}",
                f"-EXIF:GPSLatitudeRef={lat_ref}",
                f"-EXIF:GPSLongitude={abs(lon):.7f}",
                f"-EXIF:GPSLongitudeRef={lon_ref}",
                f"-XMP:GPSLatitude={lat:.7f}",
                f"-XMP:GPSLongitude={lon:.7f}",
            ]
        )
        if altitude is not None:
            tag_args.extend(
                [
                    f"-EXIF:GPSAltitude={abs(altitude):.2f}",
                    f"-EXIF:GPSAltitudeRef={1 if altitude < 0 else 0}",
                    f"-XMP:GPSAltitude={abs(altitude):.2f}",
                    f"-XMP:GPSAltitudeRef={1 if altitude < 0 else 0}",
                ]
            )
    return tag_args


def write_gps_exif_batch(
    items: list[tuple[int, Path]],
    *,
    lat: float | None,
    lon: float | None,
    altitude: float | None = None,
    raw_mode: RawExifMode = "sidecar_xmp",
    clear: bool = False,
    chunk_size: int = 40,
    on_chunk_done: Callable[[int, int], None] | None = None,
) -> tuple[list[tuple[int, dict[str, Any]]], list[tuple[int, str]]]:
    """Batch-write GPS EXIF across many files in minimal ExifTool invocations (~20x faster).

    Returns (succeeded_list[(asset_id, write_info)], failed_list[(asset_id, error_msg)]).
    """
    exiftool_bin = _find_exiftool_bin()
    if not exiftool_bin:
        return [], [(aid, "exiftool is not installed on this system") for aid, _ in items]

    succeeded: list[tuple[int, dict[str, Any]]] = []
    failed: list[tuple[int, str]] = []

    # Partition into homogeneous groups so each ExifTool command writes up to chunk_size files at once
    in_place_photos: list[tuple[int, Path]] = []
    in_place_videos: list[tuple[int, Path]] = []
    sidecar_existing: list[tuple[int, Path, Path]] = []
    sidecar_new: list[tuple[int, Path, Path]] = []

    for aid, path in items:
        if not path.is_file():
            failed.append((aid, f"Source file not found: {path.name}"))
            continue
        ext = path.suffix.lower()
        if ext in RAW_EXTENSIONS and raw_mode == "sidecar_xmp":
            sc = path.with_suffix(".xmp")
            if sc.exists():
                sidecar_existing.append((aid, path, sc))
            else:
                sidecar_new.append((aid, path, sc))
        elif ext in VIDEO_EXTENSIONS:
            in_place_videos.append((aid, path))
        else:
            in_place_photos.append((aid, path))

    def _run_in_place_chunks(group: list[tuple[int, Path]], is_video: bool) -> None:
        tag_args = _gps_exif_tag_args(
            lat=lat, lon=lon, altitude=altitude, is_video=is_video, clear=clear
        )
        for i in range(0, len(group), chunk_size):
            chunk = group[i : i + chunk_size]
            cmd = [
                exiftool_bin,
                "-overwrite_original_in_place",
                "-P",
                *tag_args,
                *[str(p) for _, p in chunk],
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if proc.returncode == 0:
                for aid, p in chunk:
                    st = p.stat()
                    succeeded.append(
                        (
                            aid,
                            {
                                "target_path": str(p),
                                "wrote_sidecar": False,
                                "modified_in_place": True,
                                "file_size": int(st.st_size),
                                "mtime_ns": int(st.st_mtime_ns),
                                "sha256": _sha256_file(p),
                            },
                        )
                    )
            else:
                # Fallback per-file so a single corrupt file never blocks the rest of the batch
                for aid, p in chunk:
                    try:
                        info = write_gps_exif(
                            p,
                            lat=lat,
                            lon=lon,
                            altitude=altitude,
                            raw_mode=raw_mode,
                            clear=clear,
                        )
                        succeeded.append((aid, info))
                    except Exception as exc:
                        failed.append((aid, str(exc)))
            if on_chunk_done:
                on_chunk_done(len(succeeded), len(failed))

    _run_in_place_chunks(in_place_photos, is_video=False)
    _run_in_place_chunks(in_place_videos, is_video=True)

    # Batch existing RAW XMP sidecars
    sc_tags = _gps_exif_tag_args(
        lat=lat, lon=lon, altitude=altitude, is_video=False, use_sidecar=True, clear=clear
    )
    for i in range(0, len(sidecar_existing), chunk_size):
        chunk = sidecar_existing[i : i + chunk_size]
        cmd = [
            exiftool_bin,
            "-overwrite_original_in_place",
            "-P",
            *sc_tags,
            *[str(sc) for _, _, sc in chunk],
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            for aid, _, sc in chunk:
                succeeded.append(
                    (
                        aid,
                        {
                            "target_path": str(sc),
                            "wrote_sidecar": True,
                            "modified_in_place": False,
                            "file_size": None,
                            "mtime_ns": None,
                            "sha256": None,
                        },
                    )
                )
        else:
            for aid, p, _ in chunk:
                try:
                    info = write_gps_exif(
                        p, lat=lat, lon=lon, altitude=altitude, raw_mode=raw_mode, clear=clear
                    )
                    succeeded.append((aid, info))
                except Exception as exc:
                    failed.append((aid, str(exc)))
        if on_chunk_done:
            on_chunk_done(len(succeeded), len(failed))

    # Batch creating new RAW XMP sidecars via -o %d%f.xmp
    for i in range(0, len(sidecar_new), chunk_size):
        chunk = sidecar_new[i : i + chunk_size]
        cmd = [
            exiftool_bin,
            "-P",
            *sc_tags,
            "-o",
            "%d%f.xmp",
            *[str(p) for _, p, _ in chunk],
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            for aid, _, sc in chunk:
                succeeded.append(
                    (
                        aid,
                        {
                            "target_path": str(sc),
                            "wrote_sidecar": True,
                            "modified_in_place": False,
                            "file_size": None,
                            "mtime_ns": None,
                            "sha256": None,
                        },
                    )
                )
        else:
            for aid, p, _ in chunk:
                try:
                    info = write_gps_exif(
                        p, lat=lat, lon=lon, altitude=altitude, raw_mode=raw_mode, clear=clear
                    )
                    succeeded.append((aid, info))
                except Exception as exc:
                    failed.append((aid, str(exc)))
        if on_chunk_done:
            on_chunk_done(len(succeeded), len(failed))

    return succeeded, failed


def write_capture_date_exif_batch(
    items: list[tuple[int, Path]],
    *,
    captured_dt: datetime,
    raw_mode: RawExifMode = "sidecar_xmp",
    sync_file_mtime: bool = True,
    chunk_size: int = 40,
    on_chunk_done: Callable[[int, int], None] | None = None,
) -> tuple[list[tuple[int, dict[str, Any]]], list[tuple[int, str]]]:
    """Batch-write EXIF DateTimeOriginal/CreateDate across many files in minimal ExifTool calls."""
    exiftool_bin = _find_exiftool_bin()
    if not exiftool_bin:
        return [], [(aid, "exiftool is not installed on this system") for aid, _ in items]

    dt_utc = captured_dt.astimezone(UTC)
    exif_dt_str = dt_utc.strftime("%Y:%m:%d %H:%M:%S")
    iso_dt_str = dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    preserve_flag = [] if sync_file_mtime else ["-P"]

    succeeded: list[tuple[int, dict[str, Any]]] = []
    failed: list[tuple[int, str]] = []

    in_place_photos: list[tuple[int, Path]] = []
    in_place_videos: list[tuple[int, Path]] = []
    other_items: list[tuple[int, Path]] = []

    for aid, path in items:
        if not path.is_file():
            failed.append((aid, f"Source file not found: {path.name}"))
            continue
        ext = path.suffix.lower()
        if ext in RAW_EXTENSIONS and raw_mode == "sidecar_xmp":
            other_items.append((aid, path))
        elif ext in VIDEO_EXTENSIONS:
            in_place_videos.append((aid, path))
        else:
            in_place_photos.append((aid, path))

    def _run_chunks(group: list[tuple[int, Path]], is_video: bool) -> None:
        tag_args = [
            f"-DateTimeOriginal={exif_dt_str}",
            f"-CreateDate={exif_dt_str}",
            f"-ModifyDate={exif_dt_str}",
        ]
        if is_video:
            tag_args.extend(
                [
                    f"-QuickTime:CreateDate={exif_dt_str}",
                    f"-QuickTime:ModifyDate={exif_dt_str}",
                    f"-QuickTime:MediaCreateDate={exif_dt_str}",
                    f"-Keys:CreationDate={iso_dt_str}",
                ]
            )
        for i in range(0, len(group), chunk_size):
            chunk = group[i : i + chunk_size]
            cmd = [
                exiftool_bin,
                "-overwrite_original_in_place",
                *preserve_flag,
                *tag_args,
                *[str(p) for _, p in chunk],
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if proc.returncode == 0:
                ts = dt_utc.timestamp()
                for aid, p in chunk:
                    if sync_file_mtime:
                        with contextlib.suppress(OSError):
                            os.utime(p, (ts, ts))
                    st = p.stat()
                    succeeded.append(
                        (
                            aid,
                            {
                                "target_path": str(p),
                                "wrote_sidecar": False,
                                "modified_in_place": True,
                                "file_size": int(st.st_size),
                                "mtime_ns": int(st.st_mtime_ns),
                                "sha256": _sha256_file(p),
                            },
                        )
                    )
            else:
                for aid, p in chunk:
                    try:
                        info = write_capture_date_exif(
                            p,
                            captured_dt=captured_dt,
                            raw_mode=raw_mode,
                            sync_file_mtime=sync_file_mtime,
                        )
                        succeeded.append((aid, info))
                    except Exception as exc:
                        failed.append((aid, str(exc)))
            if on_chunk_done:
                on_chunk_done(len(succeeded), len(failed))

    _run_chunks(in_place_photos, is_video=False)
    _run_chunks(in_place_videos, is_video=True)

    for aid, p in other_items:
        try:
            info = write_capture_date_exif(
                p,
                captured_dt=captured_dt,
                raw_mode=raw_mode,
                sync_file_mtime=sync_file_mtime,
            )
            succeeded.append((aid, info))
        except Exception as exc:
            failed.append((aid, str(exc)))
        if on_chunk_done:
            on_chunk_done(len(succeeded), len(failed))

    return succeeded, failed


class BackgroundExifQueue:
    """Single-worker daemon thread that executes batched ExifTool writes without blocking HTTP requests."""

    def __init__(self, *, publish_fn: Callable[[str, dict[str, Any]], None] | None = None) -> None:
        self._q: queue.Queue[dict[str, Any]] = queue.Queue()
        self._lock = threading.Lock()
        self._publish_fn = publish_fn
        self._total = 0
        self._done = 0
        self._failed = 0
        self._active = False
        self._last_label = ""
        self._last_error: str | None = None
        self._thread: threading.Thread | None = None

    def _ensure_started(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._run_loop,
                name="mirrormere-exif-writer",
                daemon=True,
            )
            self._thread.start()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active": self._active,
                "total": self._total,
                "done": self._done,
                "failed": self._failed,
                "remaining": max(0, self._total - self._done - self._failed),
                "label": self._last_label,
                "last_error": self._last_error,
            }

    def _broadcast(self) -> None:
        if self._publish_fn is not None:
            with contextlib.suppress(Exception):
                self._publish_fn("exif_write_progress", self.status())

    def enqueue(self, job: dict[str, Any]) -> dict[str, Any]:
        self._ensure_started()
        count = len(job.get("items") or [])
        with self._lock:
            if not self._active:
                self._total = count
                self._done = 0
                self._failed = 0
                self._last_error = None
                self._active = True
            else:
                self._total += count
            self._last_label = str(job.get("label") or "Writing EXIF metadata")
        self._q.put(job)
        self._broadcast()
        return self.status()

    def _run_loop(self) -> None:
        while True:
            job = self._q.get()
            try:
                self._execute_job(job)
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)
            finally:
                self._q.task_done()
                with self._lock:
                    if self._q.empty():
                        self._active = False
                self._broadcast()

    def _execute_job(self, job: dict[str, Any]) -> None:
        db: Database = job["db"]
        kind: str = job["kind"]
        items: list[tuple[int, Path]] = job["items"]
        prev_done = 0
        prev_failed = 0

        def _on_chunk(cur_done: int, cur_failed: int) -> None:
            nonlocal prev_done, prev_failed
            dd = cur_done - prev_done
            df = cur_failed - prev_failed
            prev_done = cur_done
            prev_failed = cur_failed
            with self._lock:
                self._done += dd
                self._failed += df
            self._broadcast()

        if kind == "gps":
            succeeded, failed = write_gps_exif_batch(
                items,
                lat=job.get("lat"),
                lon=job.get("lon"),
                altitude=job.get("altitude"),
                raw_mode=job.get("raw_mode", "sidecar_xmp"),
                clear=bool(job.get("clear", False)),
                on_chunk_done=_on_chunk,
            )
        elif kind == "date":
            succeeded, failed = write_capture_date_exif_batch(
                items,
                captured_dt=job["captured_dt"],
                raw_mode=job.get("raw_mode", "sidecar_xmp"),
                sync_file_mtime=bool(job.get("sync_file_mtime", True)),
                on_chunk_done=_on_chunk,
            )
        elif kind == "date_per_asset":
            succeeded = []
            failed = []
            for aid, src_path, item_dt in job.get("per_asset_items", []):
                try:
                    info = write_capture_date_exif(
                        src_path,
                        captured_dt=item_dt,
                        raw_mode=job.get("raw_mode", "sidecar_xmp"),
                        sync_file_mtime=bool(job.get("sync_file_mtime", True)),
                    )
                    succeeded.append((aid, info))
                    _on_chunk(1, 0)
                except Exception as exc:
                    failed.append((aid, str(exc)))
                    _on_chunk(0, 1)
        else:
            return

        if failed:
            with self._lock:
                self._last_error = failed[0][1]

        # Sync updated file_size / mtime_ns / sha256 into SQLite so scanner never re-ingests
        in_place_updates = [
            (aid, info)
            for aid, info in succeeded
            if info.get("modified_in_place") and info.get("file_size") is not None
        ]
        if in_place_updates:
            with db.write_tx() as wconn:
                for aid, info in in_place_updates:
                    if info.get("sha256"):
                        wconn.execute(
                            """
                            UPDATE assets
                            SET file_size = ?, mtime_ns = ?, sha256 = ?,
                                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                            WHERE id = ?
                            """,
                            (
                                int(info["file_size"]),
                                int(info["mtime_ns"]),
                                str(info["sha256"]),
                                aid,
                            ),
                        )
                    else:
                        wconn.execute(
                            """
                            UPDATE assets
                            SET file_size = ?, mtime_ns = ?,
                                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                            WHERE id = ?
                            """,
                            (
                                int(info["file_size"]),
                                int(info["mtime_ns"]),
                                aid,
                            ),
                        )


def _record_recent_location(
    conn: sqlite3.Connection,
    *,
    label: str,
    display_path: str,
    lat: float,
    lon: float,
    country_code: str | None = None,
    city_name: str | None = None,
) -> None:
    raw = settings_q.get_setting(conn, RECENT_LOCATIONS_SETTING_KEY, "[]") or "[]"
    try:
        items = json.loads(raw)
        if not isinstance(items, list):
            items = []
    except json.JSONDecodeError:
        items = []

    new_entry = {
        "label": label,
        "display_path": display_path,
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "country_code": country_code,
        "city_name": city_name,
        "used_at": _fmt_iso_utc(datetime.now(UTC)),
    }
    filtered = [
        item
        for item in items
        if isinstance(item, dict)
        and (
            haversine_km(
                float(item.get("lat", 0.0)),
                float(item.get("lon", 0.0)),
                lat,
                lon,
            )
            > 0.15
            or str(item.get("label", "")).lower() != label.lower()
        )
    ]
    updated = [new_entry, *filtered][:MAX_RECENT_LOCATIONS]
    conn.execute(
        """
        INSERT INTO app_settings (key, value_json, updated_at)
        VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        ON CONFLICT(key) DO UPDATE SET
            value_json = excluded.value_json,
            updated_at = excluded.updated_at
        """,
        (RECENT_LOCATIONS_SETTING_KEY, json.dumps(updated)),
    )


def list_recent_locations(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    raw = settings_q.get_setting(conn, RECENT_LOCATIONS_SETTING_KEY, "[]") or "[]"
    try:
        items = json.loads(raw)
        if isinstance(items, list):
            return [item for item in items if isinstance(item, dict)]
    except json.JSONDecodeError:
        pass
    return []


def apply_gps_to_assets(
    db: Database,
    *,
    asset_ids: list[int],
    lat: float,
    lon: float,
    altitude: float | None = None,
    place_name: str | None = None,
    write_exif: bool = True,
    raw_mode: RawExifMode = "sidecar_xmp",
    background: bool = False,
    background_queue: BackgroundExifQueue | None = None,
    geonames_db_path: Path | None = None,
    exif_writer_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assign GPS coordinates to one or more assets (instant catalog + batched/background ExifTool)."""
    unique_ids = list(dict.fromkeys(int(aid) for aid in asset_ids))
    if not unique_ids:
        return {
            "tagged_count": 0,
            "exif_written_count": 0,
            "exif_queued_count": 0,
            "sidecar_written_count": 0,
            "failed_count": 0,
            "display_path": f"{lat:.5f}, {lon:.5f}",
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "results": [],
        }

    # Resolve location hierarchy once from offline geonames.db (and honor Saved Places like Home!)
    rev = reverse_geocode_coords(lat, lon, geonames_db_path=geonames_db_path, allow_online=False)
    with db.read_conn() as rconn:
        matched_saved = match_saved_place(rconn, lat, lon)
    explicit_place = (place_name or "").strip() or None
    landmark = explicit_place or (str(matched_saved["name"]) if matched_saved else rev["neighborhood_or_landmark"])
    city_name = rev["city_name"]
    if explicit_place and city_name and explicit_place.lower() == city_name.lower():
        landmark = None
    display_path = (
        _build_display_path(rev["country_name"], rev["admin1_name"], city_name, landmark)
        or explicit_place
        or f"{lat:.5f}, {lon:.5f}"
    )
    recent_label = explicit_place or landmark or city_name or display_path

    ph = ",".join("?" for _ in unique_ids)
    with db.read_conn() as rconn:
        rows = rconn.execute(
            f"""
            SELECT a.id, a.library_id, a.rel_path, a.filename, l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id IN ({ph}) AND a.status != 'ignored'
            """,
            unique_ids,
        ).fetchall()
    row_by_id = {int(r["id"]): dict(r) for r in rows}

    tagged_count = 0
    exif_written_count = 0
    exif_queued_count = 0
    sidecar_written_count = 0
    failed_count = 0
    results: list[dict[str, Any]] = []
    db_updates: list[tuple[int, dict[str, Any] | None]] = []
    valid_targets: list[tuple[int, Path]] = []

    for aid in unique_ids:
        row = row_by_id.get(aid)
        if row is None:
            failed_count += 1
            results.append(
                {
                    "asset_id": aid,
                    "status": "failed",
                    "exif_written": False,
                    "wrote_sidecar": False,
                    "error": f"Asset {aid} not found",
                }
            )
            continue

        lib_root = Path(str(row["root_path"])).resolve()
        source_path = (lib_root / str(row["rel_path"])).resolve()
        if not source_path.is_relative_to(lib_root):
            failed_count += 1
            results.append(
                {
                    "asset_id": aid,
                    "status": "failed",
                    "exif_written": False,
                    "wrote_sidecar": False,
                    "error": "Asset path escapes library root",
                }
            )
            continue
        valid_targets.append((aid, source_path))

    # Fast path 1: Background EXIF queue (instant catalog update + batched background ExifTool!)
    use_bg = bool(write_exif and background and background_queue is not None and exif_writer_fn is None)
    if use_bg:
        if not _find_exiftool_bin():
            for aid, _ in valid_targets:
                failed_count += 1
                results.append(
                    {
                        "asset_id": aid,
                        "status": "failed",
                        "exif_written": False,
                        "wrote_sidecar": False,
                        "error": "exiftool is not installed on this system",
                    }
                )
        else:
            for aid, _ in valid_targets:
                db_updates.append((aid, None))
                tagged_count += 1
                exif_queued_count += 1
                results.append(
                    {
                        "asset_id": aid,
                        "status": "tagged",
                        "exif_written": False,
                        "wrote_sidecar": False,
                        "target_path": None,
                        "error": None,
                    }
                )
    elif write_exif and exif_writer_fn is None:
        # Fast path 2: Synchronous batched ExifTool (~20x faster than 1 process per file)
        succ, errs = write_gps_exif_batch(
            valid_targets,
            lat=lat,
            lon=lon,
            altitude=altitude,
            raw_mode=raw_mode,
            clear=False,
        )
        for aid, err_msg in errs:
            failed_count += 1
            results.append(
                {
                    "asset_id": aid,
                    "status": "failed",
                    "exif_written": False,
                    "wrote_sidecar": False,
                    "error": err_msg,
                }
            )
        for aid, write_info in succ:
            db_updates.append((aid, write_info))
            tagged_count += 1
            exif_written_count += 1
            wrote_sc = bool(write_info.get("wrote_sidecar"))
            if wrote_sc:
                sidecar_written_count += 1
            results.append(
                {
                    "asset_id": aid,
                    "status": "tagged",
                    "exif_written": True,
                    "wrote_sidecar": wrote_sc,
                    "target_path": write_info.get("target_path"),
                    "error": None,
                }
            )
    else:
        # Catalog-only or injectable test writer
        for aid, source_path in valid_targets:
            write_info: dict[str, Any] | None = None
            if write_exif and exif_writer_fn is not None:
                try:
                    write_info = exif_writer_fn(
                        source_path,
                        lat=lat,
                        lon=lon,
                        altitude=altitude,
                        raw_mode=raw_mode,
                        clear=False,
                    )
                except Exception as exc:
                    failed_count += 1
                    results.append(
                        {
                            "asset_id": aid,
                            "status": "failed",
                            "exif_written": False,
                            "wrote_sidecar": False,
                            "error": str(exc),
                        }
                    )
                    continue
            db_updates.append((aid, write_info))
            tagged_count += 1
            wrote_sc = bool(write_info and write_info.get("wrote_sidecar"))
            if write_info is not None:
                exif_written_count += 1
            if wrote_sc:
                sidecar_written_count += 1
            results.append(
                {
                    "asset_id": aid,
                    "status": "tagged",
                    "exif_written": write_info is not None,
                    "wrote_sidecar": wrote_sc,
                    "target_path": write_info.get("target_path") if write_info else None,
                    "error": None,
                }
            )

    if db_updates:
        with db.write_tx() as wconn:
            _ensure_geo_ignored_table(wconn)
            for aid, write_info in db_updates:
                wconn.execute("DELETE FROM geo_ignored_assets WHERE asset_id = ?", (aid,))
                if write_info and write_info.get("modified_in_place"):
                    wconn.execute(
                        """
                        UPDATE assets
                        SET file_size = ?,
                            mtime_ns = ?,
                            sha256 = ?,
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ?
                        """,
                        (
                            int(write_info["file_size"]),
                            int(write_info["mtime_ns"]),
                            str(write_info["sha256"]),
                            aid,
                        ),
                    )
                wconn.execute(
                    """
                    INSERT INTO asset_metadata (
                        asset_id, gps_lat, gps_lon, raw_exif_json, extractor_version, extracted_at
                    )
                    VALUES (?, ?, ?, '{}', 'geo_tagger', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                    ON CONFLICT(asset_id) DO UPDATE SET
                        gps_lat = excluded.gps_lat,
                        gps_lon = excluded.gps_lon
                    """,
                    (aid, float(lat), float(lon)),
                )
                map_ocr_q.upsert_asset_gps_rtree(wconn, aid, lat, lon)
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
                        rev["geoname_id"],
                        rev["country_code"],
                        rev["country_name"],
                        rev["admin1_name"],
                        rev["admin2_name"],
                        city_name,
                        landmark,
                        display_path,
                        float(lat),
                        float(lon),
                        rev["distance_km"],
                    ),
                )
                assets_q.sync_asset_search_doc(wconn, aid)

            _record_recent_location(
                wconn,
                label=recent_label,
                display_path=display_path,
                lat=lat,
                lon=lon,
                country_code=rev["country_code"],
                city_name=city_name,
            )

    if use_bg and background_queue is not None and exif_queued_count > 0:
        background_queue.enqueue(
            {
                "db": db,
                "kind": "gps",
                "items": valid_targets,
                "lat": lat,
                "lon": lon,
                "altitude": altitude,
                "raw_mode": raw_mode,
                "clear": False,
                "label": f"Writing GPS EXIF → {recent_label}",
            }
        )

    return {
        "tagged_count": tagged_count,
        "exif_written_count": exif_written_count,
        "exif_queued_count": exif_queued_count,
        "sidecar_written_count": sidecar_written_count,
        "failed_count": failed_count,
        "display_path": display_path,
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "results": results,
    }


def clear_gps_from_assets(
    db: Database,
    *,
    asset_ids: list[int],
    write_exif: bool = True,
    raw_mode: RawExifMode = "sidecar_xmp",
    exif_writer_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Remove GPS tags from catalog (and optionally from file EXIF/XMP)."""
    unique_ids = list(dict.fromkeys(int(aid) for aid in asset_ids))
    if not unique_ids:
        return {"cleared_count": 0, "failed_count": 0}

    writer = exif_writer_fn or write_gps_exif
    ph = ",".join("?" for _ in unique_ids)
    with db.read_conn() as rconn:
        rows = rconn.execute(
            f"""
            SELECT a.id, a.rel_path, l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id IN ({ph}) AND a.status != 'ignored'
            """,
            unique_ids,
        ).fetchall()

    cleared_updates: list[tuple[int, dict[str, Any] | None]] = []
    failed_count = 0
    for r in rows:
        aid = int(r["id"])
        lib_root = Path(str(r["root_path"])).resolve()
        source_path = (lib_root / str(r["rel_path"])).resolve()
        if not source_path.is_relative_to(lib_root):
            failed_count += 1
            continue
        write_info: dict[str, Any] | None = None
        if write_exif and source_path.is_file():
            try:
                write_info = writer(
                    source_path,
                    lat=None,
                    lon=None,
                    raw_mode=raw_mode,
                    clear=True,
                )
            except Exception:
                failed_count += 1
                continue
        cleared_updates.append((aid, write_info))

    if cleared_updates:
        with db.write_tx() as wconn:
            for aid, write_info in cleared_updates:
                if write_info and write_info.get("modified_in_place"):
                    wconn.execute(
                        """
                        UPDATE assets
                        SET file_size = ?, mtime_ns = ?, sha256 = ?,
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ?
                        """,
                        (
                            int(write_info["file_size"]),
                            int(write_info["mtime_ns"]),
                            str(write_info["sha256"]),
                            aid,
                        ),
                    )
                wconn.execute(
                    "UPDATE asset_metadata SET gps_lat = NULL, gps_lon = NULL WHERE asset_id = ?",
                    (aid,),
                )
                map_ocr_q.delete_asset_gps_rtree(wconn, aid)
                wconn.execute("DELETE FROM asset_locations WHERE asset_id = ?", (aid,))
                assets_q.sync_asset_search_doc(wconn, aid)

    return {"cleared_count": len(cleared_updates), "failed_count": failed_count}


# ---------------------------------------------------------------------------
# 3. Multi-Signal Local AI GPS Recommendation Engine
# ---------------------------------------------------------------------------


def _recommend_temporal_sync(
    conn: sqlite3.Connection,
    *,
    asset_id: int,
    captured_at_utc: str,
    window_hours: float = 6.0,
    clock_offset_minutes: int = 0,
) -> dict[str, Any] | None:
    """Match an untagged photo to GPS-tagged photos taken around the same time (e.g. Sony + Phone)."""
    base_dt = _parse_iso_utc(captured_at_utc)
    if base_dt is None:
        return None
    target_dt = base_dt + timedelta(minutes=int(clock_offset_minutes))
    lo_iso = _fmt_iso_utc(target_dt - timedelta(hours=window_hours))
    hi_iso = _fmt_iso_utc(target_dt + timedelta(hours=window_hours))

    # Look for nearest GPS-tagged photo before and after target_dt
    prev_row = conn.execute(
        """
        SELECT
            a.id, a.filename, a.captured_at_utc,
            r.min_lat AS lat, r.min_lon AS lon,
            m.camera_make, m.camera_model,
            l.display_path, l.city_name, l.neighborhood_or_landmark
        FROM assets a
        JOIN rtree_asset_gps r ON r.asset_id = a.id
        LEFT JOIN asset_metadata m ON m.asset_id = a.id
        LEFT JOIN asset_locations l ON l.asset_id = a.id
        WHERE a.status = 'active'
          AND a.primary_asset_id IS NULL
          AND a.id != ?
          AND a.captured_at_utc BETWEEN ? AND ?
        ORDER BY a.captured_at_utc DESC
        LIMIT 1
        """,
        (asset_id, lo_iso, _fmt_iso_utc(target_dt)),
    ).fetchone()

    next_row = conn.execute(
        """
        SELECT
            a.id, a.filename, a.captured_at_utc,
            r.min_lat AS lat, r.min_lon AS lon,
            m.camera_make, m.camera_model,
            l.display_path, l.city_name, l.neighborhood_or_landmark
        FROM assets a
        JOIN rtree_asset_gps r ON r.asset_id = a.id
        LEFT JOIN asset_metadata m ON m.asset_id = a.id
        LEFT JOIN asset_locations l ON l.asset_id = a.id
        WHERE a.status = 'active'
          AND a.primary_asset_id IS NULL
          AND a.id != ?
          AND a.captured_at_utc BETWEEN ? AND ?
        ORDER BY a.captured_at_utc ASC
        LIMIT 1
        """,
        (asset_id, _fmt_iso_utc(target_dt), hi_iso),
    ).fetchone()

    if prev_row is None and next_row is None:
        return None

    prev_dt = _parse_iso_utc(prev_row["captured_at_utc"]) if prev_row else None
    next_dt = _parse_iso_utc(next_row["captured_at_utc"]) if next_row else None
    prev_delta_s = abs((target_dt - prev_dt).total_seconds()) if prev_dt else math.inf
    next_delta_s = abs((next_dt - target_dt).total_seconds()) if next_dt else math.inf

    interpolated = False
    if (
        prev_row is not None
        and next_row is not None
        and prev_delta_s <= 1800
        and next_delta_s <= 1800
        and (prev_delta_s + next_delta_s) > 0
        and haversine_km(
            float(prev_row["lat"]),
            float(prev_row["lon"]),
            float(next_row["lat"]),
            float(next_row["lon"]),
        )
        <= 15.0
    ):
        frac = prev_delta_s / (prev_delta_s + next_delta_s)
        lat = float(prev_row["lat"]) + frac * (float(next_row["lat"]) - float(prev_row["lat"]))
        lon = float(prev_row["lon"]) + frac * (float(next_row["lon"]) - float(prev_row["lon"]))
        anchor = prev_row if prev_delta_s <= next_delta_s else next_row
        best_delta_s = min(prev_delta_s, next_delta_s)
        interpolated = True
    else:
        anchor = prev_row if prev_delta_s <= next_delta_s else next_row
        assert anchor is not None
        lat = float(anchor["lat"])
        lon = float(anchor["lon"])
        best_delta_s = min(prev_delta_s, next_delta_s)

    delta_min = round(best_delta_s / 60.0, 1)
    if delta_min <= 5.0:
        confidence = 0.97 if interpolated else 0.95
    elif delta_min <= 15.0:
        confidence = 0.92
    elif delta_min <= 60.0:
        confidence = 0.85
    elif delta_min <= 180.0:
        confidence = 0.74
    else:
        confidence = 0.60

    cam_label = " ".join(
        p.strip()
        for p in (anchor["camera_make"] or "", anchor["camera_model"] or "")
        if p and p.strip()
    )
    # Deduplicate make repeated in model (e.g. "OPPO OPPO Find X9 Ultra")
    cam_parts = cam_label.split()
    if len(cam_parts) >= 2 and cam_parts[0].lower() == cam_parts[1].lower():
        cam_label = " ".join(cam_parts[1:])
    cam_str = cam_label or "another GPS-tagged photo"

    if delta_min < 1.0:
        time_str = f"{int(round(best_delta_s))} sec away"
    elif delta_min < 60.0:
        time_str = f"{int(round(delta_min))} min away"
    else:
        time_str = f"{delta_min / 60.0:.1f} hr away"

    reason = (
        f"Interpolated between GPS photos ({cam_str}, {time_str})"
        if interpolated
        else f"Taken {time_str} from {cam_str}"
    )
    if clock_offset_minutes:
        reason += f" (with {clock_offset_minutes:+d}m clock offset)"

    place_label = (
        str(anchor["display_path"])
        if anchor["display_path"]
        else f"{lat:.4f}, {lon:.4f}"
    )

    return {
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "place_name": anchor["neighborhood_or_landmark"] or anchor["city_name"] or place_label,
        "display_path": place_label,
        "confidence": round(confidence, 3),
        "signals": ["temporal_sync"],
        "reason": reason,
        "evidence": [
            {
                "asset_id": int(anchor["id"]),
                "filename": str(anchor["filename"]),
                "micro_url": f"/media/proxy/{int(anchor['id'])}/micro_320",
                "camera": cam_label or None,
                "delta_minutes": delta_min,
                "similarity": None,
            }
        ],
    }


def _recommend_visual_similarity(
    conn: sqlite3.Connection,
    *,
    asset_id: int,
) -> dict[str, Any] | None:
    """Cluster GPS-tagged visually similar photos via 512-d BLAS visual embeddings."""
    try:
        sim_resp = visual_q.find_visually_similar(conn, asset_id, limit=24)
    except Exception:
        return None
    if not sim_resp.items:
        return None

    sim_map = {item.id: float(item.similarity) for item in sim_resp.items if item.similarity >= 0.68}
    if not sim_map:
        return None

    sim_ids = list(sim_map.keys())
    ph = ",".join("?" for _ in sim_ids)
    rows = conn.execute(
        f"""
        SELECT
            a.id, a.filename,
            r.min_lat AS lat, r.min_lon AS lon,
            l.display_path, l.city_name, l.neighborhood_or_landmark
        FROM assets a
        JOIN rtree_asset_gps r ON r.asset_id = a.id
        LEFT JOIN asset_locations l ON l.asset_id = a.id
        WHERE a.id IN ({ph}) AND a.status = 'active'
        """,
        sim_ids,
    ).fetchall()
    if not rows:
        return None

    # Greedy spatial clustering within 2.5 km weighted by similarity^2
    points = [
        {
            "id": int(r["id"]),
            "filename": str(r["filename"]),
            "lat": float(r["lat"]),
            "lon": float(r["lon"]),
            "display_path": str(r["display_path"] or ""),
            "place_name": r["neighborhood_or_landmark"] or r["city_name"],
            "sim": sim_map[int(r["id"])],
        }
        for r in rows
    ]

    best_cluster: list[dict[str, Any]] = []
    best_weight = 0.0
    for seed in points:
        cluster = [
            p
            for p in points
            if haversine_km(seed["lat"], seed["lon"], p["lat"], p["lon"]) <= 2.5
        ]
        weight = sum(p["sim"] ** 2 for p in cluster)
        if weight > best_weight:
            best_weight = weight
            best_cluster = cluster

    if not best_cluster:
        return None

    best_cluster.sort(key=lambda p: p["sim"], reverse=True)
    top_sim = best_cluster[0]["sim"]
    if len(best_cluster) == 1 and top_sim < 0.80:
        return None

    w_sum = sum(p["sim"] ** 2 for p in best_cluster)
    lat = sum(p["lat"] * (p["sim"] ** 2) for p in best_cluster) / w_sum
    lon = sum(p["lon"] * (p["sim"] ** 2) for p in best_cluster) / w_sum

    # Confidence scales smoothly with similarity and cluster support
    base_conf = 0.58 + 0.30 * max(0.0, min(1.0, (top_sim - 0.68) / 0.27))
    support_bonus = min(0.10, 0.03 * (len(best_cluster) - 1))
    confidence = min(0.92, base_conf + support_bonus)

    anchor = best_cluster[0]
    display_path = anchor["display_path"] or f"{lat:.4f}, {lon:.4f}"
    reason = (
        f"Visually matches {len(best_cluster)} GPS-tagged "
        f"{'photo' if len(best_cluster) == 1 else 'photos'} "
        f"(top match {int(round(top_sim * 100))}%)"
    )
    return {
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "place_name": anchor["place_name"] or display_path,
        "display_path": display_path,
        "confidence": round(confidence, 3),
        "signals": ["visual_similarity"],
        "reason": reason,
        "evidence": [
            {
                "asset_id": p["id"],
                "filename": p["filename"],
                "micro_url": f"/media/proxy/{p['id']}/micro_320",
                "camera": None,
                "delta_minutes": None,
                "similarity": round(p["sim"], 3),
            }
            for p in best_cluster[:4]
        ],
    }


def _recommend_folder_sibling(
    conn: sqlite3.Connection,
    *,
    library_id: int,
    dir_path: str,
    exclude_asset_id: int,
) -> dict[str, Any] | None:
    """Check if sibling photos in the exact same folder share a strong GPS cluster."""
    if not dir_path or dir_path in (".", "/"):
        return None
    rows = conn.execute(
        """
        SELECT
            a.id, a.filename,
            r.min_lat AS lat, r.min_lon AS lon,
            l.display_path, l.city_name, l.neighborhood_or_landmark
        FROM assets a
        JOIN rtree_asset_gps r ON r.asset_id = a.id
        LEFT JOIN asset_locations l ON l.asset_id = a.id
        WHERE a.library_id = ?
          AND a.dir_path = ?
          AND a.status = 'active'
          AND a.primary_asset_id IS NULL
          AND a.id != ?
        LIMIT 80
        """,
        (library_id, dir_path, exclude_asset_id),
    ).fetchall()
    if len(rows) < 2:
        return None

    pts = [dict(r) for r in rows]
    best_cluster: list[dict[str, Any]] = []
    for seed in pts[:25]:
        cluster = [
            p
            for p in pts
            if haversine_km(float(seed["lat"]), float(seed["lon"]), float(p["lat"]), float(p["lon"]))
            <= 5.0
        ]
        if len(cluster) > len(best_cluster):
            best_cluster = cluster

    ratio = len(best_cluster) / len(pts)
    if len(best_cluster) < 2 or ratio < 0.60:
        return None

    lat = sum(float(p["lat"]) for p in best_cluster) / len(best_cluster)
    lon = sum(float(p["lon"]) for p in best_cluster) / len(best_cluster)
    anchor = best_cluster[0]
    folder_leaf = dir_path.rsplit("/", 1)[-1]
    display_path = str(anchor["display_path"] or f"{lat:.4f}, {lon:.4f}")
    confidence = min(0.84, 0.62 + 0.22 * ratio)
    return {
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "place_name": anchor["neighborhood_or_landmark"] or anchor["city_name"] or display_path,
        "display_path": display_path,
        "confidence": round(confidence, 3),
        "signals": ["folder_sibling"],
        "reason": f"{len(best_cluster)} of {len(pts)} tagged photos in '{folder_leaf}' share this location",
        "evidence": [
            {
                "asset_id": int(p["id"]),
                "filename": str(p["filename"]),
                "micro_url": f"/media/proxy/{int(p['id'])}/micro_320",
                "camera": None,
                "delta_minutes": None,
                "similarity": None,
            }
            for p in best_cluster[:3]
        ],
    }


def _recommend_clue_match(
    conn: sqlite3.Connection,
    *,
    asset_id: int,
    dir_path: str,
    geonames_db_path: Path | None,
) -> dict[str, Any] | None:
    """Match folder name / VLM summary / OCR clues against offline geonames.db."""
    gconn = _open_geonames_ro(geonames_db_path)
    if gconn is None:
        return None

    try:
        # Check if VLM already inferred a location on this asset
        loc_row = conn.execute(
            """
            SELECT city_name, admin1_name, country_name, neighborhood_or_landmark,
                   display_path, resolved_lat, resolved_lon, confidence
            FROM asset_locations
            WHERE asset_id = ? AND source = 'vlm_inferred'
              AND resolved_lat IS NOT NULL AND resolved_lon IS NOT NULL
            """,
            (asset_id,),
        ).fetchone()
        if loc_row is not None:
            return {
                "lat": round(float(loc_row["resolved_lat"]), 6),
                "lon": round(float(loc_row["resolved_lon"]), 6),
                "place_name": (
                    loc_row["neighborhood_or_landmark"]
                    or loc_row["city_name"]
                    or loc_row["display_path"]
                ),
                "display_path": str(loc_row["display_path"]),
                "confidence": round(min(0.75, max(0.45, float(loc_row["confidence"] or 0.6))), 3),
                "signals": ["clue_match"],
                "reason": f"Visual AI inferred '{loc_row['display_path']}' from scene cues",
                "evidence": [],
            }

        # Extract meaningful place phrases from folder name (e.g. "2025/Bahamas Trip" -> "Bahamas")
        candidates: list[str] = []
        if dir_path:
            leaf = dir_path.rsplit("/", 1)[-1]
            cleaned_leaf = re.sub(r"\b(19|20)\d{2}\b", " ", leaf)
            cleaned_leaf = re.sub(r"[_\-\(\)&,]+", " ", cleaned_leaf)
            tokens = [
                t
                for t in cleaned_leaf.split()
                if len(t) >= 3 and t.lower() not in _PLACE_STOPWORDS and not t.isdigit()
            ]
            if len(tokens) >= 2:
                candidates.append(" ".join(tokens[:2]))
            for tok in tokens[:3]:
                if len(tok) >= 4:
                    candidates.append(tok)

        for phrase in candidates:
            matches = search_places(gconn, phrase, limit=3)
            for m in matches:
                if (m.city_name and m.city_name.lower() == phrase.lower()) or (
                    m.neighborhood_or_landmark
                    and m.neighborhood_or_landmark.lower() == phrase.lower()
                ):
                    return {
                        "lat": round(m.resolved_lat, 6),
                        "lon": round(m.resolved_lon, 6),
                        "place_name": m.neighborhood_or_landmark or m.city_name or m.display_path,
                        "display_path": m.display_path,
                        "confidence": 0.58,
                        "signals": ["clue_match"],
                        "reason": f"Folder name '{dir_path.rsplit('/', 1)[-1]}' matches {m.display_path}",
                        "evidence": [],
                    }
    finally:
        gconn.close()
    return None


def _merge_candidates(
    candidates: list[dict[str, Any]],
    *,
    geonames_db_path: Path | None,
) -> list[dict[str, Any]]:
    """Merge agreeing GPS candidates within 1.5 km into multi-signal boosted recommendations."""
    merged: list[dict[str, Any]] = []
    for cand in sorted(candidates, key=lambda c: c["confidence"], reverse=True):
        joined = False
        for existing in merged:
            dist = haversine_km(existing["lat"], existing["lon"], cand["lat"], cand["lon"])
            if dist <= 1.5:
                # Merge signals and boost confidence!
                for sig in cand["signals"]:
                    if sig not in existing["signals"]:
                        existing["signals"].append(sig)
                existing["confidence"] = round(
                    min(0.99, existing["confidence"] + 0.08 * cand["confidence"]),
                    3,
                )
                if cand["reason"] not in existing["reason"]:
                    existing["reason"] = f"{existing['reason']} · {cand['reason']}"
                seen_ev = {ev["asset_id"] for ev in existing["evidence"]}
                for ev in cand["evidence"]:
                    if ev["asset_id"] not in seen_ev:
                        existing["evidence"].append(ev)
                        seen_ev.add(ev["asset_id"])
                joined = True
                break
        if not joined:
            merged.append(dict(cand))

    merged.sort(key=lambda c: c["confidence"], reverse=True)

    # Enrich any raw coordinate display_path via offline geonames
    gconn = _open_geonames_ro(geonames_db_path)
    if gconn is not None:
        try:
            for item in merged[:3]:
                if not item.get("display_path") or "," in item["display_path"] and item["display_path"][0].isdigit():
                    m = reverse_geocode(gconn, item["lat"], item["lon"])
                    if m is not None:
                        item["display_path"] = m.display_path
                        item["place_name"] = m.neighborhood_or_landmark or m.city_name or m.display_path
        finally:
            gconn.close()

    return merged[:3]


def recommend_gps_for_assets(
    conn: sqlite3.Connection,
    *,
    asset_ids: list[int],
    geonames_db_path: Path | None,
    window_hours: float = 6.0,
    clock_offset_minutes: int = 0,
    include_visual: bool = True,
) -> dict[str, Any]:
    """Compute multi-signal local AI GPS recommendations for selected asset(s)."""
    unique_ids = list(dict.fromkeys(int(aid) for aid in asset_ids))[:50]
    if not unique_ids:
        return {"recommendations": [], "per_asset": {}}

    ph = ",".join("?" for _ in unique_ids)
    rows = conn.execute(
        f"""
        SELECT id, library_id, dir_path, filename, captured_at_utc, media_type
        FROM assets
        WHERE id IN ({ph}) AND status = 'active'
        ORDER BY captured_at_utc ASC
        """,
        unique_ids,
    ).fetchall()
    if not rows:
        return {"recommendations": [], "per_asset": {}}

    # Sample up to 3 representative shots across the selection for fast batch recommendations
    sample_rows = list(rows) if len(rows) <= 3 else [rows[0], rows[len(rows) // 2], rows[-1]]

    all_candidates: list[dict[str, Any]] = []
    per_asset: dict[int, list[dict[str, Any]]] = {}

    for row in sample_rows:
        aid = int(row["id"])
        local_cands: list[dict[str, Any]] = []
        row_dir = str(row["dir_path"] or "")
        row_cap = str(row["captured_at_utc"] or "")

        # Guard Phone Sync against stripped-EXIF exports whose FileModifyDate year conflicts with folder year
        if not _has_folder_year_mismatch(row_dir, row_cap):
            t_cand = _recommend_temporal_sync(
                conn,
                asset_id=aid,
                captured_at_utc=row_cap,
                window_hours=window_hours,
                clock_offset_minutes=clock_offset_minutes,
            )
            if t_cand:
                local_cands.append(t_cand)

        if include_visual and str(row["media_type"]) == "photo":
            v_cand = _recommend_visual_similarity(conn, asset_id=aid)
            if v_cand:
                local_cands.append(v_cand)

        f_cand = _recommend_folder_sibling(
            conn,
            library_id=int(row["library_id"]),
            dir_path=str(row["dir_path"] or ""),
            exclude_asset_id=aid,
        )
        if f_cand:
            local_cands.append(f_cand)

        c_cand = _recommend_clue_match(
            conn,
            asset_id=aid,
            dir_path=str(row["dir_path"] or ""),
            geonames_db_path=geonames_db_path,
        )
        if c_cand:
            local_cands.append(c_cand)

        merged_one = _merge_candidates(local_cands, geonames_db_path=geonames_db_path)
        per_asset[aid] = merged_one
        all_candidates.extend(merged_one)

    combined = _merge_candidates(all_candidates, geonames_db_path=geonames_db_path)
    return {
        "recommendations": combined,
        "per_asset": per_asset,
    }


# ---------------------------------------------------------------------------
# 4. Untagged Photos Grouping for "Needs GPS" Studio
# ---------------------------------------------------------------------------


def _ensure_geo_ignored_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS geo_ignored_assets (
            asset_id   INTEGER PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
            ignored_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        ) STRICT
        """
    )


def _has_geo_ignored_table(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='geo_ignored_assets'"
    ).fetchone()
    return row is not None


def ignore_untagged_assets(db: Database, asset_ids: list[int]) -> int:
    unique_ids = list(dict.fromkeys(int(a) for a in asset_ids))
    if not unique_ids:
        return 0
    with db.write_tx() as wconn:
        _ensure_geo_ignored_table(wconn)
        wconn.executemany(
            "INSERT OR IGNORE INTO geo_ignored_assets (asset_id) VALUES (?)",
            [(aid,) for aid in unique_ids],
        )
    return len(unique_ids)


def unignore_untagged_assets(db: Database, asset_ids: list[int]) -> int:
    unique_ids = list(dict.fromkeys(int(a) for a in asset_ids))
    if not unique_ids:
        return 0
    with db.write_tx() as wconn:
        _ensure_geo_ignored_table(wconn)
        ph = ",".join("?" for _ in unique_ids)
        cur = wconn.execute(
            f"DELETE FROM geo_ignored_assets WHERE asset_id IN ({ph})",
            unique_ids,
        )
        return int(cur.rowcount or 0)


def list_untagged_groups(
    conn: sqlite3.Connection,
    *,
    geonames_db_path: Path | None,
    library_id: int | None = None,
    camera: str | None = None,
    year: int | None = None,
    folder_query: str | None = None,
    show_ignored: bool = False,
    window_hours: float = 6.0,
    clock_offset_minutes: int = 0,
    limit: int = 24,
    offset: int = 0,
) -> dict[str, Any]:
    """Group untagged photos by (day, folder, camera) with instant local GPS recommendations."""
    has_ig_table = _has_geo_ignored_table(conn)
    ig_join = "LEFT JOIN geo_ignored_assets gi ON gi.asset_id = a.id" if has_ig_table else ""
    ig_filter = (
        ("gi.asset_id IS NOT NULL" if show_ignored else "gi.asset_id IS NULL")
        if has_ig_table
        else ("1 = 0" if show_ignored else "1 = 1")
    )

    where = [
        "a.status = 'active'",
        "a.primary_asset_id IS NULL",
        "r.asset_id IS NULL",
        "(m.gps_lat IS NULL OR m.gps_lon IS NULL)",
        ig_filter,
    ]
    params: list[Any] = []
    if library_id is not None:
        where.append("a.library_id = ?")
        params.append(int(library_id))
    if year is not None:
        where.append("a.captured_year = ?")
        params.append(int(year))
    if camera:
        where.append("COALESCE(NULLIF(TRIM(m.camera_model), ''), 'Unknown Camera') = ?")
        params.append(camera.strip())
    if folder_query and folder_query.strip():
        where.append("a.dir_path LIKE ? COLLATE NOCASE")
        params.append(f"%{folder_query.strip()}%")

    where_sql = " AND ".join(where)

    total_untagged = int(
        conn.execute(
            f"""
            SELECT COUNT(*)
            FROM assets a
            LEFT JOIN rtree_asset_gps r ON r.asset_id = a.id
            LEFT JOIN asset_metadata m ON m.asset_id = a.id
            {ig_join}
            WHERE {where_sql}
            """,
            params,
        ).fetchone()[0]
    )

    ignored_count = 0
    if has_ig_table:
        ig_where = [
            "a.status = 'active'",
            "a.primary_asset_id IS NULL",
            "r.asset_id IS NULL",
            "(m.gps_lat IS NULL OR m.gps_lon IS NULL)",
        ]
        ig_params: list[Any] = []
        if library_id is not None:
            ig_where.append("a.library_id = ?")
            ig_params.append(int(library_id))
        ignored_count = int(
            conn.execute(
                f"""
                SELECT COUNT(*)
                FROM geo_ignored_assets gi
                JOIN assets a ON a.id = gi.asset_id
                LEFT JOIN rtree_asset_gps r ON r.asset_id = a.id
                LEFT JOIN asset_metadata m ON m.asset_id = a.id
                WHERE {" AND ".join(ig_where)}
                """,
                ig_params,
            ).fetchone()[0]
        )

    # Facets (top cameras & years missing GPS across the library filter)
    facet_where = [
        "a.status = 'active'",
        "a.primary_asset_id IS NULL",
        "r.asset_id IS NULL",
        "(m.gps_lat IS NULL OR m.gps_lon IS NULL)",
        ig_filter,
    ]
    facet_params: list[Any] = []
    if library_id is not None:
        facet_where.append("a.library_id = ?")
        facet_params.append(int(library_id))
    facet_sql = " AND ".join(facet_where)

    cam_rows = conn.execute(
        f"""
        SELECT
            COALESCE(NULLIF(TRIM(m.camera_model), ''), 'Unknown Camera') AS camera_model,
            COUNT(*) AS cnt
        FROM assets a
        LEFT JOIN rtree_asset_gps r ON r.asset_id = a.id
        LEFT JOIN asset_metadata m ON m.asset_id = a.id
        {ig_join}
        WHERE {facet_sql}
        GROUP BY camera_model
        ORDER BY cnt DESC
        LIMIT 20
        """,
        facet_params,
    ).fetchall()

    year_rows = conn.execute(
        f"""
        SELECT a.captured_year AS yr, COUNT(*) AS cnt
        FROM assets a
        LEFT JOIN rtree_asset_gps r ON r.asset_id = a.id
        LEFT JOIN asset_metadata m ON m.asset_id = a.id
        {ig_join}
        WHERE {facet_sql} AND a.captured_year IS NOT NULL
        GROUP BY a.captured_year
        ORDER BY a.captured_year DESC
        LIMIT 30
        """,
        facet_params,
    ).fetchall()

    # Group by (day, library_id, dir_path, camera_model)
    safe_limit = max(1, min(60, int(limit)))
    safe_offset = max(0, int(offset))

    group_rows = conn.execute(
        f"""
        SELECT
            COALESCE(
                CASE
                    WHEN a.captured_year IS NOT NULL AND a.captured_month IS NOT NULL AND a.captured_day IS NOT NULL
                    THEN printf('%04d-%02d-%02d', a.captured_year, a.captured_month, a.captured_day)
                    ELSE NULL
                END,
                substr(a.captured_at_utc, 1, 10)
            ) AS capture_day,
            a.library_id,
            COALESCE(a.dir_path, '') AS dir_path,
            COALESCE(NULLIF(TRIM(m.camera_model), ''), 'Unknown Camera') AS camera_model,
            COUNT(*) AS photo_count,
            MIN(a.captured_at_utc) AS first_at,
            MAX(a.captured_at_utc) AS last_at
        FROM assets a
        LEFT JOIN rtree_asset_gps r ON r.asset_id = a.id
        LEFT JOIN asset_metadata m ON m.asset_id = a.id
        {ig_join}
        WHERE {where_sql}
        GROUP BY capture_day, a.library_id, dir_path, camera_model
        ORDER BY last_at DESC
        LIMIT ? OFFSET ?
        """,
        [*params, safe_limit + 1, safe_offset],
    ).fetchall()

    has_more = len(group_rows) > safe_limit
    page_groups = group_rows[:safe_limit]

    groups_out: list[dict[str, Any]] = []
    visual_fallbacks_used = 0
    for gr in page_groups:
        day = str(gr["capture_day"])
        lib_id = int(gr["library_id"])
        dir_p = str(gr["dir_path"])
        cam = str(gr["camera_model"])
        count = int(gr["photo_count"])

        # Index-backed captured_at_utc range scan (avoids full-table scan per group!)
        day_start = f"{day}T00:00:00"
        day_end = f"{day}T23:59:59.999999Z"
        member_rows = conn.execute(
            f"""
            SELECT a.id, a.filename, a.rel_path, a.captured_at_utc, a.media_type, a.ext
            FROM assets a
            LEFT JOIN rtree_asset_gps r ON r.asset_id = a.id
            LEFT JOIN asset_metadata m ON m.asset_id = a.id
            {ig_join}
            WHERE a.status = 'active'
              AND a.primary_asset_id IS NULL
              AND r.asset_id IS NULL
              AND (m.gps_lat IS NULL OR m.gps_lon IS NULL)
              AND {ig_filter}
              AND a.captured_at_utc >= ?
              AND a.captured_at_utc <= ?
              AND a.library_id = ?
              AND COALESCE(a.dir_path, '') = ?
              AND COALESCE(NULLIF(TRIM(m.camera_model), ''), 'Unknown Camera') = ?
            ORDER BY a.captured_at_utc ASC
            LIMIT 500
            """,
            (day_start, day_end, lib_id, dir_p, cam),
        ).fetchall()

        member_ids = [int(mr["id"]) for mr in member_rows]
        has_raw = any(f".{str(mr['ext'] or '').lstrip('.').lower()}" in RAW_EXTENSIONS for mr in member_rows)
        previews = [
            {
                "id": int(mr["id"]),
                "filename": str(mr["filename"]),
                "captured_at": str(mr["captured_at_utc"]),
                "micro_url": f"/media/proxy/{int(mr['id'])}/micro_320",
                "grid_url": f"/media/proxy/{int(mr['id'])}/grid_640",
            }
            for mr in member_rows[:6]
        ]

        # Run fast SQL signals first (temporal_sync + folder_sibling + clue_match); only invoke
        # heavier 512-d visual similarity when fast signals don't already hit >= 0.75 (up to 4/page)
        rep_id = member_ids[len(member_ids) // 2] if member_ids else None
        top_rec = None
        recommendations: list[dict[str, Any]] = []
        if rep_id is not None:
            rec_res = recommend_gps_for_assets(
                conn,
                asset_ids=[rep_id],
                geonames_db_path=geonames_db_path,
                window_hours=window_hours,
                clock_offset_minutes=clock_offset_minutes,
                include_visual=False,
            )
            recommendations = rec_res["recommendations"]
            top_rec = recommendations[0] if recommendations else None
            if (top_rec is None or top_rec["confidence"] < 0.75) and visual_fallbacks_used < 4:
                visual_fallbacks_used += 1
                rec_res_vis = recommend_gps_for_assets(
                    conn,
                    asset_ids=[rep_id],
                    geonames_db_path=geonames_db_path,
                    window_hours=window_hours,
                    clock_offset_minutes=clock_offset_minutes,
                    include_visual=True,
                )
                recommendations = rec_res_vis["recommendations"]
                top_rec = recommendations[0] if recommendations else None

        group_key = f"{day}|{lib_id}|{dir_p}|{cam}"
        groups_out.append(
            {
                "group_key": group_key,
                "capture_day": day,
                "library_id": lib_id,
                "dir_path": dir_p,
                "folder_name": dir_p.rsplit("/", 1)[-1] if dir_p else "(Library Root)",
                "camera_model": cam,
                "photo_count": count,
                "has_raw_files": has_raw,
                "first_captured_at": str(gr["first_at"]),
                "last_captured_at": str(gr["last_at"]),
                "asset_ids": member_ids,
                "previews": previews,
                "top_recommendation": top_rec,
                "recommendations": recommendations,
            }
        )

    return {
        "total_untagged_assets": total_untagged,
        "ignored_count": ignored_count,
        "groups": groups_out,
        "has_more": has_more,
        "next_offset": safe_offset + len(groups_out) if has_more else None,
        "cameras": [
            {"camera": str(r["camera_model"]), "count": int(r["cnt"])} for r in cam_rows
        ],
        "years": [{"year": int(r["yr"]), "count": int(r["cnt"])} for r in year_rows],
    }


# ---------------------------------------------------------------------------
# 5. Opt-In Cloud AI Geolocation (Gemini or OpenAI-Compatible / QwenCloud)
# ---------------------------------------------------------------------------

_CLOUD_GEO_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["found", "place_name", "city", "region", "country", "lat", "lon", "confidence", "reasoning", "clues"],
    "properties": {
        "found": {"type": "boolean"},
        "place_name": {"type": ["string", "null"]},
        "city": {"type": ["string", "null"]},
        "region": {"type": ["string", "null"]},
        "country": {"type": ["string", "null"]},
        "lat": {"type": ["number", "null"]},
        "lon": {"type": ["number", "null"]},
        "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "reasoning": {"type": "string"},
        "clues": {"type": "array", "items": {"type": "string"}},
    },
}


def _resolve_cloud_geo_config(db: Database) -> tuple[str, str, str | None]:
    """Return (provider, model_id, base_url) using the user's configured reasoning/tagging cloud AI."""
    with db.read_conn() as conn:
        provider = edits_q.get_task_cloud_provider(conn, "cloud_geo_locate")
        if provider == "openai_compat":
            model_id = (
                settings_q.get_setting(conn, "openai_compat_reasoning_model", "")
                or settings_q.get_setting(conn, "openai_compat_model", edits_q.DEFAULT_OPENAI_COMPAT_MODEL)
                or edits_q.DEFAULT_OPENAI_COMPAT_MODEL
            ).strip()
            base_url = (
                settings_q.get_setting(conn, "openai_compat_base_url", edits_q.DEFAULT_OPENAI_COMPAT_BASE_URL)
                or edits_q.DEFAULT_OPENAI_COMPAT_BASE_URL
            ).strip()
            return provider, model_id, base_url
        if provider == "anthropic":
            model_id = edits_q.resolve_anthropic_reasoning_model(conn)
            return provider, model_id, None
        model_id = (
            settings_q.get_setting(conn, "gemini_reasoning_model", "")
            or settings_q.get_setting(conn, "gemini_tag_model", edits_q.DEFAULT_CLOUD_TAG_MODEL)
            or edits_q.DEFAULT_CLOUD_TAG_MODEL
        ).strip()
        return "gemini", model_id, None


def estimate_cloud_geo_recommendation(
    db: Database,
    *,
    asset_ids: list[int],
) -> dict[str, Any]:
    """Return upfront cost & privacy disclosure for Cloud AI Geolocation."""
    unique_ids = list(dict.fromkeys(int(aid) for aid in asset_ids))[:3]
    provider, model_id, _ = _resolve_cloud_geo_config(db)
    # 1-3 compact 1024px stripped previews (~1,200 input tokens each + 300 output tokens)
    num_images = max(1, len(unique_ids))
    est_input_tokens = 400 + num_images * 1200
    est_output_tokens = 300
    with db.read_conn() as conn:
        est_cost = edits_q.compute_cloud_text_cost_usd(
            conn,
            edits_q.normalize_cloud_provider(provider),
            model_id,
            est_input_tokens,
            est_output_tokens,
        )
        offline_mode = (settings_q.get_setting(conn, "offline_mode", "false") or "false").lower() == "true"
        provider_label = edits_q.get_cloud_provider_label(
            conn, edits_q.normalize_cloud_provider(provider)
        )

    return {
        "provider": provider,
        "model_id": model_id,
        "sample_asset_ids": unique_ids,
        "image_count": num_images,
        "max_long_edge_px": 1024,
        "estimated_cost_usd": round(est_cost, 5),
        "offline_mode": offline_mode,
        "privacy_note": (
            f"Sends {num_images} resized preview {'image' if num_images == 1 else 'images'} "
            "(max 1024px, ALL EXIF/GPS metadata stripped) plus capture date and folder name to "
            f"{provider_label}."
        ),
    }


def run_cloud_geo_recommendation(
    db: Database,
    config: BootstrapConfig,
    *,
    asset_ids: list[int],
    geonames_db_path: Path | None = None,
    use_keyring: bool = True,
    transport: Any | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Invoke opt-in Cloud AI to geolocate up to 3 representative photos and verify coordinates."""
    with db.read_conn() as conn:
        offline_mode = (settings_q.get_setting(conn, "offline_mode", "false") or "false").lower() == "true"
    if offline_mode:
        raise RuntimeError("Offline Mode is enabled — disable Offline Mode to use Cloud AI geolocation.")

    unique_ids = list(dict.fromkeys(int(aid) for aid in asset_ids))[:3]
    if not unique_ids:
        raise ValueError("At least one asset_id is required")

    provider, model_id, base_url = _resolve_cloud_geo_config(db)

    # Enforce cloud_monthly_budget_usd & create a valid ai_approvals record for ai_usage_ledger
    num_images = len(unique_ids)
    est_in_tokens = 400 + num_images * 1200
    est_out_tokens = 300
    norm_provider = edits_q.normalize_cloud_provider(provider)
    with db.read_conn() as rconn:
        pre_est_cost = edits_q.compute_cloud_text_cost_usd(
            rconn, norm_provider, model_id, est_in_tokens, est_out_tokens
        )
    pre_est_cost = round(max(0.0, pre_est_cost), 6)

    scope_type = "asset" if num_images == 1 else "batch"
    asset_ids_json = json.dumps(unique_ids, separators=(",", ":"))
    budget_error_msg: str | None = None
    with db.write_tx() as wconn:
        spend = edits_q.get_cloud_spend_summary(wconn, limit=1)
        monthly_budget = float(spend.monthly_budget_usd)
        monthly_spent = float(spend.monthly_spent_usd)
        over_budget = monthly_budget <= 0.0 or (monthly_spent + pre_est_cost) > monthly_budget

        ap_status = "rejected" if over_budget else "approved"
        ap_row = wconn.execute(
            """
            INSERT INTO ai_approvals (
                scope_type, operation_type, provider, model_id,
                proxy_tier, max_proxy_long_edge, asset_count, asset_ids_json,
                estimated_input_tokens, estimated_output_tokens,
                estimated_cost_usd, max_budget_usd, status, approved_at
            )
            VALUES (
                ?, 'cloud_vlm_tag', ?, ?,
                'grid_640', 1024, ?, ?,
                ?, ?, ?, ?, ?,
                CASE WHEN ? = 'approved' THEN strftime('%Y-%m-%dT%H:%M:%fZ', 'now') ELSE NULL END
            )
            RETURNING id
            """,
            (
                scope_type,
                provider,
                model_id,
                num_images,
                asset_ids_json,
                est_in_tokens,
                est_out_tokens,
                pre_est_cost,
                round(max(pre_est_cost, monthly_budget), 6),
                ap_status,
                ap_status,
            ),
        ).fetchone()
        approval_id = int(ap_row["id"])

        if over_budget:
            budget_error_msg = (
                f"Monthly Cloud AI budget exceeded (${monthly_spent:.4f} spent of "
                f"${monthly_budget:.2f} USD limit; estimated +${pre_est_cost:.5f})."
            )
            edits_q.record_ai_usage(
                wconn,
                approval_id=approval_id,
                asset_id=unique_ids[0],
                provider=provider,
                model_id=model_id,
                operation_type="cloud_geo_locate",
                status="blocked_budget",
                estimated_cost_usd=pre_est_cost,
                error_message=budget_error_msg,
            )

    if budget_error_msg is not None:
        raise RuntimeError(budget_error_msg)

    active_transport = transport
    if active_transport is None:
        secret_name = edits_q.secret_name_for_provider(norm_provider)
        api_key = get_secret(secret_name, data_dir=config.data_dir, use_keyring=use_keyring)
        if not api_key:
            label = edits_q.provider_display_name(norm_provider)
            raise RuntimeError(f"{label} API key is not configured in Settings.")
        active_transport = build_cloud_transport(provider, api_key, base_url=base_url)

    # Gather non-sensitive context hints (date, folder name, existing VLM/OCR text, local candidates)
    ph = ",".join("?" for _ in unique_ids)
    with db.read_conn() as rconn:
        meta_rows = rconn.execute(
            f"""
            SELECT a.id, a.dir_path, a.captured_at_utc,
                   v.scene_summary, o.full_text AS ocr_text
            FROM assets a
            LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
            LEFT JOIN asset_ocr o ON o.asset_id = a.id
            WHERE a.id IN ({ph})
            """,
            unique_ids,
        ).fetchall()
        local_hints = recommend_gps_for_assets(
            rconn,
            asset_ids=unique_ids,
            geonames_db_path=geonames_db_path,
            include_visual=True,
        )["recommendations"]

    images: list[tuple[bytes, str]] = []
    for aid in unique_ids:
        jpeg_bytes, _, _, mime = load_stripped_proxy_bytes(
            db,
            config,
            aid,
            proxy_tier="grid_640",
            max_long_edge=1024,
        )
        images.append((jpeg_bytes, mime))

    context_lines: list[str] = []
    for r in meta_rows:
        folder = str(r["dir_path"] or "").strip()
        captured = str(r["captured_at_utc"] or "")[:19]
        ocr = str(r["ocr_text"] or "").strip()[:200]
        summary = str(r["scene_summary"] or "").strip()[:200]
        line = f"- Photo captured {captured}"
        if folder:
            line += f", folder='{folder}'"
        if ocr:
            line += f", visible text='{ocr}'"
        if summary:
            line += f", notes='{summary}'"
        context_lines.append(line)

    if local_hints:
        hint_strs = [
            f"{h['display_path']} ({h['lat']:.4f}, {h['lon']:.4f}, reason: {h['reason']})"
            for h in local_hints[:2]
        ]
        context_lines.append("Local catalog candidate hints (confirm or reject visually): " + "; ".join(hint_strs))

    prompt = (
        "You are an expert photo geolocation assistant. Examine the attached photo(s) and context clues "
        "(signs, architecture, landmarks, landscapes, flora, license plates, folder name, and any local hints). "
        "Determine the most accurate geographic location where the photo(s) were taken.\n"
        "Rules:\n"
        "- Only set found=true if you can determine at least the city/area or specific landmark with reasonable confidence (>= 0.45).\n"
        "- If a specific landmark, park, stadium, restaurant, or address is visible, provide its exact place_name and WGS-84 lat/lon.\n"
        "- Be honest with confidence (0.9+ only for unmistakable landmarks/signs, 0.6-0.85 for strong city/venue match, <0.5 if guessing).\n"
        "- Return ONLY valid JSON matching the schema.\n\n"
        "Context:\n"
        + "\n".join(context_lines)
    )

    t0 = time.monotonic()
    try:
        resp = active_transport.generate_json(
            model_id=model_id,
            prompt=prompt,
            images=images,
            response_schema=_CLOUD_GEO_SCHEMA,
        )
    except Exception as exc:
        latency_ms = int((time.monotonic() - t0) * 1000)
        with db.write_tx() as wconn:
            edits_q.mark_approval_consumed(wconn, approval_id)
            edits_q.record_ai_usage(
                wconn,
                approval_id=approval_id,
                asset_id=unique_ids[0],
                provider=provider,
                model_id=model_id,
                operation_type="cloud_geo_locate",
                status="failed",
                estimated_cost_usd=0.0,
                latency_ms=latency_ms,
                error_message=str(exc)[:500],
            )
        raise
    latency_ms = int((time.monotonic() - t0) * 1000)
    parsed = resp.data if isinstance(resp.data, dict) else {}

    found = bool(parsed.get("found"))
    place_name = str(parsed.get("place_name") or "").strip() or None
    city = str(parsed.get("city") or "").strip() or None
    region = str(parsed.get("region") or "").strip() or None
    country = str(parsed.get("country") or "").strip() or None
    reasoning = str(parsed.get("reasoning") or "").strip()
    clues = [str(c).strip() for c in (parsed.get("clues") or []) if str(c).strip()]
    confidence = max(0.0, min(1.0, float(parsed.get("confidence") or 0.0)))

    lat_raw = parsed.get("lat")
    lon_raw = parsed.get("lon")
    lat: float | None = float(lat_raw) if isinstance(lat_raw, (int, float)) else None
    lon: float | None = float(lon_raw) if isinstance(lon_raw, (int, float)) else None
    if lat is not None and not (-90.0 <= lat <= 90.0):
        lat = None
    if lon is not None and not (-180.0 <= lon <= 180.0):
        lon = None

    # If AI named a specific place/city without coords, resolve via search_locations!
    search_query = _clean_place_label([place_name, city, region, country])
    if found and (lat is None or lon is None) and search_query:
        hits, _ = search_locations(
            search_query,
            geonames_db_path=geonames_db_path,
            limit=1,
            allow_online=True,
            http_client=http_client,
        )
        if hits:
            lat = float(hits[0]["lat"])
            lon = float(hits[0]["lon"])

    display_path = _build_display_path(country, region, city, place_name) or search_query
    if lat is not None and lon is not None and not display_path:
        rev = reverse_geocode_coords(lat, lon, geonames_db_path=geonames_db_path, allow_online=False)
        display_path = rev["display_path"]

    est_cost = (
        (resp.input_tokens * (0.00000015 if provider == "openai_compat" else 0.00000030))
        + (resp.output_tokens * (0.00000060 if provider == "openai_compat" else 0.00000250))
    )

    with db.write_tx() as wconn:
        edits_q.mark_approval_consumed(wconn, approval_id)
        edits_q.record_ai_usage(
            wconn,
            approval_id=approval_id,
            asset_id=unique_ids[0],
            provider=provider,
            model_id=model_id,
            operation_type="cloud_geo_locate",
            status="succeeded",
            input_tokens=int(resp.input_tokens or 0),
            output_tokens=int(resp.output_tokens or 0),
            estimated_cost_usd=round(est_cost, 6),
            latency_ms=latency_ms,
        )

    recommendation: dict[str, Any] | None = None
    if found and lat is not None and lon is not None:
        recommendation = {
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "place_name": place_name or city or display_path,
            "display_path": display_path or f"{lat:.4f}, {lon:.4f}",
            "confidence": round(confidence, 3),
            "signals": ["cloud_ai"],
            "reason": reasoning or f"Identified by {model_id}",
            "clues": clues,
            "evidence": [],
        }

    return {
        "found": bool(recommendation is not None),
        "provider": provider,
        "model_id": model_id,
        "estimated_cost_usd": round(est_cost, 6),
        "latency_ms": latency_ms,
        "reasoning": reasoning,
        "clues": clues,
        "recommendation": recommendation,
    }


# ---------------------------------------------------------------------------
# 6. Edit Capture Date (EXIF DateTimeOriginal + Catalog Sync + Sibling Suggestions)
# ---------------------------------------------------------------------------


def write_capture_date_exif(
    source_path: Path,
    *,
    captured_dt: datetime,
    raw_mode: RawExifMode = "sidecar_xmp",
    sync_file_mtime: bool = True,
) -> dict[str, Any]:
    """Write EXIF DateTimeOriginal/CreateDate/ModifyDate via ExifTool and optionally sync file mtime."""
    exiftool_bin = _find_exiftool_bin()
    if not exiftool_bin:
        raise RuntimeError("exiftool is not installed on this system")
    if not source_path.is_file():
        raise FileNotFoundError(f"Source file not found: {source_path}")

    ext = source_path.suffix.lower()
    is_raw = ext in RAW_EXTENSIONS
    is_video = ext in VIDEO_EXTENSIONS
    use_sidecar = is_raw and raw_mode == "sidecar_xmp"

    dt_utc = captured_dt.astimezone(UTC)
    exif_dt_str = dt_utc.strftime("%Y:%m:%d %H:%M:%S")
    iso_dt_str = dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    tag_args = [
        f"-DateTimeOriginal={exif_dt_str}",
        f"-CreateDate={exif_dt_str}",
        f"-ModifyDate={exif_dt_str}",
    ]
    if is_video:
        tag_args.extend(
            [
                f"-QuickTime:CreateDate={exif_dt_str}",
                f"-QuickTime:ModifyDate={exif_dt_str}",
                f"-QuickTime:MediaCreateDate={exif_dt_str}",
                f"-Keys:CreationDate={iso_dt_str}",
            ]
        )

    preserve_flag = [] if sync_file_mtime else ["-P"]

    if use_sidecar:
        sidecar_path = source_path.with_suffix(".xmp")
        if sidecar_path.exists():
            cmd = [exiftool_bin, "-overwrite_original_in_place", *preserve_flag, *tag_args, str(sidecar_path)]
        else:
            cmd = [exiftool_bin, *preserve_flag, *tag_args, "-o", str(sidecar_path), str(source_path)]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"ExifTool sidecar date write failed for {source_path.name}: {err}")
        if sync_file_mtime:
            ts = dt_utc.timestamp()
            with contextlib.suppress(OSError):
                os.utime(source_path, (ts, ts))
        st = source_path.stat()
        return {
            "target_path": str(sidecar_path),
            "wrote_sidecar": True,
            "modified_in_place": sync_file_mtime,
            "file_size": int(st.st_size),
            "mtime_ns": int(st.st_mtime_ns),
            "sha256": None,
        }

    cmd = [exiftool_bin, "-overwrite_original_in_place", *preserve_flag, *tag_args, str(source_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"ExifTool date write failed for {source_path.name}: {err}")

    if sync_file_mtime:
        ts = dt_utc.timestamp()
        with contextlib.suppress(OSError):
            os.utime(source_path, (ts, ts))

    st = source_path.stat()
    return {
        "target_path": str(source_path),
        "wrote_sidecar": False,
        "modified_in_place": True,
        "file_size": int(st.st_size),
        "mtime_ns": int(st.st_mtime_ns),
        "sha256": _sha256_file(source_path),
    }
def suggest_capture_date_for_assets(
    conn: sqlite3.Connection,
    *,
    asset_ids: list[int],
) -> dict[str, Any]:
    """Suggest a capture date from sibling photos in the same folder or matching folder year."""
    unique_ids = list(dict.fromkeys(int(a) for a in asset_ids))[:50]
    if not unique_ids:
        return {"suggestions": [], "folder_year": None}

    ph = ",".join("?" for _ in unique_ids)
    rows = conn.execute(
        f"SELECT id, library_id, dir_path, captured_at_utc FROM assets WHERE id IN ({ph}) AND status = 'active'",
        unique_ids,
    ).fetchall()
    if not rows:
        return {"suggestions": [], "folder_year": None}

    first = rows[0]
    lib_id = int(first["library_id"])
    dir_path = str(first["dir_path"] or "")
    folder_year = _extract_folder_year(dir_path)
    suggestions: list[dict[str, Any]] = []

    if dir_path:
        # Look for sibling photos in the exact same folder (excluding selected IDs)
        sib_rows = conn.execute(
            f"""
            SELECT COALESCE(
                       CASE
                           WHEN captured_year IS NOT NULL AND captured_month IS NOT NULL AND captured_day IS NOT NULL
                           THEN printf('%04d-%02d-%02d', captured_year, captured_month, captured_day)
                           ELSE NULL
                       END,
                       substr(captured_at_utc, 1, 10)
                   ) AS day,
                   MIN(captured_at_utc) AS sample_iso,
                   COUNT(*) AS cnt
            FROM assets
            WHERE library_id = ?
              AND dir_path = ?
              AND status = 'active'
              AND primary_asset_id IS NULL
              AND id NOT IN ({ph})
            GROUP BY day
            ORDER BY
                CASE WHEN ? IS NOT NULL AND COALESCE(captured_year, CAST(substr(captured_at_utc, 1, 4) AS INTEGER)) = ? THEN 0 ELSE 1 END ASC,
                cnt DESC
            LIMIT 3
            """,
            [lib_id, dir_path, *unique_ids, folder_year, folder_year],
        ).fetchall()
        leaf = dir_path.rsplit("/", 1)[-1]
        for sr in sib_rows:
            cnt = int(sr["cnt"])
            day = str(sr["day"])
            sample_iso = str(sr["sample_iso"])
            suggestions.append(
                {
                    "captured_at": sample_iso,
                    "label": f"{day} ({cnt} sibling {'photo' if cnt == 1 else 'photos'} in '{leaf}')",
                    "source": "folder_siblings",
                    "count": cnt,
                }
            )

    if folder_year is not None and not any(s["captured_at"].startswith(f"{folder_year}-") for s in suggestions):
        suggestions.append(
            {
                "captured_at": f"{folder_year}-06-15T12:00:00Z",
                "label": f"Folder year {folder_year} ({dir_path.rsplit('/', 1)[-1]})",
                "source": "folder_year",
                "count": 0,
            }
        )

    return {"suggestions": suggestions, "folder_year": folder_year}


def _shift_datetime_utc(dt: datetime, amount: int, unit: str) -> datetime:
    """Shift a UTC datetime by years, months, days, hours, or minutes with Feb 29 safe clamping."""
    import calendar

    base = dt.astimezone(UTC)
    if unit == "minutes":
        return base + timedelta(minutes=int(amount))
    if unit == "hours":
        return base + timedelta(hours=int(amount))
    if unit == "days":
        return base + timedelta(days=int(amount))
    if unit == "months":
        total_months = (base.year * 12 + (base.month - 1)) + int(amount)
        new_year, zero_month = divmod(total_months, 12)
        new_month = zero_month + 1
        if not (1 <= new_year <= 9999):
            raise ValueError(f"Shifted year {new_year} out of valid range")
        max_day = calendar.monthrange(new_year, new_month)[1]
        return base.replace(year=new_year, month=new_month, day=min(base.day, max_day))
    if unit == "years":
        new_year = base.year + int(amount)
        if not (1 <= new_year <= 9999):
            raise ValueError(f"Shifted year {new_year} out of valid range")
        max_day = calendar.monthrange(new_year, base.month)[1]
        return base.replace(year=new_year, day=min(base.day, max_day))
    raise ValueError(f"Unsupported date shift unit: {unit!r}")


def apply_capture_date_to_assets(
    db: Database,
    *,
    asset_ids: list[int],
    captured_at: str | None = None,
    mode: Literal["set", "shift"] = "set",
    shift_amount: int = 0,
    shift_unit: Literal["years", "months", "days", "hours", "minutes"] = "hours",
    preserve_time: bool = False,
    precision: Literal["year", "month", "day", "time"] = "time",
    write_exif: bool = True,
    raw_mode: RawExifMode = "sidecar_xmp",
    sync_file_mtime: bool = True,
    background: bool = False,
    background_queue: BackgroundExifQueue | None = None,
    exif_date_writer_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Update or relative-shift capture dates on one or more assets (catalog + EXIF/XMP)."""
    parsed_set_dt: datetime | None = None
    if mode == "set":
        if not captured_at:
            raise ValueError("captured_at is required when mode='set'")
        parsed_set_dt = _parse_iso_utc(captured_at)
        if parsed_set_dt is None:
            raise ValueError(f"Invalid ISO-8601 capture date: {captured_at!r}")
    elif mode == "shift":
        if int(shift_amount) == 0:
            raise ValueError("shift_amount must be non-zero when mode='shift'")
        if not (-9999 <= int(shift_amount) <= 9999):
            raise ValueError("shift_amount must be between -9999 and 9999")
    else:
        raise ValueError(f"Invalid capture date update mode: {mode!r}")

    fallback_iso = (
        parsed_set_dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        if parsed_set_dt is not None
        else ""
    )

    unique_ids = list(dict.fromkeys(int(a) for a in asset_ids))
    if not unique_ids:
        return {
            "updated_count": 0,
            "exif_written_count": 0,
            "exif_queued_count": 0,
            "failed_count": 0,
            "captured_at": fallback_iso,
            "results": [],
        }

    ph = ",".join("?" for _ in unique_ids)
    with db.read_conn() as rconn:
        rows = rconn.execute(
            f"""
            SELECT a.id, a.rel_path, a.captured_at_utc, a.date_precision, l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id IN ({ph}) AND a.status != 'ignored'
            """,
            unique_ids,
        ).fetchall()
    row_by_id = {int(r["id"]): dict(r) for r in rows}

    updated_count = 0
    exif_written_count = 0
    exif_queued_count = 0
    failed_count = 0
    results: list[dict[str, Any]] = []
    # (asset_id, target_dt, target_precision, write_info)
    db_updates: list[tuple[int, datetime, str, dict[str, Any] | None]] = []
    valid_targets: list[tuple[int, Path, datetime, str]] = []

    for aid in unique_ids:
        row = row_by_id.get(aid)
        if row is None:
            failed_count += 1
            results.append({"asset_id": aid, "status": "failed", "exif_written": False, "error": "Asset not found"})
            continue

        lib_root = Path(str(row["root_path"])).resolve()
        source_path = (lib_root / str(row["rel_path"])).resolve()
        if not source_path.is_relative_to(lib_root):
            failed_count += 1
            results.append({"asset_id": aid, "status": "failed", "exif_written": False, "error": "Path escapes library root"})
            continue

        existing_dt = _parse_iso_utc(str(row["captured_at_utc"] or ""))
        existing_prec = str(row.get("date_precision") or "time")

        if mode == "shift":
            if existing_dt is None:
                failed_count += 1
                results.append({"asset_id": aid, "status": "failed", "exif_written": False, "error": "Asset has no valid capture date to shift"})
                continue
            try:
                target_dt = _shift_datetime_utc(existing_dt, int(shift_amount), shift_unit)
            except ValueError as exc:
                failed_count += 1
                results.append({"asset_id": aid, "status": "failed", "exif_written": False, "error": str(exc)})
                continue
            target_prec = existing_prec
        else:
            assert parsed_set_dt is not None
            base_set = parsed_set_dt.astimezone(UTC)
            if preserve_time and existing_dt is not None:
                ex = existing_dt.astimezone(UTC)
                target_dt = base_set.replace(hour=ex.hour, minute=ex.minute, second=ex.second)
                target_prec = "time" if existing_prec == "time" else precision
            else:
                target_dt = base_set
                target_prec = precision

        valid_targets.append((aid, source_path, target_dt, target_prec))

    per_asset_dates = mode == "shift" or (preserve_time and len({t[2] for t in valid_targets}) > 1)
    first_iso = (
        valid_targets[0][2].astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        if valid_targets
        else fallback_iso
    )

    use_bg = bool(write_exif and background and background_queue is not None and exif_date_writer_fn is None)
    if use_bg:
        if not _find_exiftool_bin():
            for aid, _, _, _ in valid_targets:
                failed_count += 1
                results.append({"asset_id": aid, "status": "failed", "exif_written": False, "error": "exiftool is not installed on this system"})
        else:
            for aid, _, target_dt, target_prec in valid_targets:
                db_updates.append((aid, target_dt, target_prec, None))
                updated_count += 1
                exif_queued_count += 1
                results.append({"asset_id": aid, "status": "updated", "exif_written": False, "error": None})
    elif write_exif and exif_date_writer_fn is None and not per_asset_dates and parsed_set_dt is not None:
        succ, errs = write_capture_date_exif_batch(
            [(aid, p) for aid, p, _, _ in valid_targets],
            captured_dt=parsed_set_dt,
            raw_mode=raw_mode,
            sync_file_mtime=sync_file_mtime,
        )
        prec_by_id = {aid: (dt, pr) for aid, _, dt, pr in valid_targets}
        for aid, err_msg in errs:
            failed_count += 1
            results.append({"asset_id": aid, "status": "failed", "exif_written": False, "error": err_msg})
        for aid, write_info in succ:
            dt, pr = prec_by_id[aid]
            db_updates.append((aid, dt, pr, write_info))
            updated_count += 1
            exif_written_count += 1
            results.append({"asset_id": aid, "status": "updated", "exif_written": True, "error": None})
    else:
        for aid, source_path, target_dt, target_prec in valid_targets:
            write_info: dict[str, Any] | None = None
            if write_exif:
                try:
                    writer = exif_date_writer_fn or write_capture_date_exif
                    write_info = writer(
                        source_path,
                        captured_dt=target_dt,
                        raw_mode=raw_mode,
                        sync_file_mtime=sync_file_mtime,
                    )
                except Exception as exc:
                    failed_count += 1
                    results.append({"asset_id": aid, "status": "failed", "exif_written": False, "error": str(exc)})
                    continue
            elif sync_file_mtime and source_path.is_file():
                ts = target_dt.astimezone(UTC).timestamp()
                with contextlib.suppress(OSError):
                    os.utime(source_path, (ts, ts))
                st = source_path.stat()
                write_info = {
                    "modified_in_place": True,
                    "file_size": int(st.st_size),
                    "mtime_ns": int(st.st_mtime_ns),
                    "sha256": None,
                }
            db_updates.append((aid, target_dt, target_prec, write_info))
            updated_count += 1
            if write_exif and write_info is not None:
                exif_written_count += 1
            results.append({"asset_id": aid, "status": "updated", "exif_written": bool(write_exif and write_info), "error": None})

    if db_updates:
        with db.write_tx() as wconn:
            for aid, target_dt, target_prec, write_info in db_updates:
                utc_dt = target_dt.astimezone(UTC)
                item_iso = utc_dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")
                if write_info and write_info.get("modified_in_place"):
                    if write_info.get("sha256"):
                        wconn.execute(
                            """
                            UPDATE assets
                            SET captured_at_utc = ?, captured_year = ?, captured_month = ?, captured_day = ?,
                                date_precision = ?, date_origin = 'manual', date_conflict_year = NULL,
                                file_size = ?, mtime_ns = ?, sha256 = ?,
                                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                            WHERE id = ?
                            """,
                            (
                                item_iso,
                                utc_dt.year,
                                utc_dt.month,
                                utc_dt.day,
                                target_prec,
                                int(write_info["file_size"]),
                                int(write_info["mtime_ns"]),
                                str(write_info["sha256"]),
                                aid,
                            ),
                        )
                    else:
                        wconn.execute(
                            """
                            UPDATE assets
                            SET captured_at_utc = ?, captured_year = ?, captured_month = ?, captured_day = ?,
                                date_precision = ?, date_origin = 'manual', date_conflict_year = NULL,
                                file_size = ?, mtime_ns = ?,
                                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                            WHERE id = ?
                            """,
                            (
                                item_iso,
                                utc_dt.year,
                                utc_dt.month,
                                utc_dt.day,
                                target_prec,
                                int(write_info["file_size"]),
                                int(write_info["mtime_ns"]),
                                aid,
                            ),
                        )
                else:
                    wconn.execute(
                        """
                        UPDATE assets
                        SET captured_at_utc = ?, captured_year = ?, captured_month = ?, captured_day = ?,
                            date_precision = ?, date_origin = 'manual', date_conflict_year = NULL,
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ?
                        """,
                        (item_iso, utc_dt.year, utc_dt.month, utc_dt.day, target_prec, aid),
                    )
                assets_q.sync_asset_search_doc(wconn, aid)

    if use_bg and background_queue is not None and exif_queued_count > 0:
        if per_asset_dates or parsed_set_dt is None:
            background_queue.enqueue(
                {
                    "db": db,
                    "kind": "date_per_asset",
                    "items": [(aid, p) for aid, p, _, _ in valid_targets],
                    "per_asset_items": [(aid, p, dt) for aid, p, dt, _ in valid_targets],
                    "raw_mode": raw_mode,
                    "sync_file_mtime": sync_file_mtime,
                    "label": f"Shifting date EXIF ({shift_amount:+d} {shift_unit})"
                    if mode == "shift"
                    else f"Writing date EXIF → {first_iso[:10]}",
                }
            )
        else:
            background_queue.enqueue(
                {
                    "db": db,
                    "kind": "date",
                    "items": [(aid, p) for aid, p, _, _ in valid_targets],
                    "captured_dt": parsed_set_dt,
                    "raw_mode": raw_mode,
                    "sync_file_mtime": sync_file_mtime,
                    "label": f"Writing date EXIF → {first_iso[:10]}",
                }
            )

    return {
        "updated_count": updated_count,
        "exif_written_count": exif_written_count,
        "exif_queued_count": exif_queued_count,
        "failed_count": failed_count,
        "captured_at": first_iso,
        "results": results,
    }


# ---------------------------------------------------------------------------
# 7. Saved Named Places (Home, Work, Family, etc.) & Bulk Retroactive Relabeling
# ---------------------------------------------------------------------------


def list_saved_places(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return user-defined named places (e.g., Home) sorted with Home first."""
    raw = settings_q.get_setting(conn, SAVED_PLACES_SETTING_KEY, "[]") or "[]"
    try:
        items = json.loads(raw)
        if not isinstance(items, list):
            return []
    except json.JSONDecodeError:
        return []
    cleaned = [item for item in items if isinstance(item, dict) and item.get("name")]
    cleaned.sort(key=lambda p: (0 if p.get("is_home") else 1, str(p.get("name", "")).lower()))
    return cleaned


def _save_saved_places(conn: sqlite3.Connection, places: list[dict[str, Any]]) -> None:
    conn.execute(
        """
        INSERT INTO app_settings (key, value_json, updated_at)
        VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        ON CONFLICT(key) DO UPDATE SET
            value_json = excluded.value_json,
            updated_at = excluded.updated_at
        """,
        (SAVED_PLACES_SETTING_KEY, json.dumps(places)),
    )


def match_saved_place(
    conn: sqlite3.Connection,
    lat: float,
    lon: float,
) -> dict[str, Any] | None:
    """Return the closest Saved Place whose radius_m covers (lat, lon), or None."""
    best: tuple[float, dict[str, Any]] | None = None
    for place in list_saved_places(conn):
        try:
            plat = float(place["lat"])
            plon = float(place["lon"])
            radius_m = max(25.0, float(place.get("radius_m", 250.0)))
        except (KeyError, TypeError, ValueError):
            continue
        dist_m = haversine_km(lat, lon, plat, plon) * 1000.0
        if dist_m <= radius_m and (best is None or dist_m < best[0]):
            best = (dist_m, place)
    return best[1] if best is not None else None


def upsert_saved_place(
    db: Database,
    *,
    place_id: str | None,
    name: str,
    lat: float,
    lon: float,
    radius_m: float = 250.0,
    address: str | None = None,
    is_home: bool = False,
    apply_to_existing: bool = True,
    geonames_db_path: Path | None = None,
) -> dict[str, Any]:
    """Create or update a Saved Place (e.g. Home) and optionally relabel matching existing photos."""
    cleaned_name = name.strip()
    if not cleaned_name:
        raise ValueError("Place name is required")
    safe_radius_m = max(25.0, min(10_000.0, float(radius_m)))
    pid = (place_id or "").strip() or (
        "home" if is_home else f"place-{int(time.time() * 1000)}"
    )

    rev = reverse_geocode_coords(lat, lon, geonames_db_path=geonames_db_path, allow_online=False)
    display_path = (
        _build_display_path(rev["country_name"], rev["admin1_name"], rev["city_name"], cleaned_name)
        or cleaned_name
    )

    entry = {
        "id": pid,
        "name": cleaned_name,
        "address": (address or "").strip() or None,
        "lat": round(float(lat), 6),
        "lon": round(float(lon), 6),
        "radius_m": round(safe_radius_m, 1),
        "is_home": bool(is_home),
        "display_path": display_path,
    }

    relabeled_count = 0
    with db.write_tx() as wconn:
        existing = list_saved_places(wconn)
        next_places: list[dict[str, Any]] = []
        for item in existing:
            if str(item.get("id")) == pid:
                continue
            if is_home and item.get("is_home"):
                item = {**item, "is_home": False}
            next_places.append(item)
        next_places.append(entry)
        next_places.sort(key=lambda p: (0 if p.get("is_home") else 1, str(p.get("name", "")).lower()))
        _save_saved_places(wconn, next_places)

        if apply_to_existing:
            cos_lat = max(0.1, math.cos(math.radians(lat)))
            dlat = (safe_radius_m / 1000.0) / 111.0
            dlon = dlat / cos_lat
            cand_rows = wconn.execute(
                """
                SELECT r.asset_id, r.min_lat AS lat, r.min_lon AS lon
                FROM rtree_asset_gps r
                JOIN assets a ON a.id = r.asset_id
                WHERE a.status = 'active'
                  AND r.min_lat BETWEEN ? AND ?
                  AND r.min_lon BETWEEN ? AND ?
                """,
                (lat - dlat, lat + dlat, lon - dlon, lon + dlon),
            ).fetchall()

            matched_ids: list[int] = []
            for cr in cand_rows:
                if haversine_km(lat, lon, float(cr["lat"]), float(cr["lon"])) * 1000.0 <= safe_radius_m:
                    matched_ids.append(int(cr["asset_id"]))

            for aid in matched_ids:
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
                        ?, ?, 0.0,
                        'user_override', 1.0, 1, strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    )
                    ON CONFLICT(asset_id) DO UPDATE SET
                        country_code = COALESCE(excluded.country_code, asset_locations.country_code),
                        country_name = COALESCE(excluded.country_name, asset_locations.country_name),
                        admin1_name = COALESCE(excluded.admin1_name, asset_locations.admin1_name),
                        admin2_name = COALESCE(excluded.admin2_name, asset_locations.admin2_name),
                        city_name = COALESCE(excluded.city_name, asset_locations.city_name),
                        neighborhood_or_landmark = excluded.neighborhood_or_landmark,
                        display_path = excluded.display_path,
                        updated_at = excluded.updated_at
                    """,
                    (
                        aid,
                        rev["geoname_id"],
                        rev["country_code"],
                        rev["country_name"],
                        rev["admin1_name"],
                        rev["admin2_name"],
                        rev["city_name"],
                        cleaned_name,
                        display_path,
                        float(lat),
                        float(lon),
                    ),
                )
                assets_q.sync_asset_search_doc(wconn, aid)
                relabeled_count += 1

    return {
        "place": entry,
        "places": next_places,
        "relabeled_count": relabeled_count,
    }


def delete_saved_place(db: Database, place_id: str) -> list[dict[str, Any]]:
    """Remove a Saved Place by ID."""
    with db.write_tx() as wconn:
        remaining = [p for p in list_saved_places(wconn) if str(p.get("id")) != place_id]
        _save_saved_places(wconn, remaining)
        return remaining
