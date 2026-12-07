"""第二轮加固的回归用例：请求体上限、令牌归属、配额分桶、会话排序键。

每一条都对应一个"不测就会静默回退"的行为：
- 去掉 body 上限，攻击者一个 500MB 请求就能把 768m 的容器 OOM 掉；
- 令牌回落，客户页会在没登录的情况下借用客服身份；
- 配额不分桶，一个换 IP 的脚本能把全天额度吃光；
- 排序键不维护，会话列表会按"创建时间"而不是"最近说话"排。
"""
from __future__ import annotations

import asyncio

from tests.conftest import chat


# ---------------------------------------------------------------- 请求体上限
def _run_middleware(max_bytes: int, scope: dict, receive, send) -> None:
    from app.main import BodyLimitMiddleware

    async def _never(scope, receive, send):  # 不该被调用
        raise AssertionError("超限请求不应进入下游应用")

    asyncio.run(BodyLimitMiddleware(_never, max_bytes=max_bytes)(scope, receive, send))


def _collect():
    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    return sent, send


def test_body_limit_rejects_declared_content_length():
    """有 Content-Length 时在读 body 之前就拒绝 —— 这是最常见的攻击形态。"""
    sent, send = _collect()

    async def receive():
        raise AssertionError("声明超长时不该去读 body")

    _run_middleware(100, {"type": "http", "headers": [(b"content-length", b"101")]},
                    receive, send)
    assert sent[0]["status"] == 413
    assert b"PAYLOAD_TOO_LARGE" in sent[1]["body"]


def test_body_limit_counts_streamed_chunks():
    """分块传输没有 Content-Length，必须在 receive 里累计。"""
    sent, send = _collect()
    chunks = [b"x" * 80, b"x" * 80]
    state = {"i": 0}

    async def app(scope, receive, send):
        while True:
            msg = await receive()
            if not msg.get("more_body"):
                break

    async def receive():
        i = state["i"]
        state["i"] += 1
        if i < len(chunks):
            return {"type": "http.request", "body": chunks[i], "more_body": i + 1 < len(chunks)}
        return {"type": "http.disconnect"}

    from app.main import BodyLimitMiddleware

    asyncio.run(BodyLimitMiddleware(app, max_bytes=100)(
        {"type": "http", "headers": []}, receive, send))
    assert sent and sent[0]["status"] == 413


def test_body_limit_passes_small_request():
    sent, send = _collect()

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    from app.main import BodyLimitMiddleware

    asyncio.run(BodyLimitMiddleware(app, max_bytes=1024)(
        {"type": "http", "headers": [(b"content-length", b"4")]},
        None, send))
    assert sent[0]["status"] == 200


# ---------------------------------------------------------------- 令牌归属
def test_pick_token_never_falls_back_to_the_other_client():
    """客户页与工作台各认各的 Cookie：以前双向回落，会让客服身份"漏"到客户页。"""
    from app.core.auth import _pick_token

    assert _pick_token(None, "agent", "web-tok", "agent-tok") == "agent-tok"
    assert _pick_token(None, "agent", "web-tok", None) is None, "工作台不该借用客户 Cookie"
    assert _pick_token(None, "", "web-tok", "agent-tok") == "web-tok"
    assert _pick_token(None, "web", "web-tok", "agent-tok") == "web-tok"
    assert _pick_token(None, "web", None, "agent-tok") is None, "客户页不该借用客服 Cookie"
    # Bearer 仍然优先，脚本不受影响
    assert _pick_token("Bearer abc", "agent", "web-tok", "agent-tok") == "abc"


def test_agent_cookie_does_not_log_you_in_on_customer_page(client):
    client.post("/auth/login",
                json={"username": "agent01", "password": "agent123", "scope": "agent"})
    # 客户页（不发 X-Client）拿不到客服令牌
    assert client.get("/auth/me").status_code == 401
    # 工作台显式声明后才认
    assert client.get("/auth/me", headers={"X-Client": "agent"}).status_code == 200


def test_customer_cookie_does_not_log_you_in_on_agent_console(client):
    client.post("/auth/login", json={"username": "alice", "password": "123456"})
    assert client.get("/auth/me", headers={"X-Client": "agent"}).status_code == 401
    assert client.get("/auth/me", headers={"X-Client": "web"}).status_code == 200


def test_logout_only_clears_the_calling_client(client):
    """客户页登出不该把工作台一起踢下线（两个端可以是两个账号）。

    刻意用一次性探针账号：登出会把 token_version +1，吊销该账号所有令牌。
    若拿 agent01 / alice 来测，session 级的 `ha` / `h` 夹具会在本用例之后全部 401 ——
    这就是"测试之间通过数据库串味"的典型形态。
    """
    from app.core.auth import hash_password
    from app.db.base import SessionLocal
    from app.db.models import User as UserModel

    probe, pwd = "logout_probe", "probe123"
    with SessionLocal() as db:
        u = db.query(UserModel).filter(UserModel.username == probe).first()
        if u is None:
            db.add(UserModel(username=probe, password_hash=hash_password(pwd),
                             nickname="登出探针", is_agent=True))
            db.commit()

    # 客户页用 bob：不占用 alice 的 session 级令牌
    client.post("/auth/login", json={"username": "bob", "password": "123456"})
    client.post("/auth/login", json={"username": probe, "password": pwd, "scope": "agent"})

    assert client.post("/auth/logout", headers={"X-Client": "agent"}).status_code == 200
    assert client.get("/auth/me", headers={"X-Client": "agent"}).status_code == 401
    assert client.get("/auth/me", headers={"X-Client": "web"}).json()["username"] == "bob", \
        "另一个端的登录态被误删了"


# ---------------------------------------------------------------- 配额分桶
def test_daily_quota_limits_per_key_not_only_globally():
    """一个来源最多吃掉全局额度的一部分，剩下的留给别人。"""
    from app.core.quota import DailyQuota

    q = DailyQuota("test")
    limit = 10
    # per_key 显式给 2，不依赖「limit 的 1/5」这个默认值 —— 默认值是运维参数，
    # 测试不该把它钉死（改默认值不该让用例红）。
    assert q.take(limit, key="1.1.1.1", per_key=2)
    assert q.take(limit, key="1.1.1.1", per_key=2)
    assert not q.take(limit, key="1.1.1.1", per_key=2), "同一个来源超出分桶上限"
    assert q.take(limit, key="2.2.2.2", per_key=2), "别的来源不该被牵连"
    assert q.used() == 3


def test_daily_quota_global_cap_still_applies():
    from app.core.quota import DailyQuota

    q = DailyQuota("test")
    for i in range(3):
        assert q.take(3, key=f"ip{i}", per_key=10)
    assert not q.take(3, key="ip9", per_key=10), "全局上限仍然兜底"


# ---------------------------------------------------------------- 会话排序键
def test_session_last_message_id_is_maintained_on_every_message(client, h):
    d = chat(client, "你好", h)

    from app.db.base import SessionLocal
    from app.db.models import Message, Session as ChatSession

    with SessionLocal() as db:
        s = db.get(ChatSession, d["session_id"])
        assert s.last_message_id, "写入消息后排序键必须被自动更新"
        # Query.scalar() 在 SQLAlchemy 2.0 等价 one()：不收敛到一行会抛 MultipleResultsFound
        latest = (db.query(Message.id)
                  .filter(Message.session_id == s.id)
                  .order_by(Message.id.desc()).limit(1).scalar())
        assert s.last_message_id == latest, "排序键要指向最后一条消息"
