-- ============================================================================
-- MIRRORMERE MILESTONE 5 MIGRATION (Migration 0005)
-- Photo Book Builder, Print DPI Checks & Operational Hardening
-- ============================================================================

-- Photo Book narrative summary & print resolution warning threshold
ALTER TABLE photo_books ADD COLUMN narrative_arc_summary TEXT;
ALTER TABLE photo_books ADD COLUMN min_print_dpi INTEGER NOT NULL DEFAULT 240
    CHECK (min_print_dpi >= 72);

-- Optional spread-level caption alongside narrative_note
ALTER TABLE photo_book_spreads ADD COLUMN caption TEXT;

-- ============================================================================
-- MILESTONE 5 INDEXES
-- ============================================================================

CREATE INDEX IF NOT EXISTS idx_photo_books_updated
    ON photo_books(updated_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_book_spreads_book_order
    ON photo_book_spreads(book_id, spread_index ASC);

CREATE INDEX IF NOT EXISTS idx_book_slots_spread_idx
    ON photo_book_slots(spread_id, slot_index ASC);

CREATE INDEX IF NOT EXISTS idx_jobs_dead_letter
    ON jobs(updated_at DESC, id DESC)
    WHERE status = 'dead_letter';

-- ============================================================================
-- MILESTONE 5 DEFAULT BACKUP & SYSTEM HEALTH SETTINGS
-- ============================================================================

INSERT OR IGNORE INTO app_settings (key, value_json) VALUES
    ('backup_keep_daily',  '7'),
    ('backup_keep_weekly', '4'),
    ('disk_warn_free_gib', '20');
