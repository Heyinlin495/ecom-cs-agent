from tests.conftest import chat
"""意图识别：规则分类器 + 接口输出格式。"""
from app.agent.nodes.intent import INTENTS, rule_classify


def test_intents_include_chitchat():
    assert set(INTENTS) == {"商品咨询", "政策咨询", "订单查询", "物流查询", "退换货/退款",
                             "售后投诉", "优惠活动", "转人工", "闲聊", "其他"}


def test_rule_classification_cases():
    cases = {
        "帮我查一下订单 SO20261101001": "订单查询",
        "SO20261101001 快递到哪了": "物流查询",
        "我要退款": "退换货/退款",
        "我要投诉你们": "售后投诉",
        "转人工": "转人工",
        "双十二有什么满减活动": "优惠活动",
        "加湿器的水箱容量是多少": "商品咨询",
        "你好": "闲聊",
        "谢谢": "闲聊",
        # 生活琐事归闲聊：判「其他」会走澄清，客户说「今天天气不错」却收到「我还没太理解」，
        # 看起来就是机器人坏了。真正该走「其他」的是让写代码这类非闲聊请求。
        "今天天气不错": "闲聊",
    }
    for text, intent in cases.items():
        assert rule_classify(text)["intent"] == intent, text


def test_greeting_with_business_intent_not_chitchat():
    """带业务信息的问候不能被当成闲聊吞掉。"""
    assert rule_classify("你好，我的订单到哪了")["intent"] == "物流查询"


def test_rule_extracts_order_id():
    r = rule_classify("查一下 SO20261101001 的物流")
    assert r["entities"].get("order_id") == "SO20261101001"


def test_rule_detects_angry():
    assert rule_classify("垃圾！！太差了！！")["emotion"] == "angry"
    assert rule_classify("你好")["emotion"] == "neutral"


def test_chat_returns_intent_json_fields(client):
    d = chat(client, "帮我查一下订单 SO20261101001")
    assert d["intent"] in INTENTS
    assert 0.0 <= d["confidence"] <= 1.0
    assert "trace" in d


def test_rule_classifies_spoken_product_questions():
    """口语化的商品问句必须落到商品咨询，不能掉进「其他」去澄清。

    参数名词（容量/功率/材质）只覆盖了「看参数」的问法；真实客户更常说
    「保温杯能装咖啡吗」「这个包防水吗」——一句规格词都没有，之前判「其他 0.3」，
    客户页会收到「您是想问哪方面」这种反问。这里钉住的是句式信号，不是商品名：
    以后加 SKU 不该需要回来改关键词表。
    """
    for text in ("保温杯能装咖啡吗", "保温杯可以装茶吗", "这个包防水吗",
                 "乳胶枕能水洗吗", "暖风机适合放卧室吗", "这个会不会坏",
                 "台灯怎么清洗", "喂食器装得下 4L 吗", "这个材质会不会过敏"):
        r = rule_classify(text)
        assert r["intent"] == "商品咨询", text
        assert r["confidence"] >= 0.6, f"{text} 置信度压不到阈值，router 仍会走澄清"


def test_spoken_phrases_do_not_steal_other_intents():
    """放宽商品咨询不能把「能不能快点发货 / 能不能退货 / 能便宜点吗」抢过来。

    靠 _RULES 的顺序：物流、退款、优惠都排在商品咨询前面，先命中先赢。
    这条用例盯着「加词加出串味」——顺序一旦被调乱，这里会立刻红。
    """
    cases = {
        "能不能快点发货": "物流查询",
        "能不能退货": "退换货/退款",
        "能便宜点吗": "优惠活动",
        "会不会是骗子": "其他",          # 不能因为「会不会」被当成商品咨询
        "今天天气不错": "闲聊",
        "呃那个就是嗯": "其他",
    }
    for text, intent in cases.items():
        assert rule_classify(text)["intent"] == intent, text


def test_spoken_product_question_does_not_clarify(client):
    """端到端：问「保温杯能装咖啡吗」不能回「换个说法」。"""
    d = chat(client, "保温杯能装咖啡吗")
    assert d["intent"] == "商品咨询"
    assert d["route"] != "clarify", d["answer"]


