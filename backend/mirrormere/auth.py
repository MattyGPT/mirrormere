"""Mirrormere Authentication & Remote Security Core.

Provides:
- Multi-user accounts (`admin` / `member`) with memory-hard `scrypt` password hashing
- RFC 6238 TOTP MFA with zero-dependency inline SVG QR enrollment (`pyotp` + `segno`)
  and hashed single-use recovery codes
- Phishing-resistant WebAuthn / FIDO2 Passkeys (`webauthn` 3.x) with discoverable credentials
- Rolling HttpOnly session cookies (SHA-256 hashed in SQLite)
- Revocable per-device Bearer API tokens (`mmt_*`, SHA-256 hashed in SQLite) for native mobile/CLI
- Sliding-window per-IP rate limiting for authentication endpoints
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import os
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pyotp
import segno
import webauthn
from cryptography.fernet import Fernet, InvalidToken
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from mirrormere.db.connection import Database
from mirrormere.secrets import TOTP_ENCRYPTION_KEY_NAME, get_secret, set_secret

SESSION_COOKIE_NAME = "mirrormere_session"
MFA_COOKIE_NAME = "mirrormere_mfa"
SESSION_TTL_DAYS = 30
MFA_PENDING_TTL_MINUTES = 10
CHALLENGE_TTL_SECONDS = 300
MIN_PASSWORD_LEN = 10

_SCRYPT_N = 2**15
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_SCRYPT_MAXMEM = 64 * 1024 * 1024
_TOTP_ENC_PREFIX = "enc:v1:"
STATELESS_SESSION_PREFIX = "mms1."
_PROCESS_EPHEMERAL_HMAC_SECRET = secrets.token_bytes(32)


def _resolve_shared_hmac_master_key(
    *,
    data_dir: Path | None = None,
    use_keyring: bool = True,
    allow_secret_store: bool = True,
) -> bytes | None:
    """Resolve shared HMAC secret across Home <-> OCI Standby (env secret -> TOTP key -> store)."""
    for env_name in ("MIRRORMERE_SESSION_SECRET", "MIRRORMERE_TOTP_KEY"):
        raw = os.environ.get(env_name, "").strip()
        if raw:
            return raw.encode("utf-8")

    if allow_secret_store:
        disable_kr = os.environ.get("MIRRORMERE_DISABLE_KEYRING", "").strip().lower() in (
            "1",
            "true",
            "yes",
        )
        stored = get_secret(
            TOTP_ENCRYPTION_KEY_NAME,
            data_dir=data_dir,
            use_keyring=use_keyring and not disable_kr,
        )
        if stored:
            return stored.strip().encode("utf-8")
    return None


def _get_stateless_session_signing_key(
    *,
    data_dir: Path | None = None,
    use_keyring: bool = True,
) -> bytes:
    """Return domain-separated HMAC-SHA256 signing key for stateless standby session cookies."""
    master = (
        _resolve_shared_hmac_master_key(
            data_dir=data_dir,
            use_keyring=use_keyring,
            allow_secret_store=True,
        )
        or _PROCESS_EPHEMERAL_HMAC_SECRET
    )
    return hmac.new(master, b"mirrormere:stateless-session:v1", hashlib.sha256).digest()


def derive_csrf_token(
    *,
    secret: str | bytes | None = None,
    read_only_mode: bool = False,
    data_dir: Path | None = None,
    use_keyring: bool = True,
) -> str | None:
    """Derive a deterministic HMAC CSRF token shared across Home <-> Standby failover.

    Returns None when no shared key (MIRRORMERE_CSRF_SECRET / MIRRORMERE_TOTP_KEY /
    standby TOTP secret store) is configured so local dev falls back to random tokens.
    """
    key_bytes: bytes | None = None
    if secret is not None:
        key_bytes = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
    else:
        env_csrf = os.environ.get("MIRRORMERE_CSRF_SECRET", "").strip()
        if env_csrf:
            key_bytes = env_csrf.encode("utf-8")
        else:
            key_bytes = _resolve_shared_hmac_master_key(
                data_dir=data_dir,
                use_keyring=use_keyring,
                allow_secret_store=read_only_mode,
            )
    if not key_bytes:
        return None
    digest = hmac.new(key_bytes, b"mirrormere:csrf-token:v1", hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _get_totp_fernet(*, create_if_missing: bool = False) -> Fernet | None:
    """Resolve Fernet cipher for TOTP secrets from MIRRORMERE_TOTP_KEY or secret store."""
    env_key = os.environ.get("MIRRORMERE_TOTP_KEY", "").strip()
    if env_key:
        return Fernet(env_key.encode("ascii"))

    disable_kr = os.environ.get("MIRRORMERE_DISABLE_KEYRING", "").strip().lower() in ("1", "true", "yes")
    stored = get_secret(TOTP_ENCRYPTION_KEY_NAME, use_keyring=not disable_kr)
    if stored:
        return Fernet(stored.strip().encode("ascii"))

    if not create_if_missing:
        return None

    fresh_key = Fernet.generate_key().decode("ascii")
    set_secret(TOTP_ENCRYPTION_KEY_NAME, fresh_key, use_keyring=not disable_kr)
    return Fernet(fresh_key.encode("ascii"))


def encrypt_totp_secret(plain_secret: str) -> str:
    """Encrypt a Base32 TOTP secret at rest using Fernet (`enc:v1:` prefix)."""
    cleaned = plain_secret.strip()
    if not cleaned or cleaned.startswith(_TOTP_ENC_PREFIX):
        return cleaned
    fernet = _get_totp_fernet(create_if_missing=True)
    assert fernet is not None
    token = fernet.encrypt(cleaned.encode("utf-8")).decode("ascii")
    return f"{_TOTP_ENC_PREFIX}{token}"


def decrypt_totp_secret(stored_value: str) -> str:
    """Decrypt a stored TOTP secret, transparently accepting legacy plaintext Base32."""
    cleaned = stored_value.strip()
    if not cleaned.startswith(_TOTP_ENC_PREFIX):
        return cleaned
    fernet = _get_totp_fernet(create_if_missing=False)
    if fernet is None:
        raise ValueError("MIRRORMERE_TOTP_KEY is required to decrypt TOTP secrets.")
    token = cleaned[len(_TOTP_ENC_PREFIX) :].encode("ascii")
    try:
        return fernet.decrypt(token).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Unable to decrypt stored TOTP secret with current key.") from exc


def migrate_plaintext_totp_secrets(db: Database) -> int:
    """Encrypt any legacy plaintext auth_users.totp_secret rows in place."""
    upgraded = 0
    with db.write_tx() as conn:
        ensure_auth_tables(conn)
        rows = conn.execute(
            "SELECT id, totp_secret FROM auth_users WHERE totp_secret IS NOT NULL AND totp_secret != ''"
        ).fetchall()
        for row in rows:
            raw = str(row["totp_secret"]).strip()
            if raw and not raw.startswith(_TOTP_ENC_PREFIX):
                enc = encrypt_totp_secret(raw)
                conn.execute("UPDATE auth_users SET totp_secret = ? WHERE id = ?", (enc, int(row["id"])))
                upgraded += 1
    return upgraded


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _utc_iso(dt: datetime | None = None) -> str:
    return (dt or _utc_now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def hash_token(raw_token: str) -> str:
    """Return SHA-256 hex digest of a session cookie, recovery code, or API token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def hash_password(password: str) -> str:
    """Hash a password using memory-hard scrypt (stdlib OpenSSL, cross-arch safe)."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        maxmem=_SCRYPT_MAXMEM,
        dklen=_SCRYPT_DKLEN,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    dk_b64 = base64.b64encode(dk).decode("ascii")
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt_b64}${dk_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Constant-time verification of a scrypt password hash."""
    try:
        parts = stored_hash.split("$")
        if len(parts) != 6 or parts[0] != "scrypt":
            return False
        n_val = int(parts[1])
        r_val = int(parts[2])
        p_val = int(parts[3])
        salt = base64.b64decode(parts[4])
        expected = base64.b64decode(parts[5])
        dk = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n_val,
            r=r_val,
            p=p_val,
            maxmem=_SCRYPT_MAXMEM,
            dklen=len(expected),
        )
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False


