"""语音输入接口：客户页麦克风 → 录音上传 → 返回文字。

与 `/upload/image` 的取舍一致：
- 音频**不落盘**，也不进消息体——`message.content` 只存转写后的文字，
  会话历史、LLM 上下文、客服回放都不背一坨 base64；
- 类型按**文件头**判断，不信 Content-Type 与扩展名（都是客户端随便填的）；
- 三层成本闸：512KB 上限（60s 录音只有 ~240KB）+ 按 IP 每分钟限流 +
  进程内每日总次数配额。前两层挡不住"换 IP"，公开演示页被扫到就是一串账单。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, File, Request, UploadFile

from app.core import metrics
from app.core.config import settings
from app.core.exceptions import BizError
from app.core.executors import run_heavy
from app.core.quota import DailyQuota
from app.core.ratelimit import RateLimiter, client_key, enforce
from app.services import asr as asr_svc

router = APIRouter(tags=["语音"])

# 正常用户一分钟说不完 10 段话；脚本刷接口会立刻撞上
_limiter = RateLimiter(settings.asr_rate_per_min, 60)

# 进程内日配额：IP 层挡不住换 IP 刷，公开演示页被扫到就是一串账单。
_quota = DailyQuota("asr")


def _take_quota(key: str) -> bool:
    """领一次今日额度。limit<=0 表示关闭；跨天按 APP_TZ 的日期重置。

    按来源分桶：单个 IP 最多吃掉全局额度的 1/5。只靠全局上限时，一个换 IP 的脚本
    把 2000 次用完之后，当天所有正常客户都收不到语音转写。
    """
    return _quota.take(settings.asr_daily_limit, key=key)


def _reset_quota() -> None:
    """测试用：把日配额清零。"""
    _quota.reset()


def sniff_audio(head: bytes) -> str | None:
    """文件头 → MIME。认不出就 None，绝不去猜。

    各浏览器的真实产物：Chrome/Firefox/Android 是 webm(opus)，Safari/iOS 是 mp4(aac)，
    老设备可能给 ogg；wav / mp3 主要给手工测试与第三方调用留口子。
    """
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "audio/webm"
    if head.startswith(b"OggS"):
        return "audio/ogg"
    if head[4:8] == b"ftyp":
        return "audio/mp4"
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return "audio/wav"
    # MP3 帧同步是 11 个 1：0xFF + (0xE0~0xFF)。只认 0xFB/0xF3/0xF2 会漏掉
    # 0xFA / 0xF4 这些同样合法的帧头（不同码率/采样率组合）
    if head.startswith(b"ID3") or (len(head) > 1 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return "audio/mpeg"
    return None


@router.post("/asr", summary="语音转文字（客户输入区按住说话）")
async def transcribe(request: Request, file: UploadFile = File(...)) -> dict:
    enforce(_limiter, request, "asr")
    if not asr_svc.enabled():
        # 前端本就不该显示麦克风（/meta 的 voice=false）。走到这里说明页面缓存了旧配置，
        # 明确回 503 让它下次刷新时把按钮收起来，而不是给一个永远失败的按钮。
        metrics.inc("asr_requests_total", result="disabled")
        raise BizError("ASR_DISABLED", "语音识别暂未开放，请用文字输入", 503)

    # 配额在文件校验之前扣：无效请求也计数，避免用空文件把检查逻辑刷穿
    if not _take_quota(client_key(request)):
        metrics.inc("asr_requests_total", result="quota")
        raise BizError("ASR_QUOTA_EXCEEDED", "今天的语音识别次数用完了，请改用文字输入", 503)

    # 多读 1 字节判断「超了」，不必把超大文件整个读进内存
    data = await file.read(settings.asr_max_bytes + 1)
    if not data:
        metrics.inc("asr_requests_total", result="empty")
        raise BizError("EMPTY_FILE", "没有录到声音，请再说一次")
    if len(data) > settings.asr_max_bytes:
        metrics.inc("asr_requests_total", result="too_large")
        raise BizError("FILE_TOO_LARGE", "这段话太长了，控制在 60 秒内更好识别")

    mime = sniff_audio(data[:16])
    if not mime:
        metrics.inc("asr_requests_total", result="bad_type")
        raise BizError("UNSUPPORTED_AUDIO", "这个音频格式识别不了，请改用文字输入")

    started = time.monotonic()
    # 转写是同步阻塞的 HTTP 调用，最长 30s：走 heavy_pool，别让它占住默认 executor
    # 拖慢 /chat 的会话预校验（见 core/executors.py）。
    try:
        text = await run_heavy(asr_svc.transcribe, data, mime)
    except BizError as e:
        # 上游失败 / 空结果也是"用掉了额度"的一种结果，按错误码分开计数便于告警
        metrics.inc("asr_requests_total", result="error", code=e.code)
        raise

    metrics.inc("asr_requests_total", result="ok")
    metrics.observe("asr_duration_seconds", time.monotonic() - started)
    return {"text": text[:settings.max_message_chars]}
