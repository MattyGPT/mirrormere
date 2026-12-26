"""Offline GeoNames R-tree reverse geocoding handler with strict GPS/user precedence."""

from __future__ import annotations

import logging
from pathlib import Path

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database, open_read_connection
from mirrormere.db.geonames import reverse_geocode
from mirrormere.db.queries.assets import sync_asset_search_doc
from mirrormere.db.queries.jobs import enqueue_job

logger = logging.getLogger(__name__)


def resolve_asset_location(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    geonames_db_path: Path | None = None,
) -> bool:
    """Resolve an asset's EXIF GPS via offline GeoNames R-tree and update FTS5.

    Never overwrites rows with source='user_override' or is_user_locked=1.
    Returns True if an asset_locations row was written/updated, False otherwise.
    """
    with db.read_conn() as rconn:
        meta = rconn.execute(
            "SELECT gps_lat, gps_lon FROM asset_metadata WHERE asset_id = ?",
            (asset_id,),
        ).fetchone()
        if meta is None or meta["gps_lat"] is None or meta["gps_lon"] is None:
            return False

        lat = float(meta["gps_lat"])
        lon = float(meta["gps_lon"])

        existing = rconn.execute(
            "SELECT source, is_user_locked FROM asset_locations WHERE asset_id = ?",
            (asset_id,),
        ).fetchone()
        if existing is not None and (
            existing["source"] == "user_override" or int(existing["is_user_locked"]) == 1
        ):
            return False

    geo_path = geonames_db_path if geonames_db_path is not None else config.geonames_db_path
    if not geo_path.is_file():
        logger.debug("GeoNames database not installed at %s; skipping asset %d", geo_path, asset_id)
        return False

    geo_conn = open_read_connection(geo_path, load_vec=False)
    try:
        match = reverse_geocode(geo_conn, lat, lon)
    finally:
        geo_conn.close()

    if match is None:
        return False

    with db.write_tx() as wconn:
        # Re-check user_override inside write transaction to avoid race conditions
        locked = wconn.execute(
            "SELECT source, is_user_locked FROM asset_locations WHERE asset_id = ?",
            (asset_id,),
        ).fetchone()
        if locked is not None and (
            locked["source"] == "user_override" or int(locked["is_user_locked"]) == 1
        ):
            return False

        from mirrormere.db.geonames import _build_display_path
        from mirrormere.worker.handlers.geo_tagger import match_saved_place

        saved = match_saved_place(wconn, lat, lon)
        eff_landmark = str(saved["name"]) if saved else match.neighborhood_or_landmark
        eff_display = (
            _build_display_path(match.country_name, match.admin1_name, match.city_name, eff_landmark)
            if saved
            else match.display_path
        )

        wconn.execute(
            """
            INSERT INTO asset_locations (
                asset_id, geoname_id, country_code, country_name,
                admin1_name, admin2_name, city_name, neighborhood_or_landmark,
                display_path, resolved_lat, resolved_lon, distance_km,
                source, confidence, vlm_annotation_id, is_user_locked, updated_at
            )
            VALUES (
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                'exif_gps', 1.0, NULL, 0, strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            )
            ON CONFLICT(asset_id) DO UPDATE SET
                geoname_id               = excluded.geoname_id,
                country_code             = excluded.country_code,
                country_name             = excluded.country_name,
                admin1_name              = excluded.admin1_name,
                admin2_name              = excluded.admin2_name,
                city_name                = excluded.city_name,
                neighborhood_or_landmark = excluded.neighborhood_or_landmark,
                display_path             = excluded.display_path,
                resolved_lat             = excluded.resolved_lat,
                resolved_lon             = excluded.resolved_lon,
                distance_km              = excluded.distance_km,
                source                   = 'exif_gps',
                confidence               = 1.0,
                vlm_annotation_id        = NULL,
                updated_at               = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE asset_locations.source != 'user_override'
              AND asset_locations.is_user_locked = 0
            """,
            (
                asset_id,
                match.geoname_id,
                match.country_code,
                match.country_name,
                match.admin1_name,
                match.admin2_name,
                match.city_name,
                eff_landmark,
                eff_display,
                match.resolved_lat,
                match.resolved_lon,
                match.distance_km,
            ),
        )
        if sync_asset_search_doc(wconn, asset_id):
            enqueue_job(
                wconn,
                lane="ingest_fast",
                job_type="text_embed",
                dedupe_key=f"text_embed:{asset_id}",
                priority=80,
                asset_id=asset_id,
            )

    return True
