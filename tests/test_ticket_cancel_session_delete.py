"""客户自助：取消工单 + 删除会话。

两条都是「客户自己想改主意」的路径，之前都缺：
- 工单只有客服能关，客户点了转人工之后就卡住了（等太久 / 自己解决了 / 点错了）；
- 历史会话只能打开不能删，列表越攒越长。

取消是新增终态 `cancelled`（不是复用 closed）：混在一起就看不出「多少转人工是白转的」。
删除是软删除：客户看不见了，但客服回放与统计还要用，真删会让历史工单变成打不开的空单。
"""
from tests.conftest import chat, session_headers


# ---------------- 取消工单 ----------------

def _make_ticket(client, h) -> dict:
    d = chat(client, "我要转人工客服", h)
    assert d["ticket_id"], d
    return d


def test_user_cancels_pending_ticket(client, h):
    d = _make_ticket(client, h)
    r = client.post(f"/ticket/{d['ticket_id']}/cancel", headers=h, json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "cancelled" and body["status_label"] == "已取消"

    # 会话要跟着回到 open：否则顶栏永远显示「人工处理中」，客户也没法再转人工
    s = client.get(f"/session/{d['session_id']}", headers=h).json()
    assert s["active_ticket_id"] is None and s["status"] == "open"

    # 工单不是消失，是状态变了（客服侧仍能看到这条撤单记录）
    rows = client.get("/ticket?limit=50", headers=h).json()
    assert any(t["id"] == d["ticket_id"] and t["status"] == "cancelled" for t in rows)


def test_cancel_then_transfer_creates_new_ticket(client, h):
    """取消后再转人工要建新单，不能被「已有活跃工单」的合并逻辑吞掉。"""
    d1 = _make_ticket(client, h)
    client.post(f"/ticket/{d1['ticket_id']}/cancel", headers=h, json={})
    d2 = chat(client, "还是要转人工", h, session_id=d1["session_id"])
    assert d2["ticket_id"] and d2["ticket_id"] != d1["ticket_id"]


def test_closed_ticket_cannot_be_cancelled(client, h, ha):
    d = _make_ticket(client, h)
    assert client.post(f"/ticket/{d['ticket_id']}/close", headers=ha, json={}).status_code == 200
    r = client.post(f"/ticket/{d['ticket_id']}/cancel", headers=h, json={})
    assert r.status_code == 400, r.text


def test_agent_can_cancel(client, h, ha):
    d = _make_ticket(client, h)
    r = client.post(f"/ticket/{d['ticket_id']}/cancel", headers=ha, json={})
    assert r.status_code == 200 and r.json()["status"] == "cancelled"


def test_guest_cancel_needs_matching_session(client):
    """匿名工单撤单要「sid 对上 + 会话钥匙」，光知道工单号或 sid 不行。"""
    d = chat(client, "我要转人工客服")
    assert client.post(f"/ticket/{d['ticket_id']}/cancel", json={}).status_code == 403
    # 只有 sid 没有钥匙：拒绝（sid 会进 URL/日志，不是凭据）
    assert client.post(f"/ticket/{d['ticket_id']}/cancel", json={},
                      headers={"X-Session-Id": d["session_id"]}).status_code == 403
    r = client.post(f"/ticket/{d['ticket_id']}/cancel", json={},
                    headers={"X-Session-Id": d["session_id"],
                             **session_headers(d["session_id"])})
    assert r.status_code == 200, r.text


def test_cancelled_ticket_cannot_be_replied(client, h, ha):
    """已取消的单子不能再回复：客户已经撤单，客服硬回只会让状态自相矛盾。"""
    d = _make_ticket(client, h)
    client.post(f"/ticket/{d['ticket_id']}/cancel", headers=h, json={})
    r = client.post(f"/ticket/{d['ticket_id']}/reply", headers=ha, json={"content": "在的，请问这边什么问题"})
    assert r.status_code == 400, r.text


# ---------------- 删除会话 ----------------

def test_delete_session_hides_it_everywhere(client, h):
    d = chat(client, "你好", h)
    sid = d["session_id"]
    assert client.delete(f"/session/{sid}", headers=h).status_code == 200

    ids = [x["session_id"] for x in client.get("/sessions", headers=h).json()["items"]]
    assert sid not in ids, "列表里还能看到，等于没删"
    # 链接也必须打不开：本地还存着 sid，能打开就等于删除是摆设
    assert client.get(f"/session/{sid}", headers=h).status_code == 404


def test_delete_session_with_active_ticket_is_rejected(client, h):
    d = _make_ticket(client, h)
    r = client.delete(f"/session/{d['session_id']}", headers=h)
    assert r.status_code == 409, r.text
    assert "工单" in r.text


def test_deleted_session_still_replayable_for_agent(client, h, ha):
    """软删除的意义：客户删了，客服回放与对账还得能查。"""
    d = _make_ticket(client, h)
    client.post(f"/ticket/{d['ticket_id']}/cancel", headers=h, json={})
    assert client.delete(f"/session/{d['session_id']}", headers=h).status_code == 200

    rep = client.get(f"/ticket/{d['ticket_id']}/replay", headers=ha).json()
    assert rep["messages"], "客户删会话不该把客服的对话回放一起删掉"


def test_delete_requires_login(client):
    d = chat(client, "你好")
    assert client.delete(f"/session/{d['session_id']}").status_code == 401


def test_cannot_delete_someone_elses_session(client, h):
    d = chat(client, "你好", h)
    bob = client.post("/auth/login", json={"username": "bob", "password": "123456"}).json()
    r = client.delete(f"/session/{d['session_id']}",
                      headers={"Authorization": f"Bearer {bob['token']}"})
    assert r.status_code == 403


# ---------------- 一键清空 ----------------

def test_clear_all_sessions_hides_everything(client, h):
    """删一条要确认三次的列表，攒到几十条之后没人愿意逐条点。"""
    sids = [chat(client, "你好", h)["session_id"], chat(client, "怎么退货", h)["session_id"]]
    r = client.delete("/sessions", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["deleted"] >= 2, body

    # 不断言 total == 0：测试库跨用例共享，别的用例留下的「挂工单会话」会被跳过
    remain = [x["session_id"] for x in client.get("/sessions", headers=h).json()["items"]]
    for sid in sids:
        assert sid not in remain, "列表里还能看到，等于没删"
        # 和单条删除同一个口径：本地还存着 sid 也打不开
        assert client.get(f"/session/{sid}", headers=h).status_code == 404

    # 幂等：再点一次不该报错，也不该把已删的重复计数
    again = client.delete("/sessions", headers=h).json()
    assert again["deleted"] == 0, again


def test_clear_all_keeps_sessions_with_active_ticket(client, h):
    """批量场景下不能因为 1 个工单让另外 N 个都清不掉 —— 跳过并回传清单。"""
    busy = _make_ticket(client, h)
    quiet = chat(client, "你好", h)

    body = client.delete("/sessions", headers=h).json()
    assert busy["session_id"] in body["skipped_session_ids"], body
    assert quiet["session_id"] not in body["skipped_session_ids"], body
    assert body["skipped"] == len(body["skipped_session_ids"])
    assert any(k["session_id"] == busy["session_id"] for k in body["kept_tickets"]), \
        "要告诉前端为什么没删掉"

    # 挂着工单的那个必须还在：删了客服就回放不出对话
    assert client.get(f"/session/{busy['session_id']}", headers=h).status_code == 200
    assert client.get(f"/session/{quiet['session_id']}", headers=h).status_code == 404
    remain = [x["session_id"] for x in client.get("/sessions", headers=h).json()["items"]]
    assert busy["session_id"] in remain and quiet["session_id"] not in remain


def test_clear_all_only_touches_my_sessions(client, h):
    mine = chat(client, "你好", h)["session_id"]
    bob = client.post("/auth/login", json={"username": "bob", "password": "123456"}).json()
    hb = {"Authorization": f"Bearer {bob['token']}"}
    bobs = chat(client, "你好", hb)["session_id"]

    client.delete("/sessions", headers=h)
    assert client.get(f"/session/{mine}", headers=h).status_code == 404
    assert client.get(f"/session/{bobs}", headers=hb).status_code == 200


def test_clear_all_requires_login(client):
    chat(client, "你好")
    assert client.delete("/sessions").status_code == 401


# ---------------- 彻底清空：先逐张取消工单，再清空 ----------------

def test_purge_cancels_tickets_in_order_then_clears(client, h):
    """「清空全部」会跳过挂着工单的会话，客户想清干净只能自己一个个去撤单。
    `cancel_tickets=1` 就是把这条手工路径自动化：按工单先后逐张撤，再一起清。"""
    d1 = _make_ticket(client, h)
    d2 = _make_ticket(client, h)
    quiet = chat(client, "你好", h)

    r = client.delete("/sessions?cancel_tickets=1", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["skipped"] == 0 and not body["skipped_session_ids"], body
    assert not body["cancel_failed"], body

    # 按工单先后撤单：先建的排在前面（客户逐张点也就是这个顺序）
    ids = [x["ticket_id"] for x in body["cancelled"]]
    assert d1["ticket_id"] in ids and d2["ticket_id"] in ids, body
    assert ids.index(d1["ticket_id"]) < ids.index(d2["ticket_id"]), body

    # 撤单不是消失：状态变 cancelled，客服侧还要能查到
    for d in (d1, d2):
        t = client.get(f"/ticket/{d['ticket_id']}", headers=h).json()
        assert t["status"] == "cancelled", t

    # 会话全部清掉，包括原本挂着工单的那两个
    for sid in (d1["session_id"], d2["session_id"], quiet["session_id"]):
        assert client.get(f"/session/{sid}", headers=h).status_code == 404


def test_purge_leaves_cancel_trace_for_agent(client, h, ha):
    """每张单都要留下自己的流转记录：一条 SQL 批量改状态就没有「谁在什么时候撤的」。"""
    d = _make_ticket(client, h)
    client.delete("/sessions?cancel_tickets=1", headers=h)

    t = client.get(f"/ticket/{d['ticket_id']}", headers=ha).json()
    flows = [f for f in t["flows"] if f["action"] == "cancel"]
    assert flows, "客服要能看出这张单是被客户撤的，而不是凭空消失"
    assert flows[-1]["to"] == "已取消" and flows[-1]["operator_type"] == "user"


def test_purge_reports_nothing_cancelled_when_no_ticket(client, h):
    """没有工单时就是普通清空：不能凭空编出「已取消 0 张工单」之外的东西。"""
    chat(client, "你好", h)
    body = client.delete("/sessions?cancel_tickets=1", headers=h).json()
    assert body["deleted"] >= 1 and body["cancelled"] == [], body


def test_purge_requires_login(client):
    chat(client, "你好")
    assert client.delete("/sessions?cancel_tickets=1").status_code == 401


# ---------------- 删除后的写入路径 ----------------

def test_deleted_session_rejects_new_chat(client, h):
    """会话删掉后，旧标签页/本地 sid 再发消息必须被拒。

    之前只删了列表可见性：`/chat` 照样往这条会话里写消息，而 `/session/{id}` 已经 404——
    客户以为发出去了，其实永远看不到。
    """
    d = chat(client, "你好", h)
    sid = d["session_id"]
    assert client.delete(f"/session/{sid}", headers=h).status_code == 200

    r = client.post("/chat", json={"content": "还在吗", "session_id": sid, "stream": False}, headers=h)
    assert r.status_code == 404, r.text
    assert client.get(f"/session/{sid}", headers=h).status_code == 404


def test_followup_skips_deleted_session(client, h):
    """跟单不能把消息写进客户已删的会话。

    删除会刷新 updated_at，而 `_session_for` 按 updated_at 倒序取最新会话 ——
    不过滤 deleted_at 时，下一轮跟单必然选中这条刚被删掉的会话。
    """
    from app.db.base import SessionLocal
    from app.jobs.followup import _session_for

    d = chat(client, "你好", h)
    sid = d["session_id"]
    client.delete(f"/session/{sid}", headers=h)

    with SessionLocal() as db:
        from app.db.models import Session as ChatSession
        me = db.get(ChatSession, sid)
        assert me and me.deleted_at
        picked = _session_for(db, me.user_id)
        assert picked.id != sid, "跟单不能选中已删除的会话"
        assert picked.deleted_at is None


# ---------------- 删除后的写入路径 ----------------

def test_deleted_session_rejects_new_chat(client, h):
    """会话删掉后，旧标签页/本地 sid 再发消息必须被拒。

    之前只删了列表可见性：`/chat` 照样往这条会话里写消息，而 `/session/{id}` 已经 404——
    客户以为发出去了，其实永远看不到。
    """
    d = chat(client, "你好", h)
    sid = d["session_id"]
    assert client.delete(f"/session/{sid}", headers=h).status_code == 200

    r = client.post("/chat", json={"content": "还在吗", "session_id": sid, "stream": False}, headers=h)
    assert r.status_code == 404, r.text
    assert client.get(f"/session/{sid}", headers=h).status_code == 404


def test_followup_skips_deleted_session(client, h):
    """跟单不能把消息写进客户已删的会话。

    删除会刷新 updated_at，而 `_session_for` 按 updated_at 倒序取最新会话 ——
    不过滤 deleted_at 时，下一轮跟单必然选中这条刚被删掉的会话。
    """
    from app.db.base import SessionLocal
    from app.jobs.followup import _session_for

    d = chat(client, "你好", h)
    sid = d["session_id"]
    client.delete(f"/session/{sid}", headers=h)

    with SessionLocal() as db:
        from app.db.models import Session as ChatSession
        me = db.get(ChatSession, sid)
        assert me and me.deleted_at
        picked = _session_for(db, me.user_id)
        assert picked.id != sid, "跟单不能选中已删除的会话"
        assert picked.deleted_at is None
