"""Comprehensive Phase 0 tests for XMP sidecar ingestion, non-destructive XML merge,
full/catalog backup & lock-checked restore CLI, cross-OS trash, and test hygiene.

All tests operate strictly on isolated temporary directories (tmp_path).
"""

from __future__ import annotations

import builtins
import json
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import zstandard as zstd
from PIL import Image
from PIL.TiffImagePlugin import IFDRational
from typer.testing import CliRunner

from mirrormere.cli import _acquire_worker_lock, _release_worker_lock
from mirrormere.cli import app as cli_app
from mirrormere.config import BootstrapConfig, save_bootstrap_config
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import edits_cloud as ec_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.models import (
    AssetUpdateRequest,
    LibraryCreate,
    ParametricRecipe,
    XmpExportRequest,
)
from mirrormere.ops.backup import (
    RestoreLockError,
    create_online_backup,
    prune_backups,
    restore_backup_to_path,
)
from mirrormere.worker.handlers import inbox_filer
from mirrormere.worker.handlers.metadata import (
    ExifToolPool,
    extract_metadata,
    parse_normalized_metadata,
    parse_xmp_sidecar,
)
from mirrormere.worker.handlers.scanner import reconcile_library
from mirrormere.worker.handlers.xmp_exporter import export_xmp_assets, merge_xmp_xml


def _make_env(tmp_path: Path) -> tuple[Database, BootstrapConfig]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)
    return db, cfg


def _make_jpeg(
    path: Path,
    *,
    size: tuple[int, int] = (320, 240),
    date_original: str | None = None,
    gps: tuple[float, float] | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=(60, 120, 180))
    exif = Image.Exif()
    exif[0x010F] = "Sony"
    exif[0x0110] = "ILCE-7M4"
    if date_original:
        exif_ifd = exif.get_ifd(0x8769)
        exif_ifd[0x9003] = date_original
    if gps is not None:
        lat, lon = gps
        gps_ifd = exif.get_ifd(0x8825)
        gps_ifd[1] = "N" if lat >= 0 else "S"
        gps_ifd[2] = (IFDRational(int(abs(lat) * 10000), 10000), IFDRational(0, 1), IFDRational(0, 1))
        gps_ifd[3] = "E" if lon >= 0 else "W"
        gps_ifd[4] = (IFDRational(int(abs(lon) * 10000), 10000), IFDRational(0, 1), IFDRational(0, 1))
    img.save(path, format="JPEG", quality=90, exif=exif.tobytes())
    return path


def _find_exiftool() -> str | None:
    return shutil.which("exiftool") or next(
        (
            p
            for p in (
                "/usr/bin/vendor_perl/exiftool",
                "/usr/bin/site_perl/exiftool",
                "/usr/local/bin/exiftool",
            )
            if Path(p).is_file()
        ),
        None,
    )


