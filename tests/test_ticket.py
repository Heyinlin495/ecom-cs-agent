from tests.conftest import chat
"""工单：状态机、流转记录、越权、重开、评价回流。"""
from app.ticket.machine import can_transition, next_status
from app.core.exceptions import BizError
import pytest


def test_state_machine_happy_path():
    assert next_status("pending", "assign") == "handling"
    assert next_status("handling", "submit") == "confirming"
    assert next_status("confirming", "confirm") == "closed"


def test_state_machine_rejects_invalid():
    assert not can_transition("closed", "assign")
    assert not can_transition("pending", "submit")
    with pytest.raises(BizError):
        next_status("pending", "confirm")


def test_reopen_from_closed():
    assert next_status("closed", "reopen") == "handling"


def test_full_ticket_lifecycle_via_api(client, h, ha):
    # 触发一张工单
    d = chat(client, "我要转人工客服", h)
    assert d["ticket_id"]
    tid = d["ticket_id"]

    detail = client.get(f"/ticket/{tid}", headers=h).json()
    assert detail["status"] == "pending" and detail["intent"] == "转人工"
    assert detail["summary"]

    r = client.post(f"/ticket/{tid}/assign", json={"operator_id": "agent01", "assignee_id": 1}, headers=ha)
    assert r.json()["status"] == "handling"

    r = client.post(f"/ticket/{tid}/reply", json={"operator_id": "agent01", "content": "您好，正在处理"}, headers=ha)
    assert r.status_code == 200

    r = client.post(f"/ticket/{tid}/submit", json={"operator_id": "agent01", "content": "已补发"}, headers=ha)
    assert r.json()["status"] == "confirming"

    r = client.post(f"/ticket/{tid}/confirm", json={"operator_id": "user", "content": "已解决"}, headers=h)
    assert r.json()["status"] == "closed"

    actions = [f["action"] for f in client.get(f"/ticket/{tid}", headers=ha).json()["flows"]]
    assert actions == ["create", "assign", "reply", "submit", "confirm"]

    # 关闭后不能再分配
    r = client.post(f"/ticket/{tid}/assign", json={"operator_id": "agent01"}, headers=ha)
    assert r.status_code == 400 and r.json()["code"] == "INVALID_TRANSITION"

    # 重开
    r = client.post(f"/ticket/{tid}/reopen", json={"operator_id": "agent01"}, headers=ha)
    assert r.json()["status"] == "handling"


def test_feedback_deposits_to_knowledge(client, h):
    d = chat(client, "转人工", h)
    tid = d["ticket_id"]
    r = client.post("/feedback", json={"session_id": d["session_id"], "ticket_id": tid, "rating": 5, "comment": "很好"}, headers=h)
    assert r.json()["ok"]


def test_ticket_replay(client, h):
    d = chat(client, "转人工", h)
    r = client.get(f"/ticket/{d['ticket_id']}/replay", headers=h).json()
    assert r["has_more"] is False
    assert any(m["role"] == "user" and "转人工" in m["content"] for m in r["messages"])


def test_ticket_list_pagination(client, h):
    """客户页「我的工单」翻页：最新在前，两页不重叠。

    左栏只放最近 5 条，其余走 /ticket?limit&offset 增量拉。之前前端一次性拉 50 条
    再 slice(0,5)，超过 5 条就再也看不到——用户以为工单丢了。
    """
    ids = []
    for _ in range(3):
        d = chat(client, "我要转人工客服", h)          # 不传 session_id => 每次新会话、新工单
        assert d["ticket_id"]
        ids.append(d["ticket_id"])

    first = client.get("/ticket?limit=2&offset=0", headers=h).json()
    second = client.get("/ticket?limit=2&offset=2", headers=h).json()
    assert len(first) == 2
    assert first[0]["id"] == max(ids), "最新的工单排在最前"
    assert first[0]["id"] > first[1]["id"]
    assert not ({t["id"] for t in first} & {t["id"] for t in second}), "两页不应重叠"




def test_reopen_restores_session_handover(client, h, ha):
    """重开必须把会话拉回「人工接管」。

    之前 reopen 只改工单状态：会话仍是 open、active_ticket_id 为空，客户页看不到
    「人工处理中」，跟单的 human_gate 也会以为无人接管继续插自动话术。
    """
    d = chat(client, "我要转人工客服", h)
    tid, sid = d["ticket_id"], d["session_id"]
    client.post(f"/ticket/{tid}/assign", json={"operator_id": "agent01"}, headers=ha)
    client.post(f"/ticket/{tid}/submit", json={"operator_id": "agent01", "content": "已补发，预计三天送达"}, headers=ha)
    r = client.post(f"/ticket/{tid}/confirm", json={"operator_id": "user", "content": "已解决"}, headers=h)
    assert r.json()["status"] == "closed"
    # 关闭后会话上没有活跃工单
    assert client.get(f"/session/{sid}", headers=h).json()["ticket"] is None

    r = client.post(f"/ticket/{tid}/reopen", json={"operator_id": "agent01"}, headers=ha)
    assert r.json()["status"] == "handling"

    sess = client.get(f"/session/{sid}", headers=h).json()
    assert sess["ticket"] and sess["ticket"]["id"] == tid, "会话要重新挂上这张工单"
    assert sess["ticket"]["status"] == "handling"


