from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from datetime import date

import httpx
import psycopg
from pydantic import BaseModel, Field, ValidationError

from config import Settings, unload_ollama_model
from proposal_parser import ExtractedProposal
from vlm_extractor import strip_thinking_and_fences

logger = logging.getLogger(__name__)


class _GeneratedQuestionsOutput(BaseModel):
    questions: list[str] = Field(
        default_factory=list,
        description="供業者查詢參考之 2 至 3 題具體實務問題",
    )


QUESTION_GEN_SYSTEM_PROMPT = """你是一位熟悉台灣經濟部標準檢驗局（BSMI）商品檢驗與檢測技術一致性研討會的專業顧問。
請根據輸入的單場會議紀錄內容（包含討論議題決議與宣導事項），站在「送檢廠商、報驗業者或指定試驗室」的實務查詢角度，設計 2 到 3 題具體、高價值的範例查詢問題，並只輸出合法 JSON：
{
  "questions": [
    "具體問題一？",
    "具體問題二？",
    "具體問題三？"
  ]
}

嚴格遵守以下規範：
1. **問題必須完全獨立自足（嚴禁指代詞）**：
   - 使用者在首頁看到此問題時並不知道它出自哪一場會議，因此問題內**必須明確寫出產品類別、檢驗標準編號（如 CNS / IEC）或具體檢測/發證規定名稱**（例如：「筆記型電腦申請 BSMI RoHS 時，限用物質含有情況標示表的單元項目劃分規定為何？」、「儲能系統 SAT 測試中，8.2.1.4 介電電壓的施打電壓計算公式與位置規定為何？」）。
   - **絕對禁止**出現「本次會議」、「這份紀錄」、「提案一」、「宣導事項二」、「上述商品」等模糊指代詞。
2. **優先挑選實質技術與法規變革主題**：
   - 優先針對具體檢測技術判定、標準改版過渡期、證書換發/延展規定、RoHS/VPC 標示要求出題；略過「政風室法律位階聲明」或「引用廠商技術文件需取得同意書」等制式行政提醒（除非整場會議僅有此類項目）。
3. **語氣自然精煉**：
   - 使用繁體中文（台灣檢驗實務用語），每題長度控制在 22 至 68 字之間，以問號「？」結尾，亦可適度引導跨年度演變查詢（如「歷年一致性會議對於…之規定演變為何？」）。"""


def _is_routine_boilerplate(item: ExtractedProposal) -> bool:
    combined = f"{item.topic}\n{item.description}\n{item.resolution}"
    routine_markers = ("政風室", "法律位階高於檢驗一致性會議", "侵犯到廠商的智慧財產權")
    return any(m in combined for m in routine_markers)


def _build_meeting_digest(
    meeting_title: str,
    meeting_date: date | None,
    items: list[ExtractedProposal],
) -> str:
    substantive = [it for it in items if not _is_routine_boilerplate(it)]
    selected = substantive if substantive else items
    selected = selected[:10]

    date_str = meeting_date.isoformat() if meeting_date else "未載明日期"
    lines = [f"會議名稱：{meeting_title}", f"會議日期：{date_str}", "會議重點項目："]
    for idx, it in enumerate(selected, start=1):
        kind = "宣導事項" if it.item_type == "announcement" else "討論議題"
        body = (it.resolution if it.item_type == "proposal" else it.description).strip()
        if len(body) > 260:
            body = f"{body[:260]}…"
        topic_short = it.topic.strip()
        if len(topic_short) > 120:
            topic_short = f"{topic_short[:120]}…"
        lines.append(f"[{idx}] ({kind}) 主題：{topic_short}\n    內容摘要：{body}")
    return "\n".join(lines)


def _clean_questions(raw_questions: list[str]) -> list[str]:
    banned_substrings = ("本次會議", "本會議", "這份會議", "這份紀錄", "上述")
    cleaned: list[str] = []
    seen: set[str] = set()

    for q in raw_questions:
        s = re.sub(r"^\s*[\d一二三四五、.)）\-*]+\s*", "", str(q)).strip()
        if len(s) < 12 or len(s) > 110:
            continue
        if any(b in s for b in banned_substrings):
            continue
        if not s.endswith(("？", "?")):
            s = f"{s}？"
        s = s.replace("?", "？")
        norm = re.sub(r"\s+", "", s)
        if norm not in seen:
            seen.add(norm)
            cleaned.append(s)
        if len(cleaned) >= 3:
            break

    return cleaned