_AUTH_DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS auth_users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        display_name TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'member',
        password_hash TEXT NOT NULL,
        totp_secret TEXT,
        totp_enabled INTEGER NOT NULL DEFAULT 0,
        disabled INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS auth_passkeys (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
        credential_id TEXT NOT NULL UNIQUE,
        public_key BLOB NOT NULL,
        sign_count INTEGER NOT NULL DEFAULT 0,
        label TEXT NOT NULL DEFAULT 'Passkey',
        transports_json TEXT NOT NULL DEFAULT '[]',
        aaguid TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        last_used_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_auth_passkeys_user ON auth_passkeys(user_id)",
    """
    CREATE TABLE IF NOT EXISTS auth_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
        token_hash TEXT NOT NULL UNIQUE,
        mfa_verified INTEGER NOT NULL DEFAULT 1,
        user_agent TEXT NOT NULL DEFAULT '',
        created_ip TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        last_used_at TEXT,
        revoked_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id)",
    """
    CREATE TABLE IF NOT EXISTS auth_api_tokens (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        token_prefix TEXT NOT NULL,
        token_hash TEXT NOT NULL UNIQUE,
        scopes TEXT NOT NULL DEFAULT 'full',
        created_at TEXT NOT NULL,
        last_used_at TEXT,
        last_ip TEXT,
        revoked_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_auth_api_tokens_user ON auth_api_tokens(user_id)",
    """
    CREATE TABLE IF NOT EXISTS auth_recovery_codes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
        code_hash TEXT NOT NULL,
        used_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_auth_recovery_user ON auth_recovery_codes(user_id)",
)


def ensure_auth_tables(conn: sqlite3.Connection) -> None:
    """Idempotently ensure all Mirrormere authentication tables exist without breaking active transactions.

    Migration 0017 creates all five `auth_*` tables; when `auth_users` already exists,
    this returns immediately after a single read query and NEVER calls `executescript()`.
    """
    if (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='auth_users'"
        ).fetchone()
        is not None
    ):
        return
    for stmt in _AUTH_DDL_STATEMENTS:
        conn.execute(stmt)


TOKEN_LAST_USED_FLUSH_INTERVAL_SEC = 60.0
TOKEN_LAST_USED_MAX_ENTRIES = 4096

_TOKEN_USAGE_LOCK = threading.Lock()
_TOKEN_USAGE_PENDING: OrderedDict[tuple[str, int], tuple[str, str]] = OrderedDict()
_TOKEN_USAGE_LAST_FLUSHED: OrderedDict[tuple[str, int], float] = OrderedDict()
_TOKEN_FLUSH_THREADS: list[threading.Thread] = []


def _db_usage_key(db: Database) -> str:
    return f":memory:{id(db)}" if db.is_memory else str(db.db_path)


def clear_api_token_usage_cache() -> None:
    """Clear in-memory debounced API token usage tracking (for clean test isolation)."""
    with _TOKEN_USAGE_LOCK:
        _TOKEN_USAGE_PENDING.clear()
        _TOKEN_USAGE_LAST_FLUSHED.clear()


def _persist_token_usage_batch(db: Database, batch: list[tuple[str, str, int]]) -> int:
    if not batch:
        return 0
    try:
        with db.write_tx() as conn:
            conn.executemany(
                "UPDATE auth_api_tokens SET last_used_at = ?, last_ip = ? WHERE id = ?",
                batch,
            )
        return len(batch)
    except Exception:
        return 0


def _schedule_token_usage_flush(db: Database, batch: list[tuple[str, str, int]]) -> None:
    if not batch:
        return
    if db.is_memory:
        _persist_token_usage_batch(db, batch)
        return

    t = threading.Thread(
        target=_persist_token_usage_batch,
        args=(db, batch),
        name="mm-token-usage-flush",
        daemon=True,
    )
    with _TOKEN_USAGE_LOCK:
        _TOKEN_FLUSH_THREADS[:] = [th for th in _TOKEN_FLUSH_THREADS if th.is_alive()]
        _TOKEN_FLUSH_THREADS.append(t)
    t.start()


def wait_for_token_usage_flushes(timeout: float = 2.0) -> None:
    """Wait for any in-flight background token-usage flush threads to complete."""
    with _TOKEN_USAGE_LOCK:
        threads = list(_TOKEN_FLUSH_THREADS)
    deadline = time.monotonic() + max(0.0, float(timeout))
    for th in threads:
        remaining = max(0.0, deadline - time.monotonic())
        th.join(timeout=remaining)


def flush_api_token_usage(db: Database) -> int:
    """Synchronously flush any buffered API token last_used_at/last_ip updates for `db`."""
    db_key = _db_usage_key(db)
    now_mono = time.monotonic()
    batch: list[tuple[str, str, int]] = []
    with _TOKEN_USAGE_LOCK:
        for k in list(_TOKEN_USAGE_PENDING.keys()):
            if k[0] == db_key:
                ts_iso, ip_val = _TOKEN_USAGE_PENDING.pop(k)
                _TOKEN_USAGE_LAST_FLUSHED[k] = now_mono
                _TOKEN_USAGE_LAST_FLUSHED.move_to_end(k)
                batch.append((ts_iso, ip_val, k[1]))
    return _persist_token_usage_batch(db, batch)


def _record_api_token_usage(
    db: Database,
    token_id: int,
    *,
    now_iso: str,
    client_ip: str | None,
) -> None:
    """Debounce auth_api_tokens.last_used_at/last_ip writes to at most once per 60s off the hot path."""
    db_key = _db_usage_key(db)
    entry_key = (db_key, int(token_id))
    clean_ip = (client_ip or "")[:64]
    now_mono = time.monotonic()
    batch_to_flush: list[tuple[str, str, int]] | None = None

    with _TOKEN_USAGE_LOCK:
        _TOKEN_USAGE_PENDING[entry_key] = (now_iso, clean_ip)
        _TOKEN_USAGE_PENDING.move_to_end(entry_key)
        while len(_TOKEN_USAGE_PENDING) > TOKEN_LAST_USED_MAX_ENTRIES:
            _TOKEN_USAGE_PENDING.popitem(last=False)

        last_flushed = _TOKEN_USAGE_LAST_FLUSHED.get(entry_key)
        if last_flushed is None:
            _TOKEN_USAGE_LAST_FLUSHED[entry_key] = now_mono
            _TOKEN_USAGE_LAST_FLUSHED.move_to_end(entry_key)
            while len(_TOKEN_USAGE_LAST_FLUSHED) > TOKEN_LAST_USED_MAX_ENTRIES:
                _TOKEN_USAGE_LAST_FLUSHED.popitem(last=False)
        elif (now_mono - last_flushed) >= TOKEN_LAST_USED_FLUSH_INTERVAL_SEC:
            _TOKEN_USAGE_LAST_FLUSHED[entry_key] = now_mono
            _TOKEN_USAGE_LAST_FLUSHED.move_to_end(entry_key)
            batch_to_flush = []
            for k in list(_TOKEN_USAGE_PENDING.keys()):
                if k[0] == db_key:
                    ts_iso, ip_val = _TOKEN_USAGE_PENDING.pop(k)
                    _TOKEN_USAGE_LAST_FLUSHED[k] = now_mono
                    _TOKEN_USAGE_LAST_FLUSHED.move_to_end(k)
                    batch_to_flush.append((ts_iso, ip_val, k[1]))

    if batch_to_flush:
        _schedule_token_usage_flush(db, batch_to_flush)


@dataclass(slots=True)
class AuthenticatedPrincipal:
    user_id: int
    username: str
    display_name: str
    role: str
    auth_method: str  # "session" | "bearer_token" | "static_bearer" | "local"
    token_id: int | None = None
    scopes: str = "full"


class AuthRateLimiter:
    """Thread-safe bounded sliding-window per-key rate limiter with LRU/TTL eviction."""

    def __init__(
        self,
        *,
        max_attempts: int = 15,
        window_sec: float = 300.0,
        max_buckets: int = 10_000,
    ) -> None:
        self.max_attempts = max_attempts
        self.window_sec = window_sec
        self.max_buckets = max(1, int(max_buckets))
        self._lock = threading.Lock()
        self._buckets: OrderedDict[str, deque[float]] = OrderedDict()

    def _evict_locked(self, cutoff: float) -> None:
        """Prune expired buckets first, then evict oldest LRU entries to stay strictly bounded."""
        # Pass 1: evict expired buckets from oldest end (and full sweep if still over cap)
        expired_keys: list[str] = []
        for k, q in self._buckets.items():
            while q and q[0] <= cutoff:
                q.popleft()
            if not q:
                expired_keys.append(k)
        for k in expired_keys:
            self._buckets.pop(k, None)

        # Pass 2: if still at or above max_buckets, evict least-recently-used entries
        while len(self._buckets) >= self.max_buckets:
            self._buckets.popitem(last=False)

    def check_and_record(self, key: str) -> tuple[bool, int]:
        """Return (allowed, retry_after_sec)."""
        now = time.monotonic()
        cutoff = now - self.window_sec
        with self._lock:
            q = self._buckets.get(key)
            if q is None:
                if len(self._buckets) >= self.max_buckets:
                    self._evict_locked(cutoff)
                q = deque()
                self._buckets[key] = q
            else:
                self._buckets.move_to_end(key)
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.max_attempts:
                retry_after = max(1, int(self.window_sec - (now - q[0])))
                return False, retry_after
            q.append(now)
            return True, 0

    def reset(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)


class WebAuthnChallengeStore:
    """In-memory bounded TTL single-use challenge store for WebAuthn ceremonies."""

    def __init__(self, *, ttl_sec: float = CHALLENGE_TTL_SECONDS, max_entries: int = 4096) -> None:
        self.ttl_sec = ttl_sec
        self.max_entries = max(1, int(max_entries))
        self._lock = threading.Lock()
        self._items: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()

    def put(self, challenge_id: str, payload: dict[str, Any]) -> None:
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            while len(self._items) >= self.max_entries:
                self._items.popitem(last=False)
            self._items[challenge_id] = (now + self.ttl_sec, payload)

    def pop(self, challenge_id: str) -> dict[str, Any] | None:
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            entry = self._items.pop(challenge_id, None)
            if entry is None:
                return None
            exp, payload = entry
            return payload if exp >= now else None

    def _prune_locked(self, now: float) -> None:
        expired = [k for k, (exp, _) in self._items.items() if exp < now]
        for k in expired:
            self._items.pop(k, None)


def count_users(db: Database) -> int:
    with db.read_conn() as conn:
        try:
            row = conn.execute("SELECT COUNT(*) AS c FROM auth_users WHERE disabled = 0").fetchone()
            return int(row["c"]) if row else 0
        except sqlite3.OperationalError:
            return 0


def count_passkeys(db: Database, user_id: int | None = None) -> int:
    with db.read_conn() as conn:
        try:
            if user_id is None:
                row = conn.execute(
                    """
                    SELECT COUNT(*) AS c
                    FROM auth_passkeys p
                    JOIN auth_users u ON u.id = p.user_id
                    WHERE u.disabled = 0
                    """
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) AS c FROM auth_passkeys WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
            return int(row["c"]) if row else 0
        except sqlite3.OperationalError:
            return 0


def get_user_summary(conn: sqlite3.Connection, user_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT id, username, display_name, role, totp_enabled, disabled, created_at
        FROM auth_users
        WHERE id = ?
        """,
        (user_id,),
    ).fetchone()
    if row is None or int(row["disabled"]) != 0:
        return None
    pk_row = conn.execute(
        "SELECT COUNT(*) AS c FROM auth_passkeys WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    return {
        "id": int(row["id"]),
        "username": str(row["username"]),
        "display_name": str(row["display_name"]),
        "role": str(row["role"]),
        "totp_enabled": bool(row["totp_enabled"]),
        "passkey_count": int(pk_row["c"]) if pk_row else 0,
        "created_at": str(row["created_at"]),
    }


def list_users(db: Database) -> list[dict[str, Any]]:
    with db.write_tx() as conn:
        ensure_auth_tables(conn)
        rows = conn.execute(
            """
            SELECT u.id, u.username, u.display_name, u.role, u.totp_enabled, u.disabled, u.created_at,
                   (SELECT COUNT(*) FROM auth_passkeys p WHERE p.user_id = u.id) AS passkey_count
            FROM auth_users u
            WHERE u.disabled = 0
            ORDER BY u.id ASC
            """
        ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "username": str(r["username"]),
            "display_name": str(r["display_name"]),
            "role": str(r["role"]),
            "totp_enabled": bool(r["totp_enabled"]),
            "passkey_count": int(r["passkey_count"]),
            "created_at": str(r["created_at"]),
        }
        for r in rows
    ]


