"""
RAG 节点：按意图选择集合检索，拼接上下文。
检索为空时不生成回答：本轮先给"没查到"的澄清，连续多轮无结果才升级人工。
"""
from __future__ import annotations

from app.agent.state import ChatState, add_trace, emit
from app.core.config import settings
from app.knowledge.retriever import retrieve

COLLECTIONS_BY_INTENT = {
    "商品咨询": ("product", "faq"),
    "政策咨询": ("faq", "product"),   # 政策答案主要在 FAQ；保修等细节也可能写在商品档案里
    "优惠活动": ("faq", "product"),
    "退换货/退款": ("faq",),
    "其他": ("faq", "history"),
}


async def rag_node(state: ChatState, config=None) -> dict:
    cols = COLLECTIONS_BY_INTENT.get(state.get("intent", "其他"), ("faq",))
    emit(state, "retrieving", collections=list(cols))
    hits = await retrieve(state["masked_input"], cols, history=state.get("history"),
                          rewritten=state.get("rewritten_query") or None)
    if not hits:
        add_trace(state, "rag", hits=0, result="empty")
        rounds = state.get("unresolved_rounds", 0) + 1
        if rounds >= settings.max_unresolved_rounds:
            return {"retrieved": [], "context": "", "route": "fallback", "need_human": True,
                    "human_reason": "知识库检索无结果", "unresolved_rounds": rounds, "resolved": False}
        return {"retrieved": [], "context": "", "route": "clarify", "need_human": False,
                "human_reason": "知识库检索无结果", "clarify_kind": "no_result",
                "unresolved_rounds": rounds, "resolved": False}
    # 来源是「文档级」的：同一篇档案的几个切片合成一条，正文里的 [n] 才对得上"第几篇资料"；
    # context 也按合并后的编号拼，模型标注的 [2] 与来源条第 2 条是同一件事
    groups = _group_hits(hits)
    context = _build_context(groups)

    sources = [{"index": i + 1, "title": g["title"], "source": g["label"],
                "collection": g["collection"], "text": "\n".join(g["texts"])}
               for i, g in enumerate(groups)]
    add_trace(state, "rag", hits=len(hits), sources=[s["title"] for s in sources])
    emit(state, "sources", sources=[{k: v for k, v in s.items() if k != "text"} for s in sources])
    return {"retrieved": hits, "context": context, "sources": sources, "resolved": True}


def route_after_rag(state: ChatState) -> str:
    """检索后分流：兜底 -> fallback；没检索到 -> 澄清（走 smalltalk）；有内容 -> answer。

    注意：以前这里只看 need_human，空结果会被直接送进 answer 节点并标记为"已解决"，
    导致 unresolved_rounds 永远清零、"连续 N 轮未解决转人工"这条链路彻底失效。
    """
    if state.get("need_human"):
        return "fallback"
    return "answer" if state.get("retrieved") else "smalltalk"


def _group_hits(hits: list[dict]) -> list[dict]:
    """把同一篇文档的多个切片合并成一个来源。

    商品档案按「规格 / 卖点 / 售后」切成好几段，不合并的话一篇保温杯会返回三条
    同名来源（1/3/4 都是「商品-316 保温杯」），来源条看着像复读，正文里的 [3][4]
    也没法对应到"第几篇资料"。
    """
    groups: list[dict] = []
    pos_of: dict[tuple, int] = {}
    for h in hits:
        meta = h.get("metadata") or {}
        title = str(meta.get("title") or "").strip()
        col = h.get("collection", "")
        # 没有标题的切片（历史对话沉淀）用正文前 40 字做键，仍能按内容合并
        key = (col, title or h["text"][:40])
        pos = pos_of.get(key)
        if pos is None:
            pos_of[key] = len(groups)
            groups.append({"title": title or "历史对话", "label": h.get("label", ""),
                           "collection": col, "texts": [h["text"]]})
        else:
            groups[pos]["texts"].append(h["text"])
    return groups


def _build_context(groups: list[dict]) -> str:
    parts = []
    for i, g in enumerate(groups, 1):
        parts.append(f"[{i}] ({g['label']}) " + " ".join(g["texts"]))
    return "\n\n".join(parts)
