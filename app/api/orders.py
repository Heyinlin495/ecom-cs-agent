"""订单接口：当前登录用户的订单（客户页右栏「我的订单」使用）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.db.base import get_db
from app.db.models import User
from app.services.factory import get_order_service

router = APIRouter(prefix="/orders", tags=["订单"])


@router.get("", summary="我的订单（需登录）")
def my_orders(limit: int = 50, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return get_order_service(db).list_orders(user.id, limit=max(1, min(limit, 100)))
