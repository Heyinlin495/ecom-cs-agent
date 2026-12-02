from tests.conftest import chat, session_headers
"""RAG：入库、检索、无结果兜底、来源标注、历史对话沉淀。"""
from app.knowledge.retriever import retrieve
from app.knowledge.service import deposit_chat, ingest_text, list_docs
from app.db.base import SessionLocal


def test_ingest_and_list():
    with SessionLocal() as db:
        before = len(list_docs(db, "product"))
        doc = ingest_text(db, "测试商品", "测试商品 X100，容量 5L，功率 50W。", "product", source="seed")
        assert doc.chunk_count == 1
        assert len(list_docs(db, "product")) == before + 1


def test_retrieve_finds_relevant_chunk():
    import asyncio

    hits = asyncio.run(retrieve("测试商品 X100 的容量", ("product",)))
    assert hits, "应检索到测试商品"
    assert any("X100" in h["text"] for h in hits), "Top-K 中应包含测试商品"
    assert hits[0]["collection"] == "product"


def test_retrieve_unknown_returns_empty():
    import asyncio

    hits = asyncio.run(retrieve("量子纠缠的哲学含义是什么", ("product", "faq"), top_k=3))
    assert hits == [], "知识库无相关内容时应返回空，而不是编造"


def test_product_question_uses_rag_with_sources(client):
    d = chat(client, "加湿器的水箱容量是多少")
    assert d["route"] == "rag"
    assert d["sources"], "RAG 回答应带来源"
    assert "300ml" in d["answer"]


def test_sources_are_lightweight_and_persisted(client):
    """来源条要能在刷新后恢复：落一条 message.sources，且不含知识库正文。

    正文切片每段几百字，下发/落库都没必要——前端只显示编号、标题、集合名。
    """
    d = chat(client, "加湿器的水箱容量是多少")
    assert d["sources"]
    first = d["sources"][0]
    assert set(first) == {"index", "title", "source", "collection"}, "来源只留轻量字段"
    assert first["index"] == 1 and first["title"]
    assert first["collection"] == "product"

    with SessionLocal() as db:
        from app.db.models import Message

        m = db.get(Message, d["assistant_message_id"])
        assert m is not None and m.sources, "来源要随消息落库，否则刷新就没了"
        assert m.sources[0]["title"] == first["title"]

    # 会话历史接口也要带回来（轮询/刷新走这条路）
    sid = d["session_id"]
    hist = client.get(f"/session/{sid}", headers=session_headers(sid)).json()
    ai = next(x for x in hist["messages"] if x["id"] == d["assistant_message_id"])
    assert [s["title"] for s in ai["sources"]] == [s["title"] for s in d["sources"]]


def test_flow_answer_has_readable_source(client):
    """问答流的来源不该暴露内部术语「问答流：xxx」。"""
    d = chat(client, "怎么退货")
    if d["route"] != "flow":
        return  # 该问法没命中流程时不强求
    assert d["sources"] and d["sources"][0]["source"] == "标准问答流"
    assert "问答流：" not in d["sources"][0]["title"]


def test_deposit_chat_and_retrieve_history():
    import asyncio

    with SessionLocal() as db:
        deposit_chat(db, "星空气氛加湿器可以加精油吗", "不可以，精油会腐蚀超声波雾化片，建议只使用纯净水。")
    hits = asyncio.run(retrieve("加湿器能不能加精油", ("history",), top_k=3))
    assert hits and "精油" in hits[0]["text"]
    assert hits[0]["collection"] == "history"


def test_ingest_same_content_twice_is_idempotent():
    """重复入库同一份内容不应产生第二份文档与重复向量（否则检索会同一段知识命中多次）。"""
    text = "幂等校验商品 Z9，容量 1L，功率 5W。"
    with SessionLocal() as db:
        first = ingest_text(db, "幂等校验", text, "history")
        again = ingest_text(db, "幂等校验-重复上传", text, "history")
        assert again.id == first.id
        assert len([d for d in list_docs(db, "history") if d.content_hash == first.content_hash]) == 1



def test_retrieve_reuses_rewritten_query(monkeypatch):
    """意图识别已改写出独立问题时，检索不再单独调用改写。"""
    import asyncio

    from app.knowledge import retriever

    called = []

    async def fake_rewrite(*a, **k):
        called.append(1)
        return "x"

    monkeypatch.setattr(retriever, "rewrite_query", fake_rewrite)
    hits = asyncio.run(retriever.retrieve("它多大", ("product",),
                                          history=[{"role": "user", "content": "加湿器"}],
                                          rewritten="加湿器的水箱容量是多少"))
    assert not called and hits
