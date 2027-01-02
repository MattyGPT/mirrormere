-- 0018_first_party_analytics.sql
-- Built-in privacy-first, cookie-less first-party analytics for Mirrormere App,
-- Public About/Homepage, and Individual Share Galleries (/s/<slug>).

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

CREATE INDEX IF NOT EXISTS idx_analytics_events_occurred_at
    ON analytics_events (occurred_at DESC);

CREATE INDEX IF NOT EXISTS idx_analytics_events_surface_date
    ON analytics_events (surface, is_bot, occurred_at);

CREATE INDEX IF NOT EXISTS idx_analytics_events_share_link
    ON analytics_events (share_link_id, occurred_at DESC)
    WHERE share_link_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_analytics_events_share_token
    ON analytics_events (share_token, occurred_at DESC)
    WHERE share_token IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_analytics_events_visitor_dedup
    ON analytics_events (visitor_hash, surface, event_type, occurred_at DESC);

CREATE INDEX IF NOT EXISTS idx_analytics_events_date
    ON analytics_events (occurred_date);

-- Permanent compacted daily rollups preserved after raw-event retention pruning.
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

CREATE INDEX IF NOT EXISTS idx_analytics_rollups_date_surface
    ON analytics_daily_rollups (rollup_date DESC, surface, is_bot);

CREATE INDEX IF NOT EXISTS idx_analytics_rollups_share
    ON analytics_daily_rollups (share_link_id, rollup_date DESC)
    WHERE share_link_id > 0;
