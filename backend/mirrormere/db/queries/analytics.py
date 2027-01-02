"""Built-in privacy-first first-party analytics storage, classification, and Umami-style queries."""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import ipaddress
import json
import re
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

VALID_SURFACES = frozenset({"app", "about", "share", "mobile"})
VALID_RANGES = frozenset({"24h", "7d", "30d", "90d", "all"})
VIEW_EVENT_TYPES = ("page_view", "view_change")
DOWNLOAD_EVENT_TYPES = ("zip_download", "photo_download")
MAX_DWELL_MS = 30 * 60 * 1000  # Cap dwell at 30 min so idle background tabs don't skew averages

_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")

_BOT_UA_RE = re.compile(
    r"(?:"
    r"googlebot|bingbot|slurp|duckduckbot|baiduspider|yandexbot|sogou|exabot|"
    r"facebookexternalhit|facebot|twitterbot|linkedinbot|slackbot|discordbot|"
    r"telegrambot|applebot|gptbot|oai-searchbot|claudebot|anthropic-ai|perplexitybot|"
    r"bytespider|petalbot|ahrefsbot|semrushbot|mj12bot|dotbot|rogerbot|screaming frog|"
    r"uptimerobot|pingdom|statuscake|datadog|headlesschrome|playwright|puppeteer|"
    r"selenium|phantomjs|python-requests|python-httpx|aiohttp|urllib|curl/|wget/|"
    r"go-http-client|libwww-perl|scrapy|httpclient|okhttp/[0-9].*bot|"
    r"crawler|spider|archiver|previewbot|linkpreview|meta-externalagent"
    r")",
    re.IGNORECASE,
)

_WHATSAPP_PREVIEW_RE = re.compile(r"^WhatsApp/[0-9]", re.IGNORECASE)

_COUNTRY_NAMES: dict[str, str] = {
    "US": "United States",
    "CA": "Canada",
    "GB": "United Kingdom",
    "AU": "Australia",
    "DE": "Germany",
    "FR": "France",
    "NL": "Netherlands",
    "ES": "Spain",
    "IT": "Italy",
    "CH": "Switzerland",
    "SE": "Sweden",
    "NO": "Norway",
    "DK": "Denmark",
    "FI": "Finland",
    "IE": "Ireland",
    "BE": "Belgium",
    "AT": "Austria",
    "PL": "Poland",
    "PT": "Portugal",
    "CZ": "Czechia",
    "JP": "Japan",
    "KR": "South Korea",
    "SG": "Singapore",
    "IN": "India",
    "BR": "Brazil",
    "MX": "Mexico",
    "AR": "Argentina",
    "CL": "Chile",
    "CO": "Colombia",
    "NZ": "New Zealand",
    "ZA": "South Africa",
    "IL": "Israel",
    "AE": "United Arab Emirates",
    "TW": "Taiwan",
    "HK": "Hong Kong",
    "PH": "Philippines",
    "ID": "Indonesia",
    "MY": "Malaysia",
    "TH": "Thailand",
    "VN": "Vietnam",
    "UA": "Ukraine",
    "RO": "Romania",
    "GR": "Greece",
    "HU": "Hungary",
    "TR": "Turkey",
    "LAN": "Local / Tailscale",
    "LOCAL": "Localhost",
    "UNK": "Unknown",
}

_REFERRER_ALIASES: tuple[tuple[str, str], ...] = (
    ("t.co", "X (Twitter)"),
    ("twitter.com", "X (Twitter)"),
    ("x.com", "X (Twitter)"),
    ("facebook.com", "Facebook"),
    ("fb.com", "Facebook"),
    ("instagram.com", "Instagram"),
    ("threads.net", "Threads"),
    ("github.com", "GitHub"),
    ("gist.github.com", "GitHub"),
    ("mail.google.com", "Gmail"),
    ("google.", "Google"),
    ("bing.com", "Bing"),
    ("duckduckgo.com", "DuckDuckGo"),
    ("search.brave.com", "Brave Search"),
    ("kagi.com", "Kagi"),
    ("reddit.com", "Reddit"),
    ("news.ycombinator.com", "Hacker News"),
    ("linkedin.com", "LinkedIn"),
    ("lnkd.in", "LinkedIn"),
    ("outlook.live.com", "Outlook"),
    ("outlook.office.com", "Outlook"),
    ("teams.microsoft.com", "Microsoft Teams"),
    ("whatsapp.com", "WhatsApp"),
    ("youtube.com", "YouTube"),
    ("youtu.be", "YouTube"),
    ("bsky.app", "Bluesky"),
    ("mastodon.social", "Mastodon"),
    ("pinterest.com", "Pinterest"),
)

_PAGE_LABELS: dict[str, str] = {
    "/": "Public Homepage",
    "/about": "About Mirrormere",
    "/home": "Public Homepage",
    "app:/": "Timeline (Photos)",
    "app:/timeline": "Timeline (Photos)",
    "app:/loupe": "Loupe & Darkroom",
    "app:/inbox": "Inbox",
    "app:/folders": "Folders",
    "app:/people": "People & Faces",
    "app:/map": "Photo Map",
    "app:/collections": "Collections & Albums",
    "app:/memories": "Memories (On This Day)",
    "app:/trips": "Story Trips",
    "app:/books": "Print Studio",
    "app:/cleanup": "Duplicates & Cleanup",
    "app:/shares": "Shared Links",
    "app:/analytics": "Analytics & Usage",
    "app:/settings": "Settings",
    "app:/help": "Help & Shortcuts",
    "mobile:/api/mobile/sync": "Android Sync",
    "mobile:/api/mobile/upload": "Android Upload",
}

_FEATURE_LABELS: dict[str, str] = {
    "search": "Hybrid Search",
    "edit_save": "Darkroom Edits Saved",
    "commit_to_file": "Commit to File",
    "export": "Batch / RAW Export",
    "ai_denoise": "RAW AI Denoise",
    "sd_import": "SD Card Import",
    "auto_enhance": "Smart Auto Enhance",
    "print_curator": "AI Print Curator",
    "book_export": "Photo Book Export",
    "calendar_export": "Calendar Export",
    "share_create": "Share Gallery Created",
    "mobile_upload": "Mobile Upload",
    "login": "Sign-In",
    "outbound_click": "Outbound Link Click",
    "feature_click": "Showcase Feature Click",
    "share_click": "Share Sheet / Copy Link",
    "lightbox_open": "Gallery Lightbox Open",
    "photo_download": "Single Photo Download",
    "zip_download": "Album ZIP Download",
    "favorite": "Guest Heart / Favorite",
    "note": "Guest Proofing Note",
    "unlock_success": "Share Unlock (Success)",
    "unlock_fail": "Share Unlock (Failed)",
    "api_error": "Server 5xx Error",
}


def ensure_analytics_tables(conn: sqlite3.Connection) -> None:
    """Defensive schema initializer for test DBs or unmigrated connections."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS analytics_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            occurred_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
            occurred_date TEXT NOT NULL,
            surface TEXT NOT NULL CHECK (surface IN ('app', 'about', 'share', 'mobile')),
            event_type TEXT NOT NULL,
            path TEXT NOT NULL,
            share_link_id INTEGER NULL REFERENCES shared_links(id) ON DELETE SET NULL,
            share_token TEXT NULL,
            asset_id INTEGER NULL,
            visitor_hash TEXT NOT NULL,
            session_hash TEXT NOT NULL,
            actor_username TEXT NULL,
            is_owner INTEGER NOT NULL DEFAULT 0,
            client_kind TEXT NOT NULL DEFAULT 'web',
            is_bot INTEGER NOT NULL DEFAULT 0,
            referrer_domain TEXT NULL,
            referrer_path TEXT NULL,
            utm_source TEXT NULL,
            utm_medium TEXT NULL,
            utm_campaign TEXT NULL,
            country_code TEXT NULL,
            region TEXT NULL,
            device_type TEXT NULL,
            browser TEXT NULL,
            os TEXT NULL,
            screen_bucket TEXT NULL,
            duration_ms INTEGER NULL,
            status_code INTEGER NULL,
            meta_json TEXT NULL
        );
        CREATE TABLE IF NOT EXISTS analytics_daily_rollups (
            rollup_date TEXT NOT NULL,
            surface TEXT NOT NULL,
            share_link_id INTEGER NOT NULL DEFAULT 0,
            share_token TEXT NOT NULL DEFAULT '',
            path TEXT NOT NULL DEFAULT '',
            event_type TEXT NOT NULL,
            is_bot INTEGER NOT NULL DEFAULT 0,
            is_owner INTEGER NOT NULL DEFAULT 0,
            events_count INTEGER NOT NULL DEFAULT 0,
            unique_visitors INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (rollup_date, surface, share_link_id, share_token, path, event_type, is_bot, is_owner)
        );
        """
    )


