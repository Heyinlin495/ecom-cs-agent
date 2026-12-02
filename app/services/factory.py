"""按 BIZ_MODE 选择业务实现。接真实 API 时在此增加 Real*Service 分支即可。"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.config import settings
from app.services.base import ASRProvider, LogisticsService, OrderService, RefundService, TTSProvider
from app.services.mock_impl import MockASR, MockLogisticsService, MockOrderService, MockRefundService, MockTTS


def get_order_service(db: Session) -> OrderService:
    return MockOrderService(db)


def get_logistics_service(db: Session) -> LogisticsService:
    return MockLogisticsService(db)


def get_refund_service(db: Session) -> RefundService:
    return MockRefundService(db)


def get_asr() -> ASRProvider:
    return MockASR()


def get_tts() -> TTSProvider:
    return MockTTS()