def create_user(
    db: Database,
    *,
    username: str,
    display_name: str,
    password: str,
    role: str = "member",
) -> dict[str, Any]:
    clean_user = username.strip().lower()
    clean_display = display_name.strip() or clean_user
    if not clean_user or len(clean_user) < 2 or len(clean_user) > 48:
        raise ValueError("Username must be between 2 and 48 characters.")
    if not all(ch.isalnum() or ch in ("_", "-", ".", "@") for ch in clean_user):
        raise ValueError("Username contains unsupported characters.")
    if len(password) < MIN_PASSWORD_LEN:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LEN} characters.")
    if role not in ("admin", "member"):
        raise ValueError("Role must be 'admin' or 'member'.")

    pw_hash = hash_password(password)
    now_iso = _utc_iso()
    with db.write_tx() as conn:
        ensure_auth_tables(conn)
        existing = conn.execute(
            "SELECT id FROM auth_users WHERE LOWER(username) = LOWER(?)",
            (clean_user,),
        ).fetchone()
        if existing is not None:
            raise ValueError(f"User '{clean_user}' already exists.")
        cur = conn.execute(
            """
            INSERT INTO auth_users (username, display_name, role, password_hash, totp_enabled, disabled, created_at)
            VALUES (?, ?, ?, ?, 0, 0, ?)
            RETURNING id
            """,
            (clean_user, clean_display, role, pw_hash, now_iso),
        )
        uid = int(cur.fetchone()["id"])
        summary = get_user_summary(conn, uid)
    assert summary is not None
    return summary


