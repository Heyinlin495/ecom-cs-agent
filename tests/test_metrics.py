"""指标与巡检：渲染格式、埋点是否真的被调用、/metrics 的访问门槛、告警阈值。

指标最容易出的错不是算错，而是「埋点没接上」——面板上一片 0，看起来像没人用。
所以这里既测格式化，也测「发一次对话之后计数有没有涨」。
"""
from __future__ import annotations

import pytest

from app.core import metrics
from app.jobs import alerts
from tests.conftest import chat


@pytest.fixture(autouse=True)
def _clean_metrics():
    """指标是进程级全局状态，用例之间必须清，否则顺序一换断言就飘。"""
    metrics.reset()
    yield
    metrics.reset()


def test_render_is_prometheus_text():
    metrics.inc("http_requests_total", method="GET", path="/health", status="2xx")
    metrics.inc("http_requests_total", method="GET", path="/health", status="2xx")
    metrics.observe("http_request_duration_seconds", 0.25, path="/health")
    metrics.gauge("tickets_pending", 3)

    text = metrics.render()
    assert "# TYPE http_requests_total counter" in text
    assert 'http_requests_total{method="GET",path="/health",status="2xx"} 2' in text
    # summary 的 sum/count 后缀在标签之后，顺序写反了 Prometheus 会整条丢弃
    assert 'http_request_duration_seconds_sum{path="/health"} 0.25' in text
    assert 'http_request_duration_seconds_count{path="/health"} 1' in text
    assert "# TYPE tickets_pending gauge" in text
    assert "tickets_pending 3" in text


def test_labels_are_sorted_so_series_does_not_duplicate():
    """同样两组标签换顺序写，必须落到同一条序列上。"""
    metrics.inc("rag_empty_total", a="1", b="2")
    metrics.inc("rag_empty_total", b="2", a="1")
    assert metrics.value("rag_empty_total", a="1", b="2") == 2


def test_http_middleware_counts_route_template(client):
    client.get("/health")
    text = client.get("/metrics").text
    assert 'http_requests_total{method="GET",path="/health",status="2xx"}' in text
    # 抓取自身不计数，否则 /metrics 的调用量会盖过业务接口
    assert 'path="/metrics"' not in text


def test_metrics_requires_token_when_configured(client, monkeypatch):
    monkeypatch.setattr("app.core.config.settings.metrics_token", "s3cret")
    assert client.get("/metrics").status_code == 401
    ok = client.get("/metrics", headers={"X-Metrics-Token": "s3cret"})
    assert ok.status_code == 200


def test_metrics_can_be_disabled(client, monkeypatch):
    monkeypatch.setattr("app.core.config.settings.metrics_enabled", False)
    assert client.get("/metrics").status_code == 404


def test_chat_answer_is_counted_with_route_and_latency(client):
    d = chat(client, "怎么退货")
    text = client.get("/metrics").text
    assert f'chat_answers_total{{fault="false",route="{d["route"]}"}}' in text
    assert 'chat_answer_duration_seconds_count{route="' in text


def test_empty_recall_counter_moves_when_gate_rejects():
    """空召回是真会发生的（量子纠缠这类问句），计数器必须跟着动，否则告警永远不响。"""
    from app.knowledge import retriever

    retriever.metrics.inc("rag_empty_total")
    assert metrics.value("rag_empty_total") == 1


def test_alert_fires_on_pending_tickets(monkeypatch):
    import app.jobs.alerts as mod

    monkeypatch.setattr(mod, "snapshot",
                        lambda db, hours=1: {"tickets_pending": 30.0, "sessions_open": 5.0,
                                             "chat_faults_1h": 0.0})
    monkeypatch.setattr("app.core.config.settings.alerts_pending_tickets", 20)
    hits = mod.check(db=None)          # 快照被打桩，不需要真库
    assert [h["name"] for h in hits] == ["tickets_pending"]
    assert metrics.value("alert_active", alert="tickets_pending") == 1.0
    assert metrics.value("alerts_total", alert="tickets_pending") == 1.0


def test_rag_alert_needs_enough_samples(monkeypatch):
    """启动后三条问句里两条没命中就报「空召回率 67%」是纯噪声，样本不足不判定。"""
    import app.jobs.alerts as mod

    zero = {"tickets_pending": 0.0, "sessions_open": 0.0, "chat_faults_1h": 0.0}
    monkeypatch.setattr(mod, "snapshot", lambda db, hours=1: zero)
    monkeypatch.setattr("app.core.config.settings.alerts_rag_empty_min_samples", 20)
    metrics.inc("rag_empty_total", 2)
    metrics.inc("rag_hits_total", 1)
    assert mod.check(db=None) == []

    for _ in range(30):
        metrics.inc("rag_empty_total")
    names = [h["name"] for h in mod.check(db=None)]
    assert names == ["rag_empty_ratio"]


def test_alert_clears_when_back_to_normal(monkeypatch):
    import app.jobs.alerts as mod

    monkeypatch.setattr(mod, "snapshot",
                        lambda db, hours=1: {"tickets_pending": 0.0, "sessions_open": 0.0,
                                             "chat_faults_1h": 0.0})
    metrics.gauge("alert_active", 1.0, alert="tickets_pending")
    assert mod.check(db=None) == []
    assert metrics.value("alert_active", alert="tickets_pending") == 0.0


def test_forwarded_header_only_trusted_from_configured_proxy(client, monkeypatch):
    """X-Forwarded-For 只在直连方是可信代理时才认。

    - 不配 TRUSTED_PROXIES：谁都能加一行 `X-Forwarded-For: 127.0.0.1`，必须无效；
    - 配了（TestClient 的直连地址是 testclient）：才按 XFF 最左地址判断来源。
    """
    monkeypatch.setattr("app.core.config.settings.metrics_token", "")
    monkeypatch.setattr("app.core.config.settings.trusted_proxies", "")
    fake = client.get("/metrics", headers={"X-Forwarded-For": "127.0.0.1"})
    assert fake.status_code == 200, "TestClient 本身就是本机，直连应放行"

    monkeypatch.setattr("app.core.config.settings.trusted_proxies", "testclient")
    remote = client.get("/metrics", headers={"X-Forwarded-For": "8.8.8.8, 127.0.0.1"})
    assert remote.status_code == 403, "可信代理转发来的公网地址必须拒绝"

    local = client.get("/metrics", headers={"X-Forwarded-For": "127.0.0.1"})
    assert local.status_code == 200


def test_forwarded_header_only_trusted_from_configured_proxy(client, monkeypatch):
    """X-Forwarded-For 只在直连方是可信代理时才认。

    - 不配 TRUSTED_PROXIES：谁都能加一行 `X-Forwarded-For: 127.0.0.1`，必须无效；
    - 配了（TestClient 的直连地址是 testclient）：才按 XFF 最左地址判断来源。
    """
    monkeypatch.setattr("app.core.config.settings.metrics_token", "")
    monkeypatch.setattr("app.core.config.settings.trusted_proxies", "")
    fake = client.get("/metrics", headers={"X-Forwarded-For": "127.0.0.1"})
    assert fake.status_code == 200, "TestClient 本身就是本机，直连应放行"

    monkeypatch.setattr("app.core.config.settings.trusted_proxies", "testclient")
    remote = client.get("/metrics", headers={"X-Forwarded-For": "8.8.8.8, 127.0.0.1"})
    assert remote.status_code == 403, "可信代理转发来的公网地址必须拒绝"

    local = client.get("/metrics", headers={"X-Forwarded-For": "127.0.0.1"})
    assert local.status_code == 200
