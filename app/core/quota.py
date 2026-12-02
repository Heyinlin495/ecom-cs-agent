"""进程内日配额：给「每次都要花钱 / 占磁盘」的公开接口兜底。

为什么不用 Redis：单机部署，配额只是个防刷底线（ASR 每次都是真花钱的推理、
图片上传会占满磁盘）。多实例部署时各算各的，真要全局配额得放到网关或 Redis，
届时把 `take()` 换成 `INCR + EXPIRE` 即可，调用方不用改。

跨天按 `APP_TZ` 的日期重置 —— 不能用 UTC，否则国内晚 8 点后就变成"新的一天"。
"""
from __future__ import annotations

import threading

from app.core import clock


class DailyQuota:
    def __init__(self, name: str) -> None:
        self.name = name
        self._lock = threading.Lock()
        self._day: str | None = None
        self._used = 0

    def take(self, limit: int) -> bool:
        """领一次额度。`limit <= 0` 表示关闭配额（永远放行）。"""
        if limit <= 0:
            return True
        today = clock.today_app().isoformat()
        with self._lock:
            if self._day != today:
                self._day, self._used = today, 0
            if self._used >= limit:
                return False
            self._used += 1
            return True

    def used(self) -> int:
        with self._lock:
            return self._used

    def reset(self) -> None:
        """测试用：把计数清零。"""
        with self._lock:
            self._day, self._used = None, 0
