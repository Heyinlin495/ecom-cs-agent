"""归档任务：热表瘦身不能把仍在用的对话删掉。

真实踩坑点有三个，这里逐一钉住：
1. 只看消息年龄 -> 会删掉"客服还没处理完"的会话，工单回放变成空白；
2. 先删后写 -> 落盘失败就永久丢数据；
3. dry-run 必须真的一个字节都不动。
"""
from __future__ import annotations

import gzip
import json
from datetime import datetime, timedelta

from app.db.base import SessionLocal
from app.db.models import IntentLog, Message, Session as ChatSession, Ticket, ToolCallLog


def _mk_session(sid: str, days_old: int, ticket_status: str | None = None) -> None:
    now = datetime.now()
    old = now - timedelta(days=days_old)
    with SessionLocal() as db:
        db.add(ChatSession(id=sid, channel="web", channel_user_id="u-" + sid, status="open",
                           created_at=old, updated_at=old))
        db.add(Message(session_id=sid, role="user", content=f"老对话 {sid}",
                       created_at=old))
        db.add(IntentLog(session_id=sid, text="老意图", intent="其他", confidence=0.9,
                         created_at=old))
        db.add(ToolCallLog(session_id=sid, tool_name="list_orders", created_at=old))
        if ticket_status:
            db.add(Ticket(ticket_no="TK" + sid[:12].upper(), session_id=sid,
                          status=ticket_status, created_at=old, updated_at=old))
        db.commit()


def _msg_count(sid: str) -> int:
    with SessionLocal() as db:
        return db.query(Message).filter(Message.session_id == sid).count()


def test_archive_moves_old_session_out_of_hot_tables(tmp_path):
    from app.jobs.archive import run

    sid = "arch-old-0001"
    _mk_session(sid, days_old=200)
    assert _msg_count(sid) == 1

    summary = run(days=90, out_dir=tmp_path)
    assert summary["tables"]["message"]["rows"] >= 1
    assert _msg_count(sid) == 0, "过期会话的消息应从热表删除"

    # 落盘内容可读，且确实包含这条消息
    f = summary["tables"]["message"]["file"]
    assert f and (tmp_path / "x").parent.exists()
    with gzip.open(f, "rt", encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    assert any(r["content"] == f"老对话 {sid}" for r in rows)
    assert summary["tables"]["intent_log"]["rows"] >= 1
    assert summary["tables"]["tool_call_log"]["rows"] >= 1

    with SessionLocal() as db:
        assert db.query(IntentLog).filter(IntentLog.session_id == sid).count() == 0
        assert db.query(ToolCallLog).filter(ToolCallLog.session_id == sid).count() == 0
        # 会话本身留着：工单/反馈还引用它的 id
        assert db.get(ChatSession, sid) is not None


def test_open_ticket_session_is_never_archived(tmp_path):
    from app.jobs.archive import run

    sid = "arch-open-0001"
    _mk_session(sid, days_old=400, ticket_status="handling")
    run(days=90, out_dir=tmp_path)
    assert _msg_count(sid) == 1, "工单没关就还有回放需求，消息不能删"

    # 关掉工单后就可以归档了
    with SessionLocal() as db:
        db.query(Ticket).filter(Ticket.session_id == sid).update({"status": "closed"})
        db.commit()
    run(days=90, out_dir=tmp_path)
    assert _msg_count(sid) == 0


def test_recent_messages_are_kept(tmp_path):
    from app.jobs.archive import run

    sid = "arch-new-0001"
    _mk_session(sid, days_old=1)
    run(days=90, out_dir=tmp_path)
    assert _msg_count(sid) == 1


def test_dry_run_changes_nothing(tmp_path):
    from app.jobs.archive import run

    sid = "arch-dry-0001"
    _mk_session(sid, days_old=300)

    summary = run(days=90, dry_run=True, out_dir=tmp_path)
    assert summary["dry_run"] is True
    assert summary["tables"]["message"]["rows"] >= 1
    assert summary["tables"]["message"]["file"] is None
    assert not list(tmp_path.glob("*.gz")), "dry-run 不应写文件"
    assert _msg_count(sid) == 1, "dry-run 不应删数据"
