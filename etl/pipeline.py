from __future__ import annotations

import argparse
import logging
import re
import sys
import tempfile
from pathlib import Path

import fitz
import psycopg

from config import Settings, unload_ollama_model
from crawler import DiscoveredPdf, discover_pending_pdfs, parse_date_from_text
from embedder import generate_proposal_embeddings
from pdf_processor import render_pdf_to_images
from proposal_parser import ExtractedProposal, parse_proposals_from_pages, validate_proposals
from question_generator import generate_questions_for_meeting
from vlm_extractor import extract_and_filter_pages, try_load_vlm_cache

logger = logging.getLogger(__name__)


def _format_pgvector(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.8f}" for x in vec) + "]"


def has_vlm_cache(settings: Settings, file_hash: str) -> bool:
    safe_model = re.sub(r"[^a-zA-Z0-9_.-]", "_", settings.vlm_model)
    cache_dir = settings.pdf_source_dir.parent / ".vlm_cache"
    cache_file = cache_dir / f"{file_hash}_{safe_model}_{settings.pdf_render_dpi}.json"
    return cache_file.is_file()


def save_meeting_transaction(
    database_url: str,
    pdf_item: DiscoveredPdf,
    meeting_title: str,
    meeting_date,
    total_pages: int,
    status: str,
    review_reason: str | None,
    proposals: list[ExtractedProposal],
    embeddings: list[list[float]],
    sample_questions: list[str] | None = None,
) -> int:
    """以單一 SQL Transaction 寫入 meetings 與 proposals（涵蓋討論議題與宣導事項）。"""
    try:
        with psycopg.connect(database_url, connect_timeout=10) as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO meetings (
                            meeting_title, meeting_date, source_url, file_path,
                            file_hash, total_pages, status, review_reason
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (source_url) DO UPDATE SET
                            meeting_title = EXCLUDED.meeting_title,
                            meeting_date = EXCLUDED.meeting_date,
                            file_path = EXCLUDED.file_path,
                            file_hash = EXCLUDED.file_hash,
                            total_pages = EXCLUDED.total_pages,
                            status = EXCLUDED.status,
                            review_reason = EXCLUDED.review_reason
                        RETURNING id;
                        """,
                        (
                            meeting_title,
                            meeting_date,
                            pdf_item.source_url,
                            str(pdf_item.file_path),
                            pdf_item.file_hash,
                            total_pages,
                            status,
                            review_reason,
                        ),
                    )
                    row = cur.fetchone()
                    if row is None:
                        raise RuntimeError("寫入 meetings 未回傳 id")
                    meeting_id = int(row[0])

                    cur.execute("DELETE FROM proposals WHERE meeting_id = %s;", (meeting_id,))
                    cur.execute("DELETE FROM sample_questions WHERE meeting_id = %s;", (meeting_id,))

                    for prop, vec in zip(proposals, embeddings, strict=True):
                        cur.execute(
                            """
                            INSERT INTO proposals (
                                meeting_id, item_type, proposal_code, topic, description,
                                resolution, start_page, end_page, has_media, embedding
                            )
                            VALUES (
                                %s, %s, %s, %s, %s,
                                %s, %s, %s, %s, %s::vector
                            );
                            """,
                            (
                                meeting_id,
                                prop.item_type,
                                prop.proposal_code,
                                prop.topic,
                                prop.description,
                                prop.resolution,
                                prop.start_page,
                                prop.end_page,
                                prop.has_media,
                                _format_pgvector(vec),
                            ),
                        )

                    for q_text in sample_questions or []:
                        cur.execute(
                            "INSERT INTO sample_questions (meeting_id, question) VALUES (%s, %s);",
                            (meeting_id, q_text),
                        )
        return meeting_id
    except psycopg.Error as exc:
        logger.error("資料庫交易寫入失敗 (%s): %s", pdf_item.file_path.name, exc)
        raise


def _is_persistable_item(p: ExtractedProposal, total_pages: int) -> bool:
    if not p.topic.strip():
        return False
    if not (1 <= p.start_page <= p.end_page <= total_pages):
        return False
    if p.item_type == "proposal":
        return bool(p.resolution.strip())
    return bool(p.description.strip())


def process_single_pdf(settings: Settings, pdf_item: DiscoveredPdf) -> tuple[int, str, int]:
    """對單份 PDF 執行完整 Stage 1 -> Stage 2 -> Stage 3 解析與入庫。"""
    logger.info("============================================================")
    logger.info("開始處理會議檔案: %s", pdf_item.file_path.name)

    with fitz.open(pdf_item.file_path) as doc:
        total_pages = len(doc)

    cached_vlm = try_load_vlm_cache(settings, pdf_item.file_hash, total_pages)
    if cached_vlm is not None:
        all_vlm_pages, filtered_pages = cached_vlm
        vlm_was_loaded = False
    else:
        with tempfile.TemporaryDirectory(prefix="consensus_etl_") as tmp_dir:
            rendered_pages = render_pdf_to_images(
                pdf_path=pdf_item.file_path,
                output_dir=Path(tmp_dir),
                dpi=settings.pdf_render_dpi,
            )
            total_pages = len(rendered_pages)
            all_vlm_pages, filtered_pages = extract_and_filter_pages(
                settings,
                rendered_pages,
                file_hash=pdf_item.file_hash,
            )
        vlm_was_loaded = True

    # 若檔案整份都是公文函無任何議程頁，直接標記 NEEDS_REVIEW
    if not filtered_pages:
        if vlm_was_loaded:
            unload_ollama_model(settings, settings.vlm_model)
        reason = "過濾公文函後無任何議程內容頁 (agenda_content = 0)"
        logger.warning("檔案 %s 觸發防呆：%s", pdf_item.file_path.name, reason)
        meeting_id = save_meeting_transaction(
            database_url=settings.database_url,
            pdf_item=pdf_item,
            meeting_title=pdf_item.meeting_title,
            meeting_date=pdf_item.meeting_date,
            total_pages=total_pages,
            status="NEEDS_REVIEW",
            review_reason=reason,
            proposals=[],
            embeddings=[],
        )
        return meeting_id, "NEEDS_REVIEW", 0

    proposals, llm_title, llm_date = parse_proposals_from_pages(
        settings=settings,
        filtered_pages=filtered_pages,
        unload_vlm_first=vlm_was_loaded,
    )

    final_title = llm_title or pdf_item.meeting_title
    final_date = llm_date or pdf_item.meeting_date
    if final_date is None and filtered_pages:
        final_date = parse_date_from_text(filtered_pages[0].verbatim_text)

    is_valid, reasons = validate_proposals(
        proposals=proposals,
        filtered_pages=filtered_pages,
        total_pages=total_pages,
    )
    status = "PUBLISHED" if is_valid else "NEEDS_REVIEW"
    review_reason = None if is_valid else "；".join(reasons)

    if not is_valid:
        logger.warning(
            "檔案 %s 未通過防呆驗證，標記為 NEEDS_REVIEW：%s",
            pdf_item.file_path.name,
            review_reason,
        )

    valid_range_proposals = [p for p in proposals if _is_persistable_item(p, total_pages)]

    # 趁 Stage 2 LLM 仍在 VRAM 中，直接為 PUBLISHED 會議生成 2~3 題業者實務範例查詢問題
    generated_questions: list[str] = []
    if status == "PUBLISHED" and valid_range_proposals:
        generated_questions = generate_questions_for_meeting(
            settings=settings,
            meeting_title=final_title,
            meeting_date=final_date,
            proposals=valid_range_proposals,
        )

    embeddings = generate_proposal_embeddings(
        settings=settings,
        proposals=valid_range_proposals,
        unload_llm_first=True,
    )

    meeting_id = save_meeting_transaction(
        database_url=settings.database_url,
        pdf_item=pdf_item,
        meeting_title=final_title,
        meeting_date=final_date,
        total_pages=total_pages,
        status=status,
        review_reason=review_reason,
        proposals=valid_range_proposals,
        embeddings=embeddings,
        sample_questions=generated_questions,
    )

    ann_count = sum(1 for p in valid_range_proposals if p.item_type == "announcement")
    prop_count = len(valid_range_proposals) - ann_count
    logger.info(
        "完成入庫: meeting_id=%d, title=%s, date=%s, status=%s, 討論議題=%d, 宣導事項=%d",
        meeting_id,
        final_title,
        final_date,
        status,
        prop_count,
        ann_count,
    )
    return meeting_id, status, len(valid_range_proposals)


def main() -> int:
    parser = argparse.ArgumentParser(description="一致性會議紀錄離線 VLM/LLM 解析管線（支援議題與宣導事項）")
    parser.add_argument(
        "--pdf",
        type=Path,
        action="append",
        default=None,
        help="指定一或多份 PDF 檔案路徑進行解析（可重複指定 --pdf）",
    )
    parser.add_argument("--limit", type=int, default=0, help="限制本次最多處理幾份 PDF (0=不限)")
    parser.add_argument("--force", action="store_true", help="忽略雜湊去重強制重新解析覆寫")
    parser.add_argument(
        "--cached-only",
        action="store_true",
        help="僅處理已具備 Stage 1 .vlm_cache 快取之 PDF（免重跑 VLM 影像辨識）",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    settings = Settings.from_env()
    logger.info(
        "啟動 ETL Pipeline | VLM=%s | ETL_LLM=%s | EMBED=%s | Source=%s",
        settings.vlm_model,
        settings.etl_llm_model,
        settings.embed_model,
        settings.pdf_source_dir,
    )

    if args.pdf:
        pending: list[DiscoveredPdf] = []
        for single_pdf in args.pdf:
            pending.extend(
                discover_pending_pdfs(
                    settings=settings,
                    specific_pdf=single_pdf,
                    force=args.force,
                )
            )
    else:
        pending = discover_pending_pdfs(
            settings=settings,
            specific_pdf=None,
            force=args.force,
        )

    if args.cached_only:
        before_cnt = len(pending)
        pending = [item for item in pending if has_vlm_cache(settings, item.file_hash)]
        logger.info("啟用 --cached-only：由 %d 份篩選出 %d 份已具備 Stage 1 快取之 PDF", before_cnt, len(pending))

    if args.limit > 0:
        pending = pending[: args.limit]

    if not pending:
        logger.info("目前沒有待處理的 PDF 檔案。")
        return 0

    failures = 0
    try:
        for item in pending:
            try:
                process_single_pdf(settings, item)
            except Exception as exc:
                failures += 1
                logger.exception("處理檔案 %s 時發生嚴重錯誤: %s", item.file_path.name, exc)
    finally:
        # 管線結束時卸載 embedding 模型，確保線上環境乾淨
        unload_ollama_model(settings, settings.embed_model)

    return 1 if failures > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