def test_confirming_ticket_keeps_original_summary(client, h, ha):
    """待确认工单上追新问题，不能改写原诉求摘要。

    覆盖 summary/reason 会让客服看到的诉求变成新问题、原问题只剩回放，
    转人工原因统计也被污染。新诉求只追加进流转时间线。
    """
    d = chat(client, "我要转人工客服", h)
    tid, sid = d["ticket_id"], d["session_id"]
    client.post(f"/ticket/{tid}/assign", json={"operator_id": "agent01"}, headers=ha)
    client.post(f"/ticket/{tid}/submit", json={"operator_id": "agent01", "content": "已补发，预计三天送达"}, headers=ha)
    before = client.get(f"/ticket/{tid}", headers=ha).json()["summary"]

    chat(client, "我要转人工客服，发票的事也要一起处理", h, session_id=sid)

    after = client.get(f"/ticket/{tid}", headers=ha).json()
    assert after["status"] == "confirming"
    assert after["summary"] == before, "原诉求摘要不能被新问题覆盖"
    merges = [f for f in after["flows"] if f["action"] == "merge"]
    assert merges and "追加诉求" in merges[-1]["content"], "新诉求要留在流转记录里"


def test_agent_created_ticket_belongs_to_customer(client, h, ha):
    """客服代客建单，工单归属必须是客户。

    传当前操作人（客服）会把工单记到客服名下：客户看不到、也确认不了，
    单子永远停在待处理。
    """
    d = chat(client, "你好", h)
    sid = d["session_id"]
    r = client.post("/ticket", json={"session_id": sid, "subject": "客户要求改收货地址",
                                     "description": "改到柏林办公室"}, headers=ha)
    assert r.status_code == 200
    tid = r.json()["id"]
    assert r.json()["user_id"] is not None

    mine = client.get("/ticket?limit=50", headers=h).json()
    assert tid in [t["id"] for t in mine], "客户必须能在自己的工单列表里看到这张单"
    assert client.get(f"/ticket/{tid}", headers=h).status_code == 200


# ---------------------------------------------------------------- 并发（乐观锁）
def test_transition_conflicts_when_someone_else_already_moved_it(client, h, ha):
    """两个客服同时点「分配」：晚到的那个必须失败，而不是把状态覆盖一遍。

    场景：A、B 同时打开同一张待分配工单，A 先点了「分配给我」，B 的界面还停在
    "待分配"。没有乐观锁时 B 的写回照样成功，把 assignee 改成 B，流转记录里还多出
    一条 assign —— 两个人都以为自己接了这张单，客户那边到底谁在处理说不清。
    """
    from app.core.exceptions import ConflictError
    from app.db.base import SessionLocal
    from app.ticket.service import TicketService

    d = chat(client, "我要转人工客服", h)
    tid = d["ticket_id"]
    agent_id = client.get("/auth/me", headers=ha).json()["user_id"]

    # 两个独立 Session 各读一次，模拟两个浏览器各自拿着"pending"的旧视图。
    # 返回值必须接住：SQLAlchemy 的 identity map 是弱引用，读完就丢的话对象会被回收，
    # 下一次 get 会重新查库拿到新状态 —— 那就成了"读晚了"，测的是另一条路径。
    with SessionLocal() as db_a, SessionLocal() as db_b:
        svc_a, svc_b = TicketService(db_a), TicketService(db_b)
        stale = svc_a.get(tid)
        assert stale.status == "pending"
        svc_b.transition(tid, "assign", operator_id="agent-b", assignee_id=agent_id)

        with pytest.raises(ConflictError) as ei:
            svc_a.transition(tid, "assign", operator_id="agent-a", assignee_id=agent_id)
        assert "处理中" in str(ei.value), "提示里要带上当前真实状态，客服才知道该刷新"

    t = client.get(f"/ticket/{tid}", headers=ha).json()
    assert t["status"] == "handling"
    assert len([f for f in t["flows"] if f["action"] == "assign"]) == 1, "抢锁失败不能留下流转记录"


def test_reply_conflicts_when_ticket_was_cancelled_meanwhile(client, h, ha):
    """回复一条已被取消的工单要报冲突，不能把"客服回复"写进死单里。

    客户点撤回之后，客服那边的界面还是几秒前的样子；不做这个校验的话，客服发出的
    处置意见会安静地落到一张已取消的工单上 —— 客户永远看不到，客服以为说清楚了。
    """
    from app.core.exceptions import ConflictError
    from app.db.base import SessionLocal
    from app.ticket.service import TicketService

    d = chat(client, "我要转人工客服", h)
    tid, sid = d["ticket_id"], d["session_id"]

    with SessionLocal() as db_a, SessionLocal() as db_b:
        svc_a, svc_b = TicketService(db_a), TicketService(db_b)
        stale = svc_a.get(tid)                             # 客服界面：pending
        assert stale.status == "pending"
        svc_b.transition(tid, "cancel", operator_id="1", operator_type="user")  # 客户撤回

        with pytest.raises(ConflictError):
            svc_a.reply(tid, 999, "已补发，预计三天送达")

    # 死单上不该多出这条客服消息
    replay = client.get(f"/ticket/{tid}/replay", headers=h).json()
    assert not [m for m in replay["messages"] if "已补发" in m["content"]]


def test_conflict_maps_to_409_with_stable_code(client, h, ha, monkeypatch):
    """冲突必须走 409 + 稳定的 code：前端据此区分「该刷新」和「参数错了该改」。

    都塞进 400 的话，前端只能弹一句"操作失败"，客服会原样再点一次，
    然后撞第二次。
    """
    from app.core.exceptions import ConflictError
    from app.ticket.service import TicketService

    d = chat(client, "我要转人工客服", h)
    tid = d["ticket_id"]

    def boom(self, t, expected, values):  # noqa: ANN001
        raise ConflictError("这张工单刚被别人处理过，当前状态是「处理中」，请刷新后再操作")

    monkeypatch.setattr(TicketService, "_claim", boom)
    r = client.post(f"/ticket/{tid}/assign", json={"operator_id": "agent01"}, headers=ha)
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "CONFLICT"
    assert "刷新" in r.json()["message"]


