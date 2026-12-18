#!/usr/bin/env python3
"""Build Mirrormere's read-only offline GeoNames R-tree database (reference/geonames.db).

Supports downloading directly from GeoNames (CC BY 4.0) or building 100% offline
from a local fixture/mirror directory via `--from-local-dir`.
`--enrich-landmarks` is enabled by default to index parks, monuments, peaks, and
neighborhoods (`PPLX`, `L`, `S`, `T`) alongside `cities500`.
"""

from __future__ import annotations

import argparse
import io
import os
import sqlite3
import sys
import tempfile
import zipfile
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

import httpx

GEONAMES_BASE_URL = "https://download.geonames.org/export/dump"
DEFAULT_LANDMARK_COUNTRIES = ("US", "DE", "FR", "GB", "JP", "CA", "IT", "ES", "CH", "AT")

# Curated landmark & neighborhood feature codes kept when --enrich-landmarks is enabled
LANDMARK_FEATURE_CODES = frozenset(
    {
        "PPLX",  # Section of populated place / neighborhood
        "PRK",   # Park
        "NATP",  # National park
        "RES",   # Reserve
        "MNMT",  # Monument
        "CSTL",  # Castle
        "CH",    # Church
        "MUS",   # Museum
        "PAL",   # Palace
        "RUIN",  # Ruin
        "TOWR",  # Tower
        "SHRN",  # Shrine
        "TMPL",  # Temple
        "BDG",   # Bridge
        "LTHSE", # Lighthouse
        "MT",    # Mountain
        "PK",    # Peak
        "VLC",   # Volcano
        "BCH",   # Beach
        "CYN",   # Canyon
        "FLLS",  # Waterfall
        "GLCR",  # Glacier
        "ISL",   # Island
        "VIEW",  # Scenic overlook
    }
)
LANDMARK_FEATURE_CLASSES = frozenset({"L", "S", "T"})


def _default_schema_path() -> Path:
    return Path(__file__).resolve().parents[1] / "db" / "geonames_schema.sql"


def _default_output_path() -> Path:
    try:
        from mirrormere.config import load_bootstrap_config

        return load_bootstrap_config().geonames_db_path
    except Exception:
        return Path.cwd() / "geonames.db"


def _iter_tsv_lines(path: Path) -> Iterable[list[str]]:
    """Yield tab-separated fields from a plain .txt file or the primary member of a .zip archive."""
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path, "r") as zf:
            members = [m for m in zf.namelist() if m.endswith(".txt") and "readme" not in m.lower()]
            if not members:
                return
            with zf.open(members[0], "r") as raw:
                wrapper = io.TextIOWrapper(raw, encoding="utf-8", errors="replace")
                for line in wrapper:
                    if not line or line.startswith("#"):
                        continue
                    yield line.rstrip("\r\n").split("\t")
    else:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if not line or line.startswith("#"):
                    continue
                yield line.rstrip("\r\n").split("\t")


