from __future__ import annotations

import json
import logging
import re
import time
from datetime import date
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator

from config import Settings, unload_ollama_model
from crawler import parse_date_from_text
from vlm_extractor import VlmPageResult, strip_thinking_and_fences

logger = logging.getLogger(__name__)

ItemType = Literal["proposal", "announcement"]


class ExtractedProposal(BaseModel):
    item_type: ItemType = Field(
        default="proposal",
        description="項目類型：'proposal'（討論議題/提案/臨時動議）或 'announcement'（宣導事項）",
    )
    proposal_code: str | None = Field(
        default=None,
        description="明確案號、議題編號或宣導編號/單位（例如：提案一、議題四、宣導事項一（第六組））；若無則為 null",
    )
    topic: str = Field(
        default="",
        description="討論議題之案由原文，或宣導事項之主題標題",
    )
    description: str = Field(
        default="",
        description="討論議題之說明原文（若無說明段則為空字串），或宣導事項之逐字完整原文（保留換行與條列結構）",
    )
    resolution: str = Field(
        default="",
        description="討論議題之決議/結論原文（必須逐字保留正體中文、換行與條列結構）；宣導事項無決議則為空字串",
    )
    start_page: int = Field(default=1, description="該項目起始之原始頁碼（對應 [PAGE_N] 之 N）")
    end_page: int = Field(default=1, description="該項目結束之原始頁碼（含相關附圖表附件頁）")
    has_media: bool = Field(
        default=False,
        description="該項目涵蓋區間是否包含 [附圖/附表] 或複雜圖表",
    )

    @field_validator("item_type", mode="before")
    @classmethod
    def _coerce_item_type(cls, v: object) -> ItemType:
        if v is None:
            return "proposal"
        s = str(v).strip().lower()
        if s in {"announcement", "announce", "宣導", "宣導事項"} or "宣導" in s:
            return "announcement"
        return "proposal"

    @field_validator("topic", "description", "resolution", mode="before")
    @classmethod
    def _coerce_none_to_empty_str(cls, v: object) -> str:
        if v is None:
            return ""
        return str(v)

    @field_validator("start_page", "end_page", mode="before")
    @classmethod
    def _coerce_page_int(cls, v: object) -> int:
        if v is None:
            return 0
        try:
            return int(v)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 0

    @field_validator("has_media", mode="before")
    @classmethod
    def _coerce_bool(cls, v: object) -> bool:
        if v is None:
            return False
        return bool(v)


class _BatchParseOutput(BaseModel):
    meeting_title: str | None = Field(
        default=None,
        description="若本批頁面出現正式會議名稱標題則提取原文，否則為 null",
    )
    meeting_date: str | None = Field(
        default=None,
        description="若本批頁面出現開會日期則轉為 YYYY-MM-DD（民國年加 1911），否則為 null",
    )
    proposals: list[ExtractedProposal] = Field(
        default_factory=list,
        description="本批頁面中切分出之獨立『宣導事項』與『討論議題』陣列",
    )


