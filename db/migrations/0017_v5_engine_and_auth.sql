-- ============================================================================
-- MIRRORMERE V5 ENGINE, AUTH, RAW AI DENOISE, PROOFING & CALENDAR SCHEMA (0017)
-- ============================================================================
-- 1. Brings auth_* tables into versioned migrations (eliminates runtime executescript()).
-- 2. Relaxes jobs.job_type CHECK (no more table rebuilds) while preserving ALL
--    7 indexes + 0016 job_lane_status_counts triggers.
-- 3. Adds cross-process event_journal for Worker -> API SSE with Last-Event-ID.
-- 4. Adds pipeline_lanes.pause_reason for crash-safe thermal/battery recovery.
-- 5. Adds assets v5 columns (edit_proxy_rev, luma_hist_16, motion_photo_offset,
--    video_proxy_rel_path), ai_denoise_cache, asset_virtual_copies, edit_presets,
--    face_embeddings side-table, share proofing notes & calendar_projects.
-- ============================================================================

-- 1. Auth tables (matching backend/mirrormere/auth.py exactly)
CREATE TABLE IF NOT EXISTS auth_users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    password_hash TEXT NOT NULL,
    totp_secret TEXT,
    totp_enabled INTEGER NOT NULL DEFAULT 0,
    disabled INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS auth_passkeys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
    credential_id TEXT NOT NULL UNIQUE,
    public_key BLOB NOT NULL,
    sign_count INTEGER NOT NULL DEFAULT 0,
    label TEXT NOT NULL DEFAULT 'Passkey',
    transports_json TEXT NOT NULL DEFAULT '[]',
    aaguid TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_used_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_auth_passkeys_user ON auth_passkeys(user_id);

CREATE TABLE IF NOT EXISTS auth_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    mfa_verified INTEGER NOT NULL DEFAULT 1,
    user_agent TEXT NOT NULL DEFAULT '',
    created_ip TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id);

CREATE TABLE IF NOT EXISTS auth_api_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    token_prefix TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    scopes TEXT NOT NULL DEFAULT 'full',
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    last_ip TEXT,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_auth_api_tokens_user ON auth_api_tokens(user_id);

CREATE TABLE IF NOT EXISTS auth_recovery_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL,
    used_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_auth_recovery_user ON auth_recovery_codes(user_id);