def test_llm_uncertain_other_yields_to_rule(monkeypatch):
    """模型判「其他」且置信度不够时，规则器有答案就听规则的。

    实测「通勤包能淋雨吗」被模型判成「其他 0.3」→ router 回「换个说法」，
    可用户问的就是商品面料。这里钉住：低置信的「其他」不许直接吃掉一个能归类的问句。
    """
    import asyncio

    from app.agent.nodes import intent as intent_mod

    _fake_llm(monkeypatch, '{"intent": "其他", "confidence": 0.3, "entities": {}, "emotion": "neutral", "query": ""}')
    r = asyncio.run(intent_mod.classify("通勤包能淋雨吗"))
    assert r["intent"] == "商品咨询"
    assert r["confidence"] >= intent_mod.settings.intent_confidence_threshold, "接管后必须过得了 router 的阈值"
    assert r["method"] == "llm+rule", "统计口径要能看出这轮不是纯模型判的"


def test_llm_confident_other_is_not_overridden(monkeypatch):
    """模型很有把握地判「其他」时不抢它的判断：那是真的答不上来，该走澄清。"""
    import asyncio

    from app.agent.nodes import intent as intent_mod

    _fake_llm(monkeypatch, '{"intent": "其他", "confidence": 0.95, "entities": {}, "emotion": "neutral", "query": ""}')
    r = asyncio.run(intent_mod.classify("保温杯能装咖啡吗"))
    assert r["intent"] == "其他"
    assert r["method"] == "llm"


def _fake_llm(monkeypatch, payload: str):
    """把意图模型换成固定 JSON 输出的假实现（测试默认跑 mock 模式，不会调真模型）。"""
    from app.agent.nodes import intent as intent_mod

    class _Resp:
        content = payload

    class _LLM:
        async def chat(self, *_a, **_k):
            return _Resp()

    monkeypatch.setattr(intent_mod.settings, "llm_mode", "online")
    monkeypatch.setattr(intent_mod, "llm", _LLM())






def test_shipping_questions_are_not_misunderstood():
    """问运费不能走澄清。

    「到美国运费多少」既不在商品词表也不在活动词表时会被判「其他 0.3」，
    router 直接反问「您能说具体点吗」—— 而它是有明确答案的政策问题。
    「退货运费谁承担」仍要走退款（靠 _RULES 的先后顺序保证），不能被「运费」抢走。
    """
    for q in ("深圳直发到美国要多少运费", "满多少免运费", "运费怎么算"):
        assert rule_classify(q)["intent"] == "优惠活动", q
    assert rule_classify("退货运费谁承担")["intent"] == "退换货/退款"


def test_policy_questions_are_classified_as_policy():
    """支付方式 / 发票 / 币种 / 关税 / 保修 / 改地址 必须归「政策咨询」。

    这一整类原来被提示词明确指成「其他」（"只问发票怎么开、没有指定订单的，归其他"），
    而「其他」在路由表里直接进澄清 —— 知识库那条「支持哪些支付方式」的 FAQ 从来没被查过，
    客户看到的是「抱歉，我还没太理解您的意思」。规律是把它们当作「流程规则」单独成类走 RAG。
    """
    cases = {
        "你们支持哪些付款方式": "政策咨询",
        "支持 PayPal 吗": "政策咨询",
        "能开增值税发票吗": "政策咨询",
        "怎么改收货地址": "政策咨询",
        "关税谁承担": "政策咨询",
        "保修多久": "政策咨询",
        "你们能寄到哪些国家": "政策咨询",
    }
    for text, intent in cases.items():
        assert rule_classify(text)["intent"] == intent, (text, rule_classify(text))


def test_policy_rules_do_not_steal_neighbours():
    """新增类别不能抢走退款 / 物流 / 优惠 —— 这三类由 _RULES 的先后顺序保证。"""
    # 退货运费：退款优先于政策（政策词表里没有「运费」，也不该有）
    assert rule_classify("退货运费谁承担")["intent"] == "退换货/退款"
    # 运费：属于活动（答案在活动表），不是政策
    for q in ("深圳直发到美国要多少运费", "满多少免运费"):
        assert rule_classify(q)["intent"] == "优惠活动", q
    # 物流：政策词表里的「能寄到」不能把「快递到哪了」抢过来
    for q in ("快递到哪了", "我的订单什么时候到", "运单号发我一下"):
        assert rule_classify(q)["intent"] == "物流查询", q


def test_policy_intent_routes_to_rag():
    """政策咨询必须走检索，不能落回澄清。"""
    from app.agent.nodes.router import ROUTE_TABLE

    assert ROUTE_TABLE["政策咨询"] == "rag"
    from app.agent.nodes.rag import COLLECTIONS_BY_INTENT

    assert "faq" in COLLECTIONS_BY_INTENT["政策咨询"]
