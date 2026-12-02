"""
大模型适配层。
- online：通过 langchain-openai 调用任意 OpenAI 兼容接口（qwen / deepseek / glm ...）
- mock  ：不调用任何外部服务，用规则生成确定性结果，用于离线运行与单元测试。
对外暴露统一的 chat() / chat_stream() / embed() 接口，上层代码不感知模式差异。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import weakref
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

from app.core import metrics
from app.core.config import settings
from app.core.exceptions import LLMError
from app.core.logger import get_logger

log = get_logger("llm")

# ---------------------------------------------------------------------------
# 消息格式：[{"role": "system"|"user"|"assistant"|"tool", "content": str}]
# ---------------------------------------------------------------------------


class MockLLM:
    """离线模式的确定性实现。只能回答预设模板，足以跑通全链路和单测。"""

    async def chat(self, messages: list[dict], **_: Any) -> str:
        return self._reply(messages)

    async def chat_stream(self, messages: list[dict], **_: Any) -> AsyncIterator[str]:
        text = self._reply(messages)
        # 按小片段吐出，模拟流式
        for i in range(0, len(text), 6):
            yield text[i : i + 6]

    async def chat_react(self, messages: list[dict], tools: list | None = None,
                         on_text: Callable[[str], None] | None = None,
                         on_tool: Callable[[], None] | None = None) -> Any:
        """离线模式没有工具调用协议，按纯文本逐片回调，好让上层状态机走同一条路。"""
        from langchain_core.messages import AIMessage

        text = self._reply(messages)
        for i in range(0, len(text), 6):
            if on_text is not None:
                on_text(text[i : i + 6])
        return AIMessage(content=text)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [mock_embedding(t) for t in texts]

    # -- 规则回答 --------------------------------------------------------
    def _reply(self, messages: list[dict]) -> str:
        system = "\n".join(m["content"] for m in messages if m.get("role") == "system")
        user = "\n".join(m["content"] for m in messages if m.get("role") == "user")
        joined = system + "\n" + user
        if "意图" in joined and "JSON" in joined:
            return json.dumps(rule_intent(user), ensure_ascii=False)
        if "摘要" in joined:
            return "用户咨询订单与售后相关问题，需人工跟进。"
        if "参考资料" in joined or "资料" in joined:
            ctx = _extract_context(user)
            return _mock_summarize(ctx, user) if ctx else "暂时没查到相关资料，您可以补充商品名或订单号，我再找一次。"
        if "重排" in joined or "排序" in joined:
            return "[]"
        return "您好，我是智能客服，请问有什么可以帮您？"


class OnlineLLM:
    """真实模型实现。"""

    def __init__(self) -> None:
        emb_key = settings.embedding_api_key or settings.api_key or "sk-placeholder"
        emb_base = settings.embedding_base_url or settings.base_url or None
        if settings.embedding_provider == "local":
            self._emb = _LocalEmbeddings(settings.local_embedding_model)
        else:
            # 直接用 openai SDK：langchain_openai 新版会把文本包成嵌套 list，部分兼容端点（如百炼）不接受
            self._emb = _OpenAIEmbeddings(settings.embedding_model, emb_key, emb_base)
        # 键是事件循环（弱引用，loop 回收后条目自动消失）
        self._chat_by_loop: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()

    def _chat_model(self):
        """按事件循环取 ChatOpenAI 实例。

        ChatOpenAI 内部的 httpx.AsyncClient 是**首次 ainvoke 时惰性创建**的，并绑定到
        当时的 loop；跨 loop 复用会抛 `Event loop is closed`。对话跑在工作线程的常驻循环里
        （core/blocking.py），正常情况下一个线程只有一条 loop、只会建一份实例；
        这里按 loop 键控是为了兜住另外两种情况：脚本里 `asyncio.run()` 调一次、
        或将来有接口在主循环里直接调模型。不做这层，故障表现是"模型调用静默失败、
        整条链路降级成规则"，非常难查。
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:      # 不在异步上下文里（理论上不会走到，保底不炸）
            return self._build_chat()
        model = self._chat_by_loop.get(loop)
        if model is None:
            model = self._build_chat()
            self._chat_by_loop[loop] = model
        return model

    @staticmethod
    def _build_chat():
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=settings.model,
            api_key=settings.api_key or "sk-placeholder",
            base_url=settings.base_url or None,
            temperature=settings.temperature,
            timeout=60,
            max_retries=2,
        )

    async def chat(self, messages: list[dict], tools: list | None = None, **kw: Any) -> Any:
        """返回 AIMessage（含 content / tool_calls）。"""
        try:
            model = self._chat_model()
            model = model.bind_tools(tools) if tools else model
            return await model.ainvoke(messages, **kw)
        except Exception as e:  # noqa: BLE001
            metrics.inc("llm_errors_total", op="chat")
            log.error("LLM 调用失败: %s", e)
            raise LLMError(f"模型调用失败: {e}") from e

    async def chat_stream(self, messages: list[dict], **_: Any) -> AsyncIterator[str]:
        try:
            async for chunk in self._chat_model().astream(messages):
                if chunk.content:
                    yield chunk.content
        except Exception as e:  # noqa: BLE001
            metrics.inc("llm_errors_total", op="chat_stream")
            log.error("LLM 流式调用失败: %s", e)
            raise LLMError(f"模型流式调用失败: {e}") from e

    async def chat_react(self, messages: list[dict], tools: list | None = None,
                         on_text: Callable[[str], None] | None = None,
                         on_tool: Callable[[], None] | None = None) -> Any:
        """流式跑一轮 ReAct 步，返回合并后的 AIMessage（含 content / tool_calls）。

        跟 chat_stream 的差别是**带工具**，而且要让调用方分清「这一轮是在说话还是在调工具」：
        模型常常先说一句「我先帮您查一下」再发起工具调用，这句话不该出现在最终回答里。
        所以边流边回调两件事 —— `on_text(piece)` 给文本片，`on_tool()` 在首个 tool_call
        分片出现时触发一次；调用方收到 on_tool 就把先前收到的文本判成过渡语丢掉。

        必须用 `chunk + chunk` 合并：流式下 tool_calls 被拆成按 index 编号的 arguments
        分片，只有累加才能还原出完整参数（手工拼字符串会在 JSON 中间断掉）。
        """
        try:
            model = self._chat_model()
            model = model.bind_tools(tools) if tools else model
            full = None
            saw_tool = False
            async for chunk in model.astream(messages):
                full = chunk if full is None else full + chunk
                if not saw_tool and getattr(chunk, "tool_call_chunks", None):
                    saw_tool = True
                    if on_tool is not None:
                        on_tool()
                # content 可能是多模态的 list，这里只处理纯文本片（本项目的模型都走文本）
                if on_text is not None and isinstance(chunk.content, str) and chunk.content:
                    on_text(chunk.content)
            if full is None:      # 空流：给调用方一个空消息，别返回 None 让它去判空
                from langchain_core.messages import AIMessage

                full = AIMessage(content="")
            return full
        except Exception as e:  # noqa: BLE001
            metrics.inc("llm_errors_total", op="chat_react")
            log.error("LLM 流式工具调用失败: %s", e)
            raise LLMError(f"模型流式调用失败: {e}") from e

    async def embed(self, texts: list[str]) -> list[list[float]]:
        texts = [t for t in texts if isinstance(t, str)]
        if not texts:
            return []
        try:
            return await self._emb.aembed_documents(texts)
        except Exception as e:  # noqa: BLE001
            metrics.inc("llm_errors_total", op="embed")
            log.error("Embedding 失败: %s", e)
            raise LLMError(f"向量化失败: {e}") from e

    async def embed_query(self, text: str) -> list[float]:
        try:
            return await self._emb.aembed_query(text)
        except Exception as e:  # noqa: BLE001
            metrics.inc("llm_errors_total", op="embed_query")
            raise LLMError(f"查询向量化失败: {e}") from e