def get_analytics_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    """Read analytics configuration from the app_settings key-value table."""
    rows = conn.execute(
        """
        SELECT key, value_json
        FROM app_settings
        WHERE key IN (
            'analytics.enabled',
            'analytics.retention_days',
            'analytics.exclude_owner_default'
        )
        """
    ).fetchall()
    parsed: dict[str, Any] = {}
    for r in rows:
        try:
            parsed[str(r["key"])] = json.loads(str(r["value_json"]))
        except Exception:
            continue

    enabled = bool(parsed.get("analytics.enabled", True))
    raw_ret = parsed.get("analytics.retention_days", 90)
    try:
        retention_days = max(7, min(3650, int(raw_ret)))
    except Exception:
        retention_days = 90
    exclude_owner_default = bool(parsed.get("analytics.exclude_owner_default", True))
    return {
        "enabled": enabled,
        "retention_days": retention_days,
        "exclude_owner_default": exclude_owner_default,
    }


def update_analytics_settings(
    conn: sqlite3.Connection,
    *,
    enabled: bool | None = None,
    retention_days: int | None = None,
    exclude_owner_default: bool | None = None,
) -> dict[str, Any]:
    """Persist analytics settings into the settings table."""
    updates: list[tuple[str, Any]] = []
    if enabled is not None:
        updates.append(("analytics.enabled", bool(enabled)))
    if retention_days is not None:
        clamped = max(7, min(3650, int(retention_days)))
        updates.append(("analytics.retention_days", clamped))
    if exclude_owner_default is not None:
        updates.append(("analytics.exclude_owner_default", bool(exclude_owner_default)))

    for key, val in updates:
        conn.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_at)
            VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (key, json.dumps(val)),
        )
    return get_analytics_settings(conn)


def get_or_create_analytics_salt(conn: sqlite3.Connection) -> str:
    """Return persistent server-only HMAC salt for zero-PII daily visitor hashing."""
    row = conn.execute(
        "SELECT value_json FROM app_settings WHERE key = 'analytics.hash_salt_secret'"
    ).fetchone()
    if row is not None:
        try:
            val = json.loads(str(row["value_json"]))
            if isinstance(val, str) and len(val) >= 32:
                return val
        except Exception:
            pass
    salt = secrets.token_hex(32)
    conn.execute(
        """
        INSERT INTO app_settings (key, value_json, updated_at)
        VALUES ('analytics.hash_salt_secret', ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
        """,
        (json.dumps(salt),),
    )
    return salt


def compute_visitor_and_session_hashes(
    *,
    salt: str,
    now_utc: datetime,
    client_ip: str,
    user_agent: str,
    surface: str,
) -> tuple[str, str]:
    """Derive daily visitor hash + 30-min session hash without cookies or IP retention."""
    day_key = now_utc.strftime("%Y-%m-%d")
    half_hour = "00" if now_utc.minute < 30 else "30"
    session_bucket = f"{day_key}T{now_utc.strftime('%H')}:{half_hour}"
    fingerprint = f"{client_ip.strip()}|{user_agent.strip()[:240]}|{surface}".encode()

    visitor_hash = hmac.new(
        f"{salt}:v:{day_key}".encode(),
        fingerprint,
        hashlib.sha256,
    ).hexdigest()[:16]
    session_hash = hmac.new(
        f"{salt}:s:{session_bucket}".encode(),
        fingerprint,
        hashlib.sha256,
    ).hexdigest()[:16]
    return visitor_hash, session_hash


def classify_user_agent(user_agent: str | None) -> dict[str, Any]:
    """Classify UA into (is_bot, client_kind, device_type, browser, os) with zero dependencies."""
    ua = (user_agent or "").strip()
    if not ua:
        return {
            "is_bot": True,
            "client_kind": "bot",
            "device_type": "bot",
            "browser": "Unknown",
            "os": "Unknown",
        }

    ua_lower = ua.lower()

    # Dedicated Mirrormere Android app client
    if "mirrormere-android" in ua_lower or "mirrormereandroid" in ua_lower:
        return {
            "is_bot": False,
            "client_kind": "android",
            "device_type": "mobile",
            "browser": "Mirrormere Android",
            "os": "Android",
        }

    if _BOT_UA_RE.search(ua) or _WHATSAPP_PREVIEW_RE.search(ua):
        return {
            "is_bot": True,
            "client_kind": "bot",
            "device_type": "bot",
            "browser": "Bot / Crawler",
            "os": "Bot",
        }

    # OS detection
    os_name = "Other"
    if "iphone" in ua_lower or "ipad" in ua_lower or "ipod" in ua_lower or "cpu os" in ua_lower:
        os_name = "iOS"
    elif "android" in ua_lower:
        os_name = "Android"
    elif "cros" in ua_lower:
        os_name = "ChromeOS"
    elif "mac os x" in ua_lower or "macintosh" in ua_lower:
        os_name = "macOS"
    elif "windows" in ua_lower:
        os_name = "Windows"
    elif "linux" in ua_lower or "x11" in ua_lower:
        os_name = "Linux"

    # Device detection
    if "ipad" in ua_lower or "tablet" in ua_lower or ("android" in ua_lower and "mobile" not in ua_lower):
        device_type = "tablet"
    elif "mobile" in ua_lower or "iphone" in ua_lower or "ipod" in ua_lower:
        device_type = "mobile"
    else:
        device_type = "desktop"

    # Browser detection (order matters — Edge/Samsung/Opera include Chrome & Safari tokens)
    browser = "Other"
    if "edg/" in ua_lower or "edga/" in ua_lower or "edgios/" in ua_lower:
        browser = "Edge"
    elif "samsungbrowser/" in ua_lower:
        browser = "Samsung Internet"
    elif "opr/" in ua_lower or "opera" in ua_lower:
        browser = "Opera"
    elif "vivaldi/" in ua_lower:
        browser = "Vivaldi"
    elif "brave" in ua_lower:
        browser = "Brave"
    elif "firefox/" in ua_lower or "fxios/" in ua_lower:
        browser = "Firefox"
    elif "chrome/" in ua_lower or "crios/" in ua_lower or "chromium/" in ua_lower:
        browser = "Chrome"
    elif "safari/" in ua_lower:
        browser = "Safari"
    elif "okhttp/" in ua_lower or "dalvik/" in ua_lower:
        browser = "Mirrormere Android"
        os_name = "Android"
        device_type = "mobile"

    client_kind = "android" if browser == "Mirrormere Android" else "web"
    return {
        "is_bot": False,
        "client_kind": client_kind,
        "device_type": device_type,
        "browser": browser,
        "os": os_name,
    }


def classify_client_network(
    client_ip: str | None,
    *,
    cf_country: str | None = None,
    cf_region: str | None = None,
    cf_city: str | None = None,
) -> tuple[str, str | None]:
    """Resolve (country_code, region) using Cloudflare edge headers or local/Tailscale network class."""
    cc = (cf_country or "").strip().upper()
    if len(cc) == 2 and cc.isalpha() and cc not in ("XX", "T1"):
        parts = [p.strip() for p in (cf_city or "", cf_region or "") if p and p.strip()]
        region = ", ".join(dict.fromkeys(parts))[:80] if parts else None
        return cc, region

    raw_ip = (client_ip or "").strip().strip("[]")
    if "%" in raw_ip:
        raw_ip = raw_ip.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(raw_ip)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        if addr.is_loopback:
            return "LOCAL", "Localhost"
        if isinstance(addr, ipaddress.IPv4Address) and addr in _TAILSCALE_NET:
            return "LAN", "Tailscale"
        if addr.is_private or addr.is_link_local:
            return "LAN", "Home LAN"
    except ValueError:
        if raw_ip in ("testclient", "localhost"):
            return "LOCAL", "Localhost"

    return "UNK", None


def normalize_referrer(
    raw_referrer: str | None,
    *,
    own_hosts: set[str] | frozenset[str] = frozenset(),
) -> tuple[str, str | None]:
    """Normalize referrer URL into a friendly traffic source name + optional clean path."""
    cleaned = (raw_referrer or "").strip()
    if not cleaned:
        return "Direct", None

    try:
        parsed = urlparse(cleaned)
    except Exception:
        return "Direct", None

    host = (parsed.hostname or "").strip().lower()
    if not host:
        return "Direct", None
    if host.startswith("www."):
        host = host[4:]

    normalized_own = {h.lower().removeprefix("www.") for h in own_hosts if h}
    if (
        host in ("localhost", "127.0.0.1", "testserver")
        or host.endswith(".ts.net")
        or host in normalized_own
    ):
        return "Direct", None

    path = (parsed.path or "").strip()[:160] or None

    for suffix, label in _REFERRER_ALIASES:
        if suffix.endswith("."):
            if host.startswith(suffix) or f".{suffix}" in host:
                return label, path
        elif host == suffix or host.endswith(f".{suffix}"):
            return label, path

    return host[:80], path


