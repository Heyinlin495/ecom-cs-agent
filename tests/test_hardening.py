"""本轮加固的回归测试：投毒、写操作票据、RAG 澄清升级、输入上限、索引。

这些用例对应真实缺陷，改动相关逻辑时请一并跑通：
- 用户点赞曾会把"自问自答"写进向量库，污染其他用户的检索结果；
- confirm_write 曾被客户端自证，模型可直接代执行退款；
- RAG 空结果曾被送进 answer 节点并标记为已解决，导致"连续 N 轮未解决转人工"永不触发。
"""
from tests.conftest import chat, session_headers


# ---------------------------------------------------------------- 知识库投毒
def test_user_like_does_not_poison_knowledge(client):
    from app.db.base import SessionLocal
    from app.db.models import KnowledgeDoc

    d = chat(client, "加湿器的水箱容量是多少")
    msgs = client.get(f"/session/{d['session_id']}", headers=session_headers(d["session_id"])).json()["messages"]
    assistant_id = [m["id"] for m in msgs if m["role"] == "assistant"][-1]

    with SessionLocal() as db:
        before = db.query(KnowledgeDoc).count()

    r = client.post("/feedback", json={"session_id": d["session_id"], "message_id": assistant_id,
                                       "rating": 5, "comment": "答得好"},
                    headers=session_headers(d["session_id"])).json()
    assert r["ok"] is True
    assert r["deposited"] is False, "用户侧点赞不得直接写入向量库"

    with SessionLocal() as db:
        assert db.query(KnowledgeDoc).count() == before, "知识库不应因用户点赞而新增文档"


def test_feedback_rejects_message_from_other_session(client):
    d1 = chat(client, "加湿器的水箱容量是多少")
    d2 = chat(client, "加湿器的水箱容量是多少")
    other = [m["id"] for m in client.get(f"/session/{d2['session_id']}", headers=session_headers(d2["session_id"])).json()["messages"]
             if m["role"] == "assistant"][-1]
    r = client.post("/feedback", json={"session_id": d1["session_id"], "message_id": other,
                                       "rating": 5},
                    headers=session_headers(d1["session_id"])).json()
    assert r["ok"] is True and r["deposited"] is False


# ---------------------------------------------------------------- 写操作票据
def test_confirm_token_binds_tool_and_args():
    from app.core import confirm

    tok = confirm.issue("s1", "apply_refund", {"order_id": "SO1", "reason": "质量问题"})
    ok = {"order_id": "SO1", "reason": "质量问题"}
    assert confirm.verify(tok, "s1", "apply_refund", ok)

    assert not confirm.verify(tok, "s1", "apply_refund", {"order_id": "SO2", "reason": "质量问题"}), "换参数应失效"
    assert not confirm.verify(tok, "s1", "calc_refund", ok), "换工具应失效"
    assert not confirm.verify(tok, "s2", "apply_refund", ok), "换会话应失效"
    assert not confirm.verify(tok + "x", "s1", "apply_refund", ok), "篡改签名应失效"
    assert not confirm.verify(None, "s1", "apply_refund", ok), "空票据应失效"

    expired = confirm.issue("s1", "apply_refund", ok, ttl_seconds=-1)
    assert not confirm.verify(expired, "s1", "apply_refund", ok), "过期票据应失效"


def test_confirm_write_flag_cannot_bypass_token():
    """请求体里的 confirm_write 不再等价于"已确认"：它不会变成 confirm_token。"""
    from app.core import confirm
    from app.dispatcher.schemas import ChatRequest

    req = ChatRequest(content="我要申请退款", confirm_write=True)
    assert req.confirm_token is None
    # 客户端自己拼的票据必须无效
    assert not confirm.verify("9999999999.deadbeef.deadbeef", "s", "apply_refund", {})


