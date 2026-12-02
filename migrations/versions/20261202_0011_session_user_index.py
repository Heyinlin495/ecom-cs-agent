"""session 加 (user_id, deleted_at) 复合索引：历史会话列表不再全表扫

`GET /sessions` 的过滤条件恒为 `user_id = ? AND deleted_at IS NULL`，还带一个
`COUNT(*)`；`DELETE /sessions` 与跟单的 `_session_for()` 用的是同一组条件。
此前 session 表只有 `ix_session_status`，这三处都是全表扫描 —— 会话表到几万行后，
客户每次打开「历史会话」都要等一次顺序扫描，跟单每命中一单还要再来一次。

用 IF NOT EXISTS：老库若已由 init_db 的补索引逻辑建过，这里直接跳过（幂等）。

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-02 20:40:00.000000+08:00
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = '0011'
down_revision: str | None = '0010'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE INDEX IF NOT EXISTS ix_session_user_deleted ON session (user_id, deleted_at)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_session_user_deleted")
