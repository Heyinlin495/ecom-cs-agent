"""匿名会话的访问凭证。

为什么不直接用 sid
------------------
`sid` 是 `uuid4().hex`，122 bit 熵，猜不到 —— 但它一旦离开浏览器就**永久有效、
无法吊销**：用户截图、客服把会话链接转给同事、`?sid=` 落进访问日志、浏览器历史，
拿到的人就能读完整段对话（含收货地址、电话、订单号），登录后还能把会话认领走。

所以匿名会话另发一把钥匙：

- `issue()` 生成 `secrets.token_urlsafe(32)`，**只回给客户端**；
- 库里只存 `sha256(token)`，拖库也反推不出来；
- 校验用 `hmac.compare_digest`，不泄漏比对耗时；
- 认领成功 / 轮换时换发新 token，旧钥匙立即作废。

为什么放 header 而不是 httpOnly Cookie
------------------------------------
会话是在流式响应**开始之后**才创建的（SSE 的响应头在第一个 token 之前就发出去了），
`StreamingResponse` 没法在创建会话后再补 `Set-Cookie`。而把 claim 塞进浏览器
localStorage、用 `X-Claim` 头携带，与现有 `qs_sid` 的存放方式一致，也不用改 CORS。
代价是 XSS 理论上能读到它 —— 但 XSS 本来就能读页面上所有消息，威胁面没有变宽；
本方案防的是"别的用户/旁观者拿到 sid"，那部分完全覆盖。
"""
from __future__ import annotations

import hashlib
import hmac
import secrets

# 请求头名：前后端约定，客户页所有会话请求都带上
HEADER = "X-Claim"
# localStorage 键前缀：一个浏览器可能先后用过多个匿名会话，按 sid 分开存
STORAGE_PREFIX = "qs_claim:"

# token 长度上限：header 里塞超长串直接拒绝，别让它进 hash 计算
MAX_LEN = 128


def issue() -> str:
    """生成一枚新凭证（明文只出现这一次，之后只留 hash）。"""
    return secrets.token_urlsafe(32)


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify(token: str | None, stored: str | None) -> bool:
    """常量时间比对。任一为空一律 False —— 存量会话（claim_hash 为空）fail-closed。

    fail-closed 是有意的：老会话放行等于把漏洞留着。代价是升级后本地存量的匿名会话
    打不开，前端会提示「会话已失效」并自动开新的，不会卡住用户。
    """
    if not token or not stored or len(token) > MAX_LEN:
        return False
    return hmac.compare_digest(digest(token), stored)
