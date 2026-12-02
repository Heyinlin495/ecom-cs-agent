"""data/uploads 孤儿图片清理。

背景
----
聊天图片是「先上传换 URL、随下一条消息发出」的两段式：用户传了图但最终没发送
（改打字了 / 关页面了 / 上传失败后重选），磁盘上就留下一个没有任何 message.media_url
引用的文件。这些孤儿只增不减 —— 归档任务只管 DB 行，不管磁盘文件。

策略
----
1. 引用集 = `SELECT DISTINCT media_url FROM message`（软删除的消息也算引用：
   客服回放与归档导出仍要能打开图，所以**不排除已归档/已删除会话的消息**）。
2. 目录里文件名符合上传接口约定（`32 位 hex.(jpg|png|webp)`）、不在引用集、
   且 mtime 早于 `UPLOADS_RETENTION_DAYS` 天前的，视为孤儿。
   宽限期是给「刚上传、还没随消息发出」的在途图片留的（上传后用户还在打字）。
3. 只删符合条件的文件；名字不认识的（运维手放的、别的用途的）一律不动。

mtime 用 epoch 比较，不经过 clock.py：文件系统时间戳本来就是 epoch，
换算成本地 naive 再和 APP_TZ 的 naive 比较反而会引入时区错位。

用法
----
    python -m app.jobs.uploads_cleanup --dry-run
    python -m app.jobs.uploads_cleanup --days 7

服务运行时由 lifespan 起后台任务，每天随归档节奏跑一次（UPLOADS_CLEANUP_ENABLED）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from collections.abc import Iterable
from pathlib import Path

from sqlalchemy import select

from app.core.config import settings
from app.core.logger import get_logger
from app.db.base import SessionLocal
from app.db.models import Message

log = get_logger("uploads_cleanup")

# 与 app/core/media.py 的下发 URL 约定一致：只清上传接口生成的文件，别的名字不碰
_NAME = re.compile(r"^[a-f0-9]{32}\.(?:jpg|png|webp)$")


def _referenced_names() -> set[str]:
    """所有被消息引用过的图片文件名（含已归档/软删除的消息：回放仍要用图）。"""
    with SessionLocal() as db:
        urls = db.execute(
            select(Message.media_url).where(Message.media_url.isnot(None)).distinct()
        ).scalars()
        return {str(u).rsplit("/", 1)[-1] for u in urls}


def run(days: int | None = None, *, dry_run: bool = False,
        upload_dir: Path | None = None) -> dict:
    """执行一次清理。返回统计（CLI 直接打印成 JSON）。"""
    days = settings.uploads_retention_days if days is None else days
    days = max(1, days)
    root = Path(upload_dir) if upload_dir else settings.data_dir / "uploads"
    summary: dict = {"days": days, "dry_run": dry_run, "dir": str(root),
                     "deleted": 0, "bytes": 0, "samples": []}
    if not root.exists():
        return summary

    referenced = _referenced_names()
    cutoff = time.time() - days * 86400
    for f in root.iterdir():
        try:
            if not f.is_file() or not _NAME.match(f.name) or f.name in referenced:
                continue
            st = f.stat()
            if st.st_mtime >= cutoff:
                continue          # 宽限期内：可能还没随消息发出
            summary["bytes"] += st.st_size
            summary["deleted"] += 1
            if len(summary["samples"]) < 20:
                summary["samples"].append(f.name)
            if not dry_run:
                f.unlink()
        except OSError as e:      # 单个文件失败不拖垮整轮
            log.warning("清理上传文件失败 %s: %s", f, e)

    if summary["deleted"]:
        log.info("uploads 清理 dry_run=%s 删除 %s 个孤儿文件 共 %.1fKB 保留 %s 天",
                 dry_run, summary["deleted"], summary["bytes"] / 1024, days)
    return summary


async def loop() -> None:
    """后台常驻：与归档同节奏（每天一次），纯同步文件活，放线程里跑别占事件循环。"""
    await asyncio.sleep(max(0.0, settings.archive_startup_delay_seconds))
    while True:
        try:
            await asyncio.to_thread(run)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001  清理失败不能影响服务
            log.exception("uploads 清理任务失败")
        await asyncio.sleep(max(1.0, settings.archive_interval_hours * 3600))


def main(argv: Iterable[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m app.jobs.uploads_cleanup",
                                description="data/uploads 孤儿图片清理")
    p.add_argument("--days", type=int, default=settings.uploads_retention_days, help="孤儿保留天数")
    p.add_argument("--dry-run", action="store_true", help="只统计，不删除")
    a = p.parse_args(list(argv) if argv is not None else None)
    print(json.dumps(run(a.days, dry_run=a.dry_run), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