def delete_user(db: Database, user_id: int) -> bool:
    with db.write_tx() as conn:
        ensure_auth_tables(conn)
        row = conn.execute(
            "SELECT id, role FROM auth_users WHERE id = ? AND disabled = 0",
            (user_id,),
        ).fetchone()
        if row is None:
            return False
        if row["role"] == "admin":
            admins = conn.execute(
                "SELECT COUNT(*) AS c FROM auth_users WHERE role = 'admin' AND disabled = 0"
            ).fetchone()
            if int(admins["c"]) <= 1:
                raise ValueError("Cannot delete the last admin account.")
        conn.execute("DELETE FROM auth_users WHERE id = ?", (user_id,))
        return True


def authenticate_password(
    db: Database,
    username: str,
    password: str,
    *,
    read_only_db: bool = False,
) -> dict[str, Any] | None:
    """Verify username & password; return user dict including totp_enabled or None."""
    clean = username.strip()
    if not clean or not password:
        return None
    row: sqlite3.Row | None = None
    try:
        with db.read_conn() as conn:
            row = conn.execute(
                """
                SELECT id, username, display_name, role, password_hash, totp_enabled, disabled
                FROM auth_users
                WHERE LOWER(username) = LOWER(?)
                """,
                (clean,),
            ).fetchone()
    except sqlite3.OperationalError:
        if read_only_db:
            row = None
        else:
            with db.write_tx() as conn:
                ensure_auth_tables(conn)
                row = conn.execute(
                    """
                    SELECT id, username, display_name, role, password_hash, totp_enabled, disabled
                    FROM auth_users
                    WHERE LOWER(username) = LOWER(?)
                    """,
                    (clean,),
                ).fetchone()
    if row is None or int(row["disabled"]) != 0:
        # Constant-time dummy work to blunt timing enumeration
        verify_password(password, hash_password("dummy-timing-guard-string"))
        return None
    if not verify_password(password, str(row["password_hash"])):
        return None
    return {
        "id": int(row["id"]),
        "username": str(row["username"]),
        "display_name": str(row["display_name"]),
        "role": str(row["role"]),
        "totp_enabled": bool(row["totp_enabled"]),
    }


