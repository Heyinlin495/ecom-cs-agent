"""并发压测：会话与工单的写入路径。

为什么单独写这个
----------------
`pytest` 只能证明「一次一个请求时是对的」。真实的坏法都在并发里：
SQLite 写锁把请求卡满 5 秒、连接池被 SSE 长连接吃光、工单号唯一索引撞车、
两个线程往同一个 `session_id` 写导致回放顺序错乱。这些只能靠并发跑出来。

两种目标
--------
    --target db     默认。多线程直接写库（会话 + 4 条消息 + 1 个工单），
                    用隔离库 `data/loadtest/`，不碰演示数据。
    --target http   打真实 /chat（非流式）。会写进当前库，跑前请确认是测试环境。

用法
----
    python scripts/load_test.py                                  # 16 线程 × 5 轮，写库
    python scripts/load_test.py --concurrency 32 --rounds 20     # 加大压力
    python scripts/load_test.py --target http --concurrency 8 --rounds 3
    python scripts/load_test.py --keep                            # 保留压测库，方便进去看

判读
----
- **锁冲突 > 0**：`PRAGMA busy_timeout` 不够大，或某个写事务持锁太久（比如在事务里调模型）。
- **pool 超时 > 0**：连接池上限小于 `CHAT_WORKERS × 2`，或有人把 Session 跨请求持有了。
- **p99 远大于 p50**：通常是写锁排队，不是 CPU。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))          # 让 `app.*` 可导入（脚本从任意目录跑都行）
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

QUESTIONS = [
    "包邮吗",
    "退货运费谁承担",
    "物流到哪了",
    "你们支持哪些付款方式",
    "深圳直发到美国要多少运费",
]


# --------------------------------------------------------------------------- 公共
def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    return s[min(len(s) - 1, int(len(s) * p))]


def _stats(lat: list[float]) -> dict:
    if not lat:
        return {"n": 0}
    return {
        "n": len(lat),
        "mean_ms": statistics.fmean(lat) * 1000,
        "p50_ms": _pct(lat, 0.50) * 1000,
        "p90_ms": _pct(lat, 0.90) * 1000,
        "p99_ms": _pct(lat, 0.99) * 1000,
        "max_ms": max(lat) * 1000,
    }


def _classify(msg: str) -> str:
    low = msg.lower()
    if "database is locked" in low or "database table is locked" in low:
        return "locked"
    if "queuepool" in low or "pooltimeout" in low or "connection pool" in low:
        return "pool"
    return "other"


def _report(title: str, lat: list[float], errors: list[str], wall: float, extra: str = "") -> int:
    st = _stats(lat)
    kinds: dict[str, int] = {}
    for e in errors:
        k = _classify(e)
        kinds[k] = kinds.get(k, 0) + 1

    print(f"\n== {title} ==")
    print(f"总请求 {len(lat)} · 失败 {len(errors)} · 耗时 {wall:.1f}s"
          f" · 吞吐 {len(lat) / wall:.1f} 次/秒")
    if st.get("n"):
        print(f"延迟  p50 {st['p50_ms']:.0f}ms  p90 {st['p90_ms']:.0f}ms"
              f"  p99 {st['p99_ms']:.0f}ms  max {st['max_ms']:.0f}ms")
    if kinds:
        print("失败分类：" + " · ".join(f"{k}={v}" for k, v in sorted(kinds.items())))
        for e in errors[:3]:
            print(f"  例：{e[:160]}")
    if extra:
        print(extra)

    # 有失败就返回 1：压测脚本的价值在于"红了就有人看"，全绿却不报错等于没测
    return 0 if not errors else 1


# --------------------------------------------------------------------------- 写库
def run_db(args) -> int:
    db_path = ROOT / "data" / "loadtest" / "loadtest.db"
    if args.isolated:
        d = db_path.parent
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)
        # 必须在 import app.* 之前设：配置模块是导入即读的
        os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
    os.environ.setdefault("LLM_MODE", "mock")

    from app.db import models
    from app.db.base import SessionLocal, engine

    models.Base.metadata.create_all(engine)

    barrier = Barrier(args.concurrency)
    run_tag = uuid.uuid4().hex[:6]          # 多轮压测共用一个库时也能区分本批数据

    def worker(idx: int) -> tuple[list[float], list[str], list[str]]:
        lat: list[float] = []
        errors: list[str] = []
        tickets: list[str] = []
        barrier.wait()                       # 尽量让所有线程同时开打，而不是排队开打
        for r in range(args.rounds):
            t0 = time.perf_counter()
            sid = f"lt{run_tag}{idx:03d}{r:03d}"
            try:
                with SessionLocal() as db:
                    db.add(models.Session(id=sid, channel="web", status="open"))
                    db.flush()               # 先落会话，消息才有外键可挂
                    for k in range(4):
                        db.add(models.Message(
                            session_id=sid,
                            role="user" if k % 2 == 0 else "assistant",
                            content=f"压测消息 {idx}-{r}-{k}",
                            intent="其他" if k % 2 else "",
                        ))
                    no = f"LT{run_tag}{idx:03d}{r:03d}"
                    db.add(models.Ticket(ticket_no=no, session_id=sid, subject="压测工单",
                                         intent="其他", status="pending"))
                    db.commit()
                tickets.append(no)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{type(e).__name__}: {e}")
            lat.append(time.perf_counter() - t0)
        return lat, errors, tickets

    print(f"目标：写库 {db_path if args.isolated else '(当前 DATABASE_URL)'}")
    print(f"并发 {args.concurrency} × 每线程 {args.rounds} 轮 = "
          f"{args.concurrency * args.rounds} 个会话 / {args.concurrency * args.rounds * 4} 条消息 / "
          f"{args.concurrency * args.rounds} 个工单")

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        results = list(pool.map(worker, range(args.concurrency)))
    wall = time.perf_counter() - t0

    lat = [x for r in results for x in r[0]]
    errors = [x for r in results for x in r[1]]

    # 查库核对：压测最怕"没报错但数据少了"，靠计数兜底
    from sqlalchemy import func, select
    with SessionLocal() as db:
        n_sess = db.scalar(select(func.count()).select_from(models.Session)
                           .where(models.Session.id.like(f"lt{run_tag}%"))) or 0
        n_msg = db.scalar(select(func.count()).select_from(models.Message)
                          .where(models.Message.session_id.like(f"lt{run_tag}%"))) or 0
        n_tk = db.scalar(select(func.count()).select_from(models.Ticket)
                         .where(models.Ticket.ticket_no.like(f"LT{run_tag}%"))) or 0
        n_tk_distinct = db.scalar(select(func.count(func.distinct(models.Ticket.ticket_no)))
                                  .where(models.Ticket.ticket_no.like(f"LT{run_tag}%"))) or 0

    want_sess = args.concurrency * args.rounds
    extra = (f"落库核对：会话 {n_sess}/{want_sess} · 消息 {n_msg}/{want_sess * 4} · "
             f"工单 {n_tk}/{want_sess}（唯一号 {n_tk_distinct}）")
    code = _report("写库压测", lat, errors, wall, extra)
    if n_sess != want_sess or n_msg != want_sess * 4 or n_tk != n_tk_distinct:
        print("!! 落库数量或工单号唯一性不符，详见上面的核对行")
        code = 1

    if args.isolated and not args.keep:
        engine.dispose()                     # Windows 下不 dispose 删不掉 -wal 文件
        shutil.rmtree(db_path.parent, ignore_errors=True)
        print("（压测库已清理，用 --keep 保留）")
    return code


# --------------------------------------------------------------------------- HTTP
def _metric_sum(base: str, name: str) -> int | None:
    """读一个 counter 的总和，用来核对指标有没有漏记。"""
    import httpx
    try:
        with httpx.Client(timeout=5) as c:
            text = c.get(f"{base}/metrics").text
    except Exception:  # noqa: BLE001
        return None
    total = 0
    for line in text.splitlines():
        if line.startswith("#") or not line.startswith(name) or line.startswith(name + "_"):
            continue
        try:
            total += int(float(line.rsplit(" ", 1)[1]))
        except (IndexError, ValueError):
            pass
    return total


def run_http(args) -> int:
    import httpx

    base = args.url.rstrip("/")
    # 在登录之前取基线：登录本身也是一次请求，放在前面才能把「指标有没有漏记登录」一起核到
    before = _metric_sum(base, "http_requests_total")
    with httpx.Client(base_url=base, timeout=30) as c:
        try:
            r = c.post("/auth/login", json={"username": "alice", "password": "123456"})
            r.raise_for_status()
            token = r.json()["token"]
        except Exception as e:  # noqa: BLE001
            print(f"登录失败，后端没起来或账号不对：{e}")
            return 2

    headers = {"Authorization": f"Bearer {token}"}
    barrier = Barrier(args.concurrency)

    def worker(idx: int) -> tuple[list[float], list[str], dict[int, int]]:
        lat: list[float] = []
        errors: list[str] = []
        codes: dict[int, int] = {}
        barrier.wait()
        # 每线程一条连接：复用的是连接而不是 Session，能真实反映长连接下的服务端表现
        with httpx.Client(base_url=base, timeout=300, headers=headers) as c:
            for r in range(args.rounds):
                q = QUESTIONS[(idx + r) % len(QUESTIONS)]
                t0 = time.perf_counter()
                try:
                    resp = c.post("/chat", json={"content": q, "stream": False})
                    codes[resp.status_code] = codes.get(resp.status_code, 0) + 1
                    if resp.status_code >= 400:
                        errors.append(f"HTTP {resp.status_code}: {resp.text[:120]}")
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{type(e).__name__}: {e}")
                lat.append(time.perf_counter() - t0)
        return lat, errors, codes

    print(f"目标：{base}/chat（非流式）")
    print(f"并发 {args.concurrency} × 每线程 {args.rounds} 轮 = {args.concurrency * args.rounds} 次对话")
    print("注意：会往当前库写真实的会话与消息")

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        results = list(pool.map(worker, range(args.concurrency)))
    wall = time.perf_counter() - t0

    lat = [x for r in results for x in r[0]]
    errors = [x for r in results for x in r[1]]
    codes: dict[int, int] = {}
    for r in results:
        for k, v in r[2].items():
            codes[k] = codes.get(k, 0) + v

    after = _metric_sum(base, "http_requests_total")
    extra = "状态码：" + " · ".join(f"{k}×{v}" for k, v in sorted(codes.items()))
    if before is not None and after is not None:
        delta = after - before
        expected = sum(codes.values()) + 1        # +1 是登录
        # 允许 ±2：抓取 /metrics 本身不计入，但期间可能有别的请求
        ok = abs(delta - expected) <= 2
        extra += f"\n指标核对：http_requests_total +{delta}，期望 +{expected}"
        extra += "（一致）" if ok else "  ← 不一致，指标中间件可能漏记"
    code = _report("HTTP 压力", lat, errors, wall, extra)
    if results and any(503 in r[2] for r in results):
        print("!! 出现 503：连接池或工作线程被打满，看 DB_POOL_SIZE / CHAT_WORKERS")
    return code


# --------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description="会话 / 工单写入并发压测")
    ap.add_argument("--target", default="db", choices=["db", "http"])
    ap.add_argument("--concurrency", type=int, default=16, help="并发线程数")
    ap.add_argument("--rounds", type=int, default=5, help="每个线程跑几轮")
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--isolated", dest="isolated", action="store_true", default=True,
                    help="写库模式下用 data/loadtest 隔离库（默认开）")
    ap.add_argument("--no-isolated", dest="isolated", action="store_false",
                    help="写库模式下直接写当前 DATABASE_URL（会污染数据）")
    ap.add_argument("--keep", action="store_true", help="保留隔离库")
    ap.add_argument("--json", action="store_true", help="额外输出一行 JSON 摘要（给 CI 用）")
    args = ap.parse_args()

    if args.concurrency < 1 or args.rounds < 1:
        print("--concurrency / --rounds 必须 >= 1")
        return 2

    t0 = time.time()
    code = run_db(args) if args.target == "db" else run_http(args)
    elapsed = time.time() - t0
    if args.json:
        print(json.dumps({"target": args.target, "concurrency": args.concurrency,
                          "rounds": args.rounds, "seconds": round(elapsed, 2),
                          "ok": code == 0}, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
