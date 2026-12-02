"""预置知识入库：python scripts/init_knowledge.py（幂等：已存在的文件跳过）"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy.orm import Session  # noqa: E402

from app.db.base import SessionLocal  # noqa: E402
from app.db.init_db import init_db  # noqa: E402
from app.db.models import KnowledgeDoc  # noqa: E402
from app.knowledge.service import ingest_file  # noqa: E402

SEED_DIR = Path(__file__).parent / "seed_knowledge"
FILES = {"faq.txt": "faq", "promotion.txt": "faq", "products.txt": "product"}


def main() -> None:
    init_db()
    with SessionLocal() as db:
        for name, collection in FILES.items():
            exists = db.query(KnowledgeDoc).filter(KnowledgeDoc.file_name == name, KnowledgeDoc.status == "active").first()
            if exists:
                print(f"跳过（已存在）：{name}")
                continue
            doc = ingest_file(db, SEED_DIR / name, collection, source="seed")
            print(f"已入库：{name} -> {collection} ({doc.chunk_count} chunks)")


if __name__ == "__main__":
    main()
