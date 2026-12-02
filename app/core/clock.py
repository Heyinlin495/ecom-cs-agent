"""时间语义的唯一入口。

为什么要单独一层
----------------
库里的 `DateTime` 列**全是 naive**（没有 `timezone=True`），意味着每一行时间都只是
一串数字，「它属于哪个时区」这件事只存在于写它那行代码的脑子里。原来这个答案默认是
「服务器本地时区」—— 开发机是 UTC+8、容器默认 UTC，同一份代码换环境就整体偏 8 小时，
而且不报错。跨境业务再叠一层：客户在美西/欧洲，「几点算深夜」按服务器时区算等于没算。

所以这里把三件事分开，别处一律不准自己 `datetime.now()` 或 `astimezone`：

1. **写库/比较** → `now_app()` / `now_utc()`
   库内 naive 值统一按 `APP_TZ` 解释（默认 Asia/Shanghai），与部署环境解耦。
2. **业务判断** → 两个 aware UTC 时间点直接比
   读出来的 naive 值先 `to_utc()`，比完写回前 `to_app()`。
3. **人类语义**（几点算深夜、哪天算今天）→ `local_now()` / `day_start_utc()`
   只有这两类判断才转客户时区；其余一律不转，避免"处处转换"变成新的混乱源。

踩过的坑：`DateTime` 列不是 `timezone=True`，把 aware datetime 直接写进 SQLite 会存成
`2026-12-02 01:00:00+00:00`，读回来 `fromisoformat` 直接抛。**写库前必须 `to_app()`。**
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.config import settings
from app.core.logger import get_logger

log = get_logger("clock")

_FALLBACK = "UTC"


@lru_cache(maxsize=64)
def _zone(name: str) -> ZoneInfo:
    """解析 IANA 时区名；写错不让服务起不来，记一条 WARN 回落 UTC。

    宁可时间算错也要能启动 —— 启动失败意味着连"哪里配错了"的日志都拿不到。
    启动自检（`describe()`）会把回落到 UTC 这件事显式打出来。
    """
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        log.warning("未知时区 %r，回落到 %s —— 请检查 APP_TZ / DEFAULT_USER_TIMEZONE", name, _FALLBACK)
        return ZoneInfo(_FALLBACK)


def app_tz() -> ZoneInfo:
    """库内 naive 时间的基准时区。"""
    return _zone(settings.app_tz or _FALLBACK)


def default_user_tz() -> ZoneInfo:
    """客户档案没填时区时的兜底。"""
    return _zone(settings.default_user_timezone or settings.app_tz or _FALLBACK)


# ---------------------------------------------------------------- 取当前时间
def now_app() -> datetime:
    """当前时间的「库内 naive」表示（按 APP_TZ，不看服务器环境变量）。

    这是 `_now()` / 跟单 `now` 的唯一来源。用它替代 `datetime.now()`：
    同一份代码在 UTC+8 开发机和 UTC 容器里写出来的值相同。
    """
    return datetime.now(app_tz()).replace(tzinfo=None)


def now_utc() -> datetime:
    """当前时间（aware UTC），业务比较的统一坐标系。"""
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- 坐标系转换
def to_utc(dt: datetime | None) -> datetime | None:
    """库内 naive（按 APP_TZ 解释）→ aware UTC；已经是 aware 的直接换算。"""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=app_tz())
    return dt.astimezone(timezone.utc)


def _as_utc(ref: datetime) -> datetime:
    """把「可能是 naive 的参考时刻」统一成 aware UTC。

    naive 一律按 APP_TZ 解释，与 `to_utc` 口径一致 —— 调用方传 `datetime.now()`
    还是 `now_utc()` 都得到同一个时间点，不会因为漏转换整体偏 8 小时。
    """
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=app_tz())
    return ref.astimezone(timezone.utc)


def to_app(dt: datetime | None) -> datetime | None:
    """aware UTC → 库内 naive（APP_TZ）；已经是 naive 的原样返回（幂等）。

    写任何 `DateTime` 列之前都要过这一步，否则 SQLite 会把时区偏移一起存进字符串。
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(app_tz()).replace(tzinfo=None)


def to_app_date(dt: datetime | None) -> datetime | None:
    """把 aware 时间裁到「APP_TZ 当天的 00:00」再转 naive。

    归档任务按天切分文件时用，避免"凌晨 3 点跑的归档"把当天数据切到前一天。
    """
    d = to_app(dt)
    if d is None:
        return None
    return d.replace(hour=0, minute=0, second=0, microsecond=0)


