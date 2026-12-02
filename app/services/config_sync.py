"""配置中心 → 知识库的同步与导出。

配置本身只是运营视角的结构化数据，Agent 回答靠的是向量检索。所以「保存」和「生效」
之间需要一步显式同步：
  - 商品档案 -> product 集合（一个商品一段，整段做 chunk）
  - 活动政策 / 常见问答 -> faq 集合（Q:/A: 结构，一条问答一个 chunk）
  - 同一配置重复同步时先删旧 doc 再入库，避免改完文案后新旧两版同时被检索到。
"""
from __future__ import annotations

import json
import time
from datetime import datetime

from sqlalchemy.orm import Session

from app.core import money
from app.core.config import settings
from app.core.logger import get_logger
from app.core.clock import now_app
from app.db.models import FaqItem, FollowupScene, ProductProfile, PromoPolicy, QaFlow
from app.knowledge.service import delete_doc, ingest_text

log = get_logger("config_sync")


def _fmt_dt(v: datetime | None) -> str:
    return v.strftime("%Y-%m-%d %H:%M") if v else "不限"


def product_text(p: ProductProfile) -> str:
    """商品档案文本：段落之间留空行，split_product_text 会按空行切。

    每段都带上商品名：切出来的 chunk 是独立检索单元，只写「参数：容量 5L」的话，
    13 个 SKU 里根本分不清是谁的参数（实测会答成「档案里没写容量」）。
    """
    head = f"商品档案：{p.name}（编码 {p.code}）\n类目：{p.category or '未分类'}　价格：{money.fmt(p.price)}"
    parts = [head]
    if p.specs:
        parts.append(f"{p.name}参数：" + "；".join(f"{k} {v}" for k, v in p.specs.items()))
    if p.selling_points:
        parts.append(f"{p.name}核心卖点：" + "；".join(str(x) for x in p.selling_points))
    if p.media_assets:
        # URL 要按静态目录核对再过一遍：早期档案里写的是 /static/products/x-1.jpg（实际 404），
        # 原样进知识库的话，模型会把死链念给客户。取不到可达地址就只留描述。
        from app.services import catalog

        def _one(a: dict) -> str:
            text = f"{a.get('type', 'image')} {a.get('caption') or '素材'}"
            if a.get("url"):
                url = catalog.resolve_image(p.code, [a])
                if url:
                    return f"{text}（{url}）"
            return text

        assets = "；".join(_one(a) for a in p.media_assets if isinstance(a, dict))
        if assets:
            parts.append(f"{p.name}图文素材：" + assets)
    return "\n\n".join(parts)


def promo_text(pr: PromoPolicy) -> str:
    """活动政策按 FAQ 结构写：split_faq_text 认 Q:/A:，一条活动成一个 chunk。

    运费类活动额外补一行「常见问法」：客户问的是「到美国运费多少」「包邮吗」，
    标题里却是「满 $99 免国际运费」—— 两者字面几乎不重合，实测检索直接 0 命中，
    用户被回一句「知识库里没有可靠答案」，而答案其实就写在活动表里。
    """
    text = (
        f"Q: {pr.title} 的活动规则是什么？\n"
        f"A: 活动渠道：{pr.channel or '全渠道'}；优惠力度：{pr.benefit or '见规则'}；"
        f"有效期：{_fmt_dt(pr.start_at)} 至 {_fmt_dt(pr.end_at)}；"
        f"状态：{'进行中' if pr.status == 'active' else '已暂停'}。\n"
        f"详细规则：{pr.rule_text or '无'}"
    )
    if any(w in f"{pr.title}{pr.rule_text}{pr.benefit}" for w in ("运费", "邮费", "包邮")):
        text += ("\n常见问法：到美国 / 德国运费多少、邮费怎么算、是否包邮、"
                 "免运费门槛是多少、从哪个仓发货、多久能到。")
    return text


def faq_text(item: FaqItem) -> str:
    kw = f"（关键词：{'、'.join(str(k) for k in item.keywords)}）" if item.keywords else ""
    return f"Q: {item.question}{kw}\nA: {item.answer}"


def _resync(db: Session, title: str, text: str, collection: str, old_doc_id: int | None) -> int:
    """先入库新文档，成功后再删旧文档，返回新 doc_id。

    顺序不能反：先删旧再建新时，embedding / Chroma 抖动一下就是「旧知识已删、新知识没建」，
    而 `kb_doc_id` 仍指向已删的 doc —— 界面显示「已同步」，客户却再也检索不到这个商品。
    反过来先建后删，最坏结果只是多留一份旧副本，新内容已经生效。
    删除失败也不回滚新文档：留一条 error 日志，下次同步会再换一次指针。
    """
    doc = ingest_text(db, title, text, collection, source="config", created_by="agent")
    new_id = doc.id
    if old_doc_id and old_doc_id != new_id:
        try:
            delete_doc(db, old_doc_id)
        except Exception as e:  # noqa: BLE001 旧副本删不掉不影响新内容生效
            db.rollback()
            log.error("旧知识文档 %s 删除失败（新文档 %s 已生效，旧副本可能仍被检索）: %s",
                      old_doc_id, new_id, e)
    return new_id


def sync_product(db: Session, p: ProductProfile) -> int:
    p.kb_doc_id = _resync(db, f"商品-{p.name}", product_text(p), "product", p.kb_doc_id)
    db.commit()
    return p.kb_doc_id


def sync_promo(db: Session, pr: PromoPolicy) -> int:
    pr.kb_doc_id = _resync(db, f"活动-{pr.title}", promo_text(pr), "faq", pr.kb_doc_id)
    db.commit()
    return pr.kb_doc_id


