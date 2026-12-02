"""工单接口：查询、创建、流转、关闭、回放。

权限：
- 客服：可访问、流转全部工单。
- 登录用户：只能访问自己的工单，且只能执行 confirm（确认解决）/ reject（反馈未解决）/ cancel（撤回工单）。
- 匿名工单：X-Session-Id 与工单所属会话一致**且**持有该会话的访问钥匙（X-Claim），
  同样只能 confirm / reject / cancel。光对 sid 不够 —— sid 会进 URL / 日志 / 截图，
  拿到 sid 就能看回放、撤别人的单，等于把「sid 不是凭据」的改造在工单这条线上留了个口子。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Query, Request
from sqlalchemy.orm import Session

from app.api.deps import claim_token
from app.core import claim as claim_mod
from app.core.auth import get_optional_user, require_agent
from app.core.exceptions import AuthError, BizError, ForbiddenError, SessionClaimError
from app.core.ratelimit import RateLimiter, enforce
from app.db.base import get_db
from app.db.models import Session as ChatSession, Ticket, User
from app.dispatcher.schemas import TicketAction, TicketCreate
from app.ticket.service import TicketService

router = APIRouter(prefix="/ticket", tags=["工单"])

# 建单是写库 + 改会话状态（status=human），不设限就是给了一个无限灌库的入口
_ticket_limiter = RateLimiter(10, 60)

# cancel 也开放给用户：等太久、自己解决了、点错转人工，都需要能撤回
USER_ACTIONS = {"confirm", "reject", "cancel"}
ACTION_SUMMARY = {"assign": "分配", "transfer": "转派", "submit": "提交处理结果", "confirm": "用户确认解决",
                  "reject": "用户反馈未解决", "close": "关闭", "reopen": "重开", "reply": "客服回复",
                  "cancel": "取消"}


def check_access(t: Ticket, user: User | None, session_id: str | None,
                 claim: str | None = None, db: Session | None = None) -> None:
    if user and user.is_agent:
        return
    if t.user_id is not None:
        if not user:
            raise AuthError()
        if user.id != t.user_id:
            raise ForbiddenError("无权访问该工单")
        return
    if not session_id or session_id != t.session_id:
        raise ForbiddenError("无权访问该工单")
    # 匿名工单：sid 对上只是第一步，还得出示建会话时发的钥匙（口径与 /session 一致，
    # claim_hash 为空的存量会话 fail-closed）。没有 db 拿不到 claim_hash，同样不放行。
    s = db.get(ChatSession, t.session_id) if db is not None else None
    if s is None or not claim_mod.verify(claim, s.claim_hash):
        raise SessionClaimError()


@router.get("", summary="工单列表（客服看全部，用户只看自己的）")
def list_tickets(status: str | None = Query(default=None,
                                            description="状态过滤，支持逗号分隔多值（如 pending,handling）"),
                 user_id: int | None = None,
                 limit: int = Query(default=50, ge=1, le=200, description="每页条数"),
                 offset: int = Query(default=0, ge=0, description="偏移量（配合 limit 翻页）"),
                 db: Session = Depends(get_db), user: User | None = Depends(get_optional_user)):
    svc = TicketService(db)
    if user and user.is_agent:
        rows = svc.list(status=status, user_id=user_id, limit=limit, offset=offset)
    elif user:
        rows = svc.list(status=status, user_id=user.id, limit=limit, offset=offset)
    else:
        return []          # 未登录不返回任何工单，避免越权
    return [svc.to_dict(t) for t in rows]


@router.get("/counts", summary="各状态工单数量（工作台分组角标，仅客服）")
def ticket_counts(db: Session = Depends(get_db), user: User = Depends(require_agent)):
    """一条 GROUP BY 拿全部分组计数。

    工作台以前每 8 秒全量拉 200 条工单只为数角标 —— 单量一大这就是常驻大查询，
    而且 200 是接口上限，超出的老工单永远看不见。现在角标走这里（很小），
    列表按分组分页拉（见 list_tickets 的 status / offset）。
    """
    from sqlalchemy import func

    rows = db.query(Ticket.status, func.count(Ticket.id)).group_by(Ticket.status).all()
    out = {"pending": 0, "handling": 0, "confirming": 0, "closed": 0, "cancelled": 0}
    for status, n in rows:
        if status in out:
            out[status] = int(n)
    return out


@router.post("", summary="手动创建工单")
def create_ticket(body: TicketCreate, request: Request, db: Session = Depends(get_db),
                  user: User | None = Depends(get_optional_user),
                  claim: str | None = Depends(claim_token)):
    enforce(_ticket_limiter, request, "ticket")
    # session_id 必须指向真实会话：否则会建出 session_id 悬空的"孤儿工单"，
    # 客服端能看到却回放不出任何对话（前端未开始对话时 S.sid 为 null 就会走到这里）。
    if not body.session_id:
        raise BizError("INVALID_SESSION", "缺少会话 id，请先在对话页发起一次咨询")
    s = db.get(ChatSession, body.session_id)
    if not s:
        raise BizError("INVALID_SESSION", "会话不存在或已失效，请刷新页面后重试")
    if user and user.is_agent:
        pass                      # 客服在工作台代客建单，不需要会话钥匙
    elif s.user_id is not None:
        if not user or user.id != s.user_id:
            raise ForbiddenError("无权为该会话创建工单")
    else:
        # 匿名会话：必须同时出示建会话时下发的钥匙（X-Claim）。
        # 只认 sid 的话，拿到一个泄露的 sid 就能给别人的会话建单 —— 建单会把会话
        # 翻成 status=human 并挂上 active_ticket_id，等于把整个会话锁进人工接管态。
        # 口径与 /session、/feedback、/ticket/{id} 的 check_access 完全一致。
        if not claim_mod.verify(claim, s.claim_hash):
            raise SessionClaimError()
    svc = TicketService(db)
    # 工单归属必须是**会话的主人**，不是当前操作人：客服在工作台代客建单时，
    # 传 user.id 会把工单记到客服名下，客户那边看不到、也确认不了，单子永远停在待处理。
    owner_id = s.user_id if s.user_id is not None else (user.id if user else None)
    t = svc.create_manual(session_id=body.session_id, user_id=owner_id,
                          subject=body.subject, description=body.description, priority=body.priority)
    return svc.to_dict(t)


@router.get("/{ticket_id}", summary="工单详情（含流转记录与工具结果）")
def get_ticket(ticket_id: int, db: Session = Depends(get_db), user: User | None = Depends(get_optional_user),
               claim: str | None = Depends(claim_token),
               x_session_id: str | None = Header(default=None)):
    svc = TicketService(db)
    t = svc.get(ticket_id)
    check_access(t, user, x_session_id, claim, db)
    return svc.to_dict(t, with_flows=True)


@router.get("/{ticket_id}/replay", summary="对话回放（默认取最近 50 条，before_id 向前翻）")
def replay(ticket_id: int,
           limit: int = Query(default=50, ge=1, le=200),
           before_id: int | None = Query(default=None, ge=1, description="取 id 小于该值的更早消息"),
           db: Session = Depends(get_db), user: User | None = Depends(get_optional_user),
           claim: str | None = Depends(claim_token),
           x_session_id: str | None = Header(default=None)):
    svc = TicketService(db)
    check_access(svc.get(ticket_id), user, x_session_id, claim, db)
    return svc.replay(ticket_id, limit=limit, before_id=before_id)


def _do_action(ticket_id: int, action: str, body: TicketAction, db: Session,
               user: User | None, x_session_id: str | None, claim: str | None) -> dict:
    svc = TicketService(db)
    check_access(svc.get(ticket_id), user, x_session_id, claim, db)
    is_agent = bool(user and user.is_agent)
    if not is_agent and action not in USER_ACTIONS:
        raise ForbiddenError("该操作仅限客服执行")
    if is_agent:
        operator, op_type = (body.operator_id or str(user.id)), "agent"
    else:
        operator, op_type = (str(user.id) if user else "guest"), "user"
    if action == "reply":
        t = svc.reply(ticket_id, user.id, body.content)
    else:
        t = svc.transition(ticket_id, action, operator_id=operator, operator_type=op_type,
                           content=body.content, assignee_id=body.assignee_id)
    return svc.to_dict(t, with_flows=True)


@router.post("/{ticket_id}/action", summary="流转动作：assign/transfer/reply/submit/confirm/reject/close/reopen")
def act(ticket_id: int, body: TicketAction, db: Session = Depends(get_db),
        user: User | None = Depends(get_optional_user), x_session_id: str | None = Header(default=None),
        claim: str | None = Depends(claim_token)):
    return _do_action(ticket_id, body.action, body, db, user, x_session_id, claim)


# 语义化子路径，便于前端直接调用：POST /ticket/{id}/assign 等
def _make(action: str):
    def endpoint(ticket_id: int, body: TicketAction, db: Session = Depends(get_db),
                 user: User | None = Depends(get_optional_user), x_session_id: str | None = Header(default=None),
                 claim: str | None = Depends(claim_token)):
        return _do_action(ticket_id, action, body, db, user, x_session_id, claim)

    endpoint.__name__ = f"ticket_{action}"
    return endpoint


for _action, _label in ACTION_SUMMARY.items():
    router.add_api_route(f"/{{ticket_id}}/{_action}", _make(_action), methods=["POST"], summary=f"工单{_label}")
