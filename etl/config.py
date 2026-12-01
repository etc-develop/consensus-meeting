from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = PROJECT_ROOT / ".env"
if ENV_PATH.exists():
    load_dotenv(ENV_PATH)


def _parse_bool(val: str | None, default: bool = False) -> bool:
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    database_url: str
    ollama_base_url: str
    vlm_model: str
    etl_llm_model: str
    chat_llm_model: str
    embed_model: str
    num_ctx: int
    think: bool
    request_timeout_secs: float
    pdf_source_dir: Path
    pdf_render_dpi: int
    page_batch_size: int
    page_batch_overlap: int
    crawler_target_url: str

    @classmethod
    def from_env(cls) -> Settings:
        db_url = os.getenv(
            "DATABASE_URL",
            "postgres://postgres:changeme@localhost:5432/consensus_meeting",
        )
        raw_source_dir = os.getenv(
            "PDF_SOURCE_DIR",
            str(PROJECT_ROOT / "data" / "raw_pdfs"),
        )
        batch_size = max(2, int(os.getenv("ETL_PAGE_BATCH_SIZE", "6")))
        batch_overlap = max(0, min(batch_size - 1, int(os.getenv("ETL_PAGE_BATCH_OVERLAP", "1"))))

        return cls(
            database_url=db_url,
            ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/"),
            vlm_model=os.getenv("OLLAMA_VLM_MODEL", "qwen2.5vl:7b"),
            etl_llm_model=os.getenv("OLLAMA_ETL_LLM_MODEL", "qwen3.5:9b"),
            chat_llm_model=os.getenv("OLLAMA_CHAT_LLM_MODEL", "qwen3.5:9b"),
            embed_model=os.getenv("OLLAMA_EMBED_MODEL", "bge-m3"),
            num_ctx=int(os.getenv("OLLAMA_NUM_CTX", "8192")),
            think=_parse_bool(os.getenv("OLLAMA_THINK"), default=False),
            request_timeout_secs=float(os.getenv("OLLAMA_REQUEST_TIMEOUT_SECS", "300")),
            pdf_source_dir=Path(raw_source_dir),
            pdf_render_dpi=int(os.getenv("PDF_RENDER_DPI", "200")),
            page_batch_size=batch_size,
            page_batch_overlap=batch_overlap,
            crawler_target_url=os.getenv("CRAWLER_TARGET_URL", "").strip(),
        )


def unload_ollama_model(settings: Settings, model_name: str) -> None:
    """顯式向 Ollama 發送 keep_alive=0 卸載指定模型以釋放 RTX 3060 VRAM。"""
    url = f"{settings.ollama_base_url}/api/generate"
    payload = {
        "model": model_name,
        "prompt": "",
        "keep_alive": 0,
    }
    for attempt in range(1, 4):
        try:
            with httpx.Client(timeout=30.0) as client:
                resp = client.post(url, json=payload)
                if resp.status_code == 404:
                    logger.warning("模型 %s 不存在無需卸載 (HTTP 404)", model_name)
                    return
                resp.raise_for_status()
            logger.info("已發送 keep_alive=0 卸載模型：%s", model_name)
            time.sleep(1.0)
            return
        except httpx.HTTPError as exc:
            logger.warning(
                "卸載模型 %s 失敗 (第 %d/3 次): %s",
                model_name,
                attempt,
                exc,
            )
            time.sleep(1.5 * attempt)
    logger.error("無法確認模型 %s 是否完成卸載，請繼續留意 VRAM 使用量", model_name)
