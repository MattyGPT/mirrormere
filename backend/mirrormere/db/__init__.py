"""SQLite WAL connection manager, migrator, GeoNames lookup, and query helpers."""

from mirrormere.db.connection import (
    DEFAULT_BUSY_TIMEOUT_MS,
    DEFAULT_MMAP_SIZE_BYTES,
    Database,
    open_connection,
    open_read_connection,
    open_write_connection,
)
from mirrormere.db.geonames import GeoMatch, get_geonames_status, haversine_km, reverse_geocode
from mirrormere.db.migrator import (
    MigrationChecksumError,
    MigrationError,
    MigrationResult,
    apply_migrations,
)

__all__ = [
    "DEFAULT_BUSY_TIMEOUT_MS",
    "DEFAULT_MMAP_SIZE_BYTES",
    "Database",
    "GeoMatch",
    "MigrationChecksumError",
    "MigrationError",
    "MigrationResult",
    "apply_migrations",
    "get_geonames_status",
    "haversine_km",
    "open_connection",
    "open_read_connection",
    "open_write_connection",
    "reverse_geocode",
]
