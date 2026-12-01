-- ============================================================================
-- 003_add_sample_questions.sql
-- 建立依各場 PUBLISHED 會議紀錄自動產出之業者實務範例查詢題目表
-- ============================================================================

CREATE TABLE IF NOT EXISTS sample_questions (
    id SERIAL PRIMARY KEY,
    meeting_id INT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    question TEXT NOT NULL CHECK (btrim(question) <> ''),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_sample_questions_meeting_id
    ON sample_questions (meeting_id);
