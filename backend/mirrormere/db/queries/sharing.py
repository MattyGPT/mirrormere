"""SQLite query helpers for Shared Links and Pluggable Share Destinations (Migration 0013)."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mirrormere.config import load_bootstrap_config
from mirrormere.secrets import mask_secret_hint

logger = logging.getLogger(__name__)

_SHARE_COOKIE_SECRET_FILENAME = ".share_cookie_secret"
_EPHEMERAL_COOKIE_SECRET: bytes = secrets.token_bytes(32)

PBKDF2_ITERATIONS = 200_000
PBKDF2_SALT_BYTES = 16
PBKDF2_DK_LEN = 32

VALID_SHARE_PROVIDERS = frozenset(
    {"tailscale_lan", "oci_edge", "encrypted_gallery", "s3_r2", "self_hosted_static"}
)
VALID_SIZE_PRESETS = frozenset({"original", "4k", "2k", "compact"})
VALID_SHARE_THEMES = frozenset({"obsidian", "paper", "cinema"})
VALID_EDGE_STATUSES = frozenset({"local", "bundled", "synced", "error"})

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9-]+")
_SLUG_DASH_COLLAPSE_RE = re.compile(r"-{2,}")
_RESERVED_SLUGS = frozenset(
    {
        "api",
        "media",
        "assets",
        "static",
        "shares",
        "admin",
        "login",
        "logout",
        "unlock",
        "healthz",
        "edge-healthz",
        "download",
        "favorites",
        "beacon",
    }
)


def normalize_share_slug(raw_slug: str | None) -> str | None:
    """Validate and normalize an optional custom vanity slug for /s/{slug}."""
    if raw_slug is None:
        return None
    stripped = raw_slug.strip().lower()
    if not stripped:
        return None
    cleaned = _SLUG_CLEAN_RE.sub("-", stripped)
    cleaned = _SLUG_DASH_COLLAPSE_RE.sub("-", cleaned).strip("-")
    if len(cleaned) < 3 or len(cleaned) > 72:
        raise ValueError("Custom URL slug must be 3 to 72 URL-safe characters (a-z, 0-9, hyphens)")
    if cleaned in _RESERVED_SLUGS:
        raise ValueError(f"Custom URL slug {cleaned!r} is reserved")
    return cleaned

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


def _derive_cookie_hmac_key(raw_secret: bytes, *, domain: bytes) -> bytes:
    return hashlib.sha256(domain + raw_secret).digest()


def get_share_cookie_secret(
    *,
    data_dir: Path | None = None,
    read_only: bool = False,
) -> bytes:
    """Resolve a dedicated server-side HMAC key for public share unlock cookies.

    Precedence:
      1. ``MIRRORMERE_SHARE_COOKIE_SECRET`` env var (recommended for Homelab <-> OCI failover)
      2. ``MIRRORMERE_TOTP_KEY`` env var (domain-separated derivation)
      3. Persistent 0600 ``DATA_DIR/.share_cookie_secret`` file
      4. Process-ephemeral random 256-bit fallback (when read-only with no configured secret)

    Never derives the HMAC key from ``password_hash``.
    """
    env_share = os.environ.get("MIRRORMERE_SHARE_COOKIE_SECRET", "").strip()
    if env_share:
        return _derive_cookie_hmac_key(
            env_share.encode("utf-8"),
            domain=b"mm-share-cookie-key:v2:env:",
        )

    env_totp = os.environ.get("MIRRORMERE_TOTP_KEY", "").strip()
    if env_totp:
        return _derive_cookie_hmac_key(
            env_totp.encode("utf-8"),
            domain=b"mm-share-cookie-key:v2:totp:",
        )

    resolved_data_dir = (
        Path(data_dir).expanduser() if data_dir is not None else load_bootstrap_config().data_dir
    )
    secret_path = resolved_data_dir / _SHARE_COOKIE_SECRET_FILENAME

    try:
        if secret_path.is_file():
            existing = secret_path.read_text(encoding="utf-8").strip()
            if existing:
                return _derive_cookie_hmac_key(
                    existing.encode("utf-8"),
                    domain=b"mm-share-cookie-key:v2:file:",
                )
    except OSError:
        pass

    if not read_only:
        try:
            secret_path.parent.mkdir(parents=True, exist_ok=True)
            generated = secrets.token_hex(32)
            try:
                fd = os.open(
                    secret_path,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                    stat.S_IRUSR | stat.S_IWUSR,
                )
                fd_owned = True
                try:
                    os.chmod(secret_path, stat.S_IRUSR | stat.S_IWUSR)
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fd_owned = False
                        fh.write(generated + "\n")
                        fh.flush()
                        os.fsync(fh.fileno())
                except Exception:
                    if fd_owned:
                        with contextlib.suppress(OSError):
                            os.close(fd)
                    raise
                return _derive_cookie_hmac_key(
                    generated.encode("utf-8"),
                    domain=b"mm-share-cookie-key:v2:file:",
                )
            except FileExistsError:
                existing = secret_path.read_text(encoding="utf-8").strip()
                if existing:
                    return _derive_cookie_hmac_key(
                        existing.encode("utf-8"),
                        domain=b"mm-share-cookie-key:v2:file:",
                    )
        except OSError as exc:
            logger.warning("Unable to persist share cookie secret under %s: %s", secret_path, exc)

    return _derive_cookie_hmac_key(
        _EPHEMERAL_COOKIE_SECRET,
        domain=b"mm-share-cookie-key:v2:ephemeral:",
    )


def make_unlock_cookie_value(
    token: str,
    password_hash: str,
    *,
    secret: str | bytes | None = None,
    data_dir: Path | None = None,
    read_only: bool = False,
) -> str:
    """Derive a scoped HMAC token using a server-side secret (knowing password_hash cannot forge it)."""
    if secret is not None:
        raw_secret = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
        key = _derive_cookie_hmac_key(raw_secret, domain=b"mm-share-cookie-key:v2:explicit:")
    else:
        key = get_share_cookie_secret(data_dir=data_dir, read_only=read_only)

    pw_digest = hashlib.sha256(password_hash.encode("utf-8")).hexdigest()
    msg = f"mm-share-unlock:v2:{token}:{pw_digest}".encode()
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def verify_unlock_cookie_value(
    cookie_value: str | None,
    *,
    token: str,
    password_hash: str | None,
    secret: str | bytes | None = None,
    data_dir: Path | None = None,
    read_only: bool = False,
) -> bool:
    """Validate an unlock cookie value in constant time."""
    if not cookie_value or not password_hash:
        return False
    expected = make_unlock_cookie_value(
        token,
        password_hash,
        secret=secret,
        data_dir=data_dir,
        read_only=read_only,
    )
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


def _row_get(row: sqlite3.Row, key: str, default: Any = None) -> Any:
    try:
        return row[key]
    except (KeyError, IndexError):
        return default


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
            ) AS first_asset_id
        FROM shared_link_assets
        WHERE link_id = ?
        """,
        (link_id, link_id),
    ).fetchone()

    fav_count = 0
    try:
        fav_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM shared_link_favorites WHERE link_id = ?",
            (link_id,),
        ).fetchone()
        if fav_row is not None:
            fav_count = int(fav_row["cnt"])
    except sqlite3.OperationalError:
        fav_count = 0

    explicit_cover = _row_get(row, "cover_asset_id")
    cover_asset_id = (
        int(explicit_cover)
        if explicit_cover is not None
        else (
            int(stats["first_asset_id"])
            if stats is not None and stats["first_asset_id"] is not None
            else None
        )
    )

    raw_status = str(row["status"])
    expires_at = str(row["expires_at"]) if row["expires_at"] is not None else None
    effective_status = raw_status
    if effective_status == "active" and is_timestamp_expired(expires_at):
        effective_status = "expired"

    slug_val = _row_get(row, "slug")
    desc_val = _row_get(row, "description")
    theme_val = str(_row_get(row, "theme") or "obsidian")
    allow_favs = _row_get(row, "allow_favorites")
    edge_status = str(_row_get(row, "edge_status") or "local")
    edge_synced_at = _row_get(row, "edge_synced_at")
    edge_error = _row_get(row, "edge_error")
    bundle_version = _row_get(row, "bundle_version")
    edge_error_str = str(edge_error) if edge_error is not None else None
    edge_sync_status = (
        "pending_revoke"
        if effective_status == "revoked"
        and edge_error_str is not None
        and edge_error_str.startswith("pending_revoke:")
        else edge_status
    )

    return {
        "id": link_id,
        "token": str(row["token"]),
        "slug": str(slug_val) if slug_val is not None else None,
        "title": str(row["title"]),
        "description": str(desc_val) if desc_val is not None else None,
        "theme": theme_val,
        "provider": str(row["provider"]),
        "status": effective_status,
        "strip_metadata": bool(row["strip_metadata"]),
        "bake_edits": bool(row["bake_edits"]),
        "size_preset": str(row["size_preset"]),
        "allow_download": bool(row["allow_download"]),
        "allow_favorites": True if allow_favs is None else bool(allow_favs),
        "password_hash": str(row["password_hash"]) if row["password_hash"] is not None else None,
        "has_password": bool(row["password_hash"]),
        "expires_at": expires_at,
        "external_url": str(row["external_url"]) if row["external_url"] is not None else None,
        "view_count": int(row["view_count"]),
        "favorite_count": fav_count,
        "edge_status": edge_status,
        "edge_sync_status": edge_sync_status,
        "edge_synced_at": str(edge_synced_at) if edge_synced_at is not None else None,
        "edge_error": edge_error_str,
        "bundle_version": str(bundle_version) if bundle_version is not None else None,
        "created_at": str(row["created_at"]),
        "revoked_at": str(row["revoked_at"]) if row["revoked_at"] is not None else None,
        "asset_count": int(stats["asset_count"]) if stats is not None else 0,
        "cover_asset_id": cover_asset_id,
    }


