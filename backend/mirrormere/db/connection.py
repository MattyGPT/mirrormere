"""SQLite WAL connection helpers and sqlite-vec loader."""

from __future__ import annotations

import random
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

import sqlite_vec

DEFAULT_BUSY_TIMEOUT_MS = 15_000
DEFAULT_MMAP_SIZE_BYTES = 268_435_456  # 256 MiB safe default (2 GiB optional for large libraries)
DEFAULT_CACHE_SIZE_KIB = -65_536  # 64 MiB page cache
_WRITE_TX_RETRY_DELAYS_S: tuple[float, ...] = (0.05, 0.1, 0.2, 0.4)


def is_sqlite_lock_error(exc: BaseException) -> bool:
    """Return True if an exception is a transient SQLite lock/busy OperationalError."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _load_sqlite_vec(conn: sqlite3.Connection) -> None:
    conn.enable_load_extension(True)
    try:
        sqlite_vec.load(conn)
    finally:
        conn.enable_load_extension(False)


def open_connection(
    db_path: Path | str,
    *,
    read_only: bool = False,
    load_vec: bool = True,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    mmap_size: int = DEFAULT_MMAP_SIZE_BYTES,
    cache_size_kib: int = DEFAULT_CACHE_SIZE_KIB,
) -> sqlite3.Connection:
    """Open a configured SQLite connection with WAL, foreign keys, busy_timeout, and sqlite-vec."""
    is_memory = str(db_path) == ":memory:"
    if is_memory:
        conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    elif read_only:
        resolved = Path(db_path).expanduser().resolve()
        uri = f"file:{quote(str(resolved))}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, isolation_level=None, check_same_thread=False)
    else:
        resolved = Path(db_path).expanduser()
        resolved.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(resolved), isolation_level=None, check_same_thread=False)

    conn.row_factory = sqlite3.Row

    if load_vec:
        _load_sqlite_vec(conn)

    conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute(f"PRAGMA cache_size = {int(cache_size_kib)}")
    if not is_memory and mmap_size > 0:
        conn.execute(f"PRAGMA mmap_size = {int(mmap_size)}")

    if read_only:
        conn.execute("PRAGMA query_only = ON")
    else:
        if not is_memory:
            # SQLite can return SQLITE_BUSY immediately (ignoring busy_timeout) when
            # multiple processes transition a brand-new DB file to WAL mode simultaneously.
            for attempt in range(12):
                try:
                    conn.execute("PRAGMA journal_mode = WAL")
                    break
                except sqlite3.OperationalError as exc:
                    if not is_sqlite_lock_error(exc) or attempt == 11:
                        raise
                    time.sleep(min(0.25, 0.02 * (attempt + 1)) + random.uniform(0.0, 0.02))
            conn.execute("PRAGMA wal_autocheckpoint = 4000")
        conn.execute("PRAGMA synchronous = NORMAL")

    return conn


def open_read_connection(
    db_path: Path | str,
    *,
    load_vec: bool = True,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    mmap_size: int = DEFAULT_MMAP_SIZE_BYTES,
) -> sqlite3.Connection:
    """Open a read-only SQLite connection (query_only=ON, never blocks writers)."""
    return open_connection(
        db_path,
        read_only=True,
        load_vec=load_vec,
        busy_timeout_ms=busy_timeout_ms,
        mmap_size=mmap_size,
    )


def open_write_connection(
    db_path: Path | str,
    *,
    load_vec: bool = True,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    mmap_size: int = DEFAULT_MMAP_SIZE_BYTES,
) -> sqlite3.Connection:
    """Open a read-write WAL SQLite connection."""
    return open_connection(
        db_path,
        read_only=False,
        load_vec=load_vec,
        busy_timeout_ms=busy_timeout_ms,
        mmap_size=mmap_size,
    )


class Database:
    """Thread-safe SQLite WAL helper providing separate read connections and serialized write transactions."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        load_vec: bool = True,
        busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
        mmap_size: int = DEFAULT_MMAP_SIZE_BYTES,
    ) -> None:
        self.db_path = db_path if str(db_path) == ":memory:" else Path(db_path).expanduser()
        self.load_vec = load_vec
        self.busy_timeout_ms = busy_timeout_ms
        self.mmap_size = mmap_size
        self._write_lock = threading.RLock()
        self._write_conn: sqlite3.Connection | None = None
        self._local = threading.local()

    @property
    def is_memory(self) -> bool:
        return str(self.db_path) == ":memory:"

    def _get_write_conn(self) -> sqlite3.Connection:
        if self._write_conn is None:
            self._write_conn = open_write_connection(
                self.db_path,
                load_vec=self.load_vec,
                busy_timeout_ms=self.busy_timeout_ms,
                mmap_size=self.mmap_size,
            )
        return self._write_conn

    def _get_read_conn(self) -> sqlite3.Connection:
        if self.is_memory:
            return self._get_write_conn()
        conn: sqlite3.Connection | None = getattr(self._local, "read_conn", None)
        if conn is None:
            # Ensure file exists before opening mode=ro
            if isinstance(self.db_path, Path) and not self.db_path.exists():
                self._get_write_conn()
            conn = open_read_connection(
                self.db_path,
                load_vec=self.load_vec,
                busy_timeout_ms=self.busy_timeout_ms,
                mmap_size=self.mmap_size,
            )
            self._local.read_conn = conn
        return conn

    @contextmanager
    def read_conn(self) -> Iterator[sqlite3.Connection]:
        """Yield a thread-local read-only connection (shares writer only for :memory:)."""
        if self.is_memory:
            with self._write_lock:
                yield self._get_write_conn()
        else:
            yield self._get_read_conn()

    @property
    def last_write_lock_wait_ms(self) -> float:
        """Return the most recent write_tx() lock-acquisition wait time in ms for this thread."""
        return float(getattr(self._local, "last_write_lock_wait_ms", 0.0))

    @contextmanager
    def write_tx(self) -> Iterator[sqlite3.Connection]:
        """Execute a serialized BEGIN IMMEDIATE write transaction with automatic commit/rollback."""
        wait_start = time.perf_counter()
        with self._write_lock:
            conn = self._get_write_conn()
            in_nested = conn.in_transaction
            if not in_nested:
                for attempt in range(len(_WRITE_TX_RETRY_DELAYS_S) + 1):
                    try:
                        conn.execute("BEGIN IMMEDIATE")
                        break
                    except sqlite3.OperationalError as exc:
                        if not is_sqlite_lock_error(exc) or attempt >= len(_WRITE_TX_RETRY_DELAYS_S):
                            raise
                        delay = _WRITE_TX_RETRY_DELAYS_S[attempt] * random.uniform(0.75, 1.25)
                        time.sleep(delay)
                self._local.last_write_lock_wait_ms = (time.perf_counter() - wait_start) * 1000.0
            try:
                yield conn
            except Exception:
                if not in_nested and conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            else:
                if not in_nested and conn.in_transaction:
                    conn.execute("COMMIT")

    def migrate(
        self,
        *,
        migrations_dir: Path | None = None,
        backups_dir: Path | None = None,
    ):
        """Run pending schema migrations under the write lock (outside an open transaction)."""
        from mirrormere.db.migrator import apply_migrations

        with self._write_lock:
            conn = self._get_write_conn()
            return apply_migrations(
                conn,
                migrations_dir=migrations_dir,
                backups_dir=backups_dir,
            )

    def vacuum_into(self, dest_path: Path) -> Path:
        """Create an atomic online SQLite snapshot via VACUUM INTO under the write lock."""
        target = Path(dest_path).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            target.unlink()
        escaped = str(target).replace("'", "''")
        with self._write_lock:
            conn = self._get_write_conn()
            conn.execute(f"VACUUM INTO '{escaped}'")
        return target

    def run_maintenance_pragmas(self) -> dict[str, int]:
        """Execute PRAGMA optimize and PRAGMA wal_checkpoint(TRUNCATE) safely under write lock."""
        with self._write_lock:
            conn = self._get_write_conn()
            conn.execute("PRAGMA optimize")
            row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if row is None:
                return {"busy": 0, "log": 0, "checkpointed": 0}
            return {
                "busy": int(row[0]),
                "log": int(row[1]),
                "checkpointed": int(row[2]),
            }

    def close(self) -> None:
        """Close open write and current-thread read connections."""
        with self._write_lock:
            if self._write_conn is not None:
                self._write_conn.close()
                self._write_conn = None
        read_conn: sqlite3.Connection | None = getattr(self._local, "read_conn", None)
        if read_conn is not None:
            read_conn.close()
            self._local.read_conn = None
