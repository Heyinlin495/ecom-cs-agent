"""指标接口：`GET /metrics`（Prometheus 文本格式）。

不含业务逻辑，只做三件事：鉴权 -> 刷新瞬时值 -> 渲染进程内计数器。

为什么瞬时值在抓取时才算
------------------------
待处理工单、未关闭会话这类数字每次写操作都要维护，既容易漏改也拖慢主链路；
抓取是低频动作（15~60 秒一次），现场查一次反而更准。
"""
from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.core import metrics
from app.core.config import settings
from app.core.exceptions import BizError
from app.db.base import get_db
from app.services.observability import snapshot

router = APIRouter(tags=["系统"])

_LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}


def _client_host(request: Request) -> str:
    """取访问者地址，反代场景下穿透 X-Forwarded-For。

    直接读 `request.client.host` 在 nginx / Docker 同一宿主后面永远是代理地址，
    「只允许本机」就成了对公网开放；但无条件采信 XFF 又等于谁都能加一行 header 伪装本机。
    只有**直连方本身就配在 TRUSTED_PROXIES 里**时才认 XFF 的最左地址。

    `TRUSTED_PROXIES` 的判定与限流共用 `is_trusted_proxy`：两处各写一份时，
    填 `*`（内网无条件信任）会在一边生效、另一边不生效 —— 表现为"反代后限流正常，
    但 /metrics 一直 403"，很难查。
    """
    from app.core.ratelimit import is_trusted_proxy

    direct = (request.client.host if request.client else "") or ""
    if is_trusted_proxy(direct):
        fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        if fwd:
            return fwd
    return direct


def _guard(request: Request) -> None:
    """配了 METRICS_TOKEN 就校验请求头；没配则只允许本机抓取。

    这些数字（会话量、故障数、工单积压）属于经营数据，公网裸奔等于把"今天有多少人投诉"
    贴在首页。Prometheus 抓取端加一行 header 的成本，比事后收口低得多。
    """
    token = (settings.metrics_token or "").strip()
    if token:
        got = request.headers.get("x-metrics-token", "")
        if not secrets.compare_digest(got, token):
            raise BizError("UNAUTHORIZED", "指标接口需要正确的 X-Metrics-Token", 401)
        return
    if _client_host(request) not in _LOCAL_HOSTS:
        raise BizError("FORBIDDEN", "未配置 METRICS_TOKEN 时只允许本机抓取指标", 403)


def _refresh_gauges(db: Session) -> None:
    for name, val in snapshot(db).items():
        metrics.gauge(name, val)
    # 空召回率用累计计数算：进程启动以来的比例，重启归零（够用，不必再建一张表）
    empty = metrics.value("rag_empty_total")
    hits = metrics.value("rag_hits_total")
    samples = empty + hits
    metrics.gauge("rag_empty_ratio", empty / samples if samples else 0.0)


@router.get("/metrics", include_in_schema=False, response_class=PlainTextResponse)
def prometheus_metrics(request: Request, db: Session = Depends(get_db)):
    if not settings.metrics_enabled:
        raise BizError("NOT_FOUND", "指标接口未启用", 404)
    _guard(request)
    try:
        _refresh_gauges(db)
    except Exception:  # noqa: BLE001  库暂时不可用时也要能把进程内计数交出去
        pass
    return PlainTextResponse(metrics.render(),
                             media_type="text/plain; version=0.0.4; charset=utf-8")
