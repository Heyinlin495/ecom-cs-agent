"""测试夹具：独立临时 SQLite + 独立临时 Chroma + Mock LLM，互不干扰。"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 每次测试会话用独立目录：固定路径会和正在运行的后端、或上一次未退出的进程抢同一个
# sqlite 文件，偶发 chroma 锁库错误；同时避免历史知识累积污染检索结果。
_RUN = f"pytest-{os.getpid()}"
DB_PATH = ROOT / "data" / f"test-{_RUN}.db"
CHROMA_PATH = ROOT / "data" / f"chroma-{_RUN}"
UPLOADS_PATH = ROOT / "data" / "uploads"

os.environ["LLM_MODE"] = "mock"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH}"
os.environ["CHROMA_DIR"] = str(CHROMA_PATH)
os.environ["MOCK_RAG_THRESHOLD"] = "0.15"
# 测试里会反复登录/对话，默认限流会误伤（限流本身由 test_hardening 直接构造 RateLimiter 验证）
os.environ["LOGIN_RATE_PER_MIN"] = "100000"
os.environ["CHAT_RATE_PER_MIN"] = "100000"
# 归档后台任务默认关掉：它按天跑，测试里只想验证它自己的逻辑（test_archive.py 直接调 run()）
os.environ["ARCHIVE_ENABLED"] = "false"
# 跟单同理：由 test_followup.py 直接调 run()，不开后台循环
os.environ["FOLLOWUP_ENABLED"] = "false"
# 巡检同理：test_metrics.py 直接调 check()，不让它后台跑（否则会和用例抢同一个 sqlite 文件）
os.environ["ALERTS_ENABLED"] = "false"
# 巡检同理：test_metrics.py 直接调 check()，不让它后台跑（否则会和用例抢同一个 sqlite 文件）
os.environ["ALERTS_ENABLED"] = "false"

def _remove(path: Path) -> None:
    """删除测试临时文件；Windows 下文件句柄/安全删除策略可能拒绝，直接忽略。"""
    try:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass


# 清掉之前异常退出留下的测试临时目录
for _stale in list((ROOT / "data").glob("test-pytest-*.db")) + list((ROOT / "data").glob("chroma-pytest-*")):
    _remove(_stale)


def _snapshot_uploads() -> set[str]:
    try:
        return {p.name for p in UPLOADS_PATH.iterdir() if p.is_file()}
    except OSError:
        return set()


# 测试开始前 uploads 里已有一律不动：这个目录同时存着演示库的商品图、真人上传的知识文档
# （`{14 位时间戳}_{原名}` —— 和测试产生的存档**同一个命名规则**，按名字猜必然误删）。
# 所以只清「本次测试新增的」+ 一定是残留的 `_tmp_*`（PDF/docx 解析用的临时文件，
# 进程被强杀时 finally 没跑到）。
_UPLOADS_BEFORE = _snapshot_uploads()


def _clean_uploads() -> None:
    if not UPLOADS_PATH.exists():
        return
    try:
        now = {p.name for p in UPLOADS_PATH.iterdir() if p.is_file()}
    except OSError:
        return
    for name in now - _UPLOADS_BEFORE:
        _remove(UPLOADS_PATH / name)
    for p in UPLOADS_PATH.glob("_tmp_*"):
        _remove(p)


def _cleanup() -> None:
    for p in (DB_PATH, CHROMA_PATH, Path(f"{DB_PATH}-journal"), Path(f"{DB_PATH}-wal")):
        _remove(p)
    _clean_uploads()


atexit.register(_cleanup)


@pytest.fixture(scope="session", autouse=True)
def seed_knowledge():
    """测试开始前预置 FAQ / 产品知识（幂等），保证 RAG 场景可复现。"""
    from app.db.base import SessionLocal
    from app.db.init_db import init_db
    from app.knowledge.service import ingest_file

    init_db()
    seed_dir = ROOT / "scripts" / "seed_knowledge"
    with SessionLocal() as db:
        for name, col in (("faq.txt", "faq"), ("promotion.txt", "faq"), ("products.txt", "product")):
            ingest_file(db, seed_dir / name, col, source="seed")


@pytest.fixture(scope="session")
def app():
    from fastapi.testclient import TestClient

    from app.main import app as fastapi_app

    with TestClient(fastapi_app) as c:
        yield fastapi_app


@pytest.fixture(scope="session")
def client(app):
    from fastapi.testclient import TestClient

    return TestClient(app)


@pytest.fixture(autouse=True)
def _isolate_cookies(client):
    """登录现在会下发 httpOnly Cookie，而 TestClient 的 Cookie 罐是会话级的：
    不清空的话，前面某个测试的登录态会"泄漏"给后面断言匿名的用例。"""
    client.cookies.clear()
    yield
    client.cookies.clear()


@pytest.fixture(scope="session")
def user_token(client):
    return client.post("/auth/login", json={"username": "alice", "password": "123456"}).json()["token"]


@pytest.fixture(scope="session")
def agent_token(client):
    return client.post("/auth/login", json={"username": "agent01", "password": "agent123"}).json()["token"]


@pytest.fixture(scope="session")
def h(user_token):
    return {"Authorization": f"Bearer {user_token}"}


@pytest.fixture(scope="session")
def ha(agent_token):
    return {"Authorization": f"Bearer {agent_token}"}


# 匿名会话的访问凭证：建会话时后端只回一次，测试里得自己记住，后续请求带上。
# 键是 session_id，值是 X-Claim。登录会话不需要（按 user_id 鉴权）。
CLAIMS: dict[str, str] = {}


def chat(client, content, headers=None, **kw):
    """非流式发送消息，返回 JSON。

    自动维护匿名会话的 claim：新建会话时把后端下发的 token 记下来，
    下次带同一个 session_id 时自动补 `X-Claim` 头 —— 生产前端做的是同一件事。
    """
    hdrs = dict(headers or {})
    sid = kw.get("session_id")
    if sid and sid in CLAIMS and "X-Claim" not in hdrs:
        hdrs["X-Claim"] = CLAIMS[sid]
    r = client.post("/chat", json={"content": content, "stream": False, **kw}, headers=hdrs)
    data = r.json()
    token = data.get("claim_token") if isinstance(data, dict) else None
    if token and data.get("session_id"):
        CLAIMS[data["session_id"]] = token
    return data


def session_headers(session_id: str) -> dict:
    """给直接请求 /session/{id} 的用例用：取这个会话的 claim 头。"""
    token = CLAIMS.get(session_id)
    return {"X-Claim": token} if token else {}
