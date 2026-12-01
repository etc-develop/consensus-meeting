from __future__ import annotations

import base64
import json
import logging
import re
import time
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator

from config import Settings
from pdf_processor import RenderedPage

logger = logging.getLogger(__name__)

PageType = Literal["official_letter", "agenda_content", "attachment"]


class _VlmRawResponse(BaseModel):
    page_type: PageType = Field(
        description="頁面類型：official_letter (機關發文函/轉發公文首頁)、agenda_content (會議議程與提案討論紀錄)、attachment (純附圖或複雜附表附件頁)"
    )
    has_media: bool = Field(
        description="頁面是否包含複雜數據表格、收費對照表、工程圖、流程圖或技術圖片"
    )
    verbatim_text: str = Field(
        description="逐字辨識之正體中文原文，保留換行與條列；遇到圖片或複雜表格僅輸出 [附圖/附表] 標記，嚴禁臆測數據"
    )

    @field_validator("verbatim_text", mode="before")
    @classmethod
    def _coerce_verbatim_text(cls, v: object) -> str:
        if v is None:
            return ""
        if isinstance(v, list):
            return "\n".join(str(item) for item in v)
        return str(v)


class VlmPageResult(BaseModel):
    page_number: int
    page_type: PageType
    has_media: bool
    verbatim_text: str


VLM_SYSTEM_PROMPT = """你是一位嚴謹的台灣政府與專業機構「一致性會議紀錄」視覺解析引擎。
請逐頁檢視輸入的會議文件影像，並嚴格只輸出一個合法 JSON 物件，欄位固定如下：
{
  "page_type": "official_letter" | "agenda_content" | "attachment",
  "has_media": true | false,
  "verbatim_text": "逐字正體中文原文"
}

嚴格遵守以下零容錯規範：
1. **頁面分類 (`page_type`)**：
   - `"official_letter"`：機關公文函或書函（特徵包含「函」、「書函」、「受文者」、「發文日期」、「發文字號」、「主旨」、「正本」、「副本」等前置轉發公文頁）。
   - `"agenda_content"`：會議紀錄正文、會議標題資訊、開會時間地點、討論事項、提案案號、案由、說明、決議內容、簽名冊。
   - `"attachment"`：獨立的純附圖頁、結構示意圖頁或大型複雜附表附件頁。

2. **圖表偵測與零臆測原則 (`has_media`)**：
   - 若頁面內含有任何**複雜表格（多欄數據表、測試標準對照表）或技術圖片/電路圖/結構圖/流程圖**，必須將 `has_media` 設為 `true`。
   - 對於複雜表格與技術圖片區域，請勿嘗試硬轉或猜測內部格線數據，僅在對應段落位置輸出 `[附圖/附表]` 標記（若有表名或圖名標題可保留標題文字，再接 `[附圖/附表]`）；簽名欄空白格請勿重複輸出無意義符號。

3. **逐字原文提取 (`verbatim_text`)**：
   - 必須**逐字保留正體中文原文、標點符號、換行與條列編號**（例如：提案一、案由：、說明：、一、(一)、1.、決議：）。
   - 嚴禁摘要、改寫、濃縮，亦嚴禁重複輸出相同句子。"""


def strip_thinking_and_fences(raw_text: str) -> str:
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def extract_single_page(
    client: httpx.Client,
    settings: Settings,
    rendered_page: RenderedPage,
) -> VlmPageResult:
    """呼叫本地 Ollama VLM 模型解析單頁 PNG 圖檔。"""
    img_b64 = base64.b64encode(rendered_page.image_path.read_bytes()).decode("ascii")
    url = f"{settings.ollama_base_url}/api/chat"

    last_err: Exception | None = None
    for attempt in range(1, 4):
        temp = 0.0 if attempt == 1 else 0.15 * attempt
        payload = {
            "model": settings.vlm_model,
            "stream": False,
            "think": settings.think,
            "format": "json",
            "keep_alive": "5m",
            "options": {
                "temperature": temp,
                "repeat_penalty": 1.15,
                "repeat_last_n": 128,
                "num_predict": 2500,
                "num_ctx": settings.num_ctx,
            },
            "messages": [
                {"role": "system", "content": VLM_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"這是原始 PDF 第 {rendered_page.page_number} 頁影像。"
                        "請以 JSON 格式回傳 page_type、has_media 與 verbatim_text（複雜表格與圖片僅標記 [附圖/附表]）。"
                    ),
                    "images": [img_b64],
                },
            ],
        }
        try:
            resp = client.post(url, json=payload)
            resp.raise_for_status()
            body = resp.json()
            content = body.get("message", {}).get("content", "")
            cleaned = strip_thinking_and_fences(content)
            parsed = _VlmRawResponse.model_validate_json(cleaned)

            has_media = parsed.has_media or ("[附圖" in parsed.verbatim_text) or ("[附表" in parsed.verbatim_text)
            return VlmPageResult(
                page_number=rendered_page.page_number,
                page_type=parsed.page_type,
                has_media=has_media,
                verbatim_text=parsed.verbatim_text.strip(),
            )
        except (httpx.HTTPError, ValidationError, json.JSONDecodeError, KeyError) as exc:
            last_err = exc
            logger.warning(
                "Stage 1 VLM 第 %d 頁解析重試 (%d/3): %s",
                rendered_page.page_number,
                attempt,
                exc,
            )
            time.sleep(2.0 * attempt)

    raise RuntimeError(
        f"Stage 1 VLM 無法解析第 {rendered_page.page_number} 頁: {last_err}"
    )


