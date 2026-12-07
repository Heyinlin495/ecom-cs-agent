"""客户上传图片（输入区「相册」入口）。

为什么不让前端把 base64 直接塞进消息 JSON：
- 一张手机原图 base64 后 3–8MB，SSE 请求体和日志会一起膨胀；
- message.content 是 TEXT，把 data URL 写进去等于让会话历史、LLM 上下文、
  客服回放都背着一坨 base64。
所以先落盘换一个 URL，消息里只带 URL。

安全约束（发布前不要放宽）：
- 只收 jpg / png / webp，并且**按文件头**判断 —— Content-Type 是客户端随便填的；
- 不用客户端的文件名与扩展名：`../../x.html`、`.svg`（可执行脚本）落到同源目录
  就是存储型 XSS，扩展名一律按真实类型回填；
- 5MB 上限 + 按 IP 限流，避免变成免费图床；
- 目录与文件名全部由服务端生成，客户端只拿到一个不透明的 URL。
"""
from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Request, UploadFile

from app.core.config import ROOT_DIR, settings
from app.core.exceptions import BizError
from app.core.quota import DailyQuota
from app.core.ratelimit import RateLimiter, client_key, enforce

router = APIRouter(tags=["上传"])

# 客户一次对话发不了几张图；给 20 张/分钟足够，也能挡住脚本刷图床
_upload_limiter = RateLimiter(20, 60)
# 日配额：IP 限流挡不住换 IP 刷 —— 5MB × 20 张/分钟 × 一天，靠限流是挡不住的，
# 磁盘会被灌满后才由运维发现。跨天按 APP_TZ 重置。
_quota = DailyQuota("upload")

MAX_BYTES = 5 * 1024 * 1024
UPLOAD_DIR = ROOT_DIR / "data" / "uploads"

# 文件头 → 扩展名。只看前 12 字节，不解析整张图（解码图片是另一类攻击面）。
_SIGNATURES: list[tuple[bytes, str]] = [
    (b"\xff\xd8\xff", "jpg"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"RIFF", "webp"),          # 还要在偏移 8 处校验 WEBP
]
_MIME = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


def sniff(head: bytes) -> str | None:
    """按文件头判断真实图片类型；认不出就是 None（不做任何猜测）。"""
    for sig, ext in _SIGNATURES:
        if not head.startswith(sig):
            continue
        if ext == "webp" and head[8:12] != b"WEBP":
            continue
        return ext
    return None


def is_allowed_url(url: str | None) -> bool:
    """消息里带的图片地址必须是本服务上传接口发的，别的一律不认。"""
    from app.core.media import is_allowed_image_url

    return is_allowed_image_url(url)


@router.post("/upload/image", summary="上传聊天图片（相册）")
async def upload_image(request: Request, file: UploadFile = File(...)) -> dict:
    enforce(_upload_limiter, request, "upload")
    # 按来源分桶：单个 IP 最多吃掉全局额度的 1/5，避免一个脚本换 IP 把当天额度用光后
    # 所有正常客户都传不了图（见 core/quota.py）。
    if not _quota.take(settings.upload_daily_limit, key=client_key(request)):
        raise BizError("UPLOAD_QUOTA_EXCEEDED", "今天的图片上传数量已达上限，请明天再试", 503)
    # 多读 1 字节用来判断「超了」，不必把超大文件整个读进内存
    data = await file.read(MAX_BYTES + 1)
    if not data:
        raise BizError("EMPTY_FILE", "图片是空的，重新选一张试试")
    if len(data) > MAX_BYTES:
        raise BizError("FILE_TOO_LARGE", "图片不能超过 5MB，建议压缩后再发")
    ext = sniff(data[:16])
    if not ext:
        raise BizError("UNSUPPORTED_IMAGE", "只支持 JPG / PNG / WebP 图片")

    # 文件头可以伪造：一个改了扩展名的文本块也能带 \xff\xd8\xff 开头落盘，
    # 客户端只会显示碎图。Pillow 全量解码校验（verify 只读不改），拦掉损坏/伪造文件。
    # 解码几毫秒级，放线程里跑；Pillow 缺失时跳过（前端本就有首字占位兜底）。
    if ext in ("jpg", "png"):
        def _verify() -> bool:
            try:
                from io import BytesIO

                from PIL import Image

                with Image.open(BytesIO(data)) as im:
                    im.verify()          # 只校验不解码像素，截断/损坏文件在这里抛异常
                return True
            except ImportError:
                return True              # 环境没装 Pillow：退回只验文件头
            except Exception:            # noqa: BLE001  解码失败 = 文件不是它声称的东西
                return False

        if not await asyncio.to_thread(_verify):
            raise BizError("UNSUPPORTED_IMAGE", "这张图片似乎已损坏，重新选一张试试")

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.{ext}"
    path: Path = UPLOAD_DIR / name
    # 写盘放线程里：5MB 在慢盘上也能占住事件循环几十毫秒，对话高峰期不值得
    await asyncio.to_thread(path.write_bytes, data)
    return {"url": f"/uploads/{name}", "size": len(data), "type": _MIME[ext]}
