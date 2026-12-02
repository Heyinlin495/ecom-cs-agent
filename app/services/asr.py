"""语音转文字：客户页输入区「按住说话」。

为什么不用浏览器自带的 Web Speech API：
Chrome / Edge 的原生识别把音频送到 Google 云端，国内网络直接 `network` 报错，
而且失败是静默的——用户按住说了半天，输入框里什么也没出现，还以为是页面坏了。
这里统一走百炼 `qwen3-asr-flash`（OpenAI 兼容 chat/completions + input_audio），
key 与主模型共用，跨境客户说英语 / 西语 / 日语也能认。

音频**不落盘**：字节进来转成 base64 data URI，识别完即弃。
没有真 key / LLM_MODE=mock 时 `enabled()` 为 False，前端不会渲染麦克风按钮——
2026-11 那次就是因为把 Mock ASR 接到录音上（每句都转成同一句固定话术）把入口撤掉的。
"""
from __future__ import annotations

import base64
import time
from functools import lru_cache

from openai import OpenAI

from app.core.config import settings
from app.core.exceptions import BizError
from app.core.logger import get_logger

log = get_logger("asr")


def _api_key() -> str:
    return (settings.asr_api_key or settings.api_key or "").strip()


def _base_url() -> str | None:
    return (settings.asr_base_url or settings.base_url or "").strip() or None


def enabled() -> bool:
    """语音输入是否可用。`off` 一票否决；`auto` 还要求在线模式 + 有 key。"""
    mode = (settings.asr_mode or "auto").strip().lower()
    if mode == "off":
        return False
    if not _api_key():
        return False
    if mode == "auto" and (settings.llm_mode or "").strip().lower() == "mock":
        return False
    return True


@lru_cache(maxsize=1)
def _client() -> OpenAI:
    return OpenAI(api_key=_api_key(), base_url=_base_url(),
                  timeout=settings.asr_timeout, max_retries=1)


def transcribe(data: bytes, mime: str) -> str:
    """把一段音频识别成文字。同步调用，端点里必须放线程池（见 api/asr.py）。"""
    if not enabled():
        raise BizError("ASR_DISABLED", "语音识别未启用，请用文字输入", 503)
    if not data:
        raise BizError("EMPTY_FILE", "没有录到声音，请再说一次")

    data_uri = f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
    # asr_options 用 extra_body 传：它是百炼的扩展字段，openai SDK 的 typed dict 里没有。
    # language 留空 = 让模型自己判语种（跨境店铺会遇到英/西/日/韩混着说）。
    asr_options: dict = {"enable_itn": True}
    if (settings.asr_language or "").strip():
        asr_options["language"] = settings.asr_language.strip()

    started = time.monotonic()
    try:
        resp = _client().chat.completions.create(
            model=settings.asr_model,
            messages=[{
                "role": "user",
                "content": [{"type": "input_audio", "input_audio": {"data": data_uri}}],
            }],
            stream=False,
            extra_body={"asr_options": asr_options},
        )
        text = (resp.choices[0].message.content or "").strip()
    except BizError:
        raise
    except Exception as e:  # noqa: BLE001
        # 只记类型与摘要：异常里可能带 base_url / 请求体片段，别把 key 附近的上下文写进日志
        log.warning("语音转写失败 bytes=%d mime=%s err=%s: %s",
                    len(data), mime, type(e).__name__, str(e)[:200])
        raise BizError("ASR_FAILED", "语音识别暂时不可用，请改用文字输入", 502) from e

    log.info("语音转写完成 bytes=%d mime=%s chars=%d cost=%.2fs",
             len(data), mime, len(text), time.monotonic() - started)
    if not text:
        # 静音 / 纯噪声：模型会返回空串。这不是故障，给用户可以自己处理的一句话。
        raise BizError("ASR_EMPTY", "没听清，请再说一次，或改用文字输入")
    return text