def country_display_name(code: str | None) -> str:
    """Return human-readable label for a country or local network code."""
    c = (code or "UNK").strip().upper()
    return _COUNTRY_NAMES.get(c, c)


def page_display_label(path: str, surface: str, share_title: str | None = None) -> str:
    """Return friendly label for a normalized analytics path."""
    if surface == "share" and share_title:
        return share_title
    if path in _PAGE_LABELS:
        return _PAGE_LABELS[path]
    if path.startswith("app:/photo/"):
        return "Loupe & Darkroom"
    if path.startswith("/s/"):
        return f"Share: {path[3:]}"
    return path


def record_analytics_event(
    conn: sqlite3.Connection,
    *,
    surface: str,
    event_type: str,
    path: str,
    client_ip: str,
    user_agent: str | None,
    share_link_id: int | None = None,
    share_token: str | None = None,
    asset_id: int | None = None,
    actor_username: str | None = None,
    is_owner: bool = False,
    client_kind_override: str | None = None,
    referrer: str | None = None,
    own_hosts: set[str] | frozenset[str] = frozenset(),
    utm_source: str | None = None,
    utm_medium: str | None = None,
    utm_campaign: str | None = None,
    cf_country: str | None = None,
    cf_region: str | None = None,
    cf_city: str | None = None,
    screen_bucket: str | None = None,
    duration_ms: int | None = None,
    status_code: int | None = None,
    meta: dict[str, Any] | None = None,
    dedup_window_sec: int = 0,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Insert a privacy-safe first-party analytics event (with optional short dedup window)."""
    cfg = get_analytics_settings(conn)
    if not cfg["enabled"]:
        return {"recorded": False, "reason": "disabled", "is_bot": False}

    clean_surface = surface if surface in VALID_SURFACES else "app"
    clean_event = re.sub(r"[^a-z0-9_.-]", "", event_type.strip().lower())[:48] or "event"
    clean_path = (path or "/").strip()[:256]

    ts = now_utc or datetime.now(UTC)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    ts = ts.astimezone(UTC)
    occurred_at = ts.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    occurred_date = ts.strftime("%Y-%m-%d")

    salt = get_or_create_analytics_salt(conn)
    ua_info = classify_user_agent(user_agent)
    visitor_hash, session_hash = compute_visitor_and_session_hashes(
        salt=salt,
        now_utc=ts,
        client_ip=client_ip,
        user_agent=user_agent or "",
        surface=clean_surface,
    )

    if dedup_window_sec > 0:
        cutoff = (ts - timedelta(seconds=dedup_window_sec)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        existing = conn.execute(
            """
            SELECT id FROM analytics_events
            WHERE visitor_hash = ?
              AND surface = ?
              AND event_type = ?
              AND path = ?
              AND COALESCE(asset_id, -1) = COALESCE(?, -1)
              AND occurred_at >= ?
            ORDER BY occurred_at DESC
            LIMIT 1
            """,
            (visitor_hash, clean_surface, clean_event, clean_path, asset_id, cutoff),
        ).fetchone()
        if existing is not None:
            return {"recorded": False, "reason": "dedup", "is_bot": bool(ua_info["is_bot"])}

    country_code, region = classify_client_network(
        client_ip,
        cf_country=cf_country,
        cf_region=cf_region,
        cf_city=cf_city,
    )
    ref_domain, ref_path = normalize_referrer(referrer, own_hosts=own_hosts)
    if utm_source and utm_source.strip() and ref_domain == "Direct":
        ref_domain = utm_source.strip()[:80]

    clamped_duration: int | None = None
    if duration_ms is not None and duration_ms > 0:
        clamped_duration = min(int(duration_ms), MAX_DWELL_MS)

    meta_str: str | None = None
    if meta:
        try:
            encoded = json.dumps(meta, separators=(",", ":"), ensure_ascii=False)
            meta_str = encoded[:1024]
        except Exception:
            meta_str = None

    client_kind = (client_kind_override or str(ua_info["client_kind"]))[:24]
    if clean_surface == "mobile" and not ua_info["is_bot"]:
        client_kind = "android"

    clean_screen = (screen_bucket or "").strip().lower()[:16] or None
    if clean_screen not in (None, "mobile", "tablet", "desktop", "4k+"):
        clean_screen = None

    conn.execute(
        """
        INSERT INTO analytics_events (
            occurred_at, occurred_date, surface, event_type, path,
            share_link_id, share_token, asset_id,
            visitor_hash, session_hash, actor_username, is_owner,
            client_kind, is_bot,
            referrer_domain, referrer_path,
            utm_source, utm_medium, utm_campaign,
            country_code, region,
            device_type, browser, os, screen_bucket,
            duration_ms, status_code, meta_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            occurred_at,
            occurred_date,
            clean_surface,
            clean_event,
            clean_path,
            share_link_id,
            (share_token or "").strip()[:120] or None,
            asset_id,
            visitor_hash,
            session_hash,
            (actor_username or "").strip()[:64] or None,
            1 if is_owner else 0,
            client_kind,
            1 if ua_info["is_bot"] else 0,
            ref_domain,
            ref_path,
            (utm_source or "").strip()[:64] or None,
            (utm_medium or "").strip()[:64] or None,
            (utm_campaign or "").strip()[:80] or None,
            country_code,
            region,
            ua_info["device_type"],
            ua_info["browser"],
            ua_info["os"],
            clean_screen,
            clamped_duration,
            int(status_code) if status_code is not None else None,
            meta_str,
        ),
    )
    return {
        "recorded": True,
        "is_bot": bool(ua_info["is_bot"]),
        "visitor_hash": visitor_hash,
        "session_hash": session_hash,
    }


