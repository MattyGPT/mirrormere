-- ============================================================================
-- MIRRORMERE SPRINT 2B MIGRATION (Migration 0008)
-- T2.2 Video Intelligence (Keyframes, Sprite Sheets, Transcripts & FTS5),
-- T2.4 On-Demand Local AI Masks, T2.3 "Ask Mirrormere" Cloud Op & audio_cpu Lane
-- ============================================================================
-- Preserves all existing rows, foreign-key references, indexes, and the
-- append-only immutability triggers on ai_usage_ledger.

-- ============================================================================
-- T2.2: VIDEO INTELLIGENCE (SPRITES, KEYFRAMES, VECTOR INDEX & TRANSCRIPTS)
-- ============================================================================

ALTER TABLE assets ADD COLUMN video_sprite_rel_path TEXT;
ALTER TABLE assets ADD COLUMN video_sprite_meta_json TEXT;

CREATE TABLE IF NOT EXISTS video_keyframes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id        INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    timestamp_sec   REAL NOT NULL,
    rel_path        TEXT NOT NULL,
    width           INTEGER NOT NULL DEFAULT 0,
    height          INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_video_keyframes_asset_ts
    ON video_keyframes(asset_id, timestamp_sec);

CREATE VIRTUAL TABLE IF NOT EXISTS vec_video_keyframes USING vec0(
    keyframe_id     INTEGER PRIMARY KEY,
    asset_id        INTEGER,
    timestamp_sec   FLOAT,
    embedding       float[512] distance_metric=cosine
);

CREATE TRIGGER IF NOT EXISTS trg_video_keyframes_delete_vec AFTER DELETE ON video_keyframes BEGIN
    DELETE FROM vec_video_keyframes WHERE keyframe_id = old.id;
END;

CREATE TABLE IF NOT EXISTS video_transcripts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id        INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    start_sec       REAL NOT NULL,
    end_sec         REAL NOT NULL,
    text            TEXT NOT NULL,
    language        TEXT,
    model_version   TEXT NOT NULL DEFAULT 'faster-whisper',
    created_at      TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_video_transcripts_asset_start
    ON video_transcripts(asset_id, start_sec);

-- Mirror spoken video transcripts into asset_search_docs + fts_assets (9th column)
ALTER TABLE asset_search_docs ADD COLUMN transcript_text TEXT NOT NULL DEFAULT '';

DROP TRIGGER IF EXISTS trg_asset_search_docs_ai;
DROP TRIGGER IF EXISTS trg_asset_search_docs_ad;
DROP TRIGGER IF EXISTS trg_asset_search_docs_au;
DROP TABLE IF EXISTS fts_assets;

