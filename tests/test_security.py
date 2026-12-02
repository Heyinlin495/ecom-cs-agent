"""安全与权限：越权访问、匿名操作、令牌、密码存储。"""
import io
import time

from tests.conftest import chat, session_headers


def _bob(client):
    tok = client.post("/auth/login", json={"username": "bob", "password": "123456"}).json()["token"]
    return {"Authorization": f"Bearer {tok}"}


def test_anonymous_cannot_read_or_operate_others_ticket(client, h):
    tid = chat(client, "转人工", h)["ticket_id"]
    assert client.get(f"/ticket/{tid}").status_code == 401
    assert client.get(f"/ticket/{tid}/replay").status_code == 401
    assert client.post(f"/ticket/{tid}/close", json={}).status_code == 401


def test_other_user_cannot_access_ticket(client, h):
    tid = chat(client, "转人工", h)["ticket_id"]
    hb = _bob(client)
    assert client.get(f"/ticket/{tid}", headers=hb).status_code == 403
    assert client.post(f"/ticket/{tid}/confirm", json={}, headers=hb).status_code == 403


def test_customer_cannot_do_agent_actions(client, h):
    tid = chat(client, "转人工", h)["ticket_id"]
    for action in ("assign", "close", "reply", "submit", "transfer"):
        r = client.post(f"/ticket/{tid}/{action}", json={"content": "x"}, headers=h)
        assert r.status_code == 403, action


def test_anonymous_ticket_accessible_with_session_header(client):
    d1 = chat(client, "请帮我写一首关于火星的诗")
    d2 = chat(client, "还是那首诗", session_id=d1["session_id"])
    tid = d2["ticket_id"]
    sid = d1["session_id"]
    assert client.get(f"/ticket/{tid}").status_code == 403
    # 光有 sid 不再放行：sid 会进 URL / 日志 / 截图，不是访问凭据（口径与 /session 一致）
    r = client.get(f"/ticket/{tid}", headers={"X-Session-Id": sid})
    assert r.status_code == 403 and r.json()["code"] == "SESSION_CLAIM_REQUIRED"
    assert client.get(f"/ticket/{tid}",
                      headers={"X-Session-Id": sid, **session_headers(sid)}).status_code == 200


def test_anonymous_ticket_wrong_claim_rejected(client):
    """sid 对上但钥匙不对（伪造 / 别的会话的钥匙）：同样拒绝。"""
    d1 = chat(client, "请帮我写一首关于火星的诗")
    d2 = chat(client, "还是那首诗", session_id=d1["session_id"])
    tid = d2["ticket_id"]
    other = chat(client, "你好")          # 另一个匿名会话的合法钥匙，不能开这扇门
    r = client.get(f"/ticket/{tid}", headers={"X-Session-Id": d1["session_id"],
                                              "X-Claim": session_headers(other["session_id"])["X-Claim"]})
    assert r.status_code == 403 and r.json()["code"] == "SESSION_CLAIM_REQUIRED"


def test_knowledge_write_requires_agent(client, h):
    files = {"file": ("x.txt", io.BytesIO("恶意内容".encode()), "text/plain")}
    assert client.post("/knowledge/upload", files=files, data={"collection": "faq"}).status_code == 401
    files = {"file": ("x.txt", io.BytesIO("恶意内容".encode()), "text/plain")}
    assert client.post("/knowledge/upload", files=files, data={"collection": "faq"}, headers=h).status_code == 403
    assert client.delete("/knowledge/documents/1", headers=h).status_code == 403


def test_upload_filename_traversal_is_neutralised(client, ha):
    from app.core.config import settings

    files = {"file": ("../../evil.txt", io.BytesIO("路径穿越测试".encode()), "text/plain")}
    r = client.post("/knowledge/upload", files=files, data={"collection": "faq"}, headers=ha)
    assert r.status_code == 200
    assert not (settings.upload_dir.parent.parent / "evil.txt").exists()


def test_cannot_continue_other_users_session(client, h):
    sid = chat(client, "加湿器容量多大", h)["session_id"]
    r = client.post("/chat", json={"content": "hi", "stream": False, "session_id": sid})
    assert r.status_code == 403
    r = client.post("/chat", json={"content": "hi", "stream": False, "session_id": sid}, headers=_bob(client))
    assert r.status_code == 403


def test_token_tamper_and_expiry():
    from app.core.auth import make_token, parse_token
    from app.core.exceptions import AuthError

    tok = make_token(1)
    assert parse_token(tok).user_id == 1
    uid, ver, exp, sig = tok.split(".")
    for bad in (f"2.{ver}.{exp}.{sig}",                 # 换用户
                f"{uid}.9.{exp}.{sig}",                 # 换令牌版本（伪造"未吊销"）
                f"{uid}.{ver}.{int(exp) + 999}.{sig}",  # 改过期时间
                "1.0.abc", "garbage"):
        try:
            parse_token(bad)
            raise AssertionError(bad)
        except AuthError:
            pass
    expired = make_token(1, ttl_hours=-1)
    try:
        parse_token(expired)
        raise AssertionError("expired token accepted")
    except AuthError:
        pass


