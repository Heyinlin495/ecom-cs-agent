"""
SQLite 建表 + Mock 数据（幂等：重复执行不会重复插入）。
MySQL 用户可直接执行 sql/mysql_schema.sql 与 sql/mysql_seed.sql，效果一致。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.core.clock import now_app
from app.db.base import engine, ensure_dirs
from app.db.models import (
    AgentAccount,
    Base,
    BrowseLog,
    CartItem,
    FaqItem,
    Favorite,
    FollowupScene,
    Logistics,
    Order,
    ProductProfile,
    PromoPolicy,
    QaFlow,
    User,
)
from app.db.seed_data import FAQS, FLOWS, PRODUCTS, PROMOS, SCENES, relative_window

# 老库补索引：create_all 只建缺失的表，不会给已有表加索引，所以这里显式补一次（幂等）。
# 索引名与 SQLAlchemy 默认命名一致，新库上执行是 no-op。
_EXTRA_SQLITE_INDEXES = (
    "CREATE INDEX IF NOT EXISTS ix_message_session_id ON message (session_id)",
    'CREATE INDEX IF NOT EXISTS ix_order_user_id ON "order" (user_id)',
    "CREATE INDEX IF NOT EXISTS ix_ticket_user_id ON ticket (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_knowledge_doc_content_hash ON knowledge_doc (content_hash)",
    # /metrics 与巡检按时间窗统计故障回答：没有索引时每次抓取都全表扫 message
    "CREATE INDEX IF NOT EXISTS ix_message_created_at ON message (created_at)",
    "CREATE INDEX IF NOT EXISTS ix_message_fault_created ON message (fault, created_at)",
    # 会话状态（工单流转会改它；活跃会话统计已改走 message.created_at）
    "CREATE INDEX IF NOT EXISTS ix_session_status ON session (status)",
    # 「我的历史会话」/ 清空会话 / 跟单取会话：WHERE user_id AND deleted_at IS NULL。
    # 缺这条时每次打开历史列表都是 session 全表扫。
    "CREATE INDEX IF NOT EXISTS ix_session_user_deleted ON session (user_id, deleted_at)",
    # 历史列表按 last_message_id 倒序：把排序列也放进索引，ORDER BY 不再临时排序
    "CREATE INDEX IF NOT EXISTS ix_session_user_last ON session (user_id, deleted_at, last_message_id)",
    # 归档按 created_at < cutoff 删冷数据（这两张表只增不减，没索引就是每天全表扫）
    "CREATE INDEX IF NOT EXISTS ix_intent_log_created_at ON intent_log (created_at)",
    "CREATE INDEX IF NOT EXISTS ix_tool_call_log_created_at ON tool_call_log (created_at)",
    # /metrics 的「近 24h 活跃会话数」：COUNT(DISTINCT session_id) 只读索引不回表
    "CREATE INDEX IF NOT EXISTS ix_message_created_session ON message (created_at, session_id)",
    # 一个订单只允许一条退款记录：check-then-act 在并发下挡不住重复退款，交给唯一索引兜底
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_refund_order ON refund (order_id)",
)


def _ensure_indexes() -> None:
    if not engine.url.drivername.startswith("sqlite"):
        return  # MySQL 侧由 sql/mysql_schema.sql 定义索引
    from sqlalchemy import text

    with engine.begin() as conn:
        for ddl in _EXTRA_SQLITE_INDEXES:
            try:
                conn.execute(text(ddl))
            except Exception as e:  # noqa: BLE001
                # 唯一索引在历史脏数据（已存在重复退款）下会建失败，不能因此阻塞启动
                print(f"[init_db] 索引创建失败（可忽略）: {ddl} -> {e}")


# 老库补列：create_all 只建缺失的表，不会给已有表加字段。
_EXTRA_SQLITE_COLUMNS = (
    # 令牌版本（登出即吊销该用户全部令牌）
    ("user", "token_version", "INTEGER NOT NULL DEFAULT 0"),
    # 问答流游标（多步问答进行到哪一节点）
    ("session", "flow_state", "JSON"),
    # 回答引用来源（轻量 JSON，前端来源条刷新后要还在）
    ("message", "sources", "JSON"),
    # 生成回答时的追踪号（每条 AI 回答都有，点👎/故障时可报障）
    ("message", "trace_id", "VARCHAR(32)"),
    # 故障兜底标记（决定追踪号要不要默认显示）
    ("message", "fault", "BOOLEAN NOT NULL DEFAULT 0"),
    # 会话软删除时间（客户删除历史会话；消息与工单回放保留，主库由归档任务回收）
    ("session", "deleted_at", "DATETIME"),
    # 客户所在时区（跟单的静默时段 / 每日上限按客户当地算；空值回落默认时区）
    ("user", "timezone", "VARCHAR(64) NOT NULL DEFAULT ''"),
    # 匿名会话访问凭证（sha256）。存量行为空 → 校验 fail-closed，客户端会重开会话
    ("session", "claim_hash", "VARCHAR(64) NOT NULL DEFAULT ''"),
    # 历史会话列表的排序键（最近一条消息 id），老库补上后回填一次
    ("session", "last_message_id", "INTEGER"),
    # 客户随消息发来的图片（/uploads/xxx.jpg）；只存本服务上传接口的 URL
    ("message", "media_url", "VARCHAR(255)"),
)


def _ensure_columns() -> None:
    if not engine.url.drivername.startswith("sqlite"):
        return  # MySQL 侧由 sql/mysql_schema.sql 定义字段
    from sqlalchemy import text

    with engine.begin() as conn:
        for table, col, ddl in _EXTRA_SQLITE_COLUMNS:
            try:
                existing = {r[1] for r in conn.execute(text(f"PRAGMA table_info({table})"))}
                if col in existing:
                    continue
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))
                # 老库里 trace_id 非空的行都是「故障兜底」时期写进去的，补上标记
                if (table, col) == ("message", "fault"):
                    conn.execute(text("UPDATE message SET fault = 1 WHERE trace_id IS NOT NULL"))
                elif (table, col) == ("session", "last_message_id"):
                    # 排序键只回填一次（列刚加上时）：用该会话现有消息里的最大 id
                    conn.execute(text(
                        "UPDATE session SET last_message_id = "
                        "(SELECT MAX(id) FROM message WHERE message.session_id = session.id)"
                    ))
            except Exception as e:  # noqa: BLE001
                print(f"[init_db] 补列失败（可忽略）: {table}.{col} -> {e}")

def _stamp_alembic() -> None:
    """给"用 create_all 建出来的库"补一个 alembic head 标记。

    开发/演示默认走 create_all，库里有表但没有 alembic_version。不补标记的话，
    以后有人执行 `alembic upgrade head` 会直接撞 "table already exists"。
    生产库由 alembic 建表，这里什么也不做。
    """
    try:
        from alembic import command
        from alembic.config import Config
        from sqlalchemy import inspect

        from app.core.config import ROOT_DIR

        if "alembic_version" in inspect(engine).get_table_names():
            return
        cfg = Config(str(ROOT_DIR / "alembic.ini"))
        cfg.set_main_option("script_location", str(ROOT_DIR / "migrations"))
        command.stamp(cfg, "head")
    except Exception as e:  # noqa: BLE001  没有 alembic / 迁移目录缺失时不应阻塞启动
        print(f"[init_db] 标记迁移版本失败（可忽略）: {e}")


USERS = [
    # id, username, password, nickname, phone, is_agent, timezone
    # 时区按「收货地」给：跟单的静默时段是发给收件人的，不是发给账号注册地的。
    (1, "alice", "123456", "Alice", "13800000001", False, "America/Los_Angeles"),
    (2, "bob", "123456", "Bob", "13900000002", False, "Europe/Berlin"),
    (3, "carol", "123456", "Carol", "13700000003", False, ""),
    (4, "agent01", "agent123", "客服小美", "", True, ""),
    (5, "agent02", "agent123", "客服小王", "", True, ""),
]


def _h(pwd: str) -> str:
    from app.core.auth import hash_password

    return hash_password(pwd)


def _seed_users(db: Session) -> None:
    db.add_all([
        User(id=i, username=u, password_hash=_h(p), nickname=n, phone=ph,
             is_agent=a, timezone=tz)
        for (i, u, p, n, ph, a, tz) in USERS
    ])


def _seed_orders(db: Session, now: datetime, only_missing: bool = False,
                 refresh: bool = False) -> None:
    # 跨境演示数据：收货方在美国 / 德国，电话用当地号码。
    # 必须和 seed_data 的政策口径（美国仓 / 德国仓 / 深圳直发、$99 免运）对齐 ——
    # 之前这里是「湖南 / 深圳 + 顺丰中通」，知识库讲 DDP、工具算人民币包邮，
    # 同一句「我的包裹到哪了」会同时得到两套互相矛盾的世界观。
    addr_us = "1420 Market St, Apt 5B, San Francisco, CA 94103, USA"
    addr_de = "Torstraße 88, 10119 Berlin, Germany"
    orders = [
        Order(order_id="SO20261101001", user_id=1, product_name="星空气氛加湿器", quantity=1,
              pay_amount=199.0, coupon_amount=0.0, status="shipped",
              receiver="李雷", receiver_phone="+1 415 555 0132", receiver_address=addr_us,
              created_at=now - timedelta(days=4), paid_at=now - timedelta(days=4),
              shipped_at=now - timedelta(days=2)),
        Order(order_id="SO20261101002", user_id=1, product_name="轻量折叠无人机", quantity=1,
              pay_amount=1299.0, coupon_amount=100.0, status="delivered",
              receiver="李雷", receiver_phone="+1 415 555 0132", receiver_address=addr_us,
              created_at=now - timedelta(days=6), paid_at=now - timedelta(days=6),
              shipped_at=now - timedelta(days=5)),
        Order(order_id="SO20261102003", user_id=2, product_name="天然乳胶枕（升级款）", quantity=2,
              pay_amount=276.0, coupon_amount=0.0, status="paid",
              receiver="韩梅梅", receiver_phone="+49 30 555 0198", receiver_address=addr_de,
              created_at=now - timedelta(days=1), paid_at=now - timedelta(days=1)),
        Order(order_id="SO20261102004", user_id=1, product_name="USB-C 65W 氮化镓充电器", quantity=1,
              pay_amount=129.0, coupon_amount=0.0, status="paid",
              receiver="李雷", receiver_phone="+1 415 555 0132", receiver_address=addr_us,
              created_at=now - timedelta(hours=10), paid_at=now - timedelta(hours=10)),
        Order(order_id="SO20241026005", user_id=1, product_name="蓝牙触控键盘 K380", quantity=1,
              pay_amount=199.0, coupon_amount=0.0, status="completed",
              receiver="李雷", receiver_phone="+1 415 555 0132", receiver_address=addr_us,
              created_at=now - timedelta(days=30), paid_at=now - timedelta(days=30),
              shipped_at=now - timedelta(days=29)),
        Order(order_id="SO20261105006", user_id=1, product_name="天然乳胶枕（升级款）", quantity=1,
              pay_amount=276.0, coupon_amount=20.0, status="delivered",
              receiver="李雷", receiver_phone="+1 415 555 0132", receiver_address=addr_us,
              created_at=now - timedelta(days=12), paid_at=now - timedelta(days=12),
              shipped_at=now - timedelta(days=11)),
        Order(order_id="SO20261106007", user_id=1, product_name="星空气氛加湿器", quantity=2,
              pay_amount=358.0, coupon_amount=40.0, status="paid",
              receiver="李雷", receiver_phone="+1 415 555 0132", receiver_address=addr_us,
              created_at=now - timedelta(hours=3), paid_at=now - timedelta(hours=3)),
        Order(order_id="SO20261101008", user_id=2, product_name="USB-C 65W 氮化镓充电器", quantity=1,
              pay_amount=89.0, coupon_amount=0.0, status="shipped",
              receiver="韩梅梅", receiver_phone="+49 30 555 0198", receiver_address=addr_de,
              created_at=now - timedelta(days=3), paid_at=now - timedelta(days=3),
              shipped_at=now - timedelta(days=2)),
    ]
    if refresh:
        # 收货信息口径换过（国内地址 → 美国/德国），老库的已有单要跟着更新，
        # 否则物流显示 DHL、订单详情还写着「湖南省长沙市」
        for row in orders:
            cur = db.query(Order).filter(Order.order_id == row.order_id).first()
            if not cur:
                db.add(row)
                continue
            cur.receiver = row.receiver
            cur.receiver_phone = row.receiver_phone
            cur.receiver_address = row.receiver_address
        return
    if only_missing:
        existed = {oid for (oid,) in db.query(Order.order_id).all()}
        orders = [o for o in orders if o.order_id not in existed]
    db.add_all(orders)


def _t(now: datetime, **kw) -> str:
    return (now - timedelta(**kw)).strftime("%m-%d %H:%M")


def _seed_logistics(db: Session, now: datetime, refresh: bool = False) -> None:
    """三条物流覆盖三种发货方式：深圳直发（要清关）、美国仓、德国仓。

    承运商与单号都按真实格式写：云途 `YT` + 13 位、FedEx 12 位数字、
    DHL Express 10 位数字 —— 客户拿去官网查得到，演示时不会被当场拆穿。
    `refresh=True` 时覆盖已存在行的文案：老库升级后也能立刻看到跨境口径。
    """
    rows = [
        # 深圳直发：跨境链路带出口清关与干线，客户最常问的就是这段为什么停更
        Logistics(
            order_id="SO20261101001", carrier="云途物流", tracking_no="YT2612345678901",
            status="in_transit", current_node="出口清关完成，等待国际航班",
            eta="预计 5-8 个工作日送达",
            traces=[
                {"time": _t(now, days=2, hours=3), "node": "已出库", "desc": "深圳仓已完成打包并交运"},
                {"time": _t(now, days=1), "node": "出口清关", "desc": "深圳海关放行，等待国际航班"},
                {"time": _t(now, hours=6), "node": "国际干线", "desc": "已交航，预计 3 天后到达美国口岸"},
            ],
        ),
        # 美国仓发货：美国境内派送，没有清关环节
        Logistics(
            order_id="SO20261101002", carrier="FedEx", tracking_no="789123456789",
            status="delivered", current_node="已签收", eta="已送达",
            traces=[
                {"time": _t(now, days=6), "node": "已揽收", "desc": "已从加州仓发出"},
                {"time": _t(now, days=5), "node": "运输中", "desc": "到达 Oakland 分拨中心"},
                {"time": _t(now, days=4), "node": "已签收", "desc": "Front desk 代收"},
            ],
        ),
        # 德国仓发货：欧盟境内派送，DHL 单号为 10 位数字
        Logistics(
            order_id="SO20261102004", carrier="DHL Express", tracking_no="4812345678",
            status="picked", current_node="已揽收", eta="预计 2-3 个工作日送达",
            traces=[{"time": _t(now, hours=10), "node": "已揽收",
                     "desc": "已从柏林仓取件，等待分拨"}],
        ),
    ]
    if refresh:
        # 老库：按单号覆盖演示文案（承运商/单号/节点都换过口径，不能只补缺）
        for row in rows:
            cur = db.query(Logistics).filter(Logistics.order_id == row.order_id).first()
            if not cur:
                db.add(row)
                continue
            cur.carrier = row.carrier
            cur.tracking_no = row.tracking_no
            cur.status = row.status
            cur.current_node = row.current_node
            cur.eta = row.eta
            cur.traces = row.traces          # 整体赋值：JSON 列原地改不入脏
        return
    db.add_all(rows)


def _seed_shop(db: Session, now: datetime) -> None:
    """关注 / 购物车 / 浏览记录的演示数据（按 用户+商品 幂等，老库也会补上）。"""
    favs = [(1, "pillow"), (1, "humidifier"), (2, "drone")]
    cart = [(1, "charger", 1), (1, "pillow", 1), (2, "drone", 1)]
    browse = [(1, "drone", 30), (1, "pillow", 90), (1, "charger", 150), (2, "pillow", 60)]

    have_f = {(u, p) for (u, p) in db.query(Favorite.user_id, Favorite.product_id).all()}
    for u, p in favs:
        if (u, p) not in have_f:
            db.add(Favorite(user_id=u, product_id=p, created_at=now))

    have_c = {(u, p) for (u, p) in db.query(CartItem.user_id, CartItem.product_id).all()}
    for u, p, q in cart:
        if (u, p) not in have_c:
            db.add(CartItem(user_id=u, product_id=p, quantity=q, updated_at=now))

    have_b = {(u, p) for (u, p) in db.query(BrowseLog.user_id, BrowseLog.product_id).all()}
    for u, p, mins in browse:
        if (u, p) not in have_b:
            db.add(BrowseLog(user_id=u, product_id=p, viewed_at=now - timedelta(minutes=mins)))


def _seed_agents(db: Session) -> None:
    db.add_all([
        AgentAccount(id=1, name="客服小美", account="agent01", password_hash=_h("agent123"), group="售后组"),
        AgentAccount(id=2, name="客服小王", account="agent02", password_hash=_h("agent123"), group="物流组"),
    ])


def _seed_config(db: Session, now: datetime) -> None:
    """配置中心演示数据（商品/活动/FAQ/跟单场景/问答流），全部按业务键幂等。

    只补缺、不覆盖：运营在配置中心改过的价格与话术，不该被下次启动重置。
    要刷新已有行，用 `python scripts/seed_config.py --force`。
    数据本身在 `app/db/seed_data.py`，脚本与启动共用同一份。
    """
    have_p = {c for (c,) in db.query(ProductProfile.code).all()}
    for p in PRODUCTS:
        if p["code"] in have_p:
            continue
        row = {k: v for k, v in p.items() if k != "status"}
        db.add(ProductProfile(**row, status=p.get("status", "online"),
                              listed_at=now - timedelta(days=20), created_at=now, updated_at=now))

    have_pr = {t for (t,) in db.query(PromoPolicy.title).all()}
    for pr in PROMOS:
        if pr["title"] in have_pr:
            continue
        start, end = relative_window(pr.get("window"), now)
        row = {k: v for k, v in pr.items() if k not in ("window", "status")}
        db.add(PromoPolicy(**row, status=pr.get("status", "active"),
                           start_at=start, end_at=end, created_at=now, updated_at=now))

    have_f = {q for (q,) in db.query(FaqItem.question).all()}
    for f in FAQS:
        if f["question"] not in have_f:
            db.add(FaqItem(**f, enabled=True, hits=0, created_at=now, updated_at=now))

    have_s = {c for (c,) in db.query(FollowupScene.code).all()}
    for s in SCENES:
        if s["code"] not in have_s:
            db.add(FollowupScene(**s, user_daily_cap=1, enabled=True, created_at=now, updated_at=now))

    have_fl = {c for (c,) in db.query(QaFlow.code).all()}
    for fl in FLOWS:
        if fl["code"] not in have_fl:
            db.add(QaFlow(**fl, enabled=True, hits=0, created_at=now, updated_at=now))


def init_db(seed: bool = True) -> None:
    """建表；seed=True 且库为空时写入 Mock 数据。"""
    ensure_dirs()
    Base.metadata.create_all(engine)
    # 先补列、再补索引：ix_session_user_last 依赖 last_message_id，顺序反了会建失败，
    # 而失败被 try/except 吞掉后只留一行 print —— 索引就静默地永远不存在了。
    _ensure_columns()
    _ensure_indexes()
    _stamp_alembic()
    if not seed:
        return
    with Session(engine) as db:
        if db.query(User).count() > 0:
            # 老库：补齐后来新增的演示数据（订单按单号、关注/购物车/浏览按 用户+商品 幂等）
            now = now_app()
            _seed_orders(db, now, refresh=True)
            _seed_logistics(db, now, refresh=True)   # 承运商口径换过，老库要跟着更新
            _seed_shop(db, now)
            _seed_config(db, now)
            db.commit()
            return
        now = now_app()
        _seed_users(db)
        _seed_orders(db, now)
        _seed_logistics(db, now)
        _seed_agents(db)
        _seed_shop(db, now)
        _seed_config(db, now)
        db.commit()


if __name__ == "__main__":
    init_db()
    print("数据库初始化完成")
