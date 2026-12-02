"""message.sources: 回答引用来源（轻量 JSON）

前端要显示「参考来源 1 商品档案 · 2 常见问题」，并且要在刷新/轮询后还在。
只塞进 `trace` 不够：`/session` 默认 defer 掉 trace（每轮 6 秒轮询不想读大 JSON），
刷新后来源条就没了。

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-30 23:40:00.000000+08:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0004'
down_revision: str | None = '0003'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 可空：用户消息、人工客服消息本来就没有来源
    op.add_column('message', sa.Column('sources', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('message') as b:
        b.drop_column('sources')
