-- ============================================================================
-- MIRRORMERE MULTI-CHANNEL SHARING HUB MIGRATION (Migration 0013)
-- Shared album links, linked asset memberships, and pluggable share destinations
-- ============================================================================

CREATE TABLE IF NOT EXISTS shared_links (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    token           TEXT NOT NULL UNIQUE,
    title           TEXT NOT NULL,
    provider        TEXT NOT NULL DEFAULT 'tailscale_lan',
    status          TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'revoked', 'expired')),
    strip_metadata  INTEGER NOT NULL DEFAULT 1,
    bake_edits      INTEGER NOT NULL DEFAULT 1,
    size_preset     TEXT NOT NULL DEFAULT '2k',
    allow_download  INTEGER NOT NULL DEFAULT 1,
    password_hash   TEXT,
    expires_at      TEXT,
    external_url    TEXT,
    view_count      INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    revoked_at      TEXT
);

CREATE TABLE IF NOT EXISTS shared_link_assets (
    link_id         INTEGER NOT NULL REFERENCES shared_links(id) ON DELETE CASCADE,
    asset_id        INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    position        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (link_id, asset_id)
);

CREATE TABLE IF NOT EXISTS share_destinations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    provider        TEXT NOT NULL CHECK(provider IN (
                        'tailscale_lan',
                        'encrypted_gallery',
                        's3_r2',
                        'self_hosted_static'
                    )),
    config_json     TEXT NOT NULL DEFAULT '{}',
    is_default      INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_shared_links_token
    ON shared_links(token);

CREATE INDEX IF NOT EXISTS idx_shared_links_status_created
    ON shared_links(status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_shared_link_assets_link_pos
    ON shared_link_assets(link_id, position);
