"""商品目录：把 `product_profile` 转成客户页可以直接渲染的卡片。

客户页右栏原来是**前端写死 4 个商品**，和配置中心的 13 条是两份数据：配置里改价、
上新，客户看到的还是旧价格、旧列表；更麻烦的是 `/shop/cart`、`/shop/favorite`
只存 `product_id`，前端用写死的映射反查，查不到就 `filter(Boolean)` **静默丢掉**——
商品确实在购物车里，界面却是空的，合计金额也不算它。

所以目录只有一个来源：配置中心的商品档案。前端拿到的 `id` 就是 `product_profile.code`
（与订单、购物车口径一致），不再有第二份清单。

图片同理：库里 `media_assets` 的 URL 是人工填的，早期全指向 `/static/products/x-1.jpg`
（实际文件在 `/app/static/products/x.jpg`），点开 404，而且这些 URL 还会被
`config_sync.product_text()` 写进知识库念给客户。这里按**文件名**去静态目录核一遍，
只有真的存在才下发；没有就让前端用首字占位，宁可不显示图，也不发死链。
"""
from __future__ import annotations

import re
from pathlib import Path

from app.db.models import ProductProfile

# web/ 由 FastAPI 挂在 /app，所以磁盘上的 web/static/products/x.jpg 对应 /app/static/products/x.jpg
STATIC_DIR = Path(__file__).resolve().parents[2] / "web" / "static" / "products"
URL_PREFIX = "/app/static/products/"

# 只认目录内的常见图片名：URL 可能是运营随手粘的，不能被 ../ 带出静态目录
_SAFE_NAME = re.compile(r"^[\w.-]+\.(?:jpg|jpeg|png|webp)$", re.IGNORECASE)


def _exists(name: str) -> bool:
    return bool(_SAFE_NAME.match(name)) and (STATIC_DIR / name).is_file()


def resolve_image(code: str, assets: list | None) -> str:
    """返回可访问的主图 URL；找不到文件返回空串（前端用首字占位）。

    先按 `media_assets` 里的文件名核对，再尝试 `<code>.jpg`——这样即使档案里
    写的是旧的 `/static/products/x-1.jpg`，只要目录里有同名文件也不会 404。
    """
    for a in assets or []:
        if not isinstance(a, dict):
            continue
        url = str(a.get("url") or "").strip()
        if not url:
            continue
        name = Path(url.split("?")[0]).name
        if _exists(name):
            return URL_PREFIX + name
    fallback = f"{code}.jpg"
    return URL_PREFIX + fallback if _exists(fallback) else ""


def as_card(p: ProductProfile) -> dict:
    """一条商品档案 → 客户页卡片。字段名对齐前端，避免前端再自己做一遍映射。"""
    points = [str(x) for x in (p.selling_points or []) if str(x).strip()]
    return {
        "id": p.code,
        "name": p.name,
        "price": p.price or 0.0,
        "img": resolve_image(p.code, p.media_assets),
        "status": p.status,
        "category": p.category or "",
        "point": points[0] if points else "",
        # 点「问问」发出去的话术：带上商品名才能检索到对应档案（chunk 前缀就是商品名）
        "ask": f"{p.name}的参数和卖点",
    }


def list_cards(db) -> list[dict]:
    """客户页商品目录。草稿不上架，客户不该看到。"""
    rows = (db.query(ProductProfile)
            .filter(ProductProfile.status != "draft")
            .order_by(ProductProfile.id).all())
    return [as_card(p) for p in rows]
