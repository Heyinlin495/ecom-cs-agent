"""FastAPI 依赖：当前用户（可选/必须）与会话访问预校验。"""
from __future__ import annotations

from fastapi import Header

from app.core.auth import get_current_user, get_optional_user  # noqa: F401
from app.core.claim import HEADER as CLAIM_HEADER
from app.db.base import get_db  # noqa: F401


def claim_token(x_claim: str | None = Header(default=None, alias=CLAIM_HEADER)) -> str | None:
    """匿名会话的访问凭证（`X-Claim` 头）。

    没有放进 httpOnly Cookie：会话在 SSE 响应头发出之后才创建，流式响应补不了
    `Set-Cookie`。前端存 localStorage，与本地的 sid 同生命周期。详见 app/core/claim.py。
    """
    return x_claim


def check_session_access(session_id: str | None, user_id: int | None,
                         token: str | None) -> None:
    """在进入对话流水线**之前**挡掉越权，让错误以真正的 HTTP 4xx 返回。

    为什么要在 API 层再判一次（dispatcher 里也有）：流式响应的状态码在第一个事件之前
    就定死了，会话校验如果只在流水线里抛，前端拿到的是 `200 + error 事件` ——
    它得先解析 SSE 才知道会话已失效，而 403 分支（开新会话、重试一次）就走不到了。

    用一次性 Session：`/chat` 的响应要活几十秒，不能为了一次 `db.get` 占着连接。
    """
    if not session_id:
        return
    from app.db.base import SessionLocal
    from app.db.models import Session as ChatSession
    from app.core.exceptions import NotFoundError
    from app.dispatcher.session_manager import authorize_session

    with SessionLocal() as db:
        s = db.get(ChatSession, session_id)
        if s is None or s.deleted_at:
            raise NotFoundError("会话不存在")
        authorize_session(s, user_id, token)
