"""
工具节点（ReAct 循环）：
  LLM 决定调用哪些工具 -> 执行 -> 把结果喂回 LLM -> 直到模型直接给出回答或达到循环上限。
所有工具调用都经过 BaseTool.__call__（校验 / 超时 / 重试 / 日志）。

最终回答走**真流式**：模型边生成边把文本片推给前端（跟知识库那条一样逐字），
中间轮的过渡语由 `_StreamGate` 拦掉，不会留在正文里。
"""
from __future__ import annotations

import json
import re
from typing import Any

from app.agent.state import ChatState, add_trace, emit
from app.core import confirm, money
from app.core.config import settings
from app.core.llm import llm
from app.core.logger import get_logger
from app.core.masker import mask_text
from app.core.text import strip_markdown
from app.agent.prompts.templates import TOOL_SYSTEM
from app.tools.registry import get_tool, schemas
from app.tools.base import ToolContext

log = get_logger("agent")

# 首包压住多少字再开始推送。
# 模型调工具前常先说一句「我先帮您查一下最近三笔订单」，直接转发这句话就会占住气泡，
# 等工具跑完最终回答再出现时，正文变成「过渡语 + 回答」两段。判定「这轮到底说不说话」
# 只能靠 tool_call 分片出不出现，所以先压着：一旦出现 tool_call 整段丢弃；压满这个字数
# 还没出现，才认定是纯文本回答轮，开始逐片推。24 字≈一句短话，实测足够盖住这类过渡语。
HEAD_HOLD = 24

# 每种意图允许的工具，减少模型误选
TOOLS_BY_INTENT = {
    "订单查询": ["list_orders", "get_order"],
    "物流查询": ["list_orders", "get_logistics", "get_order"],
    "退换货/退款": ["list_orders", "get_refund_progress", "calc_refund", "apply_refund", "search_knowledge", "get_order"],
    "优惠活动": ["calc_coupon", "calc_price_diff", "search_knowledge"],
}


def _progress_line(text: str, limit: int = 28) -> str:
    """把工具轮里的过渡语压成一行等待文案。

    这段话不进回答（它只是「我先帮您查一下」），但扔掉可惜 —— 正好替换气泡里那句
    机械的「正在查询订单列表…」。太长会撑爆气泡，只取第一句。
    """
    line = re.split(r"[\n。！？!?]", (text or "").strip(), maxsplit=1)[0].strip()
    if not line:
        return ""
    return mask_text(strip_markdown(line))[:limit]


class _StreamGate:
    """管住一轮 ReAct 的文本片：先压着，确认不是工具轮的过渡语再逐片推给前端。

    三种归宿：
      - 压满 `hold` 字仍没有 tool_call  → 纯文本回答轮，开始真流式；
      - 中途出现 tool_call             → 过渡语整段丢弃，顺带当一句等待文案上报；
      - 流结束才够字数 / 整段很短        → 由 `finish()` 一次补出去。
    """

    def __init__(self, state: ChatState, hold: int = HEAD_HOLD) -> None:
        self.state = state
        self.hold = hold
        self.pending: list[str] = []
        self.sent: list[str] = []
        self.streaming = False
        self.tool_round = False

    def on_tool(self) -> None:
        self.tool_round = True
        said = "".join(self.sent) + "".join(self.pending)
        if self.sent:
            # 过渡语超过首包长度，前半截已经推给前端了。这段字收不回来，只能让前端撤回：
            # 留在气泡里，最终回答就会变成「我先帮您查一下…」+ 回答两段。
            emit(self.state, "token_reset")
            self.sent.clear()
        self.pending.clear()
        line = _progress_line(said)
        if line:
            emit(self.state, "progress", text=line)

    def on_text(self, piece: str) -> None:
        if self.tool_round:          # 已判定是工具轮：后面再冒出来的字也不要
            return
        if self.streaming:
            self._send(piece)
            return
        self.pending.append(piece)
        if sum(len(p) for p in self.pending) >= self.hold:
            self.streaming = True
            for p in self.pending:
                self._send(p)
            self.pending.clear()

    def finish(self) -> str:
        """本轮是最终回答：把还压着的开头补出去，返回已推送的完整文本。"""
        if not self.tool_round:
            for p in self.pending:
                self._send(p)
            self.pending.clear()
        return "".join(self.sent)

    def _send(self, piece: str) -> None:
        emit(self.state, "token", text=piece)
        self.sent.append(piece)



