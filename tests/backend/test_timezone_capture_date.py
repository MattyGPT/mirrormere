"""Tests for camera-local capture date/timezone preservation across metadata, assets, inbox, and geo."""

from __future__ import annotations

from pathlib import Path

from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import inbox as inbox_q
from mirrormere.worker.handlers.geo_tagger import list_untagged_groups
from mirrormere.worker.handlers.metadata import parse_normalized_metadata


def test_normalize_metadata_derives_calendar_date_from_camera_local_time() -> None:
    """A photo taken Dec 31 2026 at 20:57 EST (-05:00) must keep captured_year=2026, month=12, day=31."""
    raw = {
        "ExifIFD:DateTimeOriginal": "2026:12:31 20:57:35",
        "ExifIFD:OffsetTimeOriginal": "-05:00",
        "ExifIFD:SubSecTimeOriginal": "130",
    }
    norm = parse_normalized_metadata(raw, filename="20261231_205735_Phone.jpg", mtime_ns=0)
    assert norm["captured_at_utc"] == "2027-01-01T01:57:35.130Z"
    assert norm["captured_tz_offset_min"] == -300
    assert norm["captured_year"] == 2026
    assert norm["captured_month"] == 12
    assert norm["captured_day"] == 31


def test_assets_inbox_and_geo_use_camera_local_date_not_utc_rollover(tmp_path: Path) -> None:
    """Dec 31 20:57 EST photos must format with -05:00 and group under 2026-12-31 in Inbox and Needs GPS."""
    db = Database(tmp_path / "catalog.db")
    try:
        db.migrate(backups_dir=tmp_path / "backups")
        with db.write_tx() as conn:
            lib_id = int(
                conn.execute(
                    """
                    INSERT INTO libraries (name, root_path, role, is_inbox)
                    VALUES ('Camera Uploads', ?, 'inbox', 1)
                    """,
                    (str(tmp_path / "inbox"),),
                ).lastrowid
            )
            asset_id = int(
                conn.execute(
                    """
                    INSERT INTO assets (
                        library_id, rel_path, dir_path, filename, stem, ext,
                        media_type, mime_type, file_size, mtime_ns,
                        captured_at_utc, captured_tz_offset_min,
                        captured_year, captured_month, captured_day,
                        has_gps
                    )
                    VALUES (
                        ?, '20261231_205735.jpg', '', '20261231_205735.jpg',
                        '20261231_205735', '.jpg', 'photo', 'image/jpeg', 2048, 1,
                        '2027-01-01T01:57:35.130Z', -300,
                        2026, 12, 31, 0
                    )
                    """,
                    (lib_id,),
                ).lastrowid
            )

        with db.read_conn() as conn:
            # 1. AssetSummary + AssetDetail emit camera-local RFC-3339 offset
            listed = assets_q.list_assets(conn, limit=10)
            assert len(listed.items) == 1
            assert listed.items[0].captured_at == "2026-12-31T20:57:35.130-05:00"

            detail = assets_q.get_asset_detail(conn, asset_id)
            assert detail is not None
            assert detail.captured_at == "2026-12-31T20:57:35.130-05:00"

            # 2. Inbox groups under 2026-12-31 ("Dec 31, 2026"), NOT 2027-01-01
            inbox_res = inbox_q.get_inbox_overview(conn, limit=20)
            assert len(inbox_res["groups"]) == 1
            grp = inbox_res["groups"][0]
            assert grp["date_label"] == "2026-12-31"
            assert "Dec 31, 2026" in grp["title"]
            assert grp["items"][0]["asset"].captured_at == "2026-12-31T20:57:35.130-05:00"

            # 3. Needs GPS groups under 2026-12-31, NOT 2027-01-01
            geo_res = list_untagged_groups(conn, geonames_db_path=None, limit=20)
            assert len(geo_res["groups"]) == 1
            assert geo_res["groups"][0]["capture_day"] == "2026-12-31"
    finally:
        db.close()