def create_shared_link(
    conn: sqlite3.Connection,
    *,
    title: str,
    asset_ids: list[int],
    provider: str = "tailscale_lan",
    slug: str | None = None,
    description: str | None = None,
    theme: str = "obsidian",
    cover_asset_id: int | None = None,
    strip_metadata: bool = True,
    bake_edits: bool = True,
    size_preset: str = "2k",
    allow_download: bool = True,
    allow_favorites: bool = True,
    password_hash: str | None = None,
    expires_at: str | None = None,
    external_url: str | None = None,
    bundle_version: str | None = None,
) -> dict[str, Any]:
    """Create a new shared link and attach ordered asset memberships."""
    clean_title = title.strip()
    if not clean_title:
        raise ValueError("Share link title must not be empty")
    if size_preset not in VALID_SIZE_PRESETS:
        raise ValueError(f"Unsupported size_preset: {size_preset!r}")
    clean_theme = (theme or "obsidian").strip().lower()
    if clean_theme not in VALID_SHARE_THEMES:
        raise ValueError(f"Unsupported gallery theme: {theme!r}")

    clean_slug = normalize_share_slug(slug)
    if clean_slug is not None:
        clash = conn.execute(
            "SELECT id FROM shared_links WHERE slug = ? OR token = ?",
            (clean_slug, clean_slug),
        ).fetchone()
        if clash is not None:
            raise ValueError(f"Custom URL slug '{clean_slug}' is already in use")

    clean_desc = description.strip() if description and description.strip() else None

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

    resolved_cover: int | None = None
    if cover_asset_id is not None:
        cid = int(cover_asset_id)
        if cid not in existing_ids:
            raise ValueError(f"cover_asset_id {cid} must be one of the shared assets")
        resolved_cover = cid

    token = secrets.token_urlsafe(24)
    version = bundle_version or secrets.token_hex(6)
    now_iso = utc_now_iso()
    row = conn.execute(
        """
        INSERT INTO shared_links (
            token, slug, title, description, theme, cover_asset_id,
            provider, status, strip_metadata, bake_edits,
            size_preset, allow_download, allow_favorites, password_hash, expires_at,
            external_url, view_count, edge_status, bundle_version, created_at, revoked_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, 0, 'local', ?, ?, NULL)
        RETURNING *
        """,
        (
            token,
            clean_slug,
            clean_title,
            clean_desc,
            clean_theme,
            resolved_cover,
            provider,
            1 if strip_metadata else 0,
            1 if bake_edits else 0,
            size_preset,
            1 if allow_download else 0,
            1 if allow_favorites else 0,
            password_hash,
            expires_at,
            external_url,
            version,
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
    """Fetch a shared link by public URL token or custom vanity slug."""
    cleaned = token.strip()
    if not cleaned:
        return None
    row = conn.execute(
        "SELECT * FROM shared_links WHERE token = ? OR slug = ? LIMIT 1",
        (cleaned, cleaned.lower()),
    ).fetchone()
    if row is None:
        return None
    return _hydrate_shared_link_row(conn, row)


def update_shared_link_edge_state(
    conn: sqlite3.Connection,
    link_id: int,
    *,
    edge_status: str,
    edge_synced_at: str | None = None,
    edge_error: str | None = None,
    bundle_version: str | None = None,
    provider: str | None = None,
) -> dict[str, Any] | None:
    """Persist pre-render bundle / OCI edge sync state for a shared link."""
    if edge_status not in VALID_EDGE_STATUSES:
        raise ValueError(f"Unsupported edge_status: {edge_status!r}")
    existing = conn.execute("SELECT * FROM shared_links WHERE id = ?", (int(link_id),)).fetchone()
    if existing is None:
        return None
    conn.execute(
        """
        UPDATE shared_links
        SET edge_status = ?,
            edge_synced_at = COALESCE(?, edge_synced_at),
            edge_error = ?,
            bundle_version = COALESCE(?, bundle_version),
            provider = COALESCE(?, provider)
        WHERE id = ?
        """,
        (
            edge_status,
            edge_synced_at,
            edge_error,
            bundle_version,
            provider,
            int(link_id),
        ),
    )
    updated = conn.execute("SELECT * FROM shared_links WHERE id = ?", (int(link_id),)).fetchone()
    assert updated is not None
    return _hydrate_shared_link_row(conn, updated)


def list_pending_revoke_shared_links(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return revoked shared links whose OCI edge invalidation is still pending retry."""
    rows = conn.execute(
        """
        SELECT * FROM shared_links
        WHERE status = 'revoked' AND edge_error LIKE 'pending_revoke:%'
        ORDER BY revoked_at ASC, id ASC
        """
    ).fetchall()
    return [_hydrate_shared_link_row(conn, r) for r in rows]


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
    """Return active ordered assets belonging to the specified shared link with EXIF & dimensions."""
    rows = conn.execute(
        """
        SELECT
            a.id,
            a.filename,
            a.stem,
            a.ext,
            a.media_type,
            a.mime_type,
            a.width,
            a.height,
            a.aspect_ratio,
            a.duration_ms,
            a.captured_at_utc,
            a.user_caption,
            a.rating,
            a.is_favorite,
            a.sharpness_score,
            sla.position,
            m.camera_make,
            m.camera_model,
            m.lens_model,
            m.focal_length_mm,
            m.aperture_fnumber,
            m.shutter_display,
            m.iso
        FROM shared_link_assets sla
        JOIN assets a ON a.id = sla.asset_id
        LEFT JOIN asset_metadata m ON m.asset_id = a.id
        WHERE sla.link_id = ? AND a.status = 'active'
        ORDER BY sla.position ASC, a.id ASC
        """,
        (int(link_id),),
    ).fetchall()
    return [dict(r) for r in rows]


def toggle_shared_link_favorite(
    conn: sqlite3.Connection,
    *,
    link_id: int,
    asset_id: int,
    visitor_key: str,
    visitor_name: str | None = None,
) -> dict[str, Any]:
    """Toggle a guest favorite heart on an asset inside a shared link."""
    clean_key = visitor_key.strip()[:120]
    if not clean_key:
        raise ValueError("visitor_key must not be empty")
    clean_name = visitor_name.strip()[:80] if visitor_name and visitor_name.strip() else None

    existing = conn.execute(
        """
        SELECT 1 FROM shared_link_favorites
        WHERE link_id = ? AND asset_id = ? AND visitor_key = ?
        """,
        (int(link_id), int(asset_id), clean_key),
    ).fetchone()

    if existing is not None:
        conn.execute(
            """
            DELETE FROM shared_link_favorites
            WHERE link_id = ? AND asset_id = ? AND visitor_key = ?
            """,
            (int(link_id), int(asset_id), clean_key),
        )
        favorited = False
    else:
        conn.execute(
            """
            INSERT INTO shared_link_favorites (link_id, asset_id, visitor_key, visitor_name, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (int(link_id), int(asset_id), clean_key, clean_name, utc_now_iso()),
        )
        favorited = True

    if clean_name is not None:
        conn.execute(
            """
            UPDATE shared_link_favorites
            SET visitor_name = ?
            WHERE link_id = ? AND visitor_key = ?
            """,
            (clean_name, int(link_id), clean_key),
        )

    asset_cnt = int(
        conn.execute(
            "SELECT COUNT(*) AS cnt FROM shared_link_favorites WHERE link_id = ? AND asset_id = ?",
            (int(link_id), int(asset_id)),
        ).fetchone()["cnt"]
    )
    total_cnt = int(
        conn.execute(
            "SELECT COUNT(*) AS cnt FROM shared_link_favorites WHERE link_id = ?",
            (int(link_id),),
        ).fetchone()["cnt"]
    )
    return {
        "asset_id": int(asset_id),
        "favorited": favorited,
        "count": asset_cnt,
        "total_favorites": total_cnt,
    }


def get_visitor_favorites_summary(
    conn: sqlite3.Connection,
    *,
    link_id: int,
    visitor_key: str | None = None,
) -> dict[str, Any]:
    """Return aggregate per-asset favorite counts and the current visitor's hearted asset IDs."""
    count_rows = conn.execute(
        """
        SELECT asset_id, COUNT(*) AS cnt
        FROM shared_link_favorites
        WHERE link_id = ?
        GROUP BY asset_id
        """,
        (int(link_id),),
    ).fetchall()
    counts = {int(r["asset_id"]): int(r["cnt"]) for r in count_rows}

    mine: list[int] = []
    visitor_name: str | None = None
    if visitor_key and visitor_key.strip():
        mine_rows = conn.execute(
            """
            SELECT asset_id, visitor_name
            FROM shared_link_favorites
            WHERE link_id = ? AND visitor_key = ?
            ORDER BY created_at ASC
            """,
            (int(link_id), visitor_key.strip()),
        ).fetchall()
        mine = [int(r["asset_id"]) for r in mine_rows]
        for r in mine_rows:
            if r["visitor_name"]:
                visitor_name = str(r["visitor_name"])
                break

    return {
        "counts": counts,
        "mine": mine,
        "visitor_name": visitor_name,
        "total_favorites": sum(counts.values()),
    }


def list_shared_link_favorites_for_owner(
    conn: sqlite3.Connection,
    link_id: int,
) -> list[dict[str, Any]]:
    """Return grouped guest favorites per asset for the album owner in SharedLinksView."""
    rows = conn.execute(
        """
        SELECT
            f.asset_id,
            a.filename,
            a.stem,
            a.captured_at_utc,
            f.visitor_key,
            f.visitor_name,
            f.created_at
        FROM shared_link_favorites f
        JOIN assets a ON a.id = f.asset_id
        WHERE f.link_id = ?
        ORDER BY f.created_at DESC
        """,
        (int(link_id),),
    ).fetchall()

    by_asset: dict[int, dict[str, Any]] = {}
    for r in rows:
        aid = int(r["asset_id"])
        entry = by_asset.get(aid)
        if entry is None:
            entry = {
                "asset_id": aid,
                "filename": str(r["filename"]),
                "stem": str(r["stem"]),
                "captured_at_utc": str(r["captured_at_utc"] or ""),
                "count": 0,
                "visitors": [],
            }
            by_asset[aid] = entry
        entry["count"] += 1
        label = str(r["visitor_name"]).strip() if r["visitor_name"] else "Guest"
        if label not in entry["visitors"]:
            entry["visitors"].append(label)

    return sorted(by_asset.values(), key=lambda x: (-int(x["count"]), int(x["asset_id"])))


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
