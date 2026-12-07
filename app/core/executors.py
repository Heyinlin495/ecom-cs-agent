"""异步端点里 `to_thread` / `run_in_executor` 用的线程池。

为什么必须显式配置
------------------
`asyncio.to_thread` 用的是事件循环的**默认 executor**，大小是 `min(32, cpu+4)`。
2 核容器上只有 6 个线程，而这 6 个线程要同时服务：

- `/chat`、`/channel/*` 的会话预校验（每条消息都要跑一次，是对话入口的必经之路）；
- `/asr` 的语音转写（单次最长 `ASR_TIMEOUT=30s`）；
- `/knowledge/upload` 的解析 + 切分 + 向量化（一篇文档十几秒）；
- `/upload/image` 的 Pillow 解码与写盘。

只要 3 个并发语音加 1 次文档入库，默认池就被占满，之后所有对话请求都卡在
`check_session_access` 上 —— CPU 是闲的，用户却看到"发出去一直转圈"。

所以这里把池拆成两类：
- `aux_pool`：替换默认 executor，接短任务（DB 预校验、Pillow、写盘）；
- `heavy_pool`：只给语音转写与知识库入库，避免长任务挤占短任务。

约定
----
- 两个池都是进程级单例，**不在 lifespan 退出时 shutdown**：测试会反复进出 lifespan，
  关一次后面的用例就全部抛 "cannot schedule new futures after shutdown"。
  线程随进程退出回收（ThreadPoolExecutor 在解释器退出时会自己 join）。
- 传给 `run_heavy` 的函数必须是纯同步、无 Session 跨线程的（同 blocking.py 的约定）。
"""
from __future__ import annotations

import asyncio
import functools
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, TypeVar

from app.core.config import settings

T = TypeVar("T")

# 短任务池：上限比 CPU 宽松得多，因为都是 IO 等待（拿连接、读文件、调 Pillow）
aux_pool = ThreadPoolExecutor(
    max_workers=max(4, settings.aux_workers), thread_name_prefix="aux"
)

# 长任务池：故意开小。ASR / 入库都是"花钱或吃 CPU"的操作，
# 放开并发只会把上游模型额度或内存打满，排队反而是正确的背压。
heavy_pool = ThreadPoolExecutor(
    max_workers=max(1, settings.heavy_workers), thread_name_prefix="heavy"
)


def install_default_executor(loop: asyncio.AbstractEventLoop | None = None) -> None:
    """把事件循环的默认 executor 换成 aux_pool（在 lifespan 启动时调用一次）。"""
    target = loop or asyncio.get_running_loop()
    target.set_default_executor(aux_pool)


async def run_heavy(fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """在 heavy_pool 里执行同步函数，不走默认 executor。"""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        heavy_pool, functools.partial(fn, *args, **kwargs)
    )
