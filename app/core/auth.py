"""
认证：
- 密码：PBKDF2-SHA256 加盐哈希（迭代次数随 OWASP 建议提升，旧哈希登录成功后自动升级）。
- 令牌：`<uid>.<ver>.<过期时间戳>.<HMAC签名>`，ver 是 user.token_version —— 登出时把它 +1，
  该用户已签发的全部令牌立即失效（服务端可吊销，不再依赖前端清 localStorage）。
- 令牌下发方式：httpOnly Cookie（前端 JS 读不到，XSS 拿不走）；同时兼容
  `Authorization: Bearer <token>`，便于脚本 / 第三方客户端调用。
- 密钥：优先读 .env 的 SECRET_KEY；未配置时自动生成并持久化到 data/.secret_key（不再硬编码在代码里）。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time
from functools import lru_cache
from typing import NamedTuple

from fastapi import Cookie, Depends, Header
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import AuthError, BizError, ForbiddenError
from app.db.models import User

_PREFIX = "pbkdf2_sha256"
# OWASP 2023 建议 PBKDF2-SHA256 至少 600k 次。旧库里的 120k 哈希在登录时自动升级。
_ITERATIONS = 600_000

# 一次 PBKDF2(600k) 约 100–300ms 的 CPU。并发登录如果不受限，几十个请求就能
# 把 CPU 打满 —— 而按 IP 限流挡不住换 IP 的爆破脚本。这里给哈希计算加一道
# 进程级闸：同时在算的最多 N 个，其余最多等 2s，等不到直接 503。
# N 按核数收敛：2 核容器上 4 个并发哈希就等于把 CPU 全占了，登录期间整个服务
# 都会变慢（对话的工作线程抢不到 CPU 时间片）。
_MAX_CONCURRENT_HASH = max(1, min(4, (os.cpu_count() or 2) // 2))
_HASH_GATE = threading.BoundedSemaphore(_MAX_CONCURRENT_HASH)
_HASH_WAIT_SECONDS = 2.0

# 「查无此人」时用来跑等代价哈希的假记录。
# 不能提前 return：不存在的用户名 1ms 返回、存在的用户名 200ms 返回，错误文案虽然
# 统一成同一句，**耗时**照样把用户名清单交出去（枚举 oracle）。salt/dk 全是 0，
# verify 必然失败，但代价与真实用户完全一致。
_DUMMY_HASH = f"{_PREFIX}${_ITERATIONS}${'0' * 32}${'0' * 64}"

# 令牌 Cookie 名（httpOnly）。客服工作台与客户聊天端同源，但演示时往往是两个不同账号，
# 所以各用一个 Cookie，靠请求头 X-Client: agent 区分，互不覆盖。
COOKIE_NAME = "qs_token"
AGENT_COOKIE_NAME = "qs_agent_token"

# 滑动续期：剩余有效期低于总时长的 1/3 时，服务端顺手换发一枚满期令牌。
# 这样持续使用的用户不会被 72 小时硬踢下线；闲置超过阈值（默认 48h）才会真的过期。
RENEW_RATIO = 1 / 3


@lru_cache
def _secret() -> bytes:
    if settings.secret_key:
        return settings.secret_key.encode()
    path = settings.data_dir / ".secret_key"
    try:
        if path.exists():
            key = path.read_text(encoding="utf-8").strip()
            if key:
                return key.encode()
        path.parent.mkdir(parents=True, exist_ok=True)
        key = secrets.token_hex(32)
        path.write_text(key, encoding="utf-8")
        # 令牌签名密钥等价于「可以伪造任意用户身份」：同机其他账户不该读得到。
        # Windows 上 chmod 基本无效，Linux/macOS 上把 0644 收成 0600。
        try:
            path.chmod(0o600)
        except OSError:
            pass
        return key.encode()
    except OSError:
        # 只读环境：退化为进程内随机密钥（重启后需重新登录）
        return secrets.token_hex(32).encode()


# ---------------------------------------------------------------- 密码
def hash_password(pwd: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pwd.encode(), salt.encode(), _ITERATIONS).hex()
    return f"{_PREFIX}${_ITERATIONS}${salt}${dk}"


def verify_password(pwd: str, stored: str) -> bool:
    if not stored:
        return False
    if stored.startswith(_PREFIX + "$"):
        try:
            _, it, salt, dk = stored.split("$", 3)
            calc = hashlib.pbkdf2_hmac("sha256", pwd.encode(), salt.encode(), int(it)).hex()
        except ValueError:
            return False
        return hmac.compare_digest(calc, dk)
    # 旧版：无盐 SHA256
    return hmac.compare_digest(hashlib.sha256(pwd.encode()).hexdigest(), stored)


def needs_rehash(stored: str) -> bool:
    """旧格式或迭代次数低于当前标准的哈希需要重算。"""
    if not (stored or "").startswith(_PREFIX + "$"):
        return True
    try:
        _, it, _, _ = stored.split("$", 3)
        return int(it) < _ITERATIONS
    except ValueError:
        return True


# ---------------------------------------------------------------- 令牌
def signing_key() -> bytes:
    """对外暴露的签名密钥（令牌 / 写操作确认票据共用）。"""
    return _secret()


def _sign(payload: str) -> str:
    return hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()[:32]


class TokenClaims(NamedTuple):
    user_id: int
    version: int
    expires_at: int


def make_token(user_id: int, ttl_hours: int | None = None, version: int = 0) -> str:
    ttl = settings.token_ttl_hours if ttl_hours is None else ttl_hours
    payload = f"{user_id}.{int(version)}.{int(time.time()) + int(ttl * 3600)}"
    return f"{payload}.{_sign(payload)}"


def parse_token(token: str) -> TokenClaims:
    try:
        uid_s, ver_s, exp_s, sig = token.split(".", 3)
        payload = f"{uid_s}.{ver_s}.{exp_s}"
        if not hmac.compare_digest(sig, _sign(payload)):
            raise ValueError("签名不匹配")
        claims = TokenClaims(int(uid_s), int(ver_s), int(exp_s))
    except Exception as e:  # noqa: BLE001
        raise AuthError("令牌无效") from e
    if claims.expires_at < time.time():
        raise AuthError("登录已过期，请重新登录")
    return claims


def should_renew(claims: TokenClaims) -> bool:
    """是否该换发新令牌（剩余有效期少于总 TTL 的 1/3）。"""
    ttl = int(settings.token_ttl_hours * 3600)
    remaining = claims.expires_at - int(time.time())
    return 0 < remaining < ttl * RENEW_RATIO


def cookie_options() -> dict:
    """登录下发与滑动续期共用的 Cookie 属性，保证两处口径一致。"""
    return {
        "max_age": settings.token_ttl_hours * 3600,
        "httponly": True,          # JS 读不到 → XSS 无法窃取
        "samesite": "lax",         # 跨站 POST 不带 Cookie → 挡住大部分 CSRF
        "secure": settings.cookie_secure,   # HTTPS 部署时置 COOKIE_SECURE=true
        "path": "/",
    }


def login(db: Session, username: str, password: str) -> User:
    """校验账号密码。

    两个刻意的设计：
    1. **用户不存在也跑一次 PBKDF2**（用 _DUMMY_HASH），否则响应耗时把「这个用户名
       存在」直接告诉爆破脚本；
    2. 哈希计算走进程级闸（_HASH_GATE），过载时快速失败而不是把 CPU 拖死 ——
       按 IP 限流挡不住分布式换 IP 的撞库。
    """
    user = db.query(User).filter(User.username == username).first()
    if not _HASH_GATE.acquire(timeout=_HASH_WAIT_SECONDS):
        raise BizError("LOGIN_BUSY", "登录请求过多，请稍后重试", 503)
    try:
        stored = user.password_hash if user else _DUMMY_HASH
        ok = verify_password(password, stored)
        upgraded = False
        if user and ok and needs_rehash(stored):
            user.password_hash = hash_password(password)
            upgraded = True
    finally:
        _HASH_GATE.release()          # 闸必须在 commit 之前放开：commit 不该占着 CPU 额度
    if not user or not ok:
        raise AuthError("用户名或密码错误")
    if upgraded:
        db.commit()
    return user


def revoke_tokens(db: Session, user: User) -> int:
    """吊销该用户已签发的全部令牌（版本 +1）。返回新版本号。

    注意：认证依赖现在返回的是 detached User（它自己的 Session 已关闭），
    直接改这个对象的字段再 commit 会被静默丢弃，所以必须按 id 从当前 Session 重新取一次。
    """
    u = db.get(User, user.id)
    if u is None:
        raise AuthError("用户不存在")
    u.token_version = int(u.token_version or 0) + 1
    db.commit()
    return u.token_version


# ---------------------------------------------------------------- 依赖
def _pick_token(authorization: str | None, client: str | None,
                web_cookie: str | None, agent_cookie: str | None) -> str | None:
    """令牌来源：Authorization 头 > 按 X-Client 取**对应那一个** Cookie。

    这里**刻意不回落**。以前是 `agent_cookie or web_cookie` / `web_cookie or agent_cookie`
    双向兜底，后果很具体：同一浏览器先登了客服工作台，再打开客户页（没登录），客户页
    的请求会因为拿不到 web cookie 而借用 agent cookie —— 页面显示"未登录"，后端却以
    客服身份执行，`/orders` 返回客服账号的订单、`/chat` 把会话与工单都记到客服名下。
    两个端本来就是两个账号（演示环境 alice 与 agent01），数据归属直接错乱。

    唯一例外：调用方完全没声明 client（第三方脚本 / 老客户端）时按客户页处理。
    走 Bearer 的脚本不受影响。
    """
    if authorization and authorization.startswith("Bearer "):
        return authorization[7:].strip()
    if (client or "").lower() == "agent":
        return agent_cookie
    return web_cookie


def _user_from_token(raw: str | None, db: Session) -> User | None:
    if not raw:
        return None
    claims = parse_token(raw)
    user = db.get(User, claims.user_id)
    if not user:
        raise AuthError("用户不存在")
    if int(user.token_version or 0) != claims.version:
        # 登出后旧令牌立即失效；与"令牌无效"区分开，前端可提示重新登录
        raise AuthError("登录状态已失效，请重新登录")
    return user


def _load_user(raw: str | None) -> User | None:
    """用一次性 Session 校验令牌，读完立刻归还连接。

    为什么不在依赖里用 `Depends(get_db)`：请求级 Session 会一直持有到响应结束，
    而流式 /chat 的响应要等整轮对话跑完（几秒到几十秒），这段时间里每条对话白占
    一个池连接。几十个并发就能把 30 个连接的池打满，后续请求在 getconn 上排队 30s
    后 500。这里改成"校验完立即 close"，连接占用时间从"整轮对话"降到"一次查库"。

    代价是返回的 User 是 detached 实例：只能用已加载的列属性（id/username/is_agent…），
    不要在这上面改字段再指望 flush —— 需要写的话按 id 重新 db.get 一次。
    """
    from app.db.base import SessionLocal

    with SessionLocal() as db:
        return _user_from_token(raw, db)


def get_current_user(authorization: str | None = Header(default=None),
                     x_client: str | None = Header(default=None),
                     qs_token: str | None = Cookie(default=None),
                     qs_agent_token: str | None = Cookie(default=None)) -> User:
    user = _load_user(_pick_token(authorization, x_client, qs_token, qs_agent_token))
    if not user:
        raise AuthError()
    return user


def get_optional_user(authorization: str | None = Header(default=None),
                      x_client: str | None = Header(default=None),
                      qs_token: str | None = Cookie(default=None),
                      qs_agent_token: str | None = Cookie(default=None)) -> User | None:
    """未带令牌 -> 匿名访问；带了但无效/过期/已吊销 -> 直接 401，避免把过期登录当成游客。"""
    return _load_user(_pick_token(authorization, x_client, qs_token, qs_agent_token))


def get_optional_user_lenient(authorization: str | None = Header(default=None),
                              x_client: str | None = Header(default=None),
                              qs_token: str | None = Cookie(default=None),
                              qs_agent_token: str | None = Cookie(default=None)) -> User | None:
    """宽版：令牌无效/过期时降级为匿名，而不是 401。

    只用于 /channel 这类"匿名也能用、且不涉及本人数据"的入口。否则 Cookie 一过期，
    用户连游客咨询都发不出去（页面还停在已登录状态，看起来像系统坏了）。
    会话归属、工单权限等敏感接口仍然用严格版；/chat 用 get_auth_state 自己决定。
    """
    try:
        return _load_user(_pick_token(authorization, x_client, qs_token, qs_agent_token))
    except BizError:
        return None


class AuthState(NamedTuple):
    """把「有没有带令牌」和「令牌好不好用」分开暴露。

    二值化的 `user | None` 分不清两种情况：从来没登录过（合法匿名），和
    登录过但令牌过期/被吊销（该让人重新登录）。前者应当放行，后者放行只会让用户
    以为自己还登录着 —— 查订单查不到、续聊被当成"别人的会话"拒掉，最后只看到一句
    莫名其妙的 403。
    """

    user: User | None
    has_token: bool
    invalid: bool          # 带了令牌，但过期 / 被登出吊销 / 签名不对


def get_auth_state(authorization: str | None = Header(default=None),
                   x_client: str | None = Header(default=None),
                   qs_token: str | None = Cookie(default=None),
                   qs_agent_token: str | None = Cookie(default=None)) -> AuthState:
    raw = _pick_token(authorization, x_client, qs_token, qs_agent_token)
    if not raw:
        return AuthState(None, False, False)
    # 与 _load_user 同样的做法：用一次性 Session 校验，读完立刻归还连接
    from app.db.base import SessionLocal

    with SessionLocal() as db:
        try:
            return AuthState(_user_from_token(raw, db), True, False)
        except BizError:
            return AuthState(None, True, True)


def require_agent(user: User = Depends(get_current_user)) -> User:
    """仅客服/运营可调用（知识库维护、工单流转等）。"""
    if not user.is_agent:
        raise ForbiddenError("该操作仅限客服人员")
    return user
