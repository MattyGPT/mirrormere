-- ============================================================================
-- MIRRORMERE BEST TAKE SYNTHESIS MIGRATION (Migration 0006)
-- Multi-Frame "Best Take" Photo Synthesis (cloud_synthesize_best) & Variants
-- ============================================================================
-- Preserves all existing rows, foreign-key references, indexes, and the
-- append-only immutability triggers on ai_usage_ledger.

-- 1. Expand ai_approvals.operation_type CHECK to include 'cloud_synthesize_best'
CREATE TABLE ai_approvals_v6 (
    id                      INTEGER PRIMARY KEY,
    scope_type              TEXT NOT NULL CHECK (scope_type IN ('asset', 'batch', 'burst', 'collection', 'book')),
    operation_type          TEXT NOT NULL CHECK (operation_type IN (
                                'cloud_burst_score',
                                'cloud_edit_propose',
                                'cloud_book_curate',
                                'cloud_cleanup_nano',
                                'cloud_synthesize_best'
                            )),
    provider                TEXT NOT NULL DEFAULT 'gemini',
    model_id                TEXT NOT NULL,
    proxy_tier              TEXT NOT NULL DEFAULT 'vlm_1024'
                            CHECK (proxy_tier IN ('micro_320', 'grid_640', 'vlm_1024', 'loupe_2560')),
    max_proxy_long_edge     INTEGER NOT NULL DEFAULT 1024 CHECK (max_proxy_long_edge <= 2560),
    asset_count             INTEGER NOT NULL CHECK (asset_count >= 1),
    asset_ids_json          TEXT NOT NULL,
    estimated_input_tokens  INTEGER NOT NULL DEFAULT 0,
    estimated_output_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd      REAL NOT NULL CHECK (estimated_cost_usd >= 0.0),
    max_budget_usd          REAL NOT NULL CHECK (max_budget_usd >= estimated_cost_usd),
    status                  TEXT NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'approved', 'rejected', 'expired', 'consumed')),
    approved_at             TEXT,
    expires_at              TEXT,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

INSERT INTO ai_approvals_v6 (
    id, scope_type, operation_type, provider, model_id, proxy_tier,
    max_proxy_long_edge, asset_count, asset_ids_json,
    estimated_input_tokens, estimated_output_tokens,
    estimated_cost_usd, max_budget_usd, status,
    approved_at, expires_at, created_at
)
SELECT
    id, scope_type, operation_type, provider, model_id, proxy_tier,
    max_proxy_long_edge, asset_count, asset_ids_json,
    estimated_input_tokens, estimated_output_tokens,
    estimated_cost_usd, max_budget_usd, status,
    approved_at, expires_at, created_at
FROM ai_approvals;

DROP TABLE ai_approvals;
ALTER TABLE ai_approvals_v6 RENAME TO ai_approvals;

CREATE INDEX idx_ai_approvals_status ON ai_approvals(status, expires_at);

-- 2. Expand asset_variants.variant_type CHECK to include 'best_take_synthesis'
--    and add source_asset_ids_json to record all source frames combined into the photo.
CREATE TABLE asset_variants_v6 (
    id                      INTEGER PRIMARY KEY,
    asset_id                INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    parent_variant_id       INTEGER REFERENCES asset_variants(id) ON DELETE SET NULL,
    variant_type            TEXT NOT NULL CHECK (variant_type IN (
                                'generative_cleanup',
                                'rendered_export',
                                'best_take_synthesis'
                            )),
    proposal_id             INTEGER REFERENCES edit_proposals(id) ON DELETE SET NULL,
    approval_id             INTEGER REFERENCES ai_approvals(id),
    usage_ledger_id         INTEGER REFERENCES ai_usage_ledger(id),
    model_id                TEXT,
    instruction_prompt      TEXT,
    mask_json               TEXT,
    rel_path                TEXT NOT NULL UNIQUE,
    format                  TEXT NOT NULL CHECK (format IN ('png', 'webp', 'jpeg', 'tiff')),
    width                   INTEGER NOT NULL,
    height                  INTEGER NOT NULL,
    byte_size               INTEGER NOT NULL,
    sha256                  TEXT NOT NULL,
    status                  TEXT NOT NULL DEFAULT 'proposed'
                            CHECK (status IN ('proposed', 'accepted', 'rejected', 'deleted')),
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    decided_at              TEXT,
    prompt_text             TEXT,
    is_active               INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    source_asset_ids_json   TEXT,
    CHECK (
        variant_type NOT IN ('generative_cleanup', 'best_take_synthesis')
        OR approval_id IS NOT NULL
    )
) STRICT;

