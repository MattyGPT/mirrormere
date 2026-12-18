-- ============================================================================
-- MIRRORMERE MILESTONE 4 MIGRATION (Migration 0004)
-- Dual-Track Non-Destructive Edits, XMP Export & 5-Layer Cloud Guardrails
-- ============================================================================

-- Track 1 / Track 2 edit proposal enrichment columns
ALTER TABLE edit_proposals ADD COLUMN target_bbox_json TEXT;
ALTER TABLE edit_proposals ADD COLUMN cleanup_instruction TEXT;

-- Versioned parametric edit stack provenance & notes
ALTER TABLE asset_edit_stacks ADD COLUMN source TEXT NOT NULL DEFAULT 'user';
ALTER TABLE asset_edit_stacks ADD COLUMN note TEXT;

-- Generative variant prompt alias & active display flag
ALTER TABLE asset_variants ADD COLUMN prompt_text TEXT;
ALTER TABLE asset_variants ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1));

-- Expand ai_usage_ledger status CHECK to include 'blocked_unapproved' while
-- preserving all existing rows, FK references, and append-only immutability triggers.
CREATE TABLE ai_usage_ledger_m4 (
    id                      INTEGER PRIMARY KEY,
    approval_id             INTEGER REFERENCES ai_approvals(id),
    asset_id                INTEGER REFERENCES assets(id) ON DELETE SET NULL,
    job_id                  INTEGER,
    provider                TEXT NOT NULL,
    model_id                TEXT NOT NULL,
    operation_type          TEXT NOT NULL,
    proxy_width             INTEGER,
    proxy_height            INTEGER,
    proxy_bytes             INTEGER,
    input_tokens            INTEGER NOT NULL DEFAULT 0,
    output_tokens           INTEGER NOT NULL DEFAULT 0,
    image_tokens            INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd      REAL NOT NULL CHECK (estimated_cost_usd >= 0.0),
    latency_ms              INTEGER,
    http_status             INTEGER,
    status                  TEXT NOT NULL CHECK (status IN (
                                'succeeded',
                                'failed',
                                'blocked_offline',
                                'blocked_budget',
                                'blocked_unapproved'
                            )),
    error_message           TEXT,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    CHECK (status = 'blocked_unapproved' OR approval_id IS NOT NULL)
) STRICT;

INSERT INTO ai_usage_ledger_m4 (
    id, approval_id, asset_id, job_id, provider, model_id, operation_type,
    proxy_width, proxy_height, proxy_bytes, input_tokens, output_tokens,
    image_tokens, estimated_cost_usd, latency_ms, http_status, status,
    error_message, created_at
)
SELECT
    id, approval_id, asset_id, job_id, provider, model_id, operation_type,
    proxy_width, proxy_height, proxy_bytes, input_tokens, output_tokens,
    image_tokens, estimated_cost_usd, latency_ms, http_status, status,
    error_message, created_at
FROM ai_usage_ledger;

DROP TRIGGER IF EXISTS trg_ai_usage_ledger_no_update;
DROP TRIGGER IF EXISTS trg_ai_usage_ledger_no_delete;
DROP TABLE ai_usage_ledger;
ALTER TABLE ai_usage_ledger_m4 RENAME TO ai_usage_ledger;

CREATE INDEX idx_ai_ledger_month ON ai_usage_ledger(created_at DESC, provider, status);

CREATE TRIGGER trg_ai_usage_ledger_no_update BEFORE UPDATE ON ai_usage_ledger BEGIN
    SELECT RAISE(ABORT, 'ai_usage_ledger is append-only');
END;

CREATE TRIGGER trg_ai_usage_ledger_no_delete BEFORE DELETE ON ai_usage_ledger BEGIN
    SELECT RAISE(ABORT, 'ai_usage_ledger is append-only');
END;

-- ============================================================================
-- MILESTONE 4 INDEXES & DEFAULT SETTINGS
-- ============================================================================

CREATE INDEX IF NOT EXISTS idx_edit_stacks_asset_ver
    ON asset_edit_stacks(asset_id, version DESC);

CREATE INDEX IF NOT EXISTS idx_variants_asset_active
    ON asset_variants(asset_id, is_active, created_at DESC);

INSERT OR IGNORE INTO app_settings (key, value_json) VALUES
    ('cloud_model_default',      'gemini-4-neon'),
    ('cloud_model_cleanup',      'gemini-nano-banana-3'),
    ('cloud_monthly_budget_usd', '25.0'),
    ('xmp_export_mode',          'export_bundle'),
    ('xmp_naming_style',         'standard_stem');
