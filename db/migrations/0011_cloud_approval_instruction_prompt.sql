-- ============================================================================
-- MIRRORMERE GUIDED CLOUD EDITS MIGRATION (Migration 0011)
-- Add optional instruction_prompt column to ai_approvals for prompt-guided
-- edit proposals and live per-photo cloud job tracking.
-- ============================================================================

ALTER TABLE ai_approvals ADD COLUMN instruction_prompt TEXT;
