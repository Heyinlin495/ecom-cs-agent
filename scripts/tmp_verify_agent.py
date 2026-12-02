"""临时验收：工作台令牌过期 + 工单并发冲突（409）的界面表现"""
import sys, json, urllib.request, http.cookiejar
sys.path.insert(0, "."); sys.path.insert(0, "scripts")
from playwright.sync_api import sync_playwright
from e2e_smoke import chrome_path

BASE = "http://127.0.0.1:8123"
ok = lambda c, m: print(("PASS " if c else "FAIL ") + m)

# 拿一枚 agent01 的正常令牌（用来算 version）与过期令牌
cj = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
r = json.load(op.open(urllib.request.Request(BASE + "/auth/login",
        data=json.dumps({"username": "agent01", "password": "agent123", "scope": "agent"}).encode(),
        headers={"Content-Type": "application/json"}), timeout=30))
from app.core.auth import make_token, parse_token
claims = parse_token(r["token"])
expired_agent = make_token(claims.user_id, ttl_hours=-1, version=claims.version)

with sync_playwright() as pw:
    b = pw.chromium.launch(executable_path=chrome_path(), headless=True, args=["--no-sandbox"])
    ctx = b.new_context(viewport={"width": 1400, "height": 950})
    pg = ctx.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(f"{BASE}/app/agent.html", wait_until="networkidle")
    pg.fill("#acc", "agent01"); pg.fill("#pwd", "agent123")
    pg.click("#lgForm button[type=submit], #lgBtn, form button")
    pg.wait_for_timeout(2500)
    ok(pg.evaluate("() => !document.querySelector('#shell').hidden"), "工作台正常登录进入主界面")

    # ---------- 1) 并发冲突 409 ----------
    # 切到「全部」，挑一张 pending 单（「分配给我」按钮只在这类单上出现）
    for t in pg.query_selector_all("#tkFilters button, .tk-filter"):
        if "全部" in (t.inner_text() or ""):
            t.click(); break
    pg.wait_for_timeout(800)
    pending = pg.evaluate("""() => (T.tickets.find(t => t.status === 'pending') || {}).id || null""")
    ok(bool(pending), f"有可操作的待分配工单（id={pending}）")
    if pending:
        pg.evaluate(f"() => selectTicket({pending})")
        pg.wait_for_timeout(1200)
        pg.route("**/ticket/*/assign", lambda rt: rt.fulfill(
            status=409, content_type="application/json",
            body=json.dumps({"code": "CONFLICT",
                             "message": "这张工单刚被别人处理过，当前状态是「处理中」，请刷新后再操作"},
                            ensure_ascii=False)))
        # 记录一次详情重拉：409 之后应当自动刷新到最新状态
        refetched = {"n": 0}
        def watch(rt):
            if "/replay" not in rt.request.url:
                refetched["n"] += 1
            rt.continue_()
        pg.route("**/ticket/*", watch)
        btn = pg.query_selector("#infoPanel [data-act='assign']") or pg.query_selector("#btnAssign")
        ok(btn is not None, "找到「分配给我」按钮")
        if btn:
            btn.click(); pg.wait_for_timeout(1500)
            tst = pg.eval_on_selector("#toast", "el => ({hidden: el.hidden, text: el.textContent})")
            ok("被别人处理过" in (tst["text"] or ""), f"提示说明了是并发冲突：{tst['text']!r}")
            ok(refetched["n"] >= 1, f"冲突后自动重拉详情（{refetched['n']} 次）")
        pg.unroute("**/ticket/*/assign")
        pg.unroute("**/ticket/*")

    # ---------- 2) 使用中令牌过期 ----------
    ctx.add_cookies([{"name": "qs_agent_token", "value": expired_agent,
                      "domain": "127.0.0.1", "path": "/"}])
    pg.evaluate("() => loadTickets()")
    pg.wait_for_timeout(1800)
    st = pg.evaluate("""() => ({
        shellHidden: document.querySelector('#shell').hidden,
        maskHidden: document.querySelector('#loginMask').hidden,
        user: T.user, toast: (document.querySelector('#toast')||{}).textContent })""")
    ok(st["maskHidden"] is False, "过期后自动切回登录页")
    ok(st["shellHidden"] is True, "主界面已收起")
    ok(st["user"] is None, f"本地登录态已清（T.user={st['user']}）")
    ok("登录已过期" in (st["toast"] or ""), f"有明确提示：{st['toast']!r}")

    # 重新登录能直接回到工单台
    pg.fill("#acc", "agent01"); pg.fill("#pwd", "agent123")
    pg.click("#lgForm button[type=submit], #lgBtn, form button")
    pg.wait_for_timeout(2500)
    ok(pg.evaluate("() => !document.querySelector('#shell').hidden && !T.user === false"),
       "重新登录后回到工单台")

    ok(not errs, f"无 JS 报错 {errs[:2]}")
    pg.screenshot(path="data/tmp-verify/agent_conflict.png")
    b.close()
