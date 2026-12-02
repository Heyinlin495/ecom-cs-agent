"""message.trace_id: 故障兜底回答的追踪号

用户看到「系统繁忙」「查询业务数据时遇到了问题」这类兜底文案时，需要能报出一串
追踪号让客服去日志里定位。SSE 的 error 事件已经带了 trace_id，但它只在当下那一屏
有效 —— 消息落库时不存，刷新/轮询重建历史后就没了。

只有服务端出错、被迫给兜底文案的消息才写这个字段，正常回答为 NULL。

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-30 23:58:00.000000+08:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0005'
down_revision: str | None = '0004'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column('message', sa.Column('trace_id', sa.String(32), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('message') as b:
        b.drop_column('trace_id')
