"""跟单防重复闸门：四道闸，保证同一件事绝不重复打扰同一个客户。

为什么单独拆出来
----------------
`followup.py` 的流水线是「找订单 → 渲染话术 → 写消息」，这三步各自独立、改坏了很容易发现。
唯独「这一条该不该发」最容易被顺手改错：它同时牵扯台账、时间窗口、频控、会话状态四份数据，
混在双层 for 里既难读也难测。全部收进本模块后，`followup.py` 只剩流水线，
回归用例只盯这里，加闸/改序也不用再翻扫描逻辑。

四道闸（顺序即优先级）
--------------------
① 台账      `ledger_gate`       已发过 → 一单一场景永久只发一次。重跑、多进程、手工补跑都挡得住。
                                  终态，**不重试**，也不写 skipped 结果（否则每轮都刷一屏日志）。
② 静默时段  `quiet_hours_gate`  落在 `quiet_hours` 内 → 本轮跳过且**不写台账**，过了时段下一轮自然补发。
                                  可重试。这是唯一一道「跳过了还能补回来」的闸，所以绝不能落台账。
③ 每日上限  `daily_cap_gate`    该用户当天已收满 `user_daily_cap` 条 → 当天不再发，次日重新计数。
                                  当天不可重试，跨天自动放行。
④ 人工接管  `human_gate`        会话 `status=human` → 客服正在跟进，自动话术插话只会添乱。
                                  可重试，会话回到 open 后照常发。

四道闸之外的最终防线
------------------
`followup_log` 上的唯一约束 `uq_followup_scene_order(scene_id, order_id)`。多个进程/线程同时
通过 ①②③ 时，数据库只会让一条 commit 成功，另一条抛 `IntegrityError` 后回滚 —— 这条兜底
在 `followup.py::run()` 里捕获，不属于本模块的判定逻辑（判定只能「预判」，唯一约束才是「裁决」）。

为什么闸分两段
------------
①②③ 只需要订单和场景，渲染前就能判完，省掉无意义的话术渲染与建会话；
④ 必须先定位到会话才知道，所以单独成段，放在渲染之后、写入之前。
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy.orm import Session

from app.core import clock
from app.db.models import FollowupLog, FollowupScene, Order, Session as ChatSession

# ---------------------------------------------------------------------------
# 判定结果
# ---------------------------------------------------------------------------


class Reason:
    """跳过原因。纯字符串常量，可直接进 JSON / 日志 / 前端，不做枚举包装。"""

    ALREADY_SENT: Final = "already_sent"
    QUIET_HOURS: Final = "quiet_hours"
    DAILY_CAP: Final = "daily_cap"
    HUMAN_TAKING: Final = "human_taking"


@dataclass(frozen=True)
class Verdict:
    """一次判定。allowed=True 表示放行；否则 reason 说明被哪道闸拦下。

    `retryable` 是给日志和运维看的：True 说明条件解除后下一轮会补发，
    False 说明这条本来就该永远不发（已发过 / 当日已满）。
    """

    allowed: bool
    reason: str = ""
    retryable: bool = True

    @property
    def blocked(self) -> bool:
        return not self.allowed


ALLOWED = Verdict(True)


def block(reason: str, *, retryable: bool) -> Verdict:
    return Verdict(False, reason, retryable)


# ---------------------------------------------------------------------------
# 时间窗口工具（静默时段用；配置中心校验字段格式也复用）
# ---------------------------------------------------------------------------


def parse_quiet_hours(spec: str) -> tuple[int, int] | None:
    """'22:00-08:00' -> (1320, 480)。格式不对就当没配静默时段，宁可多发也不误吞。"""
    if not spec or "-" not in spec:
        return None
    try:
        a, b = spec.split("-", 1)
        h1, m1 = (int(x) for x in a.strip().split(":"))
        h2, m2 = (int(x) for x in b.strip().split(":"))
        return h1 * 60 + m1, h2 * 60 + m2
    except (ValueError, TypeError):
        return None


def in_quiet_hours(spec: str, now: datetime) -> bool:
    """`now` 必须是**客户本地**的 naive 时间（调用方用 `clock.local_now(user)` 转好）。

    静默时段是钟表时间语义：客户那边墙上时钟到 22 点就该安静，所以这里不做任何时区换算。
    """
    win = parse_quiet_hours(spec)
    if not win:
        return False
    start, end = win
    cur = now.hour * 60 + now.minute
    if start == end:
        return False
    if start < end:
        return start <= cur < end
    return cur >= start or cur < end          # 跨零点


def sent_today(db: Session, scene_id: int, user_id: int, now: datetime,
               user=None) -> int:
    """该用户「当地当天」（客户时区零点起）在本场景已收到的条数。

    按客户时区切天，不是服务器时区：美西客户当地还是 12 月 1 日晚上，服务器（UTC+8）
    已经翻到 2 日，用服务器零点会让额度提前复位、当天多发一轮。
    """
    start = clock.to_app(clock.day_start_utc(user, now))
    return (db.query(FollowupLog)
            .filter(FollowupLog.scene_id == scene_id, FollowupLog.user_id == user_id,
                    FollowupLog.status == "sent", FollowupLog.created_at >= start)
            .count())


# ---------------------------------------------------------------------------
# 四道闸
# ---------------------------------------------------------------------------
# 统一签名 (db, scene, order, now, session=None, user=None)：链式调用时不用为每道闸特判参数。
# `now` 是 aware UTC；`user` 只在需要「人类语义」（客户时区）的闸门里用得上 ——
# 静默时段与每日上限都属于这一类，所以提前把它传进来，别在闸门里再查一次库。
GateFn = Callable[..., Verdict]


def ledger_gate(db: Session, scene: FollowupScene, order: Order,
                now: datetime, session: ChatSession | None = None, user=None) -> Verdict:
    """① 台账：这个场景对这笔订单已经发过。终态，永不重试。"""
    hit = (db.query(FollowupLog)
           .filter(FollowupLog.scene_id == scene.id,
                   FollowupLog.order_id == order.order_id)
           .first())
    if hit:
        return block(Reason.ALREADY_SENT, retryable=False)
    return ALLOWED


def quiet_hours_gate(db: Session, scene: FollowupScene, order: Order,
                     now: datetime, session: ChatSession | None = None, user=None) -> Verdict:
    """② 静默时段：不打扰，但也不记账 —— 过点补发。按**客户当地**钟表时间判。"""
    if in_quiet_hours(scene.quiet_hours, clock.local_now(user, now)):
        return block(Reason.QUIET_HOURS, retryable=True)
    return ALLOWED


def daily_cap_gate(db: Session, scene: FollowupScene, order: Order,
                   now: datetime, session: ChatSession | None = None, user=None) -> Verdict:
    """③ 每日上限：同一用户同一场景当天发满即停，跨天自动复位（按客户时区切天）。"""
    cap = scene.user_daily_cap or 0
    if cap <= 0:                      # <=0 视为不限
        return ALLOWED
    if sent_today(db, scene.id, order.user_id, now, user) >= cap:
        return block(Reason.DAILY_CAP, retryable=False)
    return ALLOWED


def human_gate(db: Session, scene: FollowupScene, order: Order,
               now: datetime, session: ChatSession | None = None, user=None) -> Verdict:
    """④ 人工接管：客服正在跟这个客户，自动话术让路。"""
    if session is not None and session.status == "human":
        return block(Reason.HUMAN_TAKING, retryable=True)
    return ALLOWED


# ---------------------------------------------------------------------------
# 组合：渲染前一段、定位会话后一段
# ---------------------------------------------------------------------------

# 只依赖场景 + 订单，渲染前就能判完
PRE_GATES: tuple[GateFn, ...] = (ledger_gate, quiet_hours_gate, daily_cap_gate)
# 必须先有会话
POST_GATES: tuple[GateFn, ...] = (human_gate,)


def run_gates(gates: Sequence[GateFn], db: Session, scene: FollowupScene, order: Order,
              now: datetime, session: ChatSession | None = None, user=None) -> Verdict:
    """按顺序过闸，第一个拦下的即为结果（短路：后面的闸不必再查库）。"""
    for gate in gates:
        verdict = gate(db, scene, order, now, session=session, user=user)
        if verdict.blocked:
            return verdict
    return ALLOWED


def check_before_send(db: Session, scene: FollowupScene, order: Order,
                      now: datetime, user=None) -> Verdict:
    """渲染话术之前的三道闸：台账 / 静默时段 / 每日上限。"""
    return run_gates(PRE_GATES, db, scene, order, now, user=user)


def check_session(db: Session, scene: FollowupScene, order: Order,
                  now: datetime, session: ChatSession, user=None) -> Verdict:
    """定位到会话之后的一道闸：人工接管中不插话。"""
    return run_gates(POST_GATES, db, scene, order, now, session=session, user=user)
