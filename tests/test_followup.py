"""智能跟单：触发条件、静默时段、频控、幂等（一单一场景只发一次）。"""
from __future__ import annotations

from datetime import datetime, timedelta

from app.core import clock
from app.db.base import SessionLocal
from app.db.models import (
    FollowupLog,
    FollowupScene,
    Message,
    Session as ChatSession,
    User,
)
from app.jobs.followup import in_quiet_hours, parse_quiet_hours, render_template, run


def test_render_template_clears_unknown_placeholders():
    assert render_template("亲 {nickname}，{product} 已发出", {"nickname": "李雷", "product": "加湿器"}) \
        == "亲 李雷，加湿器 已发出"
    # 没赋值的变量直接清掉，绝不把 {xxx} 发给客户
    assert "{eta}" not in render_template("预计 {eta} 送达", {})


def test_quiet_hours_window():
    assert parse_quiet_hours("22:00-08:00") == (1320, 480)
    assert parse_quiet_hours("bad") is None
    assert in_quiet_hours("22:00-08:00", datetime(2026, 1, 1, 23, 30)) is True
    assert in_quiet_hours("22:00-08:00", datetime(2026, 1, 1, 7, 0)) is True
    assert in_quiet_hours("22:00-08:00", datetime(2026, 1, 1, 12, 0)) is False
    assert in_quiet_hours("", datetime(2026, 1, 1, 3, 0)) is False


def _add_scene(db, **kw) -> int:
    """关掉种子场景，插一个测试专用场景，避免影响其它用例。"""
    for s in db.query(FollowupScene).all():
        s.enabled = False
    base = dict(code="t_ship", name="测试发货关怀", trigger_status="shipped",
                time_field="shipped_at", delay_minutes=0,
                template="亲 {nickname}，{product}（{order_id}）已发出，预计 {eta} 送达。",
                quiet_hours="", user_daily_cap=0, enabled=True)
    base.update(kw)
    s = FollowupScene(**base)
    db.add(s)
    db.commit()
    db.refresh(s)
    return s.id


def _fresh_session(db, user_id: int) -> str:
    """造一个最新的 open 会话。

    别的用例可能把该用户最近的会话置成 human（人工接管中），跟单会主动跳过，
    这样测试就会随机失败。这里显式给一个 open 会话，让触发条件只取决于场景配置。

    `updated_at` 必须用 `clock.to_app()` 而不是 `datetime.now()`：跟单的
    `_session_for()` 是按 `updated_at desc` 挑会话的，而应用其它地方写的都是
    APP_TZ 口径的 naive 时间。宿主机时区不等于 APP_TZ 时（CI 是 UTC），
    `datetime.now()` 写出来的值比库里所有会话"早 8 小时"，这条本该最新的会话
    会排到最后，被挑中的是别人留下的 human 会话 —— 跟单全被 human_gate 拦掉。
    """
    s = ChatSession(channel="web", channel_user_id=str(user_id), user_id=user_id,
                    status="open", updated_at=clock.to_app(clock.now_utc()))
    db.add(s)
    db.commit()
    db.refresh(s)
    return s.id


def _cleanup(scene_id: int, originals: list[tuple[int, bool]],
             extra_sessions: list[str] | None = None) -> None:
    """删掉本次测试造出来的台账 / 消息 / 会话（会话可能不止一个：多个用户各一条）。"""
    with SessionLocal() as db:
        sessions = {s for (s,) in db.query(FollowupLog.session_id)
                    .filter(FollowupLog.scene_id == scene_id).all() if s}
        sessions |= set(extra_sessions or [])
        db.query(FollowupLog).filter(FollowupLog.scene_id == scene_id).delete()
        for sess in sessions:
            db.query(Message).filter(Message.session_id == sess).delete()
            db.query(ChatSession).filter(ChatSession.id == sess).delete()
        db.query(FollowupScene).filter(FollowupScene.id == scene_id).delete()
        for sid, on in originals:
            sc = db.get(FollowupScene, sid)
            if sc:
                sc.enabled = on
        db.commit()


def test_followup_sends_once(client):
    with SessionLocal() as db:
        originals = [(s.id, s.enabled) for s in db.query(FollowupScene).all()]
        sid = _add_scene(db)
        extra = [_fresh_session(db, 1), _fresh_session(db, 2)]

    try:
        with SessionLocal() as db:
            rows = [r for r in run(db, dry_run=True) if r["scene"] == "t_ship"]
            assert rows, "已发货订单应命中发货关怀"
            assert "{" not in rows[0]["content"]
            order_id = rows[0]["order_id"]

        with SessionLocal() as db:
            sent = [r for r in run(db) if r["scene"] == "t_ship" and r["status"] == "sent"]
            assert sent
            msg = db.get(Message, sent[0]["message_id"])
            assert msg is not None and msg.role == "agent"
            assert "已发出" in msg.content
            assert msg.trace.get("source") == "followup"
            # 台账只有一条
            assert db.query(FollowupLog).filter(
                FollowupLog.scene_id == sid, FollowupLog.order_id == order_id).count() == 1

        # 再跑一轮：同一订单不再重复发（幂等）
        with SessionLocal() as db:
            again = [r for r in run(db) if r["scene"] == "t_ship"]
            assert again == []
            assert db.query(FollowupLog).filter(FollowupLog.scene_id == sid).count() >= 1
    finally:
        _cleanup(sid, originals, extra)


