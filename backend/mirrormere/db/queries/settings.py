"""Versioned SQLite runtime settings queries (app_settings + settings_version hot-reload)."""

from __future__ import annotations

import sqlite3

RESERVED_KEYS = frozenset({"settings_version"})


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
