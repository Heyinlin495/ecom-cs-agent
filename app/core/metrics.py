"""进程内指标：给 `GET /metrics` 用的最小计数器集合（Prometheus 文本格式）。

为什么不引入 prometheus_client
------------------------------
需要的只是「计数器 + 求和/计数 + 几个瞬时值」，几十行就够；多一个依赖意味着多一次
版本冲突和一份要跟着升级的打包逻辑。单机部署下进程内计数已经够用，多实例各暴露一份、
由 Prometheus 侧聚合即可（真要跨实例共享再换 pushgateway）。

两条纪律
--------
1. **维度必须收敛**：HTTP 指标用路由模板（`/session/{sid}`）而不是原始 URL，
   否则每个会话 id 都会长出一条时间线，指标库先被自己的标签撑爆。
2. **不要在这里读数据库**：本模块只存数字，瞬时业务量（待处理工单等）由 `/metrics`
   端点自己查，避免指标模块反向依赖 ORM。
"""
from __future__ import annotations

import threading
from collections import defaultdict

_lock = threading.Lock()
# key: (指标名, 标签元组) -> 值。标签元组已按名字排序，保证渲染稳定、可对比。
_counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
_observed: dict[tuple[str, tuple[tuple[str, str], ...]], list[float]] = defaultdict(lambda: [0.0, 0.0])
_gauges: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}

# 指标类型声明：影响渲染时的 # TYPE 行；未声明的按 counter 处理
_COUNTERS = {"http_requests_total", "chat_answers_total", "rag_empty_total", "llm_errors_total",
             "alerts_total", "asr_requests_total"}
_GAUGES = {"tickets_pending", "sessions_open", "chat_faults_1h", "rag_empty_ratio",
           "alert_active"}
_SUMMARIES = {"http_request_duration_seconds", "chat_answer_duration_seconds",
              "asr_duration_seconds"}


def _labels(**kw: str) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((k, str(v)) for k, v in kw.items() if v is not None))


def inc(name: str, value: float = 1.0, **labels: str) -> None:
    with _lock:
        _counters[(name, _labels(**labels))] += value


def observe(name: str, seconds: float, **labels: str) -> None:
    """记录一次耗时：同时累计总和与次数，平均值 = sum / count。"""
    key = (name, _labels(**labels))
    with _lock:
        slot = _observed[key]
        slot[0] += float(seconds)
        slot[1] += 1.0


def gauge(name: str, value: float, **labels: str) -> None:
    with _lock:
        _gauges[(name, _labels(**labels))] = float(value)


def value(name: str, **labels: str) -> float:
    """读回一个值（counter 或 gauge），不存在时返回 0。给告警判定用。"""
    key = (name, _labels(**labels))
    with _lock:
        if key in _counters:
            return _counters[key]
        return _gauges.get(key, 0.0)


def _key_text(name: str, labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return name
    body = ",".join(f'{k}="{v}"' for k, v in labels)
    return f"{name}{{{body}}}"


def _num(v: float) -> str:
    """整数不带小数点，浮点保留到毫秒/三位有效小数，避免输出 3.0000000000000004。"""
    return str(int(v)) if float(v).is_integer() else f"{v:.6g}"


def render() -> str:
    """Prometheus 文本格式。同名指标只写一次 # TYPE。"""
    lines: list[str] = []
    with _lock:
        counters = dict(_counters)
        observed = {k: list(v) for k, v in _observed.items()}
        gauges = dict(_gauges)

    emitted: set[str] = set()
    for (name, labels), value in sorted(counters.items()):
        if name not in emitted:
            kind = "gauge" if name in _GAUGES else "counter"
            lines.append(f"# TYPE {name} {kind}")
            emitted.add(name)
        lines.append(f"{_key_text(name, labels)} {_num(value)}")

    for (name, labels), (total, count) in sorted(observed.items()):
        if name not in emitted:
            lines.append(f"# TYPE {name} summary")
            emitted.add(name)
        base = _key_text(name, labels)
        # summary 的 sum/count 后缀要加在指标名上、标签放在后缀之后
        prefix, brace = base.partition("{")[0], ("{" + base.partition("{")[2]) if "{" in base else ""
        lines.append(f"{prefix}_sum{brace} {_num(total)}")
        lines.append(f"{prefix}_count{brace} {_num(count)}")

    for (name, labels), value in sorted(gauges.items()):
        if name not in emitted:
            lines.append(f"# TYPE {name} gauge")
            emitted.add(name)
        lines.append(f"{_key_text(name, labels)} {_num(value)}")

    return "\n".join(lines) + "\n"


def snapshot() -> dict:
    """调试/测试用的可读快照。"""
    with _lock:
        return {
            "counters": {_key_text(n, lb): v for (n, lb), v in _counters.items()},
            "summaries": {_key_text(n, lb): {"sum": v[0], "count": v[1]}
                          for (n, lb), v in _observed.items()},
            "gauges": {_key_text(n, lb): v for (n, lb), v in _gauges.items()},
        }


def reset() -> None:
    """测试用：清空所有指标。生产不要调。"""
    with _lock:
        _counters.clear()
        _observed.clear()
        _gauges.clear()
