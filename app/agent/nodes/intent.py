"""
意图识别节点：LLM 结构化输出 -> 校验 -> 失败回退规则分类器。
输出 {intent, confidence, entities, emotion}
"""
from __future__ import annotations

import json
import re

from app.agent.prompts.templates import INTENT_SYSTEM, INTENT_USER
from app.agent.state import ChatState, add_trace, emit
from app.agent.nodes.smalltalk import detect as detect_smalltalk
from app.core.config import settings
from app.core.exceptions import LLMError
from app.core.llm import llm

INTENTS = ["商品咨询", "政策咨询", "订单查询", "物流查询", "退换货/退款", "售后投诉",
           "优惠活动", "转人工", "闲聊", "其他"]

# 规则分类器关键词。列表顺序即优先级：同一句话命中多个类别时，靠前的优先。
_RULES: list[tuple[str, list[str]]] = [
    ("转人工", ["人工", "真人", "转人工", "客服电话", "找个人", "真人客服"]),
    ("售后投诉", ["投诉", "曝光", "太差", "垃圾", "骗人", "315", "消协", "起诉", "索赔", "赔偿"]),
    ("退款", ["退款", "退货", "退钱", "换货", "退换", "售后", "退货政策", "退款进度"]),
    # 政策咨询：支付方式、币种汇率、发票、关税清关、保修、改地址这类**流程规则**。
    # 它们既不是商品参数也不是活动（知识库在 FAQ 里），原来整类被归到「其他」→ 直接走澄清，
    # 表现为「客户问付款方式，客服回一句『换个说法』」——知识库明明有这条答案却没去查。
    # 放在商品咨询之前：商品词表里的「支持」会把「支持哪些付款方式」抢成商品咨询；
    # 放在物流之前：物流词表里的「到哪」会把「能寄到哪些国家」抢成查物流。
    # 不把「运费」放进来：「运费怎么算」「满多少免运」属于优惠活动（答案在活动表里），
    # 「退货运费谁承担」要先命中退款——这两条由 _RULES 的先后顺序保证，改动前先看 test_intent。
    ("政策咨询", ["支付方式", "付款方式", "支付", "付款", "信用卡", "paypal", "visa", "mastercard",
                  "amex", "apple pay", "google pay", "货到付款", "cod", "分期",
                  "发票", "开票", "税号", "增值税",
                  "币种", "汇率", "货币转换", "结算币",
                  "关税", "清关", "报关", "duty",
                  "保修", "保修期", "质保", "维修",
                  "改地址", "改收货地址", "换地址", "收货地址",
                  "配送范围", "能寄到", "寄到哪些", "发哪些国家"]),
    ("物流查询", ["物流", "快递", "到哪", "什么时候到", "发货", "签收", "运单", "配送"]),
    ("订单查询", ["订单", "我买的", "买了什么", "我的购买", "单号", "order"]),
    # 运费/邮费也算活动政策：答案在活动表里（满 $99 免国际运费、深圳直发满 $149），
    # 不加这几个词时「到美国运费多少」会判「其他」走澄清，用户被反问一遍才得到答案。
    # 注意这一行排在「退款」之后：「退货运费谁承担」先命中退货，不会被抢走。
    ("优惠活动", ["优惠", "优惠券", "满减", "折扣", "活动", "价保", "便宜", "红包", "补贴", "大促", "秒杀", "会员日",
                  "运费", "邮费", "免运", "包邮", "shipping"]),
    # 商品咨询：前一半是「参数名词」，后一半是口语化的使用/保养/好坏判断。
    # 只放参数名词时，「保温杯能装咖啡吗」这种最常见的一类问法一个词都不命中，
    # 规则器只能判「其他 0.3」，router 直接走澄清——用户明明在问商品，客服却反问
    # 「您是想问哪方面」。加的是句式信号不是商品名：新增 SKU 不需要回来改这张表。
    # 这里不加单字「会不会」「能」：前者会把「会不会是骗子」拉出高风险链路，
    # 后者命中太泛。要宽松就加完整的四字组合。
    ("商品咨询", ["尺寸", "规格", "参数", "材质", "颜色", "库存", "有货", "怎么用", "保修", "多久", "型号", "多少钱", "价格",
                "容量", "功率", "重量", "适用", "加湿器", "无人机", "乳胶枕", "充电器", "键盘", "电池", "像素", "相机", "接口", "支持",
                # 能不能做某事 / 会不会用坏
                "能装", "可以装", "能不能", "装得下", "可以放", "能放", "适合",
                "会不会坏", "会不会漏", "会不会变", "会不会掉", "会不会有味道",
                # 清洁保养
                "能洗", "可以洗", "水洗", "机洗", "清洗", "清洁", "保养", "怎么洗",
                # 品质与安全
                "防水", "防泼水", "淋雨", "防漏", "保温", "耐用", "掉色", "变形", "异味", "有毒", "安全吗", "会不会过敏"]),
]
_ORDER_ID = re.compile(r"SO\d{9,13}")


