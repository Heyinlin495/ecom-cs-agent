"""时区底座：库内 naive 与客户本地时间的换算、日切、夏令时、地址推断。

这套东西的价值全在边界上 —— 平常用 `datetime.now()` 也能跑，但跨境客户的「深夜」
和「今天」会错，容器换时区会整体偏 8 小时。所以这里专测边界：DST 日、跨零点、
多时区国家、猜不准就不猜。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.core import clock


class _User:
    def __init__(self, timezone: str = ""):
        self.timezone = timezone
        self.phone = ""


# ---------------------------------------------------------------- 坐标换算
def test_to_utc_treats_naive_as_app_tz():
    """naive 按 APP_TZ（默认 Asia/Shanghai）解释，不是按服务器本地时区。"""
    naive = datetime(2026, 12, 2, 8, 0)
    assert clock.to_utc(naive) == datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)


def test_to_app_is_inverse_and_returns_naive():
    naive = datetime(2026, 12, 2, 8, 0)
    back = clock.to_app(clock.to_utc(naive))
    assert back == naive and back.tzinfo is None


def test_to_app_rejects_aware_value_in_db_column():
    """写库前必须转 naive：带 tzinfo 的值进 SQLite 会存成 `+00:00` 后缀，读回来解析就炸。"""
    aware = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
    assert clock.to_app(aware).tzinfo is None
    # 已经是 naive 的幂等通过
    n = datetime(2026, 12, 2, 1, 2, 3)
    assert clock.to_app(n) is n or clock.to_app(n) == n


def test_none_passes_through():
    assert clock.to_utc(None) is None and clock.to_app(None) is None


# ---------------------------------------------------------------- 客户本地时间
def test_local_now_differs_by_customer_timezone():
    utc = datetime(2026, 12, 2, 7, 0, tzinfo=timezone.utc)   # 洛杉矶 12-01 23:00 / 东京 16:00
    assert clock.local_now(_User("America/Los_Angeles"), utc) == datetime(2026, 12, 1, 23, 0)
    assert clock.local_now(_User("Asia/Tokyo"), utc) == datetime(2026, 12, 2, 16, 0)


def test_user_tz_falls_back_when_missing_or_invalid():
    default = _User("")           # 档案没填 → 默认时区
    broken = _User("Mars/Olympus")  # 写错 → 也不许炸，回落
    utc = datetime(2026, 12, 2, 7, 0, tzinfo=timezone.utc)
    assert clock.local_now(default, utc) == clock.local_now(broken, utc)


def test_local_now_accepts_naive_reference_as_app_tz():
    """调用方传 naive（老代码常见）也要得到同一个时间点，不能当成 UTC。"""
    naive = datetime(2026, 12, 2, 15, 0)          # APP_TZ 的 15:00 = 07:00 UTC
    aware = datetime(2026, 12, 2, 7, 0, tzinfo=timezone.utc)
    u = _User("America/Los_Angeles")
    assert clock.local_now(u, naive) == clock.local_now(u, aware)


# ---------------------------------------------------------------- 日切
def test_day_start_is_customer_local_midnight():
    u = _User("America/Los_Angeles")
    # 洛杉矶 12-01 23:30 = 12-02 07:30 UTC；当地日切应回到 12-01 00:00 PST = 08:00 UTC
    start = clock.day_start_utc(u, datetime(2026, 12, 2, 7, 30, tzinfo=timezone.utc))
    assert start == datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)


def test_day_start_handles_dst_transition():
    """美西 2026-03-08 进入夏令时：那一天只有 23 小时。

    用 `now - timedelta(days=1)` 算日切会差一小时，这就是必须走 zoneinfo 的原因。
    """
    u = _User("America/Los_Angeles")
    d8 = clock.day_start_utc(u, datetime(2026, 3, 8, 12, 0, tzinfo=timezone.utc))   # PST -8
    d9 = clock.day_start_utc(u, datetime(2026, 3, 9, 12, 0, tzinfo=timezone.utc))   # PDT -7
    assert d8 == datetime(2026, 3, 8, 8, 0, tzinfo=timezone.utc)
    assert d9 == datetime(2026, 3, 9, 7, 0, tzinfo=timezone.utc)
    assert d9 - d8 == timedelta(hours=23)


def test_day_start_same_for_any_hour_of_that_day():
    u = _User("Europe/Berlin")
    early = clock.day_start_utc(u, datetime(2026, 12, 2, 0, 30, tzinfo=timezone.utc))
    late = clock.day_start_utc(u, datetime(2026, 12, 2, 22, 30, tzinfo=timezone.utc))
    assert early == late


# ---------------------------------------------------------------- 地址推断
def test_infer_timezone_from_receiver_address():
    assert clock.infer_timezone(
        address="1420 Market St, Apt 5B, San Francisco, CA 94103, USA") == "America/Los_Angeles"
    assert clock.infer_timezone(address="Torstraße 88, 10119 Berlin, Germany") == "Europe/Berlin"
    assert clock.infer_timezone(address="88 Nanjing Rd, Shanghai, China") == "Asia/Shanghai"


def test_infer_timezone_refuses_multi_timezone_country_without_region():
    """美国看不到州就留空 —— 猜错时区比不猜更糟（会把客户的深夜当白天）。"""
    assert clock.infer_timezone(address="1 Main St, USA") == ""
    assert clock.infer_timezone(address="") == ""


def test_infer_timezone_region_code_not_confused_by_country_name():
    # "CANADA" 里含 "CA"，不能被当成加州的州代码
    assert clock.infer_timezone(address="1 King St, Toronto, ON, Canada") == "America/Toronto"


# ---------------------------------------------------------------- 自检
def test_describe_mentions_configured_zone():
    text = clock.describe()
    assert "APP_TZ=" in text and "默认客户时区=" in text
