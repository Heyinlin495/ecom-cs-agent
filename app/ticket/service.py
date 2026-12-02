"""工单服务：创建、流转、跟踪、关闭、评价回流。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import BizError, ConflictError, NotFoundError
from app.core.logger import get_logger
from app.core.clock import now_app
from app.db.models import Feedback, Message, Ticket, TicketFlowLog
from app.ticket.machine import ACTIVE_STATUSES, ACTION_LABEL, STATUS_LABEL, next_status

log = get_logger("ticket")

# 处理结果至少要像一句解决方案（"已补发，预计 3 天送达"），
# 过短的文案不参与知识库回流
MIN_SOLUTION_CHARS = 8


class TicketService:
    def __init__(self, db: Session) -> None:
        self.db = db

    # ---------------- 创建 ----------------
    def _ticket_no(self) -> str:
        import secrets

        # 时间戳 + 随机后缀：count()+1 在并发或删除记录后会撞号（ticket_no 有唯一约束）
        return f"TK{now_app().strftime('%Y%m%d%H%M%S')}{secrets.randbelow(10000):04d}"

    def active_of_session(self, session_id: str) -> Ticket | None:
        """会话内未关闭的工单。同一会话只允许存在一个活跃工单，避免重复建单。"""
        if not session_id:
            return None
        return (self.db.query(Ticket)
                .filter(Ticket.session_id == session_id,
                        Ticket.status.in_(ACTIVE_STATUSES))
                .order_by(Ticket.id.desc()).first())

    def create_from_agent(self, *, session_id: str, user_id: int | None, intent: str, reason: str,
                          summary: str, entities: dict, tool_results: dict, risk_level: str,
                          emotion: str, subject: str = "", priority: str | None = None) -> Ticket:
        existing = self.active_of_session(session_id)
        if existing:
            # 只有排队/处理中的单子才允许"合并诉求"。
            # confirming（等客户确认）时客户再提一个完全不同的新问题，若覆盖 summary/reason，
            # 客服看到的诉求摘要会变成新问题、原问题只剩回放，转人工原因统计也被污染。
            # 这种状态保留原摘要，只把新诉求追加进流转时间线供客服查看。
            text = (summary or reason or "").strip()
            if existing.status == "confirming":
                self._flow(existing, "merge", existing.status, existing.status, "system", "system",
                           f"客户追加诉求：{text}" if text else "客户再次要求人工")
            else:
                existing.summary = summary or existing.summary
                existing.reason = reason or existing.reason
                existing.subject = existing.subject or subject or reason
                self._flow(existing, "merge", existing.status, existing.status, "system", "system", text)
            if risk_level == "high" or emotion == "angry":
                existing.risk_level = "high"
                existing.priority = "urgent"
            existing.updated_at = now_app()
            self.db.commit()
            self.db.refresh(existing)
            log.info("复用活跃工单 #%s %s（会话 %s 未重复建单）", existing.id, existing.ticket_no, session_id)
            return existing

        # 工单号 = 秒级时间戳 + 4 位随机，同秒并发仍有极小概率撞唯一约束：失败则换号重试
        last_err: Exception | None = None
        for _ in range(3):
            t = Ticket(
                ticket_no=self._ticket_no(), session_id=session_id, user_id=user_id,
                subject=subject or reason, intent=intent, reason=reason, summary=summary,
                entities=entities or {}, tool_results=tool_results or {}, risk_level=risk_level,
                status="pending",
                priority=priority or ("urgent" if (risk_level == "high" or emotion == "angry") else "normal"),
            )
            self.db.add(t)
            try:
                self.db.flush()
            except IntegrityError as e:  # 撞号：回滚后换一个号重试
                self.db.rollback()
                last_err = e
                continue
            self._flow(t, "create", "", "pending", "system", "system", reason)
            # 同步会话状态
            from app.db.models import Session as ChatSession

            s = self.db.get(ChatSession, session_id)
            if s:
                s.status = "human"
                s.active_ticket_id = t.id
            self.db.commit()
            self.db.refresh(t)
            log.info("工单创建 #%s %s reason=%s", t.id, t.ticket_no, reason)
            return t
        raise BizError("TICKET_NO_CONFLICT", f"工单创建失败，请重试（{last_err}）", 503)

    def create_manual(self, *, session_id: str, user_id: int | None, subject: str, description: str = "",
                      intent: str = "其他", priority: str = "normal") -> Ticket:
        return self.create_from_agent(
            session_id=session_id, user_id=user_id, intent=intent, reason="用户手动提交",
            summary=description or subject, entities={}, tool_results={}, risk_level="normal",
            emotion="neutral", subject=subject, priority=priority,
        )

    # ---------------- 流转 ----------------
    def _flow(self, t: Ticket, action: str, frm: str, to: str, operator_id: Any,
              operator_type: str, content: str = "") -> None:
        self.db.add(TicketFlowLog(ticket_id=t.id, action=action, from_status=frm, to_status=to,
                                  operator_id=str(operator_id), operator_type=operator_type, content=content))

    def _claim(self, t: Ticket, expected: str, values: dict[str, Any]) -> None:
        """乐观锁：带着「我读到的那个状态」一起写，写不动说明别人抢先改了。

        为什么不用 `SELECT ... FOR UPDATE`：SQLite 根本没有行锁；MySQL 上有，但锁要一直
        持有到 commit，中间还夹着流转记录写入与会话同步，等于把整张单子的写路径串行化。
        条件 UPDATE 只在那一瞬间持有写锁，两个引擎语义一致：匹配 0 行 = 状态已经不是
        我读到的那个 = 冲突，直接 409 让前端刷新，而不是把别人的改动覆盖掉。

        坑：不能写成 `SET status = status` 这种"同值 CAS"——MySQL 的 rowcount 默认只数
        真正变化的行，值一样会返回 0，把正常请求误判成冲突。所以需要"只校验不改状态"
        时，也一定要带一个必然会变的字段（`updated_at`）。
        """
        n = (self.db.query(Ticket)
             .filter(Ticket.id == t.id, Ticket.status == expected)
             .update(values, synchronize_session=False))
        if n == 1:
            return
        # 抢锁失败：先回滚（旧事务里的读快照作废），再读一次真实状态写进提示，
        # 让客服知道该刷新而不是原样重试
        self.db.rollback()
        latest = self.db.get(Ticket, t.id)
        if latest is None:
            raise NotFoundError("工单不存在")
        raise ConflictError(
            f"这张工单刚被别人处理过，当前状态是「{STATUS_LABEL.get(latest.status, latest.status)}」，"
            "请刷新后再操作"
        )

    def transition(self, ticket_id: int, action: str, *, operator_id: Any = "system",
                   operator_type: str = "agent", content: str = "", assignee_id: int | None = None) -> Ticket:
        t = self.get(ticket_id)
        expected = t.status
        to = next_status(expected, action)      # 非法流转仍按 400 报，与并发冲突区分开
        now = now_app()

        # 要写回的字段一次算齐，交给下面那条带状态条件的 UPDATE 一起落库。
        values: dict[str, Any] = {"status": to, "updated_at": now}
        if action in ("assign", "transfer") and assignee_id is not None:
            values["assignee_id"] = assignee_id
        if action == "submit":
            # 处理结果就是客服在 submit 里填的内容，必须落到 solution 上：
            # 之前只在 confirm 分支写 solution，而 confirm 的 content 是用户/前端的固定文案，
            # 结果 solution 永远为空（回流知识库失效），或者被"用户确认解决"这种文案占位（污染检索）。
            text = (content or "").strip()
            if text:
                values["solution"] = text
        # 取消与关闭都是终态：都要记关闭时间、都要把会话上的 active_ticket_id 摘掉，
        # 否则会话会一直显示「人工处理中」，而且客户想再转人工时会被当成"已有活跃工单"合并掉。
        if to in ("closed", "cancelled"):
            values["closed_at"] = now
        elif action == "reopen":
            # 重开：工单回到处理中，会话也必须回到「人工接管」。
            # 之前只改工单状态，会话仍是 open、active_ticket_id 为空：
            # 客户页看不到「人工处理中」，跟单的 human_gate 以为无人接管继续插自动话术，
            # closed_at 也残留在活跃单上。
            values["closed_at"] = None

        self._claim(t, expected, values)
        self._flow(t, action, expected, to, operator_id, operator_type, content)
        if to in ("closed", "cancelled"):
            self._sync_session(t)
        elif action == "reopen":
            self._bind_session(t)
        self.db.commit()
        self.db.refresh(t)
        return t

    def reply(self, ticket_id: int, agent_id: int, content: str) -> Ticket:
        """人工客服回复：写入流转记录并同步到会话消息，供用户端查看。

        待分配工单被回复时自动视为"客服已接入"，流转到处理中。
        这一步同样要抢锁：两个客服同时点「回复」，一个把单子接走就够了，
        另一个应当收到"已被处理"，而不是两个人各自把单子挂到自己名下。
        """
        t = self.get(ticket_id)
        if t.status in ("closed", "cancelled"):
            # 已取消的工单不允许重开（客户明确撤单了），只能让客户重新发起
            raise BizError("INVALID_TRANSITION",
                           "工单已关闭，请先重开再回复" if t.status == "closed"
                           else "工单已取消，无法回复；如仍需人工，请让客户重新发起转人工")
        expected = t.status
        now = now_app()
        if expected == "pending":
            values: dict[str, Any] = {"status": "handling", "updated_at": now}
            if agent_id:
                values["assignee_id"] = agent_id
            self._claim(t, "pending", values)
            self._flow(t, "assign", "pending", "handling", agent_id, "agent", "客服回复并接入")
            self.db.refresh(t)
        else:
            # 不改状态的回复也要确认这中间没被人关掉：否则会给一张已关闭的单子补一条
            # "客服回复"，客户那边永远看不到，客服还以为发出去了
            self._claim(t, expected, {"updated_at": now})
        self._flow(t, "reply", expected, expected, agent_id, "agent", content)
        self.db.add(Message(session_id=t.session_id, role="agent", content=content, ticket_id=t.id))
        self.db.commit()
        self.db.refresh(t)
        return t

    def _sync_session(self, t: Ticket) -> None:
        from app.db.models import Session as ChatSession

        s = self.db.get(ChatSession, t.session_id)
        if s and s.active_ticket_id == t.id:
            s.status = "open"
            s.active_ticket_id = None
            s.unresolved_rounds = 0

    def _bind_session(self, t: Ticket) -> None:
        """把会话拉回人工接管态（重开时用）。

        会话若已被另一张活跃工单占用，不抢占别人的接管关系 —— 一个会话同时只认一张活跃单。
        """
        from app.db.models import Session as ChatSession

        s = self.db.get(ChatSession, t.session_id)
        if not s or s.active_ticket_id not in (None, t.id):
            return
        s.status = "human"
        s.active_ticket_id = t.id

    # ---------------- 查询 ----------------
    def get(self, ticket_id: int) -> Ticket:
        t = self.db.get(Ticket, ticket_id)
        if not t:
            raise NotFoundError("工单不存在")
        return t

    def list(self, *, status: str | None = None, user_id: int | None = None,
             assignee_id: int | None = None, limit: int = 50, offset: int = 0) -> list[Ticket]:
        q = self.db.query(Ticket)
        if status:
            # 逗号分隔多状态（工作台一次拉「进行中」三种）：单值写法不受影响
            statuses = [s.strip() for s in status.split(",") if s.strip()]
            if len(statuses) == 1:
                q = q.filter(Ticket.status == statuses[0])
            elif statuses:
                q = q.filter(Ticket.status.in_(statuses))
        if user_id is not None:
            q = q.filter(Ticket.user_id == user_id)
        if assignee_id is not None:
            q = q.filter(Ticket.assignee_id == assignee_id)
        return q.order_by(Ticket.id.desc()).offset(offset).limit(limit).all()

    def replay(self, ticket_id: int, limit: int = 50, before_id: int | None = None) -> dict:
        """对话回放：该工单所属会话的消息，**从最新往前取**。

        之前是 `.order_by(Message.id).limit(50)`，取的是最早 50 条：超过 50 条的会话，
        客服看到的全是开场寒暄，用户最后说的诉求根本不在回放里。
        现在按 id 倒序取 limit+1 条，多取的一条只用来判断"还有更早的"，再反转成正序返回。
        """
        t = self.get(ticket_id)
        q = self.db.query(Message).filter(Message.session_id == t.session_id)
        if before_id:
            q = q.filter(Message.id < before_id)
        rows = q.order_by(Message.id.desc()).limit(limit + 1).all()
        has_more = len(rows) > limit
        rows = rows[:limit]
        rows.reverse()
        return {
            "messages": [{"id": m.id, "role": m.role, "content": m.content, "intent": m.intent,
                          # 客服要能看到客户发的图片（破损/错发的证据全在图里）
                          "media_url": m.media_url,
                          "created_at": m.created_at.strftime("%m-%d %H:%M") if m.created_at else ""}
                         for m in rows],
            "has_more": has_more,
        }

    def flows(self, ticket_id: int) -> list[dict]:
        return [{"id": f.id, "action": f.action, "action_label": ACTION_LABEL.get(f.action, f.action),
                 "from": STATUS_LABEL.get(f.from_status, f.from_status),
                 "to": STATUS_LABEL.get(f.to_status, f.to_status), "operator": f.operator_id,
                 "operator_type": f.operator_type, "content": f.content,
                 "time": f.created_at.strftime("%m-%d %H:%M") if f.created_at else ""}
                for f in self.get(ticket_id).flows]

    # ---------------- 评价与回流 ----------------
    def deposit_ready(self, t: Ticket) -> bool:
        """这条工单的处理结果是否够格沉淀进知识库（供 API 回显 deposited 用，与 rate 口径一致）。"""
        return len((t.solution or "").strip()) >= MIN_SOLUTION_CHARS

    def rate(self, ticket_id: int, rating: int, comment: str = "", user_id: int | None = None) -> Feedback:
        t = self.get(ticket_id)
        fb = Feedback(session_id=t.session_id, ticket_id=t.id, user_id=user_id or t.user_id,
                      rating=rating, comment=comment)
        self.db.add(fb)
        self.db.commit()
        self.db.refresh(fb)
        # 高分且客服真的写了处理方案 -> 回流知识库。
        # solution 只可能来自客服的 submit（confirm 不再写入），再卡一个最小长度，
        # 避免"已处理""好的"这类占位文案被当成标准答案检索给其他用户。
        solution = (t.solution or "").strip()
        if rating >= 4 and self.deposit_ready(t):
            try:
                from app.knowledge.service import deposit_chat

                deposit_chat(self.db, t.summary, solution, title=f"工单沉淀-{t.ticket_no}")
            except Exception as e:  # noqa: BLE001
                log.warning("工单回流知识库失败: %s", e)
        return fb

    def to_dict(self, t: Ticket, with_flows: bool = False) -> dict:
        d = {
            "id": t.id, "ticket_no": t.ticket_no, "session_id": t.session_id, "user_id": t.user_id,
            "subject": t.subject, "intent": t.intent, "reason": t.reason, "summary": t.summary,
            "entities": t.entities, "risk_level": t.risk_level, "status": t.status,
            "status_label": STATUS_LABEL.get(t.status, t.status), "priority": t.priority,
            "assignee_id": t.assignee_id, "solution": t.solution,
            "created_at": t.created_at.strftime("%Y-%m-%d %H:%M") if t.created_at else "",
            "updated_at": t.updated_at.strftime("%Y-%m-%d %H:%M") if t.updated_at else "",
        }
        if with_flows:
            d["flows"] = self.flows(t.id)
            d["tool_results"] = t.tool_results
        return d
