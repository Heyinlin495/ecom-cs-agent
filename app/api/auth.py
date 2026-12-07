"""认证接口：登录、登出、当前账号。

令牌同时以 **httpOnly Cookie** 下发（Web 前端用，JS 读不到，XSS 拿不走）并在响应体里返回
（供脚本 / 第三方客户端走 `Authorization: Bearer`）。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy.orm import Session

from app.core.auth import (
    AGENT_COOKIE_NAME,
    COOKIE_NAME,
    cookie_options,
    get_current_user,
    get_optional_user,
    login,
    make_token,
    require_agent,
    revoke_tokens,
)
from app.core.config import settings
from app.core.ratelimit import RateLimiter, enforce
from app.core.exceptions import ForbiddenError
from app.db.base import get_db
from app.db.models import User
from app.dispatcher.schemas import LoginRequest

router = APIRouter(prefix="/auth", tags=["认证"])
# 防密码爆破：同一 IP 每分钟最多 N 次登录尝试
_login_limiter = RateLimiter(settings.login_rate_per_min, 60)


def _user_payload(u: User) -> dict:
    return {"user_id": u.id, "username": u.username, "nickname": u.nickname, "is_agent": u.is_agent}


@router.post("/login", summary="登录（同时下发 httpOnly Cookie 与 Bearer 令牌）")
def do_login(body: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    enforce(_login_limiter, request, "login")
    u = login(db, body.username, body.password)
    if body.scope == "agent" and not u.is_agent:
        raise ForbiddenError("该账号不是客服账号")
    token = make_token(u.id, version=u.token_version or 0)
    response.set_cookie(
        AGENT_COOKIE_NAME if body.scope == "agent" else COOKIE_NAME, token, **cookie_options()
    )
    return {"token": token, **_user_payload(u)}


@router.post("/logout", summary="登出（服务端吊销该用户全部令牌）")
def do_logout(response: Response,
              x_client: str | None = Header(default=None),
              user: User | None = Depends(get_optional_user),
              db: Session = Depends(get_db)):
    if user:
        # 版本 +1：已签发的令牌（含其他设备、其他浏览器）立即失效，不必等 72 小时过期
        revoke_tokens(db, user)
    # 只清当前端的 Cookie。以前两枚都删，客户页点登出会把同浏览器里的工作台登录态
    # 一起抹掉（两个端是两个账号时尤其莫名其妙）。另一端的令牌已经因 version+1 作废，
    # 下次请求会拿到 401 并提示重新登录 —— 安全性不变，只是不再"顺手清掉别人的抽屉"。
    if (x_client or "").lower() == "agent":
        response.delete_cookie(AGENT_COOKIE_NAME, path="/")
    else:
        response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/me", summary="当前登录账号（Cookie 登录态下前端靠它恢复会话）")
def me(user: User = Depends(get_current_user)):
    return _user_payload(user)


@router.get("/agents", summary="客服账号列表（工作台转派目标用，仅客服可见）")
def list_agents(db: Session = Depends(get_db), user: User = Depends(require_agent)):
    """全部 is_agent 账号，排除自己（给自己转派没有意义）。

    工作台「转派」以前把目标写死成 id=5「客服小王」：加人、换账号后就派错人。
    现在前端从这拿真实清单做选择。
    """
    rows = (db.query(User)
            .filter(User.is_agent.is_(True), User.id != user.id)
            .order_by(User.id).all())
    return [{"user_id": u.id, "username": u.username, "nickname": u.nickname or u.username}
            for u in rows]
