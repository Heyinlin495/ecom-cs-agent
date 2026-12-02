"""兜底话术分层：同一个「转人工」，理由不同，话就不该一样。

原来只有四条：angry / 转人工 / 检索无结果 / 其他。于是「售后投诉」被套上
「这个问题超出了我的处理范围」（客户在投诉，听到的是「不归我管」），
「连续三轮没解决」也套同一句，像复制粘贴。现在按理由分层，
统一结构是：先接住 → 说明已经做了什么 → 告诉用户接下来会怎样。
"""
from tests.conftest import chat

from app.agent.nodes.smalltalk import CLARIFY_NO_RESULT_REPLY
from app.agent.nodes.tools_node import _render
from app.agent.prompts.templates import (
    FALLBACK_REPLY,
    FALLBACK_REPLY_ANGRY,
    FALLBACK_REPLY_COMPLAINT,
    FALLBACK_REPLY_NO_RESULT,
    FALLBACK_REPLY_TRANSFER,
    FALLBACK_REPLY_UNRESOLVED,
)

ALL_COPIES = (FALLBACK_REPLY, FALLBACK_REPLY_ANGRY, FALLBACK_REPLY_COMPLAINT,
              FALLBACK_REPLY_NO_RESULT, FALLBACK_REPLY_TRANSFER, FALLBACK_REPLY_UNRESOLVED)


def test_every_fallback_copy_says_what_happens_next():
    """兜底可以道歉，但必须交代「已经做了什么」和「接下来谁接手」。"""
    for copy in ALL_COPIES:
        assert any(w in copy for w in ("转接", "转给", "转交")), copy
        assert "超出了我的处理范围" not in copy, f"这句话对投诉客户等于甩锅：{copy}"


def test_complaint_gets_acknowledged_not_scope_talk(client):
    """语气平静的售后投诉：要有人认下来，而不是「超出处理范围」。"""
    d = chat(client, "我要投诉，你们发错货了")
    assert d["route"] == "fallback" and d["ticket_id"]
    assert "记下来" in d["answer"] or "跟进" in d["answer"], d["answer"]
    assert "超出了我能处理的范围" not in d["answer"]
    assert "理解您的心情" not in d["answer"], "客户没生气时套共情句，反而像模板"


def test_angry_user_still_gets_empathy_and_priority(client):
    d = chat(client, "你们什么破东西！！我要投诉！！")
    assert "理解您的心情" in d["answer"]
    assert "高优先级" in d["answer"]


def test_transfer_tells_user_no_need_to_repeat(client):
    d = chat(client, "我要转人工客服")
    assert d["route"] == "fallback"
    assert "不用再重复" in d["answer"], d["answer"]


def test_unresolved_rounds_admit_the_failure(client):
    """连续多轮没解决：承认没帮上，比继续猜更体面。"""
    d1 = chat(client, "请帮我写一首关于火星探测器的十四行诗")
    assert d1["route"] == "clarify"
    d2 = chat(client, "还是那首诗", session_id=d1["session_id"])
    assert d2["route"] == "fallback" and d2["ticket_id"]
    assert "没能帮您解决" in d2["answer"], d2["answer"]


def test_no_result_clarify_offers_two_ways_out():
    assert "转人工" in CLARIFY_NO_RESULT_REPLY
    assert "抱歉" not in CLARIFY_NO_RESULT_REPLY
    assert "补充" in CLARIFY_NO_RESULT_REPLY


def test_empty_tool_results_carry_a_next_step():
    """查无记录不能只丢一句「没有」，客户会以为东西丢了。"""
    no_order = _render("list_orders", {"success": True, "data": []})
    assert "换账号" in no_order and "订单号" in no_order

    no_trace = _render("get_logistics", {"success": True, "data": {
        "order_id": "SO20261101001", "eta": "预计 3-5 天送达", "traces": []}})
    assert "揽收" in no_trace

    no_refund = _render("get_refund_progress", {"success": True, "data": {
        "order_id": "SO20261101001", "status": "none"}})
    assert "没有退款申请" in no_refund and "订单里发起" in no_refund

    no_kb = _render("search_knowledge", {"success": True, "data": []})
    assert "换个说法" in no_kb or "补充" in no_kb
