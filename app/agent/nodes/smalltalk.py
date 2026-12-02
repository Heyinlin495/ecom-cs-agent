"""
闲聊 / 澄清节点。

解决两类"不该建工单"的场景：
  1. 问候语、致谢、告别、问"你是谁"，以及情绪表达 / 生活琐事 —— 直接友好回应，绝不创建工单；
  2. 没听懂 / 知识库没查到 —— 先给一次澄清话术，把判断依据告诉用户，
     连续 N 轮仍无法解决才升级人工（由 router / rag 节点控制）。
"""
from __future__ import annotations

import re

from app.agent.state import ChatState, add_trace

_PUNCT = re.compile(r"[\s，。．！!？?~～,、：:；;…\.\-—_]+")

GREET_WORDS = ("你好", "您好", "哈喽", "哈啰", "hi", "hello", "在吗", "在么", "在不在",
               "有人吗", "早上好", "上午好", "中午好", "下午好", "晚上好", "早安", "晚安")
THANKS_WORDS = ("谢谢", "多谢", "感谢", "thanks", "thankyou", "辛苦了")
ACK_WORDS = {"嗯", "嗯嗯", "哦", "好的", "好", "ok", "okay", "收到", "知道了", "明白了", "可以", "行", "行吧", "好滴"}
BYE_WORDS = ("再见", "拜拜", "bye", "没事了", "不用了", "先这样")
CAP_WORDS = ("你是谁", "你叫什么", "你能做什么", "能做什么", "会什么", "能帮我做什么",
             "有什么功能", "你能干什么", "怎么用你", "你是不是机器人", "是人工吗")

# 情绪 / 生活类闲聊。
# 原来只认「问候、致谢、告别、问身份」这四类，客户说「我想哭」时 detect() 返回 None，
# smalltalk_node 就静默兜底成 GREETING_REPLY —— 客户得到的是「您好呀，直接说问题就行」，
# 答非所问；「今天天气不错」这类又会被判「其他」，回一句「我还没太理解」。
# 机器人可以不懂业务，但不能听不懂一句"我今天很难受"。
SAD_WORDS = ("想哭", "难受", "难过", "委屈", "伤心", "不开心", "心情不好", "心情差",
             "郁闷", "emo", "低落", "焦虑", "压力大", "失眠", "心累", "孤单", "孤独",
             "失恋", "分手", "单身")
TIRED_WORDS = ("好累", "太累", "累死", "累了", "好烦", "烦死", "心烦", "崩溃", "受不了",
               "不想上班", "太难了", "撑不住", "熬不住", "好困", "没力气")
# 明显的负面情绪：先接住，再给出口。不建工单（工单解决不了情绪），也不装懂。
HEAVY_WORDS = ("想死", "不想活", "活不下去", "绝望", "抑郁", "撑不下去", "没意思了")
CASUAL_WORDS = ("天气", "下雨", "下雪", "降温", "周末", "假期", "放假", "吃饭", "好饿", "饿了",
                "无聊", "哈哈", "笑死", "星座", "生日", "旅游", "加班")
# 生活闲聊只在「没有在问事」时成立：一旦句子里带疑问/能力信号，它多半是在问商品
# （「投影仪能看电影吗」「保温杯能装咖啡吗」），必须交回意图分类。
# 这也是这里不敢放「咖啡/电影/游戏」这类词的原因 —— 它们几乎总是商品的使用场景。
_QUESTION_WORDS = ("能", "可以", "怎么", "多少", "吗", "呢", "支持", "有没有", "是不是", "哪", "谁")

# 业务词：只要句子里带着这些词，就说明客户在说正事（哪怕夹着情绪），
# 一律交回意图分类 —— 否则「订单还没到，我太难了」会被当成一句情绪安慰敷衍掉。
_BIZ_WORDS = ("订单", "单号", "物流", "快递", "发货", "签收", "退款", "退货", "换货", "售后",
              "商品", "产品", "价格", "多少钱", "优惠", "券", "运费", "邮费", "包邮", "发票",
              "地址", "尺码", "质量", "坏了", "破损", "漏发", "错发", "投诉", "维修", "保修",
              "服务", "态度")

GREETING_REPLY = "您好呀，我是奶蛙 😊 直接说问题就行，查订单、物流、退换货、商品参数都可以问我。"
THANKS_REPLY = "不客气～还有其他需要帮忙的吗？查订单、物流、售后都可以找我。"
BYE_REPLY = "好的，祝您购物愉快～有问题随时找我。"
CAPABILITY_REPLY = (
    "我是电商平台的智能客服奶蛙，可以查订单/物流/退款、答商品和售后政策、算优惠券，"
    "遇到我处理不了的问题会帮您转接人工客服。"
)
# 判成闲聊但认不出具体类别时的兜底（原来是直接甩 GREETING_REPLY，等于没听懂还自我介绍一遍）。
GENERIC_REPLY = (
    "我在～ 您慢慢说，我尽量帮您。\n"
    "如果是买东西遇到问题，直接说订单号或商品名，我马上帮您查。"
)

