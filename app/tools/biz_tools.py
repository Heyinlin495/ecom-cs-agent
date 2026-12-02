"""业务工具：订单、物流、退款（通过 services 层，Mock 与真实 API 可切换）。

注意：工具在 dispatcher 的工作线程里执行（见 app/core/blocking.py），所以这里直接调用
同步的 service / DB 是安全的，**不要**再套 asyncio.to_thread —— 那会把 ctx.db（Session）
带到另一个线程，而 SQLAlchemy Session 并非线程安全。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.services.factory import get_logistics_service, get_order_service, get_refund_service
from app.tools.base import BaseTool, ToolContext


class OrderArgs(BaseModel):
    order_id: str = Field(description="订单号，形如 SO20261101001")


class GetOrderTool(BaseTool):
    name = "get_order"
    description = "查询订单详情（商品、金额、状态、收货信息）。只能查询当前用户自己的订单。"
    Args = OrderArgs
    requires_auth = True

    async def run(self, ctx: ToolContext, args: OrderArgs) -> dict[str, Any]:
        data = get_order_service(ctx.db).get_order(ctx.user_id, args.order_id)
        if not data:
            return {"success": False, "error": "未找到该订单，请确认订单号是否正确", "code": "ORDER_NOT_FOUND"}
        return {"success": True, "data": data}


class ListOrdersArgs(BaseModel):
    pass  # 无参数：按当前登录用户查询


class ListOrdersTool(BaseTool):
    name = "list_orders"
    description = "列出当前用户最近的订单（订单号、商品、金额、状态）。用户没有提供订单号、或问“我的订单”“我买了什么”时先调用此工具。"
    Args = ListOrdersArgs
    requires_auth = True

    async def run(self, ctx: ToolContext, args: ListOrdersArgs) -> dict[str, Any]:
        data = get_order_service(ctx.db).list_orders(ctx.user_id, limit=10)
        if not data:
            return {"success": True, "data": [], "message": "当前用户名下没有订单"}
        return {"success": True, "data": data}


class LogisticsArgs(BaseModel):
    order_id: str = Field(description="订单号")


class GetLogisticsTool(BaseTool):
    name = "get_logistics"
    description = "查询订单的物流轨迹、当前节点和预计送达时间。"
    Args = LogisticsArgs
    requires_auth = True

    async def run(self, ctx: ToolContext, args: LogisticsArgs) -> dict[str, Any]:
        data = get_logistics_service(ctx.db).get_logistics(ctx.user_id, args.order_id)
        if not data:
            return {"success": False, "error": "未找到该订单的物流信息，请确认订单号", "code": "ORDER_NOT_FOUND"}
        return {"success": True, "data": data}


class RefundProgressArgs(BaseModel):
    order_id: str = Field(description="订单号")


class GetRefundProgressTool(BaseTool):
    name = "get_refund_progress"
    description = "查询订单的退款进度和退款金额。"
    Args = RefundProgressArgs
    requires_auth = True

    async def run(self, ctx: ToolContext, args: RefundProgressArgs) -> dict[str, Any]:
        data = get_refund_service(ctx.db).get_refund_progress(ctx.user_id, args.order_id)
        if not data:
            return {"success": False, "error": "未找到该订单", "code": "ORDER_NOT_FOUND"}
        return {"success": True, "data": data}


class ApplyRefundArgs(BaseModel):
    order_id: str = Field(description="订单号")
    reason: str = Field(description="退款原因")


class ApplyRefundTool(BaseTool):
    name = "apply_refund"
    description = "为订单提交退款申请（写操作，需用户明确确认后调用）。"
    Args = ApplyRefundArgs
    requires_auth = True
    is_write = True

    async def run(self, ctx: ToolContext, args: ApplyRefundArgs) -> dict[str, Any]:
        from app.core.exceptions import BizError

        try:
            data = get_refund_service(ctx.db).apply_refund(ctx.user_id, args.order_id, args.reason)
        except BizError as e:
            return {"success": False, "error": e.message, "code": e.code}
        return {"success": True, "data": data}
