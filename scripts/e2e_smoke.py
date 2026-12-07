"""端到端验收：一条命令把客户页 / 工作台 / 监控面板的关键路径跑一遍。

为什么要有这个脚本
------------------
手工点一遍要三分钟，而且「上次是不是好的」全靠记忆。这些点最容易在改动后悄悄坏掉，
偏偏单元测试覆盖不到 —— 它们坏在浏览器里：

- SSE 断流后最后一条回答还在不在（`recoverFromBrokenStream`）
- 回答下方的来源条有没有掉（`message.sources` 被 defer 时就会掉）
- 窄屏抽屉还关不关得掉（抽屉 86vw，遮罩只剩几十像素）
- 刷新页面能不能找回刚才那个会话（`qs_sid`）
- 监控面板读到的数字和 `/metrics` 是否一致（面板自成一套解析，最容易漂）

用法
----
    python scripts/e2e_smoke.py                 # 全部（需后端已在本机 8000 运行）
    python scripts/e2e_smoke.py --shots         # 顺便截图到 data/shots/
    python scripts/e2e_smoke.py --only customer # 只跑某一组：customer / agent / metrics
    python scripts/e2e_smoke.py --headed        # 看着它跑，调样式时用

退出码 0 表示全部通过，1 表示有失败项 —— 可以直接挂到 CI 或提交前钩子上。

一个刻意的取舍：**不 mock 模型回答的内容**。只断言「有没有回答、来源条在不在、
有没有 Markdown 残渣」，不比对措辞。文案会随提示词调整，绑死它只会让脚本天天变红。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "data" / "shots"

sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows 控制台可能是 GBK

from playwright.sync_api import sync_playwright  # noqa: E402

VIEW_WIDE = {"width": 1280, "height": 900}
VIEW_MOBILE = {"width": 390, "height": 844}
VIEW_TINY = {"width": 320, "height": 720}


# --------------------------------------------------------------------------- 基础设施
def chrome_path() -> str | None:
    """找本机 Chromium。

    不写死 `chromium-1169` 这种版本号：Playwright 升级一次目录就变，脚本会莫名其妙
    报「找不到浏览器」。环境变量 CHROME_PATH 优先，装系统 Chrome 的环境也能跑。
    """
    env = (os.environ.get("CHROME_PATH") or "").strip()
    if env and Path(env).exists():
        return env
    base = Path.home() / "AppData" / "Local" / "ms-playwright"
    if base.exists():
        patterns = ("chromium-*/chrome-win/chrome.exe", "chromium-*/chrome-win64/chrome.exe",
                    "chromium-*/chrome-linux/chrome", "chromium-*/chrome-mac/Chromium.app/Contents/MacOS/Chromium")
        found = [p for pat in patterns for p in base.glob(pat) if p.exists()]
        if found:
            return str(sorted(found)[-1])
    return None          # 交给 Playwright 自己找（它装了自带浏览器时可用）


def http_text(url: str, timeout: float = 5.0) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310  本机固定地址
        return r.read().decode("utf-8", "replace")


class Report:
    """收集结果，最后统一汇报。单点失败不中断 —— 一次跑出所有问题比跑一次改一个快。"""

    def __init__(self) -> None:
        self.rows: list[tuple[str, str, bool, str]] = []
        self.console_errors: list[str] = []
        # 故意制造登录过期的那一小段会打出一串预期内的 401，别把它算成回归
        self.ignore_auth_401 = False

    def check(self, group: str, name: str, ok: bool, detail: str = "") -> bool:
        self.rows.append((group, name, ok, detail))
        print(f"  {'✓' if ok else '✗'} {name}" + (f"  —  {detail}" if detail else ""), flush=True)
        return ok

    def fail(self, group: str, name: str, detail: str) -> bool:
        return self.check(group, name, False, detail)

    @property
    def ok(self) -> bool:
        return all(r[2] for r in self.rows)

    def summary(self) -> str:
        bad = [r for r in self.rows if not r[2]]
        head = f"共 {len(self.rows)} 项，通过 {len(self.rows) - len(bad)}，失败 {len(bad)}"
        if not bad:
            return head
        return head + "\n失败项：\n" + "\n".join(f"  · [{g}] {n} — {d}" for g, n, _, d in bad)


def last_ai_text(page) -> str:
    try:
        last = page.locator(".msg.ai").last
        return (last.inner_text() or "").strip() if last.count() else ""
    except Exception:  # noqa: BLE001
        return ""


def wait_new_answer(page, prev_text: str = "", timeout_ms: int = 150000) -> bool:
    """等「新的一条回答」稳定下来，返回是否成功。

    不按条数判断：新会话首屏本身就有一条 `.msg.ai` 欢迎气泡，发送后被挤掉，
    条数可能不增反减（实测就是这么误判的）。改成三个条件：
    最后一条 AI 气泡的文本变了、没有打字点、连续两次读到同一段文本。
    """
    end = time.time() + timeout_ms / 1000
    base = (prev_text or "").strip()
    stable = ""
    last_txt = ""
    while time.time() < end:
        try:
            txt = last_ai_text(page)
            typing = page.locator(".typing").count()
            last_txt = txt
            if txt and txt != base and typing == 0:
                if stable and stable == txt:
                    return True
                stable = txt
        except Exception:  # noqa: BLE001  页面正在重渲染时选择器可能瞬时失效
            pass
        page.wait_for_timeout(400)
    # 超时说清卡在哪：没有打字点说明 SSE 已经结束，是内容没进来（路由/兜底/断流）
    print(f"    [wait_new_answer 超时] 打字点 {page.locator('.typing').count()} 个，"
          f"最后一条回答 {len(last_txt)} 字", flush=True)
    return False


def shot(page, name: str, shots: bool) -> None:
    if not shots:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.wait_for_timeout(400)
    page.screenshot(path=str(SHOTS / f"e2e_{name}.png"))


def attach_console(page, rep: Report) -> None:
    def _on_msg(m):
        if m.type != "error":
            return
        text = m.text or ""
        url = ((m.location or {}).get("url") or "")
        # 匿名首屏必然有一次 /auth/me 401（用来判断"未登录"），这不是缺陷；
        # 其余 4xx/5xx 与 CSP 违规照常记下来。
        if "favicon" in url or "favicon" in text:
            return
        if "401" in text and "/auth/me" in url:
            return
        # 语音验收用 Chromium 的假麦克风（静音）：/asr 回 400 ASR_EMPTY 是预期路径，
        # 不是缺陷，也不该把整轮 console 检查拖红
        if "/asr" in url and ("400" in text or "503" in text):
            return
        if rep.ignore_auth_401 and "401" in text:
            return
        rep.console_errors.append(text)

    page.on("console", _on_msg)
    page.on("pageerror", lambda e: rep.console_errors.append(f"pageerror: {e}"))


# --------------------------------------------------------------------------- 客户页
def check_customer(browser, base: str, rep: Report, shots: bool) -> None:
    print("\n[客户页]", flush=True)
    ctx = browser.new_context(viewport=VIEW_WIDE, device_scale_factor=1)
    page = ctx.new_page()
    attach_console(page, rep)

    try:
        page.goto(f"{base}/app/", wait_until="networkidle", timeout=30000)
    except Exception as e:  # noqa: BLE001
        rep.fail("customer", "页面可访问", f"{e}（后端起来了吗？）")
        ctx.close()
        return

    rep.check("customer", "首屏渲染", page.locator("#chat").count() == 1
              and page.locator(".chip").count() > 0)

    # 语音输入：按钮显不显示只认 /meta 的 voice —— 后端没有真实 ASR（mock / 没配 key）
    # 时必须一个像素都不渲染。这里不模拟长按：headless 不给麦克风，弹层会被权限拒绝带走。
    try:
        with urllib.request.urlopen(f"{base}/meta", timeout=10) as r:
            meta = json.loads(r.read().decode())
        want = bool(meta.get("voice"))
        shown = page.locator("#btnVoice").is_visible()
        rep.check("customer", "语音按钮与 /meta 的 voice 一致", shown == want,
                  f"voice={want}，按钮 visible={shown}")
    except Exception as e:  # noqa: BLE001
        rep.fail("customer", "语音按钮与 /meta 的 voice 一致", str(e)[:120])

    # 匿名也能聊：先按未登录状态发一条，确认最基本的链路是通的
    prev = last_ai_text(page)            # 首屏的欢迎气泡，用来判断"文本变没变"
    page.fill("#input", "你们支持哪些付款方式")
    page.click("#btnSend")

    # 检索 + 生成要好几秒，气泡里只留三个点会被当成「卡住了」。发出后立刻该有进度文字，
    # 之后再被「正在检索知识库…」这类具体事件替换，最后才是逐字正文。
    page.wait_for_timeout(400)
    hint = page.evaluate("""() => { const m = document.querySelectorAll('#chat .msg');
        const b = m.length ? m[m.length - 1].querySelector('.wait-text') : null;
        return b ? (b.textContent || '') : ''; }""")
    rep.check("customer", "等待期有进度提示", "正在" in hint, f"气泡里只有三个点（{hint!r}）")

    got = wait_new_answer(page, prev)
    rep.check("customer", "匿名提问能收到回答", got,
              "" if got else "150 秒内没有出现新回答（模型或 SSE 断了）")

    # 光断言"有回答"是不够的：澄清话术也是一条回答。问句选的是付款方式这类政策问题
    # （知识库里明确有答案），返回「换个说法」就说明又掉回澄清了 —— 这正是之前漏掉的 bug。
    ans = last_ai_text(page)
    rep.check("customer", "付款方式问题给的是答案而不是澄清",
              got and "还没太理解" not in ans and "换个说法" not in ans,
              f"回答像是澄清话术：{ans[:40]}")

    # 落定时只补这一条消息，不做整表重绘：整表重绘会让老消息重播 `.msg` 的入场动画
    #（0.45s 从 opacity:0 淡入），用户看到的就是「每回答完一次整个画面闪一下」。
    # 判断办法：给刚落定的回答节点打个标记，等一会儿看它还在不在 ——
    # 注意不能等到下一轮提问之后再查，下一句的 send() 本来就要重绘一次来插入新气泡。
    page.evaluate("""() => { const el = document.querySelector('#chat .msg.ai:last-of-type');
        if (el) el.dataset.keep = '1'; }""")
    page.wait_for_timeout(1200)
    kept = page.evaluate("""() => !!document.querySelector('#chat .msg.ai[data-keep="1"]')""")
    rep.check("customer", "回答落定不重建整段对话", bool(kept),
              "落定后整个对话被重绘了一遍（老消息会重播入场动画 = 画面闪一下）")

    # 闲聊同理：模型把「我想哭」判成闲聊后，节点曾静默兜底成问候语，
    # 客户收到「您好呀，我是奶蛙，直接说问题就行」—— 判对了意图，答错了人话。
    prev = last_ai_text(page)
    page.fill("#input", "我想哭")
    page.click("#btnSend")
    got = wait_new_answer(page, prev)
    ans = last_ai_text(page)
    rep.check("customer", "情绪表达给的是共情而不是自我介绍",
              got and not any(m in ans for m in ("直接说问题就行", "还没太理解", "换个说法")),
              f"回答像兜底话术：{ans[:40]}")

    # 登录后才能查订单 / 看历史会话
    try:
        page.fill("#lgUser", "alice")
        page.fill("#lgPass", "123456")
        page.click("#lgBtn")
        page.wait_for_selector("#logout", timeout=15000)
        rep.check("customer", "登录", True)
    except Exception as e:  # noqa: BLE001
        rep.fail("customer", "登录", str(e)[:120])

    # 带业务数据的问句：既验证回答，也验证「来源条」有没有跟着回来。
    # 先开一个新会话：前一条匿名问句还在同一个 sid 里，上下文会让意图判定漂走
    # （实测「深圳直发到美国要多少运费」在连着聊其他话题的会话里会被判成「其他」）。
    try:
        page.click("#newChat")
        # 等聊天区真的清空再取基线：只 sleep 会读到上一条消息，
        # 基线偏大导致后面「AI 条数 >= before+1」永远不成立（假失败）
        page.wait_for_function("() => document.querySelectorAll('#chat .msg').length === 0",
                               timeout=6000)
    except Exception:  # noqa: BLE001  按钮名改了也不该让整组崩掉
        page.wait_for_timeout(600)

    prev = last_ai_text(page)
    page.fill("#input", "深圳直发到美国要多少运费")
    page.click("#btnSend")
    got = wait_new_answer(page, prev)
    rep.check("customer", "命中知识库的问题有回答", got)

    last = page.locator(".msg.ai").last
    text = (last.inner_text() if last.count() else "") or ""
    rep.check("customer", "回答不是空的", len(text.strip()) > 4, f"{len(text.strip())} 字")
    # 模型偶尔无视提示词吐 Markdown；服务端 strip_markdown + 前端 stripMd 都该拦住
    rep.check("customer", "气泡里没有 Markdown 残渣", "**" not in text,
              "出现了 `**`" if "**" in text else "")
    # 先看服务端有没有把 sources 落库（这是根因），再看前端有没有渲染（这是表现）。
    # 只看 DOM 的话，sources 掉了会误判成"前端没画"。
    srcs = page.evaluate("""async () => {
      // sid 以页面状态为准：刷新/分享链接才在 URL 里，正常聊天只有 localStorage 与 S.sid。
      // 之前只看 location.search，没有 sid 时会请求 /session?limit=6 拿到 404，
      // 既污染控制台又把 sources 误判成 0。
      const sid = (typeof S !== 'undefined' && S.sid)
        || localStorage.getItem('qs_sid')
        || (location.search.match(/sid=([^&]+)/) || [])[1];
      if (!sid) return {sources: 0, intent: '', error: 'no-sid'};
      const url = '/session/' + encodeURIComponent(sid) + '?limit=6';
      // 匿名会话要带访问凭证（页面脚本里的 getClaim 按 sid 从 localStorage 取）
      const headers = typeof getClaim === 'function' ? {'X-Claim': getClaim(sid)} : {};
      const r = await fetch(url, {credentials: 'same-origin', headers});
      if (!r.ok) return {error: r.status};
      const d = await r.json();
      const msgs = (d.messages || []).filter(m => m.role === 'assistant');
      const m = msgs[msgs.length - 1] || {};
      return {sources: (m.sources || []).length, intent: m.intent || ''};
    }""") or {}
    n_src = int(srcs.get("sources") or 0)
    rep.check("customer", "服务端落了 sources", n_src > 0,
              f"intent={srcs.get('intent')!r} sources={n_src}"
              + ("" if n_src else "（这条没走到检索，或知识库没同步；先跑 init_knowledge）"))
    has_cites = last.locator(".cites").count() > 0
    rep.check("customer", "回答带来源条", has_cites,
              "" if has_cites else f"服务端 sources={n_src}，前端没渲染 .cites")
    rep.check("customer", "回答带反馈按钮", last.locator(".fb").count() > 0)
    shot(page, "customer_chat", shots)

    # 订单面板：宽屏三栏下它是常显的（窄屏才靠底部常驻条的「订单」抽屉），
    # 所以这里只查内容；抽屉的开合放到下面的 390 用例里测
    panel_text = page.locator("#panel").inner_text() if page.locator("#panel").count() else ""
    rep.check("customer", "订单面板有数据", ("SO" in panel_text) or ("$" in panel_text),
              f"{len(panel_text)} 字")
    shot(page, "customer_orders", shots)

    # 历史会话（登录后才有）。行是 `.tk` 不是 `.tk-item`：左栏的工单和会话共用一套卡片样式，
    # 只有工单列表那侧加了 -item 后缀
    ses = page.locator("#sessions .tk").count()
    rep.check("customer", "历史会话列表可见", page.locator("#sesLabel").is_visible() and ses > 0,
              f"{ses} 条")

    # 工单取消：先转人工建单，再从详情里撤回。
    # 这段必须排在「刷新找回」之前 —— 刷新后页面回到当前会话，工单列表弹层状态会丢。
    prev = last_ai_text(page)
    page.fill("#input", "我要转人工客服")
    page.click("#btnSend")
    got = wait_new_answer(page, prev)
    page.wait_for_timeout(1200)
    tk_rows = page.locator("#tickets .tk")
    if got and tk_rows.count():
        tk_rows.first.click()
        try:
            # 等详情真正渲染完再查按钮：#tkModal 一显示就返回，此时 #tkFoot 还是空的，
            # 直接 count() 会得到 0，看起来像「功能没做」。
            page.wait_for_selector("#tkBody .pill", timeout=10000)
            cancel_btn = page.locator("#tkFoot [data-tk-act='cancel']")
            rep.check("customer", "进行中的工单有取消入口", cancel_btn.count() > 0,
                      "工单详情底部没有「取消这个工单」")
            if cancel_btn.count():
                cancel_btn.click()
                page.wait_for_timeout(1800)
                pill = page.locator("#tkBody .pill").first.inner_text()
                rep.check("customer", "工单取消后状态为已取消", "已取消" in pill, pill)
        except Exception as e:  # noqa: BLE001
            rep.fail("customer", "工单取消", str(e)[:120])
        finally:
            # 弹层不关会盖住整页，后面点会话的「×」会被遮罩吃掉（表现为 30s 超时）
            if page.locator("#tkModal:not([hidden])").count():
                page.locator("#tkClose").click()
                page.wait_for_timeout(400)
    else:
        rep.fail("customer", "工单取消", "转人工后没等到工单（模型或工单链路问题）")

    # 刷新找回：这是 P0-2 的核心承诺，刷新后必须还在同一个会话里
    n_before = page.locator(".msg").count()
    page.reload(wait_until="networkidle")
    page.wait_for_timeout(2500)
    n_after = page.locator(".msg").count()
    rep.check("customer", "刷新后会话能找回", n_after > 0 and n_after >= n_before - 2,
              f"刷新前 {n_before} 条，刷新后 {n_after} 条")

    # 换一个浏览器（没有本地凭证）打开同一个 ?sid= 链接：必须读不到，且自动开新会话。
    # sid 会出现在截图、客服转发的链接、访问日志里，它不再是访问凭据 —— 钥匙才是。
    m = re.search(r"[?&]sid=([^&]+)", page.url)
    if m:
        other = browser.new_context(viewport=VIEW_WIDE)
        try:
            op = other.new_page()
            op.goto(f"{base}/app/?sid={m.group(1)}", wait_until="networkidle", timeout=30000)
            op.wait_for_timeout(1500)
            leaked = op.locator(".msg").count()
            cleared = op.evaluate("() => !location.search.includes('sid=')")
            rep.check("customer", "无凭证的 sid 链接读不到会话", cleared and leaked <= 1,
                      f"URL 仍是 {op.url}，渲染了 {leaked} 条消息")
        except Exception as e:  # noqa: BLE001
            rep.fail("customer", "无凭证的 sid 链接读不到会话", str(e))
        finally:
            other.close()
    else:
        rep.check("customer", "无凭证的 sid 链接读不到会话", True, "URL 里没有 sid（跳过）")

    # 弹层里也要有入口：打开「全部会话」时侧栏正被遮罩挡住，那里恰恰是最想清空的时候
    more_btn = page.locator("#sessions .tk-more")
    if more_btn.count():
        more_btn.click()
        page.wait_for_selector("#sesListModal:not([hidden])", timeout=8000)
        page.wait_for_timeout(700)
        rep.check("customer", "全部会话弹层也能清空", page.locator("#sesClearAll").is_visible(),
                  "弹层底部没有清空入口")
        rep.check("customer", "弹层里也有彻底清空入口", page.locator("#sesPurgeAll").is_visible(),
                  "弹层底部只有「清空全部」，挂着工单的会话没别的办法清")
        page.click("#sesListClose")
        page.wait_for_timeout(400)
    else:
        rep.check("customer", "全部会话弹层也能清空", True, "会话不足 4 个，弹层未出现（跳过）")

    # 面板点一项就收起，所以每次先确认它是开着的再点 —— 直接连点 btnFn 会关掉它
    def open_fn(name: str) -> None:
        if page.get_attribute("#btnFn", "aria-expanded") != "true":
            page.click("#btnFn")
        page.wait_for_selector("#fnPanel:not([hidden])", timeout=8000)
        page.click(f'#fnPanel [data-fn="{name}"]')

    def wait_chat_idle(timeout: int = 90000) -> None:
        """等这一轮回答收尾：流式光标消失、发送键恢复。不等就点发送会被 busy 直接丢掉。"""
        page.wait_for_function(
            "() => !document.querySelector('#chat .cursor') && !document.querySelector('#btnSend').disabled",
            timeout=timeout)

    # ---- 输入区功能面板：相册 / 订单 / 商品 / 服务评价 ----
    # 四个入口都接真实接口，这里逐个点开，重点验「点了有反应」而不是样式。
    page.click("#btnFn")
    page.wait_for_selector("#fnPanel:not([hidden])", timeout=8000)
    labels = page.eval_on_selector_all("#fnPanel .fn-item span",
                                       "els => els.map(e => e.textContent)")
    rep.check("customer", "功能面板四个入口齐全",
              labels == ["相册", "订单", "商品", "服务评价"], str(labels))
    page.click("#fnClose")
    page.wait_for_timeout(250)
    rep.check("customer", "功能面板能收起", page.locator("#fnPanel").is_hidden())

    # 相册：走真实上传接口。用 1x1 PNG 只为验链路，不往 data/uploads 堆大文件。
    photo = None
    try:
        photo = Path(tempfile.gettempdir()) / "e2e_upload_probe.png"
        photo.write_bytes(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))
        if page.get_attribute("#btnFn", "aria-expanded") != "true":
            page.click("#btnFn")
        page.wait_for_selector("#fnPanel:not([hidden])", timeout=8000)
        page.set_input_files("#fileAlbum", str(photo))
        page.wait_for_function(
            "() => (document.querySelector('#attachImg').getAttribute('src') || '').startsWith('/uploads/')",
            timeout=15000)
        rep.check("customer", "相册上传后进入待发区", True)
        page.click("#attachClear")
        page.wait_for_timeout(200)
        rep.check("customer", "待发图片可移除", page.locator("#attachBar").is_hidden())
    except Exception as e:  # noqa: BLE001
        rep.fail("customer", "相册上传", str(e)[:140])
    finally:
        if photo:
            photo.unlink(missing_ok=True)

    # 带图发送：「能上传」和「发得出去」是两件事：发送要带 image_url 进 /chat，
    # 气泡要能显示图，刷新后要能从历史里回显 —— 这三段以前都没有断言。
    photo = None
    try:
        photo = Path(tempfile.gettempdir()) / "e2e_send_probe.png"
        photo.write_bytes(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))
        page.set_input_files("#fileAlbum", str(photo))
        page.wait_for_function(
            "() => (document.querySelector('#attachImg').getAttribute('src') || '').startsWith('/uploads/')",
            timeout=15000)

        page.fill("#input", "这是商品的照片，麻烦看一下")
        page.click("#btnSend")
        wait_chat_idle()
        page.wait_for_timeout(400)
        srcs = page.eval_on_selector_all("#chat .msg.user img.bubble-img",
                                          "els => els.map(e => e.getAttribute('src') || '')")
        rep.check("customer", "带图发送后气泡显示图片",
                  any(s.startswith("/uploads/") for s in srcs), str(srcs)[:70])
        natural = page.evaluate(
            "() => { const i = document.querySelector('#chat .msg.user img.bubble-img');"
            "        return i ? i.naturalWidth : 0; }")
        rep.check("customer", "气泡里的图片能加载出来", natural > 0, f"naturalWidth={natural}")
        rep.check("customer", "发送后待发区清空", page.locator("#attachBar").is_hidden())
        n_ai = page.locator("#chat .msg.ai").count()
        rep.check("customer", "带图消息也得到了回答", n_ai > 0, f"{n_ai} 条 AI 消息")

        # 刷新：历史接口要带 media_url，页面才能把这张图原样画出来
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#chat .msg.user img.bubble-img", timeout=20000)
        page.wait_for_timeout(300)
        again = page.eval_on_selector_all("#chat .msg.user img.bubble-img",
                                           "els => els.map(e => e.getAttribute('src') || '')")
        rep.check("customer", "刷新后历史里的图片能回显",
                  any(s.startswith("/uploads/") for s in again), str(again)[:70])
        rep.media_ticket_no = ""
    except Exception as e:  # noqa: BLE001
        rep.fail("customer", "带图发送", str(e)[:140])
        rep.media_ticket_no = ""
    finally:
        if photo:
            photo.unlink(missing_ok=True)

    # 让客服看得到这张图：在带图会话里转人工建单，工作台那一段验回放里有没有图
    try:
        wait_chat_idle()
        page.fill("#input", "转人工")
        page.click("#btnSend")
        wait_chat_idle()
        page.wait_for_timeout(600)
        # S 是 app.js 的顶层 const：经典脚本里按名字能取到，但它不是 window 的属性
        rep.media_ticket_no = page.evaluate("() => (typeof S !== 'undefined' && S.ticket && S.ticket.ticket_no) || ''")
        rep.check("customer", "带图会话转人工后建单", bool(rep.media_ticket_no),
                  f"工单 {rep.media_ticket_no or '未创建'}")
    except Exception as e:  # noqa: BLE001
        rep.media_ticket_no = ""
        rep.fail("customer", "带图会话转人工后建单", str(e)[:140])

    # 订单：切到右栏订单 tab（不是弹一个空面板）
    open_fn("orders")
    page.wait_for_timeout(300)
    rep.check("customer", "订单入口切到订单 tab",
              page.eval_on_selector('#seg button[data-tab="orders"]',
                                    "e => e.classList.contains('on')"))

    # 商品：弹层列出在售商品
    open_fn("goods")
    page.wait_for_selector("#goodsModal:not([hidden])", timeout=8000)
    n_goods = page.locator("#goodsBody .goods-item").count()
    rep.check("customer", "商品入口列出在售商品", n_goods > 0, f"{n_goods} 件")
    page.click("#goodsClose")
    page.wait_for_timeout(200)

    # 服务评价：当前会话里有 AI 回答才打得开（没聊过会提示先聊一句）
    open_fn("rate")
    page.wait_for_timeout(400)
    rep.check("customer", "服务评价弹层打开", page.locator("#rateStars button").count() == 5)
    page.click("#rateClose")
    page.wait_for_timeout(200)

    # 会话删除放最后：删掉当前会话会走 newChat() 清空页面，前面的断言就没对象了。
    # 只挑「没有工单标记」的会话 —— 挂着进行中工单的会被后端 409 拒绝（这是设计，不是 bug），
    # 早先写死 nth(2)，演示库跑几次之后那一行正好挂着工单，用例就开始偶发红。
    def _clean_sessions() -> list[str]:
        return page.evaluate("""() => Array.from(document.querySelectorAll('#sessions .tk'))
            .filter(r => !r.querySelector('.pill')).map(r => r.dataset.ses)""") or []

    clean = _clean_sessions()
    if not clean:
        # 三个会话都挂着历史工单时，现造一个干净会话再删它
        page.click("#newChat")
        page.wait_for_timeout(600)
        prev = last_ai_text(page)
        page.fill("#input", "你好")
        page.click("#btnSend")
        wait_new_answer(page, prev)
        page.wait_for_timeout(1200)
        clean = _clean_sessions()
    # 一键清空：只验入口与二次确认，**不真清** —— 演示库里还有真人会话，
    # e2e 每跑一次就清一遍等于把用户的记录当耗材。功能正确性由 pytest 覆盖。
    clear_btn = page.locator("#sesClear")
    rep.check("customer", "历史会话有清空入口",
              clear_btn.count() > 0 and clear_btn.is_visible(), "列表非空时看不到「清空」")
    if clear_btn.count():
        before_n = page.locator("#sessions .tk").count()
        # 用 on/remove_listener 而不是 once：万一 confirm 没弹出来，
        # 残留的 once 会吃掉后面「删除会话」的 dialog，那条断言就假红。
        hit = {"v": False}

        def _dismiss(d):
            hit["v"] = True
            d.dismiss()

        page.on("dialog", _dismiss)
        clear_btn.click()
        page.wait_for_timeout(900)
        page.remove_listener("dialog", _dismiss)
        after_n = page.locator("#sessions .tk").count()
        rep.check("customer", "清空要先二次确认", hit["v"], "点了「清空」没有弹确认框")
        rep.check("customer", "确认框取消后列表不变", before_n > 0 and after_n == before_n,
                  f"取消后 {before_n} → {after_n} 条")

    target_sid = clean[-1] if clean else ""
    if target_sid:
        page.once("dialog", lambda d: d.accept())      # 原生 confirm，必须显式接受
        page.locator(f"#sessions .tk[data-ses='{target_sid}'] [data-del-ses]").click()
        page.wait_for_timeout(1500)
        still = page.evaluate(
            "(sid) => Array.from(document.querySelectorAll('#sessions .tk')).some(e => e.dataset.ses === sid)",
            target_sid)
        rep.check("customer", "历史会话可以删除", not still,
                  "" if not still else "点了 × 之后列表里还在")
    else:
        rep.fail("customer", "历史会话可以删除", "没有可删除的会话（全都挂着进行中工单）")

    # 「彻底清空」= 先逐张取消工单再清空。**无条件现造一个挂单会话来验**：
    # 演示库里不一定碰巧有挂着工单的会话，靠「碰上了才测」等于这个分支长期没人跑，
    # 断言数也会随库里的数据忽多忽少。
    # 只验入口与二次确认、不真清 —— 它会真的把工单撤掉，比清空会话还重；
    # 撤单/清空本身由 pytest 覆盖（test_purge_*）。
    page.click("#newChat")
    page.wait_for_timeout(600)
    prev = last_ai_text(page)
    page.fill("#input", "我要转人工客服")
    page.click("#btnSend")
    wait_new_answer(page, prev)
    page.wait_for_timeout(2500)                    # 等 done 事件落库（工单在工具节点里建）
    page.evaluate("() => renderSessions()")
    page.wait_for_timeout(900)
    visible = page.locator("#sesPurge").is_visible()
    rep.check("customer", "有工单时露出彻底清空", visible,
              "会话挂着进行中工单，却没有「彻底清空」可点")
    if visible:
        hit2 = {"v": False}

        def _dismiss2(d):
            hit2["v"] = True
            d.dismiss()

        page.on("dialog", _dismiss2)
        page.locator("#sesPurge").click()
        page.wait_for_timeout(800)
        page.remove_listener("dialog", _dismiss2)
        rep.check("customer", "彻底清空要先二次确认", hit2["v"], "点了「彻底清空」没有弹确认框")
        rep.check("customer", "彻底清空取消后会话还在",
                  page.locator("#sessions .tk").count() > 0, "取消后会话被清掉了")
    # 把刚造的工单撤掉：跑一次验收不该在库里留一张没人管的单
    tid = page.evaluate("""async () => {
        const d = await (await fetch('/sessions?limit=1')).json();
        return (d.items && d.items[0] && d.items[0].active_ticket_id) || null;
    }""")
    if tid:
        page.evaluate("""(tid) => fetch(`/ticket/${tid}/cancel`, {
            method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'})""", tid)
        page.wait_for_timeout(600)

    # 登录态过期：带着旧 sid 继续发只会拿到 403「无权访问该会话」，而 /session 直接 401 ——
    # 以前用户只能清缓存才能恢复，顺带把会话记录也丢了。现在的契约是：回到登录入口，
    # 但会话 id 在内存 / URL / localStorage 三处都留着，重新登录能原样接回来。
    # 这里不伪造签名（拿不到密钥），直接放一枚校验不过的令牌，走的是同一条 401 分支。
    sid_now = (page.evaluate("() => S.sid") or "").strip()
    if sid_now:
        host = urlparse(base).hostname or "127.0.0.1"
        rep.ignore_auth_401 = True      # 下面这一整段都是预期内的 401
        try:
            ctx.add_cookies([{"name": "qs_token", "value": "0.0.1.deadbeef",
                              "domain": host, "path": "/"}])
            page.goto(f"{base}/app/?sid={sid_now}", wait_until="networkidle", timeout=30000)
            page.wait_for_timeout(1800)
            st = page.evaluate("""() => ({
                user: S.user, sid: S.sid, stored: localStorage.getItem('qs_sid'),
                url: location.search, hasLogin: !!document.querySelector('#lgBtn')})""") or {}
        finally:
            rep.ignore_auth_401 = False
        rep.check("customer", "登录过期后回到登录入口",
                  st.get("user") is None and st.get("hasLogin"),
                  f"user={st.get('user')!r} 登录入口={st.get('hasLogin')}")
        rep.check("customer", "登录过期不丢会话 id",
                  st.get("sid") == sid_now and st.get("stored") == sid_now
                  and sid_now in (st.get("url") or ""),
                  f"S.sid={st.get('sid')!r} stored={st.get('stored')!r} url={st.get('url')!r}")

    ctx.close()

    # 窄屏：抽屉与横向溢出。两个断点分开测。
    # 抽屉入口只有底部常驻条（顶栏的 ☰ / ▤ 已按「不重复」去掉），选择器统一走 data-drawer
    for view, label in ((VIEW_MOBILE, "390"), (VIEW_TINY, "320")):
        ctx = browser.new_context(viewport=view, device_scale_factor=1, is_mobile=True, has_touch=True)
        page = ctx.new_page()
        attach_console(page, rep)
        page.goto(f"{base}/app/", wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(1800)
        overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        rep.check("customer", f"{label} 宽无横向溢出", overflow <= 0, f"溢出 {overflow}px")
        # 匿名 + 窄屏时左抽屉会自动打开（引导登录，见 app.js 里 boot 的 setDrawer）。
        # 所以先确认「关得掉」，再确认「打得开」——上来就点抽屉入口只会被遮罩挡住。
        # 顶栏不该再有抽屉按钮：留着就是同一个功能出现两遍
        stale = page.locator("#btnSide, #btnRight").count()
        rep.check("customer", f"{label} 宽顶栏无重复抽屉按钮", stale == 0,
                  f"仍有 {stale} 个" if stale else "")
        try:
            if page.locator(".side.open").count() == 0:
                page.click('#drawerSwitch [data-drawer="side"]')
                page.wait_for_timeout(600)
            page.click(".side .drawer-x")
            page.wait_for_timeout(600)
            closed = page.locator(".side.open").count() == 0
            rep.check("customer", f"{label} 宽抽屉能关掉", closed, "" if closed else "点 × 后仍是 open")

            page.click('#drawerSwitch [data-drawer="side"]')
            page.wait_for_timeout(600)
            rep.check("customer", f"{label} 宽抽屉能打开", page.locator(".side.open").count() > 0)
            page.click(".side .drawer-x")
            page.wait_for_timeout(500)
        except Exception as e:  # noqa: BLE001
            rep.fail("customer", f"{label} 宽抽屉开关", str(e)[:120])
        # 订单抽屉：86vw 宽，遮罩只剩几十像素，只能靠 × 关
        try:
            page.click('#drawerSwitch [data-drawer="orders"]')
            page.wait_for_timeout(700)
            opened = page.locator("#orders.open").count() > 0
            page.click(".orders .drawer-x")
            page.wait_for_timeout(700)
            rep.check("customer", f"{label} 宽订单抽屉能开能关",
                      opened and page.locator("#orders.open").count() == 0,
                      "" if opened else "点按钮后没有 .open")
        except Exception as e:  # noqa: BLE001
            rep.fail("customer", f"{label} 宽订单抽屉能开能关", str(e)[:120])
        shot(page, f"customer_{label}", shots)
        ctx.close()


# --------------------------------------------------------------------------- 工作台
def check_agent(browser, base: str, rep: Report, shots: bool) -> None:
    print("\n[客服工作台]", flush=True)
    ctx = browser.new_context(viewport=VIEW_WIDE, device_scale_factor=1)
    page = ctx.new_page()
    attach_console(page, rep)
    try:
        page.goto(f"{base}/app/agent.html", wait_until="networkidle", timeout=30000)
    except Exception as e:  # noqa: BLE001
        rep.fail("agent", "页面可访问", f"{e}")
        ctx.close()
        return

    try:
        page.fill("#acc", "agent01")
        page.fill("#pwd", "agent123")
        page.click("#loginForm button[type=submit]")
        page.wait_for_selector("#shell:not([hidden])", timeout=15000)
        rep.check("agent", "登录进入工作台", True)
    except Exception as e:  # noqa: BLE001
        rep.fail("agent", "登录进入工作台", str(e)[:120])
        ctx.close()
        return

    page.wait_for_timeout(1500)
    tickets = page.locator("#ticketList .tk-item").count()
    rep.check("agent", "工单列表有数据", tickets > 0, f"{tickets} 条")

    if tickets:
        page.locator("#ticketList .tk-item").first.click()
        page.wait_for_timeout(1800)
        replay = page.locator("#replay").inner_text() or ""
        has_replay = len(replay.strip()) > 10
        info = (page.locator("#infoPanel").inner_text() or "") if page.locator("#infoPanel").count() else ""
        rep.check("agent", "选中工单能看到对话回放", has_replay, f"{len(replay)} 字")
        # 右栏是 renderInfo() 整体重建的，模板漏掉内容时回放正常、右栏空白
        rep.check("agent", "右侧工单信息不为空", len(info.strip()) > 5, f"{len(info)} 字")
        shot(page, "agent_ticket", shots)

        # 客户在输入区发的图，客服要在回放里直接看到（破损、错发只有图里看得清）
        no = getattr(rep, "media_ticket_no", "")
        if no:
            card = page.locator(f'#ticketList .tk-item:has(.no:text("{no}"))')
            if card.count():
                card.first.click()
                page.wait_for_timeout(1800)
                pics = page.eval_on_selector_all("#replay .rv-pic img",
                                                 "els => els.map(e => e.getAttribute('src') || '')")
                rep.check("agent", "回放里显示客户发的图片",
                          any(s.startswith("/uploads/") for s in pics), str(pics)[:70])
                natural = page.evaluate(
                    "() => { const i = document.querySelector('#replay .rv-pic img');"
                    "        return i ? i.naturalWidth : 0; }")
                rep.check("agent", "回放里的图片能加载出来", natural > 0, f"naturalWidth={natural}")
                href = page.get_attribute("#replay .rv-pic", "href") or ""
                rep.check("agent", "点图片能打开原图", href.startswith("/uploads/"), href)
            else:
                rep.check("agent", "回放里显示客户发的图片", False, "工单列表里找不到带图的那张工单")

    link = page.locator("#btnMetrics")
    href = link.get_attribute("href") if link.count() else ""
    rep.check("agent", "有监控面板入口", href == "metrics.html", f"href={href!r}")
    ctx.close()

    # 窄屏：顶栏塞不下「监控」，按钮必须按 only-wide 隐藏掉，不能挤成一团
    ctx = browser.new_context(viewport=VIEW_MOBILE, device_scale_factor=1, is_mobile=True, has_touch=True)
    page = ctx.new_page()
    attach_console(page, rep)
    page.goto(f"{base}/app/agent.html", wait_until="networkidle", timeout=30000)
    page.wait_for_timeout(1200)
    try:
        page.fill("#acc", "agent01")
        page.fill("#pwd", "agent123")
        page.click("#loginForm button[type=submit]")
        page.wait_for_selector("#shell:not([hidden])", timeout=15000)
        page.wait_for_timeout(1200)
        overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        rep.check("agent", "390 宽无横向溢出", overflow <= 0, f"溢出 {overflow}px")
        hidden = not page.locator("#btnMetrics").is_visible()
        rep.check("agent", "窄屏隐藏监控入口（only-wide）", hidden,
                  "" if hidden else "窄屏仍显示，顶栏会被挤爆")
        # 顶栏不该再有 ☰ / ⓘ：两个抽屉入口都在底部常驻条上，重复就是占地方
        stale = page.locator("#btnSide, #btnInfo").count()
        rep.check("agent", "390 宽顶栏无重复抽屉按钮", stale == 0,
                  f"仍有 {stale} 个" if stale else "")
        try:
            page.click('#drawerSwitch [data-drawer="side"]')
            page.wait_for_timeout(600)
            page.click(".side .drawer-x")
            page.wait_for_timeout(600)
            rep.check("agent", "390 宽抽屉能关掉", page.locator(".side.open").count() == 0)
        except Exception as e:  # noqa: BLE001
            rep.fail("agent", "390 宽抽屉能关掉", str(e)[:120])
        shot(page, "agent_mobile", shots)
    except Exception as e:  # noqa: BLE001
        rep.fail("agent", "窄屏检查", str(e)[:120])
    ctx.close()


# --------------------------------------------------------------------------- 监控面板
def check_metrics(browser, base: str, rep: Report, shots: bool) -> None:
    print("\n[监控面板]", flush=True)
    raw = ""
    try:
        raw = http_text(f"{base}/metrics")
    except urllib.error.HTTPError as e:
        rep.fail("metrics", "GET /metrics 可访问", f"HTTP {e.code}")
        return
    except Exception as e:  # noqa: BLE001
        rep.fail("metrics", "GET /metrics 可访问", str(e)[:120])
        return
    rep.check("metrics", "GET /metrics 可访问", "http_requests_total" in raw)

    def metric_total(name: str) -> int:
        total = 0
        for line in raw.splitlines():
            if line.startswith("#") or not line.startswith(name):
                continue
            if line.startswith(name + "_"):     # summary 的 _sum/_count 不算
                continue
            try:
                total += int(float(line.rsplit(" ", 1)[1]))
            except (IndexError, ValueError):
                pass
        return total

    answers = metric_total("chat_answers_total")

    ctx = browser.new_context(viewport=VIEW_WIDE, device_scale_factor=1)
    page = ctx.new_page()
    attach_console(page, rep)
    page.goto(f"{base}/app/metrics.html", wait_until="networkidle", timeout=30000)
    page.wait_for_timeout(2500)
    # 等到第二个采样点（趋势图至少要有两个点才连线）。这同时验证了自动刷新在跑：
    # 只有一次抓取的话 #trendPeak 永远是空的。
    try:
        page.wait_for_function("() => (document.querySelector('#trendPeak').textContent || '').length > 0",
                               timeout=15000)
        sampled = True
    except Exception:  # noqa: BLE001
        sampled = False
    rep.check("metrics", "自动刷新已采到多个采样点", sampled)

    cards = page.locator(".card").count()
    rep.check("metrics", "卡片全部渲染", cards >= 8, f"{cards} 张")

    # 面板自己解析 Prometheus 文本，最容易和服务端漂的地方就在这里
    shown = page.locator(".card").filter(has_text="回答数").locator(".v").inner_text().strip()
    try:
        shown_n = int(shown.replace(",", ""))
    except ValueError:
        shown_n = -1
    # 允许 ±2：两次读取之间可能有别的请求（本机一般没有，但别让脚本偶发变红）
    rep.check("metrics", "回答数与 /metrics 一致", abs(shown_n - answers) <= 2,
              f"面板 {shown}，接口 {answers}")

    rep.check("metrics", "接口延迟有条目", page.locator("#latency .row").count() > 0)
    # 条形宽度是 CSSOM 写入的；若写成内联 style 会被 CSP 拦掉，这里能抓到
    widths = page.eval_on_selector_all("#latency .fill", "els => els.map(e => e.style.width)")
    rep.check("metrics", "条形宽度已写入（未被 CSP 拦）", any(w and w != "0%" for w in widths),
              f"{widths[:3]}")
    rep.check("metrics", "状态分布已分组", page.locator("#status .lbl").count() > 0,
              str(page.locator("#status .lbl").all_inner_texts()))
    shot(page, "metrics", shots)
    ctx.close()

    # 窄屏：320 是下限，最容易被「网格下限写死 320px」这类写法撑出去
    for view, label in ((VIEW_MOBILE, "390"), (VIEW_TINY, "320")):
        ctx = browser.new_context(viewport=view, device_scale_factor=1, is_mobile=True, has_touch=True)
        page = ctx.new_page()
        attach_console(page, rep)
        page.goto(f"{base}/app/metrics.html", wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(2500)
        overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        rep.check("metrics", f"{label} 宽无横向溢出", overflow <= 0, f"溢出 {overflow}px")
        ctx.close()


def make_probe_wav() -> str:
    """给 Chromium 的假麦克风喂一段 3 秒正弦波。

    只用 `--use-fake-device-for-media-stream` 时，headless 下 MediaRecorder 几乎录不到
    数据，前端会走「说话时间太短」分支、根本不发 /asr；指定文件后才有真实字节。
    内容本身无意义（识别结果可能是空），要验的是「录音 → 上传 → 收尾」这条链路。
    """
    import math
    import struct
    import wave

    path = Path(tempfile.gettempdir()) / "e2e_voice_probe.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        frames = bytearray()
        for i in range(16000 * 3):
            frames += struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / 16000)))
        w.writeframes(bytes(frames))
    return str(path)


# --------------------------------------------------------------------------- 语音输入
def check_voice(browser, base: str, rep: Report, shots: bool) -> None:
    """语音输入：点开待命面板 → 按住录音 → 松手转写。

    headless 没有真麦克风，用 Chromium 的 fake device 顶替（launch 参数里已带）。
    不断言识别出的文字（静音只会得到 ASR_EMPTY），只验状态机与请求真的发出去了；
    识别质量由 tests/test_asr.py 与真机手工验收兜底。
    """
    print("\n[语音输入]", flush=True)
    try:
        meta = json.loads(http_text(f"{base}/meta"))
    except Exception as e:  # noqa: BLE001
        rep.fail("voice", "读取 /meta", str(e)[:120])
        return
    if not meta.get("voice"):
        rep.check("voice", "跳过（后端未启用 ASR）", True,
                  "ASR_MODE=off / mock 模式 / 没配 key，按钮本就不该出现")
        return

    ctx = browser.new_context(viewport=VIEW_MOBILE, device_scale_factor=1,
                              is_mobile=True, has_touch=True, permissions=["microphone"])
    page = ctx.new_page()
    hits: list[str] = []
    page.on("response", lambda r: hits.append(f"{r.status} {r.url}") if "/asr" in r.url else None)
    attach_console(page, rep)
    page.goto(f"{base}/app/", wait_until="networkidle", timeout=30000)
    try:
        page.click("#side .drawer-x")      # 窄屏未登录会自动展开左栏
        page.wait_for_timeout(300)
    except Exception:  # noqa: BLE001
        pass

    rep.check("voice", "麦克风按钮可见", page.locator("#btnVoice").is_visible())

    page.click("#btnVoice")
    page.wait_for_timeout(400)
    mic_class = page.get_attribute("#voiceMic", "class") or ""
    rep.check("voice", "点一下先进待命面板（不开录）",
              page.locator("#voicePanel").is_visible() and "rec" not in mic_class,
              f"panel={page.locator('#voicePanel').is_visible()} mic={mic_class!r}")
    shot(page, "voice_idle", shots)

    box = page.locator("#voiceMic").bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.wait_for_timeout(1400)
    mic_class = page.get_attribute("#voiceMic", "class") or ""
    rep.check("voice", "按住开始录音", "rec" in mic_class, page.inner_text("#voiceTip"))
    shot(page, "voice_recording", shots)
    page.mouse.up()

    # 松手后要么识别成功、要么空结果/超时：面板都不能卡在转写态。
    # 允许回到待命（录音太短）——但下面单独断言请求确实发出去了。
    try:
        page.wait_for_function(
            """() => {
              const p = document.querySelector('#voicePanel');
              const tip = document.querySelector('#voiceTip');
              return p.hidden || (tip && tip.textContent === '按住说话转文字');
            }""", timeout=25000)
        settled = True
    except Exception:  # noqa: BLE001
        settled = False
    rep.check("voice", "松手后不卡在转写态（收起或回待命）", settled)
    rep.check("voice", "录音真的发到了 /asr", any("/asr" in u for u in hits), str(hits[:3]))
    ctx.close()


# --------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description="端到端验收（客户页 / 工作台 / 监控面板）")
    ap.add_argument("--url", default="http://127.0.0.1:8000", help="后端地址")
    ap.add_argument("--only", default="", choices=["", "customer", "agent", "metrics", "voice"],
                    help="只跑某一组")
    ap.add_argument("--shots", action="store_true", help="截图到 data/shots/")
    ap.add_argument("--headed", action="store_true", help="显示浏览器窗口")
    args = ap.parse_args()
    base = args.url.rstrip("/")

    try:
        health = json.loads(http_text(f"{base}/health"))
    except Exception as e:  # noqa: BLE001
        print(f"后端不可用：{base}/health 取不到（{e}）\n先运行 start.bat，或指定 --url", flush=True)
        return 2
    print(f"目标：{base}  模式：{health.get('llm_mode')}", flush=True)

    rep = Report()
    t0 = time.time()
    with sync_playwright() as pw:
        exe = chrome_path()
        probe_wav = make_probe_wav()
        try:
            browser = pw.chromium.launch(executable_path=exe, headless=not args.headed,
                                         args=["--no-sandbox",
                                               # 语音组要麦克风：headless 用假设备 + 一段探针音频，
                                               # 不弹权限框，MediaRecorder 也真能录到字节
                                               "--use-fake-ui-for-media-stream",
                                               "--use-fake-device-for-media-stream",
                                               f"--use-file-for-fake-audio-capture={probe_wav}"])
        except Exception as e:  # noqa: BLE001
            print(f"启动浏览器失败：{e}\n可以设 CHROME_PATH 指向本机 Chrome", flush=True)
            return 2
        try:
            def run_group(name: str, fn) -> None:
                """单组出意外（页面白屏、选择器改版）只记一条失败，不影响后面的组。"""
                try:
                    fn(browser, base, rep, args.shots)
                except Exception as e:  # noqa: BLE001
                    rep.fail(name, "该组执行中断", f"{type(e).__name__}: {e}"[:160])

            if args.only in ("", "customer"):
                run_group("customer", check_customer)
            if args.only in ("", "agent"):
                run_group("agent", check_agent)
            if args.only in ("", "metrics"):
                run_group("metrics", check_metrics)
            if args.only in ("", "voice"):
                run_group("voice", check_voice)
        finally:
            browser.close()

    if rep.console_errors:
        # 浏览器控制台报错单独归组：白屏、脚本 500、CSP 拦截都在这里露头
        uniq = sorted(set(rep.console_errors))
        rep.check("console", "浏览器控制台无报错", False, "; ".join(u[:120] for u in uniq[:3]))
    else:
        rep.check("console", "浏览器控制台无报错", True)

    print()
    print(rep.summary())
    print(f"耗时 {time.time() - t0:.1f}s", flush=True)
    return 0 if rep.ok else 1


if __name__ == "__main__":
    sys.exit(main())
