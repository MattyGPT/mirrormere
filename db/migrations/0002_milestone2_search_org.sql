-- ============================================================================
-- MIRRORMERE MILESTONE 2 MIGRATION (Migration 0002)
-- Hybrid Semantic Search, Deduplication, Burst Stacks, Collections, Trips & On This Day
-- ============================================================================

-- Track incremental CPU text-embedding state directly on asset_search_docs
ALTER TABLE asset_search_docs ADD COLUMN embedded_doc_sha256 TEXT;
ALTER TABLE asset_search_docs ADD COLUMN embedded_model_id TEXT;

-- Non-destructive duplicate review state & perceptual distance on asset_pairs
ALTER TABLE asset_pairs ADD COLUMN distance REAL;
ALTER TABLE asset_pairs ADD COLUMN resolved_state TEXT NOT NULL DEFAULT 'unresolved'
    CHECK (resolved_state IN ('unresolved', 'hidden_secondary', 'ignored_pair', 'kept_both'));
ALTER TABLE asset_pairs ADD COLUMN resolved_at TEXT;

-- Canonical idempotent dismissal key for "On This Day" memory groups (e.g. '2023-12-18')
ALTER TABLE memory_dismissals ADD COLUMN memory_key TEXT;

-- ============================================================================
-- MILESTONE 2 INDEXES
-- ============================================================================

CREATE INDEX IF NOT EXISTS idx_search_docs_needs_embed
    ON asset_search_docs(asset_id)
    WHERE embedded_doc_sha256 IS NULL OR embedded_doc_sha256 != doc_sha256;

CREATE INDEX IF NOT EXISTS idx_asset_pairs_dedup
    ON asset_pairs(pair_type, resolved_state, status, id)
    WHERE pair_type IN ('exact_duplicate', 'near_duplicate');

CREATE INDEX IF NOT EXISTS idx_burst_groups_best
    ON burst_groups(best_asset_id)
    WHERE best_asset_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_assets_burst_active
    ON assets(burst_group_id, id)
    WHERE status = 'active' AND primary_asset_id IS NULL AND burst_group_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_collections_type_updated
    ON collections(collection_type, updated_at DESC);

CREATE UNIQUE INDEX IF NOT EXISTS uq_memory_dismissals_key
    ON memory_dismissals(memory_key)
    WHERE memory_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_vlm_quality_active
    ON vlm_annotations(asset_id, quality_sharpness, quality_exposure, quality_framing)
    WHERE is_active = 1;

-- ============================================================================
-- MILESTONE 2 DEFAULT SETTINGS
-- ============================================================================

INSERT OR IGNORE INTO app_settings (key, value_json) VALUES
    ('text_embed_model',           'BAAI/bge-small-en-v1.5'),
    ('burst_window_seconds',       '3'),
    ('near_dup_hamming_threshold', '8');
