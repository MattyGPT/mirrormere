-- ============================================================================
-- MIRRORMERE SPRINT 2A MIGRATION (Migration 0007)
-- T1.1 Blink/Eye Culling, T2.1 Image-Native Visual Embeddings + Aesthetic/Clutter,
-- T1.2 Offline Map R-Tree, T1.4 Local CPU OCR & Pipeline Lanes
-- ============================================================================
-- Preserves all existing rows, foreign-key references, indexes, and triggers.

-- ============================================================================
-- T1.1: EYE-OPEN / BLINK & SMILE CULLING METRICS ON face_detections
-- ============================================================================

ALTER TABLE face_detections ADD COLUMN ear_min REAL;
ALTER TABLE face_detections ADD COLUMN eye_sharpness REAL;
ALTER TABLE face_detections ADD COLUMN smile_score REAL;
ALTER TABLE face_detections ADD COLUMN is_blinking INTEGER NOT NULL DEFAULT 0
    CHECK (is_blinking IN (0, 1));

CREATE INDEX IF NOT EXISTS idx_faces_asset_blinking
    ON face_detections(asset_id)
    WHERE is_blinking = 1;

-- ============================================================================
-- T2.1: AESTHETIC / CLUTTER SCORES & 512-D IMAGE-NATIVE VISUAL EMBEDDINGS
-- ============================================================================

ALTER TABLE assets ADD COLUMN aesthetic_score REAL;
ALTER TABLE assets ADD COLUMN clutter_score REAL;
ALTER TABLE assets ADD COLUMN is_clutter_candidate INTEGER NOT NULL DEFAULT 0
    CHECK (is_clutter_candidate IN (0, 1));
ALTER TABLE assets ADD COLUMN visual_embedded_model TEXT;
ALTER TABLE assets ADD COLUMN visual_embedded_at TEXT;

CREATE INDEX IF NOT EXISTS idx_assets_needs_visual_embed
    ON assets(id)
    WHERE status = 'active' AND media_type = 'photo' AND visual_embedded_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_assets_aesthetic
    ON assets(aesthetic_score DESC, captured_at_utc DESC)
    WHERE status = 'active' AND primary_asset_id IS NULL AND aesthetic_score IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_assets_clutter
    ON assets(is_clutter_candidate, captured_at_utc DESC)
    WHERE status = 'active' AND primary_asset_id IS NULL;

CREATE VIRTUAL TABLE IF NOT EXISTS vec_image_embeddings USING vec0(
    asset_id        INTEGER PRIMARY KEY,
    library_id      INTEGER,
    captured_year   INTEGER,
    media_type      TEXT,
    embedding       float[512] distance_metric=cosine
);

-- ============================================================================
-- T1.2: OFFLINE MAP R-TREE INDEX & GPS BACKFILL
-- ============================================================================

CREATE VIRTUAL TABLE IF NOT EXISTS rtree_asset_gps USING rtree(
    asset_id,
    min_lat,
    max_lat,
    min_lon,
    max_lon
);

INSERT OR REPLACE INTO rtree_asset_gps (asset_id, min_lat, max_lat, min_lon, max_lon)
SELECT asset_id, gps_lat, gps_lat, gps_lon, gps_lon
FROM asset_metadata
WHERE gps_lat IS NOT NULL AND gps_lon IS NOT NULL;

CREATE TRIGGER IF NOT EXISTS trg_assets_delete_rtree_gps AFTER DELETE ON assets BEGIN
    DELETE FROM rtree_asset_gps WHERE asset_id = old.id;
END;

-- ============================================================================
-- T1.4: LOCAL CPU OCR STORAGE (RapidOCR PP-OCRv4/v5 ONNX)
-- ============================================================================

CREATE TABLE IF NOT EXISTS asset_ocr (
    asset_id        INTEGER PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
    full_text       TEXT NOT NULL DEFAULT '',
    blocks_json     TEXT NOT NULL DEFAULT '[]',
    model_version   TEXT NOT NULL,
    updated_at      TEXT NOT NULL
) STRICT;

-- ============================================================================
-- PIPELINE LANES & JOBS SCHEMA EXPANSION (FK-SAFE TABLE REBUILD)
-- ============================================================================

-- 1. Expand pipeline_lanes.lane CHECK to include 'visual_embed_cpu' and 'ocr_cpu'
CREATE TABLE pipeline_lanes_v7 (
    lane                    TEXT PRIMARY KEY
                            CHECK (lane IN (
                                'ui_urgent',
                                'ingest_fast',
                                'thumbs',
                                'visual_embed_cpu',
                                'face_cpu',
                                'ocr_cpu',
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

INSERT INTO pipeline_lanes_v7 (
    lane, lane_order, state, concurrency_limit,
    circuit_state, circuit_open_until, consecutive_failures, updated_at
)
SELECT
    lane, lane_order, state, concurrency_limit,
    circuit_state, circuit_open_until, consecutive_failures, updated_at
FROM pipeline_lanes;

DROP TABLE pipeline_lanes;
ALTER TABLE pipeline_lanes_v7 RENAME TO pipeline_lanes;

INSERT OR IGNORE INTO pipeline_lanes (
    lane, lane_order, state, concurrency_limit,
    circuit_state, circuit_open_until, consecutive_failures, updated_at
) VALUES
    ('visual_embed_cpu', 25, 'running', 2, 'closed', NULL, 0, datetime('now')),
    ('ocr_cpu',          45, 'running', 2, 'closed', NULL, 0, datetime('now'));

-- 2. Expand jobs.job_type CHECK to include 'visual_embed' and 'ocr_extract'
CREATE TABLE jobs_v7 (
    id                  INTEGER PRIMARY KEY,
    lane                TEXT NOT NULL REFERENCES pipeline_lanes(lane),
    job_type            TEXT NOT NULL CHECK (job_type IN (
                            'scan_dir', 'ingest_asset', 'exif_extract', 'hash_compute',
                            'geonames_resolve', 'thumb_gen', 'burst_group',
                            'visual_embed', 'face_detect', 'face_cluster', 'ocr_extract',
                            'vlm_tag', 'text_embed',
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

INSERT INTO jobs_v7 (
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
ALTER TABLE jobs_v7 RENAME TO jobs;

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
-- SPRINT 2A DEFAULT APPLICATION SETTINGS
-- ============================================================================

INSERT OR IGNORE INTO app_settings (key, value_json) VALUES
    ('visual_embed_model', 'Qdrant/clip-ViT-B-32-vision'),
    ('visual_text_model',  'Qdrant/clip-ViT-B-32-text'),
    ('ocr_enabled',        'true'),
    ('map_online_tiles',   'false');
