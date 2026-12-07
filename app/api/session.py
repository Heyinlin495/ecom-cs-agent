"""GET /session/{id}：会话历史（可选决策轨迹）。

两类调用方的负载差别很大：
- 前端轮询（每 6 秒）：只要新消息的 id / role / content，**不需要**决策轨迹；
- 调试与复盘：才需要每条消息的 trace。

所以 trace 默认不返回（`include_trace=1` 才取），同时用 `defer` 让 SQL 不读这个 JSON 大字段。
响应里顺带给出当前工单摘要，前端轮询不必再额外请求一次 `/ticket`。

翻页：`since_id` 向后增量（轮询），`before_id` 向前翻更早的历史（长会话回看）。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func
from sqlalchemy.orm import Session, defer

from app.api.deps import claim_token
from app.core import claim as claim_mod
from app.core.auth import get_current_user, get_optional_user
from app.core.clock import now_app
from app.core.exceptions import BizError, ForbiddenError, NotFoundError
from app.core.logger import get_logger
from app.db.base import get_db
from app.db.models import Feedback, Message, Session as ChatSession, Ticket, User
from app.dispatcher.session_manager import authorize_session, rotate_claim
from app.ticket.machine import ACTIVE_STATUSES
from app.ticket.service import TicketService

router = APIRouter(tags=["会话"])
log = get_logger("session")


@router.get("/sessions", summary="我的历史会话（登录用户，最近有消息的在前）")
def list_sessions(limit: int = Query(default=20, ge=1, le=100),
                  offset: int = Query(default=0, ge=0),
                  db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """客户页「历史会话」入口。

    排序按 `session.last_message_id`（最后一条消息的 id），不是 `session.updated_at`：
    后者只在跟单、工单流转时被动更新，普通对话根本不会碰它 —— 用它排会得到「按创建时间」
    的顺序，用户昨天聊到一半、今天接着聊的会话会沉到底下。
    这一列由 `Message` 的 after_insert 事件自动维护（models.py 末尾），排序时能直接走
    `ix_session_user_last`；以前用 `ORDER BY (SELECT MAX(id) ...)`，每个候选会话各算一次
    相关子查询，几千个会话就是几千次索引查找 + 一次全量排序。

    匿名会话不在这里：没有身份就没法「列出属于我的」，只能靠本地保存的 sid 找回。
    已删除（软删）的会话也不再出现 —— 客户点了删除就该彻底看不见。
    """
    alive = (ChatSession.user_id == user.id, ChatSession.deleted_at.is_(None))
    total = db.query(ChatSession).filter(*alive).count()
    rows = (db.query(ChatSession)
            .filter(*alive)
            # NULL（还没有任何消息）在 DESC 下自然排在最后
            .order_by(ChatSession.last_message_id.desc(), ChatSession.id.desc())
            .offset(offset).limit(limit).all())
    if not rows:
        return {"total": total, "items": []}

    mids = [s.last_message_id for s in rows if s.last_message_id]
    last = {m.id: m for m in db.query(Message).filter(Message.id.in_(mids)).all()} if mids else {}
    counts = dict(db.query(Message.session_id, func.count(Message.id))
                  .filter(Message.session_id.in_([s.id for s in rows]))
                  .group_by(Message.session_id).all())

    items = []
    for s in rows:
        m = last.get(s.last_message_id)
        items.append({
            "session_id": s.id,
            "status": s.status,
            "active_ticket_id": s.active_ticket_id,
            # 用最后一条消息的时间，而不是会话行上的 updated_at（它常年不动）
            "last_at": m.created_at.strftime("%Y-%m-%d %H:%M") if m and m.created_at else "",
            "message_count": counts.get(s.id, 0),
            "preview": (m.content or "").replace("\n", " ").strip()[:60] if m else "",
            "last_role": m.role if m else "",
        })
    return {"total": total, "items": items}


@router.delete("/sessions", summary="清空我的历史会话（软删除；可先逐个取消进行中的工单）")
def delete_all_sessions(cancel_tickets: bool = Query(
                            default=False,
                            description="先按工单先后逐个取消进行中的工单，再清空全部（彻底清空）"),
                        db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """一键清空当前用户的全部历史会话。

    两个刻意的取舍：

    1. **尽力而为，不整体失败**。逐条删除时遇到进行中的工单会 409，但批量场景下
       让「因为 1 个会话挂着工单，另外 29 个也不能清」很难解释。所以这里跳过并返回清单，
       前端提示「N 个已清空，M 个有进行中工单已保留」——客户想清得彻底，就用 `cancel_tickets=1`。
    2. **活跃工单一次查完**。逐会话调 `active_of_session()` 在有几百个会话时就是几百次往返，
       客户点一下要等好几秒；这里用一次 `IN` 查询建 session_id → ticket 的映射。

    `cancel_tickets=1` 是「彻底清空」：**按工单 id 正序逐个走状态机取消**，再清空会话。
    刻意不用一条 SQL 批量 UPDATE 状态 —— 每张单都要留下自己的流转记录（谁、什么时候、
    为什么撤的单），客服侧才追得出来。某一张取消失败（比如刚好被客服关掉了）不影响其余，
    失败的会话会原样保留并回传给前端。

    和单条删除一样是软删除：消息与工单回放留给客服追溯，主库空间交给归档任务。
    """
    ids = [r[0] for r in db.query(ChatSession.id).filter(
        ChatSession.user_id == user.id, ChatSession.deleted_at.is_(None)).all()]
    if not ids:
        return {"deleted": 0, "skipped": 0, "skipped_session_ids": [], "kept_tickets": [],
                "cancelled": [], "cancel_failed": []}

    def _active_tickets() -> list[Ticket]:
        return (db.query(Ticket)
                .filter(Ticket.session_id.in_(ids), Ticket.status.in_(ACTIVE_STATUSES))
                .order_by(Ticket.id).all())

    cancelled: list[dict] = []
    cancel_failed: list[dict] = []
    if cancel_tickets:
        svc = TicketService(db)
        # 先建的先撤：和客户自己一张张点「取消工单」的顺序一致，流转记录也按这个顺序排
        for t in _active_tickets():
            # 先把要回传的字段抄下来：transition 里的乐观锁失败会 rollback，
            # 而 rollback 会让这批 ORM 对象过期 —— 之后再读 t.ticket_no 会一张张重新查库
            snap = {"ticket_id": t.id, "ticket_no": t.ticket_no, "session_id": t.session_id}
            try:
                svc.transition(snap["ticket_id"], "cancel", operator_id=str(user.id),
                               operator_type="user", content="客户清空历史会话时一并取消")
                cancelled.append(snap)
            except Exception as e:  # noqa: BLE001  单张失败不该拖垮整批
                db.rollback()          # 上一张的错误事务不带进下一张
                log.warning("清空会话时取消工单失败 #%s %s: %s",
                            snap["ticket_id"], snap["ticket_no"], e)
                cancel_failed.append({**snap, "error": str(e)})

    # 取消之后重新查一遍：失败的、以及刚被客服改回进行中的，都要算「还被工单钉着」
    busy = {t.session_id: t for t in _active_tickets()}
    free = [i for i in ids if i not in busy]
    if free:
        db.query(ChatSession).filter(ChatSession.id.in_(free)).update(
            {ChatSession.deleted_at: now_app()}, synchronize_session=False)
    db.commit()
    return {
        "deleted": len(free),
        "skipped": len(busy),
        "skipped_session_ids": list(busy.keys()),
        # 全量返回，不截断：前端要据此判断「当前会话是否被保留」，
        # 截到前 N 个会让被跳过的会话在前端看起来像已删除（列表里没了、轮询却还在）。
        "kept_tickets": [{"session_id": sid, "ticket_id": t.id, "ticket_no": t.ticket_no}
                         for sid, t in busy.items()],
        "cancelled": cancelled,
        "cancel_failed": cancel_failed,
    }


@router.delete("/session/{session_id}", summary="删除会话（软删除，仅本人）")
def delete_session(session_id: str, db: Session = Depends(get_db),
                   user: User = Depends(get_current_user)):
    """客户删除自己的历史会话。

    是软删除：`deleted_at` 置位后列表不再返回、链接直接 404，但消息与工单回放不删 ——
    工作台的「对话回放」还要用它追溯，满意度与工单统计也按会话聚合；真删会让历史工单
    变成一张打不开的空单。主库空间由 90 天归档任务负责回收。

    有进行中的工单时拒绝：删了会话，客服点开工单就回放不出对话，反而更难处理。
    """
    s = db.get(ChatSession, session_id)
    if not s or s.deleted_at:
        raise NotFoundError("会话不存在")
    if s.user_id != user.id:
        raise ForbiddenError("无权删除该会话")
    tk = TicketService(db).active_of_session(s.id)
    if tk:
        raise BizError("TICKET_ACTIVE",
                       f"这个会话还有进行中的工单（{tk.ticket_no}），先取消工单再删除会话", 409)
    s.deleted_at = now_app()
    db.commit()
    return {"ok": True, "session_id": s.id}


@router.post("/session/{session_id}/claim", summary="把匿名会话认领给当前登录用户")
def claim_session(session_id: str, db: Session = Depends(get_db),
                  user: User = Depends(get_current_user),
                  claim: str | None = Depends(claim_token)):
    """「游客聊到一半去登录，回来接着聊」的显式入口。

    以前这步是隐式的：登录用户带 sid 发一句话，服务端就把匿名会话记到他名下 ——
    等于任何人都能凭一个泄露的 sid 把别人的会话顺走。现在必须同时出示会话钥匙
    （建会话时下发、只存在原浏览器里）。

    成功后**换发钥匙**：登录前如果发生过泄露，那份副本立刻作废。前端要把新的
    claim 覆盖存下来，否则下一次请求就打不开了。

    幂等：已经属于本人的会话直接返回 ok，不再轮换（多标签页并发认领不会互相踢掉）。
    """
    s = db.get(ChatSession, session_id)
    if not s or s.deleted_at:
        raise NotFoundError("会话不存在")
    if s.user_id is not None:
        if s.user_id == user.id:
            return {"ok": True, "session_id": s.id, "already": True}
        raise ForbiddenError("无权访问该会话")
    # 校验放在 claim_session 里做而不是 authorize_session：这里失败要给前端一个
    # 「钥匙不对」的明确信号（换个会话），而不是「无权访问」那种像是坏了的口径。
    if not claim_mod.verify(claim, s.claim_hash):
        raise ForbiddenError("会话凭证已失效，请开启新会话", code="SESSION_CLAIM_REQUIRED")
    s.user_id = user.id
    # 会话是谁的已经由 user_id 决定，匿名钥匙没必要留（多一把钥匙多一个口子）
    token = rotate_claim(db, s)
    log.info("session claimed sid=%s user=%s", s.id, user.id)
    return {"ok": True, "session_id": s.id, "claim_token": token}


@router.get("/session/{session_id}", summary="获取会话历史（默认不含决策轨迹）")
def get_session(session_id: str,
                since_id: int | None = Query(default=None, ge=0,
                                             description="只返回 id 大于该值的消息（增量轮询）"),
                before_id: int | None = Query(default=None, ge=1,
                                              description="只返回 id 小于该值的消息（向前翻页看更早）"),
                limit: int = Query(default=200, ge=1, le=500),
                include_trace: bool = Query(default=False, description="是否返回决策轨迹（调试用）"),
                db: Session = Depends(get_db), user: User | None = Depends(get_optional_user),
                claim: str | None = Depends(claim_token)):
    s = db.get(ChatSession, session_id)
    # 已删除的会话对客户等同于不存在：否则「删了还能从本地 sid 打开」，删除就成了摆设
    if not s or s.deleted_at:
        raise NotFoundError("会话不存在")
    # 登录会话只允许本人；匿名会话必须持建会话时发的钥匙。
    # 以前这里是「匿名会话凭不可猜测的 sid 访问」—— sid 会进日志、截图、转发链接，
    # 等于任何拿到 sid 的人都能读完整段含地址电话的历史。
    authorize_session(s, user.id if user else None, claim)

    q = db.query(Message).filter(Message.session_id == session_id)
    if not include_trace:
        q = q.options(defer(Message.trace))          # 轮询不读 JSON 大字段
    has_more = False
    if since_id:
        msgs = q.filter(Message.id > since_id).order_by(Message.id).limit(limit).all()
    elif before_id:
        # 向前翻：取 id 小于游标的最近 limit 条，仍按正序返回，前端可直接 prepend
        msgs = list(reversed(q.filter(Message.id < before_id).order_by(Message.id.desc()).limit(limit).all()))
        has_more = bool(msgs) and db.query(Message.id).filter(
            Message.session_id == session_id, Message.id < msgs[0].id).first() is not None
    else:
        # 不带游标时取最近 limit 条，正序返回：长会话不会一次性吐全量
        msgs = list(reversed(q.order_by(Message.id.desc()).limit(limit).all()))
        has_more = bool(msgs) and db.query(Message.id).filter(
            Message.session_id == session_id, Message.id < msgs[0].id).first() is not None

    # 当前工单摘要：前端靠它更新「人工处理中 / 待确认」，省掉一次工单列表请求
    tk = db.get(Ticket, s.active_ticket_id) if s.active_ticket_id else None

    # 这条会话里各条回答的👍/👎。不带回来的话，刷新后「已点👎」的状态丢失，
    # 依赖它的追踪号也就跟着藏起来了（用户刚复制过号，一刷新又找不着）。
    ratings = {mid: r for mid, r in db.query(Feedback.message_id, Feedback.rating)
               .filter(Feedback.session_id == session_id, Feedback.message_id.isnot(None))
               .order_by(Feedback.id).all()}

    return {
        "session_id": s.id, "status": s.status, "channel": s.channel,
        "active_ticket_id": s.active_ticket_id, "unresolved_rounds": s.unresolved_rounds,
        "has_more": has_more,
        "ticket": ({"id": tk.id, "ticket_no": tk.ticket_no, "status": tk.status,
                    "reason": tk.reason} if tk else None),
        "messages": [{"id": m.id, "role": m.role, "content": m.content, "intent": m.intent,
                      "confidence": m.confidence,
                      # 客户随消息发的图片（/uploads/xxx.jpg）：有值就渲染图，没有就是纯文字
                      "media_url": m.media_url,
                      # defer 之后不能碰 m.trace，否则每条消息都会补一次 SELECT
                      "trace": m.trace if include_trace else None,
                      # 引用来源是几百字节的小字段，随消息一起回：轮询/刷新后来源条不会丢
                      "sources": m.sources or [],
                      # 每条回答的追踪号（点👎报障用）；fault = 故障兜底，默认就要亮出来
                      "trace_id": m.trace_id,
                      "fault": bool(m.fault),
                      "rating": ratings.get(m.id),
                      "ticket_id": m.ticket_id,
                      "created_at": m.created_at.strftime("%Y-%m-%d %H:%M:%S") if m.created_at else ""}
                     for m in msgs],
    }
