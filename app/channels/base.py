"""
【第 1 层 用户端层】统一消息格式与渠道抽象。
所有渠道（Web / 小程序 / 电话）的消息先转换为 UnifiedMessage，再交给调度层。
新增渠道：继承 BaseChannel 并在 CHANNELS 中注册。
"""
from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class UnifiedMessage:
    message_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    channel: str = "web"                 # web | miniapp | voice
    channel_user_id: str = ""            # 渠道侧用户标识
    user_id: int | None = None           # 系统用户 id（登录后）
    msg_type: str = "text"               # text | audio
    content: str = ""                    # 文本内容（audio 时为 ASR 结果）
    raw: dict = field(default_factory=dict)  # 渠道原始报文，便于排障
    timestamp: datetime = field(default_factory=datetime.now)

    def to_dict(self) -> dict:
        return {
            "message_id": self.message_id, "channel": self.channel, "channel_user_id": self.channel_user_id,
            "user_id": self.user_id, "msg_type": self.msg_type, "content": self.content,
            "timestamp": self.timestamp.isoformat(),
        }


class BaseChannel(ABC):
    name: str = "base"

    @abstractmethod
    def normalize(self, payload: dict, user_id: int | None, channel_user_id: str) -> UnifiedMessage: ...


class WebChannel(BaseChannel):
    name = "web"

    def normalize(self, payload: dict, user_id, channel_user_id) -> UnifiedMessage:
        return UnifiedMessage(channel="web", channel_user_id=channel_user_id, user_id=user_id,
                              msg_type=payload.get("msg_type", "text"), content=payload.get("content", ""), raw=payload)


class MiniAppChannel(WebChannel):
    name = "miniapp"


class VoiceChannel(BaseChannel):
    """
    电话渠道：语音转文字（ASR）为 Mock，真实接入时替换 ASRProvider 即可。
    payload: {"audio_base64": "...", "text": "若已有转写结果可直接传入"}
    """
    name = "voice"

    def normalize(self, payload: dict, user_id, channel_user_id) -> UnifiedMessage:
        from app.services.factory import get_asr

        hint = payload.get("text", "")
        audio_b64 = payload.get("audio_base64")
        audio = None
        if audio_b64:
            import base64

            from app.core.config import settings

            try:
                # 先按 base64 长度估算解码后大小，超限直接丢弃，避免一次性把大字符串读进内存
                if len(audio_b64) // 4 * 3 > settings.max_audio_bytes:
                    raise ValueError("音频过大")
                audio = base64.b64decode(audio_b64, validate=True)
                if len(audio) > settings.max_audio_bytes:
                    audio = None
            except Exception:  # noqa: BLE001
                audio = None
        text = get_asr().transcribe(audio, hint_text=hint) if (audio or not hint) else hint
        return UnifiedMessage(channel="voice", channel_user_id=channel_user_id, user_id=user_id,
                              msg_type="audio", content=text, raw={"has_audio": bool(audio)})


CHANNELS: dict[str, BaseChannel] = {c.name: c for c in (WebChannel(), MiniAppChannel(), VoiceChannel())}


def get_channel(name: str) -> BaseChannel:
    ch = CHANNELS.get(name)
    if not ch:
        raise ValueError(f"未知渠道: {name}，可选 {list(CHANNELS)}")
    return ch
