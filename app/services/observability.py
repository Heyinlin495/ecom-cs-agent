"""业务体检：待处理工单 / 活跃会话 / 近一小时故障回答。

`/metrics` 的瞬时值和巡检任务共用这一份查询。两边各写一套 SQL 是最容易出「告警说 30 条、
面板说 12 条」的地方；届时第一个被怀疑的往往是监控本身，而不是业务。

时间口径跟随 `_now()`（本地时间）——工单号与创建时间都按本地时间生成，
这里用 UTC 会把「近一小时」算成八小时前。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.clock import now_app
from app.db.models import Message, Ticket
from app.db.models import Session as ChatSession  # noqa: F401  （保留：外部按此模块取模型）

# 工单「未结案」：这三个状态都还需要动作（closed 才是结案）
OPEN_TICKET_STATUS = ("pending", "handling", "confirming")

# 「活跃会话」的时间窗。
# 为什么不按 status 统计：session.status 只有工单流转才会改，正常对话永远停在 open，
# 于是 `status IN ('open','human')` 计数等于**历史会话总数** —— 数字只增不减、语义
# 早就不是"还在聊"，而且每 15 秒抓一次就要扫一遍越来越大的索引。
# 改成「最近 24h 有消息的会话数」：语义准确，成本只跟一天的消息量有关。
ACTIVE_SESSION_HOURS = 24


def snapshot(db: Session, *, hours: int = 1) -> dict[str, float]:
    """返回可直接写进 gauge 的数字。"""
    since = now_app() - timedelta(hours=hours)
    tickets = db.scalar(
        select(func.count()).select_from(Ticket).where(Ticket.status.in_(OPEN_TICKET_STATUS))
    ) or 0
    active_since = now_app() - timedelta(hours=ACTIVE_SESSION_HOURS)
    sessions = db.scalar(
        select(func.count(func.distinct(Message.session_id)))
        .where(Message.created_at >= active_since)
    ) or 0
    faults = db.scalar(
        select(func.count()).select_from(Message)
        .where(Message.fault.is_(True), Message.created_at >= since)
    ) or 0
    return {
        "tickets_pending": float(tickets),
        "sessions_open": float(sessions),
        "chat_faults_1h": float(faults),
    }
