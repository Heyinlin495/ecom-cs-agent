"""店铺对外身份（店名 / 评分 / 自营标签）的唯一解析口径。

为什么单独一个模块
------------------
这几个值同时出现在三处：`.env` 默认值、数据库覆盖值（配置中心「店铺信息」保存的）、
前端顶栏渲染。以前评分是两边各算一遍——后端 `round()`、前端 `Math.round()`，
4.5 这种正好半颗的位置会给出不同结果（Python 的 round 是银行家舍入，round(4.5)=4；
JS 的 Math.round(4.5)=5）。现在只在这里解析，`/meta` 直接下发归一化后的
`rating` 与 `stars`，前端不再自己算。

约定
----
- 评分 0–5，保留一位小数，**四舍五入**（显式实现，不依赖 round 的银行家舍入）；
- 空值 / 非法值一律 `None` = 不显示——没有评分体系的小店不该被迫挂个假的 4.9；
- 实心星数由 `stars_of()` 统一给出（半颗按四舍五入取整）。
"""
from __future__ import annotations

import math

# 默认值放在这里而不是散落在 config / 前端：改一处，三处跟着变
DEFAULT_NAME = "咕咕嘎嘎"
DEFAULT_RATING = 4.9
DEFAULT_BADGE = "官方自营"

RATING_MIN = 0.0
RATING_MAX = 5.0
STARS = 5


def _half_up(value: float, digits: int = 1) -> float:
    """四舍五入（round() 是银行家舍入，4.25 → 4.2，跟直觉和前端都不一样）。"""
    factor = 10 ** digits
    return math.floor(value * factor + 0.5) / factor


def parse_rating(raw: object) -> float | None:
    """把环境变量 / 表单 / 接口传来的评分归一化。

    `"4.9"` / `4.9` → `4.9`；`""` / `None` / `"五星"` / `nan` → `None`；`9` → `5.0`。
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return None
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    return _half_up(min(max(value, RATING_MIN), RATING_MAX))


def stars_of(rating: float | None) -> int:
    """实心星数量：0–5 的整数，`None` 给 0（前端据此决定要不要渲染星级）。"""
    if rating is None:
        return 0
    return int(math.floor(min(max(float(rating), RATING_MIN), RATING_MAX) + 0.5))
