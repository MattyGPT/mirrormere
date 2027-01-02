"""SQLite WAL connection helpers and sqlite-vec loader."""

from __future__ import annotations

import queue
import random
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from urllib.parse import quote

import sqlite_vec

DEFAULT_BUSY_TIMEOUT_MS = 15_000
DEFAULT_MMAP_SIZE_BYTES = 268_435_456  # 256 MiB safe default (2 GiB optional for large libraries)
DEFAULT_CACHE_SIZE_KIB = -65_536  # 64 MiB page cache
DEFAULT_MAX_READ_CONNS = 8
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
    """Thread-safe SQLite WAL helper providing a bounded read connection pool and serialized write transactions."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        load_vec: bool = True,
        busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
        mmap_size: int = DEFAULT_MMAP_SIZE_BYTES,
        max_read_conns: int = DEFAULT_MAX_READ_CONNS,
    ) -> None:
        self.db_path = db_path if str(db_path) == ":memory:" else Path(db_path).expanduser()
        self.load_vec = load_vec
        self.busy_timeout_ms = busy_timeout_ms
        self.mmap_size = mmap_size
        self.max_read_conns = max(1, int(max_read_conns))
        self._write_lock = threading.RLock()
        self._write_conn: sqlite3.Connection | None = None
        self._local = threading.local()
        self._pool_lock = threading.Lock()
        self._read_pool: queue.LifoQueue[sqlite3.Connection] = queue.LifoQueue(
            maxsize=self.max_read_conns
        )
        self._read_slots = threading.Semaphore(self.max_read_conns)
        self._all_read_conns: set[sqlite3.Connection] = set()
        self._pool_gen = 0

    @property
    def is_memory(self) -> bool:
        return str(self.db_path) == ":memory:"

    @property
    def open_read_conn_count(self) -> int:
        """Return the number of currently tracked read connections in the pool."""
        with self._pool_lock:
            return len(self._all_read_conns)

    def _get_write_conn(self) -> sqlite3.Connection:
        if self._write_conn is None:
            self._write_conn = open_write_connection(
                self.db_path,
                load_vec=self.load_vec,
                busy_timeout_ms=self.busy_timeout_ms,
                mmap_size=self.mmap_size,
            )
        return self._write_conn

    def _ensure_db_file_exists(self) -> None:
        if isinstance(self.db_path, Path) and not self.db_path.exists():
            with self._write_lock:
                if not self.db_path.exists():
                    self._get_write_conn()

    def _checkout_read_conn(self) -> tuple[sqlite3.Connection, int]:
        self._read_slots.acquire()
        try:
            with self._pool_lock:
                gen = self._pool_gen
                try:
                    conn = self._read_pool.get_nowait()
                    return conn, gen
                except queue.Empty:
                    pass

            self._ensure_db_file_exists()
            conn = open_read_connection(
                self.db_path,
                load_vec=self.load_vec,
                busy_timeout_ms=self.busy_timeout_ms,
                mmap_size=self.mmap_size,
            )
            with self._pool_lock:
                gen = self._pool_gen
                self._all_read_conns.add(conn)
            return conn, gen
        except BaseException:
            self._read_slots.release()
            raise

    def _checkin_read_conn(self, conn: sqlite3.Connection, gen: int) -> None:
        should_close = False
        try:
            with suppress(Exception):
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
            with self._pool_lock:
                if gen != self._pool_gen or conn not in self._all_read_conns:
                    self._all_read_conns.discard(conn)
                    should_close = True
                else:
                    try:
                        self._read_pool.put_nowait(conn)
                    except queue.Full:
                        self._all_read_conns.discard(conn)
                        should_close = True
            if should_close:
                with suppress(Exception):
                    conn.close()
        finally:
            self._read_slots.release()

    @contextmanager
    def read_conn(self) -> Iterator[sqlite3.Connection]:
        """Yield a pooled read-only connection (re-entrant per thread; shares writer only for :memory:)."""
        if self.is_memory:
            with self._write_lock:
                yield self._get_write_conn()
            return

        active: sqlite3.Connection | None = getattr(self._local, "active_read_conn", None)
        if active is not None:
            self._local.read_depth = int(getattr(self._local, "read_depth", 0)) + 1
            try:
                yield active
            finally:
                self._local.read_depth = max(0, int(getattr(self._local, "read_depth", 1)) - 1)
            return

        conn, gen = self._checkout_read_conn()
        self._local.active_read_conn = conn
        self._local.read_depth = 1
        try:
            yield conn
        finally:
            self._local.active_read_conn = None
            self._local.read_depth = 0
            self._checkin_read_conn(conn, gen)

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
        """Close the write connection and EVERY pooled read connection across all threads."""
        with self._write_lock:
            if self._write_conn is not None:
                self._write_conn.close()
                self._write_conn = None

        to_close: list[sqlite3.Connection] = []
        with self._pool_lock:
            self._pool_gen += 1
            while True:
                try:
                    conn = self._read_pool.get_nowait()
                except queue.Empty:
                    break
                self._all_read_conns.discard(conn)
                to_close.append(conn)
            if self._all_read_conns:
                to_close.extend(self._all_read_conns)
                self._all_read_conns.clear()

        for conn in to_close:
            with suppress(Exception):
                conn.close()

        self._local.active_read_conn = None
        self._local.read_depth = 0