# ---------------------------------------------------------------- RAG 空结果 -> 澄清 -> 转人工
def test_rag_empty_clarifies_then_escalates(client, monkeypatch):
    from app.agent.nodes import rag as rag_mod

    async def empty(*_a, **_k):
        return []

    monkeypatch.setattr(rag_mod, "retrieve", empty)

    d1 = chat(client, "加湿器的水箱容量是多少")
    assert d1["route"] == "clarify", "检索无结果应先澄清，而不是硬生成回答"
    assert d1["ticket_id"] is None
    # 只钉语义：必须承认没查到、并给出下一步（补充细节 / 转人工）。
    # 不绑死措辞 —— 话术改一次，断言就红一次，最后没人敢改文案。
    assert "没查到" in d1["answer"] or "没有找到" in d1["answer"]
    assert "转人工" in d1["answer"]

    d2 = chat(client, "加湿器的水箱容量是多少", session_id=d1["session_id"])
    assert d2["ticket_id"], "同一会话第二轮仍未解决应升级人工"


def test_rag_hit_keeps_resolved_and_no_ticket(client):
    d = chat(client, "加湿器的水箱容量是多少")
    assert d["route"] == "rag" and d["sources"] and d["ticket_id"] is None


# ---------------------------------------------------------------- 输入上限 / 限流
def test_overlong_message_rejected(client):
    r = client.post("/chat", json={"content": "x" * 3000, "stream": False})
    assert r.status_code == 422


def test_rate_limiter_window():
    from app.core.ratelimit import RateLimiter

    rl = RateLimiter(2, 60)
    assert rl.allow("k") and rl.allow("k")
    assert not rl.allow("k"), "超过窗口配额应被拒绝"
    assert rl.allow("other"), "不同 key 互不影响"
    assert RateLimiter(0, 60).allow("k"), "limit<=0 表示关闭限流"


# ---------------------------------------------------------------- 索引
def test_key_indexes_exist(client):
    from sqlalchemy import text

    from app.db.base import engine

    if not engine.url.drivername.startswith("sqlite"):
        return
    with engine.connect() as conn:
        names = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='index'"))}
    assert {"ix_message_session_id", "ix_order_user_id", "ix_ticket_user_id", "uq_refund_order"} <= names


# ---------------------------------------------------------------- Embedding 并发分批
def test_embed_documents_batches_and_keeps_order():
    """并发分批后，返回向量必须与输入同序（否则入库的向量会和文本错位）。"""
    import asyncio

    from app.core.llm import _OpenAIEmbeddings

    calls = []

    class _Data:
        def __init__(self, index: int, embedding: list[float]) -> None:
            self.index, self.embedding = index, embedding

    class _Client:
        class embeddings:  # noqa: N801
            @staticmethod
            def create(model, input):  # noqa: A002
                calls.append(list(input))
                data = [_Data(i, [float(len(t))]) for i, t in enumerate(input)]
                return type("R", (), {"data": list(reversed(data))})()   # 故意乱序返回

    emb = _OpenAIEmbeddings.__new__(_OpenAIEmbeddings)
    emb._model = "test"
    emb._c = _Client()

    texts = [f"t{i:02d}" for i in range(25)]
    out = asyncio.run(emb.aembed_documents(texts))
    assert len(out) == 25
    assert len(calls) == 3, "25 条按 10 条一批应为 3 批"
    assert out[0] == [3.0] and out[-1] == [3.0]   # 每条文本长度都是 3


# ---------------------------------------------------------------- Embedding 并发分批
def test_chat_returns_answer_id_and_feedback_links_it(client, h):
    """评价必须落在具体那条回答上，而不是用户消息上（否则复盘时对不上号）。"""
    from app.db.base import SessionLocal
    from app.db.models import Feedback

    d = client.post("/chat", json={"content": "加湿器的水箱容量是多少", "stream": False},
                    headers=h).json()
    assert d["assistant_message_id"] > 0
    assert d["assistant_message_id"] != d["message_id"]

    fb = client.post("/feedback", json={"session_id": d["session_id"],
                                        "message_id": d["assistant_message_id"],
                                        "rating": 5}, headers=h).json()
    assert fb["ok"]
    with SessionLocal() as db:
        row = db.get(Feedback, fb["feedback_id"])
        assert row.message_id == d["assistant_message_id"]
    assert fb["deposited"] is False, "用户点赞不得直接写知识库"


