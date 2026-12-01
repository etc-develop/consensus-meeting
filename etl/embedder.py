from __future__ import annotations

import logging
import time

import httpx

from config import Settings, unload_ollama_model
from proposal_parser import ExtractedProposal

logger = logging.getLogger(__name__)

EXPECTED_EMBEDDING_DIM = 1024


def build_embedding_input(prop: ExtractedProposal) -> str:
    type_tag = "【宣導事項】" if prop.item_type == "announcement" else "【討論議題】"
    code_prefix = f"{prop.proposal_code} " if prop.proposal_code else ""
    header = f"{type_tag}{code_prefix}{prop.topic}".strip()
    parts = [p for p in (header, prop.description.strip(), prop.resolution.strip()) if p]
    return "\n".join(parts)


def generate_proposal_embeddings(
    settings: Settings,
    proposals: list[ExtractedProposal],
    unload_llm_first: bool = True,
) -> list[list[float]]:
    """卸載切分用 LLM 後，呼叫 Ollama bge-m3 為每筆討論議題與宣導事項產生 1024 維向量。"""
    if unload_llm_first and settings.etl_llm_model != settings.embed_model:
        unload_ollama_model(settings, settings.etl_llm_model)

    if not proposals:
        return []

    url = f"{settings.ollama_base_url}/api/embed"
    timeout = httpx.Timeout(settings.request_timeout_secs, connect=15.0)
    embeddings: list[list[float]] = []

    with httpx.Client(timeout=timeout) as client:
        for idx, prop in enumerate(proposals, start=1):
            combined_text = build_embedding_input(prop)
            payload = {
                "model": settings.embed_model,
                "input": combined_text,
                "keep_alive": "5m",
            }

            vec: list[float] | None = None
            last_err: Exception | None = None
            for attempt in range(1, 4):
                try:
                    resp = client.post(url, json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                    raw_vecs = data.get("embeddings") or []
                    if not raw_vecs or not isinstance(raw_vecs[0], list):
                        raise ValueError(f"Ollama /api/embed 回傳格式異常: {data}")
                    candidate = [float(x) for x in raw_vecs[0]]
                    if len(candidate) != EXPECTED_EMBEDDING_DIM:
                        raise ValueError(
                            f"向量維度不符預期：預期 {EXPECTED_EMBEDDING_DIM}，實得 {len(candidate)}"
                        )
                    vec = candidate
                    break
                except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                    last_err = exc
                    logger.warning(
                        "Stage 3 Embedding 第 %d/%d 筆重試 (%d/3): %s",
                        idx,
                        len(proposals),
                        attempt,
                        exc,
                    )
                    time.sleep(1.5 * attempt)

            if vec is None:
                raise RuntimeError(f"Stage 3 無法為第 {idx} 筆項目產生向量: {last_err}")

            embeddings.append(vec)

    logger.info(
        "[Stage 3 Embed: %s] 已完成 %d 筆項目（議題＋宣導事項）之 %d 維向量化",
        settings.embed_model,
        len(embeddings),
        EXPECTED_EMBEDDING_DIM,
    )
    return embeddings
