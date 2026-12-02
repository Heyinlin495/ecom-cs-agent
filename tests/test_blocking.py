"""阻塞隔离层（app/core/blocking.py）的回归测试。

核心断言：
1. 同步阻塞代码不会占住事件循环（并发请求不再互相排队）；
2. 同一条对话流水线始终在同一个线程里跑（SQLAlchemy Session 不能跨线程）；
3. 事件按序回流、异常能带回消费方、客户端提前断开时工作线程能退出（不泄漏线程）；
4. trace_id 等 contextvars 能带进工作线程（否则日志断链）。
"""
from __future__ import annotations

import asyncio
import threading
import time

import pytest

from app.core.blocking import iterate_off_loop, run_off_loop
from app.core.exceptions import BizError


def _run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- run_off_loop
def test_run_off_loop_executes_in_worker_thread():
    info: dict = {}

    async def factory():
        info["thread"] = threading.current_thread()
        info["is_main"] = threading.current_thread() is threading.main_thread()
        return "ok"

    assert _run(run_off_loop(factory)) == "ok"
    assert info["thread"].name.startswith("chat")
    assert info["is_main"] is False


def test_blocking_work_does_not_stall_event_loop():
    """工作线程里 sleep 0.3s 期间，事件循环必须还能跑其他协程。"""
    ticks = 0

    async def _blocking():
        time.sleep(0.3)
        return "done"

    async def _main():
        nonlocal ticks

        async def ticker():
            nonlocal ticks
            for _ in range(10):
                await asyncio.sleep(0.02)
                ticks += 1

        t = asyncio.ensure_future(ticker())
        result = await run_off_loop(_blocking)
        await t
        return result

    assert _run(_main()) == "done"
    assert ticks == 10, "事件循环被阻塞了：ticker 没能按时跑满"


def test_run_off_loop_calls_overlap():
    """两个请求应该并行，而不是串行排队（串行需要 0.6s）。"""
    async def _blocking():
        time.sleep(0.3)
        return 1

    async def _main():
        start = time.perf_counter()
        await asyncio.gather(run_off_loop(_blocking), run_off_loop(_blocking))
        return time.perf_counter() - start

    assert _run(_main()) < 0.55


def test_trace_context_is_carried_into_worker():
    from app.core.logger import get_trace_id, set_trace_id

    set_trace_id("trace-test-1")

    async def factory():
        return get_trace_id()

    assert _run(run_off_loop(factory)) == "trace-test-1"


# ---------------------------------------------------------------- iterate_off_loop
def test_stream_events_keep_order_and_single_thread():
    threads: set[int] = set()

    def _make():
        async def gen():
            for i in range(20):
                threads.add(threading.get_ident())
                yield {"event": "token", "i": i}

        return gen()

    async def _main():
        return [ev["i"] async for ev in iterate_off_loop(_make, buffer=4)]

    assert _run(_main()) == list(range(20))
    assert len(threads) == 1, "同一条流水线不应跨多个线程（Session 非线程安全）"
    assert threading.get_ident() not in threads


def test_stream_error_is_propagated():
    def _make():
        async def gen():
            yield {"event": "token", "text": "a"}
            raise BizError("BOOM", "炸了")

        return gen()

    async def _main():
        got = []
        with pytest.raises(BizError) as ei:
            async for ev in iterate_off_loop(_make):
                got.append(ev)
        return got, ei.value.code

    got, code = _run(_main())
    assert got == [{"event": "token", "text": "a"}]
    assert code == "BOOM"


def test_consumer_disconnect_stops_producer():
    """客户端断开后，工作线程不能继续跑完整个生成器（否则白烧模型额度）。"""
    produced = 0

    def _make():
        async def gen():
            nonlocal produced
            for i in range(200):
                produced += 1
                yield {"i": i}
                await asyncio.sleep(0.005)

        return gen()

    async def _main():
        async for ev in iterate_off_loop(_make, buffer=2):
            if ev["i"] == 2:
                break
        await asyncio.sleep(0.1)
        n = produced
        await asyncio.sleep(0.2)
        return n, produced

    n, later = _run(_main())
    assert n < 50, f"消费方退出后生产端仍在跑（已产出 {n}）"
    assert later == n, "生产端没有停止"


def test_worker_loop_is_reused_and_left_open():
    """同一工作线程连续服务多轮对话时，必须复用同一条事件循环且保持打开。

    回归点（真实事故）：这里原来是 `asyncio.run(...)`，每轮新建 loop 再关掉。
    而 httpx / ChatOpenAI 的异步连接池是首次请求时惰性创建、绑定到当时 loop 的——
    loop 一关，同一线程的第二轮起所有模型调用都抛 "Event loop is closed"，
    意图识别整条退化成规则分类器、回答退化成模板。日志只有一行 warning，
    表现上只是「答得变笨了」，线上极难定位。
    """
    from app.core.blocking import _loop

    seen = []

    def _work():
        first = _loop()
        loop = first
        for _ in range(3):                     # 模拟三轮对话
            loop.run_until_complete(asyncio.sleep(0))
        seen.append(first)
        seen.append(_loop())
        seen.append(loop.is_closed())

    t = threading.Thread(target=_work)
    t.start()
    t.join()

    assert seen[0] is seen[1], "同一线程换了事件循环，连接池会失效"
    assert seen[2] is False, "工作线程的 loop 被关掉了"