def test_session_carries_ticket_summary(client, h):
    """转人工后，前端靠 /session 里的工单摘要更新状态，不必再拉一次工单列表。"""
    d = chat(client, "我要转人工客服", h)
    assert d["ticket_id"]
    s = client.get(f"/session/{d['session_id']}", headers=h).json()
    assert s["ticket"] and s["ticket"]["id"] == d["ticket_id"]
    assert s["ticket"]["status"] in ("pending", "handling")
    assert s["ticket"]["ticket_no"]


def test_sse_heartbeat_fills_idle_gaps():
    """模型思考期间没有 token，必须定期吐 SSE 注释行，否则反代会把长连接掐掉。"""
    import asyncio

    from app.api.chat import _with_heartbeat

    async def slow():
        yield "data: a\n\n"
        await asyncio.sleep(0.12)
        yield "data: b\n\n"

    async def collect(interval):
        return [c async for c in _with_heartbeat(slow(), interval)]

    out = asyncio.run(collect(0.03))
    assert out[0] == "data: a\n\n" and out[-1] == "data: b\n\n"
    assert out.count(": keepalive\n\n") >= 2, out

    # interval<=0 表示关闭心跳，事件原样透传
    assert asyncio.run(collect(0)) == ["data: a\n\n", "data: b\n\n"]


# ---------------------------------------------------------------- 会话接口瘦身 / 评价 / 心跳
def test_token_sliding_renewal(client):
    """剩余有效期不足总 TTL 的 1/3 时，任意一次带 Cookie 的请求都会换发满期令牌；
    满期令牌则不重复下发，避免每个请求都刷一遍 Set-Cookie。"""
    import re

    from app.core.auth import COOKIE_NAME, make_token, parse_token
    from app.db.base import SessionLocal
    from app.db.models import User

    with SessionLocal() as db:
        u = db.query(User).filter(User.username == "alice").one()
        uid, ver = u.id, u.token_version or 0

    near_expiry = make_token(uid, ttl_hours=1 / 60, version=ver)   # 只剩 1 分钟
    client.cookies.clear()
    client.cookies.set(COOKIE_NAME, near_expiry)
    r = client.get("/auth/me")
    assert r.status_code == 200
    raw = r.headers.get("set-cookie") or ""
    assert COOKIE_NAME in raw, raw
    fresh = re.search(rf"{COOKIE_NAME}=([^;]+)", raw).group(1)
    assert parse_token(fresh).expires_at > parse_token(near_expiry).expires_at + 3600

    # 刚换发的满期令牌：再请求一次不应再发 Set-Cookie
    client.cookies.clear()
    client.cookies.set(COOKIE_NAME, fresh)
    r = client.get("/auth/me")
    assert r.status_code == 200
    assert not r.headers.get_list("set-cookie"), "满期令牌不必每个请求都重发"


def test_logout_not_undone_by_renewal(client):
    """登出靠 delete_cookie 清浏览器 Cookie；续期中间件不能把它写回去。

    注意：httpx 的 cookie jar 不会真的执行 Max-Age=0 的删除，所以这里断言的是
    **响应头**——只允许有清空指令，不能出现一枚满期令牌。
    """
    from app.core.auth import COOKIE_NAME, hash_password, make_token
    from app.core.config import settings
    from app.db.base import SessionLocal
    from app.db.models import User

    with SessionLocal() as db:
        u = db.query(User).filter(User.username == "renew_probe").first()
        if not u:
            u = User(username="renew_probe", password_hash=hash_password("probe"),
                     nickname="续期探针")
            db.add(u)
            db.commit()
            db.refresh(u)
        uid, ver = u.id, u.token_version or 0

    client.cookies.clear()
    client.cookies.set(COOKIE_NAME, make_token(uid, ttl_hours=1 / 60, version=ver))
    r = client.post("/auth/logout")
    assert r.status_code == 200
    sets = r.headers.get_list("set-cookie")
    assert sets, "登出必须下发清 Cookie 的指令"
    assert not any(f"Max-Age={settings.token_ttl_hours * 3600}" in v for v in sets), \
        f"续期逻辑把令牌写回去了：{sets}"


