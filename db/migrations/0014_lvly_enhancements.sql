-- ============================================================================
-- MIRRORMERE DARKROOM, ARCHIVAL DATES & CLEAN UP HUB MIGRATION (Migration 0014)
-- Capture date precision/origin/conflicts, pixel quality flags, and Keep dismissals
-- ============================================================================

ALTER TABLE assets ADD COLUMN date_precision TEXT NOT NULL DEFAULT 'time'
    CHECK(date_precision IN ('year', 'month', 'day', 'time'));

ALTER TABLE assets ADD COLUMN date_origin TEXT NOT NULL DEFAULT 'camera'
    CHECK(date_origin IN ('camera', 'filename', 'folder', 'mtime', 'manual'));

ALTER TABLE assets ADD COLUMN date_conflict_year INTEGER;

ALTER TABLE assets ADD COLUMN quality_issue TEXT
    CHECK(quality_issue IS NULL OR quality_issue IN ('too_dark', 'too_bright', 'blurry', 'low_contrast'));

ALTER TABLE assets ADD COLUMN luma_mean REAL;
ALTER TABLE assets ADD COLUMN luma_contrast REAL;
ALTER TABLE assets ADD COLUMN luma_clipped REAL;

ALTER TABLE assets ADD COLUMN cleanup_dismissed INTEGER NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS idx_assets_quality_issue
    ON assets(quality_issue, captured_at_utc DESC, id DESC)
    WHERE status = 'active' AND quality_issue IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_assets_date_conflict
    ON assets(date_conflict_year, date_origin, captured_at_utc DESC, id DESC)
    WHERE status = 'active' AND (date_conflict_year IS NOT NULL OR date_origin = 'mtime');

CREATE INDEX IF NOT EXISTS idx_assets_cleanup_dismissed
    ON assets(cleanup_dismissed, id)
    WHERE status = 'active' AND cleanup_dismissed = 1;
