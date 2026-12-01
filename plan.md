# Project Implementation Plan: 一致性會議紀錄查詢及彙整平台 (Consensus Meeting RAG Platform)

## 1. 專案目標與架構約束
- **核心目標**：建立全地端自動化匯入/爬取、解析、儲存及對話式查詢一致性會議紀錄（2000–2026年 PDF）的系統，支援跨年度**討論議題（決議）與宣導事項**之歷史沿革追蹤，以及原始 PDF 精準頁碼跳轉核對。
- **硬體約束**：單張 NVIDIA RTX 3060 (12GB VRAM，Windows WDDM 常駐佔用約 2.9GB，可用約 9.3GB)。推論引擎（既有 Docker Ollama 容器，`localhost:11434`）必須採用序列載入與動態卸載（`keep_alive`），並將各階段模型名稱與 `num_ctx` 抽離至 `.env` 環境變數供彈性調整，避免 VRAM 溢位。
- **零容錯原則**：
  - 嚴禁對掃描檔中的複雜表格與技術圖片進行 OCR 硬轉文字；僅標記 `has_media = true` 並保留原始頁碼區間，供前端直接開啟原件核對。
  - **議題與宣導事項雙軌逐字保留**：
    - 「討論議題（含提案、臨時動議）」之「案由（Topic）」、「說明（Description）」與「決議/結論（Resolution）」必須逐字保留正體中文原文、換行、條列結構與公式符號，禁止摘要改寫。
    - 「宣導事項」採**逐項全數收錄**（維持零遺漏原則，包含例行業務宣導與法規/標準變更宣導，僅排除出席人員簽到表與純寒暄/主席致詞），其宣導主題與宣導內容原文亦必須逐字保留，禁止濃縮改寫。
  - 若 ETL 解析結果觸發異常規則（議題與宣導事項總數為 0、討論議題之決議為空、宣導事項之內容為空、或發生頁碼跳號斷層），檔案狀態標記為 `NEEDS_REVIEW`，不自動上架。
- **技術棧**：
  - **Database**：PostgreSQL 18 (`pgvector/pgvector:pg18`) + `pgvector` + `pg_trgm`（Trigram GIN 中文檢索）+ `tsvector` 全文檢索
  - **Local AI (Existing Docker Ollama)**：模型與連線參數統一由 `.env` 配置（預設 VLM：`qwen2.5vl:7b`、ETL/Chat LLM：`qwen3:14b` 或 `qwen3.5:9b` 可調、Embedding：`bge-m3` 1024維向量化）
  - **ETL Worker**：Python 3.11+ (`PyMuPDF` / `fitz`, `httpx`, `psycopg[binary]`, `pydantic`, `python-dotenv`)
  - **Backend API**：Rust (`stable-x86_64-pc-windows-msvc` / GNU 工具鏈，`axum`, `tokio`, `sqlx`, `reqwest`, `serde`, `dotenvy`, `regex`)
  - **Frontend UI**：Vue 3 (Composition API, TypeScript, Tailwind CSS v4, PDF.js, `marked`, `dompurify`, **`katex` 本地打包數學公式渲染引擎**，使用 **Vite+ (`vp`)** 進行套件管理、開發與建置)

---

## 2. 專案目錄結構規範
Agent 應依循以下 Monorepo 結構建立與維護專案：

