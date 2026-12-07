"""知识库接口：上传、列表、删除。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, UploadFile
from sqlalchemy.orm import Session

from app.core.auth import require_agent
from app.core.exceptions import BizError
from app.core.executors import run_heavy
from app.db.base import SessionLocal, get_db
from app.knowledge.loader import SUPPORTED
from app.knowledge.service import delete_doc, ingest_upload, list_docs

router = APIRouter(prefix="/knowledge", tags=["知识库"])
MAX_UPLOAD_BYTES = 10 * 1024 * 1024


@router.post("/upload", summary="上传知识文档（txt/md/pdf/docx）")
async def upload(file: UploadFile = File(...),
                 collection: str = Form(..., description="faq | product | history"),
                 title: str = Form(""), _agent=Depends(require_agent)):
    if collection not in ("faq", "product", "history"):
        raise BizError("INVALID_COLLECTION", "collection 只能是 faq / product / history")
    ext = "." + (file.filename or "").rsplit(".", 1)[-1].lower() if "." in (file.filename or "") else ""
    if ext not in SUPPORTED:
        raise BizError("UNSUPPORTED_FILE", f"不支持的文件类型 {ext}，仅支持 {sorted(SUPPORTED)}")
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise BizError("FILE_TOO_LARGE", f"文件不能超过 {MAX_UPLOAD_BYTES // 1024 // 1024}MB")
    if not data:
        raise BizError("EMPTY_FILE", "文件为空")

    def _ingest() -> dict:
        """解析 + 切分 + 向量化（几百个 chunk 要十几秒），全部在工作线程里完成。
        Session 在该线程内创建/关闭，不跨线程。"""
        db = SessionLocal()
        try:
            doc = ingest_upload(db, data, file.filename or "untitled.txt", collection, title=title or None)
            return {"doc_id": doc.id, "title": doc.title, "collection": doc.collection,
                    "chunk_count": doc.chunk_count}
        finally:
            db.close()

    # 解析 + 向量化是十几秒级的重活，走 heavy_pool：既不会和 ASR 互相排队，
    # 也不会挤占默认 executor 把 /chat 的会话预校验拖住。
    return await run_heavy(_ingest)


@router.get("/documents", summary="文档列表")
def documents(collection: str | None = None, db: Session = Depends(get_db), _agent=Depends(require_agent)):
    return [{"id": d.id, "title": d.title, "collection": d.collection, "source": d.source,
             "file_name": d.file_name, "chunk_count": d.chunk_count,
             "created_at": d.created_at.strftime("%Y-%m-%d %H:%M") if d.created_at else ""}
            for d in list_docs(db, collection)]


@router.delete("/documents/{doc_id}", summary="删除文档（同步删除向量）")
def remove(doc_id: int, db: Session = Depends(get_db), _agent=Depends(require_agent)):
    delete_doc(db, doc_id)
    return {"ok": True}
