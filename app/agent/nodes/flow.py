"""问答流节点：关键词命中配置好的话术树 -> 固定流程作答，不再走模型。

放在 context 之后、intent 之前：运营配的流程优先级高于模型的自由判断，
但「转人工 / 投诉 / 起诉」这类必须升级的场景一律让路给原链路（含人工兜底）。

流程游标存在 session.flow_state 上（不是进程内存），超时 15 分钟自动失效。
"""
from __future__ import annotations

import re

from sqlalchemy.orm import Session

from app.agent import flows
from app.agent.nodes.router import HIGH_RISK_WORDS
from app.agent.state import ChatState, add_trace, emit
from app.db.models import QaFlow
from app.db.models import Session as ChatSession

# 与 intent.py 同一口径：句子里带了订单号，说明要查这一单的实时数据
_ORDER_ID = re.compile(r"SO\d{9,13}")


def _get_db(config) -> Session:
    db = (config or {}).get("configurable", {}).get("db")
    assert isinstance(db, Session), "缺少 db，请通过 configurable 传入"
    return db


def _clear(db: Session, sess: ChatSession | None) -> None:
    if sess is not None and sess.flow_state:
        sess.flow_state = None
        db.commit()


def _reply(state: ChatState, flow: QaFlow, answer: str) -> dict:
    add_trace(state, "flow", flow=flow.code, name=flow.name, answer=answer[:120])
    emit(state, "route", route="flow")
    return {
        "answer": answer, "route": "flow", "intent": "问答流", "confidence": 1.0,
        "resolved": True, "need_human": False, "clarify_kind": "",
        # 来源条的显示口径：标题用流程名，右侧标「标准问答流」；
        # 不写「问答流：xxx」——那是内部术语，客户看着像系统名而非资料
        "sources": [{"index": 1, "title": flow.name, "source": "标准问答流",
                     "collection": "flow", "score": 1.0}],
    }


def flow_node(state: ChatState, config=None) -> dict:
    db = _get_db(config)
    text = state.get("masked_input") or state.get("input") or ""
    sess = db.get(ChatSession, state["session_id"])

    # 明确要人工 / 高风险：退出流程，交给 intent-router 去建单
    if "转人工" in text or any(w in text for w in HIGH_RISK_WORDS):
        _clear(db, sess)
        return {}

    st = sess.flow_state if sess else None
    if flows.state_valid(st):
        flow = db.get(QaFlow, st["flow_id"])
        if flow is not None and flow.enabled:
            nodes = flow.nodes or []
            ask = flows.find_node(nodes, st["node_id"])
            if ask and ask.get("type") == "ask":
                opt = flows.match_option(ask, text)
                if opt is not None:
                    nxt = flows.find_node(nodes, opt.get("next")) or flows.next_of(nodes, ask)
                    answer, next_ask = flows.run_from(nodes, nxt)
                    sess.flow_state = flows.new_state(flow, next_ask)
                    db.commit()
                    return _reply(state, flow, answer or (flow.fallback_text or "好的，已收到。"))
                # 选项没对上：重问一次，并把游标续期，避免用户刚看清就超时。
                # 不要只说「请回复选项编号」——客户可能压根没看懂这是在让选选项，
                # 给个例子（1）并允许他直接描述情况，比命令式提示好用。
                sess.flow_state = flows.new_state(flow, ask)
                db.commit()
                hint = flow.fallback_text or (
                    "没太看明白您选的是哪一项～ 直接回数字就行（比如 1）；"
                    "也可以把您的情况说一下，或者输入「转人工」。")
                return _reply(state, flow, f"{flows.render(ask)}\n{hint}")
            # 游标指向的节点已经不在了（配置被改过）：清掉后重新匹配
            _clear(db, sess)
        else:
            _clear(db, sess)

    # 带订单号的新问题不拦：「SO20261101001 快递到哪了」要的是这一单的实时轨迹，
    # 话术树只能反问「发货了吗」，让路给 tools 才查得到。
    # 注意位置：放在游标分支之后，正在走的流程里补发订单号仍然算选项输入。
    if _ORDER_ID.search(text) and not flows.state_valid(sess.flow_state if sess else None):
        return {}

    enabled = db.query(QaFlow).filter(QaFlow.enabled.is_(True)).all()
    flow = flows.match_flow(enabled, text)
    if flow is None or not flow.nodes:
        return {}

    answer, next_ask = flows.run_from(flow.nodes, None)
    if not answer:
        return {}
    flow.hits = (flow.hits or 0) + 1
    if sess is not None:
        sess.flow_state = flows.new_state(flow, next_ask)
    db.commit()
    return _reply(state, flow, answer)


def route_after_flow(state: ChatState) -> str:
    """命中流程直接结束本轮（answer 已定稿）；否则进意图识别。"""
    return "flow_end" if state.get("route") == "flow" else "intent"
