"""店铺元信息（/meta）：店名、评分、自营标签、币种符号的唯一出口。

客户页顶栏这几项原来是写死在 HTML 里的：换 SHOP_NAME 页面上还是旧店名，
「4.9 官方自营」也一个都改不了，而「官方旗舰店」还是平台店口径。
现在统一由 /meta 下发，前端只留首屏占位。这里守住三件事：
  1. 店名 / 评分 / 标签都能配，留空即不显示；
  2. 评分配错或超范围不炸：超范围截断到 0–5，非法值当作不显示；
  3. 页面里不再出现写死的平台店名。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import settings
from app.core.shop import DEFAULT_NAME

WEB = Path(__file__).resolve().parents[1] / "web"


@pytest.fixture
def identity(monkeypatch):
    """临时改店铺对外口径，用例结束自动还原。"""
    def _set(**kw) -> None:
        for key, value in kw.items():
            monkeypatch.setattr(settings, key, value)
    return _set


def test_meta_exposes_shop_identity(client, identity):
    # 不依赖默认值：显式给一套，验证的是「配置 → 下发」这条链路
    identity(shop_name="Aurora Home", shop_rating="4.5", shop_badge="金牌卖家")
    body = client.get("/meta").json()
    assert body["shop"] == "Aurora Home"
    assert body["rating"] == 4.5
    assert body["stars"] == 5        # 4.5 四舍五入到 5 颗，星数由后端给
    assert body["badge"] == "金牌卖家"


def test_rating_and_badge_can_be_hidden(client, identity):
    # 没有评分体系的小店不该被迫挂一个 4.9
    identity(shop_rating="", shop_badge="")
    body = client.get("/meta").json()
    assert body["rating"] is None
    assert body["stars"] == 0
    assert body["badge"] == ""


def test_rating_is_clamped_and_invalid_becomes_hidden(client, identity):
    identity(shop_rating="9")           # 超范围截断到 5.0
    assert client.get("/meta").json()["rating"] == 5.0
    identity(shop_rating="-1")          # 下界同理
    assert client.get("/meta").json()["rating"] == 0.0
    identity(shop_rating="五星")          # 乱填当没填，别显示假评分
    assert client.get("/meta").json()["rating"] is None
    identity(shop_rating="4.86")        # 统一一位小数，避免前端 toFixed 与后端不一致
    assert client.get("/meta").json()["rating"] == 4.9


def test_customer_page_brand_is_placeholder_only(client):
    """顶栏只放占位，真实值来自 /meta。"""
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert 'id="brandName"' in html, "顶栏店名节点丢了，applyBrand() 会静默失效"
    assert 'id="brandMeta"' in html, "顶栏副行节点丢了，评分 / 标签无处渲染"
    assert "旗舰店" not in html


def test_store_name_literal_lives_in_exactly_one_place():
    """首屏占位的店名只能有一份：index.html 的 #brandName。

    标签页标题、顶栏文字、JS 里的兜底值都从这份占位派生（或来自 /meta）。
    以前 app.js 还自带一份、两个页面的 <title> 里也各有一份，换品牌时总漏改一处。
    """
    hits = {p.name: p.read_text(encoding="utf-8").count(DEFAULT_NAME)
            for p in sorted(WEB.glob("*.html")) + sorted(WEB.glob("*.js"))}
    assert sum(hits.values()) == 1, f"店名占位应只有一处，实际分布：{hits}"
    assert hits.get("index.html") == 1, f"那份占位应该在 index.html 的 #brandName 里：{hits}"


@pytest.mark.parametrize("stars", ["五星", None, 5.5, 6, -1, "abc"])
def test_meta_refuses_stars_that_are_not_a_valid_number(app, monkeypatch, stars):
    """stars 不是 0–5 的整数就报错，别把可疑值发给前端。

    前端拿到非数字会渲染成「0 颗实心星」，但评分那半行还在，
    顶栏就成了「4.9 分 + ☆☆☆☆☆」。契约错误在这里拦下（500 + 日志），
    前端 catch 后只留占位店名，页面依然完整。
    """
    from fastapi.testclient import TestClient

    from app.services import shop as shop_svc

    bad = shop_svc.ShopIdentity(name="Aurora Home", rating=4.9, stars=stars, badge="", source="db")
    monkeypatch.setattr(shop_svc, "load", lambda db: bad)
    # 响应校验失败会被 ServerErrorMiddleware 记日志后重新抛出（线上客户端拿到的就是 500），
    # 测试里要读响应体就得关掉 raise_server_exceptions；app 已经由 session 夹具启动过，不必再进 lifespan
    c = TestClient(app, raise_server_exceptions=False)
    r = c.get("/meta")
    assert r.status_code == 500
    assert r.json()["code"] == "INTERNAL_ERROR"
    # 兜底 500 必须带上追踪号：用户报障时只有这串能对上日志
    assert r.json()["trace_id"]
