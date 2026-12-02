"""检索闸门 `is_reliable` 的回归：既不能误拒「同主题多文档」，也不能放行碰撞。

倍数的基线来自 `scripts/eval_retrieval.py`（真实 embedding，21 正例 / 10 负例）。
这里用固定分数做单元断言，不依赖向量库，跑得快也不会因语料变化而漂移。
"""
from __future__ import annotations

import pytest

from app.knowledge import retriever


def _hits(*scores: float) -> list[dict]:
    return [{"score": s, "collection": "faq", "metadata": {}} for s in scores]


@pytest.fixture
def thr(monkeypatch):
    """固定阈值，避免测试受 .env 的 RAG_SCORE_THRESHOLD 影响。"""
    monkeypatch.setattr(retriever, "_threshold", lambda: 0.45)
    return 0.45


def test_same_topic_cluster_is_reliable(thr):
    """运费问句的真实分数：活动文档 0.616 / FAQ 0.590。

    FAQ 里运费、时效、退货运费是三条独立文档，真问到时 Top1 不会"遥遥领先"。
    旧规则要求 Top1 >= 0.45*1.4（0.63），这簇问句全被打回澄清。
    """
    assert retriever.is_reliable(_hits(0.616, 0.590, 0.412))


def test_low_borderline_hits_are_rejected(thr):
    """刚过绝对阈值、Top2 又咬得死紧 —— 这才是碰撞该有的样子。"""
    assert not retriever.is_reliable(_hits(0.460, 0.455))


def test_clear_winner_is_reliable(thr):
    """Top1 明显强于其后候选：相对分支仍然放行。"""
    assert retriever.is_reliable(_hits(0.500, 0.300))


def test_empty_and_single_low_hit_rejected(thr):
    assert not retriever.is_reliable([])
    assert not retriever.is_reliable(_hits(0.470))       # 单条也要过硬门槛


def test_absolute_branch_constant_matches_baseline():
    """倍数被人顺手改大就会重现「运费答不出」，这里钉住它。"""
    assert retriever._ABS_RATIO == 1.25
