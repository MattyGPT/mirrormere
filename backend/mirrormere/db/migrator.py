"""Forward-only SQLite migration runner with checksum verification and VACUUM INTO backup."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

from mirrormere.config import get_migrations_dir

_MIGRATION_FILE_RE = re.compile(r"^(\d+)_([a-zA-Z0-9_-]+)\.sql$")


class MigrationError(RuntimeError):
    """Base error raised when a migration fails."""


class MigrationChecksumError(MigrationError):
    """Raised when an already-applied migration file's SHA-256 checksum no longer matches."""


@dataclass(frozen=True, slots=True)
class MigrationFile:
    version: int
    name: str
    path: Path
    sql: str
    checksum_sha256: str


@dataclass(frozen=True, slots=True)
class MigrationResult:
    applied_versions: list[int]
    current_version: int
    backup_path: Path | None = None


def discover_migrations(migrations_dir: Path | None = None) -> list[MigrationFile]:
    """Discover and sort NNNN_name.sql migration files with SHA-256 checksums."""
    directory = Path(migrations_dir) if migrations_dir is not None else get_migrations_dir()
    if not directory.is_dir():
        raise MigrationError(f"Migrations directory does not exist: {directory}")

    found: list[MigrationFile] = []
    seen_versions: set[int] = set()
    for entry in sorted(directory.iterdir()):
        if not entry.is_file():
            continue
        match = _MIGRATION_FILE_RE.match(entry.name)
        if not match:
            continue
        version = int(match.group(1))
        name = match.group(2)
        if version in seen_versions:
            raise MigrationError(f"Duplicate migration version {version} in {directory}")
        seen_versions.add(version)
        raw = entry.read_bytes()
        checksum = hashlib.sha256(raw).hexdigest()
        found.append(
            MigrationFile(
                version=version,
                name=name,
                path=entry,
                sql=raw.decode("utf-8"),
                checksum_sha256=checksum,
            )
        )

    found.sort(key=lambda m: m.version)
    return found


def split_sql_statements(sql: str) -> list[str]:
    """Split a SQL script into individual statements, preserving triggers (BEGIN ... END;)."""
    statements: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(sql)
    in_single = False
    in_double = False
    in_line_comment = False
    in_block_comment = False
    trigger_depth = 0
    word_buf: list[str] = []

    def _flush_word() -> str:
        if not word_buf:
            return ""
        word = "".join(word_buf).upper()
        word_buf.clear()
        return word

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if in_line_comment:
            buf.append(ch)
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue

        if in_block_comment:
            buf.append(ch)
            if ch == "*" and nxt == "/":
                buf.append(nxt)
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue

        if in_single:
            buf.append(ch)
            if ch == "'" and nxt == "'":
                buf.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue

        if in_double:
            buf.append(ch)
            if ch == '"' and nxt == '"':
                buf.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue

        if ch == "-" and nxt == "-":
            _flush_word()
            in_line_comment = True
            buf.append(ch)
            buf.append(nxt)
            i += 2
            continue

        if ch == "/" and nxt == "*":
            _flush_word()
            in_block_comment = True
            buf.append(ch)
            buf.append(nxt)
            i += 2
            continue

        if ch == "'":
            _flush_word()
            in_single = True
            buf.append(ch)
            i += 1
            continue

        if ch == '"':
            _flush_word()
            in_double = True
            buf.append(ch)
            i += 1
            continue

        if ch.isalnum() or ch == "_":
            word_buf.append(ch)
            buf.append(ch)
            i += 1
            continue

        word = _flush_word()
        if word == "BEGIN":
            trigger_depth += 1
        elif word == "END" and trigger_depth > 0:
            trigger_depth -= 1

        buf.append(ch)
        if ch == ";" and trigger_depth == 0:
            stmt = "".join(buf).strip()
            buf.clear()
            if _has_executable_sql(stmt):
                statements.append(stmt)
        i += 1

    tail = "".join(buf).strip()
    if _has_executable_sql(tail):
        statements.append(tail)
    return statements


def _has_executable_sql(stmt: str) -> bool:
    """Return True if a SQL chunk contains anything other than comments and whitespace."""
    # Strip block comments and line comments to check if anything remains.
    cleaned = re.sub(r"/\*.*?\*/", "", stmt, flags=re.DOTALL)
    lines = [ln for ln in cleaned.splitlines() if not ln.lstrip().startswith("--")]
    return bool("".join(lines).strip())


def _schema_migrations_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone()
    return row is not None


