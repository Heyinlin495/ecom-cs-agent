"""Mock 实现：直接读数据库中的 order / logistics / refund 表。"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import now_app
from app.core import money
from app.core.exceptions import BizError
from app.core.masker import mask_address_value, mask_phone_value
from app.db.models import Logistics, Order, Refund
from app.services.base import ASRProvider, LogisticsService, OrderService, RefundService, TTSProvider

_ORDER_STATUS = {
    "paid": "已付款，待发货", "shipped": "已发货，运输中", "delivered": "已签收",
    "completed": "已完成", "refunding": "退款中", "refunded": "已退款", "closed": "已关闭",
}
_LOGI_STATUS = {"pending": "待揽收", "picked": "已揽收", "in_transit": "运输中", "delivered": "已签收"}


def _order_dict(o: Order) -> dict:
    return {
        "order_id": o.order_id,
        "product_name": o.product_name,
        "quantity": o.quantity,
        "pay_amount": round(o.pay_amount, 2),
        # 带符号的金额：只给裸数字时模型会自行补「元」，跨店铺币种就说错了
        "pay_amount_text": money.fmt(o.pay_amount),
        "coupon_amount": round(o.coupon_amount, 2),
        "coupon_text": money.fmt(o.coupon_amount),
        "status": o.status,
        "status_text": _ORDER_STATUS.get(o.status, o.status),
        "receiver": o.receiver,
        "receiver_phone": mask_phone_value(o.receiver_phone),
        "receiver_address": mask_address_value(o.receiver_address),
        "created_at": o.created_at.strftime("%Y-%m-%d %H:%M") if o.created_at else "",
    }


class MockOrderService(OrderService):
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_order(self, user_id: int, order_id: str) -> dict | None:
        o = self.db.query(Order).filter(Order.order_id == order_id).first()
        # 身份校验：订单不存在或不属于当前用户，都返回 None，避免泄露订单存在性
        if not o or o.user_id != user_id:
            return None
        return _order_dict(o)

    def list_orders(self, user_id: int, limit: int = 50) -> list[dict]:
        # 分页下推到 SQL：之前是全量捞回再切片，用户订单多了就是一次无谓的全表扫描
        rows = (self.db.query(Order).filter(Order.user_id == user_id)
                .order_by(Order.created_at.desc()).limit(limit).all())
        return [_order_dict(o) for o in rows]


class MockLogisticsService(LogisticsService):
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_logistics(self, user_id: int, order_id: str) -> dict | None:
        o = self.db.query(Order).filter(Order.order_id == order_id).first()
        if not o or o.user_id != user_id:
            return None
        lg = self.db.query(Logistics).filter(Logistics.order_id == order_id).first()
        if not lg:
            return {"order_id": order_id, "status": "none", "status_text": "暂无物流信息",
                    "traces": [], "carrier": "", "tracking_no": "", "eta": ""}
        return {
            "order_id": order_id, "carrier": lg.carrier, "tracking_no": lg.tracking_no,
            "status": lg.status, "status_text": _LOGI_STATUS.get(lg.status, lg.status),
            "current_node": lg.current_node, "eta": lg.eta, "traces": lg.traces or [],
        }


class MockRefundService(RefundService):
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_refund_progress(self, user_id: int, order_id: str) -> dict | None:
        o = self.db.query(Order).filter(Order.order_id == order_id).first()
        if not o or o.user_id != user_id:
            return None
        r = self.db.query(Refund).filter(Refund.order_id == order_id).order_by(Refund.id.desc()).first()
        if not r:
            return {"order_id": order_id, "refund_id": "", "status": "none",
                    "status_text": "目前没有退款申请记录", "amount": 0, "progress": []}
        return {"order_id": order_id, "refund_id": r.refund_id, "amount": round(r.amount, 2),
                "status": r.status, "status_text": _REFUND_STATUS.get(r.status, r.status),
                "progress": r.progress or []}

    def apply_refund(self, user_id: int, order_id: str, reason: str) -> dict:
        o = self.db.query(Order).filter(Order.order_id == order_id).first()
        if not o or o.user_id != user_id:
            raise BizError("ORDER_NOT_FOUND", "订单不存在或不属于当前用户", 404)
        if o.status in ("refunding", "refunded", "closed"):
            raise BizError("REFUND_EXISTS", "该订单已在退款流程中或已退款")
        now = now_app()
        r = Refund(order_id=order_id, user_id=user_id, reason=reason, amount=o.pay_amount,
                   status="applied", progress=[
                       {"time": now.strftime("%Y-%m-%d %H:%M"), "node": "已提交", "desc": "退款申请已提交，等待审核"}])
        self.db.add(r)
        o.status = "refunding"
        try:
            self.db.commit()
        except IntegrityError:
            # uq_refund_order 兜底：并发下两个请求都通过了上面的状态检查
            self.db.rollback()
            raise BizError("REFUND_EXISTS", "该订单已在退款流程中或已退款") from None
        self.db.refresh(r)
        return {"refund_id": r.refund_id, "order_id": order_id, "amount": round(r.amount, 2),
                "status": "applied", "status_text": "已提交，1-3 个工作日内审核", "progress": r.progress}


_REFUND_STATUS = {"applied": "已提交，审核中", "approved": "审核通过，退款处理中",
                  "rejected": "审核未通过", "refunded": "退款已完成"}


class MockASR(ASRProvider):
    """语音转文字 Mock：优先返回调用方附带的文本，否则返回固定示例。"""

    def transcribe(self, audio: bytes | None, hint_text: str = "") -> str:
        return hint_text or "帮我查一下订单 SO20261101001 的物流"


class MockTTS(TTSProvider):
    def synthesize(self, text: str) -> bytes:
        return text.encode("utf-8")
