"""工具层：参数校验、业务正确性、身份校验、调用日志。"""
import asyncio

from app.db.base import SessionLocal
from app.db.models import ToolCallLog
from app.tools.base import ToolContext
from app.tools.registry import all_tools, get_tool, schemas


def _ctx(user_id=1):
    return ToolContext(db=SessionLocal(), user_id=user_id, session_id="test-session", message_id=None)


def test_registry_has_all_required_tools():
    names = {t.name for t in all_tools()}
    assert {"search_knowledge", "calc_shipping", "calc_refund", "calc_coupon", "calc_price_diff",
            "get_order", "get_logistics", "apply_refund", "get_refund_progress"} <= names
    for s in schemas():
        assert s["type"] == "function" and "parameters" in s["function"]


def test_calc_shipping_rules():
    """跨境运费：海外仓 $99 免运、深圳直发 $149 免运、大件不参与、偏远加价。

    这套门槛必须和 seed_data 的活动政策逐字一致 —— 知识库说「满 $99 免国际运费」，
    工具却回「满 99 包邮、偏远省份加价」的话，同一个问题会得到两套答案。
    """
    t = get_tool("calc_shipping")
    # 海外仓满门槛：免运
    assert asyncio.run(t(_ctx(), {"country": "美国", "amount": 199, "ship_from": "美国仓"}))["fee"] == 0.0
    # 未满门槛：标准运费 $9.9
    r = asyncio.run(t(_ctx(), {"country": "美国", "amount": 50, "ship_from": "美国仓"}))
    assert r["fee"] == 9.9
    # 同一笔金额，海外仓免运、深圳直发不免（门槛不同）
    assert asyncio.run(t(_ctx(), {"country": "美国", "amount": 120, "ship_from": "美国仓"}))["fee"] == 0.0
    assert asyncio.run(t(_ctx(), {"country": "美国", "amount": 120, "ship_from": "深圳直发"}))["fee"] == 14.9
    # 大件不参与免运费，按实重加价
    r = asyncio.run(t(_ctx(), {"country": "美国", "amount": 1299, "ship_from": "美国仓",
                               "oversized": True, "weight": 3.2}))
    assert r["fee"] == 16.5, r
    # 偏远地区：基础 + $12 附加，并提示时效变长
    r = asyncio.run(t(_ctx(), {"country": "巴西", "amount": 50, "ship_from": "深圳直发"}))
    assert r["fee"] == 26.9, r
    assert "时效" in r["rule"]


def test_calc_refund_rules():
    t = get_tool("calc_refund")
    assert asyncio.run(t(_ctx(), {"order_id": "x", "reason": "质量问题", "pay_amount": 100, "used_days": 10}))["refundable"] == 100.0
    assert asyncio.run(t(_ctx(), {"order_id": "x", "reason": "不想要了", "pay_amount": 100, "used_days": 3}))["refundable"] == 100.0
    assert asyncio.run(t(_ctx(), {"order_id": "x", "reason": "不想要了", "pay_amount": 50, "used_days": 3}))["refundable"] == 42.0
    assert asyncio.run(t(_ctx(), {"order_id": "x", "reason": "不想要了", "pay_amount": 100, "used_days": 30}))["refundable"] == 0.0


def test_calc_coupon_and_price_diff():
    c = get_tool("calc_coupon")
    assert asyncio.run(c(_ctx(), {"amount": 320, "coupon_type": "full_reduce", "threshold": 299, "reduce": 30}))["payable"] == 290.0
    assert asyncio.run(c(_ctx(), {"amount": 100, "coupon_type": "discount", "discount": 0.9}))["payable"] == 90.0
    p = get_tool("calc_price_diff")
    assert asyncio.run(p(_ctx(), {"old_price": 199, "new_price": 159}))["diff"] == 40.0
    assert asyncio.run(p(_ctx(), {"old_price": 199, "new_price": 199}))["refundable"] is False


def test_param_validation_failure_returns_error():
    t = get_tool("get_order")
    r = asyncio.run(t(_ctx(), {}))  # 缺少 order_id
    assert r["success"] is False and "参数校验失败" in r["error"]


def test_get_order_requires_login():
    r = asyncio.run(get_tool("get_order")(_ctx(user_id=None), {"order_id": "SO20261101001"}))
    assert r["success"] is False and r.get("code") == "AUTH_REQUIRED"


def test_get_order_masks_sensitive_fields():
    """国际号码与海外地址同样要脱敏：只认国内格式等于直接泄漏。"""
    r = asyncio.run(get_tool("get_order")(_ctx(1), {"order_id": "SO20261101001"}))
    assert r["success"]
    assert r["data"]["receiver_phone"] == "+1 **** 0132", r["data"]["receiver_phone"]
    # 门牌号与邮编不能出现在结果里
    assert "1420" not in r["data"]["receiver_address"], r["data"]["receiver_address"]
    assert "94103" not in r["data"]["receiver_address"], r["data"]["receiver_address"]


def test_get_order_blocks_other_users_order():
    r = asyncio.run(get_tool("get_order")(_ctx(1), {"order_id": "SO20261102003"}))  # 属于 bob
    assert r["success"] is False and r["code"] == "ORDER_NOT_FOUND"


def test_tool_call_logged():
    with SessionLocal() as db:
        before = db.query(ToolCallLog).count()
    asyncio.run(get_tool("get_order")(_ctx(1), {"order_id": "SO20261101001"}))
    with SessionLocal() as db:
        assert db.query(ToolCallLog).count() == before + 1
        log = db.query(ToolCallLog).order_by(ToolCallLog.id.desc()).first()
        assert log.tool_name == "get_order" and log.success and log.duration_ms >= 0


def test_retry_on_failure():
    class Boom(get_tool("calc_shipping").__class__):
        name = "boom"

        async def run(self, ctx, args):
            raise RuntimeError("模拟外部接口故障")

    r = asyncio.run(Boom()(_ctx(), {"country": "美国", "amount": 10}))
    assert r["success"] is False and "模拟外部接口故障" in r["error"]
