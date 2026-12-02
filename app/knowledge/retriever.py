"""
检索流程：查询改写 → 三库并行检索 → 阈值过滤 → 重排 → Top-K。
检索不到可靠内容时返回空列表，由上层走兜底，绝不编造。
"""
from __future__ import annotations

import asyncio

from app.core import metrics
from app.core.config import settings
from app.core.logger import get_logger
from app.core.llm import llm
from app.knowledge.rerank import rerank
from app.knowledge.vector_store import COLLECTION_LABELS, embed_query, get_vector_store

log = get_logger("knowledge")

# 可靠性判定的两个倍数，调整前必须跑 scripts/eval_retrieval.py 看误召：
# _ABS_RATIO 乘在绝对阈值上（0.45 * 1.25 = 0.5625），_REL_RATIO 是 Top1 相对 Top2 的优势。
_ABS_RATIO = 1.25
_REL_RATIO = 1.35


async def rewrite_query(text: str, history: list[dict] | None = None) -> str:
    """结合多轮上下文补全指代。离线模式用规则拼接最近一轮用户话。"""
    history = history or []
    if not history:
        return text
    if settings.llm_mode.lower() == "mock":
        last_user = next((h["content"] for h in reversed(history) if h["role"] == "user"), "")
        return f"{last_user} {text}" if last_user and len(text) < 12 else text
    sys = ("请把用户的追问改写成一句独立完整的问题，结合上文补全指代，只输出改写后的问题。")
    conv = "\n".join(f"{'用户' if h['role']=='user' else '客服'}：{h['content']}" for h in history[-6:])
    try:
        raw = await llm.chat([{"role": "system", "content": sys}, {"role": "user", "content": f"{conv}\n用户：{text}"}])
        out = (raw.content if hasattr(raw, "content") else str(raw)).strip()
        return out or text
    except Exception as e:  # noqa: BLE001
        log.warning("查询改写失败: %s", e)
        return text


async def search(collection: str, query: str, top_k: int | None = None,
                 vector: list[float] | None = None) -> list[dict]:
    top_k = top_k or settings.rag_top_k
    vector = vector if vector is not None else await embed_query(query)
    return await asyncio.to_thread(get_vector_store().query_by_vector, collection, vector, top_k)


def _threshold() -> float:
    """检索阈值。Mock 哈希向量的绝对分数偏低，单独给一个默认值；在线模式用 RAG_SCORE_THRESHOLD。"""
    return settings.mock_rag_threshold if settings.llm_mode.lower() == "mock" else settings.rag_score_threshold


def filter_hits(hits: list[dict]) -> list[dict]:
    """绝对阈值过滤。"""
    thr = _threshold()
    return [h for h in hits if h["score"] >= thr]


def is_reliable(hits: list[dict]) -> bool:
    """
    可靠性判定：避免"查询与资料主题完全不同，却因哈希/向量碰撞得到低分命中"的情况被当作有效检索。
    规则：Top-1 分数需 >= 强相关阈值；或 Top-1 明显高于其后候选（有明显的"最佳答案"）。

    绝对分支的倍数是 1.25 而不是 1.4：阈值（在线 0.45）本身已经是"语义相关"的门槛，
    再要求 1.4 倍等于重复加码。而 FAQ 里同一主题天然有多条（运费 / 时效 / 退货运费各一条），
    真问到时 Top1 与 Top2 咬得很近——实测「深圳直发到美国要多少运费」0.616 vs 0.590，
    旧规则两个分支都不满足，整簇相关问句被打回澄清。
    1.25 倍（0.5625）既留出 25% 的安全边距，也能覆盖 0.55~0.62 这一档真实相关命中；
    基线见 `scripts/eval_retrieval.py`（21 条正例 / 10 条负例，真实 embedding 下零误召）。
    """
    if not hits:
        return False
    thr = _threshold()
    top = hits[0]["score"]
    if top >= thr * _ABS_RATIO:       # 绝对分数足够高（真实 Embedding 下强相关通常 >0.6）
        return True
    rest = [h["score"] for h in hits[1:3]]
    return bool(rest) and top > max(rest) * _REL_RATIO   # 相对优势明显


async def retrieve(query: str, collections: tuple[str, ...] = ("faq", "product"),
                   top_k: int | None = None, history: list[dict] | None = None,
                   rewritten: str | None = None) -> list[dict]:
    """多库检索 + 重排。返回带 collection 标签的 Top-K 片段。

    rewritten：上游（意图识别）已改写好的独立问题；提供时跳过单独的改写调用。
    """
    q = rewritten if (rewritten and history) else await rewrite_query(query, history)
    vector = await embed_query(q)          # 一次向量化，多个集合复用
    results = await asyncio.gather(*(search(c, q, top_k, vector) for c in collections))
    per_col = {c: filter_hits(r) for c, r in zip(collections, results)}
    merged = sorted((h for r in per_col.values() for h in r), key=lambda h: -h["score"])
    if not merged or not is_reliable(merged):
        # 空召回率是"答非所问"最早出现的信号：知识库没覆盖、或闸门过严，都从这里露头
        metrics.inc("rag_empty_total")
        log.info("检索无可靠结果 query=%s scores=%s", q, [round(h["score"], 3) for h in merged[:3]])
        return []
    ranked = await rerank(q, merged, top_k)
    for h in ranked:
        h["label"] = COLLECTION_LABELS.get(h["collection"], h["collection"])
    metrics.inc("rag_hits_total")
    log.info("检索 query=%s 命中=%d", q, len(ranked))
    return ranked
