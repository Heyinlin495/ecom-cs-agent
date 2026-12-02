"""
日志：控制台 + 按天滚动的文件日志，并用 trace_id 串起一次请求的每一步。
每个请求在入口处调用 set_trace_id()，之后所有日志行自动带上该 id，
便于在日志文件中检索一次会话的完整决策链路。
"""
from __future__ import annotations

import logging
import sys
from contextvars import ContextVar
from logging.handlers import TimedRotatingFileHandler

from app.core.config import settings

trace_id_var: ContextVar[str] = ContextVar("trace_id", default="-")


def set_trace_id(trace_id: str) -> None:
    trace_id_var.set(trace_id)


def get_trace_id() -> str:
    return trace_id_var.get()


class _TraceFilter(logging.Filter):
    """把当前 trace_id 注入每条日志记录。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.trace_id = trace_id_var.get()
        return True


initialized = False


def init_logging(level: str = "INFO") -> None:
    """初始化根 logger（幂等）。同时输出到控制台和 data/logs/app-YYYYMMDD.log。"""
    global initialized
    if initialized:
        return
    settings.log_dir.mkdir(parents=True, exist_ok=True)

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | trace=%(trace_id)s | %(name)s | %(message)s"
    )
    trace_filter = _TraceFilter()

    root = logging.getLogger()
    root.setLevel(level.upper())

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    console.addFilter(trace_filter)
    root.addHandler(console)

    # 按天轮转 + 保留 14 天。原来用固定 FileHandler，写的是"app.log"这一个文件，
    # 长期运行会无限增长（巡检时已经 2.7MB，且只增不减），最后把磁盘写满。
    file_handler = TimedRotatingFileHandler(
        settings.log_dir / "app.log", when="midnight", backupCount=14, encoding="utf-8"
    )
    file_handler.suffix = "%Y%m%d"
    file_handler.setFormatter(fmt)
    file_handler.addFilter(trace_filter)
    root.addHandler(file_handler)

    # 降低第三方库噪音
    for noisy in ("chromadb", "httpx", "httpcore", "openai", "urllib3", "watchfiles"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    initialized = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