class _OpenAIEmbeddings:
    """基于 openai SDK 的 Embedding（扁平 list[str] 输入，兼容阿里云百炼等端点）。"""

    _BATCH = 10        # 百炼单次最多 10 条
    _CONCURRENCY = 4   # 并发批次数：串行分批时一篇大文档要几十秒，并发后降到几秒

    def __init__(self, model: str, api_key: str, base_url: str | None) -> None:
        import openai

        self._model = model
        self._c = openai.OpenAI(api_key=api_key, base_url=base_url or None, timeout=30, max_retries=2)

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        batches = [texts[i:i + self._BATCH] for i in range(0, len(texts), self._BATCH)]
        sem = asyncio.Semaphore(self._CONCURRENCY)

        async def run(batch: list[str]):
            async with sem:
                return await asyncio.to_thread(self._c.embeddings.create, model=self._model, input=batch)

        results = await asyncio.gather(*(run(b) for b in batches))
        out: list[list[float]] = []
        # gather 保证 results 与 batches 顺序一致；每批内部再按 index 排序，整体顺序即输入顺序
        for r in results:
            out.extend(d.embedding for d in sorted(r.data, key=lambda d: d.index))
        return out

    async def aembed_query(self, text: str) -> list[float]:
        r = await asyncio.to_thread(self._c.embeddings.create, model=self._model, input=[text])
        return r.data[0].embedding