-- 2. Rebuild jobs once to allow extensible job_type values (raw_ai_denoise, video_proxy, etc.)
--    while keeping every index and 0016 O(1) lane counter trigger intact.
CREATE TABLE jobs_v17 (
    id                  INTEGER PRIMARY KEY,
    lane                TEXT NOT NULL REFERENCES pipeline_lanes(lane),
    job_type            TEXT NOT NULL CHECK (length(job_type) > 0),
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

INSERT INTO jobs_v17 (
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
ALTER TABLE jobs_v17 RENAME TO jobs;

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
CREATE INDEX idx_jobs_approval_id
    ON jobs(approval_id)
    WHERE approval_id IS NOT NULL;
CREATE INDEX idx_jobs_failed
    ON jobs(lane, id)
    WHERE status = 'failed';
CREATE INDEX idx_jobs_succeeded_completed
    ON jobs(completed_at ASC, id ASC)
    WHERE status IN ('succeeded', 'cancelled');

DELETE FROM job_lane_status_counts;
INSERT INTO job_lane_status_counts (lane, status, cnt)
SELECT lane, status, COUNT(*) FROM jobs GROUP BY lane, status;

CREATE TRIGGER trg_jobs_counts_after_insert
AFTER INSERT ON jobs
BEGIN
    INSERT INTO job_lane_status_counts (lane, status, cnt)
    VALUES (NEW.lane, NEW.status, 1)
    ON CONFLICT(lane, status) DO UPDATE SET cnt = cnt + 1;
END;

CREATE TRIGGER trg_jobs_counts_after_delete
AFTER DELETE ON jobs
BEGIN
    UPDATE job_lane_status_counts
    SET cnt = MAX(0, cnt - 1)
    WHERE lane = OLD.lane AND status = OLD.status;
END;

CREATE TRIGGER trg_jobs_counts_after_update
AFTER UPDATE OF lane, status ON jobs
WHEN OLD.lane != NEW.lane OR OLD.status != NEW.status
BEGIN
    UPDATE job_lane_status_counts
    SET cnt = MAX(0, cnt - 1)
    WHERE lane = OLD.lane AND status = OLD.status;
    INSERT INTO job_lane_status_counts (lane, status, cnt)
    VALUES (NEW.lane, NEW.status, 1)
    ON CONFLICT(lane, status) DO UPDATE SET cnt = cnt + 1;
END;

-- 3. Crash-safe thermal/battery lane pause attribution
ALTER TABLE pipeline_lanes ADD COLUMN pause_reason TEXT NOT NULL DEFAULT 'none';

-- 4. Cross-process Worker -> API SSE event ring buffer
CREATE TABLE IF NOT EXISTS event_journal (
    seq           INTEGER PRIMARY KEY AUTOINCREMENT,
    event_name    TEXT NOT NULL,
    payload_json  TEXT NOT NULL,
    created_at_ms INTEGER NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS idx_event_journal_created ON event_journal(created_at_ms);

-- 5. Asset v5 columns: edited proxy cache busting, cached 16-bin luma hist,
--    Android Motion Photo MP4 offset, and browser-playable H.264 video proxy
ALTER TABLE assets ADD COLUMN edit_proxy_rev INTEGER NOT NULL DEFAULT 0;
ALTER TABLE assets ADD COLUMN luma_hist_16 BLOB;
ALTER TABLE assets ADD COLUMN motion_photo_offset INTEGER;
ALTER TABLE assets ADD COLUMN video_proxy_rel_path TEXT;

-- 6. Face embeddings side-table (backfilled incrementally; keeps hot face_detections lean)
CREATE TABLE IF NOT EXISTS face_embeddings (
    face_id       INTEGER PRIMARY KEY REFERENCES face_detections(id) ON DELETE CASCADE,
    embedding_f32 BLOB NOT NULL
) STRICT;

INSERT OR IGNORE INTO face_embeddings (face_id, embedding_f32)
SELECT id, embedding_f32 FROM face_detections WHERE embedding_f32 IS NOT NULL;

-- 7. RAW AI Denoise linear float16/float32 tensor cache (Rawmakase AiCache pattern)
CREATE TABLE IF NOT EXISTS ai_denoise_cache (
    asset_id     INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    model_id     TEXT NOT NULL,
    model_sha256 TEXT NOT NULL DEFAULT '',
    rel_path     TEXT NOT NULL,
    width        INTEGER NOT NULL,
    height       INTEGER NOT NULL,
    format       TEXT NOT NULL DEFAULT 'f16_rgb',
    gain_scale   REAL NOT NULL DEFAULT 1.0,
    provider     TEXT NOT NULL DEFAULT 'cpu',
    elapsed_ms   INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (asset_id, model_id)
) STRICT;

-- 8. Virtual Copies & Reusable Edit / House Style Presets
CREATE TABLE IF NOT EXISTS asset_virtual_copies (
    id          INTEGER PRIMARY KEY,
    asset_id    INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    label       TEXT NOT NULL,
    recipe_json TEXT NOT NULL,
    is_active   INTEGER NOT NULL DEFAULT 0 CHECK (is_active IN (0, 1)),
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;
CREATE INDEX IF NOT EXISTS idx_virtual_copies_asset ON asset_virtual_copies(asset_id);

CREATE TABLE IF NOT EXISTS edit_presets (
    id             INTEGER PRIMARY KEY,
    slug           TEXT NOT NULL UNIQUE,
    name           TEXT NOT NULL,
    category       TEXT NOT NULL DEFAULT 'custom',
    recipe_json    TEXT NOT NULL,
    is_house_style INTEGER NOT NULL DEFAULT 0 CHECK (is_house_style IN (0, 1)),
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

-- 9. Public Share Proofing notes + pick goal counter & Printable Photo Calendar projects
ALTER TABLE shared_links ADD COLUMN pick_goal_count INTEGER;

CREATE TABLE IF NOT EXISTS share_guest_notes (
    id            INTEGER PRIMARY KEY,
    share_link_id INTEGER NOT NULL REFERENCES shared_links(id) ON DELETE CASCADE,
    asset_id      INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    guest_name    TEXT NOT NULL DEFAULT '',
    note_text     TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;
CREATE INDEX IF NOT EXISTS idx_share_guest_notes_link ON share_guest_notes(share_link_id, asset_id);

CREATE TABLE IF NOT EXISTS calendar_projects (
    id                INTEGER PRIMARY KEY,
    title             TEXT NOT NULL,
    year              INTEGER NOT NULL,
    start_month       INTEGER NOT NULL DEFAULT 1 CHECK (start_month BETWEEN 1 AND 12),
    format_preset     TEXT NOT NULL DEFAULT 'wall_11x17',
    vendor_profile    TEXT NOT NULL DEFAULT 'blurb',
    theme             TEXT NOT NULL DEFAULT 'editorial_paper',
    week_start        TEXT NOT NULL DEFAULT 'sunday' CHECK (week_start IN ('sunday', 'monday')),
    holidays_country  TEXT NOT NULL DEFAULT 'US',
    custom_events_json TEXT NOT NULL DEFAULT '[]',
    cover_asset_id    INTEGER REFERENCES assets(id) ON DELETE SET NULL,
    months_json       TEXT NOT NULL DEFAULT '[]',
    created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

-- 10. Embedding revision stamps (replaces PRAGMA data_version thrashing)
INSERT OR IGNORE INTO app_settings (key, value_json) VALUES
    ('text_embedding_revision',   '1'),
    ('visual_embedding_revision', '1'),
    ('ai_denoise_default_model',  '"builtin_bm3d"'),
    ('ai_denoise_device',         '"auto"');
