"""并发写入的回归：一次性请求正确不代表并发下正确。

这里守的是四件在真机上才会暴露的事：
1. SQLite 多线程写不抛 `database is locked`（WAL + busy_timeout 是否真的生效）
2. 落库数量不多不少（提交失败被吞掉、事务边界写错都会让数据静默变少）
3. 工单号唯一索引在并发下不撞车（`ticket_no` 是业务单号，撞了用户查不到单）
4. 按 session_id 过滤不串号（并发跑起来后，一个会话读到别人的消息是最难查的 bug）

规模刻意压得小：目的是守住行为，不是压性能。真要压吞吐用 `scripts/load_test.py`。
"""
from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from sqlalchemy import func, select

from app.core.config import settings
from app.db import models
from app.db.base import SessionLocal


def _run_parallel(fn, workers: int, rounds: int) -> tuple[list[str], list]:
    """所有线程尽量同时开跑（Barrier），收集异常与结果。"""
    barrier = Barrier(workers)

    def wrapper(idx: int):
        barrier.wait()
        out, errors = [], []
        for r in range(rounds):
            try:
                out.append(fn(idx, r))
            except Exception as e:  # noqa: BLE001
                errors.append(f"{type(e).__name__}: {e}")
        return out, errors

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(wrapper, range(workers)))

    outs = [x for r in results for x in r[0]]
    errors = [x for r in results for x in r[1]]
    return errors, outs


def test_concurrent_writes_no_lock_and_full_count():
    """并发写会话 + 消息 + 工单：不报错，且一条不少。"""
    tag = uuid.uuid4().hex[:8]
    workers, rounds = 12, 3

    def job(idx: int, r: int) -> str:
        sid = f"cc{tag}{idx:03d}{r:02d}"
        with SessionLocal() as db:
            db.add(models.Session(id=sid, channel="web", status="open"))
            db.flush()                       # 会话要先落库，消息的外键才有得挂
            for k in range(3):
                db.add(models.Message(session_id=sid,
                                      role="user" if k % 2 == 0 else "assistant",
                                      content=f"并发 {idx}-{r}-{k}"))
            db.add(models.Ticket(ticket_no=f"CT{tag}{idx:03d}{r:02d}", session_id=sid,
                                 subject="并发用例", status="pending"))
            db.commit()
        return sid

    errors, sids = _run_parallel(job, workers, rounds)
    assert not errors, f"并发写失败：{errors[:3]}"

    want = workers * rounds
    with SessionLocal() as db:
        n_sess = db.scalar(select(func.count()).select_from(models.Session)
                           .where(models.Session.id.like(f"cc{tag}%")))
        n_msg = db.scalar(select(func.count()).select_from(models.Message)
                          .where(models.Message.session_id.like(f"cc{tag}%")))
        n_tk = db.scalar(select(func.count()).select_from(models.Ticket)
                         .where(models.Ticket.ticket_no.like(f"CT{tag}%")))
        n_tk_uniq = db.scalar(select(func.count(func.distinct(models.Ticket.ticket_no)))
                              .where(models.Ticket.ticket_no.like(f"CT{tag}%")))
    assert n_sess == want, f"会话 {n_sess} != {want}"
    assert n_msg == want * 3, f"消息 {n_msg} != {want * 3}"
    assert n_tk == want, f"工单 {n_tk} != {want}"
    # ticket_no 撞车会让后写入的整笔回滚，数量对得上但唯一数偏低时最容易漏
    assert n_tk_uniq == want, f"工单号重复：{n_tk_uniq} 个唯一号 / {n_tk} 张单"


def test_concurrent_writes_do_not_cross_sessions():
    """并发下按 session_id 过滤必须分得清：读到别人的消息是最难查的那类 bug。"""
    tag = uuid.uuid4().hex[:8]
    workers = 8

    def job(idx: int, r: int) -> str:
        sid = f"cx{tag}{idx:02d}"
        with SessionLocal() as db:
            # 同一线程的两轮共用这个会话：只有第一轮建它，第二轮重复插主键会撞 UNIQUE
            if r == 0:
                db.add(models.Session(id=sid, channel="web", status="open"))
                db.flush()
            db.add(models.Message(session_id=sid, role="user", content=f"只有我能看到 {idx}"))
            db.commit()
        return sid

    errors, sids = _run_parallel(job, workers, 2)   # 每个线程写同一 sid 两次
    assert not errors, errors[:3]

    with SessionLocal() as db:
        for i in range(workers):
            rows = db.scalars(select(models.Message)
                              .where(models.Message.session_id == f"cx{tag}{i:02d}")
                              .order_by(models.Message.id)).all()
            assert len(rows) == 2, f"会话 {i} 应有 2 条，实际 {len(rows)}"
            # 内容必须全部来自本会话：串号时这里会出现别人的 idx
            assert all(f"只有我能看到 {i}" in m.content for m in rows), \
                f"会话 {i} 读到了其他会话的消息：{[m.content for m in rows]}"


def test_concurrent_message_order_stable():
    """同一会话并发追加消息后，按 id 排序读回来必须是稳定的顺序（回放不跳字）。"""
    tag = uuid.uuid4().hex[:8]
    sid = f"co{tag}"
    with SessionLocal() as db:
        db.add(models.Session(id=sid, channel="web", status="open"))
        db.commit()

    def job(idx: int, r: int) -> int:
        with SessionLocal() as db:
            m = models.Message(session_id=sid, role="user", content=f"{idx}-{r}")
            db.add(m)
            db.commit()
            return m.id

    errors, ids = _run_parallel(job, 6, 2)
    assert not errors, errors[:3]

    with SessionLocal() as db:
        got = db.scalars(select(models.Message.id)
                         .where(models.Message.session_id == sid)
                         .order_by(models.Message.id)).all()
    assert len(got) == 12
    assert got == sorted(got), "按 id 排序结果不是递增的"
    # 写进去的 id 集合必须与读回来的一致：说明没有丢写，也没有写到别的会话
    assert set(got) == set(ids)


def test_pool_capacity_covers_workers():
    """连接池上限必须 >= CHAT_WORKERS × 2。

    每个对话工作线程至少占一个连接，而读接口（/session 轮询、工作台刷新）
    还要再拿连接；池子小于两倍时，压测里会先看到 PoolTimeout 而不是慢。
    """
    total = settings.db_pool_size + settings.db_max_overflow
    assert total >= settings.chat_workers * 2, (
        f"连接池 {total}（pool_size={settings.db_pool_size} + max_overflow="
        f"{settings.db_max_overflow}）小于 CHAT_WORKERS×2={settings.chat_workers * 2}")