class _LocalEmbeddings:
    """本地 sentence-transformers Embedding（EMBEDDING_PROVIDER=local）。"""

    def __init__(self, model_name: str) -> None:
        from sentence_transformers import SentenceTransformer  # 延迟导入

        self._m = SentenceTransformer(model_name)

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._m.encode(texts, normalize_embeddings=True).tolist()

    async def aembed_query(self, text: str) -> list[float]:
        return self._m.encode([text], normalize_embeddings=True)[0].tolist()


class _MockEmbeddings:
    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return [mock_embedding(t) for t in texts]

    async def aembed_query(self, text: str) -> list[float]:
        return mock_embedding(text)


def _extract_context(user: str) -> str:
    m = re.search(r"参考资料[:：]\s*(.*?)\n\s*(?:问题|用户问题)", user, re.S)
    return m.group(1).strip() if m else ""


def _mock_summarize(ctx: str, user: str) -> str:
    """离线模式：从参考资料中挑与问题最相关的一条（字符 bigram 重合度），原样返回并标注来源。"""
    blocks = [b.strip() for b in re.split(r"\n\s*\n(?=\[\d+\])", ctx) if b.strip()]
    question = user.rsplit("用户问题：", 1)[-1].strip()

    def toks(s: str) -> set[str]:
        return set(re.findall(r"[\u4e00-\u9fa5]{2}|[a-z0-9]+", s.lower()))

    qt = toks(question)
    stop = {"多少", "什么", "怎么", "如何", "请问", "一下", "是一", "请问一下"}

    def score(b: str) -> int:
        body = re.sub(r"^\[\d+\]\s*\([^)]*\)", "", b)
        if "Q:" in body:
            # FAQ：按单条问答打分
            qa = [q.strip() for q in re.split(r"\n(?=Q[:：])", body) if q.strip()]
            return max(len(qt & (toks(q) - stop)) * 3 for q in qa)
        return len(qt & (toks(body) - stop)) * 2

    best = max(blocks, key=score)
    tag = re.match(r"\[(\d+)\]\s*\(([^)]*)\)", best)
    body = best[tag.end():].strip() if tag else best
    if "Q:" in body:
        qa = [q.strip() for q in re.split(r"\n(?=Q[:：])", body) if q.strip()]
        body = max(qa, key=lambda q: len(qt & (toks(q) - stop)) * 3)
        body = body.replace("Q:", "问：").replace("A:", "答：", 1)
    prefix = f"根据{tag.group(2)} {tag.group(1)} 号资料：\n" if tag else ""
    return (prefix + body)[:600]


_VOCAB = [
    "退款", "退货", "订单", "物流", "快递", "运费", "优惠", "优惠券", "满减", "发货", "投诉", "人工",
    "换货", "售后", "价保", "发票", "维修", "尺寸", "颜色", "库存", "保修", "地址", "容量", "电池",
    "加湿器", "无人机", "乳胶枕", "充电器", "键盘", "活动", "签收", "功率", "材质", "型号",
]
_DIM = 256


def mock_embedding(text: str) -> list[float]:
    """
    离线用哈希向量（无需任何模型）：
      - 领域关键词命中 -> 固定维度置权
      - 字符 bigram（中文）/ 单词（英文）-> 稳定哈希到 256 维
    归一化后用余弦相似度比较，对短文本的召回质量足以跑通 RAG 链路。
    """
    vec = [0.0] * _DIM
    t = text.strip().lower()
    for i, w in enumerate(_VOCAB):
        if w in t:
            vec[i % _DIM] += 2.0
    tokens = re.findall(r"[\u4e00-\u9fa5]{2}|[a-z0-9]+", t)
    for tok in tokens:
        vec[int(hashlib.md5(tok.encode()).hexdigest(), 16) % _DIM] += 0.6
    for ch in t:
        if ch.strip():
            vec[(ord(ch) * 31) % _DIM] += 0.08
    norm = sum(v * v for v in vec) ** 0.5 or 1.0
    return [v / norm for v in vec]


def _rule_intent(text: str) -> dict:  # 占位：由 app.agent.nodes.intent 注入，避免循环依赖
    from app.agent.nodes.intent import rule_classify

    return rule_classify(text)


rule_intent = _rule_intent

llm = MockLLM() if settings.llm_mode.lower() == "mock" else OnlineLLM()