def create_stateless_session_token(
    *,
    user_id: int,
    username: str,
    mfa_verified: bool,
    ttl_minutes: int | None = None,
    data_dir: Path | None = None,
    use_keyring: bool = True,
) -> tuple[str, str]:
    """Create an HMAC-SHA256 signed stateless session cookie token (zero DB writes for read-only standby)."""
    now = _utc_now()
    if ttl_minutes is not None:
        exp = now + timedelta(minutes=ttl_minutes)
    elif mfa_verified:
        exp = now + timedelta(days=SESSION_TTL_DAYS)
    else:
        exp = now + timedelta(minutes=MFA_PENDING_TTL_MINUTES)

    payload_obj = {
        "uid": int(user_id),
        "u": str(username).strip().lower(),
        "mfa": 1 if mfa_verified else 0,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    payload_bytes = json.dumps(payload_obj, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(payload_bytes).rstrip(b"=").decode("ascii")
    signing_input = f"{STATELESS_SESSION_PREFIX}{payload_b64}".encode("ascii")
    sig = hmac.new(
        _get_stateless_session_signing_key(data_dir=data_dir, use_keyring=use_keyring),
        signing_input,
        hashlib.sha256,
    ).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
    return f"{STATELESS_SESSION_PREFIX}{payload_b64}.{sig_b64}", _utc_iso(exp)


def verify_stateless_session_token(
    db: Database,
    raw_token: str | None,
    *,
    require_mfa_verified: bool = True,
    data_dir: Path | None = None,
    use_keyring: bool = True,
) -> AuthenticatedPrincipal | None:
    """Validate an HMAC-signed stateless standby session cookie against read-only auth_users."""
    if not raw_token:
        return None
    cleaned = raw_token.strip()
    if not cleaned.startswith(STATELESS_SESSION_PREFIX):
        return None
    parts = cleaned.split(".")
    if len(parts) != 3 or parts[0] != "mms1" or not parts[1] or not parts[2]:
        return None
    payload_b64, sig_b64 = parts[1], parts[2]
    signing_input = f"{STATELESS_SESSION_PREFIX}{payload_b64}".encode("ascii")
    expected_sig = hmac.new(
        _get_stateless_session_signing_key(data_dir=data_dir, use_keyring=use_keyring),
        signing_input,
        hashlib.sha256,
    ).digest()
    try:
        padded_sig = sig_b64 + "=" * (-len(sig_b64) % 4)
        provided_sig = base64.urlsafe_b64decode(padded_sig.encode("ascii"))
    except Exception:
        return None
    if not hmac.compare_digest(provided_sig, expected_sig):
        return None

    try:
        padded_payload = payload_b64 + "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded_payload.encode("ascii")).decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        uid = int(payload["uid"])
        claimed_user = str(payload["u"]).strip().lower()
        mfa_flag = int(payload.get("mfa", 0))
        exp_ts = int(payload["exp"])
    except Exception:
        return None

    if exp_ts <= int(_utc_now().timestamp()):
        return None
    if require_mfa_verified and mfa_flag != 1:
        return None

    try:
        with db.read_conn() as conn:
            row = conn.execute(
                """
                SELECT id, username, display_name, role, disabled
                FROM auth_users
                WHERE id = ?
                """,
                (uid,),
            ).fetchone()
    except sqlite3.OperationalError:
        return None

    if row is None or int(row["disabled"]) != 0:
        return None
    if str(row["username"]).strip().lower() != claimed_user:
        return None

    return AuthenticatedPrincipal(
        user_id=int(row["id"]),
        username=str(row["username"]),
        display_name=str(row["display_name"]),
        role=str(row["role"]),
        auth_method="session",
    )


def create_session(
    db: Database,
    *,
    user_id: int,
    mfa_verified: bool,
    user_agent: str = "",
    created_ip: str = "",
    ttl_minutes: int | None = None,
) -> tuple[str, str]:
    """Create a session row and return (raw_token, expires_at_iso)."""
    raw = secrets.token_urlsafe(32)
    t_hash = hash_token(raw)
    now = _utc_now()
    if ttl_minutes is not None:
        exp = now + timedelta(minutes=ttl_minutes)
    elif mfa_verified:
        exp = now + timedelta(days=SESSION_TTL_DAYS)
    else:
        exp = now + timedelta(minutes=MFA_PENDING_TTL_MINUTES)

    with db.write_tx() as conn:
        ensure_auth_tables(conn)
        conn.execute(
            """
            INSERT INTO auth_sessions (
                user_id, token_hash, mfa_verified, user_agent, created_ip,
                created_at, expires_at, last_used_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                t_hash,
                1 if mfa_verified else 0,
                user_agent[:240],
                created_ip[:64],
                _utc_iso(now),
                _utc_iso(exp),
                _utc_iso(now),
            ),
        )
    return raw, _utc_iso(exp)


def verify_session_token(
    db: Database,
    raw_token: str | None,
    *,
    require_mfa_verified: bool = True,
    data_dir: Path | None = None,
    use_keyring: bool = True,
) -> AuthenticatedPrincipal | None:
    """Validate a stateful DB session cookie or stateless HMAC standby cookie."""
    if not raw_token or len(raw_token) < 16:
        return None
    cleaned = raw_token.strip()
    if cleaned.startswith(STATELESS_SESSION_PREFIX):
        return verify_stateless_session_token(
            db,
            cleaned,
            require_mfa_verified=require_mfa_verified,
            data_dir=data_dir,
            use_keyring=use_keyring,
        )
    t_hash = hash_token(cleaned)
    now_iso = _utc_iso()
    try:
        with db.read_conn() as conn:
            row = conn.execute(
                """
                SELECT s.id, s.user_id, s.mfa_verified, s.expires_at, s.revoked_at,
                       u.username, u.display_name, u.role, u.disabled
                FROM auth_sessions s
                JOIN auth_users u ON u.id = s.user_id
                WHERE s.token_hash = ?
                """,
                (t_hash,),
            ).fetchone()
    except sqlite3.OperationalError:
        return None

    if row is None:
        return None
    if row["revoked_at"] is not None or int(row["disabled"]) != 0:
        return None
    if str(row["expires_at"]) <= now_iso:
        return None
    if require_mfa_verified and int(row["mfa_verified"]) != 1:
        return None

    return AuthenticatedPrincipal(
        user_id=int(row["user_id"]),
        username=str(row["username"]),
        display_name=str(row["display_name"]),
        role=str(row["role"]),
        auth_method="session",
    )


def revoke_session_token(
    db: Database,
    raw_token: str | None,
    *,
    read_only_db: bool = False,
) -> None:
    if not raw_token or read_only_db:
        return
    cleaned = raw_token.strip()
    if cleaned.startswith(STATELESS_SESSION_PREFIX):
        return
    t_hash = hash_token(cleaned)
    with db.write_tx() as conn:
        ensure_auth_tables(conn)
        conn.execute(
            "UPDATE auth_sessions SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
            (_utc_iso(), t_hash),
        )


def start_totp_enrollment(db: Database, user_id: int, issuer: str = "Mirrormere") -> dict[str, Any]:
    """Generate a fresh TOTP secret and inline SVG QR code (not enabled until confirmed)."""
    secret = pyotp.random_base32()
    with db.write_tx() as conn:
        ensure_auth_tables(conn)
        row = conn.execute(
            "SELECT username FROM auth_users WHERE id = ? AND disabled = 0",
            (user_id,),
        ).fetchone()
        if row is None:
            raise ValueError("User not found.")
        username = str(row["username"])
        conn.execute(
            "UPDATE auth_users SET totp_secret = ? WHERE id = ?",
            (encrypt_totp_secret(secret), user_id),
        )
    uri = pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name=issuer)
    qr = segno.make(uri, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=5, border=2, dark="#11121a", light="#ffffff")
    svg_data_uri = "data:image/svg+xml;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    return {
        "secret": secret,
        "otpauth_uri": uri,
        "qr_svg_data_uri": svg_data_uri,
    }


def _generate_recovery_codes(conn: sqlite3.Connection, user_id: int, count: int = 8) -> list[str]:
    conn.execute("DELETE FROM auth_recovery_codes WHERE user_id = ?", (user_id,))
    plain_codes: list[str] = []
    for _ in range(count):
        raw = secrets.token_hex(4).upper()
        formatted = f"{raw[:4]}-{raw[4:]}"
        plain_codes.append(formatted)
        conn.execute(
            "INSERT INTO auth_recovery_codes (user_id, code_hash) VALUES (?, ?)",
            (user_id, hash_token(formatted)),
        )
    return plain_codes


def confirm_totp_enrollment(db: Database, user_id: int, code: str) -> list[str]:
    """Verify first 6-digit TOTP code, enable MFA on the account, and return 8 recovery codes."""
    clean_code = "".join(ch for ch in code if ch.isdigit())
    with db.write_tx() as conn:
        ensure_auth_tables(conn)
        row = conn.execute(
            "SELECT totp_secret FROM auth_users WHERE id = ? AND disabled = 0",
            (user_id,),
        ).fetchone()
        if row is None or not row["totp_secret"]:
            raise ValueError("TOTP enrollment has not been started.")
        totp = pyotp.TOTP(decrypt_totp_secret(str(row["totp_secret"])))
        if not totp.verify(clean_code, valid_window=1):
            raise ValueError("Invalid 6-digit authenticator code.")
        conn.execute("UPDATE auth_users SET totp_enabled = 1 WHERE id = ?", (user_id,))
        codes = _generate_recovery_codes(conn, user_id, count=8)
    return codes


def verify_totp_or_recovery(
    db: Database,
    user_id: int,
    code: str,
    *,
    read_only_db: bool = False,
) -> bool:
    """Verify either a 6-digit TOTP code or a single-use recovery code (marks recovery code used)."""
    raw = code.strip().upper()
    digits = "".join(ch for ch in raw if ch.isdigit())

    # Fast read-only path for 6-digit TOTP verification (safe on read-only OCI standby)
    try:
        with db.read_conn() as conn:
            row = conn.execute(
                "SELECT totp_secret, totp_enabled FROM auth_users WHERE id = ? AND disabled = 0",
                (user_id,),
            ).fetchone()
    except sqlite3.OperationalError:
        row = None

    if row is None:
        return False
    if row["totp_secret"] and len(digits) == 6:
        try:
            plain_totp = decrypt_totp_secret(str(row["totp_secret"]))
        except ValueError:
            plain_totp = ""
        if plain_totp and pyotp.TOTP(plain_totp).verify(digits, valid_window=1):
            return True

    # Single-use recovery codes require marking used_at atomically; refuse on read-only standby
    if read_only_db:
        return False

    with db.write_tx() as conn:
        ensure_auth_tables(conn)
        # Fallback: single-use recovery code (XXXX-XXXX)
        normalized = raw.replace(" ", "")
        if len(normalized) == 8 and "-" not in normalized:
            normalized = f"{normalized[:4]}-{normalized[4:]}"
        rec = conn.execute(
            """
            SELECT id FROM auth_recovery_codes
            WHERE user_id = ? AND code_hash = ? AND used_at IS NULL
            """,
            (user_id, hash_token(normalized)),
        ).fetchone()
        if rec is not None:
            conn.execute(
                "UPDATE auth_recovery_codes SET used_at = ? WHERE id = ?",
                (_utc_iso(), int(rec["id"])),
            )
            return True
    return False


def disable_totp(db: Database, user_id: int, *, password: str | None = None, code: str | None = None) -> None:
    """Disable TOTP MFA after verifying password or current TOTP code."""
    with db.write_tx() as conn:
        ensure_auth_tables(conn)
        row = conn.execute(
            "SELECT password_hash, totp_secret FROM auth_users WHERE id = ? AND disabled = 0",
            (user_id,),
        ).fetchone()
        if row is None:
            raise ValueError("User not found.")
        ok = False
        if password and verify_password(password, str(row["password_hash"])):
            ok = True
        elif code and row["totp_secret"]:
            digits = "".join(ch for ch in code if ch.isdigit())
            plain_totp = decrypt_totp_secret(str(row["totp_secret"]))
            if len(digits) == 6 and pyotp.TOTP(plain_totp).verify(digits, valid_window=1):
                ok = True
        if not ok:
            raise ValueError("Provide a valid password or 6-digit authenticator code to disable MFA.")
        conn.execute(
            "UPDATE auth_users SET totp_enabled = 0, totp_secret = NULL WHERE id = ?",
            (user_id,),
        )
        conn.execute("DELETE FROM auth_recovery_codes WHERE user_id = ?", (user_id,))


def create_api_token(
    db: Database,
    *,
    user_id: int,
    name: str,
    scopes: str = "full",
) -> dict[str, Any]:
    """Issue a new revocable per-device API Bearer token (`mmt_*`), returning raw token ONCE."""
    clean_name = name.strip()
    if not clean_name or len(clean_name) > 80:
        raise ValueError("Device token name must be between 1 and 80 characters.")
    if scopes not in ("full", "read"):
        raise ValueError("Scopes must be 'full' or 'read'.")
    raw = "mmt_" + secrets.token_urlsafe(32)
    prefix = raw[:12]
    now_iso = _utc_iso()
    with db.write_tx() as conn:
        ensure_auth_tables(conn)
        cur = conn.execute(
            """
            INSERT INTO auth_api_tokens (user_id, name, token_prefix, token_hash, scopes, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (user_id, clean_name, prefix, hash_token(raw), scopes, now_iso),
        )
        tid = int(cur.fetchone()["id"])
    return {
        "id": tid,
        "name": clean_name,
        "token_prefix": prefix,
        "token": raw,
        "scopes": scopes,
        "created_at": now_iso,
    }


def list_api_tokens(db: Database, user_id: int) -> list[dict[str, Any]]:
    query = """
        SELECT id, name, token_prefix, scopes, created_at, last_used_at, last_ip, revoked_at
        FROM auth_api_tokens
        WHERE user_id = ?
        ORDER BY revoked_at IS NOT NULL ASC, id DESC
    """
    try:
        with db.read_conn() as conn:
            rows = conn.execute(query, (user_id,)).fetchall()
    except sqlite3.OperationalError:
        with db.write_tx() as conn:
            ensure_auth_tables(conn)
            rows = conn.execute(query, (user_id,)).fetchall()

    db_key = _db_usage_key(db)
    with _TOKEN_USAGE_LOCK:
        pending_overlay = {
            k[1]: v for k, v in _TOKEN_USAGE_PENDING.items() if k[0] == db_key
        }

    items: list[dict[str, Any]] = []
    for r in rows:
        tid = int(r["id"])
        last_used_at = r["last_used_at"]
        last_ip = r["last_ip"]
        pending = pending_overlay.get(tid)
        if pending is not None and (last_used_at is None or pending[0] >= str(last_used_at)):
            last_used_at, last_ip = pending
        items.append(
            {
                "id": tid,
                "name": str(r["name"]),
                "token_prefix": str(r["token_prefix"]),
                "scopes": str(r["scopes"]),
                "created_at": str(r["created_at"]),
                "last_used_at": last_used_at,
                "last_ip": last_ip,
                "revoked": r["revoked_at"] is not None,
            }
        )
    return items


def revoke_api_token(db: Database, *, token_id: int, user_id: int, is_admin: bool = False) -> bool:
    with db.write_tx() as conn:
        ensure_auth_tables(conn)
        if is_admin:
            cur = conn.execute(
                "UPDATE auth_api_tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (_utc_iso(), token_id),
            )
        else:
            cur = conn.execute(
                "UPDATE auth_api_tokens SET revoked_at = ? WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
                (_utc_iso(), token_id, user_id),
            )
        return cur.rowcount > 0


def verify_api_bearer_token(
    db: Database,
    raw_token: str | None,
    *,
    client_ip: str | None = None,
    read_only_db: bool = False,
) -> AuthenticatedPrincipal | None:
    """Validate a revocable `mmt_*` per-device API Bearer token."""
    if not raw_token or len(raw_token) < 20:
        return None
    t_hash = hash_token(raw_token.strip())
    try:
        with db.read_conn() as conn:
            row = conn.execute(
                """
                SELECT t.id, t.user_id, t.scopes, t.revoked_at,
                       u.username, u.display_name, u.role, u.disabled
                FROM auth_api_tokens t
                JOIN auth_users u ON u.id = t.user_id
                WHERE t.token_hash = ?
                """,
                (t_hash,),
            ).fetchone()
    except sqlite3.OperationalError:
        return None

    if row is None or row["revoked_at"] is not None or int(row["disabled"]) != 0:
        return None

    if not read_only_db:
        _record_api_token_usage(
            db,
            int(row["id"]),
            now_iso=_utc_iso(),
            client_ip=client_ip,
        )

    return AuthenticatedPrincipal(
        user_id=int(row["user_id"]),
        username=str(row["username"]),
        display_name=str(row["display_name"]),
        role=str(row["role"]),
        auth_method="bearer_token",
        token_id=int(row["id"]),
        scopes=str(row["scopes"]),
    )


# ---------------------------------------------------------------------------
# WebAuthn / Passkey Helpers
# ---------------------------------------------------------------------------

def begin_passkey_registration(
    db: Database,
    challenge_store: WebAuthnChallengeStore,
    *,
    user_id: int,
    rp_id: str,
    rp_name: str = "Mirrormere",
) -> tuple[str, dict[str, Any]]:
    with db.write_tx() as conn:
        ensure_auth_tables(conn)
        u = conn.execute(
            "SELECT id, username, display_name FROM auth_users WHERE id = ? AND disabled = 0",
            (user_id,),
        ).fetchone()
        if u is None:
            raise ValueError("User not found.")
        existing_rows = conn.execute(
            "SELECT credential_id FROM auth_passkeys WHERE user_id = ?",
            (user_id,),
        ).fetchall()

    exclude = [
        PublicKeyCredentialDescriptor(id=base64url_to_bytes(str(r["credential_id"])))
        for r in existing_rows
    ]
    options = webauthn.generate_registration_options(
        rp_id=rp_id,
        rp_name=rp_name,
        user_id=str(u["id"]).encode("utf-8"),
        user_name=str(u["username"]),
        user_display_name=str(u["display_name"]),
        exclude_credentials=exclude,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.PREFERRED,
        ),
    )
    challenge_id = secrets.token_urlsafe(24)
    challenge_store.put(
        challenge_id,
        {
            "kind": "register",
            "user_id": int(u["id"]),
            "rp_id": rp_id,
            "challenge": options.challenge,
        },
    )
    return challenge_id, json.loads(webauthn.options_to_json(options))


def finish_passkey_registration(
    db: Database,
    challenge_store: WebAuthnChallengeStore,
    *,
    challenge_id: str,
    user_id: int,
    credential: dict[str, Any],
    expected_origins: list[str],
    label: str = "Passkey",
) -> dict[str, Any]:
    state = challenge_store.pop(challenge_id)
    if state is None or state.get("kind") != "register" or state.get("user_id") != user_id:
        raise ValueError("Passkey registration challenge expired or invalid.")

    verification = webauthn.verify_registration_response(
        credential=credential,
        expected_challenge=state["challenge"],
        expected_rp_id=state["rp_id"],
        expected_origin=expected_origins,
        require_user_verification=False,
    )
    cred_id_b64 = bytes_to_base64url(verification.credential_id)
    transports = credential.get("response", {}).get("transports") or []
    clean_label = label.strip()[:80] or "Passkey"
    now_iso = _utc_iso()
    with db.write_tx() as conn:
        ensure_auth_tables(conn)
        cur = conn.execute(
            """
            INSERT INTO auth_passkeys (
                user_id, credential_id, public_key, sign_count, label, transports_json, aaguid, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                user_id,
                cred_id_b64,
                verification.credential_public_key,
                int(verification.sign_count),
                clean_label,
                json.dumps(transports),
                str(verification.aaguid or ""),
                now_iso,
            ),
        )
        pk_id = int(cur.fetchone()["id"])
    return {
        "id": pk_id,
        "label": clean_label,
        "credential_id": cred_id_b64,
        "created_at": now_iso,
        "last_used_at": None,
    }


def begin_passkey_authentication(
    db: Database,
    challenge_store: WebAuthnChallengeStore,
    *,
    rp_id: str,
    username: str | None = None,
) -> tuple[str, dict[str, Any]]:
    allow_creds: list[PublicKeyCredentialDescriptor] | None = None
    if username and username.strip():
        with db.read_conn() as conn:
            try:
                rows = conn.execute(
                    """
                    SELECT p.credential_id
                    FROM auth_passkeys p
                    JOIN auth_users u ON u.id = p.user_id
                    WHERE LOWER(u.username) = LOWER(?) AND u.disabled = 0
                    """,
                    (username.strip(),),
                ).fetchall()
                if rows:
                    allow_creds = [
                        PublicKeyCredentialDescriptor(id=base64url_to_bytes(str(r["credential_id"])))
                        for r in rows
                    ]
            except sqlite3.OperationalError:
                pass

    options = webauthn.generate_authentication_options(
        rp_id=rp_id,
        allow_credentials=allow_creds,
        user_verification=UserVerificationRequirement.PREFERRED,
    )
    challenge_id = secrets.token_urlsafe(24)
    challenge_store.put(
        challenge_id,
        {
            "kind": "authenticate",
            "rp_id": rp_id,
            "challenge": options.challenge,
        },
    )
    return challenge_id, json.loads(webauthn.options_to_json(options))


def finish_passkey_authentication(
    db: Database,
    challenge_store: WebAuthnChallengeStore,
    *,
    challenge_id: str,
    credential: dict[str, Any],
    expected_origins: list[str],
    read_only_db: bool = False,
) -> dict[str, Any]:
    state = challenge_store.pop(challenge_id)
    if state is None or state.get("kind") != "authenticate":
        raise ValueError("Passkey login challenge expired or invalid.")

    raw_id = str(credential.get("id") or credential.get("rawId") or "").strip()
    if not raw_id:
        raise ValueError("Missing credential id.")

    with db.read_conn() as conn:
        row = conn.execute(
            """
            SELECT p.id AS pk_id, p.user_id, p.public_key, p.sign_count,
                   u.username, u.display_name, u.role, u.disabled
            FROM auth_passkeys p
            JOIN auth_users u ON u.id = p.user_id
            WHERE p.credential_id = ?
            """,
            (raw_id,),
        ).fetchone()
    if row is None or int(row["disabled"]) != 0:
        raise ValueError("Passkey not recognized.")

    verification = webauthn.verify_authentication_response(
        credential=credential,
        expected_challenge=state["challenge"],
        expected_rp_id=state["rp_id"],
        expected_origin=expected_origins,
        credential_public_key=bytes(row["public_key"]),
        credential_current_sign_count=int(row["sign_count"]),
        require_user_verification=False,
    )

    if not read_only_db:
        try:
            with db.write_tx() as conn:
                conn.execute(
                    "UPDATE auth_passkeys SET sign_count = ?, last_used_at = ? WHERE id = ?",
                    (int(verification.new_sign_count), _utc_iso(), int(row["pk_id"])),
                )
        except Exception:
            pass

    return {
        "id": int(row["user_id"]),
        "username": str(row["username"]),
        "display_name": str(row["display_name"]),
        "role": str(row["role"]),
    }


def list_passkeys(db: Database, user_id: int) -> list[dict[str, Any]]:
    with db.write_tx() as conn:
        ensure_auth_tables(conn)
        rows = conn.execute(
            """
            SELECT id, label, credential_id, created_at, last_used_at
            FROM auth_passkeys
            WHERE user_id = ?
            ORDER BY id DESC
            """,
            (user_id,),
        ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "label": str(r["label"]),
            "credential_id": str(r["credential_id"]),
            "created_at": str(r["created_at"]),
            "last_used_at": r["last_used_at"],
        }
        for r in rows
    ]


def delete_passkey(db: Database, *, passkey_id: int, user_id: int) -> bool:
    with db.write_tx() as conn:
        ensure_auth_tables(conn)
        cur = conn.execute(
            "DELETE FROM auth_passkeys WHERE id = ? AND user_id = ?",
            (passkey_id, user_id),
        )
        return cur.rowcount > 0