def _download_file(client: httpx.Client, url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with client.stream("GET", url, follow_redirects=True) as resp:
        resp.raise_for_status()
        with dest.open("wb") as fh:
            for chunk in resp.iter_bytes(chunk_size=131_072):
                fh.write(chunk)
    return dest


def _find_local_file(local_dir: Path, *candidates: str) -> Path | None:
    for name in candidates:
        p = local_dir / name
        if p.is_file():
            return p
    return None


def _insert_countries(conn: sqlite3.Connection, path: Path) -> set[str]:
    valid_codes: set[str] = set()
    rows: list[tuple[str, str, str, str]] = []
    for cols in _iter_tsv_lines(path):
        if len(cols) < 9:
            continue
        iso2 = cols[0].strip().upper()
        iso3 = cols[1].strip().upper()
        name = cols[4].strip()
        continent = cols[8].strip().upper()
        if not iso2 or not name:
            continue
        valid_codes.add(iso2)
        rows.append((iso2, iso3 or iso2, name, continent or "XX"))

    conn.executemany(
        "INSERT OR REPLACE INTO countries (iso_alpha2, iso_alpha3, name, continent) VALUES (?, ?, ?, ?)",
        rows,
    )
    return valid_codes


def _insert_admin1(conn: sqlite3.Connection, path: Path, valid_countries: set[str]) -> int:
    rows: list[tuple[str, str, str, str]] = []
    for cols in _iter_tsv_lines(path):
        if len(cols) < 3:
            continue
        code = cols[0].strip()
        if "." not in code:
            continue
        cc = code.split(".", 1)[0].upper()
        if cc not in valid_countries:
            continue
        name = cols[1].strip()
        ascii_name = cols[2].strip() if len(cols) > 2 and cols[2].strip() else name
        rows.append((code, cc, name, ascii_name))

    conn.executemany(
        "INSERT OR REPLACE INTO admin1 (code, country_code, name, ascii_name) VALUES (?, ?, ?, ?)",
        rows,
    )
    return len(rows)


def _insert_admin2(conn: sqlite3.Connection, path: Path, valid_countries: set[str]) -> int:
    rows: list[tuple[str, str, str, str, str]] = []
    for cols in _iter_tsv_lines(path):
        if len(cols) < 3:
            continue
        code = cols[0].strip()
        parts = code.split(".")
        if len(parts) < 3:
            continue
        cc = parts[0].upper()
        admin1_code = parts[1]
        if cc not in valid_countries:
            continue
        name = cols[1].strip()
        ascii_name = cols[2].strip() if len(cols) > 2 and cols[2].strip() else name
        rows.append((code, cc, admin1_code, name, ascii_name))

    conn.executemany(
        """
        INSERT OR REPLACE INTO admin2 (code, country_code, admin1_code, name, ascii_name)
        VALUES (?, ?, ?, ?, ?)
        """,
        rows,
    )
    return len(rows)


def _insert_places(
    conn: sqlite3.Connection,
    path: Path,
    valid_countries: set[str],
    *,
    landmarks_only: bool = False,
) -> int:
    batch: list[tuple[object, ...]] = []
    inserted = 0

    for cols in _iter_tsv_lines(path):
        if len(cols) < 15:
            continue
        try:
            geoname_id = int(cols[0])
            name = cols[1].strip()
            ascii_name = cols[2].strip() or name
            lat = float(cols[4])
            lon = float(cols[5])
            feature_class = cols[6].strip().upper()
            feature_code = cols[7].strip().upper()
            cc = cols[8].strip().upper()
            admin1_code = cols[10].strip() or None
            admin2_code = cols[11].strip() or None
            population = int(cols[14]) if cols[14].strip() else 0
            timezone = cols[17].strip() if len(cols) > 17 and cols[17].strip() else None
        except (ValueError, IndexError):
            continue

        if cc not in valid_countries or not name:
            continue
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            continue

        if landmarks_only and not (
            feature_code == "PPLX"
            or (
                feature_class in LANDMARK_FEATURE_CLASSES
                and feature_code in LANDMARK_FEATURE_CODES
            )
        ):
            continue

        batch.append(
            (
                geoname_id,
                name,
                ascii_name,
                lat,
                lon,
                feature_class,
                feature_code,
                cc,
                admin1_code,
                admin2_code,
                population,
                timezone,
            )
        )
        if len(batch) >= 5000:
            conn.executemany(
                """
                INSERT OR REPLACE INTO places (
                    geoname_id, name, ascii_name, lat, lon,
                    feature_class, feature_code, country_code,
                    admin1_code, admin2_code, population, timezone
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                batch,
            )
            inserted += len(batch)
            batch.clear()

    if batch:
        conn.executemany(
            """
            INSERT OR REPLACE INTO places (
                geoname_id, name, ascii_name, lat, lon,
                feature_class, feature_code, country_code,
                admin1_code, admin2_code, population, timezone
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            batch,
        )
        inserted += len(batch)

    return inserted


def build_geonames_db(
    *,
    output_path: Path,
    from_local_dir: Path | None = None,
    enrich_landmarks: bool = True,
    landmark_countries: tuple[str, ...] = DEFAULT_LANDMARK_COUNTRIES,
    schema_path: Path | None = None,
) -> dict[str, int | bool | str]:
    """Build geonames.db atomically from local fixtures or official GeoNames dumps."""
    schema_file = schema_path if schema_path is not None else _default_schema_path()
    schema_sql = schema_file.read_text(encoding="utf-8")

    output_path = Path(output_path).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="mirrormere-geonames-") as work_tmp:
        work_dir = Path(work_tmp)
        source_dir = Path(from_local_dir).expanduser().resolve() if from_local_dir else work_dir

        if from_local_dir is None:
            with httpx.Client(timeout=120.0) as client:
                country_file = _download_file(
                    client, f"{GEONAMES_BASE_URL}/countryInfo.txt", work_dir / "countryInfo.txt"
                )
                admin1_file = _download_file(
                    client,
                    f"{GEONAMES_BASE_URL}/admin1CodesASCII.txt",
                    work_dir / "admin1CodesASCII.txt",
                )
                admin2_file = _download_file(
                    client, f"{GEONAMES_BASE_URL}/admin2Codes.txt", work_dir / "admin2Codes.txt"
                )
                cities_file = _download_file(
                    client, f"{GEONAMES_BASE_URL}/cities500.zip", work_dir / "cities500.zip"
                )
                landmark_files: list[Path] = []
                if enrich_landmarks:
                    for cc in landmark_countries:
                        cc_up = cc.strip().upper()
                        if not cc_up:
                            continue
                        landmark_files.append(
                            _download_file(
                                client,
                                f"{GEONAMES_BASE_URL}/{cc_up}.zip",
                                work_dir / f"{cc_up}.zip",
                            )
                        )
        else:
            country_file = _find_local_file(source_dir, "countryInfo.txt")
            admin1_file = _find_local_file(source_dir, "admin1CodesASCII.txt")
            admin2_file = _find_local_file(source_dir, "admin2Codes.txt")
            cities_file = _find_local_file(source_dir, "cities500.zip", "cities500.txt")
            if country_file is None or cities_file is None:
                raise FileNotFoundError(
                    f"Missing required GeoNames files (countryInfo.txt, cities500.zip/.txt) in {source_dir}"
                )
            landmark_files = []
            if enrich_landmarks:
                direct_lm = _find_local_file(source_dir, "landmarks.zip", "landmarks.txt")
                if direct_lm is not None:
                    landmark_files.append(direct_lm)
                for cc in landmark_countries:
                    cc_up = cc.strip().upper()
                    lm = _find_local_file(source_dir, f"{cc_up}.zip", f"{cc_up}.txt")
                    if lm is not None and lm not in landmark_files:
                        landmark_files.append(lm)

        tmp_db = output_path.with_name(f".{output_path.name}.tmp.{os.getpid()}")
        if tmp_db.exists():
            tmp_db.unlink()

        conn = sqlite3.connect(str(tmp_db))
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA synchronous = OFF")
            conn.execute("PRAGMA journal_mode = MEMORY")
            conn.executescript(schema_sql)

            valid_countries = _insert_countries(conn, country_file)
            admin1_count = _insert_admin1(conn, admin1_file, valid_countries) if admin1_file else 0
            admin2_count = _insert_admin2(conn, admin2_file, valid_countries) if admin2_file else 0
            cities_count = _insert_places(conn, cities_file, valid_countries, landmarks_only=False)

            landmarks_loaded = 0
            for lm_file in landmark_files:
                landmarks_loaded += _insert_places(
                    conn, lm_file, valid_countries, landmarks_only=True
                )

            # Populate R-tree spatial index from final deduplicated places table
            conn.execute(
                """
                INSERT INTO places_rtree (id, min_lat, max_lat, min_lon, max_lon)
                SELECT geoname_id, lat, lat, lon, lon FROM places
                """
            )

            total_places = int(conn.execute("SELECT COUNT(*) FROM places").fetchone()[0])
            landmark_rows = int(
                conn.execute(
                    "SELECT COUNT(*) FROM places WHERE feature_class IN ('L', 'S', 'T') OR feature_code = 'PPLX'"
                ).fetchone()[0]
            )
            has_landmarks = bool(enrich_landmarks and landmark_rows > 0)

            meta_rows = [
                ("schema_version", "1"),
                ("built_at", datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")),
                ("place_count", str(total_places)),
                ("country_count", str(len(valid_countries))),
                ("admin1_count", str(admin1_count)),
                ("admin2_count", str(admin2_count)),
                ("has_landmarks", "true" if has_landmarks else "false"),
                ("landmark_count", str(landmark_rows)),
            ]
            conn.executemany(
                "INSERT OR REPLACE INTO geonames_meta (key, value) VALUES (?, ?)",
                meta_rows,
            )
            conn.commit()
            conn.execute("ANALYZE")
            conn.execute("PRAGMA journal_mode = DELETE")
            conn.execute("VACUUM")
        except Exception:
            conn.close()
            if tmp_db.exists():
                tmp_db.unlink()
            raise
        else:
            conn.close()

        os.replace(tmp_db, output_path)

    return {
        "output": str(output_path),
        "countries": len(valid_countries),
        "admin1": admin1_count,
        "admin2": admin2_count,
        "cities_loaded": cities_count,
        "landmarks_loaded": landmarks_loaded,
        "place_count": total_places,
        "has_landmarks": has_landmarks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build Mirrormere offline GeoNames R-tree database (reference/geonames.db)."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Destination SQLite path (defaults to DATA_DIR/reference/geonames.db).",
    )
    parser.add_argument(
        "--from-local-dir",
        type=Path,
        default=None,
        help="Build offline from local GeoNames dump/fixture directory instead of downloading.",
    )
    parser.add_argument(
        "--enrich-landmarks",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Include parks, monuments, peaks, and neighborhoods (enabled by default).",
    )
    parser.add_argument(
        "--landmark-countries",
        type=str,
        default=",".join(DEFAULT_LANDMARK_COUNTRIES),
        help="Comma-separated ISO-2 country codes for landmark enrichment.",
    )
    parser.add_argument(
        "--schema",
        type=Path,
        default=None,
        help="Path to geonames_schema.sql.",
    )
    args = parser.parse_args(argv)

    countries = tuple(c.strip().upper() for c in args.landmark_countries.split(",") if c.strip())
    output = args.output if args.output is not None else _default_output_path()

    summary = build_geonames_db(
        output_path=output,
        from_local_dir=args.from_local_dir,
        enrich_landmarks=args.enrich_landmarks,
        landmark_countries=countries,
        schema_path=args.schema,
    )
    print(
        f"Built {summary['output']} "
        f"(places={summary['place_count']}, countries={summary['countries']}, "
        f"has_landmarks={summary['has_landmarks']})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
