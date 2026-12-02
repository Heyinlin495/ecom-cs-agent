"""
工单状态机：待分配(pending) → 处理中(handling) → 待用户确认(confirming) → 已关闭(closed)
支持转派（handling 内）、重开（closed -> handling / pending）、取消（进行中 -> cancelled）。

「取消」和「关闭」是两条不同的终态：
- 关闭 = 服务流程走完了（用户确认解决 / 客服处理完毕）；
- 取消 = 单子没走完就不做了（客户等不及自己解决了、误操作转人工）。
分开记才能看出「转人工里有多少是白转的」——混进 closed 会让这个比例永远看不出来。
"""
from __future__ import annotations

from app.core.exceptions import BizError

PENDING, HANDLING, CONFIRMING, CLOSED, CANCELLED = "pending", "handling", "confirming", "closed", "cancelled"
# 未到终态的三个状态：判断「还有没有进行中的工单」都用这一份，别在调用方各写一遍元组
ACTIVE_STATUSES = (PENDING, HANDLING, CONFIRMING)
DONE_STATUSES = (CLOSED, CANCELLED)
STATUS_LABEL = {PENDING: "待分配", HANDLING: "处理中", CONFIRMING: "待用户确认",
                CLOSED: "已关闭", CANCELLED: "已取消"}
ACTION_LABEL = {"create": "创建工单", "merge": "合并诉求", "assign": "分配", "transfer": "转派",
                "reply": "客服回复", "submit": "提交处理结果", "confirm": "用户确认解决",
                "reject": "用户反馈未解决", "close": "关闭", "reopen": "重开", "cancel": "取消工单"}

# action -> (允许的来源状态, 目标状态)
TRANSITIONS: dict[str, tuple[tuple[str, ...], str]] = {
    "assign":   ((PENDING,), HANDLING),
    "transfer": ((HANDLING, PENDING), HANDLING),
    "reply":    ((HANDLING,), HANDLING),            # 不改状态，只记录
    "submit":   ((HANDLING,), CONFIRMING),          # 客服提交处理结果，等待用户确认
    "confirm":  ((CONFIRMING,), CLOSED),            # 用户确认已解决
    "reject":   ((CONFIRMING,), HANDLING),          # 用户反馈未解决
    # 取消：三种进行中的状态都允许 —— 等太久、自己搞定了、点错转人工，都是常见场景
    "cancel":   ((PENDING, HANDLING, CONFIRMING), CANCELLED),
    "close":    ((PENDING, HANDLING, CONFIRMING), CLOSED),
    "reopen":   ((CLOSED,), HANDLING),
}


def can_transition(current: str, action: str) -> bool:
    t = TRANSITIONS.get(action)
    return bool(t) and current in t[0]


def next_status(current: str, action: str) -> str:
    t = TRANSITIONS.get(action)
    if not t:
        raise BizError("INVALID_ACTION", f"未知动作: {action}")
    if current not in t[0]:
        raise BizError("INVALID_TRANSITION",
                       f"工单当前状态为「{STATUS_LABEL.get(current, current)}」，不允许执行「{action}」")
    return t[1]
