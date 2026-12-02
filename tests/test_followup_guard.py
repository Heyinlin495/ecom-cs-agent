"""跟单四道防重复闸门（app/jobs/followup_guard.py）的单测。

闸门是纯判定，不落库、不发消息，所以这里不跑完整扫描，直接逐个闸喂数据断言。
重点盯三件容易改坏的事：
  1. 每道闸的 reason / retryable 是否正确（retryable 错了会导致「该补发的不补」或「不该发的反复发」）；
  2. 顺序是否稳定（台账必须最先判，否则静默时段的 skipped 会盖住终态）；
  3. 频控只数 sent，skipped 不占额度。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.core import clock
from app.db.base import SessionLocal
from app.db.models import FollowupLog, FollowupScene, Session as ChatSession
from app.jobs import followup_guard as guard

# 假场景 id：不落库、不存在的 id，避免与种子数据 / 其它用例的台账互相干扰
FAKE_SCENE_ID = 9_000_001


def _scene(**kw) -> FollowupScene:
    base = dict(id=FAKE_SCENE_ID, code="guard_test", name="闸门测试",
                trigger_status="shipped", time_field="shipped_at", delay_minutes=0,
                template="x", quiet_hours="", user_daily_cap=0, enabled=True)
    base.update(kw)
    return FollowupScene(**base)


class _Order:
    """鸭子类型的订单：闸门只读 order_id / user_id，不必落库。"""

    def __init__(self, order_id: str = "GUARD-1", user_id: int = 1):
        self.order_id = order_id
        self.user_id = user_id


class _User:
    """鸭子类型的客户：闸门只读 timezone。"""

    def __init__(self, timezone: str = "America/Los_Angeles"):
        self.timezone = timezone


def _quiet_window(user, now):
    """按**客户当地**时间造一个覆盖现在的静默窗口（跨零点也能覆盖）。"""
    local = clock.local_now(user, now)
    return (f"{(local - timedelta(hours=2)).strftime('%H:%M')}"
            f"-{(local + timedelta(hours=2)).strftime('%H:%M')}")


def _clear_logs(db) -> None:
    db.rollback()       # 上一句 commit 若撞唯一约束，session 已不可用，先复位
    db.query(FollowupLog).filter(FollowupLog.scene_id == FAKE_SCENE_ID).delete()
    db.commit()


@pytest.fixture(autouse=True)
def _clean_guard_logs(client):
    """每个用例前后各清一次假场景台账：一个用例写坏不会传染给下一个。"""
    with SessionLocal() as db:
        _clear_logs(db)
    yield
    with SessionLocal() as db:
        _clear_logs(db)


def _add_log(db, *, status: str = "sent", order_id: str = "GUARD-1", user_id: int = 1,
             created_at: datetime | None = None) -> None:
    db.add(FollowupLog(scene_id=FAKE_SCENE_ID, order_id=order_id, user_id=user_id,
                       status=status, created_at=created_at or datetime.now()))
    db.commit()


# ---------------------------------------------------------------------------
# ① 台账
# ---------------------------------------------------------------------------


def test_ledger_gate_blocks_repeat_as_terminal():
    now = datetime.now()
    with SessionLocal() as db:
        assert guard.ledger_gate(db, _scene(), _Order(), now).allowed
        _add_log(db)
        v = guard.ledger_gate(db, _scene(), _Order(), now)
        assert not v.allowed
        assert v.reason == guard.Reason.ALREADY_SENT
        # 终态：不能因为「可重试」而被下一轮当成待补发
        assert v.retryable is False


def test_ledger_gate_is_per_scene_and_order():
    now = datetime.now()
    with SessionLocal() as db:
        _add_log(db, order_id="GUARD-1")
        # 同一订单换个场景、同一场景换笔订单，都不该被这笔台账挡住
        assert guard.ledger_gate(db, _scene(id=FAKE_SCENE_ID + 1), _Order("GUARD-1"), now).allowed
        assert guard.ledger_gate(db, _scene(), _Order("GUARD-2"), now).allowed


# ---------------------------------------------------------------------------
# ② 静默时段
# ---------------------------------------------------------------------------


def test_quiet_hours_gate_is_retryable():
    now = clock.now_utc()
    user = _User()
    with SessionLocal() as db:
        v = guard.quiet_hours_gate(db, _scene(quiet_hours=_quiet_window(user, now)),
                                   _Order(), now, user=user)
        assert not v.allowed and v.reason == guard.Reason.QUIET_HOURS
        # 静默只是「晚点发」，绝不能当成终态
        assert v.retryable is True
        assert guard.quiet_hours_gate(db, _scene(quiet_hours=""), _Order(), now, user=user).allowed


def test_quiet_hours_follows_customer_timezone_not_server():
    """同一时刻，美西客户在深夜、东京客户在白天 —— 静默闸门必须各按各的。

    这是本次时区改造的核心断言：以前两边都用服务器时区，跨境客户等于没有静默时段。
    """
    # 2026-12-02 07:00 UTC = 洛杉矶 12-01 23:00（深夜），东京 12-02 16:00（白天）
    now = datetime(2026, 12, 2, 7, 0, tzinfo=timezone.utc)
    la, tokyo = _User("America/Los_Angeles"), _User("Asia/Tokyo")
    with SessionLocal() as db:
        la_v = guard.quiet_hours_gate(db, _scene(quiet_hours="22:00-08:00"),
                                      _Order(), now, user=la)
        jp_v = guard.quiet_hours_gate(db, _scene(quiet_hours="22:00-08:00"),
                                      _Order(), now, user=tokyo)
    assert not la_v.allowed and la_v.reason == guard.Reason.QUIET_HOURS
    assert jp_v.allowed


def test_quiet_hours_across_midnight():
    # 跨零点窗口：23:30 与 07:00 都算静默，12:00 不算
    assert guard.in_quiet_hours("22:00-08:00", datetime(2026, 1, 1, 23, 30))
    assert guard.in_quiet_hours("22:00-08:00", datetime(2026, 1, 1, 7, 0))
    assert not guard.in_quiet_hours("22:00-08:00", datetime(2026, 1, 1, 12, 0))
    assert guard.parse_quiet_hours("22:00-08:00") == (1320, 480)
    assert guard.parse_quiet_hours("bad") is None


# ---------------------------------------------------------------------------
# ③ 每日上限
# ---------------------------------------------------------------------------


def test_daily_cap_counts_only_sent():
    now = datetime.now()
    with SessionLocal() as db:
        # skipped 台账不占额度：静默/人工接管跳过的那条不该挤掉当天真正要发的
        _add_log(db, status="skipped", order_id="GUARD-S1")
        assert guard.daily_cap_gate(db, _scene(user_daily_cap=1), _Order(), now).allowed

        _add_log(db, status="sent", order_id="GUARD-S2")
        v = guard.daily_cap_gate(db, _scene(user_daily_cap=1), _Order(), now)
        assert not v.allowed and v.reason == guard.Reason.DAILY_CAP
        assert v.retryable is False      # 当天不再试，跨天自然复位


def test_daily_cap_ignores_yesterday():
    now = datetime.now()
    with SessionLocal() as db:
        _add_log(db, created_at=now - timedelta(days=1))
        assert guard.daily_cap_gate(db, _scene(user_daily_cap=1), _Order(), now).allowed


def test_daily_cap_non_positive_means_unlimited():
    now = datetime.now()
    with SessionLocal() as db:
        for i in range(3):
            _add_log(db, order_id=f"GUARD-U{i}")
        for cap in (0, -1):
            assert guard.daily_cap_gate(db, _scene(user_daily_cap=cap), _Order(), now).allowed


# ---------------------------------------------------------------------------
# ④ 人工接管
# ---------------------------------------------------------------------------


def test_human_gate_skips_only_human_session():
    now = datetime.now()
    with SessionLocal() as db:
        human = ChatSession(channel="web", channel_user_id="1", user_id=1, status="human")
        opened = ChatSession(channel="web", channel_user_id="1", user_id=1, status="open")

        v = guard.human_gate(db, _scene(), _Order(), now, session=human)
        assert not v.allowed and v.reason == guard.Reason.HUMAN_TAKING
        assert v.retryable is True       # 客服交接回去后还能发
        assert guard.human_gate(db, _scene(), _Order(), now, session=opened).allowed
        assert guard.human_gate(db, _scene(), _Order(), now).allowed   # 还没会话 = 不拦


# ---------------------------------------------------------------------------
# 组合：顺序与整体放行
# ---------------------------------------------------------------------------


def test_ledger_wins_over_quiet_hours():
    """两条同时命中时必须以台账为准：终态不能被「可重试」的静默原因盖住。"""
    now = datetime.now()
    start = (now - timedelta(hours=2)).strftime("%H:%M")
    end = (now + timedelta(hours=2)).strftime("%H:%M")
    scene = _scene(quiet_hours=f"{start}-{end}")
    with SessionLocal() as db:
        _add_log(db)
        v = guard.check_before_send(db, scene, _Order(), now)
        assert v.reason == guard.Reason.ALREADY_SENT
        assert v.retryable is False


def test_check_before_send_allows_clean_case():
    with SessionLocal() as db:
        v = guard.check_before_send(db, _scene(), _Order(), datetime.now())
        assert v.allowed and not v.blocked
        assert v.reason == ""


def test_gate_batches_are_ordered():
    # 顺序即优先级，写死在这里防止以后调换
    assert guard.PRE_GATES == (guard.ledger_gate, guard.quiet_hours_gate, guard.daily_cap_gate)
    assert guard.POST_GATES == (guard.human_gate,)
