from tests.conftest import chat
"""接口契约与会话/知识库接口。"""
import io


def test_health(client):
    assert client.get("/health").json()["status"] == "ok"


def test_swagger_available(client):
    assert client.get("/docs").status_code == 200
    assert client.get("/openapi.json").status_code == 200


def test_login_wrong_password(client):
    r = client.post("/auth/login", json={"username": "alice", "password": "wrong"})
    assert r.status_code == 401 and r.json()["code"] == "AUTH_REQUIRED"


def test_session_requires_valid_token(client, h):
    # 不存在的会话直接 404，不泄露"是否需要登录"
    assert client.get("/session/xxx").status_code == 404
    assert client.get("/session/xxx", headers={"Authorization": "Bearer 1.bad"}).status_code == 401


def test_session_of_logged_in_user_not_public(client, h):
    # 登录用户的会话只能本人访问；匿名会话才允许凭 session_id 读取（供用户端轮询客服回复）
    d = chat(client, "加湿器的水箱容量是多少", h)
    assert client.get(f"/session/{d['session_id']}", headers=h).status_code == 200
    assert client.get(f"/session/{d['session_id']}").status_code == 403


def test_session_history(client, h):
    d = chat(client, "帮我查一下订单 SO20261101001", h)
    r = client.get(f"/session/{d['session_id']}", headers=h).json()
    roles = [m["role"] for m in r["messages"]]
    assert roles == ["user", "assistant"]
    # 轮询默认不返回决策轨迹（省一次 SELECT + 一大段 JSON）
    assert r["messages"][1]["trace"] is None
    full = client.get(f"/session/{d['session_id']}", params={"include_trace": 1}, headers=h).json()
    assert full["messages"][1]["trace"]["steps"], "显式要求时应带决策轨迹"


def test_knowledge_upload_txt(client, ha):
    files = {"file": ("t.txt", io.BytesIO("测试知识：地球是圆的。".encode()), "text/plain")}
    r = client.post("/knowledge/upload", files=files, data={"collection": "faq", "title": "测试"}, headers=ha)
    assert r.status_code == 200 and r.json()["chunk_count"] == 1
    docs = client.get("/knowledge/documents", params={"collection": "faq"}, headers=ha).json()
    assert any(d["title"] == "测试" for d in docs)


def test_knowledge_upload_rejects_bad_type(client, ha):
    files = {"file": ("t.exe", io.BytesIO(b"MZ"), "application/octet-stream")}
    r = client.post("/knowledge/upload", files=files, data={"collection": "faq"}, headers=ha)
    assert r.status_code == 400 and r.json()["code"] == "UNSUPPORTED_FILE"


def test_knowledge_upload_rejects_bad_collection(client, ha):
    files = {"file": ("t.txt", io.BytesIO(b"x"), "text/plain")}
    r = client.post("/knowledge/upload", files=files, data={"collection": "nope"}, headers=ha)
    assert r.status_code == 400 and r.json()["code"] == "INVALID_COLLECTION"


def test_empty_message_rejected(client):
    r = client.post("/chat", json={"content": "   ", "stream": False})
    assert r.status_code == 400 and r.json()["code"] == "EMPTY_MESSAGE"


def test_feedback_validation(client):
    r = client.post("/feedback", json={"session_id": "s", "rating": 10})
    assert r.status_code == 422


def test_manual_ticket_create(client, h):
    # 工单必须挂在真实会话上：悬空 session_id 会建出「回放为空、也无法按会话去重」的孤儿工单
    sid = chat(client, "我要手动建个工单", h)["session_id"]
    r = client.post("/ticket", json={"session_id": sid, "subject": "手动工单", "description": "测试"}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "pending"

    # 空 session_id（前端还没开始对话就右键举报）必须被挡下
    assert client.post("/ticket", json={"session_id": "", "subject": "x"}, headers=h).status_code == 400
    # 不存在的会话同样拒绝
    assert client.post("/ticket", json={"session_id": "no-such-session", "subject": "x"},
                       headers=h).status_code == 400
