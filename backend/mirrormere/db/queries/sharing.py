"""SQLite query helpers for Shared Links and Pluggable Share Destinations (Migration 0013)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from mirrormere.secrets import mask_secret_hint

PBKDF2_ITERATIONS = 200_000
PBKDF2_SALT_BYTES = 16
PBKDF2_DK_LEN = 32

VALID_SHARE_PROVIDERS = frozenset(
    {"tailscale_lan", "encrypted_gallery", "s3_r2", "self_hosted_static"}
)
VALID_SIZE_PRESETS = frozenset({"original", "4k", "2k", "compact"})

_SECRET_KEY_TOKENS = (
    "secret",
    "password",
    "token",
    "api_key",
    "apikey",
    "private_key",
    "passphrase",
)


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format with millisecond precision."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def compute_expires_at_iso(expires_in_hours: int | None) -> str | None:
    """Compute an ISO-8601 UTC expiry timestamp hours from now, or None."""
    if expires_in_hours is None:
        return None
    target = datetime.now(UTC) + timedelta(hours=int(expires_in_hours))
    return target.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_utc_iso(value: str | None) -> datetime | None:
    """Parse an ISO-8601 UTC timestamp string safely."""
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def is_timestamp_expired(expires_at: str | None, *, now: datetime | None = None) -> bool:
    """Return True if expires_at is set and strictly in the past."""
    parsed = parse_utc_iso(expires_at)
    if parsed is None:
        return False
    ref = now if now is not None else datetime.now(UTC)
    return ref >= parsed


def hash_share_password(password: str) -> str:
    """Hash a share link password using PBKDF2-HMAC-SHA256 with a random 128-bit salt."""
    if not password:
        raise ValueError("Password must not be empty")
    salt = os.urandom(PBKDF2_SALT_BYTES)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        PBKDF2_ITERATIONS,
        dklen=PBKDF2_DK_LEN,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    dk_b64 = base64.b64encode(dk).decode("ascii")
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt_b64}${dk_b64}"


def verify_share_password(password: str, stored_hash: str | None) -> bool:
    """Verify a candidate password against a stored PBKDF2-HMAC-SHA256 hash using compare_digest."""
    if not password or not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
        salt = base64.b64decode(parts[2].encode("ascii"))
        expected = base64.b64decode(parts[3].encode("ascii"))
    except (ValueError, TypeError):
        return False
    if iterations < 10_000 or not salt or not expected:
        return False
    derived = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        iterations,
        dklen=len(expected),
    )
    return hmac.compare_digest(derived, expected)


def make_unlock_cookie_value(token: str, password_hash: str) -> str:
    """Derive a scoped HMAC token for the HttpOnly unlock cookie (never stores plaintext password)."""
    digest = hmac.new(
        password_hash.encode("utf-8"),
        f"mm-share-unlock:{token}".encode(),
        hashlib.sha256,
    ).hexdigest()
    return digest


def verify_unlock_cookie_value(
    cookie_value: str | None,
    *,
    token: str,
    password_hash: str | None,
) -> bool:
    """Validate an unlock cookie value in constant time."""
    if not cookie_value or not password_hash:
        return False
    expected = make_unlock_cookie_value(token, password_hash)
    return hmac.compare_digest(cookie_value.strip(), expected)


def is_secret_config_key(key: str) -> bool:
    """Return True if a destination config key name likely contains a secret credential."""
    lower = key.strip().lower()
    if lower.endswith("_hint") or lower.endswith("_configured") or lower.startswith("has_"):
        return False
    return any(tok in lower for tok in _SECRET_KEY_TOKENS)


def sanitize_destination_config(config: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of destination config with any secret values stripped/masked."""
    sanitized: dict[str, Any] = {}
    for key, val in config.items():
        if is_secret_config_key(str(key)):
            if isinstance(val, str) and val.strip():
                sanitized[f"{key}_configured"] = True
                sanitized[f"{key}_hint"] = mask_secret_hint(val)
            elif val:
                sanitized[f"{key}_configured"] = True
            continue
        sanitized[str(key)] = val
    return sanitized