```text
consensus-meeting/
├── .env.example                # 統一環境變數範本（DB 連線、Ollama URL 與各階段模型名稱）
├── .env                        # 本地環境設定檔
├── docker-compose.yml          # PostgreSQL 18 (pgvector) 基礎設施定義（Ollama 使用既有容器）
├── data/
│   ├── .vlm_cache/             # Stage 1 VLM 逐頁辨識快取（重跑 Stage 2 切分時可直接複用免重跑 OCR）
│   └── raw_pdfs/               # 本地 PDF 匯入與儲存目錄
├── database/
│   └── migrations/
│       ├── 001_init_schema.sql                     # 初始資料表與向量/全文/Trigram 索引定義
│       ├── 002_support_announcements_item_type.sql # 擴充 item_type 區分討論議題與宣導事項、更新檢索權重觸發器
│       └── 003_add_sample_questions.sql            # 建立依各場會議產出之範例查詢題目表 (sample_questions)
├── etl/                        # Python 離線匯入/爬蟲與 VLM/LLM 解析管線
│   ├── pyproject.toml
│   ├── config.py               # 讀取 .env 設定（Ollama URL、可調模型名稱、視窗大小、DB 連線）
│   ├── crawler.py              # 本地 PDF 資料夾掃描匯入、SHA-256 雜湊去重與遠端爬蟲預留介面
│   ├── pdf_processor.py        # PyMuPDF 轉圖 (200 DPI)
│   ├── vlm_extractor.py        # Stage 1: VLM 逐頁公文過濾與文字提取（含快取機制）
│   ├── proposal_parser.py      # Stage 2: LLM 滑動視窗切分「討論議題」與「宣導事項」、合併與防呆驗證
│   ├── question_generator.py   # 依 PUBLISHED 會議內容自動產出 2–3 題業者實務範例查詢題目（支援獨立回填與管線內嵌）
│   ├── embedder.py             # Stage 3: bge-m3 向量生成（涵蓋議題與宣導事項）
│   ├── generate_test_pdfs.py   # 測試用合成 PDF 產生器（含前置函文、宣導事項、跨頁提案、複雜圖表）
│   └── pipeline.py             # 主控管線與資料庫交易寫入
├── backend/                    # Rust Axum API 服務
│   ├── Cargo.toml
│   └── src/
│       ├── main.rs
│       ├── config.rs           # 讀取 .env（DB URL、Ollama URL、Chat/Embed 模型名稱）
│       ├── db.rs               # sqlx 連線池
│       ├── models.rs           # Request/Response 與 DB 結構體（含分頁會議、隨機範例題目與同頁引用合併結構）
│       ├── search.rs           # 混合檢索 (Vector + pg_trgm/tsvector Keyword RRF) 與時間軸重排
│       ├── llm.rs              # Ollama SSE 串流代理、同檔案同頁碼區間引用合併、實際引用 [REF:id] 解析分流
│       └── handlers.rs         # /api/health, /api/chat (SSE), /api/files/:id, /api/meetings (分頁搜尋), /api/sample-questions, /api/admin/* (覆核上架與明細 CRUD)
└── frontend/                   # Vue 3 + Tailwind CSS v4 + KaTeX + Vite+ (vp) 前端介面
    ├── package.json            # 透過 vp install / vp dev / vp build 管理
    └── src/
        ├── main.ts             # 依路徑 (/admin 或 #/admin) 分流掛載前台查詢與獨立人工覆核後台
        ├── App.vue             # 三欄可收合佈局（左側會議紀錄 Sidebar + 中間對話時間軸 + 右側 PDF 檢視器）
        ├── utils/
        │   └── markdownRenderer.ts # 裸露 LaTeX 修補、連續相同引用去重、Marked + DOMPurify + KaTeX 渲染管線
        ├── components/
        │   ├── AdminReviewPage.vue # 獨立網頁版 NEEDS_REVIEW 人工覆核與上架後台（不與前台使用者畫面混雜）
        │   ├── MeetingsSidebar.vue # 左側可收合會議列表（PUBLISHED 由新到舊動態分頁載入、標題/日期關鍵字篩選、點選開啟 P.1）
        │   ├── ChatTimeline.vue    # 中間對話問答、隨機範例題目（含換一批）、實際引用來源列表
        │   └── PdfViewerDrawer.vue # 右側 PDF.js 檢視器（支援精準跳頁與內嵌文字層關鍵字搜尋、高亮標示及上下筆跳轉）
        └── composables/
            └── useChatStream.ts    # SSE 串流解析（支援串流前候選查表、串流後實際引用來源更新）
```

---

## 3. 分階段實作任務清單 (Execution Phases)

