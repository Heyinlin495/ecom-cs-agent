"""message / session 加扫描索引：/metrics 与巡检不再全表扫

`/metrics` 每 15 秒被 Prometheus 抓一次，`snapshot()` 里两条查询没有可用索引：
- `message WHERE fault = 1 AND created_at >= since` —— 故障回答统计
- `session WHERE status IN ('open','human')` —— 未关闭会话数
消息表到几十万行后，每次抓取都是一次全表扫描，和在线咨询抢 IO。

三条索引都用 IF NOT EXISTS：老库若已由 init_db 的补索引逻辑建过，这里直接跳过。

Revision ID: 0008
Revises: fad39050943a
Create Date: 2026-12-02 00:40:00.000000+08:00
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = '0008'
down_revision: str | None = 'fad39050943a'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE INDEX IF NOT EXISTS ix_message_created_at ON message (created_at)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_message_fault_created ON message (fault, created_at)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_session_status ON session (status)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_session_status")
    op.execute("DROP INDEX IF EXISTS ix_message_fault_created")
    op.execute("DROP INDEX IF EXISTS ix_message_created_at")
