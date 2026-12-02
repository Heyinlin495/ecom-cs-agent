"""店铺信息的读取与保存：数据库覆盖值优先，没有就用 `.env`。

- `load()` 是唯一出口：`/meta`（客户页）与 `/cfg/shop`（配置中心）都走它，
  所以两边看到的店名 / 评分 / 星数永远一致。
- 评分的解析在 `app/core/shop.py`，这里只负责「从哪取值」。
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core import shop as rules
from app.core.config import settings
from app.db.models import ShopProfile

ROW_ID = 1          # 单行表：始终改这一行


@dataclass(frozen=True)
class ShopIdentity:
    name: str
    rating: float | None      # 已归一化：一位小数 / None
    stars: int                # 实心星数量，前端直接用，不再自己四舍五入
    badge: str
    source: str               # db=配置中心保存过；env=.env 默认值

    def as_meta(self) -> dict:
        return {"shop": self.name, "rating": self.rating, "stars": self.stars, "badge": self.badge}


def from_env() -> ShopIdentity:
    rating = rules.parse_rating(settings.shop_rating)
    return ShopIdentity(
        name=settings.shop_name or rules.DEFAULT_NAME,
        rating=rating,
        stars=rules.stars_of(rating),
        badge=(settings.shop_badge or "").strip(),
        source="env",
    )


def load(db: Session) -> ShopIdentity:
    row = db.get(ShopProfile, ROW_ID)
    if row is None:
        return from_env()
    rating = rules.parse_rating(row.rating)
    return ShopIdentity(name=row.name, rating=rating, stars=rules.stars_of(rating),
                        badge=row.badge or "", source="db")


def save(db: Session, *, name: str, rating: float | None, badge: str) -> ShopIdentity:
    """写入 / 覆盖。rating 必须已经过 `rules.parse_rating` 归一化。"""
    row = db.get(ShopProfile, ROW_ID)
    if row is None:
        db.add(ShopProfile(id=ROW_ID, name=name, rating=rating, badge=badge))
    else:
        row.name, row.rating, row.badge = name, rating, badge
    db.commit()
    return load(db)


def reset(db: Session) -> ShopIdentity:
    """删掉覆盖行 → 回到 `.env` 默认值。"""
    row = db.get(ShopProfile, ROW_ID)
    if row is not None:
        db.delete(row)
        db.commit()
    return load(db)
