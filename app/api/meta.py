"""店铺元信息：前端首屏取一次，用来渲染店铺名、评分标签与货币符号。

公开接口（不需要登录）：未登录的访客也要看到正确币种的价格，
否则会出现「登录前 ¥199、登录后 $199」这种自相矛盾的页面。

店铺名 / 评分 / 标签由 `app/services/shop.py` 统一给出（配置中心保存过就用数据库，
否则用 `.env`），所以客户页与配置中心看到的永远是同一份口径。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core import money
from app.core.config import settings
from app.db.base import get_db
from app.services import asr as asr_svc
from app.services import shop as shop_svc

router = APIRouter(tags=["元信息"])


class MetaOut(BaseModel):
    """`/meta` 的对外契约（响应也走一遍校验，不是只写在文档里）。

    `stars` 限死 0–5 的整数：它是前端唯一直接拿去渲染的数值，一旦不是数字
    （比如以后从某个没校验的地方取值 / 库里塞了字符串），顶栏就会变成
    「4.9 分 + ☆☆☆☆☆」这种自相矛盾的画面。与其悄悄发个可疑值，不如直接 500
    让契约错误在开发阶段就暴露——前端 catch 到失败会退回只显示占位店名，
    客户看到的页面仍然完整，只是少一行评分。

    `5.0` / `"5"` 这类能无损转成整数的照样放行（它们确实是数字），
    `"五星"` / `None` / `5.5` / 越界值一律 500。

    `demo` / `max_chars` 是前端行为开关：演示模式才预填登录账号，
    输入框的 maxlength 与后端 MAX_MESSAGE_CHARS 用同一个数，别让用户打完一大段才知道超限。

    `voice` 决定客户页显不显示麦克风：后端没有真实 ASR（mock 模式 / 没配 key）时一律 false。
    按钮能不能用只认这一个字段，前端不自己猜——转出来全是同一句固定话术的"语音输入"
    比没有更糟（2026-11 就是这么撤掉的）。`voice_seconds` 是录音时长上限，跟着配置走。
    """

    shop: str
    rating: float | None
    stars: int = Field(ge=0, le=5)
    badge: str
    currency: str
    symbol: str
    demo: bool
    max_chars: int = Field(ge=1, le=100000)
    voice: bool = False
    voice_seconds: int = Field(default=60, ge=5, le=120)


@router.get("/meta", response_model=MetaOut, summary="店铺身份与计价币种")
def get_meta(db: Session = Depends(get_db)) -> dict:
    try:
        identity = shop_svc.load(db)
    except Exception:  # noqa: BLE001
        # 库不可用时页面仍然要能渲染：退回 .env 默认值，别让首页跟着 500
        identity = shop_svc.from_env()
    return {**identity.as_meta(), "currency": money.code(), "symbol": money.symbol(),
            "demo": settings.demo_mode, "max_chars": settings.max_message_chars,
            "voice": asr_svc.enabled(), "voice_seconds": settings.asr_max_seconds}