def rule_classify(text: str) -> dict:
    """
    关键词规则分类。
    按 _RULES 顺序逐个类别检查，第一个命中的类别即结果；
    命中关键词越多置信度越高（0.6 + 0.1 × 额外命中数，上限 0.9）。
    """
    lower = text.lower()
    for intent, kws in _RULES:
        hits = sum(1 for kw in kws if kw in lower)
        if hits:
            conf = min(0.9, 0.6 + 0.1 * (hits - 1))
            entities: dict = {}
            m = _ORDER_ID.search(text)
            if m:
                entities["order_id"] = m.group(0)
            return {"intent": _normalize(intent), "confidence": conf,
                    "entities": entities, "emotion": _emotion(text)}
    if detect_smalltalk(text):
        return {"intent": "闲聊", "confidence": 0.95, "entities": {}, "emotion": _emotion(text)}
    return {"intent": "其他", "confidence": 0.3, "entities": {}, "emotion": _emotion(text)}


def _normalize(name: str) -> str:
    return "退换货/退款" if name == "退款" else name


def _emotion(text: str) -> str:
    angry_words = ["垃圾", "骗", "投诉", "曝光", "恶心", "无语", "差劲", "傻"]
    if sum(text.count(w) for w in angry_words) >= 2 or text.count("!") + text.count("！") >= 2:
        return "angry"
    return "neutral"


def _parse_json(text: str) -> dict | None:
    s, e = text.find("{"), text.rfind("}")
    if s < 0 or e <= s:
        return None
    try:
        return json.loads(text[s : e + 1])
    except Exception:  # noqa: BLE001
        return None


async def classify(text: str, history: list[dict] | None = None) -> dict:
    """LLM 分类，失败回退规则。返回带 method 字段的结果。"""
    if settings.llm_mode.lower() == "mock":
        r = rule_classify(text)
        r["method"] = "rule"
        return r
    conv = "\n".join(f"{'用户' if h['role']=='user' else '客服'}：{h['content']}" for h in (history or [])[-6:])
    try:
        raw = await llm.chat([
            {"role": "system", "content": INTENT_SYSTEM},
            {"role": "user", "content": INTENT_USER.format(text=text, history=conv or "无")},
        ])
        content = raw.content if hasattr(raw, "content") else str(raw)
        data = _parse_json(content)
        if not data or data.get("intent") not in INTENTS:
            raise ValueError("意图 JSON 不合法")
        conf = float(data.get("confidence", 0))
        entities = data.get("entities") or {}
        if isinstance(entities, list):
            entities = {}
        intent = data["intent"]
        method = "llm"
        # 模型把问候/致谢判成"其他"时纠正为"闲聊"，避免后续走检索并误建工单
        if intent == "其他" and detect_smalltalk(text):
            intent, conf = "闲聊", max(conf, 0.9)
            method = "llm+rule"
        # 模型说"我不确定"，但规则器有明确答案时听规则的。
        # 与上面那条纠正同一思路：模型给「其他」只说明它没归类成功，不代表问题与业务无关。
        # 实测「通勤包能淋雨吗」会被判成「其他 0.3」，router 直接回「换个说法」——
        # 用户明明在问商品面料。只在低置信时接管，模型给出确定分类时不抢它的判断。
        if intent == "其他" and conf < settings.intent_confidence_threshold:
            ruled = rule_classify(text)
            if ruled["intent"] not in ("其他", "闲聊"):
                intent, conf = ruled["intent"], max(conf, ruled["confidence"])
                entities = entities or ruled["entities"]
                method = "llm+rule"
        elif conf < settings.intent_confidence_threshold:
            # 模型给了类别但没把握（如「优惠活动 0.55」），规则器独立命中了**同一类**：
            # 两个信号一致就抬到阈值以上，否则 router 会拿一个 0.55 去走澄清 ——
            # 用户问「到美国运费多少」，明明活动表里就写着答案，却被反问「说具体点」。
            # 只在类别相同时抬，不改变语义；规则若指向别的类别，仍然听模型的（无从判断谁对）。
            ruled = rule_classify(text)
            if ruled["intent"] == intent and ruled["confidence"] >= settings.intent_confidence_threshold:
                conf = ruled["confidence"]
                method = "llm+rule"
        return {
            "intent": intent,
            "confidence": max(0.0, min(1.0, conf)),
            "entities": entities,
            "emotion": data.get("emotion", "neutral") or "neutral",
            "query": str(data.get("query") or "").strip(),
            "method": method,
        }
    except (LLMError, ValueError, TypeError) as e:
        from app.core.logger import get_logger
        get_logger("agent").warning("LLM 意图识别失败，回退规则: %s", e)
        r = rule_classify(text)
        r["method"] = "rule"
        return r


async def intent_node(state: ChatState, config=None) -> dict:
    text = state["masked_input"]
    result = await classify(text, state.get("history"))
    add_trace(state, "intent", **result)
    emit(state, "intent", intent=result["intent"], confidence=result["confidence"])
    return {
        "intent": result["intent"],
        "confidence": result["confidence"],
        "entities": result["entities"],
        "emotion": result["emotion"],
        "intent_method": result["method"],
        # 意图识别顺带完成的查询改写，RAG 直接复用，省一次模型调用
        "rewritten_query": result.get("query") or "",
    }
