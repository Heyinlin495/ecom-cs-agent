"""文档解析：txt / md / pdf / docx -> 纯文本。"""
from __future__ import annotations

from pathlib import Path

from app.core.exceptions import BizError

SUPPORTED = {".txt", ".md", ".markdown", ".pdf", ".docx"}

# 解析上限：上传口只限 10MB，但 10MB 的 docx 解压后可以是几个 GB（zip 炸弹），
# 一份几千页的 PDF 也能让 pypdf 把 worker 占住几分钟。两个都卡在解析之前。
MAX_PDF_PAGES = 500
MAX_DOCX_UNPACKED_BYTES = 50 * 1024 * 1024


def load_text(path: str | Path) -> str:
    p = Path(path)
    ext = p.suffix.lower()
    if ext not in SUPPORTED:
        raise BizError("UNSUPPORTED_FILE", f"不支持的文件类型: {ext}")
    if ext in (".txt", ".md", ".markdown"):
        return p.read_text(encoding="utf-8", errors="ignore")
    if ext == ".pdf":
        return _load_pdf(p)
    return _load_docx(p)


def _load_pdf(p: Path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(str(p))
    pages = len(reader.pages)
    if pages > MAX_PDF_PAGES:
        raise BizError("FILE_TOO_LARGE", f"PDF 共 {pages} 页，超过 {MAX_PDF_PAGES} 页上限，请拆分后上传")
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def _load_docx(p: Path) -> str:
    import zipfile

    import docx  # python-docx

    # 先看压缩包内各条目**声明**的解压后大小，不解压就能判断是不是 zip 炸弹
    with zipfile.ZipFile(p) as z:
        unpacked = sum(i.file_size for i in z.infolist())
    if unpacked > MAX_DOCX_UNPACKED_BYTES:
        raise BizError("FILE_TOO_LARGE",
                       f"文档解压后约 {unpacked // 1024 // 1024}MB，超过上限，请拆分后上传")

    d = docx.Document(str(p))
    parts = [para.text for para in d.paragraphs if para.text.strip()]
    for table in d.tables:
        for row in table.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(parts)


def load_text_from_bytes(data: bytes, file_name: str) -> str:
    """从上传字节流解析。pdf/docx 需要落盘后由对应库读取。

    临时文件名必须唯一：上传入口在 heavy_pool 里并发执行，两个客服同时传
    `faq.pdf` 若共用 `_tmp_faq.pdf`，一个线程覆盖后另一个解析到别人的内容，
    或者一个线程 unlink 时另一个还在读（Windows 直接 PermissionError）。

    临时目录必须是 `data/tmp`，**不能是 `data/uploads`**：后者被 `/uploads` 静态公开
    挂载，解析中途崩溃（进程被杀、库抛异常）会留下一个可直接下载的文档 ——
    知识库里往往是内部价格政策与 FAQ 原文，不该出现在公网可枚举的目录下。
    """
    ext = Path(file_name).suffix.lower()
    if ext in (".txt", ".md", ".markdown"):
        return data.decode("utf-8", errors="ignore")
    import uuid

    from app.core.config import settings

    tmp_dir = settings.data_dir / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f"_tmp_{uuid.uuid4().hex}_{Path(file_name).name}"
    tmp.write_bytes(data)
    try:
        return load_text(tmp)
    finally:
        tmp.unlink(missing_ok=True)
