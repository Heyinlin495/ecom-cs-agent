"""Alembic 运行环境。

两个关键决定：
1. **数据库地址只认 `.env`**（`settings.db_url_resolved`）。alembic.ini 里不写 url，
   否则一份配置在 ini、一份在 .env，改的时候必有一处被漏掉。
2. SQLite 走 `render_as_batch=True`。SQLite 不支持多数 ALTER TABLE，batch 模式会
   "建新表 -> 拷数据 -> 换名"，让以后加字段/改约束在开发库上也能直接 upgrade。
"""
from __future__ import annotations

import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.config import settings  # noqa: E402
from app.db.models import Base  # noqa: E402

config = context.config
if config.config_file_name:
    fileConfig(config.config_file_name)

# 允许调用方显式覆盖（测试里指向临时库）；平时为空，走 .env
db_url = config.get_main_option("sqlalchemy.url") or settings.db_url_resolved
# set_main_option 走 configparser，% 需要转义（MySQL 密码里常见）
config.set_main_option("sqlalchemy.url", db_url.replace("%", "%%"))
target_metadata = Base.metadata
_is_sqlite = db_url.startswith("sqlite")


def run_migrations_offline() -> None:
    """生成 SQL 脚本（alembic upgrade head --sql），不连库。"""
    context.configure(
        url=db_url,
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
        render_as_batch=_is_sqlite,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            render_as_batch=_is_sqlite,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