### Phase 1: 基礎設施與資料庫建置 (Database & Docker)
- **Task 1.1**：建立 `.env.example` / `.env` 與 `docker-compose.yml`（僅包含 `pgvector/pgvector:pg18`，Ollama 沿用本機既有 Docker 容器），啟動 PostgreSQL 18 實例（埠號 `5432`）。
- **Task 1.2**：撰寫並維護資料庫 Schema（`001_init_schema.sql` 與 `002_support_announcements_item_type.sql`）：
  - 啟用擴充：`CREATE EXTENSION IF NOT EXISTS vector;` 與 `CREATE EXTENSION IF NOT EXISTS pg_trgm;`。
  - `meetings` 表：`id` (SERIAL PK), `meeting_title` (VARCHAR NOT NULL), `meeting_date` (DATE), `source_url` (TEXT UNIQUE), `file_path` (TEXT NOT NULL), `file_hash` (VARCHAR(64) UNIQUE), `total_pages` (INT NOT NULL), `status` (VARCHAR: `PUBLISHED` | `NEEDS_REVIEW`), `review_reason` (TEXT), `created_at` (TIMESTAMPTZ DEFAULT NOW())。
  - `proposals` 表（統一儲存會議中之「討論議題」與「宣導事項」明細）：
    - `id` (SERIAL PK), `meeting_id` (FK -> `meetings.id` ON DELETE CASCADE)
    - `item_type` (`VARCHAR(32) NOT NULL DEFAULT 'proposal' CHECK (item_type IN ('proposal', 'announcement'))`)：區分討論議題（`'proposal'`）與宣導事項（`'announcement'`）
    - `proposal_code` (VARCHAR NULL)：討論議題填案號（如 `提案一`、`議題四`）；宣導事項填編號/宣導組室（如 `宣導事項一`、`五、第六組`）
    - `topic` (TEXT NOT NULL)：討論議題填「案由/議題名稱原文」；宣導事項填「宣導事項主題/首句標題」
    - `description` (TEXT)：討論議題填「說明原文」；宣導事項填「宣導事項完整原文（保留換行與條列）」
    - `resolution` (`TEXT NOT NULL DEFAULT ''`)：討論議題填「決議/結論原文（必填非空）」；宣導事項無決議則為空字串 `''`
    - `start_page` (INT NOT NULL), `end_page` (INT NOT NULL), `has_media` (BOOLEAN DEFAULT FALSE), `embedding` (vector(1024)), `search_tsv` (tsvector), `created_at` (TIMESTAMPTZ DEFAULT NOW())
    - 新增資料庫層級 Check Constraint：確保 `item_type = 'proposal'` 時 `btrim(resolution) <> ''`，且 `item_type = 'announcement'` 時 `btrim(COALESCE(description, '')) <> ''`。
  - 維護檢索觸發器與索引：
    - 更新 `proposals_update_search_tsv()`：當 `item_type = 'announcement'` 時，將 `description`（宣導原文）之 `tsvector` 權重設為 `'B'`（與議題之 `resolution` 同級），確保宣導事項具備同等全文檢索權重。
    - `idx_proposals_embedding` (HNSW, `vector_cosine_ops`)、`idx_proposals_tsv` (GIN, `search_tsv`)、`idx_proposals_trgm` (GIN, `gin_trgm_ops`)、`idx_proposals_item_type` (`item_type`)、`idx_meetings_date` (`meeting_date ASC`)。

