"""金额展示：全站统一口径，避免「$199」「199 元」「¥199」三种写法混着出现。

跨境店铺的币种由 `SHOP_CURRENCY` 决定（默认 USD，也支持 SGD / CNY / EUR 等）。
这里只负责「符号 + 数字」的呈现，**不做汇率换算**——各表存的金额本来就是店铺币种。

用法：
    from app.core import money
    money.fmt(order.pay_amount)     # '$199' / 'S$199.50'
    money.symbol()                  # '$'
"""
from __future__ import annotations

from app.core.config import settings

# 符号表：跨境常见站点货币。没有的币种按 USD 兜底，别让页面出现空符号。
SYMBOLS: dict[str, str] = {
    "USD": "$", "SGD": "S$", "CNY": "¥", "EUR": "€", "GBP": "£",
    "AUD": "A$", "CAD": "C$", "MYR": "RM", "THB": "฿", "PHP": "₱",
    "IDR": "Rp", "VND": "₫", "JPY": "JP¥",
}
DEFAULT_CODE = "USD"


def code() -> str:
    """当前生效币种（大写，不认识的配置值回落 USD）。"""
    c = (settings.shop_currency or DEFAULT_CODE).strip().upper()
    return c if c in SYMBOLS else DEFAULT_CODE


def symbol(c: str | None = None) -> str:
    key = (c or code()).strip().upper()
    return SYMBOLS.get(key, SYMBOLS[DEFAULT_CODE])


def fmt(value, c: str | None = None) -> str:
    """199 -> '$199'；199.5 -> '$199.50'；1299 -> '$1,299'；None -> '$0'。

    整数不带小数位（避免「$199.00」这种后台味），非整数保留两位；
    四位以上加千分位，跨境客单价通常比国内高，不分组很难一眼读懂。
    """
    try:
        v = float(value or 0)
    except (TypeError, ValueError):
        v = 0.0
    body = f"{v:,.0f}" if abs(v - round(v)) < 1e-9 else f"{v:,.2f}"
    return f"{symbol(c)}{body}"


def plain(value) -> str:
    """不带符号的数字（给「满 X 减 Y」这类规则文案用）。"""
    try:
        v = float(value or 0)
    except (TypeError, ValueError):
        v = 0.0
    return f"{v:,.0f}" if abs(v - round(v)) < 1e-9 else f"{v:,.2f}"
