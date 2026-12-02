"""布局探针：打印关键容器的实际盒模型，用来定位「为什么这里溢出 / 被压扁 / 点不到」。

单元测试和 e2e 只能告诉你「320 宽有横向溢出」，说不出是哪个元素撑出来的。
这个脚本把候选容器的 x/y/宽/高/display/overflow 一次性打出来，肉眼比对最快。

用法
----
    python scripts/probe_layout.py                        # 客户页，1280 宽
    python scripts/probe_layout.py --page agent --width 390
    python scripts/probe_layout.py --page metrics --width 320
    python scripts/probe_layout.py --url http://127.0.0.1:8000/app/   # 自定义页面

历史
----
这里原本是 Streamlit 版本的探针（8501 端口、`[data-testid="stHeader"]` 那套选择器）。
Streamlit 前端已经删除，选择器全部失效，所以按当前原生页面重写。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import sync_playwright  # noqa: E402

PAGES = {
    "customer": ("/app/", [".shell", ".side", ".main", ".topbar", ".chat",
                           ".composer", ".orders", "#drawerSwitch", ".msg.ai"]),
    "agent": ("/app/agent.html", [".shell.agent", ".side", ".main", ".topbar",
                                  ".replay", ".composer", "#infoPanel", ".tk-item"]),
    "metrics": ("/app/metrics.html", [".bar", ".wrap", ".cards", ".card", ".panel",
                                      "#trend", "#latency", "#status"]),
}

JS = """
(selectors) => {
  const rows = selectors.map((sel) => {
    const el = document.querySelector(sel);
    if (!el) return {sel, missing: true};
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    return {
      sel, x: Math.round(r.x), y: Math.round(r.y),
      w: Math.round(r.width), h: Math.round(r.height),
      display: cs.display, pos: cs.position, overflow: cs.overflow,
      pad: cs.padding, minW: cs.minWidth, scrollW: el.scrollWidth, clientW: el.clientWidth,
    };
  });
  return {rows, docOverflow: document.documentElement.scrollWidth - window.innerWidth};
}
"""


def chrome_path() -> str | None:
    env = (os.environ.get("CHROME_PATH") or "").strip()
    if env and Path(env).exists():
        return env
    base = Path.home() / "AppData" / "Local" / "ms-playwright"
    if base.exists():
        found = [p for pat in ("chromium-*/chrome-win/chrome.exe", "chromium-*/chrome-win64/chrome.exe",
                               "chromium-*/chrome-linux/chrome")
                 for p in base.glob(pat) if p.exists()]
        if found:
            return str(sorted(found)[-1])
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="打印页面关键容器的盒模型")
    ap.add_argument("--page", default="customer", choices=list(PAGES))
    ap.add_argument("--url", default="", help="直接给完整 URL，覆盖 --page")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=900)
    ap.add_argument("--wait", type=int, default=1500, help="加载后等待毫秒数（等异步渲染）")
    args = ap.parse_args()

    path, selectors = PAGES[args.page]
    url = args.url or f"http://127.0.0.1:8000{path}"

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome_path(), args=["--no-sandbox"])
        page = browser.new_context(viewport={"width": args.width, "height": args.height}).new_page()
        page.goto(url, wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(args.wait)
        data = page.evaluate(JS, selectors)
        browser.close()

    print(f"{url}  @ {args.width}x{args.height}")
    print(f"文档横向溢出：{data['docOverflow']}px"
          + ("（正常）" if data["docOverflow"] <= 0 else "  ← 有问题，逐行看 scrollW > clientW 的"))
    print()
    for row in data["rows"]:
        if row.get("missing"):
            print(json.dumps(row, ensure_ascii=False))
            continue
        flag = ""
        if row["scrollW"] > row["clientW"] + 1:
            flag = "  ← 内容溢出容器"
        if row["w"] == 0:
            flag = "  ← 宽度为 0（display:none 或未渲染）"
        print(f"{row['sel']:<18} pos={row['pos']:<7} disp={row['display']:<11} "
              f"box=({row['x']:>5},{row['y']:>4}) {row['w']:>5}x{row['h']:<5} "
              f"scroll/client={row['scrollW']}/{row['clientW']} pad={row['pad']}{flag}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