def _filter_non_letter_pages(all_results: list[VlmPageResult]) -> list[VlmPageResult]:
    filtered_pages: list[VlmPageResult] = []
    seen_agenda = False
    for page_res in all_results:
        if page_res.page_type == "official_letter":
            logger.info("過濾公文函頁：原始第 %d 頁", page_res.page_number)
            continue
        if not page_res.verbatim_text.strip() and not page_res.has_media:
            logger.info("略過空白頁：原始第 %d 頁", page_res.page_number)
            continue
        if page_res.page_type == "agenda_content":
            seen_agenda = True
            filtered_pages.append(page_res)
        elif page_res.page_type == "attachment" and seen_agenda:
            filtered_pages.append(page_res)
        else:
            logger.info("略過前置非議程頁：原始第 %d 頁 (%s)", page_res.page_number, page_res.page_type)
    return filtered_pages


def try_load_vlm_cache(
    settings: Settings,
    file_hash: str | None,
    expected_pages: int,
) -> tuple[list[VlmPageResult], list[VlmPageResult]] | None:
    """若已存在與總頁數相符之 Stage 1 VLM 快取，直接讀取回傳（免除 PDF 轉圖與 VLM 推論）。"""
    if not file_hash:
        return None
    safe_model = re.sub(r"[^a-zA-Z0-9_.-]", "_", settings.vlm_model)
    cache_dir = settings.pdf_source_dir.parent / ".vlm_cache"
    cache_file = cache_dir / f"{file_hash}_{safe_model}_{settings.pdf_render_dpi}.json"
    if not cache_file.exists():
        return None
    try:
        raw_list = json.loads(cache_file.read_text(encoding="utf-8"))
        cached_results = [VlmPageResult.model_validate(item) for item in raw_list]
        if len(cached_results) == expected_pages:
            logger.info("命中 Stage 1 VLM 頁面快取（免轉圖）：%s", cache_file.name)
            return cached_results, _filter_non_letter_pages(cached_results)
    except (OSError, ValidationError, json.JSONDecodeError) as exc:
        logger.warning("讀取 VLM 快取失敗，將重新轉圖解析: %s", exc)
    return None


def extract_and_filter_pages(
    settings: Settings,
    rendered_pages: list[RenderedPage],
    file_hash: str | None = None,
) -> tuple[list[VlmPageResult], list[VlmPageResult]]:
    """逐頁執行 VLM 提取（支援依 file_hash + vlm_model 快取頁面辨識結果），回傳 (全部頁面結果, 過濾後議程頁面)。"""
    cached = try_load_vlm_cache(settings, file_hash, len(rendered_pages))
    if cached is not None:
        return cached

    cache_file = None
    if file_hash:
        safe_model = re.sub(r"[^a-zA-Z0-9_.-]", "_", settings.vlm_model)
        cache_dir = settings.pdf_source_dir.parent / ".vlm_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file = cache_dir / f"{file_hash}_{safe_model}_{settings.pdf_render_dpi}.json"

    all_results: list[VlmPageResult] = []
    timeout = httpx.Timeout(settings.request_timeout_secs, connect=15.0)

    with httpx.Client(timeout=timeout) as client:
        for page in rendered_pages:
            logger.info(
                "[Stage 1 VLM: %s] 正在解析第 %d/%d 頁...",
                settings.vlm_model,
                page.page_number,
                len(rendered_pages),
            )
            result = extract_single_page(client, settings, page)
            logger.info(
                "  -> P.%d 分類=%s, has_media=%s, 字數=%d",
                result.page_number,
                result.page_type,
                result.has_media,
                len(result.verbatim_text),
            )
            all_results.append(result)

    if cache_file is not None:
        try:
            cache_file.write_text(
                json.dumps([r.model_dump() for r in all_results], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.warning("寫入 VLM 快取失敗: %s", exc)

    return all_results, _filter_non_letter_pages(all_results)
