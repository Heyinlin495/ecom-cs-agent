"""店铺信息页签（`/cfg/shop`）：读写、校验、与 `/meta` 的一致性。

评分解析只有一份实现（`app/core/shop.py`），这里顺带钉住边界值：
`4.5 → 5 颗星`、`4.25 → 4.3`。以前前后端各算一遍，`4.5` 会算出不同的星数。
"""
from __future__ import annotations

import pytest

from app.core import shop as rules
from app.core.config import settings
from app.db.base import SessionLocal
from app.db.models import ShopProfile


@pytest.fixture(autouse=True)
def clean_override():
    """每个用例前后都清掉覆盖行：`/meta` 读的就是这张表，脏了会串到别的用例。"""
    def _clear() -> None:
        with SessionLocal() as db:
            row = db.get(ShopProfile, 1)
            if row is not None:
                db.delete(row)
                db.commit()

    _clear()
    yield
    _clear()


def _put(client, ha, **body):
    return client.put("/cfg/shop", headers=ha, json=body)


def test_shop_falls_back_to_env(client, ha):
    body = client.get("/cfg/shop", headers=ha).json()
    expected = rules.parse_rating(settings.shop_rating)
    assert body["source"] == "env"
    assert body["name"] == settings.shop_name
    assert body["rating"] == expected
    assert body["stars"] == rules.stars_of(expected)
    assert body["currency"] and body["symbol"]          # 币种只读下发，页面不用再拉 /meta


def test_save_shop_and_meta_follow(client, ha):
    r = _put(client, ha, name="Aurora Home", rating="4.2", badge="金牌卖家")
    assert r.status_code == 200, r.text
    saved = r.json()
    assert saved["source"] == "db"
    assert saved["stars"] == 4

    # 客户页读的就是 /meta，两边必须一致
    meta = client.get("/meta").json()
    assert (meta["shop"], meta["rating"], meta["stars"], meta["badge"]) == \
        ("Aurora Home", 4.2, 4, "金牌卖家")


def test_shop_validation(client, ha):
    # 店名只有空格也不行
    assert _put(client, ha, name="   ").status_code == 400
    # 评分乱填要报错，而不是静默存成「不显示」——否则运营会以为保存成功了
    assert _put(client, ha, name="X", rating="五星").status_code == 400
    # 超范围截断到 5.0
    body = _put(client, ha, name="X", rating=9).json()
    assert body["rating"] == 5.0 and body["stars"] == 5


def test_empty_rating_and_badge_are_hidden(client, ha):
    body = _put(client, ha, name="小铺", rating="", badge="").json()
    assert body["rating"] is None and body["stars"] == 0 and body["badge"] == ""
    meta = client.get("/meta").json()
    assert meta["rating"] is None and meta["badge"] == ""


def test_reset_falls_back_to_env(client, ha):
    _put(client, ha, name="临时店名", rating=3.5)
    body = client.delete("/cfg/shop", headers=ha).json()
    assert body["source"] == "env"
    assert body["name"] == settings.shop_name
    assert client.get("/meta").json()["shop"] == settings.shop_name


def test_shop_requires_agent(client, ha, h):
    assert client.get("/cfg/shop").status_code == 401
    assert client.get("/cfg/shop", headers=h).status_code == 403
    assert _put(client, h, name="X").status_code == 403


def test_rating_rule_is_single_source():
    """边界值钉死：这些规则以前前后端各写一份，4.5 会给出不同星数。"""
    assert rules.parse_rating("4.9") == 4.9
    assert rules.parse_rating(4.25) == 4.3      # 四舍五入，不是 Python 默认的银行家舍入
    assert rules.parse_rating(9) == 5.0 and rules.parse_rating(-1) == 0.0
    assert rules.parse_rating("") is None
    assert rules.parse_rating(None) is None
    assert rules.parse_rating("五星") is None
    assert rules.stars_of(4.5) == 5 and rules.stars_of(4.4) == 4
    assert rules.stars_of(None) == 0
