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
    """进程内日配额：全局上限 + 按来源分桶。

    只有全局上限时，一个换 IP 的脚本就能把当天的额度吃干：500 张图 / 2000 次转写
    用完后，**所有正常客户**当天都被 503 挡住。所以再加一层按 key（IP）的分桶，
    单个来源最多吃掉全局额度的 1/5，剩下的留给别人。

    分桶不能替代全局上限：分布式换 IP 仍然要靠 limit 兜底（或网关/Redis）。
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self._lock = threading.Lock()
        self._day: str | None = None
        self._used = 0
        self._by_key: dict[str, int] = {}

    def take(self, limit: int, key: str = "", per_key: int | None = None) -> bool:
        """领一次额度。`limit <= 0` 表示关闭配额（永远放行）。

        `key` 为空表示不分桶（脚本/测试的用法）；`per_key` 不给时按 limit 的 1/5 算。
        """
        if limit <= 0:
            return True
        today = clock.today_app().isoformat()
        with self._lock:
            if self._day != today:
                self._day, self._used, self._by_key = today, 0, {}
            if self._used >= limit:
                return False
            if key:
                cap = per_key if per_key is not None else max(5, limit // 5)
                if self._by_key.get(key, 0) >= cap:
                    return False
                self._by_key[key] = self._by_key.get(key, 0) + 1
            self._used += 1
            return True

    def used(self) -> int:
        with self._lock:
            return self._used

    def reset(self) -> None:
        """测试用：把计数清零。"""
        with self._lock:
            self._day, self._used, self._by_key = None, 0, {}
