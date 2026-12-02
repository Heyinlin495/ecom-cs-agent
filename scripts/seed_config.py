"""把跨境店小蜜的演示数据灌进当前库，可选同步知识库。

用法
----
    python scripts/seed_config.py                  # 只补缺失的行（等同于服务启动时的自动补齐）
    python scripts/seed_config.py --force          # 以 seed_data.py 为准覆盖已存在的行
    python scripts/seed_config.py --sync           # 写完把商品 / 活动 / FAQ 同步进知识库
    python scripts/seed_config.py --force --sync   # 演示前的一次性刷新
    python scripts/seed_config.py --dry-run        # 只打印将要发生什么，不落库

为什么不用接口一条条建
----------------------
接口是「运营一次改一条」的路径，这里 50 多条要点上百次请求；但每条仍然过一遍接口层的
pydantic 模型（`ProductIn` / `PromoIn` / `FaqIn` / `SceneIn` / `FlowIn`）与
`_validate_flow()`，保证脚本灌进去的数据和表单能存的是同一套规则——
否则最容易出现「脚本能写、页面报 400」的脏数据。

默认不覆盖、不删除：`--force` 只覆盖本文件里出现的业务键，
运营在配置中心新增的、或改过的其他行不会被清掉。
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.api.config_center import (  # noqa: E402
    PRODUCT_STATUS,
    PROMO_STATUS,
    TIME_FIELDS,
    FaqIn,
    FlowIn,
    ProductIn,
    PromoIn,
    SceneIn,
    _validate_flow,
)
from app.db.base import SessionLocal  # noqa: E402
from app.db.init_db import init_db  # noqa: E402
from app.db.models import FaqItem, FollowupScene, ProductProfile, PromoPolicy, QaFlow  # noqa: E402
from app.db.seed_data import FAQS, FLOWS, PRODUCTS, PROMOS, SCENES, relative_window  # noqa: E402
from app.jobs.followup_guard import parse_quiet_hours  # noqa: E402


def _die(msg: str) -> None:
    raise SystemExit(f"[seed] 数据校验失败：{msg}")


def prepare(now: datetime) -> dict[str, list[dict]]:
    """把数据集过一遍接口模型，返回可直接落库的字段字典。"""
    products = []
    for raw in PRODUCTS:
        body = ProductIn.model_validate(raw)
        if body.status not in PRODUCT_STATUS:
            _die(f"商品 {body.code} 的 status 只能是 {PRODUCT_STATUS}")
        row = body.model_dump()
        row.update(listed_at=now, created_at=now, updated_at=now)
        products.append(row)

    promos = []
    for raw in PROMOS:
        body = PromoIn.model_validate({k: v for k, v in raw.items() if k != "window"})
        if body.status not in PROMO_STATUS:
            _die(f"活动《{body.title}》的 status 只能是 {PROMO_STATUS}")
        start, end = relative_window(raw.get("window"), now)
        row = body.model_dump(exclude={"start_at", "end_at"})
        row.update(start_at=start, end_at=end, created_at=now, updated_at=now)
        promos.append(row)

    faqs = []
    for raw in FAQS:
        body = FaqIn.model_validate(raw)
        row = body.model_dump()
        row.update(hits=0, created_at=now, updated_at=now)
        faqs.append(row)

    scenes = []
    for raw in SCENES:
        body = SceneIn.model_validate(raw)
        if body.time_field not in TIME_FIELDS:
            _die(f"场景 {body.name} 的 time_field 只能是 {TIME_FIELDS}")
        if parse_quiet_hours(body.quiet_hours) is None:
            _die(f"场景 {body.name} 的静默时段格式应为 HH:MM-HH:MM")
        row = body.model_dump()
        # SceneIn 里没有 code（接口只能按 id 改场景，不能新建），幂等键要自己带上
        row.update(code=raw["code"], created_at=now, updated_at=now)
        scenes.append(row)

    flows = []
    for raw in FLOWS:
        body = FlowIn.model_validate(raw)
        try:
            _validate_flow(body)
        except Exception as e:  # noqa: BLE001  BizError 带中文原因，直接透出
            _die(f"问答流 {body.code}：{getattr(e, 'message', e)}")
        row = body.model_dump()
        row.update(hits=0, created_at=now, updated_at=now)
        flows.append(row)

    return {"products": products, "promos": promos, "faqs": faqs, "scenes": scenes, "flows": flows}


def _upsert(db, model, key_name: str, rows: list[dict], *, force: bool) -> tuple[int, int, int]:
    """返回 (新建, 更新, 跳过)。只按本文件出现的业务键处理，不碰其他行。"""
    existing = {getattr(o, key_name): o for o in db.query(model).all()}
    created = updated = kept = 0
    for fields in rows:
        obj = existing.get(fields[key_name])
        if obj is None:
            db.add(model(**fields))
            created += 1
        elif force:
            for k, v in fields.items():
                if k in ("created_at", "listed_at"):
                    continue      # 创建时间 / 上架时间不跟着刷新
                setattr(obj, k, v)
            updated += 1
        else:
            kept += 1
    return created, updated, kept


# 各表的幂等键（与接口的去重口径一致）
TABLES = (
    ("products", ProductProfile, "code"),
    ("promos", PromoPolicy, "title"),
    ("faqs", FaqItem, "question"),
    ("scenes", FollowupScene, "code"),
    ("flows", QaFlow, "code"),
)


def sync_knowledge(db) -> None:
    """把「已上架 / 进行中 / 启用中」的配置同步进 Chroma（草稿与暂停项跳过）。"""
    from app.services.config_sync import sync_faq, sync_product, sync_promo

    jobs = [
        ("商品", ProductProfile, lambda p: p.status == "online", sync_product),
        ("活动", PromoPolicy, lambda p: p.status == "active", sync_promo),
        ("问答", FaqItem, lambda f: f.enabled, sync_faq),
    ]
    for name, model, cond, fn in jobs:
        ok = failed = 0
        for obj in db.query(model).all():
            if not cond(obj):
                continue
            try:
                fn(db, obj)
                ok += 1
            except Exception as e:  # noqa: BLE001  单条失败不该中断整批
                db.rollback()
                failed += 1
                print(f"[seed] 同步{name}失败（{obj.id}）：{type(e).__name__} {e}")
        print(f"[seed] 知识库同步 {name}：成功 {ok}，失败 {failed}")


def drop_legacy(db, *, dry_run: bool) -> None:
    """下线 `scripts/seed_knowledge/*.txt` 灌进来的旧知识（source="seed"）。

    这三份文件是早期的国内口径样例（满 99 元全国包邮、加湿器 300ml 220V、双十二满减），
    和现在配置中心的跨境数据同时被检索到时会互相打架——
    实测「退款多久到账」旧的「微信/支付宝」版本得分 0.86，压过新答案。
    `delete_doc` 会连向量一起删，所以删完就不会再命中；文件本身不动，
    `python scripts/init_knowledge.py` 随时可以把它们重新灌回来。
    """
    from app.db.models import KnowledgeDoc
    from app.knowledge.service import delete_doc

    rows = db.query(KnowledgeDoc).filter(KnowledgeDoc.source == "seed",
                                         KnowledgeDoc.status == "active").all()
    if not rows:
        print("[seed] 没有 source=seed 的旧知识，跳过")
        return
    for doc in rows:
        if dry_run:
            print(f"[seed] 将下线：{doc.file_name or doc.title}（{doc.collection}，{doc.chunk_count} chunks）")
            continue
        print(f"[seed] 下线旧知识：{doc.file_name or doc.title}（{doc.collection}，{doc.chunk_count} chunks）")
        delete_doc(db, doc.id)



def _warn_legacy(db) -> None:
    """库里还留着旧的国内口径种子知识就提醒一句：它会和新配置一起被检索到。"""
    from app.db.models import KnowledgeDoc

    n = db.query(KnowledgeDoc).filter(KnowledgeDoc.source == "seed",
                                      KnowledgeDoc.status == "active").count()
    if n:
        print(f"[seed] 提示：库里还有 {n} 份 source=seed 的旧知识（国内口径），会和新配置一起被检索到；"
              "确认要下线可加 --drop-legacy")


def main() -> None:
    ap = argparse.ArgumentParser(description="灌入跨境店小蜜演示配置数据")
    ap.add_argument("--force", action="store_true", help="覆盖已存在的行（默认只补缺）")
    ap.add_argument("--sync", action="store_true", help="写完同步到知识库（会调 embedding）")
    ap.add_argument("--drop-legacy", action="store_true",
                    help="下线 scripts/seed_knowledge 灌进来的国内口径旧知识（连向量一起删）")
    ap.add_argument("--dry-run", action="store_true", help="只打印统计，不落库")
    args = ap.parse_args()

    init_db(seed=False)          # 建表 / 补索引补列，不写演示数据
    from app.core.clock import now_app

    now = now_app()
    data = prepare(now)

    with SessionLocal() as db:
        total = [0, 0, 0]
        for name, model, key in TABLES:
            c, u, k = _upsert(db, model, key, data[name], force=args.force)
            total = [total[0] + c, total[1] + u, total[2] + k]
            print(f"[seed] {name:<9} 新建 {c:>2}　更新 {u:>2}　跳过 {k:>2}（共 {len(data[name])} 条）")

        if args.dry_run:
            if args.drop_legacy:
                drop_legacy(db, dry_run=True)
            else:
                _warn_legacy(db)
            db.rollback()
            print(f"[seed] dry-run：合计 新建 {total[0]} / 更新 {total[1]} / 跳过 {total[2]}，未落库")
            return
        db.commit()
        print(f"[seed] 完成：新建 {total[0]} 条，更新 {total[1]} 条，跳过 {total[2]} 条")
        if args.force:
            print("[seed] 已覆盖同名行；配置中心里手改过的内容以本文件为准")
        if args.drop_legacy:
            drop_legacy(db, dry_run=False)
        else:
            _warn_legacy(db)
        if args.sync:
            sync_knowledge(db)
        else:
            print("[seed] 未同步知识库：加 --sync，或到配置中心点「同步」")


if __name__ == "__main__":
    main()
