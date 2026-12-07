"""会话排序键 + 归档扫描索引

两个独立的性能修正，放同一个 revision 是因为都只改索引/加一列，回滚代价一样小：

1. `session.last_message_id`：历史会话列表原来按
   `ORDER BY (SELECT MAX(id) FROM message WHERE session_id = session.id) DESC` 排，
   每个候选会话各算一次相关子查询，排序键是算出来的、走不了任何索引。几千个会话时
   打开「历史会话」就是肉眼可见地慢。改成冗余列 + `Message` 的 after_insert 事件维护
   （见 app/db/models.py 末尾），排序直接走 `ix_session_user_last`。

2. `intent_log.created_at` / `tool_call_log.created_at` 补索引：归档任务按
   `created_at < cutoff` 删冷数据，这两张表只增不减，缺索引就是每天全表扫。

幂等：列用 inspect 判断后再加；索引一律 IF NOT EXISTS（老库可能已被 init_db 补过）。

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-07 23:50:00.000000+08:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0012'
down_revision: str | None = '0011'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    cols = {c["name"] for c in sa.inspect(bind).get_columns("session")}

    if "last_message_id" not in cols:
        op.add_column("session", sa.Column("last_message_id", sa.Integer(), nullable=True))
        # 只在刚加列时回填一次：用该会话现有消息里的最大 id。
        # 放在 IS NULL 条件外是刻意的 —— 真正没有消息的会话这一列会一直是 NULL，
        # 每次 upgrade 都去扫它们没有意义。
        bind.execute(sa.text(
            "UPDATE session SET last_message_id = "
            "(SELECT MAX(id) FROM message WHERE message.session_id = session.id)"
        ))

    op.execute("CREATE INDEX IF NOT EXISTS ix_session_user_last "
               "ON session (user_id, deleted_at, last_message_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_intent_log_created_at "
               "ON intent_log (created_at)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_tool_call_log_created_at "
               "ON tool_call_log (created_at)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_message_created_session "
               "ON message (created_at, session_id)")


def downgrade() -> None:
    # 只删索引，不删列：SQLite 删列要整表重建（message 有外键指向 session），
    # 重建期间一旦中断就是半张表。列留着不影响旧代码（SELECT 都指定列名），
    # 而且降级到 base 时 drop_table 会连同它一起清掉。
    op.execute("DROP INDEX IF EXISTS ix_message_created_session")
    op.execute("DROP INDEX IF EXISTS ix_tool_call_log_created_at")
    op.execute("DROP INDEX IF EXISTS ix_intent_log_created_at")
    op.execute("DROP INDEX IF EXISTS ix_session_user_last")