CREATE VIRTUAL TABLE fts_assets USING fts5(
    title_caption,
    vlm_description,
    tags_text,
    people_names,
    location_text,
    camera_text,
    path_text,
    ocr_text,
    transcript_text,
    content='asset_search_docs',
    content_rowid='asset_id',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER trg_asset_search_docs_ai AFTER INSERT ON asset_search_docs BEGIN
    INSERT INTO fts_assets(
        rowid, title_caption, vlm_description, tags_text, people_names,
        location_text, camera_text, path_text, ocr_text, transcript_text
    )
    VALUES (
        new.asset_id, new.title_caption, new.vlm_description, new.tags_text, new.people_names,
        new.location_text, new.camera_text, new.path_text, new.ocr_text, new.transcript_text
    );
END;

CREATE TRIGGER trg_asset_search_docs_ad AFTER DELETE ON asset_search_docs BEGIN
    INSERT INTO fts_assets(
        fts_assets, rowid, title_caption, vlm_description, tags_text, people_names,
        location_text, camera_text, path_text, ocr_text, transcript_text
    )
    VALUES (
        'delete', old.asset_id, old.title_caption, old.vlm_description, old.tags_text, old.people_names,
        old.location_text, old.camera_text, old.path_text, old.ocr_text, old.transcript_text
    );
END;

CREATE TRIGGER trg_asset_search_docs_au AFTER UPDATE ON asset_search_docs BEGIN
    INSERT INTO fts_assets(
        fts_assets, rowid, title_caption, vlm_description, tags_text, people_names,
        location_text, camera_text, path_text, ocr_text, transcript_text
    )
    VALUES (
        'delete', old.asset_id, old.title_caption, old.vlm_description, old.tags_text, old.people_names,
        old.location_text, old.camera_text, old.path_text, old.ocr_text, old.transcript_text
    );
    INSERT INTO fts_assets(
        rowid, title_caption, vlm_description, tags_text, people_names,
        location_text, camera_text, path_text, ocr_text, transcript_text
    )
    VALUES (
        new.asset_id, new.title_caption, new.vlm_description, new.tags_text, new.people_names,
        new.location_text, new.camera_text, new.path_text, new.ocr_text, new.transcript_text
    );
END;

INSERT INTO fts_assets(fts_assets) VALUES('rebuild');

-- ============================================================================
-- T2.4: CACHED ON-DEMAND LOCAL AI MASKS (SUBJECT, SKY, DEPTH)
-- ============================================================================

CREATE TABLE IF NOT EXISTS asset_masks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id        INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    mask_type       TEXT NOT NULL CHECK (mask_type IN (
                        'subject',
                        'background',
                        'sky',
                        'depth_foreground',
                        'depth_background'
                    )),
    rel_path        TEXT NOT NULL,
    width           INTEGER NOT NULL,
    height          INTEGER NOT NULL,
    engine          TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    UNIQUE(asset_id, mask_type)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_asset_masks_asset
    ON asset_masks(asset_id);

-- ============================================================================
-- PIPELINE LANES, AI APPROVALS & JOBS SCHEMA EXPANSION (FK-SAFE REBUILDS)
-- ============================================================================

-- 1. Expand pipeline_lanes.lane CHECK to include 'audio_cpu'
CREATE TABLE pipeline_lanes_v8 (
    lane                    TEXT PRIMARY KEY
                            CHECK (lane IN (
                                'ui_urgent',
                                'ingest_fast',
                                'thumbs',
                                'visual_embed_cpu',
                                'face_cpu',
                                'ocr_cpu',
                                'audio_cpu',
                                'vlm_local',
                                'cloud_optin'
                            )),
    lane_order              INTEGER NOT NULL UNIQUE,
    state                   TEXT NOT NULL DEFAULT 'running'
                            CHECK (state IN ('running', 'paused_user', 'paused_circuit_breaker', 'paused_offline')),
    concurrency_limit       INTEGER NOT NULL CHECK (concurrency_limit >= 1),
    circuit_state           TEXT NOT NULL DEFAULT 'closed'
                            CHECK (circuit_state IN ('closed', 'open', 'half_open')),
    circuit_open_until      INTEGER,
    consecutive_failures    INTEGER NOT NULL DEFAULT 0,
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

INSERT INTO pipeline_lanes_v8 (
    lane, lane_order, state, concurrency_limit,
    circuit_state, circuit_open_until, consecutive_failures, updated_at
)
SELECT
    lane, lane_order, state, concurrency_limit,
    circuit_state, circuit_open_until, consecutive_failures, updated_at
FROM pipeline_lanes;

DROP TABLE pipeline_lanes;
ALTER TABLE pipeline_lanes_v8 RENAME TO pipeline_lanes;

INSERT OR IGNORE INTO pipeline_lanes (
    lane, lane_order, state, concurrency_limit,
    circuit_state, circuit_open_until, consecutive_failures, updated_at
) VALUES
    ('audio_cpu', 48, 'running', 1, 'closed', NULL, 0, datetime('now'));

-- 2. Expand ai_approvals.operation_type CHECK to include 'cloud_ask'
--    (and allow scope_type='query' / asset_count=0 for text+metadata conversational Ask)
CREATE TABLE ai_approvals_v8 (
    id                      INTEGER PRIMARY KEY,
    scope_type              TEXT NOT NULL CHECK (scope_type IN ('asset', 'batch', 'burst', 'collection', 'book', 'query')),
    operation_type          TEXT NOT NULL CHECK (operation_type IN (
                                'cloud_burst_score',
                                'cloud_edit_propose',
                                'cloud_book_curate',
                                'cloud_cleanup_nano',
                                'cloud_synthesize_best',
                                'cloud_ask'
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

INSERT INTO ai_approvals_v8 (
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
ALTER TABLE ai_approvals_v8 RENAME TO ai_approvals;

CREATE INDEX idx_ai_approvals_status ON ai_approvals(status, expires_at);

-- 3. Expand jobs.job_type CHECK to include 'video_keyframes', 'video_transcribe', and 'cloud_ask'
CREATE TABLE jobs_v8 (
    id                  INTEGER PRIMARY KEY,
    lane                TEXT NOT NULL REFERENCES pipeline_lanes(lane),
    job_type            TEXT NOT NULL CHECK (job_type IN (
                            'scan_dir', 'ingest_asset', 'exif_extract', 'hash_compute',
                            'geonames_resolve', 'thumb_gen', 'burst_group',
                            'visual_embed', 'face_detect', 'face_cluster', 'ocr_extract',
                            'video_keyframes', 'video_transcribe',
                            'vlm_tag', 'text_embed',
                            'cloud_burst_score', 'cloud_edit_propose', 'cloud_book_curate',
                            'cloud_cleanup_nano', 'cloud_synthesize_best', 'cloud_ask',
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

INSERT INTO jobs_v8 (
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
ALTER TABLE jobs_v8 RENAME TO jobs;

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
-- SPRINT 2B DEFAULT APPLICATION SETTINGS
-- ============================================================================

INSERT OR IGNORE INTO app_settings (key, value_json) VALUES
    ('audio_transcription_enabled', 'false'),
    ('whisper_model',               'large-v3-turbo');
