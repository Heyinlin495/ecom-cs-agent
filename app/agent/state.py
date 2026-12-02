"""Agent 状态：整条链路共享的数据对象。每个节点读/写其中的字段。"""
from __future__ import annotations

from typing import Any, TypedDict


class ChatState(TypedDict, total=False):
    # 输入
    session_id: str
    user_id: int | None
    channel: str
    message_id: int                 # 本轮用户消息 id
    input: str                      # 原始输入（不入 LLM）
    masked_input: str               # 脱敏后输入（送 LLM / 日志）
    history: list[dict]             # [{"role","content"}]
    # 意图
    intent: str
    confidence: float
    entities: dict[str, Any]
    emotion: str
    intent_method: str              # llm | rule | llm+rule（模型判「其他」且低置信时采用规则结果）
    # 路由
    route: str                      # flow | rag | tools | fallback | smalltalk | clarify
    need_human: bool
    human_reason: str
    clarify_kind: str               # no_result | misunderstood（澄清话术类型）
    risk_level: str                 # normal | high
    # 检索
    rewritten_query: str            # 意图识别时顺带改写的独立问题（RAG 复用）
    retrieved: list[dict]
    context: str                    # 拼接后的参考上下文
    # 工具
    tool_calls: list[dict]          # [{name, arguments, result, success}]
    tool_messages: list[dict]       # 给 LLM 的 tool 消息
    tool_loops: int
    # 输出
    answer: str
    sources: list[dict]
    ticket_id: int | None
    unresolved_rounds: int          # 累计未解决轮次（会话级）
    resolved: bool                  # 本轮是否解决
    confirm_token: str | None       # 写操作二次确认票据（服务端签发、绑定工具与参数）
    # 追溯
    trace: list[dict]               # 每一步决策记录
    stream_events: list[dict]       # 需要推送给前端的 SSE 事件（由节点 append）
    # 本轮是「被迫给兜底文案」时置 True（图抛异常 / 工具调用失败）。落库到 message.fault，
    # 前端据此默认把追踪号亮出来。正常兜底（没检索到、没听懂）不算故障，别置。
    fault: bool


def add_trace(state: ChatState, step: str, **data: Any) -> None:
    """记录一步决策。data 中的内容会在落库与前端回放时可见。"""
    state.setdefault("trace", []).append({"step": step, **data})


def get_writer():
    """当前图运行的流式写入器；不在图里跑时返回 None（图外调用 get_stream_writer 会抛）。"""
    try:
        from langgraph.config import get_stream_writer

        return get_stream_writer()
    except Exception:  # noqa: BLE001 图外 / 非流式执行：没有上下文，静默降级
        return None


def emit(state: ChatState, event: str, **data: Any) -> None:
    """推一个 SSE 事件。

    流式路径下由节点直接写进 LangGraph 的 custom 流，调度层边跑边转发给前端；
    非流式（一次性 ainvoke）没有消费方，写入器是 no-op，只留在 state 里备查。
    """
    ev = {"event": event, **data}
    w = get_writer()
    if w is not None:
        w(ev)
        return
    state.setdefault("stream_events", []).append(ev)
