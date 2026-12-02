"""message.fault: 标记「故障兜底回答」，trace_id 改为每条回答都写

0005 时 `trace_id` 只有故障回答才有值，所以「非空」本身就能当故障标记。
现在为了支持「正常回答点👎也能报障」，`trace_id` 改成全量写，故障标记必须单独成列，
否则前端分不清「这条要不要默认把追踪号亮出来」。

历史数据：0005 期间写进去的 `trace_id` 全部是故障回答，直接置 `fault = 1`。

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-01 00:15:00.000000+08:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0006'
down_revision: str | None = '0005'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column('message', sa.Column('fault', sa.Boolean(), nullable=False,
                                       server_default=sa.text('0')))
    # 0005 语义下 trace_id 非空 == 故障兜底，历史行补上标记
    op.execute("UPDATE message SET fault = 1 WHERE trace_id IS NOT NULL")


def downgrade() -> None:
    with op.batch_alter_table('message') as b:
        b.drop_column('fault')
