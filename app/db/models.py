"""
ORM 模型。与 sql/mysql_schema.sql 一一对应。
表清单：user / session / message / intent_log / knowledge_doc / ticket /
        ticket_flow_log / tool_call_log / feedback / order / logistics
补充表：refund（Mock 退款进度）、agent_account（人工客服账号）
配置中心：product_profile / promo_policy / faq_item / followup_scene / followup_log / qa_flow
店铺身份：shop_profile（单行表 id=1，没有行就用 .env 默认值）
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    update,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _uuid() -> str:
    return uuid.uuid4().hex


def _now() -> datetime:
    """统一使用本地时间：此前用 UTC 会导致工单号与创建时间差 8 小时。

    现在这层缩进到 `clock`：`APP_TZ` 显式声明库内 naive 属于哪个时区，
    不再跟着服务器环境变量走（开发机 UTC+8 / 容器 UTC 会整体偏 8 小时）。
    """
    from app.core.clock import now_app

    return now_app()


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# 用户 / 会话 / 消息
# ---------------------------------------------------------------------------
class User(Base):
    __tablename__ = "user"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    nickname: Mapped[str] = mapped_column(String(64), default="")
    phone: Mapped[str] = mapped_column(String(20), default="")
    is_agent: Mapped[bool] = mapped_column(Boolean, default=False)
    # 令牌版本：签名进令牌里，登出时 +1 即可让该用户已签发的全部令牌立即失效
    token_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False, server_default="0")
    # 客户所在时区（IANA 名，如 America/Los_Angeles）。跟单的静默时段与每日上限按它算：
    # 跨境业务里"22:00 别打扰"必须是客户当地的 22:00，不是服务器的。
    # 空值表示没推断出来，读的时候回落 DEFAULT_USER_TIMEZONE。
    timezone: Mapped[str] = mapped_column(String(64), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    sessions: Mapped[list["Session"]] = relationship(back_populates="user")


class Session(Base):
    __tablename__ = "session"
    # 「我的历史会话」与跟单取会话都是 `WHERE user_id = ? AND deleted_at IS NULL`：
    # 没有这个复合索引时每次打开历史列表都是 session 全表扫（几万会话就肉眼可见地卡）。
    # 单列 user_id 不够用 —— 过滤条件里 deleted_at 永远同时在。
    # 第二条把排序列（last_message_id）也带上：列表按「最后一条消息」倒序，
    # 排序键不在索引里时 SQLite 仍要临时排序一次。
    __table_args__ = (
        Index("ix_session_user_deleted", "user_id", "deleted_at"),
        Index("ix_session_user_last", "user_id", "deleted_at", "last_message_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"), nullable=True)
    channel: Mapped[str] = mapped_column(String(16), default="web")  # web | miniapp | voice
    channel_user_id: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)  # open | human | closed
    unresolved_rounds: Mapped[int] = mapped_column(Integer, default=0)
    active_ticket_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 问答流游标：{"flow_id": int, "node_id": str, "expires": "2026-11-30T18:00:00"}
    # 存在会话上而不是进程内存里，多线程 + 多进程下才不会丢步骤。没在走流程时为 NULL。
    flow_state: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 客户删除会话 = 软删除：列表不再显示、链接打不开，但消息与工单回放保留
    # （客服追溯、对账、满意度统计都还要用），90 天归档任务照常把它清出主库。
    # 真删会让工作台的对话回放变成空白，属于不可逆的破坏性操作，不做。
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 匿名会话的访问凭证（sha256(token)，token 只在客户端本地）。
    # sid 以前是"拿到就能读、登录还能顺走"的裸 bearer token：截图、客服转发、?sid= 进日志
    # 都会永久泄露一整段包含地址/电话的对话。现在匿名会话必须同时持有它才能读或续聊。
    # 登录会话为空串 —— 归属由 user_id 判定，不需要第二把钥匙。
    claim_hash: Mapped[str] = mapped_column(String(64), default="", server_default="")
    # 最近一条消息的 id = 历史会话列表的排序键。
    # 以前是 `ORDER BY (SELECT MAX(id) FROM message WHERE session_id = session.id) DESC`：
    # 每个候选会话各算一次相关子查询，而且排序键是算出来的、走不了任何索引，
    # 会话上千后打开「历史会话」就是肉眼可见地慢。
    # 由文件末尾的 Message after_insert 事件自动维护 —— 不依赖各写入路径自己记得更新。
    last_message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    user: Mapped[User | None] = relationship(back_populates="sessions")
    messages: Mapped[list["Message"]] = relationship(
        back_populates="session", order_by="Message.id"
    )


class Message(Base):
    __tablename__ = "message"
    # /metrics 与巡检每 15s 统计「近一小时故障回答」，没索引就是每次全表扫 message：
    # 复合索引 (fault, created_at) 正好覆盖 `fault = 1 AND created_at >= since`。
    # 第二条给「近 24h 活跃会话数」用（COUNT(DISTINCT session_id) WHERE created_at >= ?）：
    # 把 session_id 也塞进索引，这个每 15 秒一次的统计就只读索引、不回表。
    __table_args__ = (
        Index("ix_message_fault_created", "fault", "created_at"),
        Index("ix_message_created_session", "created_at", "session_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # 索引必须有：load_history / 会话回放 / 前端 6s 轮询都按 session_id 过滤，否则每次都全表扫描
    session_id: Mapped[str] = mapped_column(String(32), ForeignKey("session.id"), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False)  # user | assistant | agent | system
    content: Mapped[str] = mapped_column(Text, default="")
    intent: Mapped[str] = mapped_column(String(32), default="")
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    trace: Mapped[dict] = mapped_column(JSON, default=dict)  # Agent 决策轨迹
    # 回答引用的知识来源（轻量版：index/title/source/collection，不含正文）。
    # 存一份而不是只塞进 trace：trace 被 /session 默认 defer 掉，轮询读不到，
    # 刷新后引用来源就消失了；而来源条要跟着消息一起回来。
    # 可空：用户消息、人工客服消息本来就没有来源，NULL 比空数组更诚实。
    sources: Mapped[list | None] = mapped_column(JSON, default=list)
    # 生成这条回答时用的追踪号：每条 AI 回答都写，用户点👎或遇到故障时能凭它报障。
    # 别只塞进 `trace` JSON —— `/session` 默认 defer(trace)（6 秒轮询不读大字段），
    # 只存 trace 的话刷新后用户就报不出号了。
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 这条回答是不是「服务端出错、被迫给兜底文案」产生的（系统繁忙 / 查询业务数据失败）。
    # 前端靠它决定追踪号要不要默认露出来：故障默认露，正常回答点👎才露。
    fault: Mapped[bool] = mapped_column(Boolean, default=False)
    ticket_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 客户随消息发来的图片（/uploads/xxx.jpg）。单独一列而不是塞进 content：
    # content 会进 LLM 上下文、会被 strip_markdown/脱敏处理、还决定气泡宽度，
    # 把 URL 混进去会让模型把地址当正文复述，也让「这条消息有没有图」判断不了。
    # 只存本服务上传接口发的 URL（schemas 里校验），不存外链。
    media_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now, index=True)

    session: Mapped["Session"] = relationship(back_populates="messages")


# ---------------------------------------------------------------------------
# 意图 / 知识 / 工具日志
# ---------------------------------------------------------------------------
class IntentLog(Base):
    __tablename__ = "intent_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(32), index=True)
    message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    text: Mapped[str] = mapped_column(Text)
    intent: Mapped[str] = mapped_column(String(32))
    confidence: Mapped[float] = mapped_column(Float)
    entities: Mapped[dict] = mapped_column(JSON, default=dict)
    method: Mapped[str] = mapped_column(String(16), default="llm")  # llm | rule | llm+rule
    # 归档任务按 created_at < cutoff 删冷数据：没有索引时每天全表扫这张只增不减的表
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now, index=True)


class KnowledgeDoc(Base):
    __tablename__ = "knowledge_doc"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    collection: Mapped[str] = mapped_column(String(32), nullable=False)  # faq | product | history
    source: Mapped[str] = mapped_column(String(32), default="upload")  # upload | seed | chat
    file_name: Mapped[str] = mapped_column(String(255), default="")
    file_type: Mapped[str] = mapped_column(String(16), default="")
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    content_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    status: Mapped[str] = mapped_column(String(16), default="active")  # active | deleted
    created_by: Mapped[str] = mapped_column(String(64), default="system")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class ToolCallLog(Base):
    __tablename__ = "tool_call_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(32), index=True)
    message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tool_name: Mapped[str] = mapped_column(String(64))
    arguments: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict | list | None] = mapped_column(JSON, nullable=True)
    success: Mapped[bool] = mapped_column(Boolean, default=True)
    error: Mapped[str] = mapped_column(Text, default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    # 同 IntentLog：归档按时间窗删除，缺索引就是全表扫
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now, index=True)


# ---------------------------------------------------------------------------
# 工单
# ---------------------------------------------------------------------------
class Ticket(Base):
    __tablename__ = "ticket"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_no: Mapped[str] = mapped_column(String(32), unique=True)
    session_id: Mapped[str] = mapped_column(String(32), index=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    subject: Mapped[str] = mapped_column(String(255), default="")
    intent: Mapped[str] = mapped_column(String(32), default="")
    reason: Mapped[str] = mapped_column(String(64), default="")  # 触发兜底的原因
    summary: Mapped[str] = mapped_column(Text, default="")  # 对话摘要
    entities: Mapped[dict] = mapped_column(JSON, default=dict)
    tool_results: Mapped[dict] = mapped_column(JSON, default=dict)
    risk_level: Mapped[str] = mapped_column(String(16), default="normal")  # normal | high
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # 状态机：pending(待分配) -> handling(处理中) -> confirming(待用户确认) -> closed(已关闭)
    priority: Mapped[str] = mapped_column(String(16), default="normal")  # low | normal | high | urgent
    assignee_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    solution: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    flows: Mapped[list["TicketFlowLog"]] = relationship(
        back_populates="ticket", order_by="TicketFlowLog.id"
    )


class TicketFlowLog(Base):
    __tablename__ = "ticket_flow_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("ticket.id"), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(32))  # create/assign/transfer/reply/confirm/close/reopen
    from_status: Mapped[str] = mapped_column(String(16), default="")
    to_status: Mapped[str] = mapped_column(String(16), default="")
    operator_id: Mapped[str] = mapped_column(String(32), default="system")
    operator_type: Mapped[str] = mapped_column(String(16), default="system")  # user | agent | system
    content: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    ticket: Mapped["Ticket"] = relationship(back_populates="flows")


# ---------------------------------------------------------------------------
# 反馈 / Mock 业务数据
# ---------------------------------------------------------------------------
class Feedback(Base):
    __tablename__ = "feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(32), index=True)
    message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ticket_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rating: Mapped[int] = mapped_column(Integer, default=5)  # 1-5
    comment: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class Order(Base):
    __tablename__ = "order"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    product_name: Mapped[str] = mapped_column(String(255))
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    pay_amount: Mapped[float] = mapped_column(Float, default=0.0)
    coupon_amount: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(32), default="paid")  # paid|shipped|delivered|completed|refunding|refunded|closed
    receiver: Mapped[str] = mapped_column(String(64), default="")
    receiver_phone: Mapped[str] = mapped_column(String(20), default="")
    receiver_address: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    shipped_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Logistics(Base):
    __tablename__ = "logistics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    carrier: Mapped[str] = mapped_column(String(64), default="")
    tracking_no: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(32), default="pending")  # pending|picked|in_transit|delivered
    current_node: Mapped[str] = mapped_column(String(128), default="")
    eta: Mapped[str] = mapped_column(String(32), default="")
    traces: Mapped[list] = mapped_column(JSON, default=list)  # [{time, node, desc}]
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class Refund(Base):
    __tablename__ = "refund"
    # 一个订单只允许一条退款记录：并发下 check-then-act 挡不住重复退款，靠唯一约束兜底。
    # 声明在模型里，create_all 建新库时才会带上（此前只在 init_db 的 DDL 与 mysql_schema.sql 里）。
    __table_args__ = (UniqueConstraint("order_id", name="uq_refund_order"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    refund_id: Mapped[str] = mapped_column(String(32), unique=True, default=lambda: "RF" + _uuid()[:10].upper())
    order_id: Mapped[str] = mapped_column(String(32), index=True)
    user_id: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(128))
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(32), default="applied")  # applied|approved|rejected|refunded
    progress: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class AgentAccount(Base):
    __tablename__ = "agent_account"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64))
    account: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(128))
    group: Mapped[str] = mapped_column(String(32), default="售后组")
    is_online: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


# ---------------------------------------------------------------------------
# 店铺侧：关注 / 购物车 / 浏览记录（客户页右栏，账号级持久化）
# ---------------------------------------------------------------------------
class Favorite(Base):
    __tablename__ = "favorite"
    __table_args__ = (UniqueConstraint("user_id", "product_id", name="uq_fav_user_product"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), nullable=False, index=True)
    product_id: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class CartItem(Base):
    __tablename__ = "cart_item"
    __table_args__ = (UniqueConstraint("user_id", "product_id", name="uq_cart_user_product"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), nullable=False, index=True)
    product_id: Mapped[str] = mapped_column(String(32), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class BrowseLog(Base):
    """浏览记录：同一商品只保留最近一次（幂等 upsert），避免无限增长。"""

    __tablename__ = "browse_log"
    __table_args__ = (UniqueConstraint("user_id", "product_id", name="uq_browse_user_product"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), nullable=False, index=True)
    product_id: Mapped[str] = mapped_column(String(32), nullable=False)
    viewed_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


# ---------------------------------------------------------------------------
# 配置中心：跨境店小蜜参数配置（商品 / 活动 / FAQ / 跟单场景 / 问答流）
# 这些表本身不参与对话，它们通过两种方式生效：
#   1. 商品 / 活动 / FAQ 保存后可「同步知识库」，落成 faq|product 集合的向量，RAG 直接检索；
#   2. 跟单场景由 app/jobs/followup.py 定时扫订单，防重复判定在 app/jobs/followup_guard.py，
#      四道闸全过才往会话里写一条 agent 消息；
#   3. 问答流由 app/agent/nodes/flow.py 在意图识别之前命中，走固定话术。
# ---------------------------------------------------------------------------
class ProductProfile(Base):
    """商品档案：新品参数、卖点、图文素材。"""

    __tablename__ = "product_profile"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)  # 与订单/前端 product_id 对齐
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str] = mapped_column(String(64), default="")
    price: Mapped[float] = mapped_column(Float, default=0.0)
    specs: Mapped[dict] = mapped_column(JSON, default=dict)              # {"容量": "5L", "功率": "25W"}
    selling_points: Mapped[list] = mapped_column(JSON, default=list)     # ["静音 28dB", "上加水"]
    media_assets: Mapped[list] = mapped_column(JSON, default=list)       # [{"type":"image","url":"","caption":""}]
    status: Mapped[str] = mapped_column(String(16), default="online")    # online | offline | draft
    listed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    kb_doc_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 已同步的知识库文档
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class PromoPolicy(Base):
    """活动政策：满减、价保、券、时限。"""

    __tablename__ = "promo_policy"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    channel: Mapped[str] = mapped_column(String(32), default="全渠道")
    benefit: Mapped[str] = mapped_column(String(255), default="")        # 一句话力度，如「满 300 减 50」
    rule_text: Mapped[str] = mapped_column(Text, default="")             # 完整规则（含例外）
    start_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    end_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="active")    # active | paused
    kb_doc_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class FaqItem(Base):
    """常见问答：一条一条维护，可按关键词命中、也可整批同步知识库。"""

    __tablename__ = "faq_item"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    question: Mapped[str] = mapped_column(String(255), nullable=False)
    answer: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(String(64), default="通用")
    scene: Mapped[str] = mapped_column(String(16), default="售前")        # 售前|售中|售后
    keywords: Mapped[list] = mapped_column(JSON, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    hits: Mapped[int] = mapped_column(Integer, default=0)
    kb_doc_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class FollowupScene(Base):
    """跟单场景：催付 / 发货关怀 / 售后安抚。

    触发条件 = 订单状态 in trigger_status 且 now - time_field >= delay_minutes。
    一个场景对同一订单只发一次（followup_log 唯一约束兜底）。
    """

    __tablename__ = "followup_scene"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)  # urge_pay|ship_care|after_sale
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    trigger_status: Mapped[str] = mapped_column(String(64), default="")   # 逗号分隔，空=不限制
    time_field: Mapped[str] = mapped_column(String(16), default="paid_at")  # created_at|paid_at|shipped_at
    delay_minutes: Mapped[int] = mapped_column(Integer, default=0)
    template: Mapped[str] = mapped_column(Text, default="")               # 支持 {nickname} 等变量
    quiet_hours: Mapped[str] = mapped_column(String(32), default="22:00-08:00")
    user_daily_cap: Mapped[int] = mapped_column(Integer, default=1)       # 同一用户每天最多几条（<=0 不限）
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class FollowupLog(Base):
    """跟单发送台账：唯一约束保证「一单一场景只发一次」，重跑不会重复打扰用户。"""

    __tablename__ = "followup_log"
    __table_args__ = (UniqueConstraint("scene_id", "order_id", name="uq_followup_scene_order"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scene_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    order_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    session_id: Mapped[str] = mapped_column(String(32), default="")
    message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="sent")       # sent | skipped
    reason: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class QaFlow(Base):
    """问答流：关键词触发 → 固定话术树（say / ask+options / end）。

    nodes 是一个 JSON 数组，第一个节点即入口：
      [{"id":"n1","type":"say","text":"..."},
       {"id":"n2","type":"ask","text":"请选择","options":[{"label":"退货","next":"n3"}]},
       {"id":"n3","type":"end","text":"..."}]
    """

    __tablename__ = "qa_flow"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    trigger_keywords: Mapped[list] = mapped_column(JSON, default=list)
    nodes: Mapped[list] = mapped_column(JSON, default=list)
    fallback_text: Mapped[str] = mapped_column(Text, default="")         # 选项没对上时的提示
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    priority: Mapped[int] = mapped_column(Integer, default=0)            # 越大越优先
    hits: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class ShopProfile(Base):
    """店铺对外身份（客户页顶栏）：单行表，`id` 固定 1。

    没有这一行就表示「用 .env 默认值」，配置中心的「恢复默认」就是删这一行——
    回滚比记住原来的值更可靠。
    只放纯展示口径。计价币种**不在**这张表里：它决定所有金额格式化与导出文本
    （`app/core/money.py`），属部署级配置，改一次重启生效，免得多进程各持一份。
    """

    __tablename__ = "shop_profile"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)      # 恒为 1
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    rating: Mapped[float | None] = mapped_column(Float, nullable=True)   # NULL = 不显示评分
    badge: Mapped[str] = mapped_column(String(32), default="")           # "" = 不显示标签
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


# ---------------------------------------------------------------------------
# 会话排序键：消息落库时自动维护 session.last_message_id
# ---------------------------------------------------------------------------
@event.listens_for(Message, "after_insert")
def _touch_session_last_message(_mapper, connection, target: Message) -> None:
    """每条消息 INSERT 之后，把所属会话的 last_message_id 推到这条消息上。

    为什么用 mapper 事件而不是在每个写入点手写一行：写消息的路径有五条（客户消息、
    AI 回答、人工回复、跟单话术、脚本/测试），漏改一处，那个会话就永远排在列表底部，
    而且不会报错 —— 只有用户发现"刚才聊的会话跑最后去了"。

    走同一个 connection、同一个事务：和 INSERT 一起提交或一起回滚，不会出现
    「消息没落库但排序键更新了」的错位。
    """
    if target.id is None or not target.session_id:
        return
    connection.execute(
        update(Session)
        .where(Session.id == target.session_id)
        .values(last_message_id=target.id)
    )