def _exiftool_json(path: Path) -> dict[str, Any]:
    exiftool = _find_exiftool()
    assert exiftool is not None, "exiftool required"
    proc = subprocess.run(
        [exiftool, "-json", "-G1", "-s", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = json.loads(proc.stdout)
    assert isinstance(parsed, list) and len(parsed) == 1
    return dict(parsed[0])


# ---------------------------------------------------------------------------
# 1. Sidecar Discovery -> asset_external_sidecars (scanner.py)
# ---------------------------------------------------------------------------


def test_scanner_populates_asset_external_sidecars_without_adding_sidecars_to_assets(
    tmp_path: Path,
) -> None:
    db, _ = _make_env(tmp_path)
    lib_root = tmp_path / "photos"
    (lib_root / "2026").mkdir(parents=True)

    # Media assets
    raw1 = lib_root / "2026" / "IMG_1001.ARW"
    raw1.write_bytes(b"FAKE-RAW-1")
    raw2 = lib_root / "2026" / "IMG_1002.ARW"
    raw2.write_bytes(b"FAKE-RAW-2")
    _make_jpeg(lib_root / "2026" / "IMG_1003.JPG")
    raw4 = lib_root / "2026" / "IMG_1004.ARW"
    raw4.write_bytes(b"FAKE-RAW-4")

    # Companion sidecars of all 4 types + 1 orphan sidecar
    xmp_adobe = lib_root / "2026" / "IMG_1001.xmp"
    xmp_adobe.write_text("<x:xmpmeta xmlns:x='adobe:ns:meta/'/>", encoding="utf-8")

    xmp_darktable = lib_root / "2026" / "IMG_1002.ARW.xmp"
    xmp_darktable.write_text("<x:xmpmeta xmlns:x='adobe:ns:meta/'/>", encoding="utf-8")

    apple_aae = lib_root / "2026" / "IMG_1003.aae"
    apple_aae.write_text("<plist>adjustments</plist>", encoding="utf-8")

    dxo_dop = lib_root / "2026" / "IMG_1004.ARW.dop"
    dxo_dop.write_text("Sidecar = { Version = 17 }", encoding="utf-8")

    orphan_xmp = lib_root / "2026" / "ORPHAN_9999.xmp"
    orphan_xmp.write_text("<x:xmpmeta xmlns:x='adobe:ns:meta/'/>", encoding="utf-8")

    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(conn, LibraryCreate(name="Main", root_path=str(lib_root)))

        summary = reconcile_library(db, lib.id, enqueue_downstream=False)
        assert summary.files_added == 4

        with db.read_conn() as conn:
            asset_rows = conn.execute(
                "SELECT id, filename FROM assets WHERE library_id = ? ORDER BY filename",
                (lib.id,),
            ).fetchall()
            # Sidecars MUST NEVER appear in assets
            by_name = {str(r["filename"]): int(r["id"]) for r in asset_rows}
            assert set(by_name.keys()) == {
                "IMG_1001.ARW",
                "IMG_1002.ARW",
                "IMG_1003.JPG",
                "IMG_1004.ARW",
            }

            sc_rows = conn.execute(
                """
                SELECT asset_id, rel_path, sidecar_type, file_size, sha256
                FROM asset_external_sidecars
                WHERE library_id = ?
                ORDER BY rel_path
                """,
                (lib.id,),
            ).fetchall()
            sc_by_rel = {str(r["rel_path"]): dict(r) for r in sc_rows}
            assert set(sc_by_rel.keys()) == {
                "2026/IMG_1001.xmp",
                "2026/IMG_1002.ARW.xmp",
                "2026/IMG_1003.aae",
                "2026/IMG_1004.ARW.dop",
            }
            assert sc_by_rel["2026/IMG_1001.xmp"]["asset_id"] == by_name["IMG_1001.ARW"]
            assert sc_by_rel["2026/IMG_1001.xmp"]["sidecar_type"] == "xmp_adobe"
            assert sc_by_rel["2026/IMG_1001.xmp"]["sha256"] is not None

            assert sc_by_rel["2026/IMG_1002.ARW.xmp"]["asset_id"] == by_name["IMG_1002.ARW"]
            assert sc_by_rel["2026/IMG_1002.ARW.xmp"]["sidecar_type"] == "xmp_darktable"

            assert sc_by_rel["2026/IMG_1003.aae"]["asset_id"] == by_name["IMG_1003.JPG"]
            assert sc_by_rel["2026/IMG_1003.aae"]["sidecar_type"] == "apple_aae"

            assert sc_by_rel["2026/IMG_1004.ARW.dop"]["asset_id"] == by_name["IMG_1004.ARW"]
            assert sc_by_rel["2026/IMG_1004.ARW.dop"]["sidecar_type"] == "dxo_dop"

        # Modify IMG_1001.xmp and remove IMG_1003.aae -> rescan updates sidecar, deletes stale, enqueues exif_extract
        xmp_adobe.write_text("<x:xmpmeta xmlns:x='adobe:ns:meta/'><!-- updated --></x:xmpmeta>", encoding="utf-8")
        apple_aae.unlink()
        reconcile_library(db, lib.id, enqueue_downstream=True)

        with db.read_conn() as conn:
            sc_rels = {
                str(r["rel_path"])
                for r in conn.execute(
                    "SELECT rel_path FROM asset_external_sidecars WHERE library_id = ?",
                    (lib.id,),
                ).fetchall()
            }
            assert "2026/IMG_1003.aae" not in sc_rels
            assert "2026/IMG_1001.xmp" in sc_rels
            # Modifying .xmp triggers exif_extract refresh for IMG_1001.ARW
            exif_job = conn.execute(
                "SELECT id FROM jobs WHERE asset_id = ? AND job_type = 'exif_extract' AND status = 'queued'",
                (by_name["IMG_1001.ARW"],),
            ).fetchone()
            assert exif_job is not None
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 2. XMP Sidecar Parsing & Precedence in metadata.py (GPS, Date, Rating, Label, Tags)
# ---------------------------------------------------------------------------


def test_extract_metadata_reads_xmp_sidecar_and_preserves_gps_date_rating_label_across_rescan(
    tmp_path: Path,
) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "raw_lib"
    (lib_root / "2025").mkdir(parents=True)

    # Synthetic RAW file with NO embedded GPS and NO embedded EXIF date (like a freshly scanned RAW)
    raw_path = lib_root / "2025" / "IMG_1234.ARW"
    raw_path.write_bytes(b"FAKE-RAW-NO-EMBEDDED-EXIF")

    # Companion Adobe/Lightroom/ExifTool XMP sidecar containing GPS, capture date, rating, label, tags, location
    xmp_path = lib_root / "2025" / "IMG_1234.xmp"
    xmp_path.write_text(
        """<?xpacket begin='\ufeff' id='W5M0MpCehiHzreSzNTczkc9d'?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="Adobe XMP Core">
  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about=""
      xmlns:xmp="http://ns.adobe.com/xap/1.0/"
      xmlns:dc="http://purl.org/dc/elements/1.1/"
      xmlns:lr="http://ns.adobe.com/lightroom/1.0/"
      xmlns:exif="http://ns.adobe.com/exif/1.0/"
      xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/"
      xmp:Rating="4"
      xmp:Label="Green"
      photoshop:City="Pittsburgh"
      photoshop:State="Pennsylvania"
      photoshop:Country="United States">
      <exif:DateTimeOriginal>2024-10-12T19:45:00-04:00</exif:DateTimeOriginal>
      <exif:GPSLatitude>40,26.4372N</exif:GPSLatitude>
      <exif:GPSLongitude>79,59.7534W</exif:GPSLongitude>
      <exif:GPSAltitude>501/2</exif:GPSAltitude>
      <exif:GPSAltitudeRef>0</exif:GPSAltitudeRef>
      <dc:title>
        <rdf:Alt>
          <rdf:li xml:lang="x-default">Golden Bridges</rdf:li>
        </rdf:Alt>
      </dc:title>
      <dc:description>
        <rdf:Alt>
          <rdf:li xml:lang="x-default">Evening view over the rivers</rdf:li>
        </rdf:Alt>
      </dc:description>
      <dc:subject>
        <rdf:Bag>
          <rdf:li>cityscape</rdf:li>
          <rdf:li>bridges</rdf:li>
        </rdf:Bag>
      </dc:subject>
      <lr:hierarchicalSubject>
        <rdf:Bag>
          <rdf:li>Location|United States|Pennsylvania|Pittsburgh</rdf:li>
          <rdf:li>Tags|autumn</rdf:li>
        </rdf:Bag>
      </lr:hierarchicalSubject>
    </rdf:Description>
  </rdf:RDF>
</x:xmpmeta>
<?xpacket end='w'?>
""",
        encoding="utf-8",
    )

    # Second asset using Darktable naming (filename.xmp) with Red label -> reject, photoshop:DateCreated, Ref-based GPS
    jpg2 = _make_jpeg(
        lib_root / "2025" / "DSC_5678.JPG",
        date_original="2020:01:01 00:00:00",  # Wrong embedded camera clock
    )
    dt_xmp = Path(f"{jpg2}.xmp")
    dt_xmp.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about=""
      xmlns:xmp="http://ns.adobe.com/xap/1.0/"
      xmlns:exif="http://ns.adobe.com/exif/1.0/"
      xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/"
      xmp:Rating="2"
      xmp:Label="Red"
      photoshop:DateCreated="2023-08-19T14:22:10Z"
      exif:GPSLatitude="33.8568"
      exif:GPSLatitudeRef="S"
      exif:GPSLongitude="151.2153"
      exif:GPSLongitudeRef="E"/>
  </rdf:RDF>
</x:xmpmeta>
""",
        encoding="utf-8",
    )

    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(conn, LibraryCreate(name="RawLib", root_path=str(lib_root)))

        reconcile_library(db, lib.id, enqueue_downstream=False)

        with db.read_conn() as conn:
            a1_id = int(
                conn.execute("SELECT id FROM assets WHERE filename = 'IMG_1234.ARW'").fetchone()["id"]
            )
            a2_id = int(
                conn.execute("SELECT id FROM assets WHERE filename = 'DSC_5678.JPG'").fetchone()["id"]
            )

        # Force fallback pool (no exiftool subprocess needed for XMP parsing!)
        with ExifToolPool(pool_size=1, exiftool_bin="") as pool:
            norm1 = extract_metadata(db, cfg, a1_id, exiftool_pool=pool, enqueue_downstream=False)
            norm2 = extract_metadata(db, cfg, a2_id, exiftool_pool=pool, enqueue_downstream=False)

        assert norm1 is not None
        assert norm1["gps_lat"] == pytest.approx(40.44062, abs=1e-4)
        assert norm1["gps_lon"] == pytest.approx(-79.99589, abs=1e-4)
        assert norm1["gps_alt_m"] == pytest.approx(250.5, abs=1e-2)
        assert norm1["date_source"] == "xmp"
        assert norm1["captured_year"] == 2024
        assert norm1["captured_month"] == 10
        assert norm1["captured_day"] == 12
        assert norm1["captured_tz_offset_min"] == -240
        assert norm1["title"] == "Golden Bridges"
        assert norm1["caption"] == "Evening view over the rivers"
        kw1 = json.loads(norm1["keywords_json"])
        assert {"cityscape", "bridges", "Pittsburgh", "autumn"}.issubset(set(kw1))

        assert norm2 is not None
        # Sidecar photoshop:DateCreated overrides wrong embedded 2020 EXIF date!
        assert norm2["date_source"] == "xmp"
        assert norm2["captured_year"] == 2023
        assert norm2["captured_month"] == 8
        assert norm2["captured_day"] == 19
        assert norm2["gps_lat"] == pytest.approx(-33.8568, abs=1e-4)
        assert norm2["gps_lon"] == pytest.approx(151.2153, abs=1e-4)

        with db.read_conn() as conn:
            r1 = conn.execute("SELECT rating, flag, has_gps, captured_year FROM assets WHERE id = ?", (a1_id,)).fetchone()
            assert int(r1["rating"]) == 4
            assert r1["flag"] == "pick"
            assert int(r1["has_gps"]) == 1
            assert int(r1["captured_year"]) == 2024

            rt1 = conn.execute("SELECT min_lat, min_lon FROM rtree_asset_gps WHERE asset_id = ?", (a1_id,)).fetchone()
            assert rt1 is not None
            assert float(rt1["min_lat"]) == pytest.approx(40.44062, abs=1e-4)
            assert float(rt1["min_lon"]) == pytest.approx(-79.99589, abs=1e-4)

            sc1 = conn.execute(
                "SELECT parsed_meta_json FROM asset_external_sidecars WHERE asset_id = ?",
                (a1_id,),
            ).fetchone()
            assert sc1 is not None and sc1["parsed_meta_json"] is not None
            assert json.loads(sc1["parsed_meta_json"])["title"] == "Golden Bridges"

            r2 = conn.execute("SELECT rating, flag, has_gps FROM assets WHERE id = ?", (a2_id,)).fetchone()
            assert int(r2["rating"]) == 2
            assert r2["flag"] == "reject"
            assert int(r2["has_gps"]) == 1

        # User edits rating & flag inside Mirrormere, then runs metadata RESCAN:
        # 1) GPS and capture date from XMP MUST remain preserved (not overwritten to NULL!)
        # 2) User's non-zero rating & non-none flag MUST NOT be clobbered by sidecar!
        with db.write_tx() as conn:
            assets_q.update_asset(conn, a1_id, AssetUpdateRequest(rating=5, flag="reject"))

        with ExifToolPool(pool_size=1, exiftool_bin="") as pool:
            extract_metadata(db, cfg, a1_id, exiftool_pool=pool, enqueue_downstream=False)

        with db.read_conn() as conn:
            r1_after = conn.execute(
                "SELECT rating, flag, has_gps, captured_year FROM assets WHERE id = ?",
                (a1_id,),
            ).fetchone()
            m1_after = conn.execute(
                "SELECT gps_lat, gps_lon, date_source FROM asset_metadata WHERE asset_id = ?",
                (a1_id,),
            ).fetchone()
            assert int(r1_after["rating"]) == 5
            assert r1_after["flag"] == "reject"
            assert int(r1_after["has_gps"]) == 1
            assert int(r1_after["captured_year"]) == 2024
            assert float(m1_after["gps_lat"]) == pytest.approx(40.44062, abs=1e-4)
            assert float(m1_after["gps_lon"]) == pytest.approx(-79.99589, abs=1e-4)
            assert m1_after["date_source"] == "xmp"
    finally:
        db.close()


def test_sidecar_xmp_preserves_raw_file_gps_and_date_when_sidecar_lacks_them(tmp_path: Path) -> None:
    """An XMP sidecar containing only rating/title must not erase embedded EXIF GPS/date."""
    xmp_file = tmp_path / "only_rating.xmp"
    xmp_file.write_text(
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:Rating="3"/>'
        "</rdf:RDF></x:xmpmeta>",
        encoding="utf-8",
    )
    parsed = parse_xmp_sidecar(xmp_file)
    assert parsed == {"rating": 3}

    norm = parse_normalized_metadata(
        {
            "ExifIFD:DateTimeOriginal": "2025:05:10 11:22:33",
            "Composite:GPSLatitude": 48.1371,
            "Composite:GPSLongitude": 11.5761,
        },
        filename="IMG_0010.JPG",
        mtime_ns=0,
        sidecar_xmp=parsed,
    )
    assert norm["date_source"] == "exif_original"
    assert norm["captured_year"] == 2025
    assert norm["gps_lat"] == pytest.approx(48.1371, abs=1e-4)
    assert norm["gps_lon"] == pytest.approx(11.5761, abs=1e-4)
    assert norm["xmp_rating"] == 3


@pytest.mark.skipif(_find_exiftool() is None, reason="exiftool required")
def test_exiftool_generated_raw_xmp_survives_extract_metadata_rescan(tmp_path: Path) -> None:
    """Real ExifTool-written sidecar GPS & DateTimeOriginal (as created by Geo-Tagger/Date Editor) survives rescan."""
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "exiftool_raw"
    lib_root.mkdir()
    raw_path = lib_root / "DSC0999.ARW"
    raw_path.write_bytes(b"RAW-PLACEHOLDER")
    xmp_path = lib_root / "DSC0999.xmp"

    exiftool = _find_exiftool()
    assert exiftool is not None
    subprocess.run(
        [
            exiftool,
            "-n",
            "-GPSLatitude=48.137154",
            "-GPSLatitudeRef=N",
            "-GPSLongitude=-11.576124",
            "-GPSLongitudeRef=W",
            "-DateTimeOriginal=2025:06:15 18:30:00",
            "-CreateDate=2025:06:15 18:30:00",
            str(xmp_path),
        ],
        check=True,
        capture_output=True,
    )

    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(conn, LibraryCreate(name="Raw", root_path=str(lib_root)))
        reconcile_library(db, lib.id, enqueue_downstream=False)
        with db.read_conn() as conn:
            aid = int(conn.execute("SELECT id FROM assets LIMIT 1").fetchone()["id"])

        with ExifToolPool(pool_size=1) as pool:
            norm = extract_metadata(db, cfg, aid, exiftool_pool=pool, enqueue_downstream=False)

        assert norm is not None
        assert norm["has_gps"] == 1
        assert norm["gps_lat"] == pytest.approx(48.137154, abs=1e-3)
        assert norm["gps_lon"] == pytest.approx(-11.576124, abs=1e-3)
        assert norm["captured_year"] == 2025
        assert norm["captured_month"] == 6
        assert norm["captured_day"] == 15
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 3. Non-Destructive XML Merge on In-Place XMP Export (xmp_exporter.py)
# ---------------------------------------------------------------------------


def test_in_place_xmp_export_non_destructively_merges_existing_third_party_namespaces(
    tmp_path: Path,
) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "merge_lib"
    img_path = _make_jpeg(lib_root / "2025" / "DSC_0042.JPG")
    existing_xmp = lib_root / "2025" / "DSC_0042.xmp"

    # Rich pre-existing third-party XMP with darktable:*, aux:*, exif:* GPS, custom namespace,
    # and crs:* tone curves + masks!
    existing_xmp.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="XMP Core 4.4.0-Exiv2">
  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about=""
      xmlns:xmp="http://ns.adobe.com/xap/1.0/"
      xmlns:dc="http://purl.org/dc/elements/1.1/"
      xmlns:exif="http://ns.adobe.com/exif/1.0/"
      xmlns:aux="http://ns.adobe.com/exif/1.0/aux/"
      xmlns:darktable="http://darktable.sf.net/"
      xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"
      xmlns:custom="http://example.com/custom/1.0/"
      xmp:CreatorTool="darktable 4.8.1"
      xmp:Rating="2"
      aux:Lens="FE 35mm F1.4 GM"
      aux:SerialNumber="1234567"
      darktable:xmp_version="5"
      darktable:auto_presets_applied="1"
      crs:ToneCurveName2012="Custom"
      crs:Exposure2012="+0.10"
      custom:ProjectCode="ALPHA-99">
      <exif:GPSLatitude>48,8.2292N</exif:GPSLatitude>
      <exif:GPSLongitude>11,34.5674E</exif:GPSLongitude>
      <dc:subject>
        <rdf:Bag>
          <rdf:li>client-keep</rdf:li>
        </rdf:Bag>
      </dc:subject>
      <darktable:history>
        <rdf:Seq>
          <rdf:li darktable:num="0" darktable:operation="colorin" darktable:enabled="1"/>
        </rdf:Seq>
      </darktable:history>
      <crs:ToneCurvePV2012>
        <rdf:Seq>
          <rdf:li>0, 0</rdf:li>
          <rdf:li>128, 145</rdf:li>
          <rdf:li>255, 255</rdf:li>
        </rdf:Seq>
      </crs:ToneCurvePV2012>
      <crs:MaskGroupBasedCorrections>
        <rdf:Seq>
          <rdf:li rdf:parseType="Resource">
            <crs:What>Correction</crs:What>
            <crs:CorrectionAmount>1</crs:CorrectionAmount>
          </rdf:li>
        </rdf:Seq>
      </crs:MaskGroupBasedCorrections>
    </rdf:Description>
  </rdf:RDF>
</x:xmpmeta>
""",
        encoding="utf-8",
    )

    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(conn, LibraryCreate(name="MergeLib", root_path=str(lib_root)))
            libs_q.set_library_allow_in_place_xmp(conn, lib.id, True)

        reconcile_library(db, lib.id, enqueue_downstream=False)
        with db.write_tx() as conn:
            aid = int(conn.execute("SELECT id FROM assets LIMIT 1").fetchone()["id"])
            assets_q.update_asset(
                conn,
                aid,
                AssetUpdateRequest(rating=5, flag="pick", user_caption="Merged Munich portrait"),
            )
            mc_id = int(
                conn.execute(
                    """
                    INSERT INTO ai_model_configs (provider, model_id, task_type)
                    VALUES ('llama_server', 'qwen', 'vlm_tag')
                    RETURNING id
                    """
                ).fetchone()["id"]
            )
            conn.execute(
                """
                INSERT INTO vlm_annotations (asset_id, model_config_id, is_active, scene_summary, tags_json, raw_response_json)
                VALUES (?, ?, 1, 'Portrait in sunlight', '["portrait","sunlight"]', '{}')
                """,
                (aid, mc_id),
            )
            ec_q.save_edit_stack(
                conn,
                aid,
                ParametricRecipe(exposure_ev=0.75, contrast=12.0),
                source="user",
            )

        res = export_xmp_assets(
            db,
            cfg,
            XmpExportRequest(
                asset_ids=[aid],
                mode="in_place",
                confirm_in_place=True,
                overwrite_foreign=True,
            ),
        )
        assert res.exported_count == 1
        assert str(existing_xmp) in res.files
        assert img_path.is_file()

        merged_text = existing_xmp.read_text(encoding="utf-8")
        # Third-party namespaces and elements MUST be preserved without ns0: prefix mangling
        assert "ns0:" not in merged_text
        assert "darktable:xmp_version" in merged_text
        assert "darktable:history" in merged_text
        assert "aux:Lens" in merged_text and "FE 35mm F1.4 GM" in merged_text
        assert "crs:ToneCurvePV2012" in merged_text and "128, 145" in merged_text
        assert "crs:MaskGroupBasedCorrections" in merged_text
        assert "crs:ToneCurveName2012" in merged_text
        assert "custom:ProjectCode" in merged_text and "ALPHA-99" in merged_text
        assert "48,8.2292N" in merged_text
        # Existing keyword union-merged with Mirrormere keywords
        assert "client-keep" in merged_text
        assert "portrait" in merged_text
        assert "sunlight" in merged_text

        # Validate merged XMP with real exiftool when installed
        if _find_exiftool() is not None:
            tags = _exiftool_json(existing_xmp)
            assert int(tags["XMP-xmp:Rating"]) == 5
            assert tags["XMP-xmp:Label"] == "Green"
            assert float(tags["XMP-crs:Exposure2012"]) == pytest.approx(0.75, abs=1e-2)
            assert tags.get("XMP-aux:Lens") == "FE 35mm F1.4 GM"
            assert tags.get("XMP-crs:ToneCurveName2012") == "Custom"
            dc_subj = tags.get("XMP-dc:Subject", [])
            if isinstance(dc_subj, str):
                dc_subj = [dc_subj]
            assert "client-keep" in dc_subj
            assert "portrait" in dc_subj
    finally:
        db.close()


def test_merge_xmp_xml_falls_back_cleanly_on_corrupt_existing_xml() -> None:
    fresh = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
        '  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
        '    <rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:Rating="4"/>\n'
        "  </rdf:RDF>\n"
        "</x:xmpmeta>\n"
    )
    assert merge_xmp_xml("<<<not valid xml", fresh) == fresh