SAD_REPLIES = (
    "听起来今天不太好过 🫂 想说点什么都可以跟我说。要是购物上有不顺心的，也可以一起看看怎么解决。",
    "抱抱，情绪不好的时候确实做什么都没劲。您愿意的话可以跟我讲讲；要处理订单或售后，我也随时能帮您。",
)
TIRED_REPLIES = (
    "辛苦啦～ 也给自己留点喘气的时间。要是有订单、快递之类的琐事要处理，交给我就行。",
    "听着就挺累的。先歇一会儿吧，有要查的单子或要问的售后，随时跟我说。",
)
HEAVY_REPLIES = (
    "听到您这么说我有点担心。您现在的感受很重要，别一个人扛着 —— 试着跟身边信任的人说说，"
    "或者联系专业的心理支持。购物的事不着急，我一直在这儿。",
    "我在的。您现在可能很难受，先照顾好自己的情绪；如果能找到愿意听你说话的人，就跟他聊聊。"
    "需要我帮您处理订单或售后，随时说一声。",
)
CASUAL_REPLIES = (
    "哈哈，聊别的我也乐意 😄 不过我本职还是帮您看订单、物流这些，有需要随时喊我。",
    "听着挺好～ 我这边随时在，购物上有要查的、要问的，跟我说一声就行。",
)

CLARIFY_REPLY = (
    "我可能没完全抓住您的意思～ 您方便再说细一点吗？\n"
    "· 比如是下单、物流、退换货，还是商品本身的问题\n"
    "· 有订单号可以直接发我（形如 SO20261101001），我马上帮您查\n"
    "· 或者输入「转人工」，我帮您接人工客服"
)
CLARIFY_NO_RESULT_REPLY = (
    "这个问题我暂时没查到准确的说法，不想凭印象答您。\n"
    "· 补充一下商品名或订单号，我再找一次\n"
    "· 或者输入「转人工」，让客服帮您确认"
)


def _norm(text: str) -> str:
    return _PUNCT.sub("", (text or "").lower())


def _pick(replies: tuple[str, ...], text: str) -> str:
    """同一句话总得到同一句回复（可断言、不跳变），不同说法之间仍有变化。"""
    return replies[sum(map(ord, text)) % len(replies)]


def detect(text: str) -> tuple[str, str] | None:
    """识别闲聊类输入，返回 (类型, 回复文案)；非闲聊返回 None。

    只在短句场景生效，避免"你好，我的订单到哪了"被当成问候。
    """
    s = _norm(text)
    if not s:
        return None
    if any(w in s for w in CAP_WORDS):
        return "capability", CAPABILITY_REPLY
    if s in ACK_WORDS:
        return "thanks", THANKS_REPLY
    if len(s) <= 10 and any(w in s for w in BYE_WORDS):
        return "bye", BYE_REPLY
    if len(s) <= 10 and any(w in s for w in THANKS_WORDS):
        return "thanks", THANKS_REPLY
    # 带业务信息的句子一律交回意图分类：问候、情绪都不能把正事吞掉。
    if any(w in s for w in _BIZ_WORDS):
        return None
    if len(s) <= 14:
        if any(w in s for w in HEAVY_WORDS):
            return "emotion_heavy", _pick(HEAVY_REPLIES, s)
        if any(w in s for w in SAD_WORDS):
            return "emotion_sad", _pick(SAD_REPLIES, s)
        if any(w in s for w in TIRED_WORDS):
            return "emotion_tired", _pick(TIRED_REPLIES, s)
        if any(w in s for w in CASUAL_WORDS) and not any(w in s for w in _QUESTION_WORDS):
            return "casual", _pick(CASUAL_REPLIES, s)
    if len(s) <= 10 and any(w in s for w in GREET_WORDS):
        return "greet", GREETING_REPLY
    return None


async def smalltalk_node(state: ChatState, config=None) -> dict:
    """闲聊 / 澄清统一出口。澄清不计入"已解决"，以便多轮后升级人工。"""
    route = state.get("route", "")
    kind = state.get("clarify_kind") or "greet"
    if route == "clarify":
        answer = CLARIFY_NO_RESULT_REPLY if kind == "no_result" else CLARIFY_REPLY
        add_trace(state, "clarify", kind=kind)
        return {"answer": answer, "resolved": False}

    hit = detect(state.get("masked_input", ""))
    # 模型判了「闲聊」但文本认不出类别（如「我想笑」）：用「我在」兜底，
    # 不要退化成自我介绍 —— 那会让客户觉得机器人根本没在听。
    kind, reply = hit if hit else ("casual", GENERIC_REPLY)
    add_trace(state, "smalltalk", kind=kind)
    return {"answer": reply, "resolved": True}
