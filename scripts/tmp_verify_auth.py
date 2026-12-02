"""临时验收：令牌过期后的交互（客户页保留会话 + 发送失败回填 + 登录后恢复）"""
import sys, json, urllib.request, http.cookiejar
sys.path.insert(0, ".")
sys.path.insert(0, "scripts")
from playwright.sync_api import sync_playwright
from e2e_smoke import chrome_path

BASE = "http://127.0.0.1:8123"
ok = lambda c, m: print(("PASS " if c else "FAIL ") + m)

# ---- 先用 API 拿一个 alice 的会话 id 和过期令牌 ----
cj = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
req = urllib.request.Request(BASE + "/auth/login", data=json.dumps({"username": "alice", "password": "123456"}).encode(),
                             headers={"Content-Type": "application/json"})
me = json.load(op.open(req, timeout=30))
# 直接发一句话拿 sid
d = json.load(op.open(urllib.request.Request(BASE + "/chat",
      data=json.dumps({"content": "你好", "stream": False}).encode(),
      headers={"Content-Type": "application/json"}), timeout=90))
sid = d["session_id"]
print("sid:", sid, "user:", me["user_id"])

from app.core.auth import make_token
expired = make_token(me["user_id"], ttl_hours=-1)

with sync_playwright() as pw:
    b = pw.chromium.launch(executable_path=chrome_path(), headless=True, args=["--no-sandbox"])
    ctx = b.new_context(viewport={"width": 1280, "height": 900})
    ctx.add_cookies([{"name": "qs_token", "value": expired, "domain": "127.0.0.1", "path": "/"}])
    pg = ctx.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    # 模拟"上次登录过、还停在某个会话里"
    pg.add_init_script(f"""
      localStorage.setItem('qs_user', JSON.stringify({{user_id:{me['user_id']},username:'alice',nickname:'小艾',is_agent:false}}));
      localStorage.setItem('qs_sid', '{sid}');
    """)
    pg.goto(f"{BASE}/app/?sid={sid}", wait_until="networkidle")
    pg.wait_for_timeout(2000)

    st = pg.evaluate("""() => ({
        user: S.user, sid: S.sid, stored: localStorage.getItem('qs_sid'),
        url: location.search, hasLogin: !!document.querySelector('#lgBtn'),
        msgs: S.messages.length,
    })""")
    ok(st["user"] is None, f"过期令牌不再被当成已登录（user={st['user']}）")
    ok(st["hasLogin"], "界面回到登录入口")
    ok(st["sid"] == sid and st["stored"] == sid and sid in st["url"],
       f"会话 id 三处都还在（S.sid={st['sid']}, stored={st['stored']!r}, url={st['url']!r}）")

    # 发送一句话：必须 401 → 提示 + 原文回填输入框
    pg.fill("#input", "我要查一下订单 SO20261101001")
    pg.click("#btnSend")
    pg.wait_for_timeout(2500)
    after = pg.evaluate("""() => ({
        input: document.querySelector('#input').value,
        last: (S.messages[S.messages.length-1]||{}).text,
        busy: S.busy, disabled: document.querySelector('#btnSend').disabled,
        toast: (document.querySelector('#toast')||{}).textContent,
    })""")
    ok("登录已过期" in (after["last"] or ""), f"气泡说明了原因：{after['last']!r}")
    ok(after["input"].strip() == "我要查一下订单 SO20261101001", f"原文回到输入框：{after['input']!r}")
    ok(after["busy"] is False and after["disabled"] is False, "发送按钮已复位，不会卡在忙态")
    ok("登录已过期" in (after["toast"] or ""), f"toast 有提示：{after['toast']!r}")

    # 重新登录：会话应当按原 sid 接回来
    pg.fill("#lgUser", "alice")
    pg.fill("#lgPass", "123456")
    pg.click("#lgBtn")
    pg.wait_for_timeout(3000)
    back = pg.evaluate("""() => ({user: !!S.user, sid: S.sid, msgs: S.messages.length,
                                 url: location.search})""")
    ok(back["user"] is True, "登录成功，账号区恢复")
    ok(back["sid"] == sid, f"登录后仍停在这个会话（sid={back['sid']}）")
    ok(back["msgs"] >= 1, f"历史消息已重新加载（{back['msgs']} 条）")

    pg.screenshot(path="data/tmp-verify/auth_expired.png")
    ok(not errs, f"无 JS 报错 {errs[:2]}")
    b.close()
