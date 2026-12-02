"""会话管理：创建 / 绑定会话，加载多轮上下文，保存消息与决策轨迹。"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.core import claim
from app.core.config import settings
from app.core.exceptions import ForbiddenError, NotFoundError, SessionClaimError
from app.db.models import IntentLog, Message, Session as ChatSession


def authorize_session(s: ChatSession, user_id: int | None, claim_token: str | None) -> None:
    """会话访问权限的唯一判定。所有读写入口都必须过这里。

    三分支：
    - 登录会话：`user_id` 必须是本人（含客服？不 —— 客服走 `/ticket/{id}/replay`，
      那里有 `require_agent`，不经过这里）；
    - 匿名会话：必须持有建会话时发的那把钥匙；
    - 其余：拒绝。

    以前这里还兼职「匿名会话被登录用户接续时绑定到该用户」，等于**任何**登录用户
    拿到 sid 就能把别人的匿名会话收归己有（读全量历史 + 长期占用）。认领改成显式
    动作（`/session/{id}/claim`，需先验钥匙），默认不再自动发生。
    """
    if s.user_id is not None:
        if s.user_id != user_id:
            raise ForbiddenError("无权访问该会话")
        return
    if not claim.verify(claim_token, s.claim_hash):
        raise SessionClaimError()


def get_or_create_session(db: Session, *, channel: str, channel_user_id: str,
                          user_id: int | None, session_id: str | None = None,
                          claim_token: str | None = None) -> tuple[ChatSession, str | None]:
    """取会话或新建。返回 `(会话, 新建时下发的 claim token)`。

    第二个返回值只有「匿名会话刚创建」时才非空 —— 调用方要把它带回客户端，
    否则下一次请求就没有钥匙了。已有会话一律返回 None（钥匙在客户端手里，不重复下发）。
    """
    if session_id:
        s = db.get(ChatSession, session_id)
        # 已软删的会话等同不存在：否则客户删掉会话后，旧标签页/本地 sid 继续发消息照样落库，
        # 而列表和 /session/{id} 已经 404 —— 用户以为发出去了，其实永远看不到。
        # 口径与 /session/{id}（404）保持一致，让前端能明确提示"会话不存在"。
        if s and s.deleted_at:
            raise NotFoundError("会话不存在")
        if s:
            authorize_session(s, user_id, claim_token)
            return s, None
    token: str | None = None
    s = ChatSession(channel=channel, channel_user_id=channel_user_id, user_id=user_id)
    if user_id is None:
        # 匿名会话：发一把钥匙，库里只留 hash
        token = claim.issue()
        s.claim_hash = claim.digest(token)
    db.add(s)
    db.commit()
    db.refresh(s)
    return s, token


def rotate_claim(db: Session, s: ChatSession) -> str:
    """换发钥匙（认领成功后调用）。旧 token 立即失效，避免登录前泄露的副本继续可用。"""
    token = claim.issue()
    s.claim_hash = claim.digest(token)
    db.commit()
    return token


def load_history(db: Session, session_id: str, limit: int | None = None) -> list[dict]:
    """取最近 N 轮对话，**出口脱敏**。

    历史里的 content 是入库原文（为了回显给用户本人，不落脱敏版），但这段文本会被原样
    拼进 intent / answer / tools 的 prompt 送给模型 —— 上一轮说的手机号、详细地址会跟着
    "脱敏只作用于当轮输入"的漏洞一起发出去。因此在这里统一脱敏，模型永远只看到打码后的历史。
    """
    from app.core.masker import mask_text

    limit = limit or settings.history_window
    rows = (db.query(Message).filter(Message.session_id == session_id, Message.role.in_(["user", "assistant", "agent"]))
            .order_by(Message.id.desc()).limit(limit).all())
    rows.reverse()
    return [{"role": m.role if m.role != "agent" else "assistant", "content": _history_text(m)}
            for m in rows]


def _history_text(m: Message) -> str:
    """给模型看的历史文本。

    图片消息只给一句「客户发来一张图片」：模型看不到图，把 URL 塞进上下文只会被
    当成正文复述一遍；也不能说「我已看到图片内容」——那是编造。
    """
    from app.core.masker import mask_text

    text = (mask_text(m.content or "") or "").strip()
    if text:
        return text
    return "（客户发来一张图片）" if m.media_url else ""


def save_user_message(db: Session, session_id: str, content: str,
                      media_url: str | None = None) -> Message:
    m = Message(session_id=session_id, role="user", content=content,
                media_url=(media_url or None))
    db.add(m)
    db.commit()
    db.refresh(m)
    return m


def save_assistant_message(db: Session, session_id: str, *, content: str, intent: str = "",
                           confidence: float = 0.0, trace: dict | None = None,
                           ticket_id: int | None = None, sources: list | None = None,
                           trace_id: str | None = None, fault: bool = False,
                           commit: bool = True) -> Message:
    """落一条回答。

    `commit=False` 用于把「回答 + 意图日志 + 未解决轮次」合成一个事务：一轮对话
    原本要 4 次提交（用户消息、回答、意图日志、轮次），SQLite 下每次提交都要走一次
    WAL 写，高峰期这一层就是纯粹的开销。flush 已经能拿到自增 id。
    """
    m = Message(session_id=session_id, role="assistant", content=content, intent=intent,
                confidence=confidence, trace=trace or {}, ticket_id=ticket_id,
                sources=sources or [], trace_id=(trace_id or None), fault=bool(fault))
    db.add(m)
    if not commit:
        db.flush()
        return m
    db.commit()
    db.refresh(m)
    return m


def log_intent(db: Session, *, session_id: str, message_id: int | None, user_id: int | None,
               text: str, intent: str, confidence: float, entities: dict, method: str,
               commit: bool = True) -> None:
    db.add(IntentLog(session_id=session_id, message_id=message_id, user_id=user_id, text=text[:500],
                     intent=intent, confidence=confidence, entities=entities or {}, method=method))
    if commit:
        db.commit()


def update_unresolved(db: Session, session: ChatSession, resolved: bool,
                      commit: bool = True) -> None:
    session.unresolved_rounds = 0 if resolved else session.unresolved_rounds + 1
    if commit:
        db.commit()
