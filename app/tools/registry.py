"""工具注册表：新增工具只需继承 BaseTool 并在 _register 中加一行。"""
from __future__ import annotations

from app.tools.base import BaseTool
from app.tools.biz_tools import ApplyRefundTool, GetLogisticsTool, GetOrderTool, GetRefundProgressTool, ListOrdersTool
from app.tools.calc_tools import CalcCouponTool, CalcPriceDiffTool, CalcRefundTool, CalcShippingTool
from app.tools.search_tools import SearchKnowledgeTool

_REGISTRY: dict[str, BaseTool] = {}


def register(tool: BaseTool) -> None:
    _REGISTRY[tool.name] = tool


for _t in (
    SearchKnowledgeTool(), CalcShippingTool(), CalcRefundTool(), CalcCouponTool(), CalcPriceDiffTool(),
    GetOrderTool(), ListOrdersTool(), GetLogisticsTool(), ApplyRefundTool(), GetRefundProgressTool(),
):
    register(_t)


def get_tool(name: str) -> BaseTool | None:
    return _REGISTRY.get(name)


def all_tools() -> list[BaseTool]:
    return list(_REGISTRY.values())


def schemas(names: list[str] | None = None) -> list[dict]:
    tools = [get_tool(n) for n in names] if names else all_tools()
    return [t.schema() for t in tools if t]
