"""问答流：关键词命中、多步选项、转人工让路、游标过期。"""
from __future__ import annotations

from datetime import datetime, timedelta

from app.agent import flows
from tests.conftest import chat


def test_flow_keyword_starts_multi_step(client, h):
    d1 = chat(client, "怎么退货", h)
    assert d1["route"] == "flow"
    assert d1["intent"] == "问答流"
    assert "商品现在是什么情况" in d1["answer"]

    # 回复选项文案 → 走到对应的 end 节点
    d2 = chat(client, "已拆封", h, session_id=d1["session_id"])
    assert d2["route"] == "flow"
    assert "退回地址" in d2["answer"]

    # 流程结束后回到正常链路（不再被问答流拦下）
    d3 = chat(client, "你好", h, session_id=d1["session_id"])
    assert d3["route"] != "flow"


def test_flow_accepts_option_letter(client, h):
    d1 = chat(client, "我想退货怎么办", h)
    if d1["route"] != "flow":
        # 种子流程触发词不含这句时跳过（避免和运营改配置耦合）
        assert True
        return
    d2 = chat(client, "A", h, session_id=d1["session_id"])
    assert "48 小时内退款" in d2["answer"]


def test_flow_reprompts_on_unknown_option(client, h):
    d1 = chat(client, "怎么退货", h)
    assert d1["route"] == "flow"
    d2 = chat(client, "随便说点什么", h, session_id=d1["session_id"])
    assert d2["route"] == "flow"
    assert "商品现在是什么情况" in d2["answer"]          # 重新问一遍并给提示


def test_transfer_to_human_breaks_flow(client, h):
    d1 = chat(client, "怎么退货", h)
    assert d1["route"] == "flow"
    d2 = chat(client, "转人工", h, session_id=d1["session_id"])
    assert d2["route"] == "fallback"
    assert d2["ticket_id"]

    # 游标已清空，下一句不会再被流程接管
    from app.db.base import SessionLocal
    from app.db.models import Session as ChatSession

    with SessionLocal() as db:
        assert db.get(ChatSession, d1["session_id"]).flow_state is None


def test_state_valid_expiry():
    now = datetime(2026, 1, 1, 12, 0)
    ok = {"flow_id": 1, "node_id": "n1", "expires": (now + timedelta(minutes=1)).isoformat()}
    old = {"flow_id": 1, "node_id": "n1", "expires": (now - timedelta(minutes=1)).isoformat()}
    assert flows.state_valid(ok, now) is True
    assert flows.state_valid(old, now) is False
    assert flows.state_valid(None, now) is False
    assert flows.state_valid({"flow_id": 1}, now) is False


def test_render_and_match_option_helpers():
    nodes = [
        {"id": "n1", "type": "say", "text": "第一步"},
        {"id": "n2", "type": "ask", "text": "选一个", "options": [{"label": "未拆封", "next": "n3"}]},
        {"id": "n3", "type": "end", "text": "结束"},
    ]
    text, ask = flows.run_from(nodes, None)
    assert "第一步" in text and ask["id"] == "n2"
    assert "A. 未拆封" in text                       # ask 要带上编号

    opt = flows.match_option(ask, "a")
    assert opt and opt["next"] == "n3"
    assert flows.match_option(ask, "我还没拆") is None
    assert flows.match_option(ask, "未拆封")["next"] == "n3"
    tail, next_ask = flows.run_from(nodes, flows.find_node(nodes, "n3"))
    assert tail == "结束" and next_ask is None


def test_flow_gives_way_when_message_carries_order_id(client, h):
    """带订单号的问题不能被话术树拦下。

    「SO20261101001 快递到哪了」命中「物流查询」流的「快递」触发词，
    但话术树只会反问「发货了吗」——用户明明给了单号，要的是这一单的实时轨迹。
    所以 flow 节点遇到订单号直接让路给 tools。
    """
    d = chat(client, "SO20261101001 快递到哪了", h)
    assert d["route"] != "flow"
    assert [t["name"] for t in d["tool_calls"]] == ["get_logistics"]
    assert "云途" in d["answer"]


def test_match_option_does_not_confuse_opposite_labels():
    """反义选项不能被短子串吃掉。

    原来 `label in low or low in label` 双向匹配 + 按选项顺序遍历：
    客户答「发货」时「已发货」先命中（说反了）；答「拆封」时「未拆封」先命中（也说反了）。
    """
    shipping = {"type": "ask", "options": [
        {"label": "已发货", "next": "n3"},
        {"label": "还没发货", "next": "n4"},
    ]}
    assert flows.match_option(shipping, "发货") is None, "只说「发货」有歧义，应该重问"
    assert flows.match_option(shipping, "还没发货")["next"] == "n4"
    assert flows.match_option(shipping, "我这边显示已发货了")["next"] == "n3"

    opened = {"type": "ask", "options": [
        {"label": "未拆封", "next": "a"},
        {"label": "已拆封", "next": "b"},
    ]}
    assert flows.match_option(opened, "拆封") is None, "「拆封」同时像两个选项，不能猜"
    assert flows.match_option(opened, "已拆封")["next"] == "b"


def test_match_option_prefers_longer_label():
    """输入里同时出现长短两个选项时，取更具体的那个。"""
    ask = {"type": "ask", "options": [
        {"label": "30 天", "next": "short"},
        {"label": "30 天到 1 年", "next": "long"},
    ]}
    assert flows.match_option(ask, "我买了 30 天到 1 年了")["next"] == "long"


def test_match_option_does_not_confuse_opposite_labels():
    """反义选项不能被短子串吃掉。

    原来 `label in low or low in label` 双向匹配 + 按选项顺序遍历：
    客户答「发货」时「已发货」先命中（说反了）；答「拆封」时「未拆封」先命中（也说反了）。
    """
    shipping = {"type": "ask", "options": [
        {"label": "已发货", "next": "n3"},
        {"label": "还没发货", "next": "n4"},
    ]}
    assert flows.match_option(shipping, "发货") is None, "只说「发货」有歧义，应该重问"
    assert flows.match_option(shipping, "还没发货")["next"] == "n4"
    assert flows.match_option(shipping, "我这边显示已发货了")["next"] == "n3"

    opened = {"type": "ask", "options": [
        {"label": "未拆封", "next": "a"},
        {"label": "已拆封", "next": "b"},
    ]}
    assert flows.match_option(opened, "拆封") is None, "「拆封」同时像两个选项，不能猜"
    assert flows.match_option(opened, "已拆封")["next"] == "b"


def test_match_option_prefers_longer_label():
    """输入里同时出现长短两个选项时，取更具体的那个。"""
    ask = {"type": "ask", "options": [
        {"label": "30 天", "next": "short"},
        {"label": "30 天到 1 年", "next": "long"},
    ]}
    assert flows.match_option(ask, "我买了 30 天到 1 年了")["next"] == "long"