### Phase 2: Python ETL 解析管線 (Zero-Hallucination Pipeline)
- **Task 2.0 (資料匯入與去重 `crawler.py`)**：實作本地資料夾 (`PDF_SOURCE_DIR`) 掃描匯入與 SHA-256 檔案雜湊去重機制；預留遠端爬蟲介面 (`CRAWLER_TARGET_URL`)。
- **Task 2.1 (PDF 轉圖)**：實作 `pdf_processor.py`，使用 `PyMuPDF (fitz)` 將 PDF 逐頁渲染為 200 DPI PNG 暫存圖檔，記錄原始實體頁碼（1-indexed）。
- **Task 2.2 (Stage 1 VLM 頁面解析與快取)**：實作 `vlm_extractor.py`，呼叫 `OLLAMA_VLM_MODEL` 逐頁分析圖片並快取至 `data/.vlm_cache/`，自動過濾前置 `official_letter`（機關公文函），保留含宣導事項、議程、討論議題及附件之頁面與原始 `page_number`。
- **Task 2.3 (Stage 2 分批滑動視窗雙軌切分與防呆 `proposal_parser.py`)**：
  - 發送 `keep_alive=0` 卸載 VLM 釋放 VRAM。
  - **移除舊有宣導事項剔除邏輯**：廢除 `_strip_announcement_preamble` 與無決議過濾器，改為同時結構化切分**「宣導事項 (`announcement`)」**與**「討論議題/提案/臨時動議 (`proposal`)」**，僅排除「出席人員簽到表/名單」與「純寒暄/主席致詞」：
    ```json
    [
      {
        "item_type": "announcement",
        "proposal_code": "宣導事項一（第六組）",
        "topic": "RoHS 限用物質含有情況標示表繁體中文標示與排除項目宣導",
        "description": "逐字保留之宣導事項完整原文（含換行與 1. 2. 條列）",
        "resolution": "",
        "start_page": 3,
        "end_page": 3,
        "has_media": false
      },
      {
        "item_type": "proposal",
        "proposal_code": "議題四",
        "topic": "「8.2.1.4 介電電壓」施打電壓、跳脫電流值與施打位置提請討論",
        "description": "說明原文（無則空字串）",
        "resolution": "決議原文（必須逐字保留，嚴禁修改）",
        "start_page": 3,
        "end_page": 4,
        "has_media": true
      }
    ]
    ```
  - **跨視窗合併**：同為 `proposal` 或同為 `announcement` 之跨頁延續項目依類型、編號與主題合併頁碼區間與內文，避免不同類型誤合併。
  - **異常防呆 Gate (`validate_proposals`)**：
    1. 整份會議切分出之（議題＋宣導事項）總數為 0 -> `NEEDS_REVIEW`。
    2. `item_type == 'proposal'` 時 `topic` 或 `resolution` 為空 -> `NEEDS_REVIEW`；`item_type == 'announcement'` 時 `topic` 或 `description` 為空 -> `NEEDS_REVIEW`。
    3. 頁碼超出範圍（`start_page < 1`、`end_page < start_page` 或 `end_page > total_pages`）或頁碼逆序斷層 -> `NEEDS_REVIEW`。
    4. 含有明確「討論議題/決議/結論」或「宣導事項」段落標頭之議程頁未被納入任何項目區間（頁碼跳號斷層）-> `NEEDS_REVIEW`。
- **Task 2.4 (Stage 3 向量化與入庫 `embedder.py` & `pipeline.py`)**：發送 `keep_alive=0` 卸載切分用 LLM，呼叫 `bge-m3` 針對 `[類型標籤] + proposal_code + topic + description + resolution` 產生 1024 維向量，透過單一 SQL Transaction 寫入 `meetings` 與 `proposals`。

### Phase 3: Rust Axum 後端 API 開發
- **Task 3.1 (基礎架構與模型擴充)**：`models.rs` 之 `RetrievedProposal` 與 `ReferenceMetadata` 新增 `item_type: String`（`"proposal"` | `"announcement"`）；`GET /api/meetings` 統計並回傳會議收錄項目總數（或區分議題數與宣導數）。
- **Task 3.2 (混合檢索與時間軸重排 `search.rs`)**：
  - 平行執行向量檢索（`bge-m3` Cosine Top-20）與關鍵字檢索（`pg_trgm` + `ts_rank` Top-20，同時涵蓋議題與宣導事項文字），以 RRF 融合取 Top-15 並強制依 `meetings.meeting_date ASC, proposals.start_page ASC, proposals.id ASC` 由舊到新排序。
