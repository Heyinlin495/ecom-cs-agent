"""进程内限流（滑动窗口）。

用途：给 /chat、/auth/login 这类既耗钱（LLM）又易被爆破的接口兜底。
单机部署够用；多实例部署时把 _hits 换成 Redis 的 INCR + EXPIRE 即可，接口保持不变。
"""
from __future__ import annotations

import threading
import time
from collections import deque

from fastapi import Request

from app.core.config import settings
from app.core.exceptions import BizError


class RateLimiter:
    def __init__(self, limit: int, window_seconds: float = 60.0) -> None:
        self.limit = int(limit)
        self.window = float(window_seconds)
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._last_cleanup = time.monotonic()

    def allow(self, key: str) -> bool:
        """limit<=0 表示关闭限流。"""
        if self.limit <= 0:
            return True
        now = time.monotonic()
        cutoff = now - self.window
        with self._lock:
            q = self._hits.get(key)
            if q is None:
                q = self._hits[key] = deque()
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            if now - self._last_cleanup > self.window:
                self._cleanup(cutoff, now)
            return True

    def _cleanup(self, cutoff: float, now: float) -> None:
        """清掉窗口内无请求的 key，避免字典随 IP 数无限增长。"""
        for k in [k for k, dq in self._hits.items() if not dq or dq[-1] < cutoff]:
            self._hits.pop(k, None)
        self._last_cleanup = now

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


def _trusted_proxies() -> set[str]:
    """不做缓存：配置在进程内基本不变，但缓存会让「改 TRUSTED_PROXIES 后立即生效」
    这条行为变味（测试与运维都依赖它），而每次 split 的成本可以忽略。"""
    return {p.strip() for p in settings.trusted_proxies.split(",") if p.strip()}


def is_trusted_proxy(host: str) -> bool:
    """`host` 是不是配置里的可信反向代理。

    单独抽出来是因为 `X-Forwarded-For` 的采信判断不止限流一处（/metrics 的「只允许本机」
    也要用），两处各写一遍就会出现 `"*"` 在一处生效、另一处不生效的分叉。
    """
    trusted = _trusted_proxies()
    return "*" in trusted or host in trusted


def client_key(request: Request) -> str:
    """按来源 IP 限流。

    X-Forwarded-For 只在**请求确实来自可信代理**时才采信：这个头是客户端可以随便写的，
    无条件信任等于让攻击者每次换一个"IP"，限流直接失效（LLM 额度被刷爆）。
    部署在 nginx 后面时把代理地址填进 TRUSTED_PROXIES；直连部署留空即可。
    """
    host = request.client.host if request.client else "unknown"
    if is_trusted_proxy(host):
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip() or host
    return host


def enforce(limiter: RateLimiter, request: Request, scope: str) -> None:
    if not limiter.allow(f"{scope}:{client_key(request)}"):
        raise BizError("RATE_LIMITED", "操作过于频繁，请稍后再试", 429)


# 对话类入口（/chat、/channel/webhook、/channel/voice）共用同一个计数器。
# 它们跑的是同一条流水线、烧的是同一份模型额度，各建一个 limiter 再各用一个 scope，
# 等于把「每 IP 每分钟 N 次」悄悄放大成 3N —— 明面上限流失效了，账单上看得出来。
_conversation_limiter: RateLimiter | None = None
_conv_lock = threading.Lock()


def conversation_limiter() -> RateLimiter:
    """进程级共享的对话限流器（懒创建，避免模块导入顺序影响配置读取）。"""
    global _conversation_limiter
    if _conversation_limiter is None:
        with _conv_lock:
            if _conversation_limiter is None:
                _conversation_limiter = RateLimiter(settings.chat_rate_per_min, 60)
    return _conversation_limiter