def test_followup_skips_during_quiet_hours(client):
    # 静默时段按**客户当地**钟表时间判（种子用户 alice 在美西），所以窗口要按客户时区造，
    # 不能拿服务器时间算 —— 那正是这次要修的问题。
    now = clock.now_utc()
    with SessionLocal() as db:
        user = db.get(User, 1)
        local = clock.local_now(user, now)
    start = (local - timedelta(hours=2)).strftime("%H:%M")
    end = (local + timedelta(hours=2)).strftime("%H:%M")
    with SessionLocal() as db:
        originals = [(s.id, s.enabled) for s in db.query(FollowupScene).all()]
        sid = _add_scene(db, code="t_quiet", quiet_hours=f"{start}-{end}")
    try:
        with SessionLocal() as db:
            rows = [r for r in run(db, now=now) if r["scene"] == "t_quiet"]
            # 窗口是按 alice（美西）的当地深夜造的，只对用户 1 的订单成立；
            # 同一刻 bob 在柏林可能是白天，别的客户的订单本来就不该被这个窗口挡住。
            mine = [r for r in rows if r["user_id"] == 1]
            assert mine and all(r["status"] == "skipped" and r["reason"] == "quiet_hours" for r in mine)
            assert all(r["status"] != "sent" for r in mine)
            # 静默时段不写台账：过了时段还能发
            assert db.query(FollowupLog).filter(
                FollowupLog.scene_id == sid, FollowupLog.user_id == 1).count() == 0
    finally:
        _cleanup(sid, originals)


def test_followup_respects_daily_cap(client):
    # paid 状态下用户 1 有两笔到期订单，cap=1 时只应发一条
    with SessionLocal() as db:
        originals = [(s.id, s.enabled) for s in db.query(FollowupScene).all()]
        sid = _add_scene(db, code="t_cap", trigger_status="paid", time_field="paid_at",
                         user_daily_cap=1)
        extra = [_fresh_session(db, 1), _fresh_session(db, 2)]
    try:
        with SessionLocal() as db:
            rows = [r for r in run(db) if r["scene"] == "t_cap"]
            sent1 = [r for r in rows if r["status"] == "sent" and r["user_id"] == 1]
            assert len(sent1) == 1, rows
            assert any(r["status"] == "skipped" and r["reason"] == "daily_cap"
                       and r["user_id"] == 1 for r in rows), rows
    finally:
        _cleanup(sid, originals, extra)


def test_run_queries_orders_once_for_all_scenes():
    """扫一轮只查一次订单，而不是每个场景各查一遍全表。

    早先是 `for scene in scenes: db.query(Order).all()`：7 个场景 = 7 次全表扫描
    + 7N 次 ORM 对象构造，而 is_due 只是几次属性比较。demo 库 8 单看不出来，
    生产几万单就是几十万次重复实例化。
    """
    from sqlalchemy import event

    from app.db.base import engine

    db = SessionLocal()
    try:
        # 两个场景共用同一批订单
        _add_scene(db, code="t_a", trigger_status="shipped", time_field="shipped_at", delay_minutes=0)
        _add_scene(db, code="t_b", trigger_status="shipped", time_field="shipped_at", delay_minutes=0)
        db.commit()

        stmts: list[str] = []

        def _count(conn, cursor, statement, params, context, executemany):
            if 'FROM "order"' in statement or "FROM `order`" in statement:
                stmts.append(statement)

        event.listen(engine, "before_cursor_execute", _count)
        try:
            run(db, dry_run=True)
        finally:
            event.remove(engine, "before_cursor_execute", _count)

        assert len(stmts) == 1, f"订单表应只查 1 次，实际 {len(stmts)} 次"
    finally:
        db.close()


def test_run_queries_orders_once_for_all_scenes():
    """扫一轮只查一次订单，而不是每个场景各查一遍全表。

    早先是 `for scene in scenes: db.query(Order).all()`：7 个场景 = 7 次全表扫描
    + 7N 次 ORM 对象构造，而 is_due 只是几次属性比较。demo 库 8 单看不出来，
    生产几万单就是几十万次重复实例化。
    """
    from sqlalchemy import event

    from app.db.base import engine

    db = SessionLocal()
    try:
        # 两个场景共用同一批订单
        _add_scene(db, code="t_a", trigger_status="shipped", time_field="shipped_at", delay_minutes=0)
        _add_scene(db, code="t_b", trigger_status="shipped", time_field="shipped_at", delay_minutes=0)
        db.commit()

        stmts: list[str] = []

        def _count(conn, cursor, statement, params, context, executemany):
            if 'FROM "order"' in statement or "FROM `order`" in statement:
                stmts.append(statement)

        event.listen(engine, "before_cursor_execute", _count)
        try:
            run(db, dry_run=True)
        finally:
            event.remove(engine, "before_cursor_execute", _count)

        assert len(stmts) == 1, f"订单表应只查 1 次，实际 {len(stmts)} 次"
    finally:
        db.close()
