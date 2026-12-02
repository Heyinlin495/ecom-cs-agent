"""回答文本的展示清理。

模型经常无视「不要用 Markdown」的指令，把 `**加粗**`、`## 标题`、`- 列表` 直接吐出来。
客户页是纯文本气泡（`esc()` 之后渲染），星号和井号会原样显示成 `**质量问题**`，
看起来像客服手抖多打了符号。

放在这里而不是提示词里：提示词是「请求」，这里是「保证」。两处都做，模型听话时
这里什么都不改，不听话时也不会把符号漏到客户眼前。
"""
from __future__ import annotations

import re

# 中间不许再出现 `*`：否则 `+1 **** 0132`、`***, San Francisco, ***` 这种
# 脱敏掩码会被当成一对加粗标记吃掉两个星，把「**** 0132」变成「** 0132」——
# 既破坏了脱敏结果，又让手机号露得更明显。
# 四个方向都要卡住，否则 `+1 **** 0132），***, San` 这种（脱敏掩码 + 顿号）会被
# 从中间两个星开始配成一对，把 `****` 吃成 `**`、把 `***` 吃成 `*`。
_BOLD = re.compile(r"(?<!\*)\*\*(?!\s)([^*\n]+?)(?<!\s)\*\*(?!\*)")
_ITALIC_STAR = re.compile(r"(?<![*\w])\*(?!\s)([^*\n]{1,40})\*(?![*\w])")
_HEADING = re.compile(r"(?m)^#{1,6}\s*")
_BULLET = re.compile(r"(?m)^(\s*)[-*+]\s+")
_RULE = re.compile(r"(?m)^\s*-{3,}\s*$")
_CODE_TICK = re.compile(r"`([^`\n]+)`")


def strip_markdown(text: str) -> str:
    """把常见 Markdown 标记降级成纯文本。

    只处理**确定会造成视觉噪音**的几种：加粗、标题、列表符号、分隔线、行内代码。
    不碰 `[1]` 这类引用编号（那是来源条的对位依据），也不碰表格（很少出现，
    且 `|` 在中文语境下偶尔是正常字符）。
    """
    if not text:
        return text
    out = _BOLD.sub(r"\1", text)
    out = _HEADING.sub("", out)
    out = _BULLET.sub(r"\1· ", out)
    out = _RULE.sub("", out)
    out = _CODE_TICK.sub(r"\1", out)
    out = _ITALIC_STAR.sub(r"\1", out)
    # 分隔线被清掉后可能留下连续空行
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()
