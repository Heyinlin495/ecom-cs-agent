"""截图：客户页 / 工作台 / 监控面板的关键画面。

只是 `e2e_smoke.py --shots` 的快捷方式 —— 截图和断言走同一条流程，
避免"图是新的、其实脚本早就跑挂了"或反过来。要更细的截图就用：

    python scripts/e2e_smoke.py --shots --only customer --headed

历史
----
这里原本是 Streamlit 版本的截图脚本（8501 端口、`.st-key-composer` 选择器）。
Streamlit 前端已删除，脚本随之失效。现在统一由 e2e_smoke 出图，
图片落在 `data/shots/e2e_*.png`。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    ap = argparse.ArgumentParser(description="跑一遍验收并保存截图")
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()

    cmd = [sys.executable, str(ROOT / "scripts" / "e2e_smoke.py"), "--shots", "--url", args.url]
    if args.headed:
        cmd.append("--headed")
    print("→", " ".join(cmd), flush=True)
    code = subprocess.call(cmd, cwd=str(ROOT))
    print(f"\n截图目录：{ROOT / 'data' / 'shots'}", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
