"""文本切分：递归按段落/句子切，保留 overlap。"""
from __future__ import annotations

import re

from langchain_text_splitters import RecursiveCharacterTextSplitter

_splitter = RecursiveCharacterTextSplitter(
    chunk_size=500,
    chunk_overlap=50,
    separators=["\n\n", "\n", "。", "！", "？", "；", " ", ""],
    keep_separator=True,
)


def split_text(text: str) -> list[str]:
    chunks = [c.strip() for c in _splitter.split_text(text) if c.strip()]
    return chunks


def split_faq_text(text: str) -> list[str]:
    """FAQ 文本按 'Q:' / 'A:' 结构切分，每条一个 chunk。"""
    chunks, buf = [], []
    for line in text.splitlines():
        if line.strip().lower().startswith(("q:", "q：", "问：", "问:")) and buf:
            chunks.append("\n".join(buf).strip())
            buf = []
        buf.append(line)
    if buf:
        chunks.append("\n".join(buf).strip())
    return [c for c in chunks if c]


def split_product_text(text: str) -> list[str]:
    """产品资料：以空行分隔的商品段落为 chunk；过长段落再递归切。"""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out: list[str] = []
    for p in paras:
        if len(p) > 800:
            out.extend(split_text(p))
        else:
            out.append(p)
    return out