# ---------------------------------------------------------------------------
# 4. Full Backup Archive (.tar.zst), Hardened Restore & CLI (`ops/backup.py`, `cli.py`)
# ---------------------------------------------------------------------------


def test_full_backup_archive_contents_and_cli_restore_with_lock_and_wal_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, cfg = _make_env(tmp_path)
    save_bootstrap_config(cfg)

    # Seed catalog data + variants/ + sidecars/ + luts/ + bootstrap.toml
    variant_file = cfg.variants_dir / "ab" / "cleanup_01.png"
    variant_file.parent.mkdir(parents=True, exist_ok=True)
    variant_file.write_bytes(b"\x89PNG\r\n\x1a\nvariant-payload")

    sidecar_file = cfg.sidecars_dir / "1" / "2025" / "IMG_001.xmp"
    sidecar_file.parent.mkdir(parents=True, exist_ok=True)
    sidecar_file.write_text("<x:xmpmeta xmlns:x='adobe:ns:meta/'/>", encoding="utf-8")

    lut_file = cfg.data_dir / "luts" / "kodak_custom.cube"
    lut_file.parent.mkdir(parents=True, exist_ok=True)
    lut_file.write_text("TITLE KodakCustom\nLUT_3D_SIZE 2\n", encoding="utf-8")

    with db.write_tx() as conn:
        lib = libs_q.create_library(conn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos")))
        conn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns,
                captured_at_utc, captured_year, captured_month, captured_day
            )
            VALUES (?, '2025/a.jpg', '2025', 'a.jpg', 'a', 'jpg',
                    'photo', 'image/jpeg', 1234, 1, '2025-05-01T12:00:00Z', 2025, 5, 1)
            """,
            (lib.id,),
        )
    db.close()

    monkeypatch.setenv("MIRRORMERE_DATA_DIR", str(cfg.data_dir))
    monkeypatch.setenv("MIRRORMERE_CACHE_DIR", str(cfg.cache_dir))
    monkeypatch.setenv("MIRRORMERE_CONFIG_DIR", str(cfg.config_dir))
    runner = CliRunner()

    # 1. Default `mirrormere backup --json` keeps backward-compatible .db.zst
    res_default = runner.invoke(cli_app, ["backup", "--json"])
    assert res_default.exit_code == 0, res_default.output
    default_payload = json.loads(res_default.output)
    assert default_payload["filename"].endswith(".db.zst")
    assert Path(default_payload["backup_path"]).is_file()

    # 2. `mirrormere backup --full --json` creates .tar.zst containing catalog.db + variants + sidecars + luts + bootstrap.toml
    res_full = runner.invoke(cli_app, ["backup", "--full", "--json"])
    assert res_full.exit_code == 0, res_full.output
    full_payload = json.loads(res_full.output)
    assert full_payload["filename"].endswith(".tar.zst")
    full_backup_path = Path(full_payload["backup_path"])
    assert full_backup_path.is_file()

    # Inspect tar entries directly
    decompressed_tar = tmp_path / "inspect.tar"
    with full_backup_path.open("rb") as sfh, decompressed_tar.open("wb") as dfh:
        zstd.ZstdDecompressor().copy_stream(sfh, dfh)
    with tarfile.open(decompressed_tar, mode="r:") as tar:
        names = set(tar.getnames())
    assert {
        "catalog.db",
        "variants/ab/cleanup_01.png",
        "sidecars/1/2025/IMG_001.xmp",
        "luts/kodak_custom.cube",
        "bootstrap.toml",
        "manifest.json",
    }.issubset(names)

    # 3. Restore into a fresh environment with stale -wal/-shm AND active worker lock
    target_cfg = BootstrapConfig(
        data_dir=tmp_path / "restored_data",
        cache_dir=tmp_path / "restored_cache",
        config_dir=tmp_path / "restored_config",
    )
    target_cfg.ensure_directories()
    # Plant stale catalog.db + -wal + -shm files that MUST be removed on restore
    target_cfg.catalog_db_path.write_bytes(b"old-db-bytes")
    stale_wal = Path(f"{target_cfg.catalog_db_path}-wal")
    stale_shm = Path(f"{target_cfg.catalog_db_path}-shm")
    stale_wal.write_bytes(b"stale-wal-must-be-deleted")
    stale_shm.write_bytes(b"stale-shm-must-be-deleted")

    monkeypatch.setenv("MIRRORMERE_DATA_DIR", str(target_cfg.data_dir))
    monkeypatch.setenv("MIRRORMERE_CACHE_DIR", str(target_cfg.cache_dir))
    monkeypatch.setenv("MIRRORMERE_CONFIG_DIR", str(target_cfg.config_dir))

    lock_fd = _acquire_worker_lock(target_cfg)
    assert lock_fd is not None
    try:
        # Without --force: MUST refuse while worker lock is active!
        blocked = runner.invoke(cli_app, ["restore", str(full_backup_path)])
        assert blocked.exit_code != 0
        assert "worker lock" in blocked.output.lower()
        assert stale_wal.exists()  # Untouched when blocked

        # With --force: MUST succeed, replace catalog.db, remove -wal/-shm, restore companion dirs & bootstrap.toml!
        forced = runner.invoke(cli_app, ["restore", str(full_backup_path), "--force", "--json"])
        assert forced.exit_code == 0, forced.output
        restore_info = json.loads(forced.output)
        assert restore_info["restored"] is True
        assert restore_info["archive_type"] == "full"
        assert restore_info["forced"] is True
        assert not stale_wal.exists()
        assert not stale_shm.exists()
    finally:
        _release_worker_lock(lock_fd)

    # Verify restored SQLite DB integrity & contents + companion files
    conn = sqlite3.connect(str(target_cfg.catalog_db_path))
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == 1
    finally:
        conn.close()

    assert (target_cfg.variants_dir / "ab" / "cleanup_01.png").read_bytes() == b"\x89PNG\r\n\x1a\nvariant-payload"
    assert (target_cfg.sidecars_dir / "1" / "2025" / "IMG_001.xmp").is_file()
    assert (target_cfg.data_dir / "luts" / "kodak_custom.cube").is_file()
    assert target_cfg.bootstrap_path.is_file()

    # 4. After releasing worker lock, normal `mirrormere restore` (without --force) succeeds for .db.zst too
    stale_wal.write_bytes(b"another-stale-wal")
    stale_shm.write_bytes(b"another-stale-shm")
    ok_res = runner.invoke(cli_app, ["restore", default_payload["backup_path"], "--json"])
    assert ok_res.exit_code == 0, ok_res.output
    assert not stale_wal.exists()
    assert not stale_shm.exists()


def test_restore_rejects_corrupt_sqlite_and_tar_traversal_and_worker_lock(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    try:
        bkp_old = create_online_backup(db, cfg, now_utc=datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC))
        bkp_new = create_online_backup(db, cfg, now_utc=datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC))
        bkp_full_old = create_online_backup(
            db, cfg, now_utc=datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC), full=True
        )
        bkp_full = create_online_backup(
            db, cfg, now_utc=datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC), full=True
        )
        assert Path(bkp_old.backup_path).is_file()
        assert Path(bkp_new.backup_path).is_file()
        assert Path(bkp_full_old.backup_path).is_file()
        assert Path(bkp_full.backup_path).is_file()

        # prune_backups rotates .db.zst and .tar.zst independently so they never clobber each other
        pruned, remaining = prune_backups(
            cfg.backups_dir,
            keep_daily=1,
            keep_weekly=0,
            protect_paths={Path(bkp_full.backup_path)},
        )
        assert pruned == 2 and remaining == 2
        assert Path(bkp_new.backup_path).is_file()
        assert Path(bkp_full.backup_path).is_file()
        assert not Path(bkp_old.backup_path).exists()
        assert not Path(bkp_full_old.backup_path).exists()
    finally:
        db.close()

    dest_dir = tmp_path / "dest"
    dest_dir.mkdir()
    live_db = dest_dir / "catalog.db"
    live_db.write_bytes(b"original-untouched")

    # 1. Corrupt SQLite (valid SQLite magic header, broken pages) -> rejected before replacing live_db
    corrupt_zst = tmp_path / "corrupt.db.zst"
    cctx = zstd.ZstdCompressor()
    corrupt_zst.write_bytes(cctx.compress(b"SQLite format 3\x00" + b"\xff" * 4096))
    with pytest.raises(ValueError, match="integrity_check|open"):
        restore_backup_to_path(corrupt_zst, live_db)
    assert live_db.read_bytes() == b"original-untouched"

    # 2. Malicious tar with path traversal -> rejected
    evil_tar = tmp_path / "evil.tar"
    with tarfile.open(evil_tar, "w") as tar:
        info = tarfile.TarInfo(name="../pwned.txt")
        info.size = 4
        tar.addfile(info, __import__("io").BytesIO(b"evil"))
    evil_zst = tmp_path / "evil.tar.zst"
    evil_zst.write_bytes(cctx.compress(evil_tar.read_bytes()))
    with pytest.raises(ValueError, match="traversal|Unsafe"):
        restore_backup_to_path(evil_zst, live_db)
    assert not (tmp_path / "pwned.txt").exists()
    assert live_db.read_bytes() == b"original-untouched"

    # 3. Direct RestoreLockError check on restore_backup_to_path
    dest_cfg = BootstrapConfig(data_dir=dest_dir, cache_dir=tmp_path / "c", config_dir=tmp_path / "cfg")
    fd = _acquire_worker_lock(dest_cfg)
    assert fd is not None
    try:
        with pytest.raises(RestoreLockError):
            restore_backup_to_path(Path(bkp_full.backup_path), live_db, config=dest_cfg, force=False)
    finally:
        _release_worker_lock(fd)


# ---------------------------------------------------------------------------
# 5. Cross-OS Trash (`inbox_filer.py` prefers send2trash with graceful fallback)
# ---------------------------------------------------------------------------


def test_cross_os_trash_prefers_send2trash_and_falls_back_gracefully(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f1 = tmp_path / "photo_a.jpg"
    f1.write_bytes(b"img-a")

    called_paths: list[str] = []

    class _FakeSend2TrashModule:
        @staticmethod
        def send2trash(path_str: str) -> None:
            called_paths.append(path_str)
            Path(path_str).unlink()

    monkeypatch.setitem(sys.modules, "send2trash", _FakeSend2TrashModule)
    res_path = inbox_filer._trash_file_xdg(f1)
    assert called_paths == [str(f1)]
    assert not f1.exists()
    assert res_path.endswith("photo_a.jpg")

    # Fallback when send2trash is missing (e.g. minimal container) -> falls back to Freedesktop Trash
    f2 = tmp_path / "photo_b.jpg"
    f2.write_bytes(b"img-b")
    xdg_data = tmp_path / "xdg_data"
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_data))
    monkeypatch.delitem(sys.modules, "send2trash", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)

    real_import = builtins.__import__

    def _blocking_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "send2trash":
            raise ImportError("simulated minimal container without send2trash")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _blocking_import)
    fallback_path = inbox_filer._trash_file_xdg(f2)
    assert not f2.exists()
    assert Path(fallback_path).is_file()
    assert Path(fallback_path).read_bytes() == b"img-b"
    assert (xdg_data / "Trash" / "info" / "photo_b.jpg.trashinfo").is_file()
