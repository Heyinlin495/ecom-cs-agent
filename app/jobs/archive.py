"""冷数据归档：message / intent_log / tool_call_log 只增不减，迟早把热表撑爆。

策略（先落盘，再删除）
--------------------
1. 挑出"可以归档的会话"：该会话没有任何晚于保留期的消息，**并且没有未关闭的工单**。
   工单没关说明客服还要在工单详情里回放对话，这段历史不能删。
2. 按主键分批（`ARCHIVE_BATCH_SIZE`，默认 500 行）读出、写成 `jsonl.gz`：
   `data/archive/<日期>/<时间戳>_<表名>.jsonl.gz`
3. 每批写完 `flush + fsync`，确认落地后才删除这批主键并提交。

为什么按批提交而不是一个大事务：几十万行一个事务会把 WAL 撑到几百 MB，期间所有写请求
都在等锁。代价是"写成功但删除失败"时重跑会在归档文件里出现重复行（归档是只读备份，
重复比丢数据可接受）。

`intent_log` / `tool_call_log` 是审计日志，没有回放需求，直接按 `created_at` 归档。

用法
----
    python -m app.jobs.archive --dry-run          # 只统计，不动数据
    python -m app.jobs.archive --days 90          # 真跑
    python -m app.jobs.archive --days 180 --batch 2000

服务运行时由 lifespan 起的后台任务每天自动跑一次（`ARCHIVE_ENABLED=true`）。
"""
from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import os
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logger import get_logger
from app.core.clock import now_app
from app.db.base import SessionLocal
from app.db.models import IntentLog, Message, Session as ChatSession, Ticket, ToolCallLog

log = get_logger("archive")


def _row_to_dict(obj) -> dict:
    out: dict = {}
    for col in obj.__table__.columns:
        v = getattr(obj, col.name)
        out[col.name] = v.isoformat() if isinstance(v, datetime) else v
    return out


def _chunks(items: list[int], size: int) -> Iterator[list[int]]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


def _archivable_sessions(cutoff: datetime):
    """没有新消息、也没有进行中工单的会话。

    终态有两个：closed（走完流程）与 cancelled（用户撤单）。只判 `!= "closed"` 的话，
    被取消的工单会被当成"未关闭"，挂着的会话永远进不了归档 —— 主库只增不减。
    """
    recent = select(Message.session_id).where(Message.created_at >= cutoff)
    open_tickets = select(Ticket.session_id).where(Ticket.status.notin_(("closed", "cancelled")))
    return (select(ChatSession.id)
            .where(ChatSession.id.notin_(recent))
            .where(ChatSession.id.notin_(open_tickets)))


def _statements(cutoff: datetime) -> list[tuple[str, type, object]]:
    """(表名, 模型, 查询语句)。新增需要归档的表只要加一行。"""
    return [
        ("message", Message,
         select(Message).where(Message.session_id.in_(_archivable_sessions(cutoff)))),
        ("intent_log", IntentLog, select(IntentLog).where(IntentLog.created_at < cutoff)),
        ("tool_call_log", ToolCallLog, select(ToolCallLog).where(ToolCallLog.created_at < cutoff)),
    ]


def _count(db: Session, stmt) -> int:
    return int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)


def _archive_table(db: Session, model, stmt, *, out_file: Path, batch: int) -> int:
    """把命中的行写成 jsonl.gz，并分批删除。返回归档行数。"""
    stmt = stmt.order_by(model.id)
    n = 0
    with gzip.open(out_file, "at", encoding="utf-8") as fh:
        while True:
            rows = db.execute(stmt.limit(batch)).scalars().all()
            if not rows:
                break
            payload = "\n".join(json.dumps(_row_to_dict(r), ensure_ascii=False, default=str) for r in rows)
            fh.write(payload + "\n")
            fh.flush()
            # 落盘后再删：顺序反了就等于"数据没了，备份也没写成"
            os.fsync(fh.fileno())
            for ids in _chunks([r.id for r in rows], batch):
                db.query(model).filter(model.id.in_(ids)).delete(synchronize_session=False)
            db.commit()
            n += len(rows)
    return n


def run(days: int | None = None, *, batch: int | None = None,
        dry_run: bool = False, out_dir: Path | None = None) -> dict:
    """执行一次归档。返回统计结果（CLI 会直接打印成 JSON）。"""
    days = settings.archive_retention_days if days is None else days
    batch = max(1, batch or settings.archive_batch_size)
    cutoff = now_app() - timedelta(days=max(1, days))
    stamp = now_app().strftime("%Y%m%d_%H%M%S")
    target_dir = Path(out_dir) if out_dir else settings.archive_path / stamp[:8]
    summary: dict = {"cutoff": cutoff.isoformat(timespec="seconds"), "days": days,
                     "dry_run": dry_run, "tables": {}}

    with SessionLocal() as db:
        for table, model, stmt in _statements(cutoff):
            # 先数一遍：没命中就不建目录、不开文件，免得每天留下一个空的日期目录
            hits = _count(db, stmt)
            if not hits or dry_run:
                summary["tables"][table] = {"rows": hits, "file": None}
                continue
            target_dir.mkdir(parents=True, exist_ok=True)
            out_file = target_dir / f"{stamp}_{table}.jsonl.gz"
            n = _archive_table(db, model, stmt, out_file=out_file, batch=batch)
            if n == 0:
                out_file.unlink(missing_ok=True)      # 空文件不留，免得运维误以为有数据
                summary["tables"][table] = {"rows": 0, "file": None}
            else:
                summary["tables"][table] = {"rows": n, "file": str(out_file),
                                            "bytes": out_file.stat().st_size}

    rows = sum(t["rows"] for t in summary["tables"].values())
    log.info("归档完成 dry_run=%s 保留 %s 天 共 %s 行 %s", dry_run, days, rows, summary["tables"])
    return summary


async def loop() -> None:
    """后台常驻：启动后先等一会儿再跑，之后按 `ARCHIVE_INTERVAL_HOURS` 循环。

    归档是纯同步的 DB 活，放到线程里跑，不能占住事件循环——否则用户正在收的 SSE 回答会卡住。
    """
    await asyncio.sleep(max(0.0, settings.archive_startup_delay_seconds))
    while True:
        try:
            await asyncio.to_thread(run)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001  归档失败不能影响服务
            log.exception("归档任务失败")
        await asyncio.sleep(max(1.0, settings.archive_interval_hours * 3600))


def main(argv: Iterable[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m app.jobs.archive", description="冷数据归档")
    p.add_argument("--days", type=int, default=settings.archive_retention_days, help="保留天数")
    p.add_argument("--batch", type=int, default=settings.archive_batch_size, help="每批行数")
    p.add_argument("--dir", default=None, help="导出目录（默认 data/archive/<日期>）")
    p.add_argument("--dry-run", action="store_true", help="只统计，不落盘不删除")
    a = p.parse_args(list(argv) if argv is not None else None)
    print(json.dumps(run(a.days, batch=a.batch, dry_run=a.dry_run,
                         out_dir=Path(a.dir) if a.dir else None),
                     ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