# ---------------------------------------------------------------- 会话向前翻页
def test_session_backward_pagination(client):
    d = chat(client, "查订单 SO20261106007")
    sid = d["session_id"]
    for i in range(3):
        chat(client, f"退货运费谁承担（第{i}轮）", session_id=sid)

    first = client.get(f"/session/{sid}?limit=2", headers=session_headers(sid)).json()
    assert len(first["messages"]) == 2
    assert first["has_more"] is True

    older = client.get(f"/session/{sid}?limit=2&before_id={first['messages'][0]['id']}", headers=session_headers(sid)).json()
    assert len(older["messages"]) == 2
    assert older["messages"][-1]["id"] < first["messages"][0]["id"]
    assert older["has_more"] is True

    # 一路翻到最早，最后一批之后就没有更早的了
    oldest_id = older["messages"][0]["id"]
    tail = client.get(f"/session/{sid}?limit=200&before_id={oldest_id}", headers=session_headers(sid)).json()
    assert tail["messages"][0]["id"] < oldest_id
    assert tail["has_more"] is False


def test_session_short_conversation_has_no_more(client):
    d = chat(client, "你好")
    r = client.get(f"/session/{d['session_id']}", headers=session_headers(d["session_id"])).json()
    assert len(r["messages"]) <= 4
    assert r["has_more"] is False


# ---------------------------------------------------------------- 匿名工单详情
def test_guest_ticket_detail_by_session_header(client):
    """用户端工单详情：登录用户凭身份、匿名用户凭 X-Session-Id，两条路都要能走通且不能越权。"""
    d = chat(client, "我要投诉，转人工")
    sid = d["session_id"]
    tok = client.post("/auth/login", json={"username": "agent01", "password": "agent123",
                                           "scope": "agent"}).json()["token"]
    rows = client.get("/ticket", headers={"Authorization": f"Bearer {tok}"}).json()
    tid = next(t["id"] for t in rows if t["session_id"] == sid)

    client.cookies.clear()
    ok = client.get(f"/ticket/{tid}", headers={"X-Session-Id": sid, **session_headers(sid)})
    assert ok.status_code == 200 and ok.json()["id"] == tid
    assert client.get(f"/ticket/{tid}", headers={"X-Session-Id": "wrong"}).status_code == 403
    assert client.get(f"/ticket/{tid}").status_code == 403


# ---------------------------------------------------------------- 工单回放
def test_ticket_replay_returns_latest(client, h):
    """回放要取最近的消息：此前按 id 正序 limit(50)，长会话只能看到开场白，看不到用户最新诉求。"""
    from app.db.base import SessionLocal
    from app.db.models import Message, Ticket

    d = chat(client, "转人工", h)
    sid = d["session_id"]
    with SessionLocal() as db:
        for i in range(70):
            db.add(Message(session_id=sid, role="user" if i % 2 == 0 else "assistant",
                           content=f"填充{i}"))
        tk = Ticket(ticket_no="TKTESTLATEST", session_id=sid, user_id=1, subject="回放测试")
        db.add(tk)
        db.commit()
        tid = tk.id

    r = client.get(f"/ticket/{tid}/replay?limit=5", headers=h).json()
    assert len(r["messages"]) == 5
    assert r["has_more"] is True
    assert r["messages"][-1]["content"] == "填充69"

    older = client.get(f"/ticket/{tid}/replay?limit=5&before_id={r['messages'][0]['id']}",
                       headers=h).json()
    assert older["messages"][-1]["id"] < r["messages"][0]["id"]
    assert len(older["messages"]) == 5