def _get_db(config):
    from sqlalchemy.orm import Session

    db = (config or {}).get("configurable", {}).get("db")
    assert isinstance(db, Session), "缺少 db，请通过 configurable 传入"
    return db


async def tools_node(state: ChatState, config=None) -> dict:
    db = _get_db(config)
    intent = state.get("intent", "其他")
    names = TOOLS_BY_INTENT.get(intent, ["search_knowledge"])
    ctx = ToolContext(db=db, user_id=state.get("user_id"),
                      session_id=state["session_id"], message_id=state.get("message_id"))
    tool_calls: list[dict] = []
    messages: list[dict] = [
        {"role": "system", "content": TOOL_SYSTEM},
        *[{"role": h["role"], "content": h["content"]} for h in state.get("history", [])[-6:]],
        {"role": "user", "content": state["masked_input"]},
    ]
    answer = ""
    for _ in range(settings.max_tool_loops):
        if settings.llm_mode.lower() == "mock":
            answer = await _mock_run(state, ctx, names, tool_calls)
            break
        gate = _StreamGate(state)
        ai = await llm.chat_react(messages, tools=schemas(names),
                                  on_text=gate.on_text, on_tool=gate.on_tool)
        calls = getattr(ai, "tool_calls", None) or []
        if not calls:
            # 最终回答：已推出去的就是正文，state 里的 answer 必须与前端收到的逐字一致，
            # 否则刷新历史记录会看到和刚才不一样的文字。
            answer = (gate.finish() or (ai.content or "")).strip()
            break
        # 先把带 tool_calls 的 AI 消息加入上下文
        messages.append({"role": "assistant", "content": ai.content or "",
                         "tool_calls": [{"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["args"], ensure_ascii=False)}} for c in calls]})
        for c in calls:
            tool = get_tool(c["name"])
            if not tool:
                result = {"success": False, "error": f"未知工具 {c['name']}"}
            elif tool.is_write and not confirm.verify(state.get("confirm_token"), state["session_id"],
                                                      c["name"], c["args"]):
                # 需要用户确认：下发一张绑定「会话 + 工具 + 参数」的票据，客户端无法伪造
                result = {"success": False, "code": "NEED_CONFIRM",
                          "error": "该操作需要用户明确确认后才能执行",
                          "action": tool.description,
                          "confirm_token": confirm.issue(state["session_id"], c["name"], c["args"])}
            else:
                emit(state, "tool_call", name=c["name"], arguments=c["args"])
                result = await tool(ctx, c["args"])
            emit(state, "tool_result", name=c["name"], result=result)
            tool_calls.append({"name": c["name"], "arguments": c["args"], "result": result, "success": result.get("success", True)})
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(result, ensure_ascii=False)})
    # 工具调用失败 / 循环打满都没拿到回答：这是服务端故障，不是「知识库没写」。
    # 打上 fault，前端才会默认把这条回答的追踪号亮出来让用户报障。
    fault: dict[str, bool] = {}
    if not answer:
        # 不是「知识库没写」，是服务端没跑通。文案要区分开，并给用户一个明确动作；
        # 顺便说明「不是您这边的问题」，避免客户以为是自己操作错了。
        answer = ("查询的时候系统出了点状况，没能拿到您的数据，不是您这边的问题。"
                  "稍后再发我一次，或者输入「转人工」让客服帮您查。")
        fault["fault"] = True
    resolved = bool(tool_calls) and any(tc["success"] for tc in tool_calls)
    add_trace(state, "tools", loops=state.get("tool_loops", 0) + 1, calls=[c["name"] for c in tool_calls])
    return {"answer": answer, "tool_calls": tool_calls, "tool_loops": state.get("tool_loops", 0) + 1,
            "resolved": resolved, "route": "tools", **fault}


async def _mock_run(state: ChatState, ctx: ToolContext, names: list[str], tool_calls: list[dict]) -> str:
    """离线模式：按意图直接调用对应工具，并用模板组织回答。"""
    text = state["masked_input"]
    entities = state.get("entities") or {}
    order_id = entities.get("order_id") or ""
    intent = state.get("intent")
    calls = []
    if intent == "订单查询":
        calls = [("get_order", {"order_id": order_id})] if order_id else [("list_orders", {})]
    elif intent == "物流查询":
        calls = [("get_logistics", {"order_id": order_id})] if order_id else [("list_orders", {})]
    elif intent == "退换货/退款":
        # 有订单号 -> 查退款进度；否则 -> 查售后政策
        if order_id and ctx.user_id:
            calls = [("get_refund_progress", {"order_id": order_id})]
        else:
            calls = [("search_knowledge", {"query": text})]
    parts = []
    for name, args in calls:
        tool = get_tool(name)
        if not tool or name not in names:
            continue
        if tool.is_write:
            continue
        emit(state, "tool_call", name=name, arguments=args)
        res = await tool(ctx, args)
        emit(state, "tool_result", name=name, result=res)
        tool_calls.append({"name": name, "arguments": args, "result": res, "success": res.get("success", True)})
        parts.append(_render(name, res))
    return "\n".join(p for p in parts if p) or "请提供订单号（形如 SO20261101001），我来帮您查询。"


def _render(name: str, res: dict) -> str:
    if not res.get("success"):
        return res.get("error", "查询失败")
    # 不能用 `res.get("data") or {}`：空列表会被当成假值替换成 {}，
    # 下面所有 isinstance(d, list) 的分支就全部失效，客户看到的是字面量 "{}"。
    d = res.get("data")
    if d is None:
        d = {}
    if name == "list_orders" and isinstance(d, list):
        if not d:
            return ("您名下暂时还没有订单。如果是用别的账号下的单，可以换账号登录再查；"
                    "也可以直接把订单号发我。")
        lines = ["您最近的订单："] + [f"· {o['order_id']} {o['product_name']} ×{o['quantity']}，{o['status_text']}" for o in d]
        return "\n".join(lines)
    if name == "get_order" and isinstance(d, dict):
        return (f"订单 {d['order_id']}：{d['product_name']} ×{d['quantity']}，实付 {money.fmt(d['pay_amount'])}，"
                f"状态：{d['status_text']}。收货人 {d['receiver']}（{d['receiver_phone']}），{d['receiver_address']}。")
    if name == "get_logistics" and isinstance(d, dict):
        if not d.get("traces"):
            # 「暂无轨迹」最容易让客户以为单子丢了：补一句原因，别让空白自己说话
            return f"订单 {d['order_id']} 暂时还没有物流轨迹，可能刚出库还没被承运商揽收，{d.get('eta', '')}。"
        lines = [f"订单 {d['order_id']} 由{d['carrier']}承运（{d['tracking_no']}），当前：{d['status_text']}，预计 {d['eta']}。轨迹："]
        lines += [f"· {t['time']} {t['node']}：{t['desc']}" for t in d["traces"]]
        return "\n".join(lines)
    if name == "get_refund_progress" and isinstance(d, dict):
        if d.get("status") == "none":
            return (f"订单 {d['order_id']} 目前没有退款申请记录。如果需要退款，可以在订单里发起，"
                    "也可以告诉我具体原因，我帮您看怎么处理。")
        return f"订单 {d['order_id']} 的退款（{d['refund_id']}）状态：{d['status_text']}，金额 {money.fmt(d['amount'])}。"
    if name == "search_knowledge" and isinstance(d, list):
        return d[0]["text"] if d else "知识库里暂时没有这条内容，您可以补充商品名或换个说法，我再找一次。"
    return json.dumps(d, ensure_ascii=False)[:300]
