"""多渠道接入接口：Web / 小程序 / 电话。

与 /chat 相同：真实工作都在工作线程里执行（见 app/core/blocking.py），
请求级 Session 不再跨线程传入。
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Request

from app.channels.base import get_channel
from app.api.deps import check_session_access, claim_token
from app.core.auth import get_optional_user_lenient
from app.core.blocking import acquire_chat_slot, release_chat_slot, run_off_loop
from app.core.ratelimit import conversation_limiter, enforce
from app.db.models import User
from app.dispatcher import dispatcher
from app.dispatcher.schemas import ChatRequest

router = APIRouter(prefix="/channel", tags=["渠道"])
# 与 /chat 共用同一个限流器与同一个 scope（"chat"）：同一份模型额度，不该因为
# 换了入口就多拿一份配额。
_channel_limiter = conversation_limiter()


@router.post("/webhook", summary="Web / 小程序 webhook（统一消息格式）")
async def webhook(req: ChatRequest, request: Request,
                  user: User | None = Depends(get_optional_user_lenient),
                  claim: str | None = Depends(claim_token)):
    enforce(_channel_limiter, request, "chat")
    await asyncio.to_thread(check_session_access, req.session_id,
                            user.id if user else None, claim)
    msg = await asyncio.to_thread(
        get_channel(req.channel).normalize,
        {"content": req.content, "msg_type": req.msg_type},
        user.id if user else None, req.channel_user_id)
    await acquire_chat_slot()
    try:
        r = await run_off_loop(lambda: dispatcher.run_with_new_session(
            msg, session_id=req.session_id, confirm_token=req.confirm_token,
            claim_token=claim))
    finally:
        release_chat_slot()
    return {"session_id": r.session_id, "answer": r.answer, "intent": r.intent,
            "ticket_id": r.ticket_id, "claim_token": r.claim_token}


@router.post("/voice", summary="电话渠道（ASR Mock）：上传音频 base64 或直接传转写文本")
async def voice(req: ChatRequest, request: Request,
                user: User | None = Depends(get_optional_user_lenient),
                claim: str | None = Depends(claim_token)):
    enforce(_channel_limiter, request, "chat")
    req.channel = "voice"
    # 写操作确认票据不能跨渠道复用：票据里绑定了 session + 工具 + 参数，channel 不参与签名，
    # 但语音渠道不提供写操作，这里直接丢弃，避免被当成"已确认"。
    await asyncio.to_thread(check_session_access, req.session_id,
                            user.id if user else None, claim)
    msg = await asyncio.to_thread(
        get_channel("voice").normalize,
        {"content": req.content, "audio_base64": req.audio_base64, "text": req.content},
        user.id if user else None, req.channel_user_id)
    await acquire_chat_slot()
    try:
        r = await run_off_loop(lambda: dispatcher.run_with_new_session(
            msg, session_id=req.session_id, claim_token=claim))
    finally:
        release_chat_slot()
    return {"session_id": r.session_id, "transcript": msg.content, "answer": r.answer,
            "intent": r.intent, "claim_token": r.claim_token}