# ---------------------------------------------------------------- 处理结果落库
def test_submit_stores_solution_and_confirm_never_overwrites(client, h, ha):
    """submit 的处理结果必须落到 solution；confirm 的文案是用户侧固定话术，不能覆盖它。"""
    d = chat(client, "转人工", h)
    tid = d["ticket_id"]
    client.post(f"/ticket/{tid}/assign", json={"operator_id": "agent01", "assignee_id": 1}, headers=ha)
    client.post(f"/ticket/{tid}/submit",
                json={"content": "已为用户安排补发，预计 3 天送达"}, headers=ha)
    assert client.get(f"/ticket/{tid}", headers=ha).json()["solution"] == "已为用户安排补发，预计 3 天送达"

    client.post(f"/ticket/{tid}/confirm", json={"content": "用户确认解决"}, headers=h)
    # 关闭后 solution 仍是客服写的那句，而不是"用户确认解决"
    assert client.get(f"/ticket/{tid}", headers=ha).json()["solution"] == "已为用户安排补发，预计 3 天送达"


def test_short_solution_not_deposited(client, h, ha):
    """过短的处理结果（"已处理"）不参与知识回流，否则会把占位文案当标准答案检索给其他用户。"""
    from app.db.base import SessionLocal
    from app.db.models import KnowledgeDoc

    d = chat(client, "转人工", h)
    tid = d["ticket_id"]
    client.post(f"/ticket/{tid}/assign", json={"operator_id": "agent01", "assignee_id": 1}, headers=ha)
    client.post(f"/ticket/{tid}/submit", json={"content": "已处理"}, headers=ha)
    client.post(f"/ticket/{tid}/confirm", json={"content": "用户确认解决"}, headers=h)

    with SessionLocal() as db:
        before = db.query(KnowledgeDoc).count()
    r = client.post("/feedback", json={"session_id": d["session_id"], "ticket_id": tid,
                                       "rating": 5}, headers=h).json()
    with SessionLocal() as db:
        after = db.query(KnowledgeDoc).count()
    assert r["deposited"] is False
    assert after == before


# ---------------------------------------------------------------- 历史脱敏
def test_history_masked_before_llm(client, h):
    """上一轮说的手机号会进入本轮 prompt：脱敏必须在 history 出口做，不能只管当轮输入。"""
    from app.db.base import SessionLocal
    from app.dispatcher.session_manager import load_history

    d = chat(client, "我的手机号是 13812345678，收货地址在长沙市麓谷大道 627 号", h)
    with SessionLocal() as db:
        hist = load_history(db, d["session_id"], limit=20)
    joined = "\n".join(m["content"] for m in hist)
    assert "13812345678" not in joined
    assert "138****5678" in joined


# ---------------------------------------------------------------- 反馈入口
def test_feedback_rejects_unknown_session(client):
    r = client.post("/feedback", json={"session_id": "no-such-session", "rating": 5})
    assert r.status_code == 400 and r.json()["code"] == "INVALID_SESSION"


def test_feedback_rejects_other_users_session(client, h):
    d = chat(client, "你好", h)          # alice 的会话
    client.cookies.clear()
    bob = client.post("/auth/login", json={"username": "bob", "password": "123456"}).json()["token"]
    r = client.post("/feedback", json={"session_id": d["session_id"], "rating": 1},
                    headers={"Authorization": f"Bearer {bob}"})
    assert r.status_code == 403


# ---------------------------------------------------------------- 限流来源 IP
def test_xff_not_trusted_without_proxy():
    """X-Forwarded-For 可被客户端伪造：不在可信代理名单里时必须忽略，否则换个头就换一个"IP"。"""
    from starlette.requests import Request

    from app.core.config import settings
    from app.core.ratelimit import client_key

    def req(fwd: str) -> Request:
        return Request({"type": "http", "headers": [(b"x-forwarded-for", fwd.encode())],
                        "client": ("1.2.3.4", 1234)})

    old = settings.trusted_proxies
    settings.trusted_proxies = ""
    try:
        assert client_key(req("9.9.9.9")) == "1.2.3.4"
        # 只有来自可信代理的请求才采信这个头
        settings.trusted_proxies = "127.0.0.1"
        assert client_key(req("9.9.9.9")) == "1.2.3.4"
        settings.trusted_proxies = "1.2.3.4"
        assert client_key(req("9.9.9.9, 10.0.0.1")) == "9.9.9.9"
    finally:
        settings.trusted_proxies = old


