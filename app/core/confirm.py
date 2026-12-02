"""写操作二次确认票据。

背景：原来 `/chat` 请求体里的 `confirm_write: true` 由客户端自己填，
相当于"用户确认"这件事由客户端自证 —— 任何人直接传 true 就能让模型代执行退款。

现在的流程：
1. 模型想调写工具但没票据 -> 工具返回 NEED_CONFIRM，并下发一张签名票据（绑定 session + 工具名 + 参数 + 过期时间）；
2. 前端拿到票据，展示给用户确认，用户点"确认"后把 ticket 原样回传；
3. 服务端校验签名与参数摘要一致才执行。票据换参数即失效，无法一票多用。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time

from app.core.config import settings


def _key() -> bytes:
    from app.core.auth import signing_key

    return signing_key()


def _digest(session_id: str, tool: str, args: dict | None) -> str:
    payload = json.dumps({"s": session_id, "t": tool, "a": args or {}},
                         ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def _sign(payload: str) -> str:
    return hmac.new(_key(), payload.encode(), hashlib.sha256).hexdigest()[:32]


def issue(session_id: str, tool: str, args: dict | None, ttl_seconds: int | None = None) -> str:
    ttl = settings.confirm_ttl_seconds if ttl_seconds is None else int(ttl_seconds)
    expiry = int(time.time()) + ttl
    payload = f"{expiry}.{_digest(session_id, tool, args)}"
    return f"{payload}.{_sign(payload)}"


def verify(token: str | None, session_id: str, tool: str, args: dict | None) -> bool:
    if not token:
        return False
    try:
        expiry_s, digest, sig = token.split(".", 2)
        if not hmac.compare_digest(sig, _sign(f"{expiry_s}.{digest}")):
            return False
        if int(expiry_s) < time.time():
            return False
        return hmac.compare_digest(digest, _digest(session_id, tool, args))
    except Exception:  # noqa: BLE001  任何格式错误都视为无效票据
        return False