def _hydrate_shared_link_row(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
) -> dict[str, Any]:
    link_id = int(row["id"])
    stats = conn.execute(
        """
        SELECT
            COUNT(*) AS asset_count,
            (
                SELECT sla.asset_id
                FROM shared_link_assets sla
                WHERE sla.link_id = ?
                ORDER BY sla.position ASC, sla.asset_id ASC
                LIMIT 1
            ) AS cover_asset_id
        FROM shared_link_assets
        WHERE link_id = ?
        """,
        (link_id, link_id),
    ).fetchone()

    raw_status = str(row["status"])
    expires_at = str(row["expires_at"]) if row["expires_at"] is not None else None
    effective_status = raw_status
    if effective_status == "active" and is_timestamp_expired(expires_at):
        effective_status = "expired"

    return {
        "id": link_id,
        "token": str(row["token"]),
        "title": str(row["title"]),
        "provider": str(row["provider"]),
        "status": effective_status,
        "strip_metadata": bool(row["strip_metadata"]),
        "bake_edits": bool(row["bake_edits"]),
        "size_preset": str(row["size_preset"]),
        "allow_download": bool(row["allow_download"]),
        "password_hash": str(row["password_hash"]) if row["password_hash"] is not None else None,
        "has_password": bool(row["password_hash"]),
        "expires_at": expires_at,
        "external_url": str(row["external_url"]) if row["external_url"] is not None else None,
        "view_count": int(row["view_count"]),
        "created_at": str(row["created_at"]),
        "revoked_at": str(row["revoked_at"]) if row["revoked_at"] is not None else None,
        "asset_count": int(stats["asset_count"]) if stats is not None else 0,
        "cover_asset_id": (
            int(stats["cover_asset_id"])
            if stats is not None and stats["cover_asset_id"] is not None
            else None
        ),
    }


def create_shared_link(
    conn: sqlite3.Connection,
    *,
    title: str,
    asset_ids: list[int],
    provider: str = "tailscale_lan",
    strip_metadata: bool = True,
    bake_edits: bool = True,
    size_preset: str = "2k",
    allow_download: bool = True,
    password_hash: str | None = None,
    expires_at: str | None = None,
    external_url: str | None = None,
) -> dict[str, Any]:
    """Create a new shared link and attach ordered asset memberships."""
    clean_title = title.strip()
    if not clean_title:
        raise ValueError("Share link title must not be empty")
    if size_preset not in VALID_SIZE_PRESETS:
        raise ValueError(f"Unsupported size_preset: {size_preset!r}")

    deduped_ids: list[int] = []
    seen: set[int] = set()
    for raw_id in asset_ids:
        aid = int(raw_id)
        if aid not in seen:
            seen.add(aid)
            deduped_ids.append(aid)
    if not deduped_ids:
        raise ValueError("At least one asset_id is required")

    placeholders = ",".join("?" for _ in deduped_ids)
    existing_rows = conn.execute(
        f"SELECT id FROM assets WHERE id IN ({placeholders}) AND status = 'active'",
        tuple(deduped_ids),
    ).fetchall()
    existing_ids = {int(r["id"]) for r in existing_rows}
    missing = [aid for aid in deduped_ids if aid not in existing_ids]
    if missing:
        raise ValueError(f"Asset(s) not found: {missing}")

    token = secrets.token_urlsafe(24)
    now_iso = utc_now_iso()
    row = conn.execute(
        """
        INSERT INTO shared_links (
            token, title, provider, status, strip_metadata, bake_edits,
            size_preset, allow_download, password_hash, expires_at,
            external_url, view_count, created_at, revoked_at
        )
        VALUES (?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, 0, ?, NULL)
        RETURNING *
        """,
        (
            token,
            clean_title,
            provider,
            1 if strip_metadata else 0,
            1 if bake_edits else 0,
            size_preset,
            1 if allow_download else 0,
            password_hash,
            expires_at,
            external_url,
            now_iso,
        ),
    ).fetchone()
    assert row is not None
    link_id = int(row["id"])

    conn.executemany(
        """
        INSERT INTO shared_link_assets (link_id, asset_id, position)
        VALUES (?, ?, ?)
        """,
        [(link_id, aid, pos) for pos, aid in enumerate(deduped_ids)],
    )
    return _hydrate_shared_link_row(conn, row)


def get_shared_link_by_id(conn: sqlite3.Connection, link_id: int) -> dict[str, Any] | None:
    """Fetch a shared link by numeric ID."""
    row = conn.execute("SELECT * FROM shared_links WHERE id = ?", (int(link_id),)).fetchone()
    if row is None:
        return None
    return _hydrate_shared_link_row(conn, row)


def get_shared_link_by_token(conn: sqlite3.Connection, token: str) -> dict[str, Any] | None:
    """Fetch a shared link by public URL token."""
    cleaned = token.strip()
    if not cleaned:
        return None
    row = conn.execute("SELECT * FROM shared_links WHERE token = ?", (cleaned,)).fetchone()
    if row is None:
        return None
    return _hydrate_shared_link_row(conn, row)