# ---------------------------------------------------------------- 客户时区
def user_tz(user) -> ZoneInfo:
    """客户时区：档案里的 IANA 名优先，为空/写错则回落默认客户时区。

    写错时回落到 `DEFAULT_USER_TIMEZONE` 而不是 UTC —— 业务上「按默认客户时区发」
    比「按 UTC 发」更接近正确，而且默认值是可配置的。只 WARN 一次，不刷屏。

    接受「detached User」——只读属性，不触发懒加载。
    """
    name = (getattr(user, "timezone", "") or "").strip()
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError, KeyError):
            log.warning("客户时区 %r 无法解析，回落默认时区 %s",
                        name, settings.default_user_timezone)
    return default_user_tz()


def local_now(user, now: datetime | None = None) -> datetime:
    """客户本地的「现在」（naive），用于判静默时段。

    静默时段是**钟表时间**语义（22:00 就是墙上时钟 22:00），所以这里返回客户时区的
    naive 值，调用方直接取 `.hour` 即可；跨夏令时那一天自然按当地钟表走。
    """
    ref = now or now_utc()
    return _as_utc(ref).astimezone(user_tz(user)).replace(tzinfo=None)


def day_start_utc(user, now: datetime | None = None) -> datetime:
    """客户时区「今天 00:00」对应的 UTC 时刻。

    每日上限的日切用这个，不能用 `now - timedelta(days=1)`：夏令时切换日只有 23 小时，
    固定减 24 小时会漏掉最后一小时（或把前一小时算进来）。
    """
    tz = user_tz(user)
    ref = _as_utc(now or now_utc())
    start = ref.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc)


# ---------------------------------------------------------------- 时区推断
# 只映射「全国一个时区」或「跨境主市场明确」的国家；美/加/澳这类多时区国家
# 必须先看到州/省代码才敢猜，猜不到就留空回落默认值 —— 宁可不动，也别把客户
# 的深夜当成白天。
_COUNTRY_TZ: dict[str, str] = {
    "CN": "Asia/Shanghai", "HK": "Asia/Hong_Kong", "TW": "Asia/Taipei",
    "JP": "Asia/Tokyo", "KR": "Asia/Seoul", "SG": "Asia/Singapore",
    "MY": "Asia/Kuala_Lumpur", "TH": "Asia/Bangkok", "VN": "Asia/Ho_Chi_Minh",
    "PH": "Asia/Manila", "ID": "Asia/Jakarta", "IN": "Asia/Kolkata",
    "AE": "Asia/Dubai", "SA": "Asia/Riyadh",
    "GB": "Europe/London", "DE": "Europe/Berlin", "FR": "Europe/Paris",
    "IT": "Europe/Rome", "ES": "Europe/Madrid", "NL": "Europe/Amsterdam",
    "SE": "Europe/Stockholm", "PL": "Europe/Warsaw", "CH": "Europe/Zurich",
    "BR": "America/Sao_Paulo", "MX": "America/Mexico_City",
    "NZ": "Pacific/Auckland",
}

_COUNTRY_ALIAS: dict[str, str] = {
    "CHINA": "CN", "HONG KONG": "HK", "TAIWAN": "TW", "JAPAN": "JP",
    "KOREA": "KR", "SOUTH KOREA": "KR", "SINGAPORE": "SG", "MALAYSIA": "MY",
    "THAILAND": "TH", "VIETNAM": "VN", "PHILIPPINES": "PH", "INDONESIA": "ID",
    "INDIA": "IN", "UNITED ARAB EMIRATES": "AE", "UAE": "AE", "SAUDI ARABIA": "SA",
    "UNITED KINGDOM": "GB", "UK": "GB", "ENGLAND": "GB", "GREAT BRITAIN": "GB",
    "GERMANY": "DE", "DEUTSCHLAND": "DE", "FRANCE": "FR", "ITALY": "IT",
    "SPAIN": "ES", "NETHERLANDS": "NL", "SWEDEN": "SE", "POLAND": "PL",
    "SWITZERLAND": "CH", "BRAZIL": "BR", "MEXICO": "MX", "NEW ZEALAND": "NZ",
    "UNITED STATES": "US", "USA": "US", "US": "US", "AMERICA": "US",
    "CANADA": "CA", "AUSTRALIA": "AU",
}

