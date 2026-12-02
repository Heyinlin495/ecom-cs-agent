"""
Chroma 向量库管理：三个独立 collection（faq / product / history）。

向量由我们自己的 embedder（app.core.llm）计算后直接写入 / 查询，Chroma 只负责存储与近邻检索：
- 不再给 Chroma 挂 EmbeddingFunction，避免 Chroma 1.x 的 legacy EmbeddingFunction 弃用告警；
- 查询时一次向量化即可复用到多个 collection（原来每个 collection 各算一次）；
- 检索路径全程 async，不再为每次向量化新建线程 + 事件循环。
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from typing import Any

import chromadb

from app.core.config import settings
from app.core.logger import get_logger

log = get_logger("knowledge")

COLLECTIONS = ("faq", "product", "history")
COLLECTION_LABELS = {"faq": "FAQ库", "product": "产品知识库", "history": "历史对话库"}
_BATCH = 10   # 百炼 Embedding 单次最多 10 条


def _embedder():
    from app.knowledge.embeddings import get_embedder

    return get_embedder()


async def embed_texts(texts: list[str]) -> list[list[float]]:
    texts = [t for t in texts if isinstance(t, str)]
    return await _embedder().embed(texts) if texts else []


async def embed_query(text: str) -> list[float]:
    e = _embedder()
    if hasattr(e, "embed_query"):
        return await e.embed_query(text)
    return (await e.embed([text]))[0]


# 常驻线程池：同步代码里需要跑协程（入库时向量化）时复用它。
# 原来每次调用都新建一个 ThreadPoolExecutor，一篇 500 chunk 的文档等于创建/销毁几十次线程池。
_embed_exec = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="kb-embed")


def _run_sync(coro):
    """在同步代码（入库脚本 / 同步接口）里执行协程；已处于事件循环中时放到常驻线程池。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    return _embed_exec.submit(asyncio.run, coro).result()


class VectorStore:
    def __init__(self) -> None:
        settings.chroma_path.mkdir(parents=True, exist_ok=True)
        self._client = chromadb.PersistentClient(path=str(settings.chroma_path))
        self._cols: dict[str, Any] = {}

    def col(self, name: str) -> Any:
        if name not in COLLECTIONS:
            raise ValueError(f"未知集合: {name}")
        if name not in self._cols:
            self._cols[name] = self._client.get_or_create_collection(
                name=name, metadata={"hnsw:space": "cosine"}, embedding_function=None,
            )
        return self._cols[name]

    # ---------------- 写入 ----------------
    def add(self, collection: str, ids: list[str], docs: list[str], metadatas: list[dict]) -> None:
        """同步写入（入库流程使用）。"""
        if not ids:
            return
        vectors = _run_sync(embed_texts(docs))
        col = self.col(collection)
        for i in range(0, len(ids), _BATCH):
            col.add(ids=ids[i:i + _BATCH], documents=docs[i:i + _BATCH],
                    metadatas=metadatas[i:i + _BATCH], embeddings=vectors[i:i + _BATCH])

    # ---------------- 查询 ----------------
    def query_by_vector(self, collection: str, vector: list[float], top_k: int) -> list[dict]:
        col = self.col(collection)
        n = col.count()
        if n == 0:
            return []
        res = col.query(query_embeddings=[vector], n_results=min(top_k, n))
        return [{
            "id": _id, "text": doc, "metadata": meta or {},
            "score": max(0.0, 1.0 - float(dist)),       # cosine 距离 -> 相似度
            "collection": collection,
        } for doc, meta, dist, _id in zip(res["documents"][0], res["metadatas"][0],
                                          res["distances"][0], res["ids"][0])]

    def query(self, collection: str, query_text: str, top_k: int) -> list[dict]:
        """同步便捷接口（脚本 / 测试用）。服务内检索请用 retriever.retrieve。"""
        return self.query_by_vector(collection, _run_sync(embed_query(query_text)), top_k)

    def delete_by_doc(self, collection: str, doc_id: int) -> None:
        col = self.col(collection)
        got = col.get(where={"doc_id": doc_id})
        if got and got.get("ids"):
            col.delete(ids=got["ids"])

    def count(self, collection: str) -> int:
        return self.col(collection).count()


_store: VectorStore | None = None
_store_lock = threading.Lock()


def get_vector_store() -> VectorStore:
    """懒加载单例。加锁：入库走线程池、检索走 asyncio.to_thread，多线程首次并发会重复建 client。"""
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = VectorStore()
    return _store
