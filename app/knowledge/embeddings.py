"""Embedding 工厂：统一从 app.core.llm 获取，便于切换 openai / local / mock。"""
from __future__ import annotations

from app.core.llm import llm


def get_embedder():
    return llm
