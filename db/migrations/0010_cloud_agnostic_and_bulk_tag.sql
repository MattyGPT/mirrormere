-- ============================================================================
-- MIRRORMERE CLOUD-AGNOSTIC AI & BULK CLOUD TAGGING MIGRATION (Migration 0010)
-- Provider-Agnostic Cloud AI (Google Gemini + OpenAI-Compatible APIs)
-- and Opt-In Bulk Cloud Tagging Augmentation ('cloud_vlm_tag')
-- ============================================================================
-- Preserves all existing rows, foreign-key references, indexes, and the
-- append-only immutability triggers on ai_usage_ledger (untouched).
-- Note: ai_approvals.provider (TEXT NOT NULL DEFAULT 'gemini') and
-- ai_usage_ledger.provider (TEXT NOT NULL) already exist from Migration 0001.

-- ============================================================================
-- 1. EXPAND ai_model_configs.provider CHECK TO INCLUDE 'openai_compat'
-- ============================================================================

CREATE TABLE ai_model_configs_v10 (
    id              INTEGER PRIMARY KEY,
    provider        TEXT NOT NULL CHECK (provider IN ('llama_server', 'onnx_local', 'gemini', 'openai_compat')),
    model_id        TEXT NOT NULL,
    task_type       TEXT NOT NULL CHECK (task_type IN ('vlm_tag', 'text_embed', 'image_embed', 'face_embed', 'cloud_critique', 'cloud_edit')),
    prompt_version  TEXT NOT NULL DEFAULT 'v1',
    schema_version  TEXT NOT NULL DEFAULT 'v1',
    embedding_dim   INTEGER,
    config_json     TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (provider, model_id, task_type, prompt_version, schema_version)
) STRICT;

INSERT INTO ai_model_configs_v10 (
    id, provider, model_id, task_type, prompt_version, schema_version,
    embedding_dim, config_json, created_at
)
SELECT
    id, provider, model_id, task_type, prompt_version, schema_version,
    embedding_dim, config_json, created_at
FROM ai_model_configs;

DROP TABLE ai_model_configs;
ALTER TABLE ai_model_configs_v10 RENAME TO ai_model_configs;

-- ============================================================================
-- 2. EXPAND ai_approvals.operation_type CHECK TO INCLUDE 'cloud_vlm_tag'
-- ============================================================================

CREATE TABLE ai_approvals_v10 (
    id                      INTEGER PRIMARY KEY,
    scope_type              TEXT NOT NULL CHECK (scope_type IN ('asset', 'batch', 'burst', 'collection', 'book', 'query')),
    operation_type          TEXT NOT NULL CHECK (operation_type IN (
                                'cloud_burst_score',
                                'cloud_edit_propose',
                                'cloud_book_curate',
                                'cloud_cleanup_nano',
                                'cloud_synthesize_best',
                                'cloud_ask',
                                'cloud_vlm_tag'
                            )),
    provider                TEXT NOT NULL DEFAULT 'gemini',
    model_id                TEXT NOT NULL,
    proxy_tier              TEXT NOT NULL DEFAULT 'vlm_1024'
                            CHECK (proxy_tier IN ('micro_320', 'grid_640', 'vlm_1024', 'loupe_2560')),
    max_proxy_long_edge     INTEGER NOT NULL DEFAULT 1024 CHECK (max_proxy_long_edge <= 2560),
    asset_count             INTEGER NOT NULL CHECK (asset_count >= 0),
    asset_ids_json          TEXT NOT NULL,
    estimated_input_tokens  INTEGER NOT NULL DEFAULT 0,
    estimated_output_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd      REAL NOT NULL CHECK (estimated_cost_usd >= 0.0),
    max_budget_usd          REAL NOT NULL CHECK (max_budget_usd >= estimated_cost_usd),
    status                  TEXT NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'approved', 'rejected', 'expired', 'consumed')),
    approved_at             TEXT,
    expires_at              TEXT,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    CHECK (asset_count >= 1 OR operation_type = 'cloud_ask')
) STRICT;

INSERT INTO ai_approvals_v10 (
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
ALTER TABLE ai_approvals_v10 RENAME TO ai_approvals;

CREATE INDEX idx_ai_approvals_status ON ai_approvals(status, expires_at);

-- ============================================================================
-- 3. EXPAND jobs.job_type CHECK TO INCLUDE 'cloud_vlm_tag' (FK-SAFE REBUILD)
-- ============================================================================

CREATE TABLE jobs_v10 (
    id                  INTEGER PRIMARY KEY,
    lane                TEXT NOT NULL REFERENCES pipeline_lanes(lane),
    job_type            TEXT NOT NULL CHECK (job_type IN (
                            'scan_dir', 'ingest_asset', 'exif_extract', 'hash_compute',
                            'geonames_resolve', 'thumb_gen', 'burst_group',
                            'visual_embed', 'face_detect', 'pet_detect', 'face_cluster', 'ocr_extract',
                            'video_keyframes', 'video_transcribe',
                            'vlm_tag', 'text_embed',
                            'cloud_burst_score', 'cloud_edit_propose', 'cloud_book_curate',
                            'cloud_cleanup_nano', 'cloud_synthesize_best', 'cloud_ask',
                            'cloud_vlm_tag',
                            'xmp_export'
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

INSERT INTO jobs_v10 (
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
ALTER TABLE jobs_v10 RENAME TO jobs;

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

-- ============================================================================
-- 4. BUMP DEFAULT cloud_optin CONCURRENCY TO 4 & SEED CLOUD PROVIDER SETTINGS
-- ============================================================================

UPDATE pipeline_lanes
SET concurrency_limit = 4,
    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
WHERE lane = 'cloud_optin' AND concurrency_limit <= 2;

INSERT OR IGNORE INTO app_settings (key, value_json) VALUES
    ('cloud_provider',                   'gemini'),
    ('openai_compat_base_url',           'https://api.openai.com/v1'),
    ('openai_compat_model',              'gpt-4.1-mini'),
    ('openai_compat_input_price_per_m',  '0.40'),
    ('openai_compat_output_price_per_m', '1.60'),
    ('cloud_tag_model',                  'gemini-3.8-flash'),
    ('cloud_concurrency',                '4');
