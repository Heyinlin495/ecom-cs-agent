"""
路由节点：根据意图决定走 RAG / 工具 / 闲聊 / 澄清 / 兜底，并在这里统一做人工兜底判定。

兜底（建工单）触发条件：
  1. 用户明确要求转人工
  2. 售后投诉 / 高风险关键词 / 用户情绪激烈
  3. 连续 N 轮仍未解决（含"没听懂"和"知识库没查到"）
其它低置信度、无检索结果的情况先走"澄清"，不立刻建单 —— 避免一句话就甩工单。
"""
from __future__ import annotations

from app.agent.nodes.smalltalk import detect as detect_smalltalk
from app.agent.state import ChatState, add_trace, emit
from app.core.config import settings

# 意图 -> 路由
ROUTE_TABLE = {
    "商品咨询": "rag",
    "政策咨询": "rag",          # 支付/发票/币种/关税/保修/改地址：答案在 FAQ 里，走检索
    "优惠活动": "rag",
    "订单查询": "tools",
    "物流查询": "tools",
    "退换货/退款": "tools",
    "售后投诉": "fallback",
    "转人工": "fallback",
    "闲聊": "smalltalk",
    "其他": "clarify",
}

# 高风险关键词
# 注意：普通咨询（如"开发票"）不算高风险，只有涉及举报、诉讼、索赔、舆情时才升级为人工
HIGH_RISK_WORDS = ["起诉", "律师", "法院", "315", "消协", "曝光", "媒体", "赔偿", "索赔", "诈", "税务举报", "漏税", "违法"]


def decide_human(state: ChatState, *, retrieval_empty: bool = False) -> tuple[bool, str]:
    """返回 (是否兜底, 原因)。低置信度不在此直接兜底，交给澄清流程处理。"""
    intent = state.get("intent", "其他")
    if intent == "转人工":
        return True, "用户要求转人工"
    if state.get("emotion") == "angry":
        return True, "用户情绪激烈"
    if intent == "售后投诉":
        return True, "售后投诉（高风险）"
    text = state.get("masked_input", "")
    if any(w in text for w in HIGH_RISK_WORDS):
        return True, "涉及高风险场景"
    if state.get("unresolved_rounds", 0) >= settings.max_unresolved_rounds:
        return True, f"连续 {state['unresolved_rounds']} 轮未解决"
    if retrieval_empty:
        return False, "知识库检索无结果"
    return False, ""


def _last_chance(state: ChatState) -> bool:
    """本轮澄清后即达到升级阈值 —— 直接升级人工，不再多问一轮。"""
    return state.get("unresolved_rounds", 0) + 1 >= settings.max_unresolved_rounds


def router_node(state: ChatState) -> dict:
    intent = state.get("intent", "其他")
    text = state.get("masked_input", "")
    need, reason = decide_human(state)
    kind = "misunderstood"

    if need:
        route = "fallback"
    elif detect_smalltalk(text):
        route = "smalltalk"          # 问候/致谢/告别/问身份：直接回应，绝不建单
    elif intent == "其他" or float(state.get("confidence", 0)) < settings.intent_confidence_threshold:
        if _last_chance(state):
            route, need, reason = "fallback", True, "连续多轮未能解决用户问题"
        else:
            route = "clarify"
    else:
        route = ROUTE_TABLE.get(intent, "clarify")
        if route == "clarify":
            kind = "misunderstood"

    risk = "high" if (need and reason in ("用户情绪激烈", "售后投诉（高风险）", "涉及高风险场景")) else "normal"
    add_trace(state, "route", route=route, need_human=need, reason=reason)
    emit(state, "route", route=route)
    return {"route": route, "need_human": need, "human_reason": reason,
            "risk_level": risk, "clarify_kind": kind}


def route_after_router(state: ChatState) -> str:
    """条件边：router 之后按状态分流。"""
    if state.get("need_human"):
        return "fallback"
    route = state.get("route", "")
    return route if route in ("rag", "tools", "smalltalk", "clarify") else "clarify"
