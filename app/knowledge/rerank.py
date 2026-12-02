"""
重排序：
- rrf  : Reciprocal Rank Fusion，多库结果按排名融合，无需额外服务
- llm  : 让大模型对候选片段排序（更准但更慢、更贵）
"""
from __future__ import annotations

import asyncio
import json

from app.core.config import settings
from app.core.logger import get_logger
from app.core.llm import llm
from app.agent.prompts.templates import RERANK_SYSTEM

log = get_logger("knowledge")


def rrf_fusion(rankings: dict[str, list[dict]], k: int = 60, top_k: int = 4) -> list[dict]:
    """rankings: {collection: [hit...]}，每个 hit 带 score。返回融合后的 Top-K。"""
    scores: dict[str, float] = {}
    first: dict[str, dict] = {}
    for col, hits in rankings.items():
        for rank, h in enumerate(hits):
            key = h["id"]
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank + 1)
            if key not in first:
                first[key] = h
    ranked = sorted(scores.items(), key=lambda x: -x[1])
    out = []
    for key, s in ranked[:top_k]:
        h = dict(first[key])
        h["rrf_score"] = s
        out.append(h)
    return out


async def llm_rerank(query: str, hits: list[dict], top_k: int = 4) -> list[dict]:
    if not hits:
        return []
    numbered = "\n".join(f"[{i}] {h['text'][:200]}" for i, h in enumerate(hits))
    try:
        raw = await llm.chat([{"role": "system", "content": RERANK_SYSTEM},
                              {"role": "user", "content": f"问题：{query}\n\n候选：\n{numbered}"}])
        text = raw.content if hasattr(raw, "content") else str(raw)
        order = json.loads(_json_block(text))
        out = [hits[i] for i in order if isinstance(i, int) and 0 <= i < len(hits)]
        return out[:top_k] if out else hits[:top_k]
    except Exception as e:  # noqa: BLE001
        log.warning("LLM 重排失败，回退原始顺序: %s", e)
        return hits[:top_k]


def _json_block(text: str) -> str:
    s, e = text.find("["), text.rfind("]")
    return text[s : e + 1] if s >= 0 and e > s else "[]"


async def dashscope_rerank(query: str, hits: list[dict], top_k: int = 4) -> list[dict]:
    """阿里云百炼原生重排（qwen3.7-text-rerank）。失败时回退 RRF，不影响服务。"""
    if not hits:
        return []
    import requests

    try:
        r = await asyncio.to_thread(
            requests.post,
            "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank",
            headers={"Authorization": f"Bearer {settings.api_key}", "Content-Type": "application/json"},
            json={"model": settings.rerank_model, "input": {"query": query, "documents": [h["text"] for h in hits]},
                  "parameters": {"top_n": min(top_k, len(hits)), "return_documents": False}},
            timeout=15,
        )
        r.raise_for_status()
        res = r.json()["output"]["results"]
        out = []
        for item in res:
            h = dict(hits[item["index"]])
            h["rerank_score"] = item["relevance_score"]
            out.append(h)
        return out
    except Exception as e:  # noqa: BLE001
        log.warning("DashScope 重排失败，回退 RRF: %s", e)
        by_col: dict[str, list[dict]] = {}
        for h in hits:
            by_col.setdefault(h["collection"], []).append(h)
        return rrf_fusion(by_col, top_k=top_k)


async def rerank(query: str, hits: list[dict], top_k: int | None = None) -> list[dict]:
    top_k = top_k or settings.rag_top_k
    if settings.reranker == "dashscope":
        return await dashscope_rerank(query, hits, top_k)
    if settings.reranker == "llm":
        return await llm_rerank(query, hits, top_k)
    # rrf：先按 collection 分组（输入已按分数排序），再融合
    by_col: dict[str, list[dict]] = {}
    for h in hits:
        by_col.setdefault(h["collection"], []).append(h)
    return rrf_fusion(by_col, top_k=top_k)