STAGE2_SYSTEM_PROMPT = """你是一位零容錯的「一致性會議紀錄」結構化切分引擎（同時收錄「宣導事項」與「討論議題」）。
輸入文字由多個帶有 `[PAGE_N]` 原始實體頁碼標記的頁面組成。請將會議內容逐項切分為獨立項目並只輸出合法 JSON 物件，結構固定如下：
{
  "meeting_title": "正式會議名稱或 null",
  "meeting_date": "YYYY-MM-DD 或 null",
  "proposals": [
    {
      "item_type": "announcement",
      "proposal_code": "宣導事項一（第六組）",
      "topic": "宣導事項主題標題",
      "description": "宣導事項逐字完整原文（保留換行與條列）",
      "resolution": "",
      "start_page": 2,
      "end_page": 2,
      "has_media": false
    },
    {
      "item_type": "proposal",
      "proposal_code": "明確案號或 null",
      "topic": "案由或議題題目原文",
      "description": "說明原文（無則填空字串）",
      "resolution": "決議或結論原文",
      "start_page": 3,
      "end_page": 4,
      "has_media": false
    }
  ]
}

嚴格遵守以下規範：
1. **雙軌逐項完整收錄（維持零遺漏原則）**：
   - **宣導事項 (`"item_type": "announcement"`)**：
     - 凡屬「宣導事項」（例如「宣導事項：一、第六組… 二、第六組… 三、RoHS宣導事項…」或「伍、宣導事項」下之各獨立大點），**必須逐項全數收錄**（包含例行業務宣導、政風/智財提醒、法規或標準變更宣導及隨附宣導附表，維持零遺漏原則）！
     - `proposal_code`：填入宣導編號與組室（如 `"宣導事項一（第六組）"`、`"五、第六組 (報驗發證科)"`；若無編號則填 `"宣導事項"`）。
     - `topic`：以該點核心主旨或首句重點作為標題（如 `"RoHS 限用物質含有情況標示表繁體中文標示與排除項目宣導"`）。
     - `description`：**一字不漏填入該項宣導事項之完整正體中文原文**，保留換行符號 (`\\n`) 與子條列（如 `1.`、`2.`、`(1)`）。
     - `resolution`：宣導事項無決議，請固定填空字串 `""`。
   - **討論議題 (`"item_type": "proposal"`)**：
     - 凡屬「討論事項 / 討論議題 / 會議議題與決議 / 提案 / 臨時動議」中之議案，設為 `"proposal"`。
     - `topic`（案由或討論議題題目）、`description`（說明或背景；無獨立說明段則填 `""`）、`resolution`（決議、結論或組室回覆）必須**一字不漏保留正體中文原文、換行符號 (`\\n`)、條列層級與數學/電氣公式符號**。
     - 注意：會議紀錄常以「**結論：**」、「**回覆：**」、「**討論回覆：**」或「**共同回覆：**」代替「決議：」，請務必將其下方的完整文字逐字填入 `resolution`！
     - 若頁面為宣導事項隨附之「法規/作業程序修正條文或對照表附件」，無提案與決議結構，請歸類為 `"announcement"`，切勿誤標為無決議之 `"proposal"`。
   - **排除範圍**：僅排除「出席人員簽到表/名單」與無實質業務規範之「純寒暄/主席致詞」。
2. **精準頁碼定位（嚴禁使用印刷頁碼）**：
   - `start_page` 與 `end_page` **必須且只能依據每個區塊最上方 `=== [PAGE_N] (...) ===` 標頭中的整數 `N` 填寫**！
   - **絕對不可**使用文件內文頁首或頁尾印刷的頁碼（因扣除前置公文函後實體 PDF 頁碼已順延）。
   - 若某項目從 `[PAGE_3]` 開始，其內容或隨附之 `[附圖/附表]` 延續至 `[PAGE_4]`，則 `start_page = 3`、`end_page = 4`。
3. **圖表標記**：
   - 若該項目內容或涵蓋頁碼含有 `[附圖/附表]` 或 `(has_media=true)`，將 `has_media` 設為 `true`。
4. **會議標題與日期**：
   - 若頁面含有會議名稱與開會日期（民國年請換算為西元 `YYYY-MM-DD`，例如 113年10月1日 -> `2024-10-01`），一併填入 `meeting_title` 與 `meeting_date`。"""


def _normalize_code(code: str | None) -> str | None:
    if code is None:
        return None
    cleaned = code.strip()
    if not cleaned or cleaned.lower() in {"null", "none", "n/a", "無", "無案號"}:
        return None
    return cleaned