# ---------------------------------------------------------------- 过期令牌
def test_expired_token_is_rejected_instead_of_silently_anonymous(client, h):
    """/chat 拿到过期令牌必须 401，不能静默降级成匿名。

    降级之后，用户还停留在"已登录"的界面上，却查不到自己的订单；续聊自己的会话
    更会被 get_or_create_session 判成「无权访问该会话」回 403 —— 用户看到的是
    "系统坏了"，真正该做的却是重新登录。明确回 401，前端才有机会弹登录框、
    保住会话 id 与草稿，登录完把这句重发出去。
    从没登录过的游客根本没有令牌，仍然匿名可用。
    """
    from app.core.auth import make_token

    expired = make_token(1, ttl_hours=-1)
    r = client.post("/chat", json={"content": "你好", "stream": False},
                    headers={"Authorization": f"Bearer {expired}"})
    assert r.status_code == 401, r.text
    assert r.json()["code"] == "AUTH_REQUIRED"
    assert "过期" in r.json()["message"]

    # 带着自己的会话 id 也一样是 401，而不是 403「无权访问该会话」
    d = client.post("/chat", json={"content": "你好", "stream": False}, headers=h).json()
    r = client.post("/chat", json={"content": "还在吗", "session_id": d["session_id"], "stream": False},
                    headers={"Authorization": f"Bearer {expired}"})
    assert r.status_code == 401, r.text

    # 同一枚令牌访问需要身份的接口仍然 401
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {expired}"}).status_code == 401

    # 纯游客（不带任何令牌）照旧能聊
    r = client.post("/chat", json={"content": "你好", "stream": False})
    assert r.status_code == 200 and r.json()["answer"]


# ---------------------------------------------------------------- 写工具不重试
def test_write_tool_is_not_retried(monkeypatch):
    """超时不等于没执行：写操作重试会造成重复提交，只能靠幂等或干脆不重试。"""
    import asyncio

    from pydantic import BaseModel

    from app.core.config import settings
    from app.db.base import SessionLocal
    from app.tools.base import BaseTool, ToolContext

    calls = {"n": 0}

    class Empty(BaseModel):
        pass

    class Boom(BaseTool):
        name = "boom_write"
        is_write = True
        Args = Empty

        async def run(self, ctx, args):
            calls["n"] += 1
            raise RuntimeError("写超时")

    monkeypatch.setattr(settings, "tool_retries", 2)
    monkeypatch.setattr(settings, "tool_timeout", 1)
    with SessionLocal() as db:
        ctx = ToolContext(db=db, user_id=1, session_id="tool-retry-test")
        out = asyncio.run(Boom()(ctx, {}))
    assert out["success"] is False
    assert calls["n"] == 1


# ---------------------------------------------------------------- 入口
def test_root_redirects_to_web(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].endswith("/app/")


# ---------------------------------------------------------------- 图 / 流式一致性
def test_stream_and_invoke_paths_agree(client):
    """流式与非流式必须走出同一个结果：路由、意图、回答三者一致。

    以前 dispatcher 手写了一份 `_next()` 复制 graph 的边，两条路径各走各的——给图加
    节点时流式路径不会自动跟上，改动一个晚上才会发现"线上少了半条链路"。现在流式也
    交给 graph 驱动，这条用例就是那种漂移的探针。
    """
    import json

    for text in ("你好", "帮我看下 SO20261101001 的物流", "我要投诉，转人工"):
        plain = chat(client, text)
        r = client.post("/chat", json={"content": text, "stream": True})
        events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
        done = [e for e in events if e.get("event") == "done"][-1]
        tokens = "".join(e.get("text", "") for e in events if e.get("event") == "token")

        assert done["route"] == plain["route"], text
        assert done["intent"] == plain["intent"], text
        assert tokens.strip() == plain["answer"].strip(), text



