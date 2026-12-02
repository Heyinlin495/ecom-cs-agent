"""上下文节点：加载多轮历史、脱敏输入。作为图的入口节点。"""
from __future__ import annotations

from app.agent.state import ChatState, add_trace
from app.core.masker import mask_text


def context_node(state: ChatState) -> dict:
    masked = mask_text(state["input"])
    add_trace(state, "context", masked_input=masked, history_len=len(state.get("history", [])))
    return {"masked_input": masked}
