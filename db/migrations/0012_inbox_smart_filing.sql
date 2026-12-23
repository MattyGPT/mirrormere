-- ============================================================================
-- MIRRORMERE PHONE INBOX & SMART FILING ENGINE MIGRATION (Migration 0012)
-- Adds library role ('main' | 'inbox') and inbox_filing_history audit log.
-- ============================================================================

ALTER TABLE libraries ADD COLUMN role TEXT NOT NULL DEFAULT 'main'
    CHECK (role IN ('main', 'inbox'));

-- Backfill any existing drop-in inbox libraries created under Migration 0009.
UPDATE libraries
SET role = 'inbox'
WHERE is_inbox = 1;

CREATE TABLE IF NOT EXISTS inbox_filing_history (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id            INTEGER NOT NULL,
    source_library_id   INTEGER NOT NULL,
    source_rel_path     TEXT NOT NULL,
    target_library_id   INTEGER NOT NULL,
    target_rel_path     TEXT NOT NULL,
    action              TEXT NOT NULL CHECK (action IN ('moved', 'trashed')),
    trash_path          TEXT,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE INDEX IF NOT EXISTS idx_libraries_role
    ON libraries(role);

CREATE INDEX IF NOT EXISTS idx_inbox_filing_history_created
    ON inbox_filing_history(created_at DESC);