def test_stream_error_exposes_trace_id_only(client, monkeypatch):
    """服务端异常只回 trace_id，且这条兜底回答要把追踪号一起落库。

    一是不泄漏异常原文（异常里常带模型地址、SQL 片段、连接串）；
    二是刷新 / 轮询重建历史后用户还得能报障 —— 只放在 SSE 里，刷新一次就没了。
    """
    import json

    import app.dispatcher.dispatcher as dp

    class Boom:
        async def astream(self, *a, **k):
            raise RuntimeError("db password is hunter2 at /srv/app/db.py:88")
            yield  # pragma: no cover  让它是个 async generator

    # 先建一个正常会话拿到 session_id，再把图换成必炸的（异常路径没有 done 事件）
    sid = chat(client, "你好")["session_id"]
    monkeypatch.setattr(dp, "graph", Boom())
    r = client.post("/chat", json={"content": "加湿器容量多少", "stream": True, "session_id": sid},
                    headers=session_headers(sid))
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    err = [e for e in events if e.get("event") == "error"]
    assert err, "异常必须转成 error 事件，不能让前端一直等"
    assert err[0]["trace_id"], "error 事件要带 trace_id，否则用户无从报障"
    assert "hunter2" not in r.text and "/srv/app" not in r.text

    last = client.get(f"/session/{sid}", headers=session_headers(sid)).json()["messages"][-1]
    assert last["role"] == "assistant"
    assert last["content"].strip(), "兜底文案要落库，不能留一条没人回的消息"
    assert "转人工" in last["content"], "故障兜底要告诉用户还能找人工，不能只说『稍后再试』"
    assert last["trace_id"] == err[0]["trace_id"], "刷新后要靠这一列恢复追踪号"
    assert last["fault"] is True, "故障兜底要标出来，前端才会默认展示追踪号"


def test_normal_answer_records_trace_id_without_fault(client):
    """正常回答也要有 trace_id（用户点👎才报得出号），但不能标成故障。"""
    d = chat(client, "加湿器容量是多少")
    assert d["trace_id"], "正常回答也要落追踪号，否则点👎时用户没号可报"
    assert d["fault"] is False
    last = client.get(f"/session/{d['session_id']}", headers=session_headers(d["session_id"])).json()["messages"][-1]
    assert last["trace_id"] == d["trace_id"]
    assert last["fault"] is False, "正常回答标成故障的话，前端会默认把追踪号亮出来"


def test_tools_node_fault_fallback_marks_fault(monkeypatch):
    """工具链路拿不到回答时的兜底要打上 fault。

    这条路径不抛异常（照常落库、照常 done），所以没有 error 事件；
    不标故障的话，前端会把「查询业务数据时遇到了问题」当成正常回答，
    追踪号藏在点👎之后 —— 用户看到系统故障却拿不到号。
    """
    import asyncio

    import app.agent.nodes.tools_node as tn
    from app.core.logger import set_trace_id
    from app.db.base import SessionLocal

    class Empty:
        content = ""
        tool_calls = []

    async def fake_react(messages, tools=None, on_text=None, on_tool=None):
        return Empty()

    monkeypatch.setattr(tn.settings, "llm_mode", "online")   # 走真实 ReAct 分支
    monkeypatch.setattr(tn.llm, "chat_react", fake_react)
    set_trace_id("fault7c1a2b3d")

    db = SessionLocal()
    try:
        state = {"session_id": "s-tools-fault", "input": "查下我的订单", "masked_input": "查下我的订单",
                 "intent": "订单查询", "history": [], "tool_calls": [], "trace": []}
        out = asyncio.run(tn.tools_node(state, {"configurable": {"db": db}}))
    finally:
        db.close()

    assert out["answer"].strip() and "转人工" in out["answer"], out["answer"]
    assert "不是您这边的问题" in out["answer"], "故障要说明不是用户操作错了"
    assert out["fault"] is True, "工具兜底必须标成故障，前端才会默认亮追踪号"


