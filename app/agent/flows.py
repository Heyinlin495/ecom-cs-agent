"""问答流引擎：纯函数实现，Agent 节点与配置中心的「试跑」共用同一套逻辑。

节点结构（qa_flow.nodes，第一个为入口）：
    {"id": "n1", "type": "say", "text": "..."}                     # 说一句，自动往下走
    {"id": "n2", "type": "ask", "text": "...",
     "options": [{"label": "未拆封", "next": "n3"}]}                # 等用户选，命中后跳转
    {"id": "n3", "type": "end", "text": "..."}                     # 结束，清空会话游标

没有 next 的节点按数组顺序往下走；走到尾部视为结束。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from itertools import islice

from app.core.clock import now_app
from app.db.models import QaFlow

FLOW_TTL_MINUTES = 15
_LETTERS = "ABCDEFGH"


def find_node(nodes: list, node_id: str | None) -> dict | None:
    for n in nodes or []:
        if isinstance(n, dict) and n.get("id") == node_id:
            return n
    return None


def next_of(nodes: list, node: dict) -> dict | None:
    """显式 next 优先；否则取数组里的下一个。"""
    if node.get("next"):
        n = find_node(nodes, node["next"])
        if n:
            return n
    ids = [n.get("id") for n in nodes if isinstance(n, dict)]
    try:
        idx = ids.index(node.get("id"))
    except ValueError:
        return None
    return nodes[idx + 1] if idx + 1 < len(nodes) else None


def render(node: dict) -> str:
    """把一个节点渲染成给用户看的文本（ask 带上选项编号）。"""
    text = (node.get("text") or "").strip()
    opts = [o for o in (node.get("options") or []) if isinstance(o, dict)]
    if node.get("type") == "ask" and opts:
        lines = [f"{_LETTERS[i]}. {o.get('label', '')}" for i, o in enumerate(opts[:len(_LETTERS)])]
        return text + "\n" + "\n".join(lines)
    return text


def run_from(nodes: list, node: dict | None) -> tuple[str, dict | None]:
    """从 node 开始连续渲染，直到遇到 ask（返回它，等待用户）或结束（返回 None）。"""
    if not nodes:
        return "", None
    node = node or nodes[0]
    parts: list[str] = []
    for _ in islice(range(len(nodes) + 2), len(nodes) + 2):
        if not isinstance(node, dict):
            break
        parts.append(render(node))
        if node.get("type") == "ask":
            return "\n".join(p for p in parts if p), node
        if node.get("type") == "end":
            return "\n".join(p for p in parts if p), None
        node = next_of(nodes, node)
        if node is None:
            break
    return "\n".join(p for p in parts if p), None


def match_option(node: dict, text: str) -> dict | None:
    """把用户输入匹配到选项：支持「B」「b.」「已拆封」以及包含关系的口语。

    匹配顺序有讲究 —— 原来是一句 `label in low or low in label` 的双向子串：
    - `label in low`（输入含选项全称）本身没问题，但**按选项顺序**遍历，
      短选项会抢长的：客户答「发货」时「已发货」先命中，被理解成"已经发货了"；
    - `low in label`（输入是选项的一部分）更危险：答「拆封」时第一个包含它的
      「未拆封」直接命中，意思刚好说反。
    现在：精确 → 关键词 → 输入含选项全称（长的优先）→ 关键词包含 → 唯一的省略式匹配。
    省略式命中多个选项时返回 None（让上层重问），宁可多问一句也不要理解反。
    """
    opts = [o for o in (node.get("options") or []) if isinstance(o, dict)]
    raw = (text or "").strip()
    if not raw or not opts:
        return None
    low = raw.lower()

    # 纯字母 / 数字编号
    m = re.fullmatch(r"([a-h])\s*[.、)）]?", low)
    if m:
        idx = _LETTERS.lower().index(m.group(1))
        return opts[idx] if idx < len(opts) else None
    m = re.fullmatch(r"(\d{1,2})\s*[.、)）]?", low)
    if m:
        idx = int(m.group(1)) - 1
        return opts[idx] if 0 <= idx < len(opts) else None

    pairs = [(o, str(o.get("label", "")).strip().lower()) for o in opts]
    pairs = [(o, label) for o, label in pairs if label]

    # 1) 完全一致
    for o, label in pairs:
        if label == low:
            return o

    # 2) 关键词（运营显式配的，最可信）
    for o, _label in pairs:
        for kw in o.get("keywords") or []:
            k = str(kw).strip().lower()
            if k and k in low:
                return o

    # 3) 输入里包含选项全称：长选项优先，避免「发货」抢走「还没发货」
    inside = [(o, label) for o, label in pairs if label in low]
    if inside:
        return max(inside, key=lambda p: len(p[1]))[0]

    # 4) 省略式（输入只是选项的一部分）：只有唯一命中才采纳，多个候选=歧义
    partial = [o for o, label in pairs if low in label]
    if len(partial) == 1:
        return partial[0]
    return None


def match_flow(flows: list[QaFlow], text: str) -> QaFlow | None:
    """按优先级找触发词命中的流程；同一句命中多个时优先级高者胜。"""
    low = (text or "").lower()
    if not low:
        return None
    best: QaFlow | None = None
    for f in sorted(flows, key=lambda x: (-(x.priority or 0), x.id)):
        for kw in f.trigger_keywords or []:
            if str(kw).strip() and str(kw).strip().lower() in low:
                best = f
                break
        if best:
            break
    return best


def new_state(flow: QaFlow, ask_node: dict | None, now: datetime | None = None) -> dict | None:
    """生成会话游标；流程已走完（没有 ask）则返回 None。"""
    if not ask_node:
        return None
    now = now or now_app()
    return {"flow_id": flow.id, "node_id": ask_node.get("id"),
            "expires": (now + timedelta(minutes=FLOW_TTL_MINUTES)).isoformat(timespec="seconds")}


def state_valid(state: dict | None, now: datetime | None = None) -> bool:
    if not state or not state.get("flow_id") or not state.get("node_id"):
        return False
    now = now or now_app()
    try:
        return datetime.fromisoformat(state["expires"]) > now
    except (KeyError, TypeError, ValueError):
        return False
