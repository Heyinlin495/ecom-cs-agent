"""跨境店小蜜配置中心：商品 / 活动 / FAQ / 跟单场景 / 问答流。

权限：仅客服（require_agent）。读写都在同步端点里完成，SQL 很短，不吃事件循环。

生效路径
--------
- 商品 / 活动 / FAQ：`/sync` 后落进 Chroma（product|faq 集合），RAG 立刻能检索到；
- 跟单场景：`/followup/run` 手动跑一轮，或后台任务按 FOLLOWUP_INTERVAL_MINUTES 自动跑；
- 问答流：保存即生效，Agent 在意图识别之前按触发词命中；
- `/export`：导出 JSON / 文案包，用于回填跨境店小蜜后台。
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent import flows
from app.core import money
from app.core import shop as shop_rules
from app.core.auth import require_agent
from app.core.config import settings
from app.core.clock import now_app
from app.core.exceptions import BizError, NotFoundError
from app.db.base import get_db
from app.db.models import (
    FaqItem,
    FollowupScene,
    ProductProfile,
    PromoPolicy,
    QaFlow,
    User,
)
from app.jobs import followup as followup_job
from app.jobs import followup_guard
from app.services import shop as shop_svc
from app.services.config_sync import (
    export_json_text,
    export_text,
    sync_faq,
    sync_product,
    sync_promo,
    unsync,
)

router = APIRouter(prefix="/cfg", tags=["配置中心"])

PRODUCT_STATUS = ("online", "offline", "draft")
PROMO_STATUS = ("active", "paused")
TIME_FIELDS = ("created_at", "paid_at", "shipped_at")
FLOW_TYPES = ("say", "ask", "end")


def _dt(v: str | None) -> datetime | None:
    if not v:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(v, fmt)
        except ValueError:
            continue
    raise BizError("INVALID_TIME", f"时间格式不正确：{v}")


def _s(v: datetime | None) -> str:
    return v.strftime("%Y-%m-%d %H:%M") if v else ""


def _strict_rating(raw: object) -> float | None:
    """接口侧比 .env 严格：留空 = 不显示，填了就必须是 0–5 的数字。

    `.env` 写错只是不显示（不能因为一个配置把首页搞挂）；
    表单里填「五星」却静默存成「不显示」，运营会以为保存成功了。
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    rating = shop_rules.parse_rating(raw)
    if rating is None:
        raise BizError("INVALID_RATING", "评分需为 0–5 的数字，留空表示不显示")
    return rating


def _get(db: Session, model, oid: int, name: str):
    obj = db.get(model, oid)
    if not obj:
        raise NotFoundError(f"{name}不存在")
    return obj


def _sync_guard(fn, db: Session, obj):
    """向量化要调 embedding（可能走网络），失败信息不能原样抛给前端。"""
    try:
        return fn(db, obj)
    except BizError:
        raise
    except Exception as e:  # noqa: BLE001
        raise BizError("SYNC_FAILED", f"同步知识库失败（{type(e).__name__}），请检查向量服务配置") from e


# ---------------------------------------------------------------------------
# 总览
# ---------------------------------------------------------------------------
@router.get("/overview", summary="配置概览")
def overview(db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    from app.db.models import FollowupLog, KnowledgeDoc

    return {
        "products": db.query(ProductProfile).count(),
        "promos": db.query(PromoPolicy).count(),
        "faqs": db.query(FaqItem).count(),
        "faqs_enabled": db.query(FaqItem).filter(FaqItem.enabled.is_(True)).count(),
        "scenes": db.query(FollowupScene).count(),
        "scenes_enabled": db.query(FollowupScene).filter(FollowupScene.enabled.is_(True)).count(),
        "flows": db.query(QaFlow).count(),
        "flows_enabled": db.query(QaFlow).filter(QaFlow.enabled.is_(True)).count(),
        "synced_docs": db.query(KnowledgeDoc).filter(KnowledgeDoc.source == "config",
                                                    KnowledgeDoc.status == "active").count(),
        "followup_sent": db.query(FollowupLog).filter(FollowupLog.status == "sent").count(),
    }


# ---------------------------------------------------------------------------
# 商品档案
# ---------------------------------------------------------------------------
class ProductIn(BaseModel):
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=255)
    category: str = Field(default="", max_length=64)
    price: float = Field(default=0, ge=0)
    specs: dict = Field(default_factory=dict)
    selling_points: list = Field(default_factory=list)
    media_assets: list = Field(default_factory=list)
    status: str = "online"


