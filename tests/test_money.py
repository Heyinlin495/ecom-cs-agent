"""金额展示与币种口径（app/core/money.py + /meta）。

跨境店铺的价格不能写死 ￥：币种由 SHOP_CURRENCY 决定，前端从 /meta 取符号，
后端文本（知识库、导出、工具回复）统一走 money.fmt。这里守住三件事：
  1. 符号映射正确，未知币种回落 USD 而不是显示空；
  2. 整数不带小数、非整数两位、四位以上加千分位；
  3. 切币种后再导出，文案里不会残留 ￥。
店铺名 / 评分 / 自营标签的口径在 test_meta.py。
"""
from __future__ import annotations

import re

import pytest

from app.core import money
from app.core.config import settings
from app.db.base import SessionLocal
from app.services.config_sync import export_text


@pytest.fixture
def currency(monkeypatch):
    """临时切币种，结束后还原，避免污染其它用例。"""
    def _set(code: str) -> None:
        monkeypatch.setattr(settings, "shop_currency", code)
    return _set


def test_default_symbol_is_usd(currency):
    currency("USD")
    assert money.code() == "USD"
    assert money.symbol() == "$"
    assert money.fmt(199) == "$199"


def test_switch_to_sgd(currency):
    currency("SGD")
    assert money.code() == "SGD"
    assert money.symbol() == "S$"
    assert money.fmt(1299) == "S$1,299"


def test_unknown_currency_falls_back_to_usd(currency):
    # 配错成 PRC 之类不能让页面出现空符号
    currency("PRC")
    assert money.code() == "USD"
    assert money.symbol() == "$"


def test_fmt_keeps_integers_clean(currency):
    currency("USD")
    assert money.fmt(199) == "$199"          # 不补 .00
    assert money.fmt(199.5) == "$199.50"     # 非整数两位
    assert money.fmt(0) == "$0"
    assert money.fmt(None) == "$0"
    assert money.fmt("128.4") == "$128.40"   # 前端/接口传字符串也不炸


def test_fmt_groups_thousands(currency):
    currency("USD")
    # 跨境客单价通常比国内高，四位数必须分组
    assert money.fmt(1299) == "$1,299"
    assert money.fmt(12345.6) == "$12,345.60"


def test_meta_endpoint_is_public(client, currency):
    currency("USD")
    r = client.get("/meta")
    assert r.status_code == 200
    body = r.json()
    assert body["shop"] == settings.shop_name
    assert body["currency"] == "USD" and body["symbol"] == "$"


def test_export_text_uses_shop_currency(client, currency):
    currency("USD")
    with SessionLocal() as db:
        text = export_text(db)
    assert "$" in text
    assert "¥" not in text                  # 切了币种就不能再有人民币符号
    # 「元」单独出现才是人民币口径；「美元」是币种说明，跨境文案里必然出现，不能一刀切
    assert not re.search(r"(?<!美)元", text), "不能残留人民币金额口径"
