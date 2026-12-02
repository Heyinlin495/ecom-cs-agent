"""历史会话列表：登录用户的「我的会话」入口。

客户最常问的一句是「我刚才说的那个订单呢」——之前关掉标签页就找不回来了，
因为会话 id 只存在于 URL 里，也没有任何接口能把「我的会话」列出来。
"""
from __future__ import annotations

from tests.conftest import chat


def test_sessions_list_requires_login(client):
    """匿名没有身份，列不出「属于我的会话」——凭不可猜的 session_id 单独访问是另一回事。"""
    assert client.get("/sessions").status_code == 401


def test_sessions_list_orders_by_last_message(client, h):
    """按最后一条消息的时间倒序：用的是 max(message.id)，不是 session.updated_at。

    `session.updated_at` 只在跟单/工单流转时被动更新，普通对话根本不碰它；
    用它排序会得到「按创建时间」的顺序，昨天开、今天接着聊的会话会沉到底下。
    """
    first = chat(client, "你好", h)
    second = chat(client, "加湿器的水箱容量是多少", h)

    data = client.get("/sessions?limit=50", headers=h).json()
    ids = [it["session_id"] for it in data["items"]]
    assert second["session_id"] in ids and first["session_id"] in ids
    assert ids.index(second["session_id"]) < ids.index(first["session_id"]), ids
    assert data["total"] >= 2

    top = data["items"][0]
    assert top["message_count"] >= 2, "一问一答至少两条消息"
    assert top["preview"], "预览要能看出这个会话聊了什么"
    assert top["last_at"]


def test_sessions_list_pagination_does_not_overlap(client, h):
    for q in ("你好", "查订单 SO20261101001", "退货运费谁承担"):
        chat(client, q, h)
    p1 = client.get("/sessions?limit=2&offset=0", headers=h).json()["items"]
    p2 = client.get("/sessions?limit=2&offset=2", headers=h).json()["items"]
    assert len(p1) == 2
    assert not ({i["session_id"] for i in p1} & {i["session_id"] for i in p2}), "两页不应重叠"


def test_sessions_list_excludes_other_users(client, h):
    """alice 的列表里不能出现 bob 的会话。"""
    bob_token = client.post("/auth/login", json={"username": "bob", "password": "123456"}).json()["token"]
    bob = chat(client, "你好", {"Authorization": f"Bearer {bob_token}"})
    mine = client.get("/sessions?limit=100", headers=h).json()
    assert bob["session_id"] not in {i["session_id"] for i in mine["items"]}
