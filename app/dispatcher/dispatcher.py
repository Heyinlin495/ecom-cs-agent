"""
【第 2 层 消息调度层】
接收统一消息 -> 会话 -> 调用 Agent 图 -> 收集结果与 SSE 事件 -> 落库。
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from math import ceil

from sqlalchemy.orm import Session

from app.agent.graph import graph
from app.agent.state import ChatState
from app.core import metrics
from app.core.logger import get_logger, get_trace_id, set_trace_id
from app.core.text import strip_markdown
from app.dispatcher.session_manager import (
    get_or_create_session,
    load_history,
    log_intent,
    save_assistant_message,
    save_user_message,
    update_unresolved,
)
from app.channels.base import UnifiedMessage
from app.db.base import SessionLocal

log = get_logger("dispatcher")

# 定稿文案（问答流、离线模板、工具兜底、闲聊/兜底话术）没有逐片 token：模型第一次就给出成品，
# 直接整段下发会「唰」地一下全出来，跟知识库那条真流式的观感差很远。
# 这里按长度切片补间，让所有路径看起来都在「打字」；总时长封顶，不能为了动效拖慢落库。
TYPEWRITER_TOTAL = 0.9      # 一段定稿文案整体播完的目标时长（秒）
TYPEWRITER_MAX_PIECES = 48  # 片数上限：再细就是在烧 SSE 帧，观感没有提升


async def _typewriter(text: str) -> AsyncIterator[str]:
    """把定稿文案切成小片逐个吐出。

    切点按字数均分、不认标点：前端流式过程中是纯文本累加，最后才统一走 Markdown 渲染，
    切在词中间不会让半截语法露出来。太短的文案（≤12 字）整段发，省掉无意义的抖动。
    """
    n = len(text)
    if n <= 12:
        yield text
        return
    size = max(2, ceil(n / TYPEWRITER_MAX_PIECES))
    delay = TYPEWRITER_TOTAL / ceil(n / size)
    for i in range(0, n, size):
        yield text[i:i + size]
        if i + size < n:
            await asyncio.sleep(delay)


class ChatResult:
    def __init__(self) -> None:
        self.session_id: str = ""
        self.message_id: int = 0            # 用户这条消息的 id
        self.assistant_message_id: int = 0  # 本次回答的 id（评价反馈按它对位）
        self.answer: str = ""
        self.intent: str = ""
        self.confidence: float = 0.0
        self.route: str = ""
        self.sources: list[dict] = []
        self.tool_calls: list[dict] = []
        self.ticket_id: int | None = None
        self.trace: list[dict] = []
        self.events: list[dict] = []
        # 生成这条回答的追踪号（每条 AI 回答都有）；fault 表示是不是故障兜底
        self.trace_id: str = ""
        self.fault: bool = False
        # 匿名会话刚创建时下发的一次性访问凭证（见 app/core/claim.py）。
        # 已有会话为 None —— 钥匙在客户端手里，不重复下发。
        self.claim_token: str | None = None


def prepare(db: Session, msg: UnifiedMessage, session_id: str | None,
            confirm_token: str | None = None,
            claim_token: str | None = None,
            image_url: str | None = None) -> tuple[ChatState, int, str | None]:
    """准备 Agent 输入状态。返回 (state, user_message_id, 新建会话的 claim token)。"""
    if not get_trace_id() or get_trace_id() == "-":
        set_trace_id(uuid.uuid4().hex[:12])
    session, new_claim = get_or_create_session(
        db, channel=msg.channel, channel_user_id=msg.channel_user_id,
        user_id=msg.user_id, session_id=session_id, claim_token=claim_token)
    history = load_history(db, session.id)
    user_msg = save_user_message(db, session.id, msg.content, media_url=image_url)
    # 带图不打字时 input 留空：这一轮不进图（见 _is_image_only），流水线里的
    # 路由 / 模型都拿不到图（模型没有视觉能力，塞句占位让它猜只会编）。
    # 下一轮起 load_history 会把它写成「（客户发来一张图片）」，模型知道有过这张图。
    text = msg.content.strip()
    state: ChatState = {
        "session_id": session.id, "user_id": msg.user_id, "channel": msg.channel,
        "message_id": user_msg.id, "input": text, "history": history,
        "tool_calls": [], "trace": [], "stream_events": [], "sources": [],
        "unresolved_rounds": session.unresolved_rounds, "confirm_token": confirm_token,
    }
    return state, user_msg.id, new_claim


IMAGE_ONLY_REPLY = (
    "图片收到了，已经存进这次对话里。我这边暂时看不了图里的内容，"
    "麻烦再用一句话说明一下问题（比如「外包装破损」「收到的型号不对」），"
    "我好帮您查订单、登记售后；也可以直接说「转人工」，客服能看到这张图。"
)


def _is_image_only(state: ChatState, image_url: str | None) -> bool:
    return bool(image_url) and not (state.get("input") or "").strip()


def _image_only_final(state: ChatState) -> dict:
    """只发图不打字：不进图，给一句确定的话。

    以前是给流水线塞一句「客户发来一张图片」占位再让模型接——路由判不出意图，
    掉进通用兜底，客户收到「我没完全抓住您的意思」。他明明发了张照片，这句话
    等于说系统没收到。图确实收到了，就照实说：收到了、我看不了、下一步怎么做。
    """
    final = dict(state)
    final["trace"] = list(state.get("trace") or []) + [{"step": "image_received"}]
    final.update({"answer": IMAGE_ONLY_REPLY, "intent": "图片", "route": "image_received",
                  "resolved": False, "intent_method": "rule", "confidence": 1.0})
    return final


async def run(db: Session, msg: UnifiedMessage, *, session_id: str | None = None,
              confirm_token: str | None = None,
              claim_token: str | None = None,
              image_url: str | None = None) -> ChatResult:
    """一次性运行（非流式）。调用方负责 db 的生命周期。"""
    t0 = time.perf_counter()
    state, mid, new_claim = prepare(db, msg, session_id, confirm_token, claim_token,
                                    image_url=image_url)
    if _is_image_only(state, image_url):
        final = _image_only_final(state)
    else:
        final = await graph.ainvoke(state, config={"recursion_limit": 20, "configurable": {"db": db}})
    r = _finalize(db, final, mid, t0=t0)
    r.claim_token = new_claim
    return r


async def run_with_new_session(msg: UnifiedMessage, *, session_id: str | None = None,
                               confirm_token: str | None = None,
                               claim_token: str | None = None,
                               image_url: str | None = None) -> ChatResult:
    """自行开一个 Session 跑一轮，配合 core.blocking.run_off_loop 使用。

    必须在工作线程里被调用：Session 由该线程创建、使用、关闭，全程不跨线程。
    """
    db = SessionLocal()
    try:
        return await run(db, msg, session_id=session_id, confirm_token=confirm_token,
                         claim_token=claim_token, image_url=image_url)
    finally:
        db.close()


async def stream_with_new_session(msg: UnifiedMessage, *, session_id: str | None = None,
                                  confirm_token: str | None = None,
                                  claim_token: str | None = None,
                                  image_url: str | None = None) -> AsyncIterator[dict]:
    """流式版本的 run_with_new_session；Session 同样只在本次生成器所在线程内使用。"""
    db = SessionLocal()
    try:
        async for ev in run_stream(db, msg, session_id=session_id,
                                   confirm_token=confirm_token, claim_token=claim_token,
                                   image_url=image_url):
            yield ev
    finally:
        db.close()


async def run_stream(db: Session, msg: UnifiedMessage, *, session_id: str | None = None,
                     confirm_token: str | None = None,
                     claim_token: str | None = None,
                     image_url: str | None = None) -> AsyncIterator[dict]:
    """流式运行：由 LangGraph 自己驱动拓扑，节点产出的事件实时转发给前端。

    以前这里手写了一遍 `_next()`（复制 graph.py 的边和条件），再加一层节点表
    `_node_fn()`。给图加节点时流式路径不会自动跟上，两条路径迟早漂移——现在就只剩
    graph 一处定义：图走 `stream_mode="custom"`，节点用 `emit()` 往流里写事件。
    """
    # 从收到消息到落库的总耗时：SSE 请求本身在 HTTP 层测不准（响应头一返回中间件就结束了），
    # 用户真正在意的"等了多久"只能在这里量。
    t0 = time.perf_counter()
    state, mid, new_claim = prepare(db, msg, session_id, confirm_token, claim_token,
                                    image_url=image_url)
    final_state: dict = dict(state)
    token_sent = False
    cfg = {"recursion_limit": 20, "configurable": {"db": db, "stream_tokens": True}}
    try:
        if _is_image_only(state, image_url):
            # 不进图：定稿文案 + 共用下面的收尾（落库 / trace_id / 未解决轮次 / done）
            final_state = _image_only_final(state)
            yield {"event": "route", "route": final_state["route"]}
        else:
            async for mode, payload in graph.astream(state, config=cfg, stream_mode=["custom", "values"]):
                if mode == "values":
                    # 每一步之后的完整状态快照，最后一个就是终态（含 trace / ticket_id 等）
                    final_state = payload
                    continue
                if not isinstance(payload, dict):
                    continue
                if payload.get("event") == "token":
                    token_sent = True
                yield payload
    except Exception:  # noqa: BLE001
        log.exception("Agent 运行异常")
        # 用户消息已经落库。这里补一条兜底回答再收尾，否则会话里会留下一条
        # "永远等不到回复"的用户消息，刷新后看起来像系统吞了消息。
        final_state = dict(final_state)
        final_state["answer"] = final_state.get("answer") or \
            "我这边刚刚卡了一下，没接住您的问题，麻烦再发一次；也可以输入「转人工」让客服接手。"
        final_state["resolved"] = False
        final_state["trace"] = state.get("trace") or final_state.get("trace") or []
        # 兜底文案要能把排查线索带出去：落库 + SSE 用同一个 trace_id，并标成故障
        final_state["fault"] = True
        try:
            _finalize(db, final_state, mid, t0=t0)
        except Exception:  # noqa: BLE001  DB 也挂了就只能放弃落库
            log.exception("异常兜底落库失败")
            db.rollback()
        # 不把异常原文回传客户端（可能含模型地址、SQL 片段、文件路径）
        yield {"event": "error", "code": "INTERNAL_ERROR", "message": "服务异常，请稍后重试",
               "trace_id": get_trace_id()}
        return

    final_state = dict(final_state)
    final_state["trace"] = state.get("trace") or final_state.get("trace") or []
    # 闲聊/兜底/问答流/工具模板等节点直接产出定稿文案，不经过模型流：没有逐片 token 就整段补一条，
    # 否则前端只能等 done 事件才显示回答。补的时候走打字机切片，别让这几条路径看起来像「没做流式」。
    if not token_sent and final_state.get("answer"):
        async for piece in _typewriter(str(final_state["answer"])):
            yield {"event": "token", "text": piece}

    final = _finalize(db, final_state, mid, t0=t0)
    yield {"event": "done", "session_id": final.session_id, "message_id": final.message_id,
           "assistant_message_id": final.assistant_message_id,
           "intent": final.intent, "confidence": final.confidence, "route": final.route,
           "sources": final.sources, "tool_calls": final.tool_calls, "ticket_id": final.ticket_id,
           # 追踪号每轮都有（点👎报障用）；fault 告诉前端要不要默认亮出来
           "trace_id": final.trace_id or None, "fault": final.fault,
           # 新建匿名会话时的钥匙：前端存本地，后续所有会话请求带 X-Claim
           "claim_token": new_claim}


def _finalize(db: Session, final: dict, user_message_id: int,
              t0: float | None = None) -> ChatResult:
    r = ChatResult()
    r.session_id = final["session_id"]
    r.message_id = user_message_id
    # 模型常无视「不要用 Markdown」，`**加粗**` 到了纯文本气泡里就是两个星号
    r.answer = strip_markdown(final.get("answer", "") or "我在，但这条没能组织好答复。您再说一次，或者补充点细节，我重新理解一下。")
    r.intent = final.get("intent", "")
    r.confidence = float(final.get("confidence", 0))
    r.route = final.get("route", "")
    r.sources = _light_sources(final.get("sources"))
    r.tool_calls = [{k: v for k, v in tc.items() if k != "result"} | {"result": _short(tc.get("result"))}
                    for tc in final.get("tool_calls", [])]
    r.ticket_id = final.get("ticket_id")
    r.trace = final.get("trace", [])
    # 每条 AI 回答都记 trace_id：用户点👎要报障时才有号可报（`-` 是图外调用的占位值）
    tid = str(get_trace_id() or "")
    r.trace_id = "" if tid == "-" else tid
    r.fault = bool(final.get("fault"))
    # 回答量与故障率按 route 分桶：故障率突然涨在某个 route 上，通常就是那条链路挂了
    metrics.inc("chat_answers_total", route=r.route or "unknown", fault=str(r.fault).lower())
    if t0 is not None:
        metrics.observe("chat_answer_duration_seconds", time.perf_counter() - t0,
                        route=r.route or "unknown")
    trace = {"trace_id": get_trace_id(), "steps": r.trace,
             "intent": r.intent, "route": r.route, "sources": [s.get("title") for s in r.sources]}
    # 回答 / 意图日志 / 未解决轮次只提交一次：三个 write 合成一个事务，
    # SQLite（WAL + synchronous=NORMAL）下每省一次 commit 就少一次 fsync 级别的开销。
    saved = save_assistant_message(db, r.session_id, content=r.answer, intent=r.intent,
                                   confidence=r.confidence, trace=trace, ticket_id=r.ticket_id,
                                   sources=r.sources, trace_id=r.trace_id, fault=r.fault,
                                   commit=False)
    r.assistant_message_id = saved.id
    # 落库一律用脱敏后的文本：intent_log 此前写的是原始输入，手机号/身份证/地址明文入库
    from app.core.masker import mask_text

    log_intent(db, session_id=r.session_id, message_id=user_message_id, user_id=final.get("user_id"),
               text=final.get("masked_input") or mask_text(final.get("input", "")), intent=r.intent,
               confidence=r.confidence, entities=final.get("entities") or {},
               method=final.get("intent_method", "rule"), commit=False)
    from app.db.models import Session as ChatSession

    s = db.get(ChatSession, r.session_id)
    if s:
        # 人工接管中的会话不累加未解决轮次
        resolved = bool(final.get("resolved")) or s.status == "human"
        update_unresolved(db, s, resolved, commit=False)
    db.commit()
    log.info("chat done session=%s intent=%s route=%s ticket=%s", r.session_id, r.intent, r.route, r.ticket_id)
    return r


def _light_sources(items: list | None) -> list[dict]:
    """下发与落库用的来源清单。

    检索结果里的 `text` 是知识库原文切片（每段几百字），前端只用来显示「第几条第几篇」，
    没必要把整段正文推给浏览器，也不该在消息表里再存一份。这里只留四项：编号、标题、
    集合中文名、集合 key。
    """
    out: list[dict] = []
    for i, s in enumerate(items or [], 1):
        if not isinstance(s, dict):
            continue
        title = str(s.get("title") or "").strip()
        if not title:
            continue
        out.append({
            "index": int(s.get("index") or i),
            "title": title,
            "source": str(s.get("source") or s.get("collection") or ""),
            "collection": str(s.get("collection") or ""),
        })
    return out


def _short(result, n: int = 600) -> dict:
    import json

    try:
        s = json.dumps(result, ensure_ascii=False, default=str)
        return json.loads(s) if len(s) <= n else {"truncated": True, "preview": s[:n]}
    except Exception:  # noqa: BLE001
        return {"value": str(result)[:n]}
