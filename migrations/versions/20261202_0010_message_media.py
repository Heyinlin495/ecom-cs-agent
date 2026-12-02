"""message.media_url

客户在输入区用「相册 / 拍摄」发来的图片，落库只存本服务上传接口发的 URL
（`/uploads/<32位hex>.<jpg|png|webp>`），不存 base64、不存外链。

为什么不塞进 content：
- content 会进 LLM 上下文、会被 strip_markdown 与脱敏处理，URL 混进去模型会当正文复述；
- content 决定气泡文案，有图无字的消息不该显示一串地址。

只加一列，SQLite 的 ALTER TABLE ADD COLUMN 即可，不需要重建表。
用 inspect 判存在：老库可能已由 init_db 的补列逻辑加过。

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-02 03:10:00.000000+08:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0010'
down_revision: str | None = '0009'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns(table: str) -> set[str]:
    insp = sa.inspect(op.get_bind())
    return {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    if "media_url" not in _columns("message"):
        op.add_column("message", sa.Column("media_url", sa.String(length=255), nullable=True))


def downgrade() -> None:
    if "media_url" in _columns("message"):
        op.drop_column("message", "media_url")
