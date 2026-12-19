-- ============================================================================
-- MIRRORMERE SPRINT 2C MIGRATION (Migration 0009)
-- T3.1 Likeness Provenance on asset_variants,
-- T3.3 Gated Pets & Non-Human Entities (entity_type + pet_detect job_type),
-- T3.4 Syncthing Drop-In Inbox on libraries, & Sprint 2C default app_settings
-- ============================================================================
-- Preserves all existing rows, foreign-key references, indexes, and the
-- append-only immutability triggers on ai_usage_ledger.

-- ============================================================================
-- T3.1: LIKENESS PROVENANCE ON GENERATIVE VARIANTS
-- ============================================================================

ALTER TABLE asset_variants ADD COLUMN reference_face_ids_json TEXT;
ALTER TABLE asset_variants ADD COLUMN is_ai_generated INTEGER NOT NULL DEFAULT 1
    CHECK (is_ai_generated IN (0, 1));

-- ============================================================================
-- T3.3: PETS & NON-HUMAN RECURRING ENTITIES (ENTITY_TYPE ISOLATION)
-- ============================================================================

ALTER TABLE people ADD COLUMN entity_type TEXT NOT NULL DEFAULT 'person'
    CHECK (entity_type IN ('person', 'pet'));

ALTER TABLE face_detections ADD COLUMN entity_type TEXT NOT NULL DEFAULT 'person'
    CHECK (entity_type IN ('person', 'pet'));

ALTER TABLE face_clusters ADD COLUMN entity_type TEXT NOT NULL DEFAULT 'person'
    CHECK (entity_type IN ('person', 'pet'));

CREATE INDEX IF NOT EXISTS idx_people_entity_type
    ON people(entity_type, is_favorite DESC, sort_name ASC)
    WHERE is_hidden = 0 AND merged_into_person_id IS NULL;

CREATE INDEX IF NOT EXISTS idx_faces_entity_type
    ON face_detections(entity_type, assignment_state, asset_id)
    WHERE assignment_state != 'ignored_non_face';

-- ============================================================================
-- T3.3: EXPAND jobs.job_type CHECK TO INCLUDE 'pet_detect' (FK-SAFE REBUILD)
-- ============================================================================

CREATE TABLE jobs_v9 (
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

INSERT INTO jobs_v9 (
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
ALTER TABLE jobs_v9 RENAME TO jobs;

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
-- T3.4: SYNCTHING DROP-IN INBOX METADATA ON LIBRARIES
-- ============================================================================

ALTER TABLE libraries ADD COLUMN is_inbox INTEGER NOT NULL DEFAULT 0
    CHECK (is_inbox IN (0, 1));
ALTER TABLE libraries ADD COLUMN settle_seconds INTEGER NOT NULL DEFAULT 5
    CHECK (settle_seconds >= 0);

-- ============================================================================
-- SPRINT 2C DEFAULT APPLICATION SETTINGS
-- ============================================================================

INSERT OR IGNORE INTO app_settings (key, value_json) VALUES
    ('pet_reid_enabled',      'true'),
    ('likeness_refs_default', 'true'),
    ('xmp_ai_provenance',     'true');
