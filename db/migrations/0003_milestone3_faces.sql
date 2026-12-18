-- ============================================================================
-- MIRRORMERE MILESTONE 3 MIGRATION (Migration 0003)
-- Deterministic People & Face Management: Suggestions, Favorites & Transactional Undo
-- ============================================================================

-- Favorite flag for People grid sorting
ALTER TABLE people ADD COLUMN is_favorite INTEGER NOT NULL DEFAULT 0 CHECK (is_favorite IN (0, 1));

-- Distinguish pending suggestions cleanly from confirmed/auto-assigned person_id
ALTER TABLE face_detections ADD COLUMN suggested_person_id INTEGER REFERENCES people(id) ON DELETE SET NULL;
ALTER TABLE face_detections ADD COLUMN suggestion_confidence REAL
    CHECK (suggestion_confidence IS NULL OR (suggestion_confidence BETWEEN 0.0 AND 1.0));

-- Optional best-match suggestion hint on unnamed clusters
ALTER TABLE face_clusters ADD COLUMN suggested_person_id INTEGER REFERENCES people(id) ON DELETE SET NULL;
ALTER TABLE face_clusters ADD COLUMN suggestion_confidence REAL
    CHECK (suggestion_confidence IS NULL OR (suggestion_confidence BETWEEN 0.0 AND 1.0));

-- Bit-for-bit reversible grouped batch_uuid undo metadata
ALTER TABLE face_audit_log ADD COLUMN undone_at TEXT;
ALTER TABLE face_audit_log ADD COLUMN snapshot_json TEXT;

-- ============================================================================
-- MILESTONE 3 INDEXES
-- ============================================================================

CREATE INDEX IF NOT EXISTS idx_faces_suggested_person
    ON face_detections(suggested_person_id, suggestion_confidence DESC)
    WHERE suggested_person_id IS NOT NULL AND assignment_state = 'auto_suggested';

CREATE INDEX IF NOT EXISTS idx_faces_asset_person_assigned
    ON face_detections(person_id, asset_id)
    WHERE person_id IS NOT NULL AND assignment_state IN ('auto_assigned', 'user_confirmed');

CREATE INDEX IF NOT EXISTS idx_people_active
    ON people(is_hidden, merged_into_person_id, is_favorite DESC, confirmed_face_count DESC);

CREATE INDEX IF NOT EXISTS idx_face_audit_active_undo
    ON face_audit_log(id DESC)
    WHERE undone_at IS NULL AND action != 'undo';

CREATE INDEX IF NOT EXISTS idx_face_clusters_status
    ON face_clusters(status, face_count DESC);

-- ============================================================================
-- MILESTONE 3 DEFAULT FACE SETTINGS
-- ============================================================================

INSERT OR IGNORE INTO app_settings (key, value_json) VALUES
    ('face_cpu_threads',           '4'),
    ('face_auto_assign_threshold', '0.62'),
    ('face_suggest_threshold',     '0.52'),
    ('face_min_margin',            '0.06'),
    ('face_det_min_score',         '0.60');
