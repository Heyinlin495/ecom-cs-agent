"""端到端场景：商品咨询、查订单、查物流、退款、转人工、无答案兜底。"""
from tests.conftest import chat


def test_product_consultation_uses_rag(client):
    d = chat(client, "加湿器的水箱容量是多少")
    assert d["intent"] == "商品咨询"
    assert d["route"] == "rag"
    assert d["sources"]
    assert "300ml" in d["answer"]
    assert d["ticket_id"] is None


def test_query_order_calls_tool(client, h):
    d = chat(client, "帮我查一下订单 SO20261101001", h)
    assert d["intent"] == "订单查询" and d["route"] == "tools"
    assert [t["name"] for t in d["tool_calls"]] == ["get_order"]
    assert "星空气氛加湿器" in d["answer"]
    assert "199" in d["answer"]
    assert "+1 **** 0132" in d["answer"], "手机号必须脱敏（国际号码也一样）"


def test_query_order_without_login(client):
    d = chat(client, "帮我查一下订单 SO20261101001")
    assert "登录" in d["answer"]


def test_query_logistics(client, h):
    d = chat(client, "SO20261101001 快递到哪了", h)
    assert d["intent"] == "物流查询"
    assert [t["name"] for t in d["tool_calls"]] == ["get_logistics"]
    assert "云途" in d["answer"] and "出口清关" in d["answer"], d["answer"]


def test_refund_progress(client, h):
    d = chat(client, "订单 SO20261101002 退款进度", h)
    assert d["intent"] == "退换货/退款"
    assert [t["name"] for t in d["tool_calls"]] == ["get_refund_progress"]
    # 文案可以改（现在是「目前没有退款申请记录 + 怎么发起」），这里只钉语义：
    # 必须明确告诉用户「没有这笔申请」，不能留空或编一个状态出来
    assert "没有退款申请" in d["answer"]


def test_refund_policy_from_knowledge(client):
    d = chat(client, "退货的运费谁承担")
    assert d["intent"] == "退换货/退款"
    assert "返程运费" in d["answer"]


def test_transfer_to_human_creates_ticket(client, h):
    d = chat(client, "我要转人工客服", h)
    assert d["intent"] == "转人工" and d["route"] == "fallback"
    assert d["ticket_id"] and ("工单" in d["answer"] or "转接" in d["answer"])


def test_unknown_question_clarifies_before_ticket(client):
    """第一次没听懂只澄清、不建单；同一会话再来一次才升级人工。"""
    d1 = chat(client, "请帮我写一首关于火星探测器的十四行诗")
    assert d1["route"] == "clarify" and d1["ticket_id"] is None
    assert "换个说法" in d1["answer"] or "转人工" in d1["answer"]
    d2 = chat(client, "还是那首诗", session_id=d1["session_id"])
    assert d2["ticket_id"], "第二轮仍未解决应升级人工"


def test_low_confidence_clarifies_first(client):
    d = chat(client, "呃那个就是嗯")
    assert d["route"] == "clarify" and d["ticket_id"] is None


def test_greeting_never_creates_ticket(client):
    """问候/致谢属于闲聊，不应该甩工单。"""
    for text in ("你好", "在吗", "谢谢"):
        d = chat(client, text)
        assert d["intent"] == "闲聊" and d["route"] == "smalltalk"
        assert d["ticket_id"] is None
        assert "奶蛙" in d["answer"] or "不客气" in d["answer"]


def test_same_session_creates_only_one_ticket(client, h):
    """同一会话反复要求转人工，只保留一个活跃工单，工单号唯一。"""
    d1 = chat(client, "转人工", h)
    d2 = chat(client, "转人工", h, session_id=d1["session_id"])
    d3 = chat(client, "还是转人工", h, session_id=d1["session_id"])
    assert d1["ticket_id"] == d2["ticket_id"] == d3["ticket_id"]


def test_angry_user_gets_priority_ticket(client, h):
    d = chat(client, "你们什么破东西！！我要投诉！！", h)
    assert d["route"] == "fallback"
    t = client.get(f"/ticket/{d['ticket_id']}", headers=h).json()
    assert t["risk_level"] == "high" and t["priority"] == "urgent"
    assert "理解您的心情" in d["answer"]


def test_other_users_order_not_leaked(client, h):
    d = chat(client, "查订单 SO20261102003", h)  # 属于 bob
    assert "未找到" in d["answer"]
    assert "韩梅梅" not in d["answer"]


def test_consecutive_unresolved_rounds_trigger_ticket(client):
    """连续 2 轮找不到答案 -> 升级人工。"""
    sid = None
    for _ in range(2):
        d = chat(client, "请解释一下弦理论", session_id=sid)
        sid = d["session_id"]
    assert d["ticket_id"]


def test_sse_stream_events(client):
    r = client.post("/chat", json={"content": "加湿器尺寸多大", "stream": True})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    events = [line[6:] for line in r.text.splitlines() if line.startswith("data: ")]
    assert any('"intent"' in e for e in events)
    assert any('"token"' in e for e in events)
    assert any('"done"' in e for e in events)


def test_voice_channel_mock_asr(client, h):
    r = client.post("/channel/voice", json={"content": "", "audio_base64": "AAAA", "channel_user_id": "caller-1"}, headers=h).json()
    assert r["transcript"] and r["answer"]
