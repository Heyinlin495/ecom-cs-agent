"""session soft delete

Revision ID: fad39050943a
Revises: 0007
Create Date: 2026-12-01 19:05:33.486842+08:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = 'fad39050943a'
down_revision: str | None = '0007'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 只加这一列。autogenerate 顺带生成的 refund 索引 -> 唯一约束是模型与库的历史写法差异
    # （uq_refund_order 在库里是 unique index，模型写成 UniqueConstraint），跟本次需求无关，
    # 在 SQLite 上还会触发整表重建，风险远大于收益 —— 已手工剔除。
    #
    # 幂等：开发/演示库由 init_db 的 create_all + _ensure_columns 先补了这一列，
    # 版本号还停在 0007；这里再加一次会撞 "duplicate column"。先看 PRAGMA 再决定。
    cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("session")}
    if "deleted_at" not in cols:
        with op.batch_alter_table("session", schema=None) as batch_op:
            batch_op.add_column(sa.Column("deleted_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("session")}
    if "deleted_at" in cols:
        with op.batch_alter_table("session", schema=None) as batch_op:
            batch_op.drop_column("deleted_at")