def record_engagement_duration(
    conn: sqlite3.Connection,
    *,
    surface: str,
    path: str,
    client_ip: str,
    user_agent: str | None,
    duration_ms: int,
    now_utc: datetime | None = None,
) -> bool:
    """Attach dwell duration_ms to the visitor's most recent view event for this path (last 30m)."""
    if duration_ms <= 0:
        return False
    clamped = min(int(duration_ms), MAX_DWELL_MS)
    ts = now_utc or datetime.now(UTC)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    ts = ts.astimezone(UTC)

    clean_surface = surface if surface in VALID_SURFACES else "app"
    clean_path = (path or "/").strip()[:256]
    salt = get_or_create_analytics_salt(conn)
    visitor_hash, _ = compute_visitor_and_session_hashes(
        salt=salt,
        now_utc=ts,
        client_ip=client_ip,
        user_agent=user_agent or "",
        surface=clean_surface,
    )
    cutoff = (ts - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    row = conn.execute(
        """
        SELECT id, duration_ms
        FROM analytics_events
        WHERE visitor_hash = ?
          AND surface = ?
          AND path = ?
          AND event_type IN ('page_view', 'view_change')
          AND occurred_at >= ?
        ORDER BY occurred_at DESC
        LIMIT 1
        """,
        (visitor_hash, clean_surface, clean_path, cutoff),
    ).fetchone()
    if row is None:
        return False
    prev_ms = int(row["duration_ms"] or 0)
    merged = min(MAX_DWELL_MS, max(prev_ms, clamped))
    conn.execute(
        "UPDATE analytics_events SET duration_ms = ? WHERE id = ?",
        (merged, int(row["id"])),
    )
    return True


def compact_and_prune_analytics(
    conn: sqlite3.Connection,
    *,
    retention_days: int | None = None,
    now_utc: datetime | None = None,
) -> dict[str, int]:
    """Roll up raw analytics_events older than retention_days into daily rollups and prune raw rows."""
    cfg = get_analytics_settings(conn)
    keep_days = max(7, int(retention_days if retention_days is not None else cfg["retention_days"]))
    ts = now_utc or datetime.now(UTC)
    cutoff_date = (ts.astimezone(UTC) - timedelta(days=keep_days)).strftime("%Y-%m-%d")

    rollup_rows = conn.execute(
        """
        SELECT
            occurred_date AS rollup_date,
            surface,
            COALESCE(share_link_id, 0) AS share_link_id,
            COALESCE(share_token, '') AS share_token,
            path,
            event_type,
            is_bot,
            is_owner,
            COUNT(*) AS events_count,
            COUNT(DISTINCT visitor_hash) AS unique_visitors
        FROM analytics_events
        WHERE occurred_date < ?
        GROUP BY occurred_date, surface, COALESCE(share_link_id, 0),
                 COALESCE(share_token, ''), path, event_type, is_bot, is_owner
        """,
        (cutoff_date,),
    ).fetchall()

    for r in rollup_rows:
        conn.execute(
            """
            INSERT INTO analytics_daily_rollups (
                rollup_date, surface, share_link_id, share_token, path,
                event_type, is_bot, is_owner, events_count, unique_visitors
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(rollup_date, surface, share_link_id, share_token, path, event_type, is_bot, is_owner)
            DO UPDATE SET
                events_count = analytics_daily_rollups.events_count + excluded.events_count,
                unique_visitors = analytics_daily_rollups.unique_visitors + excluded.unique_visitors
            """,
            (
                r["rollup_date"],
                r["surface"],
                int(r["share_link_id"]),
                str(r["share_token"]),
                str(r["path"]),
                str(r["event_type"]),
                int(r["is_bot"]),
                int(r["is_owner"]),
                int(r["events_count"]),
                int(r["unique_visitors"]),
            ),
        )

    cur = conn.execute("DELETE FROM analytics_events WHERE occurred_date < ?", (cutoff_date,))
    return {
        "rollups_upserted": len(rollup_rows),
        "raw_events_pruned": int(cur.rowcount or 0),
        "retention_days": keep_days,
    }


def purge_all_analytics(conn: sqlite3.Connection) -> dict[str, int]:
    """Delete all analytics raw events and daily rollups (owner reset action)."""
    c1 = conn.execute("DELETE FROM analytics_events")
    c2 = conn.execute("DELETE FROM analytics_daily_rollups")
    return {
        "raw_events_deleted": int(c1.rowcount or 0),
        "rollups_deleted": int(c2.rowcount or 0),
    }


def _resolve_range_window(
    range_key: str,
    now_utc: datetime,
) -> tuple[str | None, str | None, str | None, str]:
    """Return (start_iso, prev_start_iso, prev_end_iso, granularity) for a range key."""
    rk = range_key if range_key in VALID_RANGES else "30d"
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    if rk == "24h":
        start = now_utc - timedelta(hours=24)
        prev_start = start - timedelta(hours=24)
        return (
            start.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
            prev_start.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
            start.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
            "hour",
        )
    days_map = {"7d": 7, "30d": 30, "90d": 90}
    if rk in days_map:
        d = days_map[rk]
        start = now_utc - timedelta(days=d)
        prev_start = start - timedelta(days=d)
        return (
            start.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
            prev_start.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
            start.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
            "day",
        )
    return None, None, now_iso, "day"


def _build_where_clause(
    *,
    start_iso: str | None,
    end_iso: str | None,
    surface: str,
    include_owner: bool,
    include_bots: bool,
    share_link_id: int | None,
    alias: str = "e",
) -> tuple[str, list[Any]]:
    clauses: list[str] = ["1 = 1"]
    params: list[Any] = []
    if start_iso is not None:
        clauses.append(f"{alias}.occurred_at >= ?")
        params.append(start_iso)
    if end_iso is not None:
        clauses.append(f"{alias}.occurred_at < ?")
        params.append(end_iso)
    if surface in VALID_SURFACES:
        clauses.append(f"{alias}.surface = ?")
        params.append(surface)
    if not include_bots:
        clauses.append(f"{alias}.is_bot = 0")
    if not include_owner and surface in ("share", "about"):
        clauses.append(f"{alias}.is_owner = 0")
    elif not include_owner and surface == "all":
        # When viewing All Traffic with "Hide my public visits", still keep app/mobile usage
        # (since app/mobile ARE owner sessions) while hiding owner clicks on public /about & /s/*
        clauses.append(f"({alias}.surface IN ('app', 'mobile') OR {alias}.is_owner = 0)")
    if share_link_id is not None:
        clauses.append(f"{alias}.share_link_id = ?")
        params.append(int(share_link_id))
    return " AND ".join(clauses), params


def _pct_delta(current: int | float, previous: int | float) -> float | None:
    if previous <= 0:
        return 100.0 if current > 0 else 0.0
    return round(((current - previous) / previous) * 100.0, 1)


def _compute_period_kpis(
    conn: sqlite3.Connection,
    *,
    start_iso: str | None,
    end_iso: str | None,
    surface: str,
    include_owner: bool,
    include_bots: bool,
    share_link_id: int | None,
) -> dict[str, Any]:
    where_sql, params = _build_where_clause(
        start_iso=start_iso,
        end_iso=end_iso,
        surface=surface,
        include_owner=include_owner,
        include_bots=include_bots,
        share_link_id=share_link_id,
    )
    row = conn.execute(
        f"""
        SELECT
            SUM(CASE WHEN e.event_type IN ('page_view', 'view_change') THEN 1 ELSE 0 END) AS views,
            COUNT(*) AS total_events,
            COUNT(DISTINCT e.visitor_hash) AS unique_visitors,
            COUNT(DISTINCT e.session_hash) AS sessions,
            SUM(CASE WHEN e.event_type = 'zip_download' THEN 1 ELSE 0 END) AS zip_downloads,
            SUM(CASE WHEN e.event_type = 'photo_download' THEN 1 ELSE 0 END) AS photo_downloads,
            SUM(CASE WHEN e.event_type = 'lightbox_open' THEN 1 ELSE 0 END) AS lightbox_opens,
            SUM(CASE WHEN e.event_type = 'favorite' THEN 1 ELSE 0 END) AS favorites,
            SUM(CASE WHEN e.event_type = 'note' THEN 1 ELSE 0 END) AS notes,
            SUM(CASE WHEN e.event_type = 'api_error' THEN 1 ELSE 0 END) AS api_errors,
            AVG(CASE WHEN e.duration_ms IS NOT NULL AND e.duration_ms > 0 THEN e.duration_ms END) AS avg_duration_ms
        FROM analytics_events e
        WHERE {where_sql}
        """,
        params,
    ).fetchone()

    views = int((row["views"] if row else 0) or 0)
    total_events = int((row["total_events"] if row else 0) or 0)
    unique_visitors = int((row["unique_visitors"] if row else 0) or 0)
    sessions = int((row["sessions"] if row else 0) or 0)
    zip_dl = int((row["zip_downloads"] if row else 0) or 0)
    photo_dl = int((row["photo_downloads"] if row else 0) or 0)
    lightbox_opens = int((row["lightbox_opens"] if row else 0) or 0)
    favorites = int((row["favorites"] if row else 0) or 0)
    notes = int((row["notes"] if row else 0) or 0)
    api_errors = int((row["api_errors"] if row else 0) or 0)
    avg_duration_ms = int(round(float(row["avg_duration_ms"] or 0))) if row and row["avg_duration_ms"] else 0

    # Include compacted daily rollups for long ranges ('90d' or 'all')
    if start_iso is None or (end_iso is None):
        r_clauses = ["1 = 1"]
        r_params: list[Any] = []
        if start_iso is not None:
            r_clauses.append("rollup_date >= ?")
            r_params.append(start_iso[:10])
        if end_iso is not None:
            r_clauses.append("rollup_date < ?")
            r_params.append(end_iso[:10])
        if surface in VALID_SURFACES:
            r_clauses.append("surface = ?")
            r_params.append(surface)
        if not include_bots:
            r_clauses.append("is_bot = 0")
        if not include_owner and surface in ("share", "about"):
            r_clauses.append("is_owner = 0")
        elif not include_owner and surface == "all":
            r_clauses.append("(surface IN ('app', 'mobile') OR is_owner = 0)")
        if share_link_id is not None:
            r_clauses.append("share_link_id = ?")
            r_params.append(int(share_link_id))
        r_row = conn.execute(
            f"""
            SELECT
                SUM(CASE WHEN event_type IN ('page_view', 'view_change') THEN events_count ELSE 0 END) AS views,
                SUM(events_count) AS total_events,
                SUM(CASE WHEN event_type IN ('page_view', 'view_change') THEN unique_visitors ELSE 0 END) AS unique_visitors,
                SUM(CASE WHEN event_type = 'zip_download' THEN events_count ELSE 0 END) AS zip_downloads,
                SUM(CASE WHEN event_type = 'photo_download' THEN events_count ELSE 0 END) AS photo_downloads,
                SUM(CASE WHEN event_type = 'lightbox_open' THEN events_count ELSE 0 END) AS lightbox_opens,
                SUM(CASE WHEN event_type = 'favorite' THEN events_count ELSE 0 END) AS favorites,
                SUM(CASE WHEN event_type = 'note' THEN events_count ELSE 0 END) AS notes
            FROM analytics_daily_rollups
            WHERE {' AND '.join(r_clauses)}
            """,
            r_params,
        ).fetchone()
        if r_row is not None and (r_row["total_events"] or 0) > 0:
            views += int(r_row["views"] or 0)
            total_events += int(r_row["total_events"] or 0)
            unique_visitors += int(r_row["unique_visitors"] or 0)
            zip_dl += int(r_row["zip_downloads"] or 0)
            photo_dl += int(r_row["photo_downloads"] or 0)
            lightbox_opens += int(r_row["lightbox_opens"] or 0)
            favorites += int(r_row["favorites"] or 0)
            notes += int(r_row["notes"] or 0)

    # Bounce rate: sessions with strictly 1 event and dwell < 10s
    bounce_rate_pct = 0.0
    if sessions > 0:
        bounced_row = conn.execute(
            f"""
            SELECT COUNT(*) AS bounced FROM (
                SELECT e.session_hash
                FROM analytics_events e
                WHERE {where_sql}
                GROUP BY e.session_hash
                HAVING COUNT(*) = 1 AND COALESCE(MAX(e.duration_ms), 0) < 10000
            )
            """,
            params,
        ).fetchone()
        bounced = int((bounced_row["bounced"] if bounced_row else 0) or 0)
        bounce_rate_pct = round((bounced / sessions) * 100.0, 1)

    return {
        "views": views,
        "total_events": total_events,
        "unique_visitors": unique_visitors,
        "sessions": sessions,
        "downloads": zip_dl + photo_dl,
        "zip_downloads": zip_dl,
        "photo_downloads": photo_dl,
        "lightbox_opens": lightbox_opens,
        "favorites": favorites,
        "notes": notes,
        "api_errors": api_errors,
        "avg_duration_ms": avg_duration_ms,
        "views_per_session": round(views / sessions, 2) if sessions > 0 else 0.0,
        "bounce_rate_pct": bounce_rate_pct,
    }


def _build_sparklines_14d(
    conn: sqlite3.Connection,
    *,
    share_link_ids: list[int],
    include_owner: bool,
    now_utc: datetime,
) -> dict[int, list[int]]:
    """Build 14-day daily view sparklines for a set of share links in a single query."""
    if not share_link_ids:
        return {}
    today = now_utc.astimezone(UTC).date()
    days = [(today - timedelta(days=i)).isoformat() for i in range(13, -1, -1)]
    day_idx = {d: i for i, d in enumerate(days)}
    start_date = days[0]

    placeholders = ",".join("?" for _ in share_link_ids)
    owner_clause = "" if include_owner else "AND is_owner = 0"
    rows = conn.execute(
        f"""
        SELECT share_link_id, occurred_date, COUNT(*) AS cnt
        FROM analytics_events
        WHERE share_link_id IN ({placeholders})
          AND is_bot = 0
          {owner_clause}
          AND event_type IN ('page_view', 'view_change')
          AND occurred_date >= ?
        GROUP BY share_link_id, occurred_date
        """,
        [*share_link_ids, start_date],
    ).fetchall()

    out: dict[int, list[int]] = {sid: [0] * 14 for sid in share_link_ids}
    for r in rows:
        sid = int(r["share_link_id"])
        idx = day_idx.get(str(r["occurred_date"]))
        if idx is not None and sid in out:
            out[sid][idx] = int(r["cnt"])
    return out


def get_shares_analytics_summary(
    conn: sqlite3.Connection,
    *,
    range_key: str = "30d",
    include_owner: bool = False,
    now_utc: datetime | None = None,
) -> dict[int, dict[str, Any]]:
    """Return batch per-share KPIs + 14-day sparklines keyed by share_link_id for SharedLinksView."""
    ts = now_utc or datetime.now(UTC)
    start_iso, _, _, _ = _resolve_range_window(range_key, ts)

    link_rows = conn.execute("SELECT id, view_count FROM shared_links").fetchall()
    link_ids = [int(r["id"]) for r in link_rows]
    lifetime_map = {int(r["id"]): int(r["view_count"] or 0) for r in link_rows}
    if not link_ids:
        return {}

    where_sql, params = _build_where_clause(
        start_iso=start_iso,
        end_iso=None,
        surface="share",
        include_owner=include_owner,
        include_bots=False,
        share_link_id=None,
    )
    rows = conn.execute(
        f"""
        SELECT
            e.share_link_id,
            SUM(CASE WHEN e.event_type IN ('page_view', 'view_change') THEN 1 ELSE 0 END) AS views,
            COUNT(DISTINCT e.visitor_hash) AS unique_visitors,
            SUM(CASE WHEN e.event_type = 'zip_download' THEN 1 ELSE 0 END) AS zip_downloads,
            SUM(CASE WHEN e.event_type = 'photo_download' THEN 1 ELSE 0 END) AS photo_downloads,
            SUM(CASE WHEN e.event_type = 'lightbox_open' THEN 1 ELSE 0 END) AS lightbox_opens,
            SUM(CASE WHEN e.event_type = 'favorite' THEN 1 ELSE 0 END) AS favorites,
            SUM(CASE WHEN e.event_type = 'note' THEN 1 ELSE 0 END) AS notes,
            MAX(e.occurred_at) AS last_viewed_at
        FROM analytics_events e
        WHERE {where_sql} AND e.share_link_id IS NOT NULL
        GROUP BY e.share_link_id
        """,
        params,
    ).fetchall()

    sparklines = _build_sparklines_14d(
        conn, share_link_ids=link_ids, include_owner=include_owner, now_utc=ts
    )

    stats_by_id: dict[int, dict[str, Any]] = {}
    for sid in link_ids:
        stats_by_id[sid] = {
            "share_link_id": sid,
            "lifetime_views": lifetime_map.get(sid, 0),
            "views": 0,
            "unique_visitors": 0,
            "zip_downloads": 0,
            "photo_downloads": 0,
            "total_downloads": 0,
            "lightbox_opens": 0,
            "favorites": 0,
            "notes": 0,
            "last_viewed_at": None,
            "sparkline_14d": sparklines.get(sid, [0] * 14),
        }

    for r in rows:
        sid = int(r["share_link_id"])
        zip_dl = int(r["zip_downloads"] or 0)
        photo_dl = int(r["photo_downloads"] or 0)
        stats_by_id[sid] = {
            "share_link_id": sid,
            "lifetime_views": lifetime_map.get(sid, 0),
            "views": int(r["views"] or 0),
            "unique_visitors": int(r["unique_visitors"] or 0),
            "zip_downloads": zip_dl,
            "photo_downloads": photo_dl,
            "total_downloads": zip_dl + photo_dl,
            "lightbox_opens": int(r["lightbox_opens"] or 0),
            "favorites": int(r["favorites"] or 0),
            "notes": int(r["notes"] or 0),
            "last_viewed_at": r["last_viewed_at"],
            "sparkline_14d": sparklines.get(sid, [0] * 14),
        }
    return stats_by_id


def get_analytics_overview(
    conn: sqlite3.Connection,
    *,
    range_key: str = "30d",
    surface: str = "all",
    include_owner: bool = False,
    include_bots: bool = False,
    share_link_id: int | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Build full Umami/Plausible-grade analytics overview payload."""
    ts = now_utc or datetime.now(UTC)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    ts = ts.astimezone(UTC)

    rk = range_key if range_key in VALID_RANGES else "30d"
    sf = surface if surface in VALID_SURFACES else "all"
    if share_link_id is not None:
        sf = "share"

    start_iso, prev_start_iso, prev_end_iso, granularity = _resolve_range_window(rk, ts)
    where_sql, params = _build_where_clause(
        start_iso=start_iso,
        end_iso=None,
        surface=sf,
        include_owner=include_owner,
        include_bots=include_bots,
        share_link_id=share_link_id,
    )

    current = _compute_period_kpis(
        conn,
        start_iso=start_iso,
        end_iso=None,
        surface=sf,
        include_owner=include_owner,
        include_bots=include_bots,
        share_link_id=share_link_id,
    )
    if prev_start_iso is not None and prev_end_iso is not None:
        prev = _compute_period_kpis(
            conn,
            start_iso=prev_start_iso,
            end_iso=prev_end_iso,
            surface=sf,
            include_owner=include_owner,
            include_bots=include_bots,
            share_link_id=share_link_id,
        )
        views_delta = _pct_delta(current["views"], prev["views"])
        visitors_delta = _pct_delta(current["unique_visitors"], prev["unique_visitors"])
        downloads_delta = _pct_delta(current["downloads"], prev["downloads"])
        sessions_delta = _pct_delta(current["sessions"], prev["sessions"])
    else:
        views_delta = visitors_delta = downloads_delta = sessions_delta = None

    # Active visitors in last 5 minutes (human)
    active_cutoff = (ts - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    active_where, active_params = _build_where_clause(
        start_iso=active_cutoff,
        end_iso=None,
        surface=sf,
        include_owner=include_owner,
        include_bots=False,
        share_link_id=share_link_id,
    )
    active_row = conn.execute(
        f"SELECT COUNT(DISTINCT e.visitor_hash) AS active FROM analytics_events e WHERE {active_where}",
        active_params,
    ).fetchone()
    active_now = int((active_row["active"] if active_row else 0) or 0)

    # Bot hits in same period (always computed so user sees crawler traffic separately)
    bot_clauses = ["e.is_bot = 1"]
    bot_params: list[Any] = []
    if start_iso is not None:
        bot_clauses.append("e.occurred_at >= ?")
        bot_params.append(start_iso)
    if sf in VALID_SURFACES:
        bot_clauses.append("e.surface = ?")
        bot_params.append(sf)
    if share_link_id is not None:
        bot_clauses.append("e.share_link_id = ?")
        bot_params.append(int(share_link_id))
    bot_row = conn.execute(
        f"SELECT COUNT(*) AS cnt FROM analytics_events e WHERE {' AND '.join(bot_clauses)}",
        bot_params,
    ).fetchone()
    bot_hits = int((bot_row["cnt"] if bot_row else 0) or 0)

    # 1. Time-series (zero-filled hourly for 24h, daily for 7d/30d/90d/all)
    if granularity == "hour":
        bucket_expr = "substr(e.occurred_at, 1, 13) || ':00Z'"
        bucket_keys = [
            (ts.replace(minute=0, second=0, microsecond=0) - timedelta(hours=i)).strftime(
                "%Y-%m-%dT%H:00Z"
            )
            for i in range(23, -1, -1)
        ]
    else:
        bucket_expr = "e.occurred_date"
        if rk in ("7d", "30d", "90d"):
            n_days = {"7d": 7, "30d": 30, "90d": 90}[rk]
            today = ts.date()
            bucket_keys = [(today - timedelta(days=i)).isoformat() for i in range(n_days - 1, -1, -1)]
        else:
            # All-time: span from earliest event/rollup date to today (at least 14 days)
            first_raw = conn.execute(
                f"SELECT MIN(e.occurred_date) AS d FROM analytics_events e WHERE {where_sql}",
                params,
            ).fetchone()
            first_rollup = conn.execute(
                "SELECT MIN(rollup_date) AS d FROM analytics_daily_rollups"
            ).fetchone()
            candidates = [
                str(r["d"])
                for r in (first_raw, first_rollup)
                if r is not None and r["d"]
            ]
            first_date_str = min(candidates) if candidates else None
            today = ts.date()
            if first_date_str:
                try:
                    start_d = datetime.strptime(first_date_str, "%Y-%m-%d").date()
                except ValueError:
                    start_d = today - timedelta(days=29)
            else:
                start_d = today - timedelta(days=13)
            span_days = max(13, min(365, (today - start_d).days))
            bucket_keys = [
                (today - timedelta(days=i)).isoformat() for i in range(span_days, -1, -1)
            ]

    ts_rows = conn.execute(
        f"""
        SELECT
            {bucket_expr} AS bucket,
            SUM(CASE WHEN e.event_type IN ('page_view', 'view_change') THEN 1 ELSE 0 END) AS views,
            COUNT(DISTINCT e.visitor_hash) AS unique_visitors,
            SUM(CASE WHEN e.event_type IN ('zip_download', 'photo_download') THEN 1 ELSE 0 END) AS downloads,
            SUM(CASE WHEN e.surface IN ('app', 'mobile') AND e.event_type IN ('page_view', 'view_change') THEN 1 ELSE 0 END) AS app_views,
            SUM(CASE WHEN e.surface = 'about' AND e.event_type IN ('page_view', 'view_change') THEN 1 ELSE 0 END) AS about_views,
            SUM(CASE WHEN e.surface = 'share' AND e.event_type IN ('page_view', 'view_change') THEN 1 ELSE 0 END) AS share_views
        FROM analytics_events e
        WHERE {where_sql}
        GROUP BY bucket
        ORDER BY bucket ASC
        """,
        params,
    ).fetchall()

    ts_map: dict[str, dict[str, Any]] = {
        bk: {
            "bucket": bk,
            "views": 0,
            "unique_visitors": 0,
            "downloads": 0,
            "app_views": 0,
            "about_views": 0,
            "share_views": 0,
        }
        for bk in bucket_keys
    }
    for r in ts_rows:
        bk = str(r["bucket"])
        if bk not in ts_map:
            ts_map[bk] = {
                "bucket": bk,
                "views": 0,
                "unique_visitors": 0,
                "downloads": 0,
                "app_views": 0,
                "about_views": 0,
                "share_views": 0,
            }
        ts_map[bk]["views"] += int(r["views"] or 0)
        ts_map[bk]["unique_visitors"] += int(r["unique_visitors"] or 0)
        ts_map[bk]["downloads"] += int(r["downloads"] or 0)
        ts_map[bk]["app_views"] += int(r["app_views"] or 0)
        ts_map[bk]["about_views"] += int(r["about_views"] or 0)
        ts_map[bk]["share_views"] += int(r["share_views"] or 0)

    # Merge permanent daily rollups into daily timeseries for pruned historical dates
    if granularity == "day":
        r_clauses = ["1 = 1"]
        r_params: list[Any] = []
        if start_iso is not None:
            r_clauses.append("rollup_date >= ?")
            r_params.append(start_iso[:10])
        if sf in VALID_SURFACES:
            r_clauses.append("surface = ?")
            r_params.append(sf)
        if not include_bots:
            r_clauses.append("is_bot = 0")
        if not include_owner and sf in ("share", "about"):
            r_clauses.append("is_owner = 0")
        elif not include_owner and sf == "all":
            r_clauses.append("(surface IN ('app', 'mobile') OR is_owner = 0)")
        if share_link_id is not None:
            r_clauses.append("share_link_id = ?")
            r_params.append(int(share_link_id))
        r_ts_rows = conn.execute(
            f"""
            SELECT
                rollup_date AS bucket,
                SUM(CASE WHEN event_type IN ('page_view', 'view_change') THEN events_count ELSE 0 END) AS views,
                SUM(CASE WHEN event_type IN ('page_view', 'view_change') THEN unique_visitors ELSE 0 END) AS unique_visitors,
                SUM(CASE WHEN event_type IN ('zip_download', 'photo_download') THEN events_count ELSE 0 END) AS downloads,
                SUM(CASE WHEN surface IN ('app', 'mobile') AND event_type IN ('page_view', 'view_change') THEN events_count ELSE 0 END) AS app_views,
                SUM(CASE WHEN surface = 'about' AND event_type IN ('page_view', 'view_change') THEN events_count ELSE 0 END) AS about_views,
                SUM(CASE WHEN surface = 'share' AND event_type IN ('page_view', 'view_change') THEN events_count ELSE 0 END) AS share_views
            FROM analytics_daily_rollups
            WHERE {' AND '.join(r_clauses)}
            GROUP BY rollup_date
            """,
            r_params,
        ).fetchall()
        for r in r_ts_rows:
            bk = str(r["bucket"])
            if bk not in ts_map:
                ts_map[bk] = {
                    "bucket": bk,
                    "views": 0,
                    "unique_visitors": 0,
                    "downloads": 0,
                    "app_views": 0,
                    "about_views": 0,
                    "share_views": 0,
                }
            ts_map[bk]["views"] += int(r["views"] or 0)
            ts_map[bk]["unique_visitors"] += int(r["unique_visitors"] or 0)
            ts_map[bk]["downloads"] += int(r["downloads"] or 0)
            ts_map[bk]["app_views"] += int(r["app_views"] or 0)
            ts_map[bk]["about_views"] += int(r["about_views"] or 0)
            ts_map[bk]["share_views"] += int(r["share_views"] or 0)

    timeseries = [ts_map[k] for k in sorted(ts_map.keys())]

    # 2. Surface breakdown
    surf_rows = conn.execute(
        f"""
        SELECT
            e.surface,
            SUM(CASE WHEN e.event_type IN ('page_view', 'view_change') THEN 1 ELSE 0 END) AS views,
            COUNT(*) AS events,
            COUNT(DISTINCT e.visitor_hash) AS unique_visitors
        FROM analytics_events e
        WHERE {where_sql}
        GROUP BY e.surface
        ORDER BY views DESC, events DESC
        """,
        params,
    ).fetchall()
    total_surface_views = sum(int(r["views"] or 0) for r in surf_rows) or 1
    surfaces = [
        {
            "surface": str(r["surface"]),
            "label": {
                "share": "Share Galleries",
                "about": "About & Homepage",
                "app": "Mirrormere App",
                "mobile": "Android App",
            }.get(str(r["surface"]), str(r["surface"])),
            "views": int(r["views"] or 0),
            "events": int(r["events"] or 0),
            "unique_visitors": int(r["unique_visitors"] or 0),
            "share_pct": round((int(r["views"] or 0) / total_surface_views) * 100.0, 1),
        }
        for r in surf_rows
    ]

    # 3. Top Share Galleries (with 14d sparklines)
    share_where, share_params = _build_where_clause(
        start_iso=start_iso,
        end_iso=None,
        surface="share",
        include_owner=include_owner,
        include_bots=include_bots,
        share_link_id=share_link_id,
    )
    share_rows = conn.execute(
        f"""
        SELECT
            sl.id AS share_link_id,
            sl.token,
            sl.title,
            sl.status,
            sl.view_count AS lifetime_views,
            COALESCE(SUM(CASE WHEN e.event_type IN ('page_view', 'view_change') THEN 1 ELSE 0 END), 0) AS views,
            COUNT(DISTINCT e.visitor_hash) AS unique_visitors,
            COALESCE(SUM(CASE WHEN e.event_type = 'zip_download' THEN 1 ELSE 0 END), 0) AS zip_downloads,
            COALESCE(SUM(CASE WHEN e.event_type = 'photo_download' THEN 1 ELSE 0 END), 0) AS photo_downloads,
            COALESCE(SUM(CASE WHEN e.event_type = 'lightbox_open' THEN 1 ELSE 0 END), 0) AS lightbox_opens,
            COALESCE(SUM(CASE WHEN e.event_type = 'favorite' THEN 1 ELSE 0 END), 0) AS favorites,
            COALESCE(SUM(CASE WHEN e.event_type = 'note' THEN 1 ELSE 0 END), 0) AS notes,
            MAX(e.occurred_at) AS last_viewed_at
        FROM shared_links sl
        LEFT JOIN analytics_events e
            ON e.share_link_id = sl.id AND {share_where}
        {'WHERE sl.id = ?' if share_link_id is not None else ''}
        GROUP BY sl.id
        ORDER BY views DESC, unique_visitors DESC, sl.view_count DESC, sl.created_at DESC
        LIMIT 25
        """,
        [*share_params, *([int(share_link_id)] if share_link_id is not None else [])],
    ).fetchall()
    top_share_ids = [int(r["share_link_id"]) for r in share_rows]
    sparklines = _build_sparklines_14d(
        conn, share_link_ids=top_share_ids, include_owner=include_owner, now_utc=ts
    )
    top_shares = [
        {
            "share_link_id": int(r["share_link_id"]),
            "token": str(r["token"]),
            "title": str(r["title"]),
            "status": str(r["status"]),
            "lifetime_views": int(r["lifetime_views"] or 0),
            "views": int(r["views"] or 0),
            "unique_visitors": int(r["unique_visitors"] or 0),
            "zip_downloads": int(r["zip_downloads"] or 0),
            "photo_downloads": int(r["photo_downloads"] or 0),
            "total_downloads": int(r["zip_downloads"] or 0) + int(r["photo_downloads"] or 0),
            "lightbox_opens": int(r["lightbox_opens"] or 0),
            "favorites": int(r["favorites"] or 0),
            "notes": int(r["notes"] or 0),
            "last_viewed_at": r["last_viewed_at"],
            "sparkline_14d": sparklines.get(int(r["share_link_id"]), [0] * 14),
        }
        for r in share_rows
    ]

    # 4. Top Pages / App Views
    page_rows = conn.execute(
        f"""
        SELECT
            e.path,
            e.surface,
            MAX(sl.title) AS share_title,
            COUNT(*) AS views,
            COUNT(DISTINCT e.visitor_hash) AS unique_visitors,
            AVG(CASE WHEN e.duration_ms IS NOT NULL AND e.duration_ms > 0 THEN e.duration_ms END) AS avg_duration_ms
        FROM analytics_events e
        LEFT JOIN shared_links sl ON sl.id = e.share_link_id
        WHERE {where_sql} AND e.event_type IN ('page_view', 'view_change')
        GROUP BY e.path, e.surface
        ORDER BY views DESC, unique_visitors DESC
        LIMIT 15
        """,
        params,
    ).fetchall()
    total_page_views = sum(int(r["views"] or 0) for r in page_rows) or 1
    top_pages = [
        {
            "path": str(r["path"]),
            "surface": str(r["surface"]),
            "label": page_display_label(str(r["path"]), str(r["surface"]), r["share_title"]),
            "views": int(r["views"] or 0),
            "unique_visitors": int(r["unique_visitors"] or 0),
            "avg_duration_ms": int(round(float(r["avg_duration_ms"] or 0))) if r["avg_duration_ms"] else 0,
            "share_pct": round((int(r["views"] or 0) / total_page_views) * 100.0, 1),
        }
        for r in page_rows
    ]

    # 5. Referrers
    ref_rows = conn.execute(
        f"""
        SELECT
            COALESCE(e.referrer_domain, 'Direct') AS referrer,
            COUNT(*) AS views,
            COUNT(DISTINCT e.visitor_hash) AS unique_visitors
        FROM analytics_events e
        WHERE {where_sql} AND e.event_type IN ('page_view', 'view_change')
        GROUP BY COALESCE(e.referrer_domain, 'Direct')
        ORDER BY views DESC, unique_visitors DESC
        LIMIT 15
        """,
        params,
    ).fetchall()
    ref_total = sum(int(r["views"] or 0) for r in ref_rows) or 1
    referrers = [
        {
            "referrer": str(r["referrer"]),
            "views": int(r["views"] or 0),
            "unique_visitors": int(r["unique_visitors"] or 0),
            "share_pct": round((int(r["views"] or 0) / ref_total) * 100.0, 1),
        }
        for r in ref_rows
    ]

    # 6. Countries & Networks
    country_rows = conn.execute(
        f"""
        SELECT
            COALESCE(e.country_code, 'UNK') AS country_code,
            COUNT(*) AS views,
            COUNT(DISTINCT e.visitor_hash) AS unique_visitors
        FROM analytics_events e
        WHERE {where_sql}
        GROUP BY COALESCE(e.country_code, 'UNK')
        ORDER BY unique_visitors DESC, views DESC
        LIMIT 15
        """,
        params,
    ).fetchall()
    c_total = sum(int(r["views"] or 0) for r in country_rows) or 1
    countries = [
        {
            "country_code": str(r["country_code"]),
            "label": country_display_name(str(r["country_code"])),
            "views": int(r["views"] or 0),
            "unique_visitors": int(r["unique_visitors"] or 0),
            "share_pct": round((int(r["views"] or 0) / c_total) * 100.0, 1),
        }
        for r in country_rows
    ]

    # 7. Devices, Browsers, OS
    def _dim_breakdown(col: str, fallback: str) -> list[dict[str, Any]]:
        d_rows = conn.execute(
            f"""
            SELECT
                COALESCE(e.{col}, ?) AS label,
                COUNT(*) AS views,
                COUNT(DISTINCT e.visitor_hash) AS unique_visitors
            FROM analytics_events e
            WHERE {where_sql}
            GROUP BY COALESCE(e.{col}, ?)
            ORDER BY unique_visitors DESC, views DESC
            LIMIT 10
            """,
            [fallback, *params, fallback],
        ).fetchall()
        d_total = sum(int(r["views"] or 0) for r in d_rows) or 1
        return [
            {
                "label": str(r["label"]),
                "views": int(r["views"] or 0),
                "unique_visitors": int(r["unique_visitors"] or 0),
                "share_pct": round((int(r["views"] or 0) / d_total) * 100.0, 1),
            }
            for r in d_rows
        ]

    devices = {
        "device_types": _dim_breakdown("device_type", "desktop"),
        "browsers": _dim_breakdown("browser", "Other"),
        "operating_systems": _dim_breakdown("os", "Other"),
    }

    # 8. Feature Actions & Authenticated App Usage
    feat_rows = conn.execute(
        f"""
        SELECT
            e.event_type,
            COUNT(*) AS count,
            COUNT(DISTINCT e.visitor_hash) AS unique_visitors
        FROM analytics_events e
        WHERE {where_sql} AND e.event_type NOT IN ('page_view', 'view_change')
        GROUP BY e.event_type
        ORDER BY count DESC
        LIMIT 16
        """,
        params,
    ).fetchall()
    features = [
        {
            "event_type": str(r["event_type"]),
            "label": _FEATURE_LABELS.get(str(r["event_type"]), str(r["event_type"]).replace("_", " ").title()),
            "count": int(r["count"] or 0),
            "unique_visitors": int(r["unique_visitors"] or 0),
        }
        for r in feat_rows
    ]

    actor_rows = conn.execute(
        f"""
        SELECT
            COALESCE(e.actor_username, 'local') AS actor,
            e.client_kind,
            COUNT(*) AS events,
            SUM(CASE WHEN e.event_type IN ('page_view', 'view_change') THEN 1 ELSE 0 END) AS views,
            MAX(e.occurred_at) AS last_seen_at
        FROM analytics_events e
        WHERE {where_sql} AND e.surface IN ('app', 'mobile')
        GROUP BY COALESCE(e.actor_username, 'local'), e.client_kind
        ORDER BY events DESC
        LIMIT 12
        """,
        params,
    ).fetchall()
    actors = [
        {
            "actor": str(r["actor"]),
            "client_kind": str(r["client_kind"]),
            "events": int(r["events"] or 0),
            "views": int(r["views"] or 0),
            "last_seen_at": r["last_seen_at"],
        }
        for r in actor_rows
    ]

    # 9. Top Viewed / Downloaded / Hearted Share Photos
    photo_rows = conn.execute(
        f"""
        SELECT
            e.asset_id,
            MAX(e.share_token) AS share_token,
            MAX(sl.title) AS share_title,
            MAX(a.rel_path) AS rel_path,
            SUM(CASE WHEN e.event_type = 'lightbox_open' THEN 1 ELSE 0 END) AS lightbox_opens,
            SUM(CASE WHEN e.event_type = 'photo_download' THEN 1 ELSE 0 END) AS downloads,
            SUM(CASE WHEN e.event_type = 'favorite' THEN 1 ELSE 0 END) AS favorites,
            COUNT(DISTINCT e.visitor_hash) AS unique_visitors
        FROM analytics_events e
        LEFT JOIN assets a ON a.id = e.asset_id
        LEFT JOIN shared_links sl ON sl.id = e.share_link_id
        WHERE {where_sql} AND e.asset_id IS NOT NULL
        GROUP BY e.asset_id
        ORDER BY (lightbox_opens + downloads * 3 + favorites * 2) DESC, unique_visitors DESC
        LIMIT 16
        """,
        params,
    ).fetchall()
    top_photos = [
        {
            "asset_id": int(r["asset_id"]),
            "filename": str(r["rel_path"]).rsplit("/", 1)[-1] if r["rel_path"] else f"Photo #{r['asset_id']}",
            "share_token": r["share_token"],
            "share_title": r["share_title"],
            "thumb_url": f"/media/{int(r['asset_id'])}/thumb?size=256",
            "lightbox_opens": int(r["lightbox_opens"] or 0),
            "downloads": int(r["downloads"] or 0),
            "favorites": int(r["favorites"] or 0),
            "unique_visitors": int(r["unique_visitors"] or 0),
        }
        for r in photo_rows
    ]

    # 10. Recent Activity Feed (latest 50 events, zero PII)
    recent_rows = conn.execute(
        f"""
        SELECT
            e.id, e.occurred_at, e.surface, e.event_type, e.path,
            e.share_link_id, e.share_token, e.asset_id,
            e.actor_username, e.is_owner, e.client_kind, e.is_bot,
            e.referrer_domain, e.country_code, e.region,
            e.device_type, e.browser, e.os, e.duration_ms, e.status_code, e.meta_json,
            sl.title AS share_title,
            a.rel_path AS asset_rel_path
        FROM analytics_events e
        LEFT JOIN shared_links sl ON sl.id = e.share_link_id
        LEFT JOIN assets a ON a.id = e.asset_id
        WHERE {where_sql}
        ORDER BY e.occurred_at DESC
        LIMIT 50
        """,
        params,
    ).fetchall()
    recent_events: list[dict[str, Any]] = []
    for r in recent_rows:
        meta_parsed: dict[str, Any] | None = None
        if r["meta_json"]:
            try:
                loaded = json.loads(str(r["meta_json"]))
                if isinstance(loaded, dict):
                    meta_parsed = loaded
            except Exception:
                meta_parsed = None
        recent_events.append(
            {
                "id": int(r["id"]),
                "occurred_at": str(r["occurred_at"]),
                "surface": str(r["surface"]),
                "event_type": str(r["event_type"]),
                "event_label": _FEATURE_LABELS.get(
                    str(r["event_type"]),
                    "Page View" if r["event_type"] == "page_view" else (
                        "View Open" if r["event_type"] == "view_change" else str(r["event_type"])
                    ),
                ),
                "path": str(r["path"]),
                "target_label": page_display_label(str(r["path"]), str(r["surface"]), r["share_title"]),
                "share_link_id": int(r["share_link_id"]) if r["share_link_id"] is not None else None,
                "share_token": r["share_token"],
                "asset_id": int(r["asset_id"]) if r["asset_id"] is not None else None,
                "asset_filename": (
                    str(r["asset_rel_path"]).rsplit("/", 1)[-1] if r["asset_rel_path"] else None
                ),
                "actor_username": r["actor_username"],
                "is_owner": bool(r["is_owner"]),
                "client_kind": str(r["client_kind"]),
                "is_bot": bool(r["is_bot"]),
                "referrer": str(r["referrer_domain"] or "Direct"),
                "country_code": str(r["country_code"] or "UNK"),
                "country_label": country_display_name(r["country_code"]),
                "region": r["region"],
                "device_type": str(r["device_type"] or "desktop"),
                "browser": str(r["browser"] or "Other"),
                "os": str(r["os"] or "Other"),
                "duration_ms": int(r["duration_ms"]) if r["duration_ms"] is not None else None,
                "status_code": int(r["status_code"]) if r["status_code"] is not None else None,
                "meta": meta_parsed,
            }
        )

    # Focused share metadata when drilling down
    selected_share: dict[str, Any] | None = None
    if share_link_id is not None and top_shares:
        selected_share = top_shares[0]

    return {
        "range": rk,
        "surface": sf,
        "granularity": granularity,
        "include_owner": include_owner,
        "include_bots": include_bots,
        "share_link_id": share_link_id,
        "selected_share": selected_share,
        "settings": get_analytics_settings(conn),
        "summary": {
            **current,
            "active_now": active_now,
            "bot_hits": bot_hits,
            "views_delta_pct": views_delta,
            "visitors_delta_pct": visitors_delta,
            "downloads_delta_pct": downloads_delta,
            "sessions_delta_pct": sessions_delta,
        },
        "timeseries": timeseries,
        "surfaces": surfaces,
        "top_shares": top_shares,
        "top_pages": top_pages,
        "referrers": referrers,
        "countries": countries,
        "devices": devices,
        "features": features,
        "actors": actors,
        "top_photos": top_photos,
        "recent_events": recent_events,
    }


def _csv_safe(val: Any) -> str:
    s = "" if val is None else str(val)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def export_analytics_csv(
    conn: sqlite3.Connection,
    *,
    range_key: str = "30d",
    surface: str = "all",
    include_owner: bool = False,
    include_bots: bool = False,
    share_link_id: int | None = None,
    limit: int = 25_000,
    now_utc: datetime | None = None,
) -> str:
    """Export filtered analytics events as RFC-4180 CSV (formula-injection safe)."""
    ts = now_utc or datetime.now(UTC)
    start_iso, _, _, _ = _resolve_range_window(range_key, ts)
    where_sql, params = _build_where_clause(
        start_iso=start_iso,
        end_iso=None,
        surface=surface if share_link_id is None else "share",
        include_owner=include_owner,
        include_bots=include_bots,
        share_link_id=share_link_id,
    )
    rows = conn.execute(
        f"""
        SELECT
            e.occurred_at, e.surface, e.event_type, e.path,
            COALESCE(sl.title, '') AS share_title,
            COALESCE(e.share_token, '') AS share_token,
            COALESCE(e.asset_id, '') AS asset_id,
            COALESCE(e.actor_username, '') AS actor,
            e.is_owner, e.client_kind, e.is_bot,
            COALESCE(e.referrer_domain, 'Direct') AS referrer,
            COALESCE(e.country_code, 'UNK') AS country,
            COALESCE(e.region, '') AS region,
            COALESCE(e.device_type, '') AS device,
            COALESCE(e.browser, '') AS browser,
            COALESCE(e.os, '') AS os,
            COALESCE(e.duration_ms, '') AS duration_ms,
            COALESCE(e.status_code, '') AS status_code
        FROM analytics_events e
        LEFT JOIN shared_links sl ON sl.id = e.share_link_id
        WHERE {where_sql}
        ORDER BY e.occurred_at DESC
        LIMIT ?
        """,
        [*params, int(limit)],
    ).fetchall()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "occurred_at",
            "surface",
            "event_type",
            "path",
            "share_title",
            "share_token",
            "asset_id",
            "actor",
            "is_owner",
            "client_kind",
            "is_bot",
            "referrer",
            "country",
            "region",
            "device",
            "browser",
            "os",
            "duration_ms",
            "status_code",
        ]
    )
    cols = (
        "occurred_at",
        "surface",
        "event_type",
        "path",
        "share_title",
        "share_token",
        "asset_id",
        "actor",
        "is_owner",
        "client_kind",
        "is_bot",
        "referrer",
        "country",
        "region",
        "device",
        "browser",
        "os",
        "duration_ms",
        "status_code",
    )
    for r in rows:
        writer.writerow([_csv_safe(r[col]) for col in cols])
    return buf.getvalue()