def generate_questions_for_meeting(
    settings: Settings,
    meeting_title: str,
    meeting_date: date | None,
    proposals: list[ExtractedProposal],
    client: httpx.Client | None = None,
) -> list[str]:
    """針對單場 PUBLISHED 會議呼叫本地 LLM 產出 2–3 題業者實務範例查詢題目。"""
    if not proposals:
        return []

    digest = _build_meeting_digest(meeting_title, meeting_date, proposals)
    url = f"{settings.ollama_base_url}/api/chat"
    own_client = client is None
    http_client = client or httpx.Client(
        timeout=httpx.Timeout(settings.request_timeout_secs, connect=15.0)
    )

    try:
        for attempt in range(1, 3):
            payload = {
                "model": settings.etl_llm_model,
                "stream": False,
                "think": settings.think,
                "format": "json",
                "keep_alive": "5m",
                "options": {
                    "temperature": 0.35 if attempt == 1 else 0.5,
                    "num_predict": 512,
                    "num_ctx": 4096,
                },
                "messages": [
                    {"role": "system", "content": QUESTION_GEN_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": f"請根據以下會議紀錄產出 2 至 3 題供業者參考的範例查詢問題 JSON：\n\n{digest}",
                    },
                ],
            }
            try:
                resp = http_client.post(url, json=payload)
                resp.raise_for_status()
                content = resp.json().get("message", {}).get("content", "")
                parsed = _GeneratedQuestionsOutput.model_validate_json(
                    strip_thinking_and_fences(content)
                )
                valid_qs = _clean_questions(parsed.questions)
                if valid_qs:
                    return valid_qs
            except (httpx.HTTPError, ValidationError, json.JSONDecodeError, KeyError) as exc:
                logger.warning("生成會議範例問題重試 (%d/2) [%s]: %s", attempt, meeting_title, exc)
                time.sleep(1.0)
    finally:
        if own_client:
            http_client.close()

    return []


def backfill_existing_published_meetings(
    settings: Settings,
    limit: int = 0,
    force: bool = False,
) -> int:
    """掃描資料庫內尚未產生範例題目的 PUBLISHED 會議，批次生成並寫入 sample_questions 表。"""
    with psycopg.connect(settings.database_url, connect_timeout=10) as conn:
        with conn.cursor() as cur:
            if force:
                cur.execute(
                    """
                    SELECT m.id, m.meeting_title, m.meeting_date
                    FROM meetings m
                    WHERE m.status = 'PUBLISHED'
                    ORDER BY m.meeting_date DESC NULLS LAST, m.id DESC
                    """
                )
            else:
                cur.execute(
                    """
                    SELECT m.id, m.meeting_title, m.meeting_date
                    FROM meetings m
                    WHERE m.status = 'PUBLISHED'
                      AND NOT EXISTS (
                          SELECT 1 FROM sample_questions sq WHERE sq.meeting_id = m.id
                      )
                    ORDER BY m.meeting_date DESC NULLS LAST, m.id DESC
                    """
                )
            target_meetings = cur.fetchall()

    if limit > 0:
        target_meetings = target_meetings[:limit]

    if not target_meetings:
        logger.info("所有 PUBLISHED 會議皆已具備範例查詢題目，無需補齊。")
        return 0

    logger.info("準備為 %d 場 PUBLISHED 會議產出範例查詢題目...", len(target_meetings))
    total_inserted = 0
    timeout = httpx.Timeout(settings.request_timeout_secs, connect=15.0)

    with httpx.Client(timeout=timeout) as http_client:
        for idx, (m_id, m_title, m_date) in enumerate(target_meetings, start=1):
            with psycopg.connect(settings.database_url, connect_timeout=10) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT item_type, proposal_code, topic, COALESCE(description, ''), resolution, start_page, end_page, has_media
                        FROM proposals
                        WHERE meeting_id = %s
                        ORDER BY start_page ASC, id ASC
                        """,
                        (m_id,),
                    )
                    rows = cur.fetchall()

            props = [
                ExtractedProposal(
                    item_type=r[0],
                    proposal_code=r[1],
                    topic=r[2],
                    description=r[3],
                    resolution=r[4],
                    start_page=r[5],
                    end_page=r[6],
                    has_media=r[7],
                )
                for r in rows
            ]
            if not props:
                continue

            questions = generate_questions_for_meeting(
                settings=settings,
                meeting_title=m_title,
                meeting_date=m_date,
                proposals=props,
                client=http_client,
            )
            if not questions:
                logger.warning("[%d/%d] 會議 #%d 未產出有效題目，略過", idx, len(target_meetings), m_id)
                continue

            with psycopg.connect(settings.database_url, connect_timeout=10) as conn:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.execute("DELETE FROM sample_questions WHERE meeting_id = %s;", (m_id,))
                        for q in questions:
                            cur.execute(
                                "INSERT INTO sample_questions (meeting_id, question) VALUES (%s, %s);",
                                (m_id, q),
                            )
            total_inserted += len(questions)
            logger.info(
                "[%d/%d] 會議 #%d (%s) 已寫入 %d 題範例問題",
                idx,
                len(target_meetings),
                m_id,
                m_title,
                len(questions),
            )

    if settings.etl_llm_model != settings.chat_llm_model:
        unload_ollama_model(settings, settings.etl_llm_model)

    logger.info("完成批次範例題目補齊：共新增/更新 %d 題。", total_inserted)
    return total_inserted


def main() -> int:
    parser = argparse.ArgumentParser(description="批次產出各場 PUBLISHED 會議之業者範例查詢題目")
    parser.add_argument("--limit", type=int, default=0, help="限制最多處理幾場會議 (0=全部)")
    parser.add_argument("--force", action="store_true", help="強制重新產出所有 PUBLISHED 會議之題目")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    settings = Settings.from_env()
    backfill_existing_published_meetings(settings, limit=args.limit, force=args.force)
    return 0


if __name__ == "__main__":
    sys.exit(main())
