"""POST /feedback：满意度反馈。

安全边界：
- 用户侧点赞**不再自动写入向量库**。此前 rating>=4 会把「用户提问 + 助手回答」直接沉淀进
  history 集合，任何匿名/登录用户都能靠"自问自答 + 点赞"污染知识库，再被检索给其他用户。
- 只有工单评价（需工单访问权限 + 客服已填写 solution）才允许回流知识库；
  单条回答的沉淀改由客服审核后走 /knowledge 入库。

反滥用：
- 必须指向真实存在的会话，且通过该会话的访问校验：登录会话只允许本人评价，
  匿名会话必须持有建会话时下发的那把钥匙（`X-Claim`）。只认 sid 的话，拿到一个泄露的
  sid 就能往别人的会话里灌评价、把满意度统计带偏。
  之前任何字符串都能提交并落库，等于给了一个无上限的写入口。
- 按 IP 限流：正常用户一分钟点不了 30 次评价。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.api.deps import claim_token
from app.core.auth import get_optional_user
from app.core.exceptions import BizError
from app.core.ratelimit import RateLimiter, enforce
from app.db.base import get_db
from app.db.models import Feedback, Message, Session as ChatSession, User
from app.dispatcher.schemas import FeedbackRequest
from app.dispatcher.session_manager import authorize_session
from app.ticket.service import TicketService

router = APIRouter(tags=["反馈"])

_fb_limiter = RateLimiter(30, 60)


@router.post("/feedback", summary="用户满意度反馈")
def feedback(body: FeedbackRequest, request: Request, db: Session = Depends(get_db),
             user: User | None = Depends(get_optional_user),
             claim: str | None = Depends(claim_token)):
    enforce(_fb_limiter, request, "feedback")
    s = db.get(ChatSession, body.session_id)
    # 软删的会话对客户等同不存在（/session 已 404）：评价口径一致，别留一个还能写评价的口子
    if not s or s.deleted_at:
        raise BizError("INVALID_SESSION", "会话不存在或已失效，请刷新页面后重试")
    authorize_session(s, user.id if user else None, claim)

    svc = TicketService(db)
    if body.ticket_id:
        from app.api.ticket import check_access

        t = svc.get(body.ticket_id)
        check_access(t, user, body.session_id, claim, db)
        if t.session_id != body.session_id:
            raise BizError("INVALID_SESSION", "工单与会话不匹配")
        fb = svc.rate(body.ticket_id, body.rating, body.comment, user_id=user.id if user else None)
        # 只有客服真的写了够格的 solution 才会回流，这里如实反映（口径与 rate 一致）
        return {"ok": True, "feedback_id": fb.id,
                "deposited": bool(body.rating >= 4 and svc.deposit_ready(t))}

    # 单条回答点赞：只记录反馈，不写知识库（避免用户自行投毒）
    if body.message_id:
        m = db.get(Message, body.message_id)
        if not m or m.session_id != body.session_id or m.role != "assistant":
            body.message_id = None

    fb = Feedback(session_id=body.session_id, message_id=body.message_id, user_id=user.id if user else None,
                  rating=body.rating, comment=body.comment)
    db.add(fb)
    db.commit()
    return {"ok": True, "feedback_id": fb.id, "deposited": False, "pending_review": body.rating >= 4}
