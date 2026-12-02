"""客户页语音输入：/asr 的开关、格式校验、限流与错误映射。

真实识别走百炼（真花钱、要外网），测试里不碰网络：
- 开关、格式、大小、限流直接打接口；
- 成功路径把 `asr_svc.transcribe` 换成假实现；
- 错误映射单独测 transcribe（空结果 / 上游异常）。
"""
from __future__ import annotations

import pytest

from app.api import asr as asr_api
from app.core.config import settings
from app.core.exceptions import BizError
from app.core.ratelimit import RateLimiter
from app.services import asr as asr_svc

# 只保留文件头：接口只按文件头判类型，不需要真音频
WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 64
WAV = b"RIFF" + b"\x00\x00\x00\x00" + b"WAVE" + b"\x00" * 64
M4A = b"\x00\x00\x00\x18ftypM4A " + b"\x00" * 64


def _post(client, data=WEBM, name="voice.webm", ctype="audio/webm"):
    return client.post("/asr", files={"file": (name, data, ctype)})


@pytest.fixture()
def voice_on(monkeypatch):
    """把 ASR 强行打开（测试环境是 LLM_MODE=mock，默认是关的）。"""
    monkeypatch.setattr(settings, "asr_mode", "api")
    monkeypatch.setattr(settings, "asr_api_key", "sk-test")
    monkeypatch.setattr(asr_api, "_limiter", RateLimiter(1000, 60))


@pytest.fixture()
def quota_reset():
    """配额是进程级全局状态：每个用例前后都清零，别让前一个用例把后一个饿死。"""
    asr_api._reset_quota()
    yield
    asr_api._reset_quota()


def test_meta_hides_voice_in_mock_mode(client):
    """mock 模式没有真实 ASR：`voice` 必须是 false，前端据此不渲染麦克风。"""
    m = client.get("/meta").json()
    assert m["voice"] is False
    assert m["voice_seconds"] == settings.asr_max_seconds


def test_asr_disabled_returns_503(client):
    r = _post(client)
    assert r.status_code == 503
    assert r.json()["code"] == "ASR_DISABLED"


def test_sniff_audio_accepts_browser_formats():
    # Chrome/Firefox/Android → webm；Safari/iOS → mp4；测试与第三方 → wav/ogg
    assert asr_api.sniff_audio(WEBM) == "audio/webm"
    assert asr_api.sniff_audio(M4A) == "audio/mp4"
    assert asr_api.sniff_audio(WAV) == "audio/wav"
    assert asr_api.sniff_audio(b"OggS____") == "audio/ogg"
    assert asr_api.sniff_audio(b"<html>not audio") is None


def test_sniff_audio_mp3_frame_variants():
    """MP3 帧同步是 11 个 1：0xFF + 0xE0~0xFF，不能只认 0xFB/0xF3/0xF2。"""
    for second in (0xFB, 0xF3, 0xF2, 0xFA, 0xF4, 0xF6, 0xE0, 0xFF):
        assert asr_api.sniff_audio(bytes([0xFF, second]) + b"\x00" * 8) == "audio/mpeg"
    # 0xD0 的同步位不成立，不能误判
    assert asr_api.sniff_audio(b"\xff\xd0" + b"\x00" * 8) is None


def test_rejects_empty_unknown_and_oversize(client, voice_on):
    assert _post(client, b"").json()["code"] == "EMPTY_FILE"
    assert _post(client, b"hello world").json()["code"] == "UNSUPPORTED_AUDIO"
    big = WEBM + b"\x00" * settings.asr_max_bytes
    r = _post(client, big)
    assert r.status_code == 400
    assert r.json()["code"] == "FILE_TOO_LARGE"


def test_returns_transcription(client, voice_on, monkeypatch):
    seen = {}

    def fake(data, mime):
        seen["mime"] = mime
        return "我的订单到哪了"

    monkeypatch.setattr(asr_svc, "transcribe", fake)
    r = _post(client)
    assert r.status_code == 200, r.text
    assert r.json()["text"] == "我的订单到哪了"
    assert seen["mime"] == "audio/webm"      # 文件头判出来的类型，不是客户端给的


def test_rate_limited(client, voice_on, monkeypatch):
    monkeypatch.setattr(asr_api, "_limiter", RateLimiter(1, 60))
    monkeypatch.setattr(asr_svc, "transcribe", lambda d, m: "嗯")
    assert _post(client).status_code == 200
    assert _post(client).json()["code"] == "RATE_LIMITED"


def test_daily_quota_stops_the_billing(client, voice_on, quota_reset, monkeypatch):
    """IP 限流挡不住换 IP：日配额是最后一道闸，超了直接 503，不再调模型。"""
    monkeypatch.setattr(settings, "asr_daily_limit", 2)
    calls = []
    monkeypatch.setattr(asr_svc, "transcribe", lambda d, m: calls.append(1) or "好的")

    assert _post(client).status_code == 200
    assert _post(client).status_code == 200
    r = _post(client)
    assert r.status_code == 503
    assert r.json()["code"] == "ASR_QUOTA_EXCEEDED"
    assert len(calls) == 2      # 第三次根本没到模型


def test_asr_metrics_recorded(client, voice_on, quota_reset, monkeypatch):
    """ASR 全挂要能在 /metrics 里看出来，而不是靠用户投诉。"""
    from app.core import metrics

    monkeypatch.setattr(asr_svc, "transcribe", lambda d, m: "好的")
    assert _post(client).status_code == 200
    snap = metrics.snapshot()
    assert 'asr_requests_total{result="ok"}' in snap["counters"]
    assert any(k.startswith("asr_duration_seconds") for k in snap["summaries"])


def _fake_client(monkeypatch, *, text: str = "", exc: Exception | None = None) -> None:
    class Completions:
        def create(self, **kwargs):
            if exc:
                raise exc

            class Msg:
                content = text

            class Choice:
                message = Msg()

            class Resp:
                choices = [Choice()]

            return Resp()

    class Chat:
        completions = Completions()

    class Client:
        chat = Chat()

    monkeypatch.setattr(asr_svc, "_client", lambda: Client())


def test_transcribe_maps_empty_result(voice_on, monkeypatch):
    """静音 / 纯噪声：模型回空串，这不是故障，要给用户能自己处理的一句话。"""
    _fake_client(monkeypatch, text="   ")
    with pytest.raises(BizError) as e:
        asr_svc.transcribe(WEBM, "audio/webm")
    assert e.value.code == "ASR_EMPTY"
    assert e.value.status_code == 400


def test_transcribe_maps_upstream_error(voice_on, monkeypatch):
    _fake_client(monkeypatch, exc=RuntimeError("upstream boom"))
    with pytest.raises(BizError) as e:
        asr_svc.transcribe(WEBM, "audio/webm")
    assert e.value.code == "ASR_FAILED"
    assert e.value.status_code == 502
