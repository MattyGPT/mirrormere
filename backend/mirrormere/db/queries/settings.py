"""Versioned SQLite runtime settings queries (app_settings + settings_version hot-reload)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from mirrormere.models import SettingsExportPayload

RESERVED_KEYS = frozenset(
    {
        "settings_version",
        "worker_effective_concurrency",
        "worker_thermal_status",
        "viewer_active_until_ms",
    }
)
_SECRET_SUBSTRINGS = ("secret", "token", "password", "api_key", "apikey", "credential", "private_key")


def _is_secret_key(key: str) -> bool:
    low = key.strip().lower()
    return any(tok in low for tok in _SECRET_SUBSTRINGS)


def get_all_settings(conn: sqlite3.Connection) -> dict[str, str]:
    """Return all key/value pairs stored in app_settings."""
    rows = conn.execute("SELECT key, value_json FROM app_settings ORDER BY key ASC").fetchall()
    return {str(r["key"]): str(r["value_json"]) for r in rows}


def get_setting(
    conn: sqlite3.Connection,
    key: str,
    default: str | None = None,
) -> str | None:
    """Return a single setting value or default if absent."""
    row = conn.execute(
        "SELECT value_json FROM app_settings WHERE key = ?",
        (key,),
    ).fetchone()
    if row is None:
        return default
    return str(row["value_json"])


def get_settings_version(conn: sqlite3.Connection) -> int:
    """Return current integer settings_version for worker ~1s hot-reload polling."""
    raw = get_setting(conn, "settings_version", "1")
    try:
        return int(raw) if raw is not None else 1
    except ValueError:
        return 1


def is_offline_mode(conn: sqlite3.Connection) -> bool:
    """Return True when global offline_mode is enabled."""
    val = get_setting(conn, "offline_mode", "false")
    return (val or "false").strip().lower() == "true"


def patch_settings(
    conn: sqlite3.Connection,
    updates: dict[str, str],
) -> tuple[int, dict[str, str]]:
    """Atomically upsert settings keys, sync offline lane state, and bump settings_version."""
    filtered = {
        str(k): str(v)
        for k, v in updates.items()
        if str(k) not in RESERVED_KEYS and str(k).strip() != ""
    }

    for key, val in filtered.items():
        conn.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_at)
            VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            """,
            (key, val),
        )

    if "offline_mode" in filtered:
        offline = filtered["offline_mode"].strip().lower() == "true"
        if offline:
            conn.execute(
                """
                UPDATE pipeline_lanes
                SET state = 'paused_offline',
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE lane = 'cloud_optin'
                """
            )
        else:
            conn.execute(
                """
                UPDATE pipeline_lanes
                SET state = 'running',
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE lane = 'cloud_optin' AND state = 'paused_offline'
                """
            )

    if "cloud_concurrency" in filtered:
        try:
            clamped = max(1, min(16, int(float(filtered["cloud_concurrency"].strip()))))
        except ValueError:
            clamped = 4
        filtered["cloud_concurrency"] = str(clamped)
        conn.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_at)
            VALUES ('cloud_concurrency', ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            """,
            (str(clamped),),
        )
        conn.execute(
            """
            UPDATE pipeline_lanes
            SET concurrency_limit = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE lane = 'cloud_optin'
            """,
            (clamped,),
        )

    new_version = get_settings_version(conn)
    if filtered:
        new_version += 1
        conn.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_at)
            VALUES ('settings_version', ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            """,
            (str(new_version),),
        )

    return new_version, get_all_settings(conn)


def export_non_secret_settings(conn: sqlite3.Connection) -> SettingsExportPayload:
    """Export all non-secret app_settings as portable JSON (explicitly excluding API keys/secrets)."""
    all_settings = get_all_settings(conn)
    exported: dict[str, str] = {}
    excluded: list[str] = [
        "gemini_api_key",
        "openai_compat_api_key",
        "anthropic_api_key",
        "tailscale_bearer_token",
    ]
    for key, val in all_settings.items():
        if key in RESERVED_KEYS:
            continue
        if _is_secret_key(key):
            if key not in excluded:
                excluded.append(key)
            continue
        exported[key] = val

    return SettingsExportPayload(
        version=1,
        exported_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        settings=exported,
        excluded_secrets=excluded,
    )


def import_non_secret_settings(
    conn: sqlite3.Connection,
    settings_dict: dict[str, str],
) -> tuple[int, int, dict[str, str]]:
    """Import non-secret settings safely (stripping any secret-like keys) and bump settings_version.

    Returns (imported_count, new_settings_version, updated_all_settings).
    """
    safe_updates = {
        str(k): str(v)
        for k, v in settings_dict.items()
        if str(k).strip() and str(k) not in RESERVED_KEYS and not _is_secret_key(str(k))
    }
    if not safe_updates:
        return 0, get_settings_version(conn), get_all_settings(conn)
    new_ver, updated = patch_settings(conn, safe_updates)
    return len(safe_updates), new_ver, updated