def _product_dict(p: ProductProfile) -> dict:
    return {"id": p.id, "code": p.code, "name": p.name, "category": p.category,
            "price": p.price, "specs": p.specs or {}, "selling_points": p.selling_points or [],
            "media_assets": p.media_assets or [], "status": p.status,
            "listed_at": _s(p.listed_at), "kb_doc_id": p.kb_doc_id, "updated_at": _s(p.updated_at)}


@router.get("/products", summary="商品档案列表")
def list_products(db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    return [_product_dict(p) for p in db.query(ProductProfile).order_by(ProductProfile.id).all()]


@router.post("/products", summary="新建商品档案")
def create_product(body: ProductIn, db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    if body.status not in PRODUCT_STATUS:
        raise BizError("INVALID_STATUS", f"status 只能是 {PRODUCT_STATUS}")
    if db.query(ProductProfile).filter(ProductProfile.code == body.code).first():
        raise BizError("DUPLICATE_CODE", f"商品编码 {body.code} 已存在")
    p = ProductProfile(**body.model_dump(), listed_at=now_app())
    db.add(p)
    db.commit()
    db.refresh(p)
    return _product_dict(p)


@router.put("/products/{pid}", summary="编辑商品档案（旧知识库副本即下线，需重新同步）")
def update_product(pid: int, body: ProductIn, db: Session = Depends(get_db),
                   _a: User = Depends(require_agent)):
    p = _get(db, ProductProfile, pid, "商品")
    if body.status not in PRODUCT_STATUS:
        raise BizError("INVALID_STATUS", f"status 只能是 {PRODUCT_STATUS}")
    dup = db.query(ProductProfile).filter(ProductProfile.code == body.code,
                                          ProductProfile.id != pid).first()
    if dup:
        raise BizError("DUPLICATE_CODE", f"商品编码 {body.code} 已被占用")
    for k, v in body.model_dump().items():
        setattr(p, k, v)
    # 配置不自动生效（约定见 README）：内容改了，知识库里的旧副本就必须下线。
    # 只清标记是不够的——向量还在，客户问价格拿到的仍是改前的答案；
    # 而清标记 + 删向量之后，列表会显示「未同步」，运营知道要点一下同步。
    doc_id = p.kb_doc_id
    p.kb_doc_id = None
    db.commit()
    ok = unsync(db, doc_id)
    out = _product_dict(p)
    out["kb_cleanup"] = ok          # 旧向量没删掉时前端要提示，别让运营以为已经下线
    return out


@router.delete("/products/{pid}", summary="删除商品档案（连带删除知识库副本）")
def delete_product(pid: int, db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    p = _get(db, ProductProfile, pid, "商品")
    doc_id = p.kb_doc_id
    db.delete(p)
    db.commit()
    return {"ok": True, "kb_cleanup": unsync(db, doc_id)}


@router.post("/products/{pid}/sync", summary="同步商品到知识库")
def sync_product_api(pid: int, db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    p = _get(db, ProductProfile, pid, "商品")
    return {"ok": True, "kb_doc_id": _sync_guard(sync_product, db, p)}


def _run_sync_batch(db: Session, model, limit: int, sync_fn, *, enabled_only: bool = False) -> dict:
    """分批同步：未同步过的优先，额度还剩才轮到「重新同步」。

    为什么必须分批：每条都要走一次 embedding（网络），几百条堆在一个请求里就是跑几分钟，
    期间白占一个线程池 worker，客户端超时重试还会并发再跑一遍，越滚越慢。
    同步成功即写回 kb_doc_id，所以「未同步优先」让调用方循环几次就能推进到底；
    未同步的清空之后再调用就是重新同步，语义与改造前一致。
    """
    q = db.query(model)
    if enabled_only:
        q = q.filter(model.enabled.is_(True))
    total = q.count()
    limit = max(1, min(int(limit), 200))
    rows = list(q.filter(model.kb_doc_id.is_(None)).order_by(model.id).limit(limit).all())
    if len(rows) < limit:
        rows += list(q.filter(model.kb_doc_id.isnot(None))
                     .order_by(model.id).limit(limit - len(rows)).all())
    ok = failed = 0
    for obj in rows:
        try:
            _sync_guard(sync_fn, db, obj)
            ok += 1
        except BizError:
            db.rollback()          # 上一条的失败事务不带进下一条
            failed += 1
    return {"ok": True, "count": ok, "failed": failed,
            "total": total, "remaining": max(0, total - limit)}


@router.post("/products/sync", summary="全量同步商品（分批，每次最多 limit 条）")
def sync_all_products(limit: int = Query(default=50, ge=1, le=200),
                      db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    """分批把商品推给知识库；`remaining > 0` 表示还要再调几次。"""
    return _run_sync_batch(db, ProductProfile, limit, sync_product)


# ---------------------------------------------------------------------------
# 活动政策
# ---------------------------------------------------------------------------
class PromoIn(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    channel: str = Field(default="全渠道", max_length=32)
    benefit: str = Field(default="", max_length=255)
    rule_text: str = ""
    start_at: str = ""
    end_at: str = ""
    status: str = "active"


def _promo_dict(pr: PromoPolicy) -> dict:
    return {"id": pr.id, "title": pr.title, "channel": pr.channel, "benefit": pr.benefit,
            "rule_text": pr.rule_text, "start_at": _s(pr.start_at), "end_at": _s(pr.end_at),
            "status": pr.status, "kb_doc_id": pr.kb_doc_id, "updated_at": _s(pr.updated_at)}


def _apply_promo(pr: PromoPolicy, body: PromoIn) -> None:
    if body.status not in PROMO_STATUS:
        raise BizError("INVALID_STATUS", f"status 只能是 {PROMO_STATUS}")
    start, end = _dt(body.start_at), _dt(body.end_at)
    if start and end and end < start:
        raise BizError("INVALID_RANGE", "结束时间不能早于开始时间")
    for k, v in body.model_dump(exclude={"start_at", "end_at"}).items():
        setattr(pr, k, v)
    pr.start_at, pr.end_at = start, end


@router.get("/promos", summary="活动政策列表")
def list_promos(db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    return [_promo_dict(p) for p in db.query(PromoPolicy).order_by(PromoPolicy.id.desc()).all()]


@router.post("/promos", summary="新建活动政策")
def create_promo(body: PromoIn, db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    pr = PromoPolicy(title=body.title)
    _apply_promo(pr, body)
    db.add(pr)
    db.commit()
    db.refresh(pr)
    return _promo_dict(pr)


@router.put("/promos/{pid}", summary="编辑活动政策")
def update_promo(pid: int, body: PromoIn, db: Session = Depends(get_db),
                 _a: User = Depends(require_agent)):
    pr = _get(db, PromoPolicy, pid, "活动")
    _apply_promo(pr, body)
    doc_id = pr.kb_doc_id
    pr.kb_doc_id = None      # 同上：改过就得重新同步，旧规则不能再用
    db.commit()
    ok = unsync(db, doc_id)
    out = _promo_dict(pr)
    out["kb_cleanup"] = ok
    return out


@router.delete("/promos/{pid}", summary="删除活动政策")
def delete_promo(pid: int, db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    pr = _get(db, PromoPolicy, pid, "活动")
    doc_id = pr.kb_doc_id
    db.delete(pr)
    db.commit()
    return {"ok": True, "kb_cleanup": unsync(db, doc_id)}


@router.post("/promos/{pid}/sync", summary="同步活动到知识库")
def sync_promo_api(pid: int, db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    pr = _get(db, PromoPolicy, pid, "活动")
    return {"ok": True, "kb_doc_id": _sync_guard(sync_promo, db, pr)}


# ---------------------------------------------------------------------------
# 常见问答
# ---------------------------------------------------------------------------
class FaqIn(BaseModel):
    question: str = Field(min_length=1, max_length=255)
    answer: str = Field(min_length=1)
    category: str = Field(default="通用", max_length=64)
    scene: str = Field(default="售前", max_length=16)
    keywords: list = Field(default_factory=list)
    enabled: bool = True


def _faq_dict(f: FaqItem) -> dict:
    return {"id": f.id, "question": f.question, "answer": f.answer, "category": f.category,
            "scene": f.scene, "keywords": f.keywords or [], "enabled": f.enabled,
            "hits": f.hits, "kb_doc_id": f.kb_doc_id, "updated_at": _s(f.updated_at)}


@router.get("/faqs", summary="常见问答列表")
def list_faqs(scene: str | None = None, db: Session = Depends(get_db),
              _a: User = Depends(require_agent)):
    q = db.query(FaqItem)
    if scene:
        q = q.filter(FaqItem.scene == scene)
    return [_faq_dict(f) for f in q.order_by(FaqItem.id.desc()).all()]


@router.post("/faqs", summary="新建问答")
def create_faq(body: FaqIn, db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    f = FaqItem(**body.model_dump())
    db.add(f)
    db.commit()
    db.refresh(f)
    return _faq_dict(f)


@router.put("/faqs/{fid}", summary="编辑问答")
def update_faq(fid: int, body: FaqIn, db: Session = Depends(get_db),
               _a: User = Depends(require_agent)):
    f = _get(db, FaqItem, fid, "问答")
    for k, v in body.model_dump().items():
        setattr(f, k, v)
    doc_id = f.kb_doc_id
    f.kb_doc_id = None       # 答案改了，旧副本必须下线，否则客户问到的还是旧答案
    db.commit()
    ok = unsync(db, doc_id)
    out = _faq_dict(f)
    out["kb_cleanup"] = ok
    return out


@router.post("/faqs/{fid}/toggle", summary="启用 / 停用问答（停用即从知识库下线）")
def toggle_faq(fid: int, db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    f = _get(db, FaqItem, fid, "问答")
    f.enabled = not f.enabled
    # 「停用」= 不参与检索，复选框旁边就是这么写的。原来只翻 enabled 标志，
    # 向量还留在 Chroma 里、检索也不看这个字段，实测停用后照样命中（score 0.84）。
    # 启用时不自动重建副本：内容可能已经改了，交给运营点「同步」，口径更清楚。
    doc_id = f.kb_doc_id if not f.enabled else None
    if doc_id:
        f.kb_doc_id = None
    db.commit()
    ok = unsync(db, doc_id)
    out = _faq_dict(f)
    out["kb_cleanup"] = ok
    return out


@router.delete("/faqs/{fid}", summary="删除问答")
def delete_faq(fid: int, db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    f = _get(db, FaqItem, fid, "问答")
    doc_id = f.kb_doc_id
    db.delete(f)
    db.commit()
    return {"ok": True, "kb_cleanup": unsync(db, doc_id)}


@router.post("/faqs/{fid}/sync", summary="同步问答到知识库")
def sync_faq_api(fid: int, db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    f = _get(db, FaqItem, fid, "问答")
    return {"ok": True, "kb_doc_id": _sync_guard(sync_faq, db, f)}


@router.post("/faqs/sync", summary="同步问答（分批，每次最多 limit 条）")
def sync_all_faqs(limit: int = Query(default=50, ge=1, le=200),
                  db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    """同 `sync_all_products`：只处理启用中的问答（停用的本来就不该进知识库）。"""
    return _run_sync_batch(db, FaqItem, limit, sync_faq, enabled_only=True)


# ---------------------------------------------------------------------------
# 跟单场景
# ---------------------------------------------------------------------------
class SceneIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    trigger_status: str = Field(default="", max_length=64)
    time_field: str = "paid_at"
    delay_minutes: int = Field(default=0, ge=0, le=60 * 24 * 30)
    template: str = Field(min_length=1)
    quiet_hours: str = Field(default="22:00-08:00", max_length=32)
    user_daily_cap: int = Field(default=1, ge=0, le=10)
    enabled: bool = True


def _scene_dict(s: FollowupScene) -> dict:
    win = followup_guard.parse_quiet_hours(s.quiet_hours)
    return {"id": s.id, "code": s.code, "name": s.name, "trigger_status": s.trigger_status,
            "time_field": s.time_field, "delay_minutes": s.delay_minutes,
            "template": s.template, "quiet_hours": s.quiet_hours,
            "user_daily_cap": s.user_daily_cap, "enabled": s.enabled,
            "quiet_hours_valid": win is not None, "updated_at": _s(s.updated_at)}


@router.get("/scenes", summary="跟单场景列表")
def list_scenes(db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    return [_scene_dict(s) for s in db.query(FollowupScene).order_by(FollowupScene.id).all()]


@router.put("/scenes/{sid}", summary="编辑跟单场景")
def update_scene(sid: int, body: SceneIn, db: Session = Depends(get_db),
                 _a: User = Depends(require_agent)):
    s = _get(db, FollowupScene, sid, "跟单场景")
    if body.time_field not in TIME_FIELDS:
        raise BizError("INVALID_TIME_FIELD", f"time_field 只能是 {TIME_FIELDS}")
    for k, v in body.model_dump().items():
        setattr(s, k, v)
    db.commit()
    return _scene_dict(s)


class ScenePreview(BaseModel):
    order_id: str = ""
    template: str = ""
    quiet_hours: str = ""


@router.post("/scenes/{sid}/preview", summary="用真实订单渲染话术（不发消息）")
def preview_scene(sid: int, body: ScenePreview, db: Session = Depends(get_db),
                  _a: User = Depends(require_agent)):
    from app.db.models import Logistics, Order

    s = _get(db, FollowupScene, sid, "跟单场景")
    order = None
    if body.order_id:
        order = db.query(Order).filter(Order.order_id == body.order_id).first()
        if not order:
            raise NotFoundError("订单不存在")
    if order is None:
        order = db.query(Order).order_by(Order.id).first()
    if order is None:
        return {"text": followup_job.render_template(body.template or s.template,
                                                     {"nickname": "亲"}), "order_id": ""}
    user = db.get(User, order.user_id)
    lg = (db.query(Logistics).filter(Logistics.order_id == order.order_id)
          .order_by(Logistics.id.desc()).first())
    ctx = followup_job.build_context(order, user, lg)
    tpl = body.template or s.template
    return {"order_id": order.order_id, "customer": ctx["nickname"], "product": order.product_name,
            "text": followup_job.render_template(tpl, ctx),
            "variables": sorted(set(followup_job.PLACEHOLDER.findall(tpl))),
            "quiet_hours_valid": followup_guard.parse_quiet_hours(
                body.quiet_hours or s.quiet_hours) is not None}


class FollowupRun(BaseModel):
    dry_run: bool = True


@router.post("/followup/run", summary="立即跑一轮跟单（dry_run 只预览不发）")
def run_followup(body: FollowupRun | None = None, db: Session = Depends(get_db),
                 _a: User = Depends(require_agent)):
    dry = True if body is None else body.dry_run
    rows = followup_job.run(db, dry_run=dry)
    return {"dry_run": dry, "count": len(rows), "items": rows[:50]}


# ---------------------------------------------------------------------------
# 问答流
# ---------------------------------------------------------------------------
class FlowIn(BaseModel):
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=64)
    trigger_keywords: list = Field(default_factory=list)
    nodes: list = Field(default_factory=list)
    fallback_text: str = ""
    priority: int = Field(default=0, ge=0, le=100)
    enabled: bool = True


def _validate_flow(body: FlowIn) -> None:
    if not body.trigger_keywords:
        raise BizError("INVALID_FLOW", "至少配置一个触发词")
    nodes = body.nodes
    if not nodes:
        raise BizError("INVALID_FLOW", "至少配置一个节点")
    ids = [n.get("id") for n in nodes if isinstance(n, dict)]
    if len(ids) != len(nodes) or len(set(ids)) != len(ids):
        raise BizError("INVALID_FLOW", "节点 id 必须唯一且非空")
    for n in nodes:
        if n.get("type") not in FLOW_TYPES:
            raise BizError("INVALID_FLOW", f"节点 {n.get('id')} 的 type 只能是 {FLOW_TYPES}")
        if not str(n.get("text") or "").strip():
            raise BizError("INVALID_FLOW", f"节点 {n.get('id')} 缺少文案")
        for o in n.get("options") or []:
            if not isinstance(o, dict) or not str(o.get("label") or "").strip():
                raise BizError("INVALID_FLOW", f"节点 {n.get('id')} 的选项缺少 label")
            if o.get("next") and o["next"] not in ids:
                raise BizError("INVALID_FLOW", f"节点 {n.get('id')} 的选项指向不存在的节点 {o['next']}")
    if body.nodes[0].get("type") == "end" and len(nodes) > 1:
        raise BizError("INVALID_FLOW", "入口节点不能是 end（后面的节点永远到不了）")


def _flow_dict(f: QaFlow) -> dict:
    return {"id": f.id, "code": f.code, "name": f.name,
            "trigger_keywords": f.trigger_keywords or [], "nodes": f.nodes or [],
            "fallback_text": f.fallback_text, "priority": f.priority,
            "enabled": f.enabled, "hits": f.hits, "updated_at": _s(f.updated_at)}


@router.get("/flows", summary="问答流列表")
def list_flows(db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    return [_flow_dict(f) for f in db.query(QaFlow).order_by(QaFlow.priority.desc(),
                                                            QaFlow.id).all()]


@router.post("/flows", summary="新建问答流")
def create_flow(body: FlowIn, db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    _validate_flow(body)
    if db.query(QaFlow).filter(QaFlow.code == body.code).first():
        raise BizError("DUPLICATE_CODE", f"流程编码 {body.code} 已存在")
    f = QaFlow(**body.model_dump())
    db.add(f)
    db.commit()
    db.refresh(f)
    return _flow_dict(f)


@router.put("/flows/{fid}", summary="编辑问答流")
def update_flow(fid: int, body: FlowIn, db: Session = Depends(get_db),
                _a: User = Depends(require_agent)):
    f = _get(db, QaFlow, fid, "问答流")
    _validate_flow(body)
    dup = db.query(QaFlow).filter(QaFlow.code == body.code, QaFlow.id != fid).first()
    if dup:
        raise BizError("DUPLICATE_CODE", f"流程编码 {body.code} 已被占用")
    for k, v in body.model_dump().items():
        setattr(f, k, v)
    db.commit()
    return _flow_dict(f)


@router.delete("/flows/{fid}", summary="删除问答流")
def delete_flow(fid: int, db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    f = _get(db, QaFlow, fid, "问答流")
    db.delete(f)
    db.commit()
    return {"ok": True}


class FlowPreview(BaseModel):
    text: str = ""
    node_id: str = ""       # 传了就当作「已在该节点」继续往下走（模拟选完选项）


@router.post("/flows/{fid}/preview", summary="试跑问答流（不落库、不计命中）")
def preview_flow(fid: int, body: FlowPreview, db: Session = Depends(get_db),
                 _a: User = Depends(require_agent)):
    f = _get(db, QaFlow, fid, "问答流")
    nodes = f.nodes or []
    if body.node_id:
        ask = flows.find_node(nodes, body.node_id)
        opt = flows.match_option(ask, body.text) if ask else None
        if not opt:
            answer = flows.render(ask) if ask else ""
            if answer and f.fallback_text:
                answer = f"{answer}\n{f.fallback_text}"
            return {"matched": False, "answer": answer, "node_id": body.node_id}
        nxt = flows.find_node(nodes, opt.get("next")) or flows.next_of(nodes, ask)
        answer, next_ask = flows.run_from(nodes, nxt)
        return {"matched": True, "answer": answer, "node_id": (next_ask or {}).get("id", "")}
    if not flows.match_flow([f], body.text):
        return {"matched": False, "answer": "", "node_id": "",
                "hint": "未命中触发词：" + "、".join(f.trigger_keywords or [])}
    answer, next_ask = flows.run_from(nodes, None)
    return {"matched": True, "answer": answer, "node_id": (next_ask or {}).get("id", "")}


# ---------------------------------------------------------------------------
# 店铺信息（客户页顶栏：店名 / 评分 / 自营标签）
# ---------------------------------------------------------------------------
class ShopIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    rating: float | str | None = None   # 允许 "" / None 表示不显示评分
    badge: str = Field(default="", max_length=32)


def _shop_payload(db: Session) -> dict:
    identity = shop_svc.load(db)
    return {
        "name": identity.name,
        "rating": identity.rating,
        "stars": identity.stars,
        "badge": identity.badge,
        "source": identity.source,          # db=配置中心保存过 / env=.env 默认值
        # 币种只读展示：它是部署级配置（决定全站金额格式化与导出），页面里改不了
        "currency": money.code(),
        "symbol": money.symbol(),
        "defaults": {
            "name": settings.shop_name,
            "rating": shop_rules.parse_rating(settings.shop_rating),
            "badge": (settings.shop_badge or "").strip(),
        },
    }


@router.get("/shop", summary="店铺信息（客户页顶栏）")
def get_shop(db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    return _shop_payload(db)


@router.put("/shop", summary="保存店铺信息")
def save_shop(body: ShopIn, db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    name = body.name.strip()
    if not name:
        raise BizError("INVALID_NAME", "店铺名不能为空")
    rating = _strict_rating(body.rating)
    shop_svc.save(db, name=name, rating=rating, badge=(body.badge or "").strip())
    return _shop_payload(db)


@router.delete("/shop", summary="恢复 .env 默认的店铺信息")
def reset_shop(db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    shop_svc.reset(db)
    return _shop_payload(db)


# ---------------------------------------------------------------------------
# 导出（回填跨境店小蜜后台 / 交接给运营）
# ---------------------------------------------------------------------------
@router.get("/export", summary="导出配置（fmt=json 结构化 / fmt=text 文案包）")
def export_config(fmt: str = Query(default="json", pattern="^(json|text)$"),
                  db: Session = Depends(get_db), _a: User = Depends(require_agent)):
    body = export_json_text(db) if fmt == "json" else export_text(db)
    name = f"dianxiaomi-config-{now_app():%Y%m%d-%H%M}.{'json' if fmt == 'json' else 'txt'}"
    media = "application/json" if fmt == "json" else "text/plain"
    return PlainTextResponse(body, media_type=f"{media}; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})
