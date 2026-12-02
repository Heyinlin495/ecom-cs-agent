"""计算工具：运费、退款金额、优惠券/满减、价保差额。纯函数，无外部依赖。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.core import money
from app.tools.base import BaseTool, ToolContext

# ---- 运费规则：与 seed_data 的活动政策保持同一套口径 ----
# 美国仓 / 德国仓：满 $99 免运费，未满 $9.9；
# 深圳直发（跨境干线 + 清关）：满 $149 免运费，未满 $14.9。
# 大件（无人机 / 宠物喂食器）不参与免运费，按实重计费。
FREE_THRESHOLD = 99.0          # 海外仓免运门槛
DIRECT_THRESHOLD = 149.0       # 深圳直发免运门槛
BASE_FEE = 9.9                 # 海外仓标准运费
DIRECT_FEE = 14.9              # 深圳直发标准运费
RETURN_FEE = 8.0               # 美国境内返程运费起价（退款扣减用）
PER_KG = 3.0                   # 国际干线超重每 kg 加价
REMOTE_EXTRA = 12.0            # 偏远 / 离岛 / 清关复杂地区附加
# 海外仓派送不到、只能走国际干线的地区
REMOTE_COUNTRIES = {
    "巴西", "阿根廷", "智利", "秘鲁", "墨西哥", "哥伦比亚",
    "南非", "尼日利亚", "埃及", "摩洛哥",
    "沙特", "阿联酋", "以色列", "土耳其", "印度",
    "印尼", "菲律宾", "越南", "俄罗斯", "乌克兰",
}


class ShippingArgs(BaseModel):
    country: str = Field(description="收货国家/地区，如 美国 / 德国 / 新加坡")
    amount: float = Field(description="订单金额（店铺币种）")
    weight: float = Field(default=1.0, description="包裹重量（kg）")
    ship_from: str = Field(default="", description="发货仓：美国仓 / 德国仓 / 深圳直发；不确定可留空")
    oversized: bool = Field(default=False, description="是否大件（无人机 / 宠物喂食器等）")


class CalcShippingTool(BaseTool):
    name = "calc_shipping"
    description = ("计算跨境订单运费。美国仓/德国仓满 $99 免运费（未满 $9.9），"
                   "深圳直发满 $149 免运费（未满 $14.9），大件不参与免运费，"
                   "偏远/离岛地区加收且时效更长。")
    Args = ShippingArgs

    async def run(self, ctx: ToolContext, args: ShippingArgs) -> dict[str, Any]:
        direct = "深圳" in args.ship_from or "直发" in args.ship_from
        threshold = DIRECT_THRESHOLD if direct else FREE_THRESHOLD
        base = DIRECT_FEE if direct else BASE_FEE
        warehouse = "深圳直发" if direct else (args.ship_from or "海外仓")

        if args.amount >= threshold and not args.oversized:
            return {"success": True, "fee": 0.0, "warehouse": warehouse,
                    "rule": f"订单满 {money.fmt(threshold)} 免运费（{warehouse}）"}

        fee = base
        rules = [f"{warehouse}标准运费 {money.fmt(base)}"]
        if args.oversized:
            rules.append("大件不参与免运费")
        if any(c in args.country for c in REMOTE_COUNTRIES):
            fee += REMOTE_EXTRA
            rules.append(f"偏远地区加收 {money.fmt(REMOTE_EXTRA)}，时效增加 3-7 天")
        if args.weight > 1:
            extra = round((args.weight - 1) * PER_KG, 2)
            fee += extra
            rules.append(f"超重 {args.weight - 1:g}kg 加收 {money.fmt(extra)}")
        return {"success": True, "fee": round(fee, 2), "warehouse": warehouse,
                "rule": "；".join(rules)}


# ---- 退款金额 ----
class RefundCalcArgs(BaseModel):
    order_id: str = Field(description="订单号")
    reason: str = Field(description="退款原因：不想要了|质量问题|发错货|未收到货")
    pay_amount: float = Field(description="实付金额")
    used_days: int = Field(default=0, description="签收后天数")


class CalcRefundTool(BaseTool):
    name = "calc_refund"
    description = "按跨境售后政策计算可退金额。未签收/质量问题全额退；7 天无理由扣返程运费；超 7 天仅质量问题可退。"
    Args = RefundCalcArgs

    async def run(self, ctx: ToolContext, args: RefundCalcArgs) -> dict[str, Any]:
        full = args.reason in ("质量问题", "发错货", "未收到货") or args.used_days <= 0
        if full:
            return {"success": True, "refundable": round(args.pay_amount, 2),
                    "rule": "质量问题/发错货/未签收，全额退款"}
        if args.used_days <= 7:
            # 本来免运费的订单退回时不收返程运费；否则按美国境内起价扣
            fee = 0.0 if args.pay_amount >= FREE_THRESHOLD else RETURN_FEE
            amt = max(0.0, args.pay_amount - fee)
            return {"success": True, "refundable": round(amt, 2),
                    "rule": f"七天无理由退货，{'买家承担返程运费 ' + money.fmt(fee) if fee else '免运费'}"}
        return {"success": True, "refundable": 0.0,
                "rule": f"签收已超过 7 天（{args.used_days} 天），非质量问题不支持退款"}


# ---- 优惠券 / 满减 ----
class CouponArgs(BaseModel):
    amount: float = Field(description="订单金额")
    coupon_type: str = Field(default="none", description="none|full_reduce|discount|coupon")
    threshold: float = Field(default=0.0, description="满减门槛，如 299")
    reduce: float = Field(default=0.0, description="满减金额或优惠券面额")
    discount: float = Field(default=1.0, description="折扣率，如 0.9 表示九折")


class CalcCouponTool(BaseTool):
    name = "calc_coupon"
    description = "计算优惠券/满减/折扣后的实付金额。"
    Args = CouponArgs

    async def run(self, ctx: ToolContext, args: CouponArgs) -> dict[str, Any]:
        pay = args.amount
        detail = []
        if args.coupon_type == "full_reduce":
            if pay >= args.threshold and args.reduce > 0:
                pay -= args.reduce
                detail.append(f"满 {money.fmt(args.threshold)} 减 {money.fmt(args.reduce)}")
        elif args.coupon_type == "coupon" and args.reduce > 0:
            if args.threshold == 0 or pay >= args.threshold:
                pay -= args.reduce
                detail.append(f"优惠券 -{money.fmt(args.reduce)}")
            else:
                detail.append(f"未满 {money.fmt(args.threshold)}，优惠券不可用")
        elif args.coupon_type == "discount" and 0 < args.discount < 1:
            pay *= args.discount
            detail.append(f"{args.discount * 10:.1f} 折")
        pay = max(0.0, round(pay, 2))
        return {"success": True, "payable": pay, "saved": round(args.amount - pay, 2),
                "rule": "；".join(detail) or "无优惠"}


# ---- 价保 ----
class PriceDiffArgs(BaseModel):
    old_price: float = Field(description="购买时价格")
    new_price: float = Field(default=0.0, description="当前价格")
    coupon: float = Field(default=0.0, description="购买时使用的优惠金额")


class CalcPriceDiffTool(BaseTool):
    name = "calc_price_diff"
    description = "计算价保可退差额：购买实付 - 当前售价。"
    Args = PriceDiffArgs

    async def run(self, ctx: ToolContext, args: PriceDiffArgs) -> dict[str, Any]:
        paid = max(0.0, args.old_price - args.coupon)
        diff = round(paid - args.new_price, 2)
        return {"success": True, "paid": round(paid, 2), "current_price": args.new_price,
                "diff": max(0.0, diff), "refundable": diff > 0,
                "rule": "价保期内（15 天）降价可退差额" if diff > 0 else "当前价格不低于购买价，无差额"}