- **Task 3.3 (對話問答 SSE 串流、雙軌 Prompt 與實際引用分流 `llm.rs`)**：
  - **雙軌 Context 組裝**：依據 `item_type` 動態格式化 Context 區塊——若為 `proposal` 標示「項目類型：討論議題（案由／說明／決議原文）」；若為 `announcement` 標示「項目類型：宣導事項（宣導編號或單位／宣導主題／宣導內容原文）」。
  - **更新嚴格 System Prompt**：
    1. 涵蓋範圍由「僅限提案決議」擴充為「**歷史討論議題決議與宣導事項紀錄**」；若查無相關資料，明確回覆「目前資料庫已上架的一致性會議紀錄中，查無與此問題直接相關的討論議題或宣導事項」。
    2. 梳理時間軸演變時，清楚標明各時間點屬於「宣導事項」或「議題決議」，呈現規範或行政要求之歷年沿革。
    3. 數學與電氣公式規範：遇到上下標、希臘字母或計算公式（如 $U_{\mathrm{n}} + 1200$、$\Delta$、$I_{\mathrm{sc}}$），統一以標準 `$...$`（行內）或 `$$...$$`（獨立行）LaTeX 語法輸出，禁止輸出未加 `$` 包覆之裸露 LaTeX 指令（如裸露的 `U_{\mathrm{n}}`）。
  - **檢索來源與實際引用分流機制（修正未引用卻列出之問題）**：
    1. **串流開始前發送 `event: candidates`**：先將本次檢索候選之 `ReferenceMetadata[]` 傳予前端建立 `referencesMap` 查表索引，使回答串流生成過程中的內文 `[REF:id]` 膠囊能即時顯示會議名稱與頁碼，而非等到串流結束才轉換。
    2. **串流結束時解析實際引用並發送分流 `event: references`**：後端累積完整生成回答文字，透過正規表達式擷取內文所有實際出現的 `[REF:id]`（相容 `[REF:12]` 與 `[REF:12, 15]`），將檢索候選切分為兩個有序陣列回傳（維持 API 結構相容）：
       - `cited`: 內文**實際有引用**的項目清單（維持時間由舊到新排序；若回答查無資料未引用任何 `[REF:id]`，則 `cited` 為空陣列 `[]`）。
       - `uncited`: 檢索命中但內文**未引用**的其餘候選項目清單（保留於後端結構相容，前端不顯示）。
- **Task 3.4 (原件 PDF 串流服務)**：`GET /api/files/:meeting_id` 支援 HTTP `Range` (`206 Partial Content`) 局部載入。

### Phase 4: Vue 3 對話式問答、KaTeX 公式渲染與雙欄核對介面
- **Task 4.1 (Split-Pane 雙欄版面與全系統文案更新)**：
  - 修正所有僅針對「決議/提案」之侷限性文案（涵蓋 `App.vue`、`ChatTimeline.vue`、`PdfViewerDrawer.vue`）：
    - 副標題、空狀態說明、AI 回答卡片標題、輸入框 Placeholder 與預設範例問題，統一更新為支援「**討論議題（決議）與宣導事項跨年度沿革查詢**」。
    - 引用膠囊與右側 PDF 檢視器加入類型標籤（例如以不同色系徽章區分 `議題` 與 `宣導`），並將「提案對應原件頁碼 / 目前位於提案區間內」動態顯示為對應之「討論議題」或「宣導事項」頁碼區間提示。