def list_shared_links(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """List shared links newest-first, optionally filtered by effective status."""
    rows = conn.execute(
        "SELECT * FROM shared_links ORDER BY created_at DESC, id DESC"
    ).fetchall()
    hydrated = [_hydrate_shared_link_row(conn, r) for r in rows]
    if status:
        return [item for item in hydrated if item["status"] == status]
    return hydrated


def revoke_shared_link(conn: sqlite3.Connection, link_id: int) -> dict[str, Any] | None:
    """Immediately mark a shared link as revoked."""
    existing = conn.execute("SELECT * FROM shared_links WHERE id = ?", (int(link_id),)).fetchone()
    if existing is None:
        return None
    if str(existing["status"]) != "revoked":
        now_iso = utc_now_iso()
        conn.execute(
            """
            UPDATE shared_links
            SET status = 'revoked', revoked_at = COALESCE(revoked_at, ?)
            WHERE id = ?
            """,
            (now_iso, int(link_id)),
        )
    updated = conn.execute("SELECT * FROM shared_links WHERE id = ?", (int(link_id),)).fetchone()
    assert updated is not None
    return _hydrate_shared_link_row(conn, updated)


def mark_shared_link_expired(conn: sqlite3.Connection, link_id: int) -> None:
    """Persist expired status for an active link whose expires_at has passed."""
    conn.execute(
        """
        UPDATE shared_links
        SET status = 'expired'
        WHERE id = ? AND status = 'active'
        """,
        (int(link_id),),
    )


def increment_shared_link_views(conn: sqlite3.Connection, link_id: int) -> int:
    """Atomically increment view_count for a shared link and return the updated count."""
    row = conn.execute(
        """
        UPDATE shared_links
        SET view_count = view_count + 1
        WHERE id = ?
        RETURNING view_count
        """,
        (int(link_id),),
    ).fetchone()
    return int(row["view_count"]) if row is not None else 0


def list_shared_link_assets(conn: sqlite3.Connection, link_id: int) -> list[dict[str, Any]]:
    """Return active ordered assets belonging to the specified shared link."""
    rows = conn.execute(
        """
        SELECT
            a.id,
            a.filename,
            a.stem,
            a.media_type,
            a.width,
            a.height,
            a.captured_at_utc,
            a.user_caption,
            sla.position
        FROM shared_link_assets sla
        JOIN assets a ON a.id = sla.asset_id
        WHERE sla.link_id = ? AND a.status = 'active'
        ORDER BY sla.position ASC, a.id ASC
        """,
        (int(link_id),),
    ).fetchall()
    return [dict(r) for r in rows]


def is_asset_in_shared_link(conn: sqlite3.Connection, link_id: int, asset_id: int) -> bool:
    """Strictly verify whether asset_id is explicitly attached to link_id."""
    row = conn.execute(
        """
        SELECT 1
        FROM shared_link_assets sla
        JOIN assets a ON a.id = sla.asset_id
        WHERE sla.link_id = ? AND sla.asset_id = ? AND a.status = 'active'
        """,
        (int(link_id), int(asset_id)),
    ).fetchone()
    return row is not None


def _hydrate_destination_row(row: sqlite3.Row) -> dict[str, Any]:
    raw_cfg: dict[str, Any] = {}
    try:
        parsed = json.loads(str(row["config_json"] or "{}"))
        if isinstance(parsed, dict):
            raw_cfg = parsed
    except json.JSONDecodeError:
        raw_cfg = {}

    return {
        "id": int(row["id"]),
        "name": str(row["name"]),
        "provider": str(row["provider"]),
        "config": sanitize_destination_config(raw_cfg),
        "is_default": bool(row["is_default"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def list_share_destinations(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """List all configured share destinations with secrets stripped/masked."""
    rows = conn.execute(
        "SELECT * FROM share_destinations ORDER BY is_default DESC, created_at DESC, id DESC"
    ).fetchall()
    return [_hydrate_destination_row(r) for r in rows]


def get_share_destination(conn: sqlite3.Connection, dest_id: int) -> dict[str, Any] | None:
    """Fetch a single share destination by ID (sanitized)."""
    row = conn.execute(
        "SELECT * FROM share_destinations WHERE id = ?",
        (int(dest_id),),
    ).fetchone()
    if row is None:
        return None
    return _hydrate_destination_row(row)


def create_share_destination(
    conn: sqlite3.Connection,
    *,
    name: str,
    provider: str,
    config: dict[str, Any],
    is_default: bool = False,
) -> dict[str, Any]:
    """Insert a new share destination (storing sanitized non-secret config_json)."""
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("Destination name must not be empty")
    if provider not in VALID_SHARE_PROVIDERS:
        raise ValueError(f"Unsupported destination provider: {provider!r}")

    sanitized_cfg = sanitize_destination_config(config)
    now_iso = utc_now_iso()
    if is_default:
        conn.execute(
            "UPDATE share_destinations SET is_default = 0 WHERE provider = ?",
            (provider,),
        )

    row = conn.execute(
        """
        INSERT INTO share_destinations (
            name, provider, config_json, is_default, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?)
        RETURNING *
        """,
        (
            clean_name,
            provider,
            json.dumps(sanitized_cfg, ensure_ascii=False, sort_keys=True),
            1 if is_default else 0,
            now_iso,
            now_iso,
        ),
    ).fetchone()
    assert row is not None
    return _hydrate_destination_row(row)


def delete_share_destination(conn: sqlite3.Connection, dest_id: int) -> bool:
    """Delete a share destination by ID; returns True if a row was deleted."""
    cur = conn.execute(
        "DELETE FROM share_destinations WHERE id = ?",
        (int(dest_id),),
    )
    return cur.rowcount > 0
