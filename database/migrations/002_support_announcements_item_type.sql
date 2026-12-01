-- ============================================================================
-- 002_support_announcements_item_type.sql
-- 擴充 proposals 資料表支援「討論議題 (proposal)」與「宣導事項 (announcement)」雙軌收錄
-- ============================================================================

-- 1. 新增 item_type 欄位與 resolution 預設值
ALTER TABLE proposals
    ADD COLUMN IF NOT EXISTS item_type VARCHAR(32) NOT NULL DEFAULT 'proposal';

ALTER TABLE proposals
    ALTER COLUMN resolution SET DEFAULT '';

-- 2. 新增雙軌類型與內容非空約束（具冪等性）
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'chk_proposals_item_type'
    ) THEN
        ALTER TABLE proposals
            ADD CONSTRAINT chk_proposals_item_type
            CHECK (item_type IN ('proposal', 'announcement'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'chk_proposals_content_by_type'
    ) THEN
        ALTER TABLE proposals
            ADD CONSTRAINT chk_proposals_content_by_type
            CHECK (
                (item_type = 'proposal' AND btrim(resolution) <> '')
                OR (item_type = 'announcement' AND btrim(COALESCE(description, '')) <> '')
            );
    END IF;
END $$;

-- 3. 升級全文檢索權重觸發器：宣導事項將宣導內容 (description) 提升為 B 權重（與決議同級）
CREATE OR REPLACE FUNCTION proposals_update_search_tsv()
RETURNS trigger AS $$
BEGIN
    IF NEW.item_type = 'announcement' THEN
        NEW.search_tsv :=
            setweight(to_tsvector('simple', COALESCE(NEW.proposal_code, '')), 'A') ||
            setweight(to_tsvector('simple', COALESCE(NEW.topic, '')), 'A') ||
            setweight(to_tsvector('simple', COALESCE(NEW.description, '')), 'B') ||
            setweight(to_tsvector('simple', COALESCE(NEW.resolution, '')), 'C');
    ELSE
        NEW.search_tsv :=
            setweight(to_tsvector('simple', COALESCE(NEW.proposal_code, '')), 'A') ||
            setweight(to_tsvector('simple', COALESCE(NEW.topic, '')), 'A') ||
            setweight(to_tsvector('simple', COALESCE(NEW.resolution, '')), 'B') ||
            setweight(to_tsvector('simple', COALESCE(NEW.description, '')), 'C');
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_proposals_search_tsv ON proposals;
CREATE TRIGGER trg_proposals_search_tsv
BEFORE INSERT OR UPDATE OF item_type, proposal_code, topic, description, resolution
ON proposals
FOR EACH ROW
EXECUTE FUNCTION proposals_update_search_tsv();

-- 4. 建立類型索引加速篩選與統計
CREATE INDEX IF NOT EXISTS idx_proposals_item_type
    ON proposals (item_type);
