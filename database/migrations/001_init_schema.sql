-- ============================================================================
-- 001_init_schema.sql
-- 一致性會議紀錄查詢及彙整平台 (Consensus Meeting RAG Platform)
-- PostgreSQL 18 + pgvector + pg_trgm
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- 1. 會議主表 (meetings)
CREATE TABLE IF NOT EXISTS meetings (
    id SERIAL PRIMARY KEY,
    meeting_title VARCHAR(500) NOT NULL,
    meeting_date DATE,
    source_url TEXT UNIQUE,
    file_path TEXT NOT NULL,
    file_hash VARCHAR(64) UNIQUE,
    total_pages INT NOT NULL CHECK (total_pages > 0),
    status VARCHAR(32) NOT NULL DEFAULT 'NEEDS_REVIEW'
        CHECK (status IN ('PUBLISHED', 'NEEDS_REVIEW')),
    review_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. 提案明細表 (proposals)
CREATE TABLE IF NOT EXISTS proposals (
    id SERIAL PRIMARY KEY,
    meeting_id INT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    proposal_code VARCHAR(128),
    topic TEXT NOT NULL,
    description TEXT,
    resolution TEXT NOT NULL,
    start_page INT NOT NULL,
    end_page INT NOT NULL,
    has_media BOOLEAN NOT NULL DEFAULT FALSE,
    embedding vector(1024),
    search_tsv tsvector,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_proposals_page_range CHECK (start_page >= 1 AND end_page >= start_page)
);

-- 自動維護 search_tsv 之觸發器函式
CREATE OR REPLACE FUNCTION proposals_update_search_tsv()
RETURNS trigger AS $$
BEGIN
    NEW.search_tsv :=
        setweight(to_tsvector('simple', COALESCE(NEW.proposal_code, '')), 'A') ||
        setweight(to_tsvector('simple', COALESCE(NEW.topic, '')), 'A') ||
        setweight(to_tsvector('simple', COALESCE(NEW.resolution, '')), 'B') ||
        setweight(to_tsvector('simple', COALESCE(NEW.description, '')), 'C');
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_proposals_search_tsv ON proposals;
CREATE TRIGGER trg_proposals_search_tsv
BEFORE INSERT OR UPDATE OF proposal_code, topic, description, resolution
ON proposals
FOR EACH ROW
EXECUTE FUNCTION proposals_update_search_tsv();

-- 3. 索引定義
-- 會議日期排序索引（支援跨年度由舊到新時間軸重排）
CREATE INDEX IF NOT EXISTS idx_meetings_date
    ON meetings (meeting_date ASC NULLS LAST);

CREATE INDEX IF NOT EXISTS idx_meetings_status
    ON meetings (status);

CREATE INDEX IF NOT EXISTS idx_proposals_meeting_id
    ON proposals (meeting_id);

-- 1024 維 bge-m3 向量 HNSW Cosine 相似度索引
CREATE INDEX IF NOT EXISTS idx_proposals_embedding
    ON proposals USING hnsw (embedding vector_cosine_ops);

-- tsvector 全文檢索 GIN 索引（英數字與代碼分詞）
CREATE INDEX IF NOT EXISTS idx_proposals_tsv
    ON proposals USING gin (search_tsv);

-- pg_trgm 正體中文與專有名詞/法規字號 GIN 索引
CREATE INDEX IF NOT EXISTS idx_proposals_trgm
    ON proposals USING gin (
        (COALESCE(proposal_code, '') || ' ' || topic || ' ' || COALESCE(description, '') || ' ' || resolution)
        gin_trgm_ops
    );
