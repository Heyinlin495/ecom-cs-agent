"""检索闸门（is_reliable）评估：只测量，不改判定。

为什么单独一个脚本
------------------
`is_reliable()` 是全局召回闸门：放得太松会把「天气/股票/写代码」这类无关问题当成有答案，
放得太紧会把「深圳直发到美国要多少运费」这种真问题打回澄清。改阈值前必须有一份基线数据，
否则只能靠单个 case 的感觉调参。

本脚本做的事
------------
1. 造一份干净的知识库（默认隔离库 + mock 哈希向量，可复现、不花钱、不依赖网络）；
2. 逐条跑「向量检索 → 绝对阈值过滤 → 合并」，**记录原始分数**（而不是只看 retrieve() 的空/非空）；
3. 把每条分成四类：命中正确 / 正例被闸门误拒 / 知识库缺内容 / 负例误召；
4. 对若干候选规则各算一遍通过率，方便直接对比。

用法
----
    python scripts/eval_retrieval.py                 # 隔离库 + mock 向量（默认，可复现）
    python scripts/eval_retrieval.py --live          # 用当前 .env 的库与向量（真实 embedding 才有意义）
    python scripts/eval_retrieval.py --verbose       # 打印命中的文档标题
    python scripts/eval_retrieval.py --cases xxx.json

退出码恒为 0：这是体检报告，不是断言。要卡住回归请写在 tests/ 里。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DEFAULT_CASES = ROOT / "scripts" / "eval_cases.json"
# 固定的评估目录：每次跑都重建知识库代价是几十次 embedding 调用，复用同一份反而更快；
# `--fresh` 会先清掉它（只清这个目录）。
ISOLATED_DIR = ROOT / "data" / "eval"

# 候选规则名（只用于「检索为空」时枚举列）；具体判定见 `_reliability_rules`。
RULES = ("current", "A_loose", "B_gap", "D_cluster", "E_abs125")


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="检索闸门评估")
    p.add_argument("--live", action="store_true", help="用当前 .env 的库与向量（默认隔离库 + mock）")
    p.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    p.add_argument("--top-k", type=int, default=None, help="每个集合取多少条（默认 RAG_TOP_K）")
    p.add_argument("--verbose", action="store_true", help="打印命中文档标题")
    p.add_argument("--fresh", action="store_true", help="先清空 data/eval 再建库（换 embedding 模型后用）")
    return p.parse_args(argv)


def _bootstrap_isolated(fresh: bool) -> None:
    """隔离库：必须在 import app.* 之前设好环境变量，配置模块是导入即读的。"""
    if fresh and ISOLATED_DIR.exists():
        import shutil

        shutil.rmtree(ISOLATED_DIR, ignore_errors=True)
    ISOLATED_DIR.mkdir(parents=True, exist_ok=True)
    os.environ["LLM_MODE"] = "mock"
    os.environ["DATABASE_URL"] = f"sqlite:///{ISOLATED_DIR / 'eval.db'}"
    os.environ["CHROMA_DIR"] = str(ISOLATED_DIR / "chroma")
    os.environ["ARCHIVE_ENABLED"] = "false"
    os.environ["FOLLOWUP_ENABLED"] = "false"


def _prepare_kb() -> int:
    """建库并把「上架商品 / 生效活动 / 启用 FAQ」同步进知识库，返回文档数。

    走的是运营点「同步」时同一条 `config_sync` 路径 —— 评估的必须是客户真实检索到的那份知识，
    而不是 `scripts/seed_knowledge/*.txt`（那批是早期国内口径的演示文本）。
    """
    from app.db.base import SessionLocal
    from app.db.init_db import init_db
    from app.db.models import FaqItem, ProductProfile, PromoPolicy
    from app.services.config_sync import sync_faq, sync_product, sync_promo

    init_db()
    n = 0
    with SessionLocal() as db:
        for p in db.query(ProductProfile).filter(ProductProfile.status == "online").all():
            sync_product(db, p)
            n += 1
        for pr in db.query(PromoPolicy).filter(PromoPolicy.status == "active").all():
            sync_promo(db, pr)
            n += 1
        for f in db.query(FaqItem).filter(FaqItem.enabled.is_(True)).all():
            sync_faq(db, f)
            n += 1
    return n


def _reliability_rules(hits: list[dict], thr: float) -> dict[str, bool]:
    """候选规则集。新增规则直接往这里加，报告会自动多一列。"""
    if not hits:
        return {name: False for name in RULES}
    top = hits[0]["score"]
    second = max((h["score"] for h in hits[1:3]), default=0.0)
    gap = top - second
    return {
        # 现状：绝对分数够高，或相对优势明显
        "current": top >= thr * 1.4 or (second > 0 and top > second * 1.35),
        # A：倍数整体下调（1.4 -> 1.25 / 1.35 -> 1.2）
        "A_loose": top >= thr * 1.25 or (second > 0 and top > second * 1.2),
        # B：绝对差（对哈希/低分向量更稳），要求 gap >= 0.05 且不低于阈值
        "B_gap": top >= thr * 1.1 and gap >= 0.05,
        # D：认同「同主题多文档」——前两名都明显高于阈值且咬得紧，属于多条相关知识，
        #    原规则把「分数接近」一律当碰撞信号，对 FAQ 簇反而是误伤
        "D_cluster": top >= thr * 1.25
        or (second >= thr * 1.2 and gap <= 0.08),
        # E：只动绝对分支（1.4 -> 1.25），相对分支原样保留 —— 最小改动
        "E_abs125": top >= thr * 1.25 or (second > 0 and top > second * 1.35),
    }


async def _probe(query: str, collections: tuple[str, ...], top_k: int) -> list[dict]:
    """原样复刻 retriever.retrieve 的前半段（含阈值过滤与合并），但**不**做 is_reliable 短路。"""
    from app.knowledge.retriever import filter_hits, search
    from app.knowledge.vector_store import embed_query

    vector = await embed_query(query)                 # 一次向量化，多集合复用
    results = await asyncio.gather(*(search(c, query, top_k, vector) for c in collections))
    merged = sorted((h for r in results for h in filter_hits(r)), key=lambda h: -h["score"])
    return merged


async def _run(cases: list[dict], collections: tuple[str, ...], top_k: int,
               verbose: bool) -> tuple[list[dict], float]:
    from app.knowledge.retriever import _threshold

    thr = _threshold()
    rows = []
    for case in cases:
        hits = await _probe(case["query"], collections, top_k)
        rules = _reliability_rules(hits, thr)
        top = hits[0]["score"] if hits else 0.0
        second = max((h["score"] for h in hits[1:3]), default=0.0)
        rows.append({
            "query": case["query"],
            "expect": case["expect"],          # hit = 应给出答案；miss = 应走澄清
            "note": case.get("note", ""),
            "n": len(hits),
            "top": top,
            "second": second,
            "gap": top - second,
            "rules": rules,
            "titles": [h["metadata"].get("title", "?") for h in hits[:3]],
            "empty": not hits,
        })
        if verbose:
            print(f"  {case['query']} -> {rows[-1]['titles']}")
    return rows, thr


def _verdict(row: dict) -> str:
    """四分类：命中正确 / 闸门误拒 / 缺内容 / 负例误召。"""
    if row["expect"] == "miss":
        return "误召" if row["rules"]["current"] else "正确拒绝"
    if row["empty"]:
        return "缺内容"          # 阈值过滤后一条不剩：知识库没覆盖，不是闸门的问题
    return "命中" if row["rules"]["current"] else "闸门误拒"


def _report(rows: list[dict], thr: float, isolated: bool) -> None:
    print()
    print(f"{'结果':<8}{'top1':>6}{'top2':>7}{'gap':>7}  {'情况':<6}问句")
    print("-" * 96)
    for r in rows:
        print(f"{_verdict(r):<8}{r['top']:>6.3f}{r['second']:>7.3f}{r['gap']:>7.3f}  "
              f"{'空' if r['empty'] else str(r['n']):<6}{r['query']}")

    pos = [r for r in rows if r["expect"] == "hit"]
    neg = [r for r in rows if r["expect"] == "miss"]
    covered = [r for r in pos if not r["empty"]]
    print("-" * 96)
    print(f"阈值 thr={thr:.3f}（mock 用 MOCK_RAG_THRESHOLD，在线用 RAG_SCORE_THRESHOLD）")
    print(f"正例 {len(pos)} 条：知识库覆盖 {len(covered)} 条，其中闸门放行 "
          f"{sum(1 for r in covered if r['rules']['current'])} 条")
    print(f"负例 {len(neg)} 条：闸门拦下 {sum(1 for r in neg if not r['rules']['current'])} 条")
    print()
    print("候选规则对比（正例=覆盖到的部分应放行；负例=应拦下）")
    print(f"{'规则':<10}{'正例放行':>10}{'负例误召':>10}")
    for name in RULES:
        ok = sum(1 for r in covered if r["rules"][name])
        bad = sum(1 for r in neg if r["rules"][name])
        print(f"{name:<10}{f'{ok}/{len(covered)}':>10}{f'{bad}/{len(neg)}':>10}")
    if isolated:
        print()
        print("注：mock 模式用的是哈希向量，无关问句也会撞出 0.2~0.35 的分数（远超 0.15 阈值），")
        print("    所以「负例误召」这一列的绝对值不可信 —— 规则对比只认 `--live` 的结果。")


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv if argv is not None else sys.argv[1:])
    if not args.live:
        _bootstrap_isolated(args.fresh)

    from app.core.config import settings

    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    top_k = args.top_k or settings.rag_top_k
    collections = ("faq", "product")

    print(f"模式：{'当前 .env（' + settings.llm_mode + '）' if args.live else '隔离库 + mock 向量'}")
    print(f"向量库：{settings.chroma_path}")
    if args.live:
        # 在线模式只读现有知识库：重新同步会往生产库里再灌一批文档（每份都要调一次 embedding）
        print("知识库：沿用当前库，不重新同步（要重建请用隔离模式）")
    else:
        docs = _prepare_kb()
        print(f"知识库就绪：同步 {docs} 份配置文档")
    print(f"评估 {len(cases)} 条问句（每库 top{top_k}）")

    rows, thr = asyncio.run(_run(cases, collections, top_k, args.verbose))
    _report(rows, thr, isolated=not args.live)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
