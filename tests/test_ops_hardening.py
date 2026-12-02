"""第二轮运维加固的回归测试。

对应改动（改动相关逻辑时请一并跑通）：
- 匿名工单接口补 X-Claim（主用例在 test_security / test_ticket_cancel_session_delete）；
- /meta 契约扩展：demo 开关 + max_chars（前端输入框上限与演示预填的依据）；
- /ticket/counts 分组角标 + 工单列表多状态过滤（工作台增量轮询）；
- /auth/agents 客服清单（工作台转派不再写死「小王」）；
- /feedback 拒绝软删除的会话；
- uploads 孤儿图片清理任务。
"""
from __future__ import annotations

import os
import time

from tests.conftest import chat


# ---------------------------------------------------------------- /meta 契约
def test_meta_carries_demo_flag_and_max_chars(client):
    m = client.get("/meta").json()
    assert isinstance(m["demo"], bool)
    assert isinstance(m["max_chars"], int) and m["max_chars"] >= 1
    # 前端拿 max_chars 设输入框 maxlength：必须与请求校验用同一个配置
    from app.core.config import settings

    assert m["max_chars"] == settings.max_message_chars


# ---------------------------------------------------------------- 工单计数 / 多状态
def test_ticket_counts_requires_agent(client, h):
    assert client.get("/ticket/counts").status_code == 401
    assert client.get("/ticket/counts", headers=h).status_code == 403


def test_ticket_counts_matches_reality(client, ha):
    d = chat(client, "我要转人工客服")
    counts = client.get("/ticket/counts", headers=ha).json()
    assert set(counts) == {"pending", "handling", "confirming", "closed", "cancelled"}
    assert counts["pending"] >= 1


def test_ticket_list_multi_status_filter(client, h, ha):
    chat(client, "我要转人工客服", h)
    rows = client.get("/ticket?status=pending,handling", headers=ha).json()
    assert rows and all(t["status"] in ("pending", "handling") for t in rows)
    rows = client.get("/ticket?status=closed,cancelled", headers=ha).json()
    assert all(t["status"] in ("closed", "cancelled") for t in rows)


# ---------------------------------------------------------------- /auth/agents
def test_agents_list_requires_agent(client, h):
    assert client.get("/auth/agents").status_code == 401
    assert client.get("/auth/agents", headers=h).status_code == 403


def test_agents_list_excludes_self(client, ha):
    from app.core.auth import parse_token

    me_id = parse_token(ha["Authorization"][7:]).user_id
    rows = client.get("/auth/agents", headers=ha).json()
    assert rows, "种子数据里还有 agent02，不该是空清单"
    assert all(r["user_id"] != me_id for r in rows), "给自己转派没有意义，别把自己列出来"
    assert any(r["nickname"] for r in rows)


# ---------------------------------------------------------------- /feedback 软删会话
def test_feedback_rejects_deleted_session(client, h):
    d = chat(client, "你好", h)
    sid = d["session_id"]
    assert client.delete(f"/session/{sid}", headers=h).status_code == 200
    r = client.post("/feedback", json={"session_id": sid, "rating": 5}, headers=h)
    assert r.status_code == 400 and r.json()["code"] == "INVALID_SESSION"


# ---------------------------------------------------------------- uploads 清理
def test_uploads_cleanup_only_deletes_old_orphans(tmp_path, monkeypatch):
    from app.jobs import uploads_cleanup

    def _refs():
        return {"a" * 32 + ".jpg"}      # 这张被消息引用着（回放要用）

    monkeypatch.setattr(uploads_cleanup, "_referenced_names", _refs)

    old = time.time() - 40 * 86400      # 40 天前：超过默认 14 天宽限
    keep = time.time() - 40 * 86400
    recent = time.time() - 3600         # 1 小时前：还在宽限期内（可能没发出去）

    files = {
        "a" * 32 + ".jpg": keep,        # 被引用：删不得
        "b" * 32 + ".jpg": old,         # 孤儿 + 超期：该删
        "c" * 32 + ".png": recent,      # 孤儿但新：宽限
        "d" * 32 + ".png": old,         # 孤儿 + 超期：该删
        "notes.txt": old,               # 名字不认识：不碰
    }
    for name, mtime in files.items():
        p = tmp_path / name
        p.write_bytes(b"x")
        os.utime(p, (mtime, mtime))

    s = uploads_cleanup.run(dry_run=True, upload_dir=tmp_path)
    assert s["deleted"] == 2 and set(s["samples"]) == {"b" * 32 + ".jpg", "d" * 32 + ".png"}
    assert set(os.listdir(tmp_path)) == set(files), "dry-run 不许动文件"

    s = uploads_cleanup.run(upload_dir=tmp_path)
    assert s["deleted"] == 2
    assert set(os.listdir(tmp_path)) == {"a" * 32 + ".jpg", "c" * 32 + ".png", "notes.txt"}

    # 再跑一遍：已清干净，幂等
    assert uploads_cleanup.run(upload_dir=tmp_path)["deleted"] == 0


def test_uploads_cleanup_tolerates_missing_dir(tmp_path):
    from app.jobs import uploads_cleanup

    s = uploads_cleanup.run(upload_dir=tmp_path / "nope")
    assert s["deleted"] == 0 and s["dry_run"] is False
