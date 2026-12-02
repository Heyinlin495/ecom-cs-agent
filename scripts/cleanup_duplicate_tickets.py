"""
清理历史重复工单。

背景：旧版本在「同一会话多次转人工」时会重复建单（已修复：TicketService 会复用活跃工单）。
本脚本把同一会话里除最新一张之外的未关闭工单批量关闭，只改状态、不删除数据。

用法：
    python -m scripts.cleanup_duplicate_tickets          # 预览
    python -m scripts.cleanup_duplicate_tickets --apply  # 执行
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.base import SessionLocal                      # noqa: E402
from app.db.models import Ticket, TicketFlowLog           # noqa: E402
from app.ticket.machine import PENDING, HANDLING, CONFIRMING, CLOSED  # noqa: E402

ACTIVE = (PENDING, HANDLING, CONFIRMING)


def main(apply: bool) -> None:
    with SessionLocal() as db:
        rows = db.query(Ticket).filter(Ticket.status.in_(ACTIVE)).order_by(Ticket.id.desc()).all()
        seen: set[str] = set()
        dupes: list[Ticket] = []
        for t in rows:                       # 已按 id 倒序，第一条即该会话最新工单
            if t.session_id in seen:
                dupes.append(t)
            else:
                seen.add(t.session_id)

        for t in dupes:
            print(f"[{'关闭' if apply else '待关闭'}] #{t.id} {t.ticket_no} · {t.status} · {t.subject}")
            if apply:
                db.add(TicketFlowLog(ticket_id=t.id, action="close", from_status=t.status, to_status=CLOSED,
                                     operator_id="system", operator_type="system",
                                     content="重复工单自动合并（同一会话已有更新工单）"))
                t.status = CLOSED

        if apply and dupes:
            db.commit()
        print(f"\n共 {len(dupes)} 张重复工单{'已关闭' if apply else '（预览，未改动）'}")


if __name__ == "__main__":
    main("--apply" in sys.argv)
