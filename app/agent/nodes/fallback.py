"""兜底节点：生成对话摘要、创建（或复用）工单、返回兜底话术。"""
from __future__ import annotations

from app.agent.prompts.templates import (
    FALLBACK_REPLY,
    FALLBACK_REPLY_ANGRY,
    FALLBACK_REPLY_COMPLAINT,
    FALLBACK_REPLY_NO_RESULT,
    FALLBACK_REPLY_TRANSFER,
    FALLBACK_REPLY_UNRESOLVED,
    SUMMARY_SYSTEM,
)
from app.agent.state import ChatState, add_trace, emit
from app.core.config import settings
from app.core.llm import llm
from app.ticket.service import TicketService


async def summarize(state: ChatState) -> str:
    if settings.llm_mode.lower() == "mock":
        return f"用户问题：{state['masked_input'][:80]}；意图：{state.get('intent')}；已调用工具：{[c['name'] for c in state.get('tool_calls', [])] or '无'}"
    conv = "\n".join(f"{'用户' if h['role']=='user' else '客服'}：{h['content']}" for h in (state.get("history") or [])[-8:] + [{"role": "user", "content": state["masked_input"]}])
    try:
        ai = await llm.chat([{"role": "system", "content": SUMMARY_SYSTEM}, {"role": "user", "content": conv}])
        return (ai.content or "").strip()
    except Exception:  # noqa: BLE001
        return state["masked_input"][:100]


def _subject(state: ChatState) -> str:
    """工单标题：意图 + 用户原话，客服一眼能看懂在问什么。"""
    text = (state.get("masked_input") or "").strip().replace("\n", " ")
    intent = state.get("intent") or "咨询"
    if not text:
        return intent
    if intent == "转人工" or intent in text:
        return text[:28]
    return f"{intent}：{text[:24]}"


# 语气火不火，看文本信号，不能只看模型给的 emotion：
# 实测「我要投诉，你们发错货了」模型也会标 angry，于是平静投诉也被套上「理解您的心情」，
# 反而像模板。脏话 / 连续感叹号才是真的在气头上。
_HOT_WORDS = ("垃圾", "什么破", "破东西", "恶心", "骗子", "骗人", "差劲", "无语", "离谱")


def _is_hot(text: str) -> bool:
    bangs = text.count("!") + text.count("！")
    return bangs >= 2 or any(w in text for w in _HOT_WORDS)


async def fallback_node(state: ChatState, config=None) -> dict:
    emit(state, "fallback", reason=state.get("human_reason"))
    summary = await summarize(state)
    db = (config or {}).get("configurable", {}).get("db")
    svc = TicketService(db)
    ticket = svc.create_from_agent(
        session_id=state["session_id"], user_id=state.get("user_id"),
        intent=state.get("intent", ""), reason=state.get("human_reason", "超出能力范围"),
        summary=summary, entities=state.get("entities") or {},
        tool_results={c["name"]: c["result"] for c in state.get("tool_calls", [])},
        risk_level=state.get("risk_level", "normal"), emotion=state.get("emotion", "neutral"),
        subject=_subject(state),
    )
    reason = state.get("human_reason", "")
    # 话术看「为什么来人工」，工单优先级看 risk_level —— 两者不是一回事：
    # 售后投诉在工单侧一律高优先级，但客户语气平静时不该用「理解您的心情」去套近乎，
    # 那反而像模板。所以这里只在真的情绪激烈 / 高风险场景用 ANGRY。
    angry = state.get("emotion") == "angry" and _is_hot(state.get("masked_input", ""))
    high_risk = state.get("risk_level") == "high" and reason == "涉及高风险场景"
    if angry or high_risk:
        reply = FALLBACK_REPLY_ANGRY
    elif state.get("intent") == "转人工":
        reply = FALLBACK_REPLY_TRANSFER
    elif state.get("intent") == "售后投诉":
        reply = FALLBACK_REPLY_COMPLAINT
    elif "检索无结果" in reason or "无可靠结果" in reason:
        reply = FALLBACK_REPLY_NO_RESULT
    elif reason.startswith("连续"):
        reply = FALLBACK_REPLY_UNRESOLVED
    else:
        reply = FALLBACK_REPLY
    # 工单号由前端工单卡片展示，正文里不再重复一遍

    add_trace(state, "fallback", ticket_id=ticket.id, ticket_no=ticket.ticket_no, reason=reason)
    emit(state, "ticket", ticket_id=ticket.id, ticket_no=ticket.ticket_no,
         status=ticket.status, status_label="待分配", reason=reason)
    return {"answer": reply, "ticket_id": ticket.id, "need_human": True, "route": "fallback", "resolved": False}
