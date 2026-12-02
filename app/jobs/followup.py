"""智能跟单：定时扫订单，按场景（催付 / 发货关怀 / 售后安抚）往会话里发一条客服消息。

本模块只负责**流水线**：找候选订单 → 判到期 → 渲染话术 → 写消息 → 落台账。
「这一条该不该发」的判定全在 `app/jobs/followup_guard.py`（四道防重复闸门），
这里只消费它的结论，不再自己查台账、算静默时段或数频控。

设计要点
--------
1. **一单一场景只发一次**：闸门先挡，`followup_log(scene_id, order_id)` 唯一约束兜底，
   重跑、多进程并发都不会重复打扰同一个用户。
2. **静默时段不打扰**：命中 QuietHours 时本轮跳过、不写台账，等过了时段下一轮自然会发。
3. **频控**：`user_daily_cap` 限制同一用户每天收到的条数（按场景计）。
4. **人工接管中不发**：会话 status=human 说明客服正在跟进，自动话术插进去只会添乱。
5. 写入的消息 role=`agent`，客户页轮询（/session?since_id）能直接看到，与人工回复同一条通道。

用法
----
    python -m app.jobs.followup --dry-run     # 只看命中，不发消息
    python -m app.jobs.followup               # 真发
服务运行时由 lifespan 起后台任务循环（FOLLOWUP_ENABLED / FOLLOWUP_INTERVAL_MINUTES）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
from collections.abc import Iterable
from datetime import datetime, timedelta

from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core import clock
from app.core.logger import get_logger
from app.db.base import SessionLocal
from app.db.models import (
    FollowupLog,
    FollowupScene,
    Logistics,
    Message,
    Order,
    Session as ChatSession,
    User,
)
from app.jobs import followup_guard as guard
# 静默时段工具已迁到闸门模块，这里重导出：配置中心校验话术/时段格式仍走 followup_job 门面。
from app.jobs.followup_guard import in_quiet_hours, parse_quiet_hours  # noqa: F401

log = get_logger("followup")

_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
PLACEHOLDER = _PLACEHOLDER          # 供接口层校验话术里用了哪些变量

# 每轮扫描按 id 游标分批读订单。之前是 `q.order_by(Order.id).all()`：时间窗/状态下推
# 做了，但仍然把命中的**全部**订单物化成 ORM 对象。订单表几万行时，每 5 分钟一轮就是
# 几万次对象构造 + 一份常驻内存的列表，而这批数据下一轮还要重建一次。
_ORDER_BATCH = 500


def render_template(tpl: str, ctx: dict) -> str:
    """替换 {变量}；没给值的占位符直接清空，绝不把 {nickname} 这种原文发给用户。"""
    if not tpl:
        return ""
    out = _PLACEHOLDER.sub(lambda m: str(ctx.get(m.group(1), "") or ""), tpl)
    return re.sub(r"[ \t]{2,}", " ", out).strip()


def is_due(scene: FollowupScene, order: Order, now: datetime) -> bool:
    """时机判定（不是防重复）：订单状态对不对、距离计时字段够不够 delay。

    `now` 必须是 aware UTC（`run()` 统一转换）。库里的 `paid_at` 是 naive，
    先按 `APP_TZ` 解释再转 UTC —— 两个不同时区语义的 naive 直接相减，
    在容器换时区后会整体偏几个小时，而且不会报错。
    """
    statuses = [s.strip() for s in (scene.trigger_status or "").split(",") if s.strip()]
    if statuses and order.status not in statuses:
        return False
    base = getattr(order, scene.time_field or "paid_at", None) or order.created_at
    if base is None:
        return False
    base_utc = clock.to_utc(base)
    if base_utc is None:
        return False
    return now >= base_utc + timedelta(minutes=max(0, scene.delay_minutes or 0))


def build_context(order: Order, user: User | None, lg: Logistics | None) -> dict:
    return {
        "nickname": (user.nickname or user.username) if user else "亲",
        "product": order.product_name,
        "order_id": order.order_id,
        "amount": f"{order.pay_amount:g}",
        "carrier": (lg.carrier if lg else "") or "国际物流",
        "tracking_no": (lg.tracking_no if lg else "") or "待更新",
        "eta": (lg.eta if lg else "") or "近期",
    }


def _session_for(db: Session, user_id: int) -> ChatSession:
    """给跟单找一条能写的会话。

    必须排除软删除的会话：删除动作会把 `updated_at` 刷成最新（模型上有 onupdate），
    这里按 updated_at 倒序取正好选中它 —— 消息写进一个列表里永远看不到的会话。
    """
    s = (db.query(ChatSession)
         .filter(ChatSession.user_id == user_id, ChatSession.deleted_at.is_(None))
         .order_by(ChatSession.updated_at.desc(), ChatSession.id.desc()).first())
    if s:
        return s
    s = ChatSession(channel="web", channel_user_id=str(user_id), user_id=user_id)
    db.add(s)
    db.commit()
    db.refresh(s)
    return s


def _fill_timezones(db: Session, users: dict[int, User],
                    orders: list[Order]) -> None:
    """给还没时区的客户按**收货地址**补一个，写回库。

    `User.timezone` 没有注册入口可以填（系统只有登录、没有注册），如果不管它，
    所有客户都会落到 `DEFAULT_USER_TIMEZONE`，等于时区改造白做。这里顺手补：
    订单地址本来就在手上，不额外查库，一轮扫描只多一次 commit。
    猜不准（多时区国家看不到州/省）就留空，继续用默认值 —— 宁可不猜也不猜错。
    """
    addr: dict[int, str] = {}
    for o in orders:
        if o.receiver_address and o.user_id not in addr:
            addr[o.user_id] = o.receiver_address
    changed = False
    for uid, u in users.items():
        if (u.timezone or "").strip():
            continue
        tz = clock.infer_timezone(address=addr.get(uid, ""), phone=u.phone or "")
        if tz:
            u.timezone = tz
            changed = True
            log.info("客户时区回填 user=%s tz=%s（依据收货地址）", uid, tz)
    if changed:
        db.commit()


def _scan_batch(db: Session, scenes: list[FollowupScene], orders: list[Order],
                now: datetime, dry_run: bool, out: list[dict]) -> None:
    """处理一批订单：到期判定 -> 批量取用户与物流 -> 逐条过四道闸并发消息。

    所有场景共用同一批订单；用户 / 物流一条 SQL 批量取，避免「每条命中各查一次」。
    """
    due: list[tuple[FollowupScene, Order]] = [
        (scene, order) for scene in scenes for order in orders if is_due(scene, order, now)
    ]
    if not due:
        return
    users = {u.id: u for u in db.query(User)
             .filter(User.id.in_({o.user_id for _, o in due})).all()}
    # 顺势把缺时区的客户补上：静默时段要靠它，不补就全落到默认时区
    _fill_timezones(db, users, [o for _, o in due])
    # 按 id 升序写进字典，后面的覆盖前面的 = 每个订单取最新一条物流
    lgs: dict[str, Logistics] = {}
    for row in (db.query(Logistics)
                .filter(Logistics.order_id.in_({o.order_id for _, o in due}))
                .order_by(Logistics.id)):
        lgs[row.order_id] = row

    for scene, order in due:
        item = {"scene": scene.code, "order_id": order.order_id, "user_id": order.user_id}
        user = users.get(order.user_id)

        # 渲染前的三道闸：台账 / 静默时段 / 每日上限。
        # 静默时段与日切都按**客户时区**算，所以要把 user 传进去（已在上面批量取好）。
        verdict = guard.check_before_send(db, scene, order, now, user)
        if verdict.reason == guard.Reason.ALREADY_SENT:
            continue                      # 终态：连 skipped 都不记，免得每轮刷屏
        if verdict.blocked:
            out.append(item | {"status": "skipped", "reason": verdict.reason,
                               "retryable": verdict.retryable})
            continue

        lg = lgs.get(order.order_id)
        content = render_template(scene.template, build_context(order, user, lg))
        if not content:
            out.append(item | {"status": "skipped", "reason": "empty_template",
                               "retryable": False})
            continue
        if dry_run:
            out.append(item | {"status": "dry_run", "content": content})
            continue

        # 第四道闸：定位到会话后才能判「人工接管中」
        sess = _session_for(db, order.user_id)
        verdict = guard.check_session(db, scene, order, now, sess)
        if verdict.blocked:
            out.append(item | {"status": "skipped", "reason": verdict.reason,
                               "retryable": verdict.retryable})
            continue

        msg = Message(session_id=sess.id, role="agent", content=content,
                      trace={"source": "followup", "scene": scene.code,
                             "order_id": order.order_id})
        db.add(msg)
        db.flush()
        db.add(FollowupLog(scene_id=scene.id, order_id=order.order_id,
                           user_id=order.user_id, session_id=sess.id,
                           message_id=msg.id, status="sent"))
        sess.updated_at = clock.to_app(now)
        try:
            db.commit()
        except IntegrityError:
            # 四道闸之外的最终防线：并发下另一进程刚发过（uq_followup_scene_order）。
            # 回滚这一条，别把整轮都带崩。
            db.rollback()
            continue
        out.append(item | {"status": "sent", "session_id": sess.id,
                           "message_id": msg.id, "content": content})
        log.info("followup sent scene=%s order=%s user=%s", scene.code, order.order_id, order.user_id)


def run(db: Session | None = None, *, now: datetime | None = None,
        dry_run: bool = False) -> list[dict]:
    """扫一轮。返回每个命中项的处置结果（sent / skipped / dry_run + 原因）。

    `now` 统一用 **aware UTC**：传 naive 会按 `APP_TZ` 解释后转 UTC（兼容测试与手工调用）。
    这一层只做一次转换，往下所有判断（到期 / 静默 / 日切）都拿到同一个时间点。

    订单按 id 游标分批读，每批处理完再取下一批：单轮的内存占用只有 `_ORDER_BATCH` 条，
    和订单总量无关。
    """
    own = db is None
    db = db or SessionLocal()
    now = clock.to_utc(now) or clock.now_utc()
    out: list[dict] = []
    try:
        scenes = db.query(FollowupScene).filter(FollowupScene.enabled.is_(True)).all()
        if not scenes:
            return out

        # 查询条件只建一次：状态与时间窗都下推，没过「计时字段 + delay」的订单
        # 本来就不可能到期，捞进来只为了在内存里判一次 False。
        # 各场景计数字段不同，取并集（OR）—— 只要对某个场景到期，就一定落在这个 OR 里。
        q = db.query(Order)
        # 状态粗筛：所有启用场景都不限状态时才不能筛（只要有一个不限制就得取全集）
        statuses = {st.strip() for sc in scenes
                    for st in (sc.trigger_status or "").split(",") if st.strip()}
        if statuses and all((sc.trigger_status or "").strip() for sc in scenes):
            q = q.filter(Order.status.in_(statuses))
        windows = []
        for sc in scenes:
            field = sc.time_field or "paid_at"
            if not hasattr(Order, field):
                continue
            cutoff = now - timedelta(minutes=max(0, sc.delay_minutes or 0))
            # 列里是 naive：比较前转回 APP_TZ 的 naive 值，语义与 is_due 完全一致
            windows.append(func.coalesce(getattr(Order, field), Order.created_at)
                           <= clock.to_app(cutoff))
        if windows:
            q = q.filter(or_(*windows))

        cursor = 0
        while True:
            batch = (q.filter(Order.id > cursor).order_by(Order.id)
                     .limit(_ORDER_BATCH).all())
            if not batch:
                break
            cursor = batch[-1].id
            _scan_batch(db, scenes, batch, now, dry_run, out)
            # 不满一批 = 已经取到表尾，不必再空查一次来确认结束
            if len(batch) < _ORDER_BATCH:
                break
    finally:
        if own:
            db.close()
    return out


async def loop() -> None:
    """后台常驻：启动后先等一会儿，之后每 `FOLLOWUP_INTERVAL_MINUTES` 扫一轮。"""
    await asyncio.sleep(max(0.0, settings.followup_startup_delay_seconds))
    while True:
        try:
            await asyncio.to_thread(run)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 跟单失败不能影响主服务
            log.exception("跟单任务失败")
        await asyncio.sleep(max(60.0, settings.followup_interval_minutes * 60))


def main(argv: Iterable[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m app.jobs.followup", description="智能跟单")
    p.add_argument("--dry-run", action="store_true", help="只输出命中项，不发消息")
    a = p.parse_args(list(argv) if argv is not None else None)
    print(json.dumps(run(dry_run=a.dry_run), ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
