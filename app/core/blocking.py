"""
阻塞隔离层：把同步的 DB / 向量库调用挪出 FastAPI 事件循环。

背景
----
本项目的 ORM（SQLAlchemy 同步 Session）和向量库（Chroma）都是同步 API。在 `async def`
端点里直接调用会占住事件循环：一次向量检索几十毫秒，期间所有并发连接一起排队。
表现就是"人一多大家就一起变慢"，而 CPU 其实是闲的。

做法
----
把**整条对话流水线**放进一个专属工作线程，async 部分在该线程的私有事件循环里跑：

    事件循环 ──run_in_executor──▶ 工作线程（私有事件循环 + 私有 Session）
        ▲                                    │
        └────────── asyncio.Queue ───────────┘   SSE 事件回流（有界队列 = 背压）

收益
----
1. 事件循环只做协议转发，永远不会被 DB / Chroma / 文件解析或 ASR 阻塞；
2. Session 在工作线程内创建、使用、关闭，全程单线程，满足 SQLAlchemy
   "Session 非线程安全"的约束（不再有把同一个 Session 丢进 to_thread 的写法）；
3. 队列有界：客户端读得慢时工作线程在 put 上等待，不会因为慢客户端把内存堆爆。

约定
----
- 这两个函数只能在事件循环里 `await`；
- 传给它们的工厂函数必须在工作线程内创建并关闭自己的 Session（不要传外部 Session 进来）；
- 线程池上限 `CHAT_WORKERS` 就是"同时进行的对话数"，超出的请求排队等待。
"""
from __future__ import annotations

import asyncio
import contextvars
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

from app.core.config import settings
from app.core.logger import get_logger

log = get_logger("blocking")

T = TypeVar("T")

# 一个线程服务一次对话（SSE 全程占用）。上限即并发对话数——主动背压，好过打爆
# DB 连接池与模型额度。
_chat_pool = ThreadPoolExecutor(max_workers=max(1, settings.chat_workers), thread_name_prefix="chat")

# 每个工作线程一条常驻事件循环（见 _loop()）。线程池上限就是 loop 数量上限。
_local = threading.local()

# ---------------------------------------------------------------- 并发闸
# ThreadPoolExecutor 的等待队列是**无界且无超时**的：32 个线程占满后，新请求会一直
# 挂在 run_in_executor 上，既不报错也不超时。表现是"还能发消息，但永远收不到回答"，
# 而且客户端断开也不会释放线程（SSE 一直在推 keepalive）。
# 所以入队前先过一道信号量：排队超过 chat_queue_timeout_seconds 就明确回 503，
# 让前端提示"稍后重试"，而不是无声地卡死。
_sem_lock = threading.Lock()
_sem: asyncio.Semaphore | None = None


def chat_semaphore() -> asyncio.Semaphore:
    """进程级对话并发闸（懒创建：必须在运行中的事件循环里首次调用）。

    上限与线程池一致 —— 它保护的是同一个资源（工作线程 + 每条对话独占的 DB 连接）。
    """
    global _sem
    if _sem is None:
        with _sem_lock:
            if _sem is None:
                _sem = asyncio.Semaphore(max(1, settings.chat_workers))
    return _sem


async def acquire_chat_slot(timeout: float | None = None) -> None:
    """占一个对话槽位。排队超时抛 503（BizError，4xx/5xx 语义交给调用方）。"""
    from app.core.exceptions import BizError

    wait = settings.chat_queue_timeout_seconds if timeout is None else timeout
    try:
        await asyncio.wait_for(chat_semaphore().acquire(), timeout=max(0.01, wait))
    except asyncio.TimeoutError:
        raise BizError("CHAT_BUSY", "当前咨询人数较多，请稍后再试", 503) from None


def release_chat_slot() -> None:
    chat_semaphore().release()


def chat_slots_full() -> bool:
    """线程池是否已经排满（用于在写响应头之前给出真正的 503）。"""
    sem = chat_semaphore()
    return sem.locked()


