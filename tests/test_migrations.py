"""迁移守卫：Alembic 脚本必须和 ORM 模型保持一致。

以前加字段靠 `init_db._ensure_columns()` 手写 ALTER，只补过 token_version。
漏改一次，SQLite 开发库能跑、MySQL 生产库少一列，而且要到线上报错才发现。
这里把"迁移 == 模型"变成可执行断言：模型加了列却没写迁移，测试直接红。
"""
from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

ROOT = Path(__file__).resolve().parents[1]


def _config(db_path: Path) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    # 显式指定库地址：env.py 优先用这个，否则会落到测试进程的 DATABASE_URL 上
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    return cfg


def test_migration_matches_models(tmp_path):
    """upgrade head 建出来的表结构要与 Base.metadata 完全一致（表、列、索引、唯一约束）。"""
    db = tmp_path / "mig.db"
    command.upgrade(_config(db), "head")

    from app.db.models import Base

    ins = inspect(create_engine(f"sqlite:///{db.as_posix()}"))
    migrated = {t for t in ins.get_table_names() if t != "alembic_version"}
    assert migrated == set(Base.metadata.tables), "迁移与模型表清单不一致"

    for name, table in Base.metadata.tables.items():
        cols = {c["name"] for c in ins.get_columns(name)}
        assert cols == {c.name for c in table.columns}, f"{name} 列不一致，模型改了但没生成迁移"

    # 索引与唯一约束也一起对，避免"列有了但约束没跟上"
    for name, table in Base.metadata.tables.items():
        want_idx = {f"ix_{name}_{c.name}" for c in table.columns if c.index and not c.unique}
        got_idx = {i["name"] for i in ins.get_indexes(name)}
        assert want_idx <= got_idx, f"{name} 缺少索引 {want_idx - got_idx}"


def test_migration_downgrade_then_upgrade(tmp_path):
    """能降到 base 再升回来：downgrade 写错了，回滚就等于删库跑路。"""
    db = tmp_path / "mig2.db"
    cfg = _config(db)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    ins = inspect(create_engine(f"sqlite:///{db.as_posix()}"))
    assert ins.get_table_names() == ["alembic_version"]
    command.upgrade(cfg, "head")
    assert "message" in inspect(create_engine(f"sqlite:///{db.as_posix()}")).get_table_names()


def test_backfill_trace_id_from_trace_json(tmp_path):
    """0007 把历史回答的 trace_id 从 trace JSON 里捞出来，且不据此推断 fault。

    `_finalize` 从第一天就把 trace_id 写进 trace JSON，只是 0005 才有独立列。
    不回填的话，用户对历史回答点👎时前端根本拿不到号。
    同时守住：**不能拿「trace_id 非空」当故障标记** —— 0005 之前每条回答的 trace JSON
    都有号，那样写会把所有历史正常回答标成 fault=1。
    """
    db = tmp_path / "mig3.db"
    cfg = _config(db)
    command.upgrade(cfg, "0006")          # 停在加 fault 列之后、回填之前

    eng = create_engine(f"sqlite:///{db.as_posix()}")
    with eng.begin() as c:
        c.execute(text(
            "INSERT INTO message (session_id, role, content, intent, confidence, trace, trace_id, fault, created_at) VALUES "
            "('s1', 'assistant', '正常回答', '', 0, '{\"trace_id\": \"0123456789ab\", \"steps\": []}', NULL, 0, CURRENT_TIMESTAMP), "
            "('s1', 'assistant', '占位号',   '', 0, '{\"trace_id\": \"-\", \"steps\": []}', NULL, 0, CURRENT_TIMESTAMP), "
            "('s1', 'assistant', '没有号',   '', 0, '{}', NULL, 0, CURRENT_TIMESTAMP), "
            "('s1', 'user',      '用户消息', '', 0, '{}', NULL, 0, CURRENT_TIMESTAMP)"
        ))

    command.upgrade(cfg, "head")

    with eng.connect() as c:
        got = dict(c.execute(text("SELECT content, trace_id FROM message")).all())
        faults = dict(c.execute(text("SELECT content, fault FROM message")).all())

    assert got["正常回答"] == "0123456789ab", "trace JSON 里的号要回填到列上"
    assert got["占位号"] is None, "`-` 是图外调用的占位值，不是真追踪号"
    assert got["没有号"] is None
    assert got["用户消息"] is None, "用户消息不该有追踪号"
    assert not any(faults.values()), "回填 trace_id 绝不能顺手把 fault 置 1"
