"""回答生成节点：基于检索上下文 + 业务数据流式生成回答。"""
from __future__ import annotations

import json

from app.agent.prompts.templates import ANSWER_SYSTEM, ANSWER_USER, ANSWER_NO_CONTEXT_USER
from app.agent.state import ChatState, add_trace, emit, get_writer
from app.core.config import settings
from app.core.llm import llm


def _history_text(history: list[dict]) -> str:
    if not history:
        return "无"
    return "\n".join(f"{'用户' if h['role']=='user' else '客服'}：{h['content'][:120]}" for h in history[-6:])


def build_messages(state: ChatState) -> list[dict]:
    ctx = state.get("context") or ""
    data = json.dumps(_tool_data(state), ensure_ascii=False, default=str) if state.get("tool_calls") else "无"
    hist = _history_text(state.get("history", []))
    tpl = ANSWER_USER if ctx else ANSWER_NO_CONTEXT_USER
    user = tpl.format(context=ctx or "无", data=data, history=hist, question=state["masked_input"])
    return [{"role": "system", "content": ANSWER_SYSTEM}, {"role": "user", "content": user}]


def _tool_data(state: ChatState) -> list[dict]:
    return [{"tool": tc["name"], "result": tc["result"]} for tc in state.get("tool_calls", []) if tc.get("success")]


async def stream_answer(state: ChatState, write=None):
    """流式产出回答片段。

    传了 `write` 就逐片写进 LangGraph 的 custom 流（SSE 直接转发）；不传则退化为
    普通异步生成器，由调用方自己消费。
    """
    emit(state, "generating")
    buf = []
    async for piece in llm.chat_stream(build_messages(state)):
        buf.append(piece)
        if write is not None:
            write({"event": "token", "text": piece})
        yield piece
    state["answer"] = "".join(buf).strip()


async def answer_node(state: ChatState, config=None) -> dict:
    """生成回答。

    调度层若在 configurable 里置 `stream_tokens=True`（SSE 路径），这里边生成边把
    token 写进 custom 流；一次性调用则走非流式 chat()。
    """
    emit(state, "generating")
    stream = bool(((config or {}).get("configurable") or {}).get("stream_tokens"))
    route = state.get("route")
    if settings.llm_mode.lower() == "mock":
        if route == "tools" and state.get("answer"):
            pass  # 工具节点已用模板组织好回答
        else:
            ctx = state.get("context") or ""
            state["answer"] = ctx[:400] if ctx else (
                "我这边暂时没查到能确定回答您的资料。您补充一下商品名或订单号，我再找一次；"
                "也可以输入「转人工」，让客服帮您确认。")
    elif route == "tools" and state.get("answer"):
        pass  # 在线模式下工具循环已由模型生成最终回答
    elif stream:
        # 逐片写给前端；这里必须把生成器消费完，否则状态里拿不到完整回答
        async for _ in stream_answer(state, get_writer()):
            pass
    else:
        ai = await llm.chat(build_messages(state))
        state["answer"] = (ai.content or "").strip()
    add_trace(state, "answer", length=len(state["answer"]))
    # 是否解决由上游节点判定（工具全部失败 / 检索无结果 都算未解决），这里不再一律置 True，
    # 否则 unresolved_rounds 会被每轮清零，"连续 N 轮未解决转人工"永远触发不了。
    resolved = bool(state.get("resolved"))
    return {"answer": state["answer"], "resolved": resolved}