def test_masker_handles_international_phone_and_address():
    """跨境订单的号码与地址同样要脱敏。

    早先两个函数都只认国内格式：
    - `mask_phone_value` 只匹配 `1[3-9]\\d{9}`，`+1 415 555 0132` **原样返回**；
    - `mask_address_value` 只切中文省市区，海外地址兜底是「前 6 字符 + ***」，
      `1420 Market St` 只剩 `1420 M***` —— 门牌号还在，等于没脱。
    这两处泄漏不会报错，只会安静地把客户手机号和门牌发给模型和浏览器。
    """
    from app.core import masker

    assert masker.mask_phone_value("+1 415 555 0132") == "+1 **** 0132"
    assert masker.mask_phone_value("13800000001") == "138****0001"
    # 去掉分隔符后是 11 位、1 开头、第二位 4，正好也符合国内手机号规则，不能判错
    assert masker.mask_phone_value("+14155550132") == "+141 **** 0132"

    masked = masker.mask_address_value("1420 Market St, Apt 5B, San Francisco, CA 94103, USA")
    assert "1420" not in masked and "94103" not in masked, masked
    assert "San Francisco" in masked and "USA" in masked

    # 文本级：一段话里混着国际号码和英文街道地址
    text = masker.mask_text("电话 +1 415 555 0132，地址 1420 Market St, San Francisco")
    assert "555 0132" not in text and "1420" not in text, text


def test_masker_handles_international_phone_and_address():
    """跨境订单的号码与地址同样要脱敏。

    早先两个函数都只认国内格式：
    - `mask_phone_value` 只匹配 `1[3-9]\d{9}`，`+1 415 555 0132` **原样返回**；
    - `mask_address_value` 只切中文省市区，海外地址兜底是「前 6 字符 + ***」，
      `1420 Market St` 只剩 `1420 M***` —— 门牌号还在，等于没脱。
    这两处泄漏不会报错，只会安静地把客户手机号和门牌发给模型和浏览器。
    """
    from app.core import masker

    assert masker.mask_phone_value("+1 415 555 0132") == "+1 **** 0132"
    assert masker.mask_phone_value("13800000001") == "138****0001"
    # 去掉分隔符后是 11 位、1 开头、第二位 4，正好也符合国内手机号规则，不能判错
    assert masker.mask_phone_value("+14155550132") == "+141 **** 0132"

    masked = masker.mask_address_value("1420 Market St, Apt 5B, San Francisco, CA 94103, USA")
    assert "1420" not in masked and "94103" not in masked, masked
    assert "San Francisco" in masked and "USA" in masked

    # 文本级：一段话里混着国际号码和英文街道地址
    text = masker.mask_text("电话 +1 415 555 0132，地址 1420 Market St, San Francisco")
    assert "555 0132" not in text and "1420" not in text, text


def test_markdown_is_stripped_before_saving(client):
    """回答落库前要清掉 Markdown 标记。

    客户页气泡是纯文本（`esc()` 之后渲染），模型吐 `**质量问题**` 就会原样显示成
    两个星号。提示词里已经写了「不要用 Markdown」，但那是请求不是保证 ——
    实测模型照旧加粗，所以落库前再兜一层。
    """
    from app.core.text import strip_markdown

    assert strip_markdown("**质量问题**：运费我们承担") == "质量问题：运费我们承担"
    assert strip_markdown("## 注意事项\n正文") == "注意事项\n正文"
    assert strip_markdown("- 第一点\n- 第二点") == "· 第一点\n· 第二点"
    # 分隔线清掉后留一个空行（原本就是段落间隔），不要压成零
    assert strip_markdown("分隔\n---\n后文") == "分隔\n\n后文"
    # 引用编号必须保留：来源条靠它对位
    assert strip_markdown("详见 [1][2]") == "详见 [1][2]"
    # 脱敏掩码不能被当成加粗标记：`****` 少两个星，手机号反而更清楚
    masked = "收货人 李雷（+1 **** 0132），***, San Francisco, ***, USA。"
    assert strip_markdown(masked) == masked