def _get_applied_migrations(conn: sqlite3.Connection) -> dict[int, tuple[str, str]]:
    if not _schema_migrations_exists(conn):
        return {}
    rows = conn.execute(
        "SELECT version, name, checksum_sha256 FROM schema_migrations ORDER BY version ASC"
    ).fetchall()
    return {int(r["version"]): (str(r["name"]), str(r["checksum_sha256"])) for r in rows}


def _get_main_db_file(conn: sqlite3.Connection) -> Path | None:
    rows = conn.execute("PRAGMA database_list").fetchall()
    for row in rows:
        if row["name"] == "main" and row["file"]:
            return Path(row["file"])
    return None


def create_vacuum_backup(
    conn: sqlite3.Connection,
    backups_dir: Path,
    current_version: int,
) -> Path:
    """Create a non-destructive atomic VACUUM INTO backup before applying schema upgrades."""
    backups_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    backup_path = backups_dir / f"pre-migration-v{current_version:04d}-{ts}.db"
    escaped = str(backup_path).replace("'", "''")
    conn.execute(f"VACUUM INTO '{escaped}'")
    return backup_path


@contextmanager
def _migration_file_lock(db_file: Path | None) -> Iterator[None]:
    """Serialize cross-process migrations on file-backed SQLite databases."""
    if db_file is None or fcntl is None:
        yield
        return

    lock_path = db_file.parent / f"{db_file.name}.migrate.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def apply_migrations(
    conn: sqlite3.Connection,
    *,
    migrations_dir: Path | None = None,
    backups_dir: Path | None = None,
) -> MigrationResult:
    """Verify checksums of applied migrations, backup existing DB if upgrading, and apply pending SQL."""
    db_file = _get_main_db_file(conn)
    with _migration_file_lock(db_file):
        migrations = discover_migrations(migrations_dir)
        applied = _get_applied_migrations(conn)

        # Verify checksums of every previously applied migration.
        for mig in migrations:
            if mig.version in applied:
                applied_name, applied_checksum = applied[mig.version]
                if applied_checksum != mig.checksum_sha256:
                    raise MigrationChecksumError(
                        f"Migration {mig.version:04d}_{applied_name} checksum mismatch: "
                        f"expected {applied_checksum}, found {mig.checksum_sha256}"
                    )

        pending = [m for m in migrations if m.version not in applied]
        current_version = max(applied.keys(), default=0)

        if not pending:
            return MigrationResult(
                applied_versions=[],
                current_version=current_version,
                backup_path=None,
            )

        backup_path: Path | None = None
        if applied and db_file is not None:
            target_backups_dir = (
                backups_dir if backups_dir is not None else db_file.parent / "backups"
            )
            backup_path = create_vacuum_backup(conn, target_backups_dir, current_version)

        applied_now: list[int] = []
        for mig in pending:
            statements = split_sql_statements(mig.sql)
            manage_tx = not conn.in_transaction
            orig_fk = int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) if manage_tx else 0
            if manage_tx:
                if orig_fk:
                    conn.execute("PRAGMA foreign_keys = OFF")
                conn.execute("BEGIN IMMEDIATE")
            try:
                live_applied = _get_applied_migrations(conn)
                if mig.version in live_applied:
                    applied_name, applied_checksum = live_applied[mig.version]
                    if applied_checksum != mig.checksum_sha256:
                        raise MigrationChecksumError(
                            f"Migration {mig.version:04d}_{applied_name} checksum mismatch: "
                            f"expected {applied_checksum}, found {mig.checksum_sha256}"
                        )
                    if manage_tx and conn.in_transaction:
                        conn.execute("COMMIT")
                    current_version = max(current_version, mig.version)
                    continue

                for stmt in statements:
                    conn.execute(stmt)
                conn.execute(
                    """
                    INSERT INTO schema_migrations (version, name, checksum_sha256)
                    VALUES (?, ?, ?)
                    """,
                    (mig.version, mig.name, mig.checksum_sha256),
                )
                if manage_tx and orig_fk:
                    fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
                    if fk_violations:
                        raise MigrationError(
                            f"Migration {mig.version:04d}_{mig.name} introduced "
                            f"{len(fk_violations)} foreign key violation(s)"
                        )
                if manage_tx:
                    conn.execute("COMMIT")
                applied_now.append(mig.version)
                current_version = max(current_version, mig.version)
            except MigrationChecksumError:
                if manage_tx and conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            except MigrationError:
                if manage_tx and conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            except Exception as exc:
                if manage_tx and conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise MigrationError(
                    f"Failed applying migration {mig.version:04d}_{mig.name}: {exc}"
                ) from exc
            finally:
                if manage_tx and orig_fk:
                    conn.execute("PRAGMA foreign_keys = ON")

        return MigrationResult(
            applied_versions=applied_now,
            current_version=current_version,
            backup_path=backup_path,
        )
