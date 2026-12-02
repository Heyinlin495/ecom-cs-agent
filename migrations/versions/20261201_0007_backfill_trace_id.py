"""回填历史消息的 trace_id（从 trace JSON 里取）

0005 之前的 assistant 消息没有 trace_id 列，但 `_finalize` 从第一天起就把 trace_id
写在 `message.trace` JSON 里（`{"trace_id": "...", "steps": [...]}`）。不回填的话，
用户对历史回答点👎时前端拿不到号 —— 日志里明明能定位，却让用户报不出来。

**只回填 trace_id，不要顺手用 `trace_id IS NOT NULL` 去推 fault**：
0005 之后 trace_id 才「只有故障回答有值」，而 0005 之前每条回答的 trace JSON 都带号。
拿非空当故障标记，会把所有历史正常回答都标成 fault=1，前端会给它们默认亮出追踪号。

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-01 00:22:00.000000+08:00
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = '0007'
down_revision: str | None = '0006'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    # SQLite 与 MySQL 的 JSON 取值函数不同名，表达式没法共用
    if dialect == "sqlite":
        expr = "json_extract(trace, '$.trace_id')"
        valid = "json_valid(trace)"
    else:
        expr = "JSON_UNQUOTE(JSON_EXTRACT(trace, '$.trace_id'))"
        valid = "JSON_VALID(trace)"

    # 只补空列：已经写好的不覆盖（0005 之后写入的行值来自同一处，覆盖也无意义）
    # `-` 是图外调用的占位值，不是真追踪号，别回填进去
    op.execute(
        f"UPDATE message SET trace_id = {expr} "
        f"WHERE role = 'assistant' AND trace_id IS NULL AND trace IS NOT NULL "
        f"AND {valid} AND {expr} IS NOT NULL AND {expr} <> '-'"
    )


def downgrade() -> None:
    # 回填是纯增益：号本来就在 trace JSON 里，清掉反而让历史回答再次报不出障。
    pass
