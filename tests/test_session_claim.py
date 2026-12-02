"""匿名会话访问凭证：读 / 写 / 认领三条越权路径，以及钥匙轮换。

背景：`sid` 以前是裸 bearer token —— 拿到（截图、客服转发链接、`?sid=` 进访问日志）
就能读完整段含地址电话的对话，登录后还能把会话认领走。现在匿名会话另发一把钥匙，
只存客户端、库里只留 sha256；认领改成显式接口，且认领后轮换。
"""
from __future__ import annotations

from tests.conftest import CLAIMS, chat

from app.db.base import SessionLocal
from app.db.models import Session as ChatSession


def _claim_of(sid: str) -> str:
    return CLAIMS[sid]


# ---------------------------------------------------------------- 读
def test_anonymous_session_requires_claim(client):
    sid = chat(client, "你好")["session_id"]
    assert _claim_of(sid), "新建匿名会话必须下发钥匙"
    # 有 sid 没钥匙 = 打不开（以前这里直接 200，返回整段历史）
    r = client.get(f"/session/{sid}")
    assert r.status_code == 403
    assert r.json()["code"] == "SESSION_CLAIM_REQUIRED"
    # 钥匙不对也不行
    assert client.get(f"/session/{sid}", headers={"X-Claim": "wrong"}).status_code == 403
    # 带对钥匙才能读
    assert client.get(f"/session/{sid}", headers={"X-Claim": _claim_of(sid)}).status_code == 200


def test_legacy_anonymous_session_without_claim_is_closed(client):
    """存量匿名会话 `claim_hash` 为空 —— fail-closed，不是放行。

    升级前建的会话没有钥匙，继续按 sid 放行等于把漏洞留着。代价是这些会话打不开，
    前端收到 SESSION_CLAIM_REQUIRED 会直接开新的，不会卡住用户。
    """
    with SessionLocal() as db:
        s = ChatSession(channel="web", channel_user_id="legacy", user_id=None, claim_hash="")
        db.add(s)
        db.commit()
        sid = s.id
    assert client.get(f"/session/{sid}").status_code == 403
    assert client.get(f"/session/{sid}", headers={"X-Claim": "anything"}).status_code == 403


# ---------------------------------------------------------------- 写
def test_anonymous_cannot_continue_without_claim(client):
    sid = chat(client, "你好")["session_id"]
    r = client.post("/chat", json={"content": "接着说", "stream": False, "session_id": sid})
    assert r.status_code == 403
    ok = client.post("/chat", json={"content": "接着说", "stream": False, "session_id": sid},
                     headers={"X-Claim": _claim_of(sid)})
    assert ok.status_code == 200 and ok.json()["session_id"] == sid


def test_logged_in_user_cannot_silently_take_over_anonymous_session(client, h):
    """登录用户拿着别人的匿名 sid 也拿不走 —— 这是本次修的核心越权。

    以前 `get_or_create_session` 见到「匿名会话 + 登录用户」就把 user_id 改成他，
    等于任何人凭一个泄露的 sid 就能把别人的对话收归己有（并能长期查看）。
    """
    sid = chat(client, "你好")["session_id"]
    r = client.post("/chat", json={"content": "我是新主人", "stream": False, "session_id": sid},
                    headers=h)
    assert r.status_code == 403
    with SessionLocal() as db:
        assert db.get(ChatSession, sid).user_id is None, "归属不能被静默改写"


# ---------------------------------------------------------------- 认领
def test_claim_requires_valid_key_and_rotates(client, h):
    sid = chat(client, "你好")["session_id"]
    old = _claim_of(sid)

    # 没钥匙 / 错钥匙都认领不了
    assert client.post(f"/session/{sid}/claim", headers=h).status_code == 403
    assert client.post(f"/session/{sid}/claim", headers={**h, "X-Claim": "nope"}).status_code == 403

    r = client.post(f"/session/{sid}/claim", headers={**h, "X-Claim": old})
    assert r.status_code == 200
    fresh = r.json()["claim_token"]
    assert fresh and fresh != old, "认领后必须换发新钥匙"

    with SessionLocal() as db:
        assert db.get(ChatSession, sid).user_id is not None
    # 登录态下按 user_id 鉴权，不再需要钥匙
    assert client.get(f"/session/{sid}", headers=h).status_code == 200


def test_claim_is_idempotent_for_owner(client, h):
    sid = chat(client, "你好")["session_id"]
    client.post(f"/session/{sid}/claim", headers={**h, "X-Claim": _claim_of(sid)})
    # 第二个标签页再点一次登录：不该报错，也不该把第一份凭证踢掉
    again = client.post(f"/session/{sid}/claim", headers=h)
    assert again.status_code == 200 and again.json().get("already") is True


def test_claim_rejects_someone_elses_logged_in_session(client, h):
    d = chat(client, "你好", h)          # alice 的会话
    client.cookies.clear()
    bob = client.post("/auth/login", json={"username": "bob", "password": "123456"}).json()["token"]
    r = client.post(f"/session/{d['session_id']}/claim",
                    headers={"Authorization": f"Bearer {bob}"})
    assert r.status_code == 403
    assert r.json()["code"] == "FORBIDDEN"


def test_claim_rejects_deleted_session(client, h):
    d = chat(client, "你好", h)
    client.delete(f"/session/{d['session_id']}", headers=h)
    assert client.post(f"/session/{d['session_id']}/claim", headers=h).status_code == 404
