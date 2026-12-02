"""闲聊分层：情绪安慰 / 生活琐事 / 泛兜底，以及「情绪不能吞掉业务」。

背景：客户说「我想哭」，模型判对了「闲聊」，但 smalltalk 节点只认问候/致谢/告别/问身份，
detect() 返回 None 后静默兜底成 GREETING_REPLY —— 客户收到「您好呀，我是奶蛙，直接说问题就行」。
「今天天气不错」更惨：被判「其他」，回「抱歉，我还没太理解您的意思」。
机器人可以不懂业务，但不能听不懂一句「我今天很难受」。
"""
from tests.conftest import chat

from app.agent.nodes.intent import rule_classify
from app.agent.nodes.smalltalk import (CLARIFY_REPLY, GENERIC_REPLY, detect,
                                       smalltalk_node)

COLD_MARKERS = ("还没太理解", "换个说法", "直接说问题就行")


def test_sad_chitchat_gets_empathy():
    hit = detect("我想哭")
    assert hit is not None, "情绪表达被当成无法识别，会掉回澄清或自我介绍"
    kind, reply = hit
    assert kind == "emotion_sad"
    assert not any(m in reply for m in COLD_MARKERS), reply


def test_tired_and_casual_are_recognized():
    assert detect("今天好累啊")[0] == "emotion_tired"
    assert detect("今天天气不错")[0] == "casual"
    assert detect("哈哈哈哈")[0] == "casual"
    # 失恋不是「生活琐事」，要按情绪低落来接
    assert detect("我失恋了")[0] == "emotion_sad"


def test_heavy_emotion_does_not_pretend_to_solve_it():
    """明显的负面情绪先接住，别急着推销业务能力。"""
    kind, reply = detect("我真的撑不下去了")
    assert kind == "emotion_heavy"
    assert "担心" in reply or "一个人" in reply
    assert "订单" not in reply.split("。")[0]


def test_emotion_never_swallows_a_business_question():
    """句子里带着业务词就必须交回意图分类，不能被情绪分支吞掉。"""
    for text in ("订单还没到，我太难了", "这个质量让我很崩溃", "退款一直不到账，我好烦"):
        assert detect(text) is None, text
    assert rule_classify("订单还没到，我太难了")["intent"] == "订单查询"


def test_unknown_chitchat_falls_back_to_generic_not_self_intro():
    """模型判了闲聊但认不出类别时，说「我在」，不要背一遍自我介绍。"""
    import asyncio

    st = {"route": "smalltalk", "masked_input": "我想笑"}
    out = asyncio.run(smalltalk_node(st))
    assert out["answer"] == GENERIC_REPLY
    assert "直接说问题就行" not in out["answer"]


def test_clarify_reply_is_softer():
    assert not any(m in CLARIFY_REPLY for m in ("还没太理解", "换个说法"))
    assert "转人工" in CLARIFY_REPLY


def test_emotional_chat_end_to_end(client):
    """客户说「我想哭」：走闲聊、不建工单、不回冷话术。"""
    d = chat(client, "我想哭")
    assert d["intent"] == "闲聊" and d["route"] == "smalltalk"
    assert d["ticket_id"] is None
    assert not any(m in d["answer"] for m in COLD_MARKERS), d["answer"]


def test_casual_chat_end_to_end(client):
    d = chat(client, "今天天气不错")
    assert d["route"] == "smalltalk" and d["ticket_id"] is None
    assert not any(m in d["answer"] for m in COLD_MARKERS), d["answer"]
