"""POST /chat：发送消息（支持 SSE 流式）。

事件循环只负责协议转发：整轮对话（SQLAlchemy / Chroma / 工具调用）都在工作线程里执行，
见 app/core/blocking.py。因此这里**不再**注入请求级 Session——Session 由工作线程自己开、
自己关，避免同一个 Session 跨线程使用。
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.channels.base import get_channel
from app.api.deps import check_session_access, claim_token
from app.core.auth import AuthState, get_auth_state
from app.core.blocking import (
    acquire_chat_slot,
    chat_slots_full,
    iterate_off_loop,
    release_chat_slot,
    run_off_loop,
)
from app.core.config import settings
from app.core.exceptions import AuthError, BizError
from app.core.logger import get_logger, get_trace_id
from app.core.ratelimit import conversation_limiter, enforce
from app.dispatcher import dispatcher
from app.dispatcher.schemas import ChatRequest

router = APIRouter(tags=["聊天"])
log = get_logger("api")

# 每个 IP 每分钟的对话次数（LLM 调用是主要成本来源）。
# 与 /channel/* 共用同一个实例与同一个 scope，三个入口不再各自放大额度。
_chat_limiter = conversation_limiter()


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"


async def _with_heartbeat(events: AsyncIterator[str], interval: float) -> AsyncIterator[str]:
    """事件空闲超过 `interval` 秒就补一行 SSE 注释。

    真实模型在「检索 → 工具 → 生成」之间可能十几秒不出 token，中间的反向代理
    （nginx 默认 60s）、浏览器或移动网络会判定连接已死并断开，用户就看到回答
    卡住不动。注释行以 `:` 开头，SSE 规范要求客户端忽略，不污染事件流。
    """
    if interval <= 0:
        async for chunk in events:
            yield chunk
        return

    it = events.__aiter__()
    pending: asyncio.Future | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(it.__anext__())
            try:
                # shield：超时只放弃"等待"，不取消正在跑的取数（否则迭代器会被打断）
                chunk = await asyncio.wait_for(asyncio.shield(pending), timeout=interval)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
                continue
            except StopAsyncIteration:
                return
            pending = None
            yield chunk
    finally:
        if pending is not None and not pending.done():
            pending.cancel()


@router.post("/chat", summary="发送消息（stream=true 返回 SSE 事件流）")
async def chat(req: ChatRequest, request: Request, auth: AuthState = Depends(get_auth_state),
               claim: str | None = Depends(claim_token)):
    enforce(_chat_limiter, request, "chat")
    # 带了令牌却校验不过 = 登录已过期 / 已被登出。这里**不能**降级成匿名：
    # 匿名之后他查不到自己的订单，续聊自己的会话还会被 get_or_create_session 判成
    # 「无权访问该会话」回 403——用户看到的就是"系统坏了"，而真正该做的是重新登录。
    # 明确回 401，前端据此弹登录框，登录后把这句原样重发。
    # 从没登录过的游客没有令牌（has_token=False），照旧匿名可用。
    if auth.invalid:
        raise AuthError("登录已过期，请重新登录")
    user = auth.user
    channel = get_channel(req.channel)
    payload = {"content": req.content, "msg_type": req.msg_type, "audio_base64": req.audio_base64}
    # 越权与失效会话在进流水线之前就挡住：流式响应的状态码在首个事件前已定死，
    # 放到流水线里抛，前端只会拿到「200 + error 事件」，403 分支永远走不到。
    # 它自己开一次性 Session，不跨线程持有连接，所以用 to_thread 就够。
    # **先鉴权再归一化**：语音消息的 ASR 转写是花钱的操作（同步且耗时），
    # 拿着失效 sid 的请求不该先烧完一次转写才被 403 挡掉。
    await asyncio.to_thread(check_session_access, req.session_id,
                            user.id if user else None, claim)
    # 归一化里可能包含 ASR，放进线程池，别让一次语音转写卡住整个服务
    msg = await asyncio.to_thread(channel.normalize, payload, user.id if user else None,
                                  req.channel_user_id or f"u{user.id if user else 'guest'}")
    # 只发一张图、不打字是正常用法（破损/错发的照片就是证据）：有图就不拦。
    if not msg.content.strip() and not req.image_url:
        raise BizError("EMPTY_MESSAGE", "消息内容不能为空")

    if not req.stream:
        await acquire_chat_slot()
        try:
            r = await run_off_loop(lambda: dispatcher.run_with_new_session(
                msg, session_id=req.session_id, confirm_token=req.confirm_token,
                claim_token=claim, image_url=req.image_url))
        finally:
            release_chat_slot()
        return {"session_id": r.session_id, "message_id": r.message_id,
                "assistant_message_id": r.assistant_message_id, "answer": r.answer,
                "intent": r.intent, "confidence": r.confidence, "route": r.route,
                "sources": r.sources, "tool_calls": r.tool_calls, "ticket_id": r.ticket_id,
                "trace_id": r.trace_id or None, "fault": r.fault, "trace": r.trace,
                "claim_token": r.claim_token}

    # 线程池已排满：这时候若先回 200 再在流里报错，前端只会一直转圈（它能拿到
    # 的状态码已经定死）。在写响应头之前回真正的 503，前端才有"稍后重试"的入口。
    if chat_slots_full():
        raise BizError("CHAT_BUSY", "当前咨询人数较多，请稍后再试", 503)

    async def _events() -> AsyncIterator[str]:
        acquired = False
        try:
            # 排队也在这里做：SSE 已开始，只能以 error 事件告知，但绝不能无声地挂着
            await acquire_chat_slot()
            acquired = True
            async for ev in iterate_off_loop(lambda: dispatcher.stream_with_new_session(
                    msg, session_id=req.session_id, confirm_token=req.confirm_token,
                    claim_token=claim, image_url=req.image_url)):
                yield _sse(ev)
        except BizError as e:
            ev = {"event": "error", "code": e.code, "message": e.message}
            # 4xx 是「你能自己处理」的错误（内容为空、限流），文案已足够；
            # 5xx（LLM 网关、工具内部错误）属于故障，补 trace_id 让用户能报障。
            if e.status_code >= 500:
                ev["trace_id"] = get_trace_id()
            yield _sse(ev)
        except Exception:  # noqa: BLE001
            # 不把异常原文回传给客户端（可能含模型/DB/路径信息），只给 trace_id 供排障
            log.exception("聊天流式处理异常")
            yield _sse({"event": "error", "code": "INTERNAL_ERROR",
                        "message": "服务异常，请稍后重试", "trace_id": get_trace_id()})
        finally:
            if acquired:
                release_chat_slot()

    return StreamingResponse(_with_heartbeat(_events(), settings.sse_heartbeat_seconds),
                             media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
