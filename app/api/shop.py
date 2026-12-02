"""店铺侧接口：商品目录 / 关注 / 购物车 / 浏览记录（客户页右栏用，按账号持久化）。"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.clock import now_app
from app.core.auth import get_current_user
from app.core.exceptions import NotFoundError
from app.db.base import get_db
from app.db.models import BrowseLog, CartItem, Favorite, ProductProfile, User
from app.services import catalog

router = APIRouter(prefix="/shop", tags=["店铺"])


class ProductBody(BaseModel):
    product_id: str = Field(min_length=1, max_length=32,
                            description="商品 id，即 product_profile.code（如 humidifier / drone）")


class FavoriteBody(ProductBody):    on: bool = True


class CartBody(ProductBody):
    delta: int = Field(default=1, ge=-99, le=99, description="+1 加购 / -1 减购；减到 0 自动移除")


def _ensure_product(db: Session, product_id: str) -> None:
    """写购物车 / 收藏前确认商品真的存在。

    以前这里不限 id：拼错一个字母也能写进库，客户页反查不到就 `filter(Boolean)`
    静默丢掉——商品在车里但界面空的，还删不掉。
    """
    row = (db.query(ProductProfile.status)
           .filter(ProductProfile.code == product_id).first())
    if not row or row[0] == "draft":
        raise NotFoundError(f"商品不存在：{product_id}")


def _state(db: Session, user_id: int) -> dict:
    favs = (db.query(Favorite).filter(Favorite.user_id == user_id)
            .order_by(Favorite.id.desc()).all())
    cart = db.query(CartItem).filter(CartItem.user_id == user_id).order_by(CartItem.id).all()
    browse = (db.query(BrowseLog).filter(BrowseLog.user_id == user_id)
              .order_by(BrowseLog.viewed_at.desc()).limit(8).all())
    return {
        "favorites": [f.product_id for f in favs],
        "cart": {c.product_id: c.quantity for c in cart if c.quantity > 0},
        "browse": [b.product_id for b in browse],
    }


@router.get("/products", summary="客户页商品目录（公开）")
def shop_products(db: Session = Depends(get_db)) -> list[dict]:
    """配置中心是唯一数据源，客户页不再自己写死一份商品清单。

    不需要登录：未登录的访客也看得到在售商品，登录后购物车才落到自己账号上。
    草稿不返回（还没上架）；已下架的要返回——老购物车里可能还留着它。
    """
    return catalog.list_cards(db)


@router.get("/state", summary="当前用户的关注 / 购物车 / 浏览记录")
def shop_state(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return _state(db, user.id)


@router.post("/favorite", summary="关注 / 取消关注")
def set_favorite(body: FavoriteBody, db: Session = Depends(get_db),
                 user: User = Depends(get_current_user)):
    _ensure_product(db, body.product_id)
    row = (db.query(Favorite)
           .filter(Favorite.user_id == user.id, Favorite.product_id == body.product_id).first())
    if body.on and not row:
        db.add(Favorite(user_id=user.id, product_id=body.product_id))
    elif not body.on and row:
        db.delete(row)
    db.commit()
    return _state(db, user.id)


@router.post("/cart", summary="加入 / 减少购物车")
def change_cart(body: CartBody, db: Session = Depends(get_db),
                user: User = Depends(get_current_user)):
    _ensure_product(db, body.product_id)
    row = (db.query(CartItem)
           .filter(CartItem.user_id == user.id, CartItem.product_id == body.product_id).first())
    if not row:
        if body.delta > 0:
            db.add(CartItem(user_id=user.id, product_id=body.product_id, quantity=body.delta))
    else:
        row.quantity = max(0, row.quantity + body.delta)
        if row.quantity == 0:
            db.delete(row)
    db.commit()
    return _state(db, user.id)


@router.post("/browse", summary="记录一次浏览")
def log_browse(body: ProductBody, db: Session = Depends(get_db),
               user: User = Depends(get_current_user)):
    _ensure_product(db, body.product_id)
    row = (db.query(BrowseLog)
           .filter(BrowseLog.user_id == user.id, BrowseLog.product_id == body.product_id).first())
    if row:
        row.viewed_at = now_app()
    else:
        db.add(BrowseLog(user_id=user.id, product_id=body.product_id))
    db.commit()
    return _state(db, user.id)
