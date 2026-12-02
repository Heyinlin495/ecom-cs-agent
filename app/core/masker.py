"""
敏感信息脱敏：手机号、固话、身份证号、详细地址、邮箱。
在三个环节统一使用：送入 LLM 之前、写日志时、返回给前端时。
"""
from __future__ import annotations

import re

# 手机号：1 开头 11 位
_PHONE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
# 国际号码：+国家码 + 7~14 位数字（可含空格 / 连字符），如 +1 415 555 0132
_INTL_PHONE = re.compile(r"(?<![\d+])(\+\d{1,3}[\s\-]?\d[\d\s\-]{5,15}\d)(?!\d)")
# 英文街道地址：门牌号 + 街道名 + 类型词，后面跟着逗号（地址特征）
# 跨境订单的收货地址是这类格式，中文省市区那条正则对它完全无效
_STREET_EN = re.compile(
    r"\b\d{1,6}\s+[A-Za-z][A-Za-z\s]{2,30}?\s"
    r"(?:St|Street|Ave|Avenue|Rd|Road|Blvd|Boulevard|Ln|Lane|Dr|Drive|Way|Ct|Court|Pl|Place)\b(?=\s*,)"
)
# 固话：区号-号码，可选分机
_TEL = re.compile(r"(?<!\d)(0\d{2,3}-\d{7,8}(?:-\d{1,4})?)(?!\d)")
# 身份证：15 或 18 位
_ID_CARD = re.compile(r"(?<![\dXx])(\d{17}[\dXx]|\d{15})(?![\dXx])")
# 邮箱
_EMAIL = re.compile(r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*(@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")
# 详细地址：省/市/区 后面跟路/街/道/号/小区/栋/室等，尽量保守，避免误伤
_ADDRESS = re.compile(
    r"([一-龥]{2,}(?:省|市|区|县|镇))"      # 省市区
    r"([一-龥A-Za-z0-9]{2,}(?:路|街|道|巷|弄|大道)[一-龥A-Za-z0-9]{0,15}?(?:号|栋|幢|座|单元|室|楼)?)"
)


def mask_phone(text: str) -> str:
    return _PHONE.sub(lambda m: m.group(1)[:3] + "****" + m.group(1)[7:], text)


def mask_tel(text: str) -> str:
    return _TEL.sub(lambda m: m.group(1)[:-4] + "****", text)


def mask_id_card(text: str) -> str:
    return _ID_CARD.sub(lambda m: m.group(1)[:4] + "**********" + m.group(1)[-2:], text)


def mask_email(text: str) -> str:
    return _EMAIL.sub(lambda m: m.group(1)[:1] + "***" + m.group(2), text)


def mask_intl_phone(text: str) -> str:
    """国际号码脱敏：保留国家码与末 4 位（+1 **** 0132），中间打码。"""
    def _rep(m: re.Match) -> str:
        raw = m.group(1)
        digits = re.sub(r"\D", "", raw)
        cc = re.match(r"^\+\d{1,3}", raw)
        return f"{cc.group(0) if cc else ''} **** {digits[-4:]}".strip()

    return _INTL_PHONE.sub(_rep, text)


def mask_street_en(text: str) -> str:
    """英文街道地址脱敏：整段门牌 + 街道替换为 ***，只留城市与国家。"""
    return _STREET_EN.sub("***", text)


def mask_address(text: str) -> str:
    def _rep(m: re.Match) -> str:
        return m.group(1) + "****"
    return _ADDRESS.sub(_rep, text)


def mask_text(text: str) -> str:
    """对一段文本做全部脱敏处理。"""
    if not text:
        return text
    out = text
    out = mask_id_card(out)
    out = mask_phone(out)
    out = mask_tel(out)
    out = mask_email(out)
    out = mask_address(out)
    out = mask_street_en(out)
    out = mask_intl_phone(out)
    return out


def mask_obj(value):
    """递归脱敏结构化数据（dict / list / 字符串），用于工具参数、日志字段等。

    例：{"phone": "13800000001", "items": [{"addr": "湖南省长沙市麓谷大道 1 号"}]}
    """
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, dict):
        return {k: mask_obj(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_obj(v) for v in value]
    return value


def mask_phone_value(phone: str) -> str:
    """对结构化字段（如订单中的收货人手机号）脱敏：只保留能对单的头尾。

    早先只认国内 11 位手机号，非国内格式一律**原样返回** —— 跨境订单里
    `+1 415 555 0132` 会被整条发给模型、写进日志、回给浏览器。这是泄漏，不是兼容。

    注意先看有没有 `+`：`+1 415 555 0132` 去掉分隔符是 `14155550132`，
    11 位、1 开头、第二位 4，正好也符合国内手机号规则，按数字判断会判错。
    """
    if not phone:
        return phone
    text = phone.strip()
    digits = re.sub(r"\D", "", text)
    if len(digits) < 7:
        return phone
    if not text.startswith("+") and re.fullmatch(r"1[3-9]\d{9}", digits):
        return digits[:3] + "****" + digits[7:]        # 国内手机号：138****0001
    cc = re.match(r"^(\+\d{1,3})", text)              # 国际号码：+1 **** 0132
    return f"{cc.group(1) if cc else ''} **** {digits[-4:]}".strip()


def mask_address_value(addr: str) -> str:
    """对结构化地址脱敏：只保留省市区 / 城市国家，门牌与邮编写成 ***。

    海外地址没有中文省市区，原来的兜底是「前 6 个字符 + ***」——
    `1420 Market St` 只剩 `1420 M***`，门牌号还在，等于没脱敏。
    """
    if not addr:
        return addr
    m = re.match(r"^(.*?(?:省|市|区|县))", addr)
    if m:
        return m.group(1) + "***"
    parts = [p.strip() for p in addr.split(",") if p.strip()]
    if not parts:
        return addr
    out: list[str] = []
    for part in parts:
        # 含数字的段（门牌号 / 单元号 / 邮编）整段掩掉；城市、州名、国家保留
        piece = "***" if re.search(r"\d", part) else part
        if piece == "***" and out and out[-1] == "***":
            continue
        out.append(piece)
    return ", ".join(out)
