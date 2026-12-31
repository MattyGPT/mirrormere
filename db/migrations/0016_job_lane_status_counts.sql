-- ============================================================================
-- MIRRORMERE O(1) PIPELINE STATUS COUNTS & JOB INDEXES (Migration 0016)
-- Eliminates full-table scans of `jobs` on every /api/pipeline/status and SSE poll
-- ============================================================================

CREATE TABLE IF NOT EXISTS job_lane_status_counts (
    lane   TEXT NOT NULL,
    status TEXT NOT NULL,
    cnt    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (lane, status)
);

DELETE FROM job_lane_status_counts;

INSERT INTO job_lane_status_counts (lane, status, cnt)
SELECT lane, status, COUNT(*)
FROM jobs
GROUP BY lane, status;

CREATE TRIGGER IF NOT EXISTS trg_jobs_counts_after_insert
AFTER INSERT ON jobs
BEGIN
    INSERT INTO job_lane_status_counts (lane, status, cnt)
    VALUES (NEW.lane, NEW.status, 1)
    ON CONFLICT(lane, status) DO UPDATE SET cnt = cnt + 1;
END;

CREATE TRIGGER IF NOT EXISTS trg_jobs_counts_after_delete
AFTER DELETE ON jobs
BEGIN
    UPDATE job_lane_status_counts
    SET cnt = MAX(0, cnt - 1)
    WHERE lane = OLD.lane AND status = OLD.status;
END;

CREATE TRIGGER IF NOT EXISTS trg_jobs_counts_after_update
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

CREATE INDEX IF NOT EXISTS idx_jobs_approval_id
    ON jobs(approval_id)
    WHERE approval_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_jobs_failed
    ON jobs(lane, id)
    WHERE status = 'failed';