def test_password_is_salted_and_legacy_upgraded(client):
    import hashlib

    from app.core.auth import hash_password, login, verify_password
    from app.db.base import SessionLocal
    from app.db.models import User

    a, b = hash_password("123456"), hash_password("123456")
    assert a != b and verify_password("123456", a) and not verify_password("x", a)
    with SessionLocal() as db:
        u = db.query(User).filter(User.username == "carol").first()
        u.password_hash = hashlib.sha256(b"123456").hexdigest()   # 模拟旧库
        db.commit()
        login(db, "carol", "123456")
        db.refresh(u)
        assert u.password_hash.startswith("pbkdf2_sha256$")


def test_stream_tools_route_keeps_tool_answer(client, h):
    """流式模式下查订单要返回工具结果，而不是被回答节点覆盖成"没查到"。"""
    import json

    r = client.post("/chat", json={"content": "帮我查一下订单 SO20261101001", "stream": True}, headers=h)
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    text = "".join(e.get("text", "") for e in events if e.get("event") == "token")
    assert "星空气氛加湿器" in text
    done = next(e for e in events if e.get("event") == "done")
    assert done["route"] == "tools"


def test_tool_failure_counts_as_unresolved(client):
    """未登录查订单（工具返回需登录）不应算作"已解决"。"""
    from app.db.base import SessionLocal
    from app.db.models import Session as ChatSession

    d = chat(client, "帮我查一下订单 SO20261101001")
    with SessionLocal() as db:
        assert db.get(ChatSession, d["session_id"]).unresolved_rounds == 1


def test_unhandled_error_returns_json(client):
    assert client.get("/ticket/abc").status_code == 422


# ---------------------------------------------------------------- Cookie 登录态 / 吊销
def test_login_sets_httponly_cookie_and_me_works(client):
    """令牌下发为 httpOnly + SameSite=Lax 的 Cookie，前端 JS 读不到。"""
    r = client.post("/auth/login", json={"username": "alice", "password": "123456"})
    cookie = r.headers.get("set-cookie", "").lower()
    assert "qs_token=" in cookie
    assert "httponly" in cookie, cookie
    assert "samesite=lax" in cookie, cookie

    me = client.get("/auth/me")            # 不带任何头，只靠浏览器自动携带的 Cookie
    assert me.status_code == 200
    assert me.json()["username"] == "alice"


def test_logout_revokes_issued_tokens(client):
    """登出必须让服务端已签发的令牌立刻失效，而不是只清前端存储。"""
    tok = client.post("/auth/login", json={"username": "bob", "password": "123456"}).json()["token"]
    hb = {"Authorization": f"Bearer {tok}"}
    assert client.get("/auth/me", headers=hb).status_code == 200

    assert client.post("/auth/logout", headers=hb).status_code == 200
    # 旧令牌（含 Cookie 之外的 Bearer）全部失效
    assert client.get("/auth/me", headers=hb).status_code == 401

    # 重新登录拿到新版本令牌，可正常使用
    tok2 = client.post("/auth/login", json={"username": "bob", "password": "123456"}).json()["token"]
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {tok2}"}).status_code == 200


def test_agent_scope_rejects_customer_account(client):
    """客服工作台入口不允许客户账号登录，且失败时不应下发任何 Cookie。"""
    r = client.post("/auth/login", json={"username": "alice", "password": "123456", "scope": "agent"})
    assert r.status_code == 403
    assert "set-cookie" not in {k.lower() for k in r.headers}


def test_agent_and_web_cookies_do_not_collide(client):
    """同源演示：客户聊天端与客服工作台各用一个 Cookie，靠 X-Client 区分。"""
    client.post("/auth/login", json={"username": "alice", "password": "123456"})
    client.post("/auth/login", json={"username": "agent01", "password": "agent123", "scope": "agent"})

    assert client.get("/auth/me").json()["username"] == "alice"
    assert client.get("/auth/me", headers={"X-Client": "agent"}).json()["username"] == "agent01"


def test_weak_iteration_hash_is_upgraded_on_login():
    """PBKDF2 迭代次数低于当前标准的旧哈希，登录成功后自动重算。"""
    import hashlib
    import secrets as _secrets

    from app.core.auth import _ITERATIONS, login
    from app.db.base import SessionLocal
    from app.db.models import User

    salt = _secrets.token_hex(16)
    legacy = hashlib.pbkdf2_hmac("sha256", b"123456", salt.encode(), 120_000).hex()
    with SessionLocal() as db:
        u = db.query(User).filter(User.username == "dave").first()
        if u is None:
            u = User(username="dave", password_hash="", nickname="Dave")
            db.add(u)
            db.commit()
        u.password_hash = f"pbkdf2_sha256$120000${salt}${legacy}"
        db.commit()
        login(db, "dave", "123456")
        db.refresh(u)
    assert u.password_hash.startswith(f"pbkdf2_sha256${_ITERATIONS}$"), u.password_hash
