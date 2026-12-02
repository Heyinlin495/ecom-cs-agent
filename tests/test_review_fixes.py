"""2026-12-02 代码审查修复项的回归用例。

覆盖四类问题，每条对应一个真实攻击/性能场景，不是形式断言：
1. 匿名会话可以只凭 sid 建单 —— 越权把别人的会话锁进人工接管态；
2. 用户名不存在时跳过 PBKDF2 —— 响应耗时泄露用户名是否存在；
3. 对话线程池排满后请求无声挂起 —— 加并发闸后应快速 503；
4. 历史会话列表过滤列没索引 —— 每次打开都全表扫。
"""
from __future__ import annotations

import asyncio
import sqlite3

import pytest

from tests.conftest import CLAIMS, DB_PATH, chat


# ---------------------------------------------------------------- 越权
def test_create_ticket_rejects_anonymous_session_without_claim(client):
    """只拿到 sid（截图 / 日志 / 转发链接）不能给别人的匿名会话建单。

    建单会把会话翻成 status=human 并挂上 active_ticket_id：等于任何人凭一个泄露的
    sid 就能把受害者的会话锁进人工接管态，还能无限灌工单。
    """
    d = chat(client, "你好")
    sid = d["session_id"]
    assert sid and sid in CLAIMS

    r = client.post("/ticket", json={"session_id": sid, "subject": "冒名建单"})
    assert r.status_code in (401, 403), r.text
    assert r.json().get("code") in ("SESSION_CLAIM_REQUIRED", "FORBIDDEN")

    # 带上建会话时下发的钥匙才放行
    ok = client.post("/ticket", json={"session_id": sid, "subject": "本人建单"},
                     headers={"X-Claim": CLAIMS[sid]})
    assert ok.status_code == 200, ok.text
    assert ok.json()["session_id"] == sid

    # 收拾现场：取消这张单，别把活跃工单留给后面的用例
    tid = ok.json()["id"]
    client.post(f"/ticket/{tid}/cancel", json={},
                headers={"X-Session-Id": sid, "X-Claim": CLAIMS[sid]})


def test_create_ticket_rejects_other_users_session(client, h):
    """登录用户不能给别人的登录会话建单（原来这个分支是判的，别被新代码改漏）。"""
    d = chat(client, "查一下订单", h)
    r = client.post("/ticket", json={"session_id": d["session_id"], "subject": "x"})
    assert r.status_code in (401, 403)


# ---------------------------------------------------------------- 时序
def test_login_hashes_even_for_unknown_user(client, monkeypatch):
    """不存在的用户名也必须跑一次等代价的 PBKDF2。

    否则「查无此人」1ms 返回、真实用户 200ms 返回，错误文案统一也挡不住枚举 ——
    耗时本身就是答案。
    """
    from app.core import auth as auth_mod

    seen: list[str] = []
    orig = auth_mod.verify_password

    def _spy(pwd: str, stored: str) -> bool:
        seen.append(stored)
        return orig(pwd, stored)

    monkeypatch.setattr(auth_mod, "verify_password", _spy)
    r = client.post("/auth/login", json={"username": "definitely-no-such-user", "password": "x"})
    assert r.status_code == 401
    assert seen == [auth_mod._DUMMY_HASH], "未知用户名没有走等代价哈希，存在时序枚举"


# ---------------------------------------------------------------- 并发
def test_chat_slot_raises_busy_when_pool_is_full(monkeypatch):
    """线程池排满时，排队超过阈值应抛 503 而不是永远挂着。"""
    from app.core import blocking
    from app.core.exceptions import BizError

    async def _run() -> None:
        sem = blocking.chat_semaphore()
        held = 0
        try:
            for _ in range(blocking.settings.chat_workers):
                await sem.acquire()
                held += 1
            assert blocking.chat_slots_full() is True
            with pytest.raises(BizError) as ei:
                await blocking.acquire_chat_slot(timeout=0.01)
            assert ei.value.status_code == 503
            assert ei.value.code == "CHAT_BUSY"
        finally:
            for _ in range(held):
                sem.release()
        # 释放后应立刻能拿到槽位
        await blocking.acquire_chat_slot(timeout=0.5)
        blocking.release_chat_slot()

    asyncio.run(_run())


# ---------------------------------------------------------------- 索引
def test_session_user_index_exists():
    """历史会话列表 / 清空 / 跟单取会话都按 (user_id, deleted_at) 过滤。"""
    con = sqlite3.connect(DB_PATH)
    try:
        names = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='session'")}
    finally:
        con.close()
    assert "ix_session_user_deleted" in names


# ---------------------------------------------------------------- 上传配额
def test_upload_daily_quota_blocks_after_limit(client, monkeypatch):
    """换 IP 刷图床：IP 限流挡不住，靠进程内日配额兜底。"""
    from app.api import upload as up
    from app.core.config import settings

    monkeypatch.setattr(settings, "upload_daily_limit", 1)
    up._quota.reset()
    try:
        # 这张图会被 Pillow 判为损坏（400），但配额在文件校验之前就扣掉了 ——
        # 与 /asr 同一口径：无效请求也计数，避免用垃圾文件把校验逻辑刷穿。
        bad = ("a.png", b"\x89PNG\r\n\x1a\n" + b"0" * 64, "image/png")
        first = client.post("/upload/image", files={"file": bad})
        assert first.status_code == 400

        second = client.post("/upload/image", files={"file": bad})
        assert second.status_code == 503
        assert second.json()["code"] == "UPLOAD_QUOTA_EXCEEDED"
    finally:
        up._quota.reset()
