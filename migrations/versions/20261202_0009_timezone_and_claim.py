"""user.timezone + session.claim_hash

两件事同批做，省一次 SQLite 整表重建（SQLite 的 ALTER 能力有限，加列虽然轻，
但每次 autogenerate 都会把无关的索引差异带出来，迁移越少越不容易误伤）。

1. `user.timezone`：客户所在时区（IANA 名）。跟单的静默时段与每日上限必须按客户当地
   时间算 —— 跨境客户在美西，按服务器（UTC+8）算「22:00 别打扰」等于白天也在静默、
   深夜照发。存量客户留空，读取时回落 `DEFAULT_USER_TIMEZONE`，跟单扫描时会按
   收货地址自动回填（见 followup._fill_timezones）。

2. `session.claim_hash`：匿名会话的访问凭证 hash。以前 sid 是「拿到就能读、登录还能
   顺走」的裸 token，截图 / 转发 / 日志都会永久泄露整段对话（含地址电话）。
   存量匿名会话这一列为空 —— 校验是 fail-closed 的，它们会要求重新开会话。

两列都用 inspect 判存在再决定是否执行：老库可能已由 init_db 的补列逻辑加过。

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-02 02:05:00.000000+08:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0009'
down_revision: str | None = '0008'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns(table: str) -> set[str]:
    insp = sa.inspect(op.get_bind())
    return {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    if "timezone" not in _columns("user"):
        op.add_column("user", sa.Column("timezone", sa.String(length=64), nullable=False,
                                        server_default=""))
    if "claim_hash" not in _columns("session"):
        op.add_column("session", sa.Column("claim_hash", sa.String(length=64), nullable=False,
                                           server_default=""))


def downgrade() -> None:
    if "claim_hash" in _columns("session"):
        op.drop_column("session", "claim_hash")
    if "timezone" in _columns("user"):
        op.drop_column("user", "timezone")
