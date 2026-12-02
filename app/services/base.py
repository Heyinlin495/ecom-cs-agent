"""
业务系统抽象接口。工具层通过这些接口获取数据，不直接依赖 Mock 或真实 API。
接入真实业务系统时：实现这些接口的新类，并在 factory.py 中按 BIZ_MODE 选择。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class OrderService(ABC):
    @abstractmethod
    def get_order(self, user_id: int, order_id: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def list_orders(self, user_id: int, limit: int = 50) -> list[dict[str, Any]]: ...


class LogisticsService(ABC):
    @abstractmethod
    def get_logistics(self, user_id: int, order_id: str) -> dict[str, Any] | None: ...


class RefundService(ABC):
    @abstractmethod
    def get_refund_progress(self, user_id: int, order_id: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def apply_refund(self, user_id: int, order_id: str, reason: str) -> dict[str, Any]: ...


class ASRProvider(ABC):
    """语音转文字接口（电话渠道）。Mock 实现直接返回附带的文本。"""

    @abstractmethod
    def transcribe(self, audio: bytes | None, hint_text: str = "") -> str: ...


class TTSProvider(ABC):
    @abstractmethod
    def synthesize(self, text: str) -> bytes: ...
