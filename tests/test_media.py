"""输入区「相册」：上传接口与图片消息链路。

覆盖点：
- 真实图片按文件头放行（jpg/png/webp），伪装成图片的 HTML/SVG 一律拒；
- 大小上限与空文件；
- 上传接口会真解码（Pillow verify）：伪造文件头的垃圾文件过不了这关；
- 消息里的图片地址只认本服务发的（外链、javascript: 直接 422）；
- 图片落库到 message.media_url，/session 回放能带回来。
"""
from __future__ import annotations

import io

import pytest

from app.dispatcher import dispatcher
from tests.conftest import chat, session_headers


def _tiny(fmt: str) -> bytes:
    """用 Pillow 生成 2x2 真图：上传接口现在会全量解码校验，假图过不了。"""
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (2, 2), (255, 128, 64)).save(buf, format=fmt)
    return buf.getvalue()


JPEG = _tiny("JPEG")
PNG = _tiny("PNG")
try:
    WEBP = _tiny("WEBP")
except Exception:  # noqa: BLE001  Pillow 没编 webp 支持时退回只验文件头（服务端同样不深验 webp）
    WEBP = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"\x00" * 64


@pytest.fixture()
def upload_dir(tmp_path, monkeypatch):
    """把上传目录指到临时目录：别把测试图片写进 data/uploads（会跟着演示数据一起留着）。"""
    from app.api import upload

    monkeypatch.setattr(upload, "UPLOAD_DIR", tmp_path)
    return tmp_path


def _post(client, data: bytes, name: str = "photo.jpg", ctype: str = "image/jpeg"):
    return client.post("/upload/image", files={"file": (name, data, ctype)})


def test_upload_jpeg_returns_url_and_writes_file(client, upload_dir):
    r = _post(client, JPEG)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["url"].startswith("/uploads/") and body["url"].endswith(".jpg")
    assert body["size"] == len(JPEG)
    assert (upload_dir / body["url"].rsplit("/", 1)[-1]).read_bytes() == JPEG


def test_upload_png_and_webp(client, upload_dir):
    assert _post(client, PNG, "a.png", "image/png").json()["url"].endswith(".png")
    assert _post(client, WEBP, "a.webp", "image/webp").json()["url"].endswith(".webp")


def test_rejects_html_disguised_as_image(client, upload_dir):
    """文件名和 Content-Type 都是客户端说了算，只认文件头。"""
    r = _post(client, b"<html><script>alert(1)</script></html>", "evil.jpg", "image/jpeg")
    assert r.status_code == 400
    assert r.json()["code"] == "UNSUPPORTED_IMAGE"


def test_rejects_svg(client, upload_dir):
    # SVG 能带脚本，同源打开就是存储型 XSS，白名单里没有它
    r = _post(client, b"<svg xmlns='http://www.w3.org/2000/svg'/>", "x.svg", "image/svg+xml")
    assert r.status_code == 400


def test_rejects_empty_and_oversize(client, upload_dir):
    assert _post(client, b"").status_code == 400
    big = JPEG + b"\x00" * (5 * 1024 * 1024)
    assert _post(client, big).status_code == 400
    assert _post(client, big).json()["code"] == "FILE_TOO_LARGE"


def test_chat_rejects_foreign_image_url(client):
    for bad in ("https://example.com/a.jpg", "javascript:alert(1)", "/uploads/../../app.js"):
        r = client.post("/chat", json={"content": "看图", "stream": False, "image_url": bad})
        assert r.status_code == 422, bad


def test_image_message_is_stored_and_replayed(client, upload_dir):
    url = _post(client, JPEG).json()["url"]
    # 只发图不打字：content 为空也要受理
    d = chat(client, "", image_url=url)
    assert d.get("session_id"), d
    sid = d["session_id"]
    data = client.get(f"/session/{sid}", headers=session_headers(sid)).json()
    mine = [m for m in data["messages"] if m["role"] == "user"]
    assert mine and mine[-1]["media_url"] == url


def test_image_only_gets_a_definite_reply_without_running_the_graph(client, upload_dir, monkeypatch):
    """只发图不打字：不进图、不猜意图。

    以前给流水线塞一句「客户发来一张图片」占位再让模型接，路由判不出来，客户
    拿到的是通用兜底「我没完全抓住您的意思」——他明明发了张照片。
    """
    def _boom(*a, **k):
        raise AssertionError("只发图不该进图")

    monkeypatch.setattr(dispatcher.graph, "ainvoke", _boom)
    url = _post(client, PNG).json()["url"]
    d = chat(client, "", image_url=url)
    assert d["answer"] == dispatcher.IMAGE_ONLY_REPLY
    assert d["intent"] == "图片" and d["route"] == "image_received"
    assert d.get("trace_id"), "只发图也要有追踪号（点👎报障用）"
    assert not d.get("fault"), "这是正常路径，不是故障"
    # 文案里要说清「看不了图」与下一步，别让客户以为系统没收到
    assert "图片收到了" in d["answer"] and "转人工" in d["answer"]
    # 历史里这一轮用户侧只有图，没有占位文字
    sid = d["session_id"]
    mine = [m for m in client.get(f"/session/{sid}", headers=session_headers(sid)).json()["messages"]
            if m["role"] == "user"]
    assert mine[-1]["content"] == "" and mine[-1]["media_url"] == url


def test_image_with_text_still_runs_the_graph(client, upload_dir):
    """带字发图走正常链路：字是要办的事，图是证据，不能被只发图的短路吞掉。"""
    url = _post(client, PNG).json()["url"]
    d = chat(client, "你好", image_url=url)
    assert d.get("answer") and d["answer"] != dispatcher.IMAGE_ONLY_REPLY
    assert d.get("intent") != "图片"


def test_image_only_stream_path_emits_tokens_and_done(client, upload_dir):
    """流式走同一条短路：打字机切片 + done，前端不用等 done 才显示。"""
    import json

    url = _post(client, PNG).json()["url"]
    r = client.post("/chat", json={"content": "", "image_url": url, "stream": True})
    body = r.text
    assert '"event": "route"' in body and "image_received" in body
    assert '"event": "token"' in body, "定稿文案要切片补间，不能整段下发"
    done = [json.loads(line[5:]) for line in body.splitlines()
            if line.startswith("data:") and '"event": "done"' in line]
    assert done and done[-1]["intent"] == "图片" and done[-1]["assistant_message_id"]
    assert '"event": "error"' not in body



def test_rejects_forged_header_junk(client, upload_dir):
    """伪造文件头的垃圾（开头对、内容不是图）：真解码校验拦下，别让它落盘当碎图。"""
    junk = b"\xff\xd8\xff\xe0" + b"JUNKJUNKJUNK" * 16
    r = _post(client, junk, "fake.jpg", "image/jpeg")
    assert r.status_code == 400, r.text
    assert r.json()["code"] == "UNSUPPORTED_IMAGE"
    assert not list(upload_dir.iterdir()), "被拒的文件不该落盘"