- **Task 4.2 (KaTeX 離線數學公式渲染與裸露語法修補 `markdownRenderer.ts`)**：
  - 透過 `vp install katex` 與 `@types/katex` 本地安裝 KaTeX（於前端打包引入 `katex/dist/katex.min.css` 與字型檔，確保全地端無外網環境下 100% 正常顯示，不依賴外部 CDN）。
  - 建立安全渲染管線解決 `$U_{\mathrm{n}} + 1200$` 等符號無法顯示問題：
    1. **前處理正規化**：將 `\(...\)` / `\[...\]` 統一轉為 `$...$` / `$$...$$`；針對模型或原文殘留未包覆 `$` 的裸露 LaTeX 公式（如含 `_{\mathrm{...}}`、`^{\mathrm{...}}`、`\mathrm{...}`、`\frac{...}{...}` 且不在程式碼區塊或 `$` 內的片段）自動補上 `$...$` 包覆，同時避開純貨幣數字避免誤判。
    2. **Placeholder 保護機制**：在呼叫 `marked.parse()` 前先將 `$$...$$` 與 `$...$` 抽離替換為唯一 Token，防止 `marked` 將公式內的底線 `_` 誤轉為 `<em>` 斜體或吃掉反斜線 `\`。
    3. **HTML 淨化與 KaTeX 注入**：完成 Markdown 解析、`[REF:id]` 膠囊按鈕轉換與 `DOMPurify.sanitize()` 淨化後，再將保護 Token 透過 `katex.renderToString(expr, { throwOnError: false })` 還原為正式數學排版 HTML。
- **Task 4.3 (已引用來源渲染 `ChatTimeline.vue` & `useChatStream.ts`)**：
  - 串接 `event: candidates`（供行內膠囊即時查表）與分流後之 `event: references`（僅取 `cited` 陣列呈現，不顯示未引用的「其他檢索候選紀錄」）。
  - **回答底部來源區塊**：
    - 「本回答引用的原始會議紀錄時間軸（點擊直接跳轉右側 PDF 頁碼）」—— **僅當 `cited.length > 0` 時顯示**，嚴格只列出內文有 `[REF:id]` 引用的文件。
  - `App.vue` 右上角「展開檢視器」預設優先載入第一筆 `cited` 引用紀錄。

---

## 4. 目標變更增量執行計畫 (Phase 5: Upgrade & Verification Roadmap)
針對既有已建置完成之系統，依以下順序執行本次三大目標變更：

- **Step 5.1 — 資料庫 Migration 升級**：
  - 新增並執行 `database/migrations/002_support_announcements_item_type.sql`，為 `proposals` 表加上 `item_type` 欄位、調整 `resolution` 預設值與約束、升級 `proposals_update_search_tsv` 觸發器並回刷既有資料。
- **Step 5.2 — Python ETL 雙軌切分升級與快取重跑**：
  - 修改 `etl/proposal_parser.py`、`etl/embedder.py` 與 `etl/pipeline.py`，移除宣導事項剔除邏輯，支援 `announcement` + `proposal` 雙軌切分與對應防呆規則。
  - 執行 `pipeline.py --force` 重新解析全數會議紀錄：**直接命中既有 `data/.vlm_cache/*.json` Stage 1 快取**（免除耗時的 VLM 圖片重辨識），僅重跑 Stage 2 LLM 切分與 Stage 3 `bge-m3` 向量入庫，驗證宣導事項與討論議題皆正確寫入且狀態為 `PUBLISHED`。
- **Step 5.3 — Rust 後端雙軌檢索、Prompt 與引用分流升級**：
  - 修改 `backend/src/models.rs`、`search.rs`、`llm.rs`、`handlers.rs`，回傳 `item_type`、升級雙軌 System Prompt（含數學公式 `$...$` 規範），並實作 `event: candidates` 與 `event: references`（`cited` / `uncited` 分流）邏輯，通過 `cargo check` / `cargo test` 驗證。
- **Step 5.4 — Vue 3 前端 KaTeX 整合、引用來源渲染與全介面文案修正**：
  - 於 `frontend/` 透過 `vp` 安裝 `katex` 與 `@types/katex`，實作 `src/utils/markdownRenderer.ts`（含裸露 `U_{\mathrm{n}}` 修補與 KaTeX 渲染）。
  - 更新 `useChatStream.ts`、`ChatTimeline.vue`、`PdfViewerDrawer.vue`、`App.vue`、`types.ts` 實作 `cited` 引用來源顯示（移除未引用候選紀錄顯示）、議題/宣導徽章與文案全面更新，執行 `vp build`（含 `vue-tsc -b`）確認零型別與建置錯誤。
- **Step 5.5 — 端到端驗收測試**：
  1. **宣導事項沿革查詢驗證**：查詢歷年宣導事項主題（如 RoHS 標示/換證宣導、VPC 證書期限公告等），確認能按時間軸列出歷次宣導事項沿革並精準跳轉對應 PDF 頁碼。
  2. **引用分流驗證**：發送特定問題確認來源清單 **100% 僅包含內文有 `[REF:id]` 的文件**；發送資料庫無關問題時，來源區不顯示任何誤導文件。
  3. **數學與特殊符號顯示驗證**：查詢「8.2.1.4 介電電壓施打電壓計算公式」等含 `$U_{\mathrm{n}} + 1200$` 或裸露 `U_{\mathrm{n}}` 之題目，確認前端正確渲染為數學上下標符號（$U_{\mathrm{n}} + 1200$），無原始 LaTeX 語法外露或底線跑版。

### Phase 6: 瀏覽體驗、引用去重與動態範例題目擴充 (UX & Deduplication Enhancements)
- **Step 6.1 — 範例查詢題目資料表與自動生成回填 (`003_add_sample_questions.sql` & `question_generator.py`)**：
  - 建立 `sample_questions` 表關聯 `meetings(id)`；於 ETL 入庫前（趁 LLM 尚在 VRAM 中）自動針對每份 `PUBLISHED` 會議產出 2–3 題具體業者實務查詢問題，並提供獨立批次腳本補齊既有已上架會議之範例題目。
- **Step 6.2 — 同檔案同頁碼區間引用合併 (`llm.rs` & `markdownRenderer.ts`)**：
  - 將檢索結果中屬於相同 `(meeting_id, start_page, end_page)` 的多筆項目合併共用單一代表 `[REF:id]` 標記（若同時含議題與宣導則標示 `議題/宣導`），確保行內膠囊與底部來源清單針對同一檔案同一頁碼區間只會出現一次；同檔案但不同頁碼則維持獨立標籤。
- **Step 6.3 — 左側可收合會議紀錄 Sidebar 與隨機範例題目 API/UI (`MeetingsSidebar.vue` & `handlers.rs`)**：
  - `GET /api/meetings` 支援 `status=PUBLISHED`、關鍵字 `q`（篩選會議名稱與西元/民國日期）及 `limit`/`offset` 動態分頁載入（依 `meeting_date DESC` 由新到舊排序）；左側加入可收合 Sidebar，點選任一會議直接於右側開啟該 PDF 第 1 頁。
  - 新增 `GET /api/sample-questions?limit=4&exclude=...` 隨機抽取 `PUBLISHED` 會議範例題目，首頁每次重整隨機顯示 4 題並提供「換一批」按鈕。
- **Step 6.4 — 右側 PDF 檢視器內嵌文字關鍵字搜尋與高亮跳轉 (`PdfViewerDrawer.vue`)**：
  - 透過 `PDF.js` `getTextContent()` 實作當前開啟 PDF 的全文關鍵字搜尋列、命中筆數統計、上一筆／下一筆跨頁自動跳轉，以及 Canvas 上方精準座標對齊之關鍵字高亮標示層（純掃描無文字層之頁面則提示無內嵌文字）。
- **Step 6.5 — 獨立網頁版 `NEEDS_REVIEW` 人工覆核與上架後台 (`AdminReviewPage.vue` & `/api/admin/*`)**：
  - 透過 `/admin` 或 `#/admin` 獨立掛載（不於前台 `App.vue` 混雜任何管理入口），提供 `NEEDS_REVIEW` / `PUBLISHED` / `ALL` 篩選、檢視 `review_reason`、對照右側原件 PDF 頁碼新增／編輯／刪除議題與宣導事項明細（自動重算 `bge-m3` 向量），並支援一鍵核准上架為 `PUBLISHED`。

---

## 5. Agent 執行規範 (Execution Rules)
1. **循序漸進**：嚴格按照規劃步驟依序開發與升級，每個步驟完成後必須執行對應的編譯與驗收測試，確認通過後才可進入下一步。
2. **善用快取與 VRAM 防護**：所有模型名稱與 Context 參數皆由 `.env` 統一管理；重跑 ETL 時優先複用 `data/.vlm_cache/` 避免重複消耗 GPU 時間，且切換 Ollama 模型前必須發送 `keep_alive=0` 確認前一個大型模型已卸載，避免 CUDA OOM。
3. **錯誤處理**：Rust 後端與 Python ETL 禁止使用未處理的 `.unwrap()` 或裸 `except:`，所有外部 I/O（Ollama API、DB 連線、檔案讀取）皆需有明確的錯誤日誌與重試/降級機制。