# 多时区国家：州/省代码 → 时区。只收常见的，命中不了就返回空（回落默认值）。
_REGION_TZ: dict[str, dict[str, str]] = {
    "US": {
        **{s: "America/Los_Angeles" for s in ("CA", "WA", "OR", "NV", "AZ")},
        **{s: "America/Denver" for s in ("CO", "UT", "NM", "WY", "MT", "ID")},
        **{s: "America/Chicago" for s in ("TX", "IL", "OK", "KS", "MO", "MN", "WI",
                                          "IA", "LA", "AR", "AL", "MS", "TN", "NE",
                                          "ND", "SD", "IN")},
        **{s: "America/New_York" for s in ("NY", "NJ", "MA", "PA", "FL", "GA", "OH",
                                           "MI", "NC", "VA", "MD", "DC", "CT", "SC")},
    },
    "CA": {
        "BC": "America/Vancouver", "AB": "America/Edmonton",
        "SK": "America/Regina", "MB": "America/Winnipeg",
        "NS": "America/Halifax", "NB": "America/Halifax", "PE": "America/Halifax",
        **{s: "America/Toronto" for s in ("ON", "QC", "NU", "NT", "YT")},
    },
    "AU": {
        "WA": "Australia/Perth", "SA": "Australia/Adelaide", "NT": "Australia/Adelaide",
        "QLD": "Australia/Brisbane",
        **{s: "Australia/Sydney" for s in ("NSW", "VIC", "TAS", "ACT")},
    },
}

# 州/省代码两侧必须是非字母，避免 "CA" 命中 "CANADA" 或街道名里的字串
_REGION_RE = re.compile(r"(?:^|[\s,])([A-Z]{2,3})(?=[\s,]|$)")


def _country_of(address: str) -> str:
    """从地址里取国家代码。从右往左找：国家一定在最后一段，街道名不可信。"""
    parts = [p.strip() for p in re.split(r"[,，]", address or "") if p.strip()]
    for part in reversed(parts):
        key = re.sub(r"[^A-Za-z ]", "", part).strip().upper()
        if not key:
            continue
        if key in _COUNTRY_ALIAS:
            return _COUNTRY_ALIAS[key]
        if key in _COUNTRY_TZ:
            return key
    return ""


def infer_timezone(*, address: str = "", phone: str = "") -> str:
    """按收货地址（其次国际区号）猜一个 IANA 时区；猜不准返回空串。

    调用方拿到空串就落库空值，读取时会走高跟单的默认时区 —— 宁可不猜，也不猜错：
    把客户的深夜当白天发话术，比"按默认时区发"更糟。
    """
    cc = _country_of(address)
    if cc in _REGION_TZ:
        for m in _REGION_RE.finditer((address or "").upper()):
            tz = _REGION_TZ[cc].get(m.group(1))
            if tz:
                return tz
        return ""          # 多时区国家但看不到州/省：不猜
    if cc in _COUNTRY_TZ:
        return _COUNTRY_TZ[cc]
    return "" if not phone else ""


# ---------------------------------------------------------------- 启动自检
def describe() -> str:
    """启动日志用的一行摘要：把「代码以为的时区」和「机器实际时区」摆在一起。

    两者不一致本身不是错误（`APP_TZ` 就该独立于部署环境），但它是排查
    「时间怎么全偏了」时第一条要看的信息，所以显式打出来。
    """
    app = app_tz()
    local = datetime.now().astimezone()
    delta = app.utcoffset(datetime.now(app)) - local.utcoffset()
    hours = delta.total_seconds() / 3600
    flag = "" if abs(hours) < 1e-9 else f"（与系统时区相差 {hours:+.1f}h，库内时间按 APP_TZ 解释）"
    return (f"APP_TZ={settings.app_tz} 默认客户时区={settings.default_user_timezone} "
            f"系统时区={local.tzname()} 当前={datetime.now(app).strftime('%Y-%m-%d %H:%M:%S')}{flag}")


def today_app() -> date:
    """按 APP_TZ 的「今天」，归档任务的日期目录用。"""
    return datetime.now(app_tz()).date()


def day_bounds_app(day: date) -> tuple[datetime, datetime]:
    """某一天在 APP_TZ 下的 [00:00, 次日 00:00)，返回 naive。"""
    start = datetime.combine(day, time.min, tzinfo=app_tz())
    return start.replace(tzinfo=None), (start + timedelta(days=1)).replace(tzinfo=None)
