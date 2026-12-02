"""
一次性校正历史数据的时区偏差。

背景：早期 `_now()` 用 `datetime.utcnow()` 写入 created_at，而工单号、
流转记录、更新路径用本地时间，导致同一张工单「工单号 18:45 / 创建时间 10:45」。

本脚本把 fix 之前写入的 UTC 时间统一 +8 小时转成本地时间。
幂等保护：只处理 created_at 早于 CUTOFF（修复时刻）的行，重复执行不会二次偏移。

用法：
    python -m scripts.fix_local_time            # 预览
    python -m scripts.fix_local_time --apply    # 执行
"""
from __future__ import annotations

import argparse
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

DB = Path(__file__).resolve().parents[1] / "data" / "app.db"
# 修复时刻（本地时间）：早于该时刻的 created_at 都是 UTC 写入的
CUTOFF = "2026-11-26 19:05:00"
DELTA = timedelta(hours=8)
TABLES = ("user", "session", "message", "ticket", "ticket_flow_log", "knowledge_doc")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="实际写库，默认只预览")
    args = parser.parse_args()

    conn = sqlite3.connect(DB)
    cur = conn.cursor()
    total = 0
    for table in TABLES:
        cols = {r[1] for r in cur.execute(f'pragma table_info("{table}")')}
        if "created_at" not in cols:
            continue
        rows = cur.execute(
            f'select id, created_at from "{table}" where created_at < ?', (CUTOFF,)
        ).fetchall()
        if not rows:
            continue
        total += len(rows)
        sample = rows[:2]
        print(f"{table}: {len(rows)} 行待校正，示例 {sample}")
        if args.apply:
            for rid, ts in rows:
                new_ts = (datetime.fromisoformat(ts) + DELTA).isoformat(sep=" ")
                cur.execute(f'update "{table}" set created_at = ? where id = ?', (new_ts, rid))
    if args.apply:
        conn.commit()
        print(f"已校正 {total} 行")
    else:
        print(f"预览：共 {total} 行待校正（加 --apply 执行）")
    conn.close()


if __name__ == "__main__":
    main()