def sync_faq(db: Session, item: FaqItem) -> int:
    item.kb_doc_id = _resync(db, f"FAQ-{item.question[:40]}", faq_text(item), "faq", item.kb_doc_id)
    db.commit()
    return item.kb_doc_id


def unsync(db: Session, doc_id: int | None) -> bool:
    """配置删除/下线时连带清掉知识库副本，返回是否清干净。

    失败不阻塞配置删除（向量库抖动不该让运营删不掉商品），但**必须留痕**：
    静默吞掉的话旧向量继续被检索 —— 商品下架了客户还能问出价格和库存。
    瞬时抖动重试一次；仍失败记 error，调用方把 `kb_cleanup=False` 回给前端提示。
    """
    if not doc_id:
        return True
    for attempt in (1, 2):
        try:
            delete_doc(db, doc_id)
            return True
        except Exception as e:  # noqa: BLE001 向量库不可用不应让配置删不掉
            db.rollback()
            if attempt == 2:
                log.error("知识库副本 %s 清理失败（配置已删除，旧向量可能仍在被检索）: %s", doc_id, e)
            else:
                time.sleep(0.2)
    return False


# ---------------------------------------------------------------------------
# 导出：回填跨境店小蜜后台 / 交接给运营
# ---------------------------------------------------------------------------
def export_bundle(db: Session) -> dict:
    products = db.query(ProductProfile).order_by(ProductProfile.id).all()
    promos = db.query(PromoPolicy).order_by(PromoPolicy.id).all()
    faqs = db.query(FaqItem).order_by(FaqItem.id).all()
    scenes = db.query(FollowupScene).order_by(FollowupScene.id).all()
    flows = db.query(QaFlow).order_by(QaFlow.id).all()
    return {
        "exported_at": now_app().strftime("%Y-%m-%d %H:%M:%S"),
        "shop": settings.shop_name,
        "products": [{
            "code": p.code, "name": p.name, "category": p.category, "price": p.price,
            "specs": p.specs or {}, "selling_points": p.selling_points or [],
            "media_assets": p.media_assets or [], "status": p.status,
        } for p in products],
        "promos": [{
            "title": pr.title, "channel": pr.channel, "benefit": pr.benefit,
            "rule_text": pr.rule_text, "start_at": _fmt_dt(pr.start_at),
            "end_at": _fmt_dt(pr.end_at), "status": pr.status,
        } for pr in promos],
        "faqs": [{
            "question": f.question, "answer": f.answer, "category": f.category,
            "scene": f.scene, "keywords": f.keywords or [], "enabled": f.enabled,
        } for f in faqs],
        "followup_scenes": [{
            "code": s.code, "name": s.name, "trigger_status": s.trigger_status,
            "time_field": s.time_field, "delay_minutes": s.delay_minutes,
            "template": s.template, "quiet_hours": s.quiet_hours,
            "user_daily_cap": s.user_daily_cap, "enabled": s.enabled,
        } for s in scenes],
        "qa_flows": [{
            "code": f.code, "name": f.name, "trigger_keywords": f.trigger_keywords or [],
            "nodes": f.nodes or [], "fallback_text": f.fallback_text,
            "priority": f.priority, "enabled": f.enabled,
        } for f in flows],
    }


def export_text(db: Session) -> str:
    """纯文案包：可直接粘进跨境店小蜜后台的知识条目 / 话术模板。"""
    b = export_bundle(db)
    lines = [f"# {b['shop']} 配置文案包", f"# 导出时间 {b['exported_at']}", ""]
    lines.append("## 一、商品参数与卖点")
    for p in b["products"]:
        lines += [f"### {p['name']}（{p['code']}）",
                  f"价格：{money.fmt(p['price'])}　类目：{p['category']}　状态：{p['status']}"]
        if p["specs"]:
            lines.append("参数：" + "；".join(f"{k} {v}" for k, v in p["specs"].items()))
        if p["selling_points"]:
            lines.append("卖点：" + "；".join(str(x) for x in p["selling_points"]))
        lines.append("")
    lines.append("## 二、活动政策")
    for pr in b["promos"]:
        lines += [f"### {pr['title']}", f"力度：{pr['benefit']}　渠道：{pr['channel']}",
                  f"有效期：{pr['start_at']} 至 {pr['end_at']}", pr["rule_text"], ""]
    lines.append("## 三、常见问答")
    for f in b["faqs"]:
        lines += [f"Q: {f['question']}", f"A: {f['answer']}", ""]
    lines.append("## 四、跟单话术")
    for s in b["followup_scenes"]:
        lines += [f"### {s['name']}（{s['code']}）",
                  f"触发：订单状态 {s['trigger_status'] or '不限'}，{s['time_field']} 之后 {s['delay_minutes']} 分钟",
                  f"静默时段：{s['quiet_hours']}", s["template"], ""]
    lines.append("## 五、问答流")
    for f in b["qa_flows"]:
        lines += [f"### {f['name']}（{f['code']}）",
                  "触发词：" + "、".join(f["trigger_keywords"])]
        for n in f["nodes"]:
            if n.get("type") == "ask":
                opts = " / ".join(o.get("label", "") for o in n.get("options", []))
                lines.append(f"  [{n.get('id')}] 询问：{n.get('text')}（选项：{opts}）")
            else:
                lines.append(f"  [{n.get('id')}] 回复：{n.get('text')}")
        lines += [f"  兜底：{f['fallback_text']}", ""]
    return "\n".join(lines).strip() + "\n"


def export_json_text(db: Session) -> str:
    return json.dumps(export_bundle(db), ensure_ascii=False, indent=2)
