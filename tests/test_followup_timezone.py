"""跟单时区：日切按客户当地零点、时区按收货地址回填。

这两条决定了跨境场景下「今天发没发够」和「现在是不是深夜」是否算对。
之前的实现全用服务器时区：美西客户的凌晨在服务器看来是下午，静默时段等于不存在，
每日额度也会提前 8 小时复位。
"""
from __future__ import annotations

from datetime import datetime, timezone

from tests.test_followup_guard import _scene, _User

from app.db.base import SessionLocal
from app.db.models import FollowupLog, Order, User
from app.jobs import followup, followup_guard as guard

FAKE_SCENE_ID = 9_000_002


def _add_log(db, created_at: datetime) -> None:
    db.add(FollowupLog(scene_id=FAKE_SCENE_ID, order_id="TZ-1", user_id=1,
                       status="sent", created_at=created_at))
    db.commit()


def _clear(db) -> None:
    db.rollback()
    db.query(FollowupLog).filter(FollowupLog.scene_id == FAKE_SCENE_ID).delete()
    db.commit()


class _Order:
    def __init__(self):
        self.order_id = "TZ-1"
        self.user_id = 1


def test_daily_cap_resets_at_customer_local_midnight(client):
    """洛杉矶客户：当地 23:30 已满额，过了当地零点就该重新放行。

    台账那一条是「当地 12-01 23:00」发的 —— 换算成库内 naive 是 APP_TZ 的 12-02 15:00。
    按服务器零点判会把它算进 12-02，客户一整天都发不出去；按客户零点判才是对的。
    """
    user = _User("America/Los_Angeles")
    with SessionLocal() as db:
        _clear(db)
        _add_log(db, created_at=datetime(2026, 12, 2, 15, 0))     # LA 12-01 23:00
        scene = _scene(id=FAKE_SCENE_ID, user_daily_cap=1)

        # LA 12-01 23:30（= 12-02 07:30 UTC）：同一天，额度已满
        v = guard.daily_cap_gate(db, scene, _Order(),
                                 datetime(2026, 12, 2, 7, 30, tzinfo=timezone.utc), user=user)
        assert not v.allowed and v.reason == guard.Reason.DAILY_CAP

        # LA 12-02 00:30（= 12-02 08:30 UTC）：跨过当地零点，新的一天
        v2 = guard.daily_cap_gate(db, scene, _Order(),
                                  datetime(2026, 12, 2, 8, 30, tzinfo=timezone.utc), user=user)
        assert v2.allowed
        _clear(db)


def test_daily_cap_same_moment_different_customers(client):
    """同一条台账，柏林客户算「今天」、洛杉矶客户算「昨天」。

    柏林比洛杉矶早 9 小时，跨天也更早 —— 所以存在一个时间窗，台账落在柏林的今天里、
    却还在洛杉矶的昨天。按服务器时区一刀切时，这两个客户只能得到同一个（必错一个）答案。
    """
    with SessionLocal() as db:
        _clear(db)
        # 12-02 00:00 UTC == 库内 naive 12-02 08:00（APP_TZ）
        _add_log(db, created_at=datetime(2026, 12, 2, 8, 0))
        scene = _scene(id=FAKE_SCENE_ID, user_daily_cap=1)
        now = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)   # 柏林 11:00 / LA 02:00

        berlin = guard.daily_cap_gate(db, scene, _Order(), now, user=_User("Europe/Berlin"))
        la = guard.daily_cap_gate(db, scene, _Order(), now, user=_User("America/Los_Angeles"))
        assert not berlin.allowed, "柏林已跨到 12-02，那一条算今天"
        assert la.allowed, "洛杉矶还是 12-01 晚上之后的新一天起点，那一条算昨天"
        _clear(db)


def test_fill_timezones_from_receiver_address(client):
    """没有时区的客户按收货地址自动补上；猜不准就留空，不写垃圾值。"""
    with SessionLocal() as db:
        ok_user = User(username="tz_probe_ok", password_hash="x", timezone="")
        bad_user = User(username="tz_probe_bad", password_hash="x", timezone="")
        db.add_all([ok_user, bad_user])
        db.commit()
        try:
            ok_order = Order(order_id="TZ-PROBE-OK", user_id=ok_user.id,
                             receiver_address="1420 Market St, San Francisco, CA 94103, USA")
            bad_order = Order(order_id="TZ-PROBE-BAD", user_id=bad_user.id,
                              receiver_address="1 Main St, USA")
            followup._fill_timezones(db, {ok_user.id: ok_user, bad_user.id: bad_user},
                                     [ok_order, bad_order])
            assert db.get(User, ok_user.id).timezone == "America/Los_Angeles"
            assert db.get(User, bad_user.id).timezone == ""
        finally:
            db.query(Order).filter(Order.order_id.in_(["TZ-PROBE-OK", "TZ-PROBE-BAD"])).delete(
                synchronize_session=False)
            db.query(User).filter(User.username.in_(["tz_probe_ok", "tz_probe_bad"])).delete(
                synchronize_session=False)
            db.commit()


def test_fill_timezones_keeps_existing_value(client):
    """已经填过的时区不被覆盖（客服手工改过的优先）。"""
    with SessionLocal() as db:
        u = User(username="tz_probe_keep", password_hash="x", timezone="Asia/Tokyo")
        db.add(u)
        db.commit()
        try:
            o = Order(order_id="TZ-PROBE-KEEP", user_id=u.id,
                      receiver_address="1 Main St, San Francisco, CA 94103, USA")
            followup._fill_timezones(db, {u.id: u}, [o])
            assert db.get(User, u.id).timezone == "Asia/Tokyo"
        finally:
            db.query(Order).filter(Order.order_id == "TZ-PROBE-KEEP").delete(
                synchronize_session=False)
            db.query(User).filter(User.username == "tz_probe_keep").delete(
                synchronize_session=False)
            db.commit()