def _normalize_topic_key(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _has_specific_index(code: str) -> bool:
    """判斷編號是否含有具體序號（如一、二、1、2、甲），避免僅以組室名稱（如『第六組』）誤合併不同項目。"""
    return bool(re.search(r"[一二三四五六七八九十壹貳參肆伍陸柒捌玖拾\d]", code)) and not bool(
        re.fullmatch(r"第?[一二三四五六七八九十\d]+組", code.strip())
    )


MAX_WINDOW_CHARS = 3800


def _build_windows(
    pages: list[VlmPageResult],
    batch_size: int,
    overlap: int,
) -> list[list[VlmPageResult]]:
    """依最大頁數與最大字元預算雙重切分滑動視窗，避免同時收錄宣導事項與議題時 JSON 輸出超過 Context 上限。"""
    if not pages:
        return []
    effective_batch = min(batch_size, 4)
    windows: list[list[VlmPageResult]] = []
    idx = 0
    while idx < len(pages):
        window: list[VlmPageResult] = []
        char_sum = 0
        j = idx
        while j < len(pages) and len(window) < effective_batch:
            page_len = len(pages[j].verbatim_text)
            if window and (char_sum + page_len > MAX_WINDOW_CHARS):
                break
            window.append(pages[j])
            char_sum += page_len
            j += 1

        windows.append(window)
        if j >= len(pages):
            break
        actual_overlap = min(overlap, len(window) - 1) if len(window) > 1 else 0
        idx = max(idx + 1, j - actual_overlap)
    return windows


def _merge_longer_text(existing: str, incoming: str) -> str:
    a = existing.strip()
    b = incoming.strip()
    if not a:
        return b
    if not b:
        return a
    if b in a:
        return a
    if a in b:
        return b
    return f"{a}\n{b}"


def _derive_announcement_topic(text: str, code: str | None) -> str:
    first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    if len(first_line) > 72:
        first_line = f"{first_line[:70]}…"
    if first_line:
        return first_line
    return code or "宣導事項"


def _is_same_item(prev: ExtractedProposal, curr: ExtractedProposal) -> bool:
    if prev.item_type != curr.item_type:
        return False
    # 跨視窗合併僅發生於重疊頁或緊鄰續接頁
    if curr.start_page > prev.end_page + 1:
        return False

    prev_t = _normalize_topic_key(prev.topic)
    curr_t = _normalize_topic_key(curr.topic)

    if prev.proposal_code and curr.proposal_code:
        norm_prev_c = _normalize_topic_key(prev.proposal_code)
        norm_curr_c = _normalize_topic_key(curr.proposal_code)
        if norm_prev_c == norm_curr_c and _has_specific_index(prev.proposal_code):
            if prev.item_type == "proposal":
                return True
            # 宣導事項需主題亦相近或重疊頁才視為同一筆
            if curr.start_page <= prev.end_page and (
                not prev_t or not curr_t or prev_t in curr_t or curr_t in prev_t
            ):
                return True

    if prev_t and curr_t and len(prev_t) >= 6 and len(curr_t) >= 6:
        if prev_t == curr_t or prev_t in curr_t or curr_t in prev_t:
            return True
    return False


def _merge_window_proposals(
    batches: list[list[ExtractedProposal]],
    page_text_map: dict[int, str],
) -> list[ExtractedProposal]:
    """正規化雙軌項目欄位並合併滑動視窗重疊頁產生的重複或跨頁續接項目。"""
    merged: list[ExtractedProposal] = []
    for batch_idx, batch in enumerate(batches):
        for item in batch:
            item_type: ItemType = item.item_type
            code = _normalize_code(item.proposal_code)
            topic = item.topic.strip()
            description = item.description.strip()
            resolution = item.resolution.strip()

            # 排除全空白佔位物件
            if not topic and not description and not resolution:
                continue

            # 若模型標記為宣導事項，統一將內容歸入 description，resolution 保持空字串
            if item_type == "announcement":
                if resolution:
                    description = _merge_longer_text(description, resolution)
                    resolution = ""
                if not description and topic:
                    description = topic
                if not topic and description:
                    topic = _derive_announcement_topic(description, code)

            # 若模型誤將無獨立「決議：/結論：/回覆：」段落之宣導或法規附件條文標為 proposal，自動轉正為 announcement
            elif item_type == "proposal" and not resolution:
                pages_span_text = "\n".join(
                    page_text_map.get(p, "")
                    for p in range(item.start_page, item.end_page + 1)
                )
                has_decision_kw_on_page = bool(
                    re.search(
                        r"(?:^|\n)\s*(?:決議|結論|[^\n]{0,14}回覆)\s*[：:]",
                        pages_span_text,
                    )
                )
                if not has_decision_kw_on_page:
                    item_type = "announcement"
                    if not description and topic:
                        description = topic
                    if not topic and description:
                        topic = _derive_announcement_topic(description, code)
                    code = code or "宣導事項/附件"

            norm_item = ExtractedProposal(
                item_type=item_type,
                proposal_code=code,
                topic=topic,
                description=description,
                resolution=resolution,
                start_page=item.start_page,
                end_page=item.end_page,
                has_media=item.has_media,
            )

            matched_idx: int | None = None
            if batch_idx > 0:
                for idx in range(len(merged) - 1, max(-1, len(merged) - 6), -1):
                    if _is_same_item(merged[idx], norm_item):
                        matched_idx = idx
                        break

            if matched_idx is not None:
                existing = merged[matched_idx]
                merged[matched_idx] = ExtractedProposal(
                    item_type=existing.item_type,
                    proposal_code=existing.proposal_code or norm_item.proposal_code,
                    topic=(
                        existing.topic
                        if len(existing.topic) >= len(norm_item.topic)
                        else norm_item.topic
                    ),
                    description=_merge_longer_text(existing.description, norm_item.description),
                    resolution=_merge_longer_text(existing.resolution, norm_item.resolution),
                    start_page=min(existing.start_page, norm_item.start_page),
                    end_page=max(existing.end_page, norm_item.end_page),
                    has_media=existing.has_media or norm_item.has_media,
                )
            else:
                merged.append(norm_item)

    # 依實體起始與結束頁碼穩定排序，避免單一視窗內模型先列議題再列宣導造成虛擬頁碼逆序
    merged.sort(key=lambda x: (x.start_page, x.end_page))
    return merged


def parse_proposals_from_pages(
    settings: Settings,
    filtered_pages: list[VlmPageResult],
    unload_vlm_first: bool = True,
) -> tuple[list[ExtractedProposal], str | None, date | None]:
    """卸載 Stage 1 VLM 後，使用分批滑動視窗呼叫 LLM 進行跨頁「討論議題」與「宣導事項」JSON 切分。"""
    if unload_vlm_first and settings.vlm_model != settings.etl_llm_model:
        unload_ollama_model(settings, settings.vlm_model)

    if not filtered_pages:
        return [], None, None

    effective_pages = filtered_pages
    page_media_map = {p.page_number: p.has_media for p in effective_pages}
    page_text_map = {p.page_number: p.verbatim_text for p in effective_pages}
    windows = _build_windows(
        effective_pages,
        batch_size=settings.page_batch_size,
        overlap=settings.page_batch_overlap,
    )

    detected_title: str | None = None
    detected_date: date | None = None
    batch_results: list[list[ExtractedProposal]] = []

    url = f"{settings.ollama_base_url}/api/chat"
    timeout = httpx.Timeout(settings.request_timeout_secs, connect=15.0)
    stage2_num_ctx = max(settings.num_ctx, 12288)

    def _call_window_with_autosplit(
        client: httpx.Client,
        window: list[VlmPageResult],
        carry_in: str,
        label: str,
    ) -> tuple[list[list[ExtractedProposal]], str]:
        formatted_blocks = []
        for p in window:
            header = (
                f"=== [PAGE_{p.page_number}] "
                f"(page_type={p.page_type}, has_media={str(p.has_media).lower()}) ==="
            )
            formatted_blocks.append(f"{header}\n{p.verbatim_text}")

        joined_text = "\n\n".join(formatted_blocks)
        valid_page_nums = [p.page_number for p in window]
        user_prompt = (
            f"【本視窗合法實體頁碼清單：{valid_page_nums}（最小頁碼={valid_page_nums[0]}，最大頁碼={valid_page_nums[-1]}；"
            f"start_page 與 end_page 必須介於 {valid_page_nums[0]} 到 {valid_page_nums[-1]} 之間，嚴禁超出！）】\n\n"
        )
        if carry_in:
            user_prompt += (
                f"【前一批次末尾項目提示（若首頁為同一宣導事項或討論議題跨頁延續，請保持相同 item_type 與編號/主題以便系統合併）】：\n"
                f"{carry_in}\n\n"
            )
        user_prompt += f"請將以下會議紀錄頁面逐項切分為『宣導事項 (announcement)』與『討論議題 (proposal)』JSON：\n\n{joined_text}"

        logger.info(
            "[Stage 2 LLM: %s] 解析視窗 %s (P.%d ~ P.%d, 字數=%d)...",
            settings.etl_llm_model,
            label,
            window[0].page_number,
            window[-1].page_number,
            len(joined_text),
        )

        nonlocal detected_title, detected_date
        parsed_batch: _BatchParseOutput | None = None
        last_err: Exception | None = None
        max_attempts = 2 if len(window) > 1 else 3

        for attempt in range(1, max_attempts + 1):
            temp = 0.0 if attempt == 1 else 0.15 * attempt
            payload = {
                "model": settings.etl_llm_model,
                "stream": False,
                "think": settings.think,
                "format": "json",
                "keep_alive": "5m",
                "options": {
                    "temperature": temp,
                    "repeat_penalty": 1.1,
                    "num_predict": 8192,
                    "num_ctx": stage2_num_ctx,
                },
                "messages": [
                    {"role": "system", "content": STAGE2_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
            }
            try:
                resp = client.post(url, json=payload)
                resp.raise_for_status()
                content = resp.json().get("message", {}).get("content", "")
                cleaned = strip_thinking_and_fences(content)
                parsed_batch = _BatchParseOutput.model_validate_json(cleaned)
                break
            except (httpx.HTTPError, ValidationError, json.JSONDecodeError, KeyError) as exc:
                last_err = exc
                logger.warning(
                    "Stage 2 視窗 %s 解析重試 (%d/%d): %s",
                    label,
                    attempt,
                    max_attempts,
                    exc,
                )
                # 若多頁視窗發生 JSON 截斷 (EOF)，立即二分切小視窗重試，不浪費重試次數
                if len(window) > 1 and "EOF while parsing" in str(exc):
                    break
                time.sleep(1.5 * attempt)

        if parsed_batch is None:
            if len(window) > 1:
                mid = len(window) // 2
                logger.info(
                    "視窗 %s 自動二分拆解為兩子視窗 (P.%d~P.%d 與 P.%d~P.%d)...",
                    label,
                    window[0].page_number,
                    window[mid - 1].page_number,
                    window[mid].page_number,
                    window[-1].page_number,
                )
                left_batches, mid_carry = _call_window_with_autosplit(
                    client, window[:mid], carry_in, f"{label}a"
                )
                right_batches, final_carry = _call_window_with_autosplit(
                    client, window[mid:], mid_carry, f"{label}b"
                )
                return left_batches + right_batches, final_carry
            raise RuntimeError(f"Stage 2 視窗 {label} 解析失敗: {last_err}")

        if not detected_title and parsed_batch.meeting_title:
            title_candidate = parsed_batch.meeting_title.strip()
            if title_candidate and title_candidate.lower() != "null":
                detected_title = title_candidate

        if detected_date is None and parsed_batch.meeting_date:
            detected_date = parse_date_from_text(parsed_batch.meeting_date)

        next_carry = carry_in
        if parsed_batch.proposals:
            tail = parsed_batch.proposals[-1]
            next_carry = (
                f"類型={tail.item_type}, 編號={tail.proposal_code}, "
                f"主題={tail.topic}, 起始頁={tail.start_page}"
            )
        return [parsed_batch.proposals], next_carry

    with httpx.Client(timeout=timeout) as client:
        carry_hint = ""
        for win_idx, window in enumerate(windows, start=1):
            sub_batches, carry_hint = _call_window_with_autosplit(
                client, window, carry_hint, f"{win_idx}/{len(windows)}"
            )
            batch_results.extend(sub_batches)

    merged_proposals = _merge_window_proposals(batch_results, page_text_map)

    # 雙重確保：若涵蓋之任一頁碼在 Stage 1 被標記 has_media=True 或內文含 [附圖/附表]，強制設為 True
    final_proposals: list[ExtractedProposal] = []
    for prop in merged_proposals:
        range_has_media = any(
            page_media_map.get(p_num, False)
            for p_num in range(prop.start_page, prop.end_page + 1)
        )
        text_has_marker = (
            "[附圖" in prop.description
            or "[附表" in prop.description
            or "[附圖" in prop.resolution
            or "[附表" in prop.resolution
        )
        final_proposals.append(
            prop.model_copy(
                update={"has_media": prop.has_media or range_has_media or text_has_marker}
            )
        )

    return final_proposals, detected_title, detected_date


def validate_proposals(
    proposals: list[ExtractedProposal],
    filtered_pages: list[VlmPageResult],
    total_pages: int,
) -> tuple[bool, list[str]]:
    """
    零容錯異常防呆 Gate（支援討論議題與宣導事項雙軌驗證）：
    1. 議題與宣導事項總數為 0 -> NEEDS_REVIEW
    2. 討論議題 (proposal) 之 topic 或 resolution 為空 -> NEEDS_REVIEW
       宣導事項 (announcement) 之 topic 或 description 為空 -> NEEDS_REVIEW
    3. 頁碼超出範圍或 start_page > end_page -> NEEDS_REVIEW
    4. 項目頁碼逆序或漏失含有明確議題/決議或宣導事項標頭的議程頁（跳號斷層）-> NEEDS_REVIEW
    """
    reasons: list[str] = []

    if not proposals:
        reasons.append("未切分出任何討論議題或宣導事項 (items count = 0)")
        return False, reasons

    covered_pages: set[int] = set()
    prev_start = 0

    for idx, prop in enumerate(proposals, start=1):
        label = "宣導事項" if prop.item_type == "announcement" else "討論議題"
        if not prop.topic.strip():
            reasons.append(f"第 {idx} 筆{label}主題/案由 (topic) 為空")
        if prop.item_type == "proposal" and not prop.resolution.strip():
            reasons.append(f"第 {idx} 筆討論議題決議 (resolution) 為空")
        elif prop.item_type == "announcement" and not prop.description.strip():
            reasons.append(f"第 {idx} 筆宣導事項內容 (description) 為空")

        if prop.start_page < 1 or prop.end_page < prop.start_page or prop.end_page > total_pages:
            reasons.append(
                f"第 {idx} 筆{label}頁碼區間異常 ({prop.start_page}~{prop.end_page}，總頁數 {total_pages})"
            )
        else:
            for p_num in range(prop.start_page, prop.end_page + 1):
                covered_pages.add(p_num)

        if prop.start_page < prev_start:
            reasons.append(
                f"第 {idx} 筆{label}發生頁碼逆序斷層 (前項起始頁 {prev_start} > 本項起始頁 {prop.start_page})"
            )
        prev_start = prop.start_page

    # 檢查是否有明確包含「討論議題/決議/結論」或「宣導事項」的議程頁完全未被任何項目覆蓋（頁碼跳號斷層）
    for page in filtered_pages:
        if page.page_type == "agenda_content" and page.page_number not in covered_pages:
            has_proposal_header = any(
                kw in page.verbatim_text
                for kw in ("討論議題", "討論事項", "會議議題與決議", "提案一", "議題一")
            )
            has_decision_kw = any(
                kw in page.verbatim_text for kw in ("決議：", "決議:", "結論：", "結論:")
            )
            has_announcement_header = bool(
                re.search(
                    r"(?:^[壹貳參肆伍陸柒捌玖拾、.\s]*宣導事項\s*[：:]?)",
                    page.verbatim_text,
                    flags=re.MULTILINE,
                )
            )
            if has_proposal_header or has_decision_kw or has_announcement_header:
                reasons.append(
                    f"偵測到頁碼跳號斷層：原始第 {page.page_number} 頁含議題/決議或宣導事項文字卻未被納入任何項目區間"
                )

    return len(reasons) == 0, reasons