INSERT INTO asset_variants_v6 (
    id, asset_id, parent_variant_id, variant_type, proposal_id, approval_id,
    usage_ledger_id, model_id, instruction_prompt, mask_json, rel_path,
    format, width, height, byte_size, sha256, status, created_at, decided_at,
    prompt_text, is_active, source_asset_ids_json
)
SELECT
    id, asset_id, parent_variant_id, variant_type, proposal_id, approval_id,
    usage_ledger_id, model_id, instruction_prompt, mask_json, rel_path,
    format, width, height, byte_size, sha256, status, created_at, decided_at,
    prompt_text, is_active, NULL
FROM asset_variants;

DROP TABLE asset_variants;
ALTER TABLE asset_variants_v6 RENAME TO asset_variants;

CREATE INDEX idx_variants_asset
    ON asset_variants(asset_id, status, created_at DESC);
CREATE INDEX idx_variants_asset_active
    ON asset_variants(asset_id, is_active, created_at DESC);
CREATE INDEX idx_variants_type_active
    ON asset_variants(variant_type, asset_id, created_at DESC)
    WHERE status != 'deleted';

-- 3. Expand jobs.job_type CHECK to include 'cloud_synthesize_best'
CREATE TABLE jobs_v6 (
    id                  INTEGER PRIMARY KEY,
    lane                TEXT NOT NULL REFERENCES pipeline_lanes(lane),
    job_type            TEXT NOT NULL CHECK (job_type IN (
                            'scan_dir', 'ingest_asset', 'exif_extract', 'hash_compute',
                            'geonames_resolve', 'thumb_gen', 'burst_group',
                            'face_detect', 'face_cluster', 'vlm_tag', 'text_embed',
                            'cloud_burst_score', 'cloud_edit_propose', 'cloud_book_curate',
                            'cloud_cleanup_nano', 'cloud_synthesize_best', 'xmp_export'
                        )),
    priority            INTEGER NOT NULL DEFAULT 100,
    asset_id            INTEGER REFERENCES assets(id) ON DELETE CASCADE,
    approval_id         INTEGER REFERENCES ai_approvals(id),
    dedupe_key          TEXT NOT NULL,
    payload_json        TEXT NOT NULL DEFAULT '{}',
    status              TEXT NOT NULL DEFAULT 'queued'
                        CHECK (status IN ('queued', 'leased', 'running', 'paused', 'succeeded', 'failed', 'dead_letter', 'cancelled')),
    attempts            INTEGER NOT NULL DEFAULT 0,
    max_attempts        INTEGER NOT NULL DEFAULT 5,
    run_after           INTEGER NOT NULL DEFAULT 0,
    worker_id           TEXT,
    leased_at           INTEGER,
    lease_expires_at    INTEGER,
    heartbeat_at        INTEGER,
    error_code          TEXT,
    last_error          TEXT,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    completed_at        TEXT,

    CHECK (lane != 'cloud_optin' OR approval_id IS NOT NULL)
) STRICT;

INSERT INTO jobs_v6 (
    id, lane, job_type, priority, asset_id, approval_id, dedupe_key,
    payload_json, status, attempts, max_attempts, run_after, worker_id,
    leased_at, lease_expires_at, heartbeat_at, error_code, last_error,
    created_at, updated_at, completed_at
)
SELECT
    id, lane, job_type, priority, asset_id, approval_id, dedupe_key,
    payload_json, status, attempts, max_attempts, run_after, worker_id,
    leased_at, lease_expires_at, heartbeat_at, error_code, last_error,
    created_at, updated_at, completed_at
FROM jobs;

DROP TABLE jobs;
ALTER TABLE jobs_v6 RENAME TO jobs;

CREATE INDEX idx_jobs_dequeue
    ON jobs(lane, priority ASC, run_after ASC, id ASC)
    WHERE status = 'queued';
CREATE INDEX idx_jobs_lease_expiry
    ON jobs(lease_expires_at ASC)
    WHERE status IN ('leased', 'running');
CREATE INDEX idx_jobs_asset
    ON jobs(asset_id)
    WHERE asset_id IS NOT NULL;
CREATE UNIQUE INDEX uq_jobs_active_dedupe
    ON jobs(dedupe_key)
    WHERE status IN ('queued', 'leased', 'running', 'paused');
CREATE INDEX idx_jobs_dead_letter
    ON jobs(updated_at DESC, id DESC)
    WHERE status = 'dead_letter';
