"""巡检告警：定期看几个关键数字，超阈值打 WARN 并置 `alert_active` gauge。

为什么只报警不自动处置
----------------------
进程内做自愈（自动降级、清缓存、重启）会把局部故障放大成全局故障：比如「故障回答多」
自己重启，正在接收回答的用户全断在半路。处置动作交给部署层（探针 / 告警平台 / 值班），
这里只负责**把问题说清楚**：哪个指标、当前值、阈值、可能原因。

为什么不用 redis / 独立告警系统
-------------------------------
单机部署、三个指标、每 5 分钟一次，进程内跑完全够；换成外部依赖反而多一个"告警系统自己挂了
没人知道"的盲区。要接短信/企微，从这个 `check()` 的返回值接一层即可。

手工跑一次：`python -m app.jobs.alerts`
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime

from sqlalchemy.orm import Session

from app.core import metrics
from app.core.config import settings
from app.core.logger import get_logger
from app.core.clock import now_app
from app.db.base import SessionLocal
from app.services.observability import snapshot

log = get_logger("alerts")


def check(db: Session) -> list[dict]:
    """返回命中的告警列表，同时刷新 `alert_active` gauge。

    空召回率用进程内累计计数：`rag_empty_total / (rag_empty_total + rag_hits_total)`。
    样本不足时不判定 —— 启动后头几条问句里有一条没命中就报"空召回率 50%"，纯属噪声。
    """
    snap = snapshot(db)
    alerts: list[dict] = []

    def _add(name: str, value: float, threshold: float, hint: str) -> None:
        alerts.append({"name": name, "value": value, "threshold": threshold, "hint": hint})

    if snap["chat_faults_1h"] >= settings.alerts_fault_count_1h:
        _add("chat_faults_1h", snap["chat_faults_1h"], settings.alerts_fault_count_1h,
             "近 1 小时故障兜底回答偏多，先查模型/向量服务连通性与最近一次配置同步")

    if snap["tickets_pending"] >= settings.alerts_pending_tickets:
        _add("tickets_pending", snap["tickets_pending"], settings.alerts_pending_tickets,
             "待处理工单积压，检查客服在线人数与转人工触发条件是否过松")

    empty = metrics.value("rag_empty_total")
    hits = metrics.value("rag_hits_total")
    samples = empty + hits
    if samples >= settings.alerts_rag_empty_min_samples:
        ratio = empty / samples
        if ratio >= settings.alerts_rag_empty_rate:
            _add("rag_empty_ratio", round(ratio, 3), settings.alerts_rag_empty_rate,
                 "空召回率偏高：知识库缺内容或闸门（is_reliable）过严，跑 scripts/eval_retrieval.py 看基线")

    fired = {a["name"] for a in alerts}
    for name in ("chat_faults_1h", "tickets_pending", "rag_empty_ratio"):
        metrics.gauge("alert_active", 1.0 if name in fired else 0.0, alert=name)
    for a in alerts:
        metrics.inc("alerts_total", alert=a["name"])
        log.warning("告警 %s=%s（阈值 %s）：%s", a["name"], a["value"], a["threshold"], a["hint"])
    return alerts


def run(db: Session | None = None) -> list[dict]:
    """跑一次巡检。传 db 便于测试；不传则自建会话。"""
    if db is not None:
        return check(db)
    with SessionLocal() as s:
        return check(s)


async def loop() -> None:
    """后台常驻：每 `ALERTS_INTERVAL_MINUTES` 跑一次。启动后不延迟——
    头一轮的意义就是"部署完就知道有没有问题"。
    """
    while True:
        try:
            await asyncio.to_thread(run)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 巡检挂了不能影响主服务
            log.exception("巡检任务失败")
        await asyncio.sleep(max(60.0, settings.alerts_interval_minutes * 60))


if __name__ == "__main__":
    result = run()
    print(json.dumps({"at": now_app().isoformat(timespec="seconds"), "alerts": result},
                     ensure_ascii=False, indent=2))
    if not result:
        print("（无告警）")
