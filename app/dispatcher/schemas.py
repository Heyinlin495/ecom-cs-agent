"""API 请求/响应模型（Swagger 文档由这些模型自动生成）。"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.core.config import settings
from app.core.media import is_allowed_image_url


class ChatRequest(BaseModel):
    content: str = Field(default="", max_length=settings.max_message_chars, description="用户消息")
    channel: Literal["web", "miniapp", "voice"] = Field(default="web", description="渠道：web | miniapp | voice")
    channel_user_id: str = Field(default="", max_length=64, description="渠道侧用户标识，用于绑定会话")
    session_id: str | None = Field(default=None, max_length=32, description="为空则创建新会话")
    stream: bool = Field(default=True, description="是否流式(SSE)输出")
    msg_type: Literal["text", "audio"] = Field(default="text", description="text | audio")
    # 客户随消息发来的图片 URL（先调 /upload/image 换回来）。只认本服务生成的地址：
    # 传外链或 javascript: 一律拒绝 —— 前端会把它塞进 <img src>，等于给自己开 XSS 口子。
    image_url: str | None = Field(default=None, max_length=255,
                                  description="图片地址，由 /upload/image 返回")
    audio_base64: str | None = Field(default=None, max_length=settings.max_audio_bytes * 2,
                                     description="电话渠道音频 base64（Mock ASR）")
    confirm_write: bool = Field(default=False, description="已废弃：服务端不再信任该字段，请改用 confirm_token")
    confirm_token: str | None = Field(default=None, max_length=256,
                                      description="写操作二次确认票据，由服务端在上一次响应中下发")
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("image_url")
    @classmethod
    def _check_image_url(cls, v: str | None) -> str | None:
        if v and not is_allowed_image_url(v):
            raise ValueError("图片地址无效，请重新上传")
        return v or None


class SourceItem(BaseModel):
    index: int
    title: str
    source: str


class ToolCallItem(BaseModel):
    name: str
    arguments: dict
    success: bool


class ChatResponse(BaseModel):
    session_id: str
    message_id: int
    answer: str
    intent: str | None = None
    confidence: float | None = None
    route: str | None = None
    sources: list[SourceItem] = []
    tool_calls: list[ToolCallItem] = []
    ticket_id: int | None = None
    trace: list[dict] = []


class SessionHistoryResponse(BaseModel):
    session_id: str
    status: str
    messages: list[dict]
    active_ticket_id: int | None = None


class KnowledgeUploadResponse(BaseModel):
    doc_id: int
    title: str
    collection: str
    chunk_count: int


class TicketCreate(BaseModel):
    # 长度上限：工单标题/描述会原样进客服列表与详情页，超长文本既撑爆 UI 也白白占库
    session_id: str = Field(max_length=32)
    subject: str = Field(max_length=200)
    description: str = Field(default="", max_length=2000)
    priority: str = Field(default="normal", max_length=16)


class TicketAction(BaseModel):
    action: str = Field(default="", max_length=16,
                        description="assign|transfer|reply|submit|confirm|reject|close|reopen；子路径接口可不填")
    operator_id: str = Field(default="agent", max_length=32)
    assignee_id: int | None = None
    content: str = Field(default="", max_length=2000)


class FeedbackRequest(BaseModel):
    session_id: str = Field(max_length=32)
    rating: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=500)
    message_id: int | None = None
    ticket_id: int | None = None


class LoginRequest(BaseModel):
    # 限制长度：超长密码会让 PBKDF2 变成一次廉价的 CPU DoS
    username: str = Field(max_length=64)
    password: str = Field(max_length=128)
    # 令牌写到哪个 Cookie：客户聊天端 / 客服工作台各用各的，同源演示时互不覆盖
    scope: Literal["web", "agent"] = Field(default="web", description="web=客户聊天端，agent=客服工作台")
