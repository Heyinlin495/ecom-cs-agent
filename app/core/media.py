"""聊天图片的地址约定。

上传接口（app/api/upload.py）发出去的 URL 与消息入参（CHAT_REQUEST.image_url）
必须用同一份规则：两处各写一遍正则，早晚会有一边放宽。这里只放「什么样的地址算数」，
落盘、校验文件头等逻辑仍在上传接口里。
"""
from __future__ import annotations

import re

# /uploads/<32 位十六进制>.<jpg|png|webp>
# 只认本服务生成的文件名：挡住 javascript:、外链、以及 /app/ 下的脚本路径。
# 发布前不要放宽成「任意 /uploads/ 开头」——`/uploads/../../app.js` 也是那个前缀。
IMAGE_URL_RE = re.compile(r"^/uploads/[a-f0-9]{32}\.(?:jpg|png|webp)$")


def is_allowed_image_url(url: str | None) -> bool:
    return bool(url and IMAGE_URL_RE.match(url))
