-- ============================================================================
-- REFERENCE DB: geonames.db (Separate Read-Only SQLite Database)
-- Spatial R-tree index for <1 ms offline reverse geocoding.
-- ============================================================================

CREATE TABLE geonames_meta (
    key             TEXT PRIMARY KEY,
    value           TEXT NOT NULL
) STRICT;

CREATE TABLE countries (
    iso_alpha2      TEXT PRIMARY KEY,
    iso_alpha3      TEXT NOT NULL,
    name            TEXT NOT NULL,
    continent       TEXT NOT NULL
) STRICT;

CREATE TABLE admin1 (
    code            TEXT PRIMARY KEY,
    country_code    TEXT NOT NULL REFERENCES countries(iso_alpha2),
    name            TEXT NOT NULL,
    ascii_name      TEXT NOT NULL
) STRICT;

CREATE TABLE admin2 (
    code            TEXT PRIMARY KEY,
    country_code    TEXT NOT NULL REFERENCES countries(iso_alpha2),
    admin1_code     TEXT NOT NULL,
    name            TEXT NOT NULL,
    ascii_name      TEXT NOT NULL
) STRICT;

CREATE TABLE places (
    geoname_id      INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    ascii_name      TEXT NOT NULL,
    lat             REAL NOT NULL,
    lon             REAL NOT NULL,
    feature_class   TEXT NOT NULL,
    feature_code    TEXT NOT NULL,
    country_code    TEXT NOT NULL REFERENCES countries(iso_alpha2),
    admin1_code     TEXT,
    admin2_code     TEXT,
    population      INTEGER NOT NULL DEFAULT 0,
    timezone        TEXT
) STRICT;

CREATE VIRTUAL TABLE places_rtree USING rtree(
    id,
    min_lat, max_lat,
    min_lon, max_lon
);

CREATE INDEX idx_places_country_admin1 ON places(country_code, admin1_code);
CREATE INDEX idx_places_feature        ON places(feature_class, feature_code);
