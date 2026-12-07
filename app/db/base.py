"""数据库引擎与会话工厂。默认 SQLite，可通过 DATABASE_URL 切换 MySQL。"""
from __future__ import annotations

import os
from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings

_is_sqlite = settings.db_url_resolved.startswith("sqlite")
_is_memory = ":memory:" in settings.db_url_resolved

connect_args = {"check_same_thread": False} if _is_sqlite else {}
# 连接池显式配置：默认 pool_size=5 / max_overflow=10，几十个对话并发时会在 getconn 上排长队
# （MySQL 还会直接抛 QueuePool limit ... overflow 10 reached）。并发上限应与 CHAT_WORKERS 匹配。
pool_kwargs = {} if _is_memory else {
    "pool_size": max(1, settings.db_pool_size),
    "max_overflow": max(0, settings.db_max_overflow),
    # 5s 而不是 30s：池满时让请求尽快失败并回 503，别让用户盯着转圈半分钟
    "pool_timeout": 5,
    "pool_recycle": 1800,   # MySQL 默认 wait_timeout 8h，但中间件/云库常更短，提前回收
}
engine = create_engine(
    settings.db_url_resolved,
    connect_args=connect_args,
    echo=False,
    pool_pre_ping=True,
    **pool_kwargs,
)

if _is_sqlite:
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_conn, _):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        # WAL：读不阻塞写，避免 SSE 长连接 + 轮询并发时出现 "database is locked"
        cur.execute("PRAGMA journal_mode=WAL")
        # NORMAL：WAL 下仍然安全（崩溃不丢库），但每次提交少一次 fsync，写入快一个数量级
        cur.execute("PRAGMA synchronous=NORMAL")
        # 写锁等待：并发写不再直接抛 locked，而是最多等一会儿。32 个对话线程同时
        # 提交消息时，5s 在慢盘上偶发不够（WAL 下每次 commit 仍要串行拿写锁）。
        cur.execute("PRAGMA busy_timeout=10000")
        cur.close()

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    """FastAPI 依赖：每请求一个会话。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def ensure_dirs() -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    # 知识库解析的临时文件目录：与公开的 /uploads 分开（见 knowledge/loader.py）
    (settings.data_dir / "tmp").mkdir(parents=True, exist_ok=True)
    settings.chroma_path.mkdir(parents=True, exist_ok=True)
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    os.makedirs(os.path.join(settings.data_dir, "logs"), exist_ok=True)
