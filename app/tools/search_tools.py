"""检索工具：封装 RAG，供工具 Agent 在循环中二次检索。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.knowledge.retriever import retrieve
from app.tools.base import BaseTool, ToolContext


class SearchArgs(BaseModel):
    query: str = Field(description="检索问题")
    collections: list[str] = Field(default=["faq", "product"], description="检索哪些库：faq/product/history")


class SearchKnowledgeTool(BaseTool):
    name = "search_knowledge"
    description = "在企业知识库（FAQ、产品资料、历史对话）中检索答案。回答政策、规则、商品参数类问题前先调用。"
    Args = SearchArgs

    async def run(self, ctx: ToolContext, args: SearchArgs) -> dict[str, Any]:
        cols = tuple(c for c in args.collections if c in ("faq", "product", "history")) or ("faq", "product")
        hits = await retrieve(args.query, cols, top_k=3)
        if not hits:
            return {"success": False, "error": "知识库中未检索到相关内容", "code": "NO_RESULT"}
        return {"success": True, "data": [
            {"text": h["text"], "source": h.get("label"), "title": h["metadata"].get("title", ""), "score": round(h["score"], 3)}
            for h in hits
        ]}