def _loop() -> asyncio.AbstractEventLoop:
    """取当前工作线程的常驻事件循环，没有就建一条。

    以前这里是 `asyncio.run(...)`：每条对话新建一个 loop、跑完关掉。看起来干净，
    实际踩了个隐蔽的坑——httpx / ChatOpenAI 的异步连接池是**首次请求时惰性创建、
    并绑定到当时的 loop** 上的。loop 一关，同一线程服务下一条对话时，所有真实模型
    调用都会抛 `Event loop is closed`：意图识别整条退化到规则分类器、回答退化成模板，
    日志里只有一行 warning，表现上只是"答得变笨了"，极难定位。
    （实测：同一进程里第一轮正常，之后每一轮都是 Event loop is closed。）

    换成常驻循环后，连接池和 loop 一起活着，线程被复用多少次都不会失效。
    不主动 close：线程池关掉时进程随即退出，操作系统回收即可；loop 数量上限
    就是 `CHAT_WORKERS`，不会无限增长。
    """
    loop = getattr(_local, "loop", None)
    if loop is None or loop.is_closed():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)     # 有些库靠 get_event_loop() 拿当前循环
        _local.loop = loop
    return loop


async def run_off_loop(factory: Callable[[], Awaitable[T]]) -> T:
    """在工作线程的私有事件循环里执行 `factory()` 返回的协程，返回其结果。"""
    ctx = contextvars.copy_context()   # 带上 trace_id 等上下文，日志才能串起来

    def _worker() -> T:
        return ctx.run(lambda: _loop().run_until_complete(factory()))

    return await asyncio.get_running_loop().run_in_executor(_chat_pool, _worker)


class _Failed:
    """工作线程里的异常，带回消费方再抛出（保留原 traceback 类型）。"""

    __slots__ = ("exc",)

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc


_END = object()


async def iterate_off_loop(make_aiter: Callable[[], AsyncIterator[dict]],
                          *, buffer: int = 32) -> AsyncIterator[dict]:
    """在工作线程里跑 `make_aiter()` 产出的事件流，逐条回流到当前事件循环。

    `buffer` 是有界队列长度：客户端读得慢时，工作线程会在 put 上等待（背压），
    不会把整轮对话的事件都堆在内存里。
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=max(1, buffer))
    ctx = contextvars.copy_context()
    stopped = threading.Event()

    def _push(item: Any) -> bool:
        """从工作线程投递到调用方的事件循环；队列满时阻塞（这就是背压）。
        返回 False 表示消费方已退出，工作线程应当立刻收尾。"""
        if stopped.is_set():
            return False
        try:
            asyncio.run_coroutine_threadsafe(queue.put(item), loop).result()
            return True
        except Exception:  # noqa: BLE001  事件循环已关闭 / 消费方已取消
            return False

    def _worker() -> None:
        async def _pump() -> None:
            async for item in make_aiter():
                if not _push(item):
                    return

        try:
            ctx.run(lambda: _loop().run_until_complete(_pump()))
        except BaseException as e:  # noqa: BLE001  交给消费方决定怎么处理
            _push(_Failed(e))
        finally:
            _push(_END)

    def _retrieve(f) -> None:
        # 避免 "exception was never retrieved" 噪音（_worker 内部已兜住异常，这里只是保险）
        try:
            if not f.cancelled():
                f.exception()
        except Exception:  # noqa: BLE001  事件循环已关闭
            pass

    fut = loop.run_in_executor(_chat_pool, _worker)
    fut.add_done_callback(_retrieve)
    try:
        while True:
            item = await queue.get()
            if item is _END:
                break
            if isinstance(item, _Failed):
                raise item.exc
            yield item
    finally:
        stopped.set()
        # 消费方提前退出（客户端断开）时，工作线程可能正卡在 queue.put 上：
        # 把队列排空，让它能完成这一次 put、看到 stopped 标记后自行退出。
        while True:
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                break


async def shutdown_chat_pool(timeout: float = 15.0) -> None:
    """服务退出时等在飞的对话收尾，避免热重启把用户的半句话截断。

    `shutdown(wait=True)` 会一直阻塞到线程结束（真实模型一轮可能几十秒），所以放到
    线程里等，并设上限：超时就放弃（进程马上退出，剩下的交给客户端重试）。
    """
    try:
        await asyncio.wait_for(asyncio.to_thread(_chat_pool.shutdown, True), timeout=timeout)
        log.info("对话线程池已关闭")
    except asyncio.TimeoutError:
        log.warning("对话线程池 %.0fs 内未清空，强制退出", timeout)
    except Exception as e:  # noqa: BLE001
        log.warning("关闭对话线程池异常: %s", e)
