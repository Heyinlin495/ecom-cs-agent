"""
知识库服务：文档入库、删除、列表、历史对话沉淀。
入库流程：解析 -> 切分 -> 向量化 -> 写入 Chroma -> 登记 knowledge_doc。
"""
from __future__ import annotations

import hashlib
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logger import get_logger
from app.core.clock import now_app
from app.db.models import KnowledgeDoc
from app.knowledge.loader import load_text, load_text_from_bytes
from app.knowledge.splitter import split_faq_text, split_product_text, split_text
from app.knowledge.vector_store import get_vector_store

log = get_logger("knowledge")


def _hash(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def ingest_text(db: Session, title: str, text: str, collection: str, *,
                source: str = "upload", file_name: str = "", file_type: str = "",
                created_by: str = "system") -> KnowledgeDoc:
    """把一段文本切分并向量化入库。返回 knowledge_doc 记录。"""
    if collection == "faq":
        chunks = split_faq_text(text)
    elif collection == "product":
        chunks = split_product_text(text)
    else:
        chunks = split_text(text)
    chunks = chunks or [text]

    # 幂等：同一集合内内容完全相同的文档不再重复入库。
    # 否则重复上传同一份文件会让同一段知识在检索结果里出现多次，挤掉真正相关的内容。
    content_hash = _hash(text)
    existed = (db.query(KnowledgeDoc)
               .filter(KnowledgeDoc.collection == collection,
                       KnowledgeDoc.content_hash == content_hash,
                       KnowledgeDoc.status == "active")
               .first())
    if existed:
        # 不做 rollback：此处还没有写入，回滚会连带丢弃调用方未提交的改动
        log.info("知识已存在，跳过重复入库 doc_id=%s collection=%s", existed.id, collection)
        return existed

    doc = KnowledgeDoc(
        title=title, collection=collection, source=source, file_name=file_name,
        file_type=file_type, chunk_count=len(chunks), content_hash=content_hash,
        created_by=created_by,
    )
    db.add(doc)
    db.flush()  # 取 doc.id 作为向量 metadata 中的 doc_id
    ids = [f"{collection}-{doc.id}-{i}" for i in range(len(chunks))]
    metas = [{"doc_id": doc.id, "title": title, "chunk_index": i, "source": source} for i in range(len(chunks))]
    get_vector_store().add(collection, ids, chunks, metas)
    db.commit()
    db.refresh(doc)
    log.info("知识入库 doc_id=%s collection=%s chunks=%d", doc.id, collection, len(chunks))
    return doc


def ingest_file(db: Session, path, collection: str, *, title: str | None = None,
                source: str = "upload", created_by: str = "system") -> KnowledgeDoc:
    from pathlib import Path

    p = Path(path)
    text = load_text(p)
    return ingest_text(db, title or p.stem, text, collection, source=source,
                       file_name=p.name, file_type=p.suffix.lstrip("."), created_by=created_by)


def ingest_upload(db: Session, data: bytes, file_name: str, collection: str, *,
                  title: str | None = None, created_by: str = "user") -> KnowledgeDoc:
    from pathlib import Path

    p = Path(Path(file_name).name or "untitled.txt")   # 只取文件名，防止 ../ 路径穿越
    # 保留原始文件（加时间戳前缀，避免同名覆盖）
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    (settings.upload_dir / f"{now_app():%Y%m%d%H%M%S}_{p.name}").write_bytes(data)
    text = load_text_from_bytes(data, file_name)
    return ingest_text(db, title or p.stem, text, collection, source="upload",
                       file_name=p.name, file_type=p.suffix.lstrip("."), created_by=created_by)


def delete_doc(db: Session, doc_id: int) -> None:
    doc = db.get(KnowledgeDoc, doc_id)
    if not doc or doc.status == "deleted":
        return
    get_vector_store().delete_by_doc(doc.collection, doc.id)
    doc.status = "deleted"
    db.commit()


def list_docs(db: Session, collection: str | None = None) -> list[KnowledgeDoc]:
    q = db.query(KnowledgeDoc).filter(KnowledgeDoc.status == "active")
    if collection:
        q = q.filter(KnowledgeDoc.collection == collection)
    return q.order_by(KnowledgeDoc.id.desc()).all()


def deposit_chat(db: Session, question: str, answer: str, *, title: str | None = None) -> KnowledgeDoc | None:
    """
    历史对话沉淀：把高质量问答（点赞 / 人工审核通过）写入 history 集合。
    写入前做脱敏，避免把用户手机号、地址等写入向量库。
    """
    from app.core.masker import mask_text

    if not question.strip() or not answer.strip():
        return None
    q, a = mask_text(question), mask_text(answer)
    text = f"问：{q}\n答：{a}"
    return ingest_text(
        db, title or f"会话沉淀-{now_app().strftime('%m%d%H%M')}", text,
        "history", source="chat", created_by="system",
    )
