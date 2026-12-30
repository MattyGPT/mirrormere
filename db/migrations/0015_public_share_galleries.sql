-- ============================================================================
-- MIRRORMERE PUBLIC SHARE GALLERIES & OCI EDGE DELIVERY (Migration 0015)
-- Custom slugs, editorial themes, cover picker, guest favorites, and OCI edge sync
-- ============================================================================

ALTER TABLE shared_links ADD COLUMN slug TEXT;
ALTER TABLE shared_links ADD COLUMN description TEXT;
ALTER TABLE shared_links ADD COLUMN theme TEXT NOT NULL DEFAULT 'obsidian'
    CHECK(theme IN ('obsidian', 'paper', 'cinema'));
ALTER TABLE shared_links ADD COLUMN cover_asset_id INTEGER REFERENCES assets(id) ON DELETE SET NULL;
ALTER TABLE shared_links ADD COLUMN allow_favorites INTEGER NOT NULL DEFAULT 1;
ALTER TABLE shared_links ADD COLUMN edge_synced_at TEXT;
ALTER TABLE shared_links ADD COLUMN edge_status TEXT NOT NULL DEFAULT 'local'
    CHECK(edge_status IN ('local', 'bundled', 'synced', 'error'));
ALTER TABLE shared_links ADD COLUMN edge_error TEXT;
ALTER TABLE shared_links ADD COLUMN bundle_version TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS idx_shared_links_slug_unique
    ON shared_links(slug)
    WHERE slug IS NOT NULL;

CREATE TABLE IF NOT EXISTS shared_link_favorites (
    link_id         INTEGER NOT NULL REFERENCES shared_links(id) ON DELETE CASCADE,
    asset_id        INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    visitor_key     TEXT NOT NULL,
    visitor_name    TEXT,
    created_at      TEXT NOT NULL,
    PRIMARY KEY (link_id, asset_id, visitor_key)
);

CREATE INDEX IF NOT EXISTS idx_shared_link_favorites_link_asset
    ON shared_link_favorites(link_id, asset_id);
