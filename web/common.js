/* 三个页面共用的底座：选择器 / 转义 / 内联图标 / 同源请求 / 轻提示。
 *
 * 以前 app.js、agent.js、metrics.js 各写一份，而且已经分叉：
 * 客户页的 `api` 会把 5xx 响应里的 trace_id 挂到 Error 上（用户报障要靠它报号），
 * 工作台只给一句 "HTTP 500"——同一个后端错误，两个入口拿到的信息不一样。
 * 同源、无构建，直接 <script> 引入，必须排在页面自己的脚本前面。
 */
'use strict';

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
/* 内联 SVG 转 data URI：小图标只画一次，不必为它多跑一次请求 */
const SVG = (body) => 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(body);

/* 工作台的请求要带 `X-Client: agent`：服务端据此优先取工作台的 Cookie，
   客户页与工作台两个端口的登录态才不会互相覆盖。从 <body data-client="agent"> 读，
   调用点不必每次手工加头。 */
const CLIENT_TAG = (document.body && document.body.dataset.client) || '';

let toastTimer = 0;
/* 输入区是贴底布局，toast 用固定 bottom 会正好压在输入框上（实测矩形完全重叠）。
   按输入/回复区的实际顶边算，让它浮在上面 12px。 */
function placeToast() {
  const bar = $('.composer') || $('#replyArea');
  const visible = bar && bar.getBoundingClientRect().height > 0;
  const px = visible ? Math.max(24, innerHeight - bar.getBoundingClientRect().top + 12) : 100;
  document.documentElement.style.setProperty('--toast-bottom', `${Math.round(px)}px`);
}
function toast(text) {
  const el = $('#toast');
  if (!el) return;                 // 监控面板这类没有 toast 容器的页面，静默跳过
  el.textContent = text;
  placeToast();
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), 1800);
}

/* 后端错误体 → 给人看的一句话。
   FastAPI 的校验错误（422）长这样：{"detail":[{"loc":[...],"msg":"...","type":"..."}]}，
   detail 是数组——直接 new Error(数组) 到用户眼前就是「[object Object]」。
   这里把数组摊平成可读文案；message 优先（BizError 的业务文案都是字符串）。 */
function errText(body, fallback) {
  const d = body && (body.message || body.detail);
  if (!d) return fallback;
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map((x) => (x && x.msg) ? x.msg : String(x)).join('；');
  return String(d);
}

/* 同源请求：登录态在 httpOnly Cookie 里，自动携带，不手工拼 Authorization 头 */
async function api(path, opts = {}) {
  const headers = CLIENT_TAG
    ? {'X-Client': CLIENT_TAG, ...(opts.headers || {})}
    : (opts.headers || {});
  // 超时兜底：调用方没给 signal 时 30s 强制中断。慢接口（SSE 流）不走 api()，
  // 轮询/列表类请求卡死时界面至少能拿到错误提示，而不是永远转圈。
  let signal = opts.signal;
  if (!signal && AbortSignal.any) {
    signal = AbortSignal.any([AbortSignal.timeout(30000)]);
  }
  let r;
  try {
    r = await fetch(path, {...opts, credentials: 'same-origin', headers, signal});
  } catch (e) {
    // 超时中断转成一句人话；普通网络错误原样抛（调用方已有兜底文案）
    if (e && (e.name === 'TimeoutError' || e.name === 'AbortError')) {
      const err = new Error('请求超时，请稍后重试');
      err.timeout = true;
      throw err;
    }
    throw e;
  }
  if (!r.ok) {
    let msg = `${r.status}`, body = null;
    try { body = await r.json(); msg = errText(body, msg); } catch (e) {}
    const err = new Error(msg); err.status = r.status;
    /* 稳定错误码：前端要按它分流（例如 SESSION_CLAIM_REQUIRED = 本地会话钥匙失效，
       直接开新会话即可，不必当故障报错）。message 是给人看的，code 才是给程序的。 */
    err.code = (body && (body.code || body.code_name)) || null;
    // 5xx 兜底响应只给 trace_id，不给异常原文：跟着错误一起抛，界面才能让用户把它报出来
    err.traceId = (body && (body.trace_id || body.traceId)) || null;
    /* 登录态失效（令牌过期 / 被登出吊销）：只发信号，由页面决定怎么收场。
       这里不跳转、不清本地状态 —— 客户页要保留当前会话 id 与草稿，工作台要弹登录框，
       监控面板用的是另一套令牌，不该被一起带走。/auth/login 的 401 是"密码错"，
       必须排除，否则会把真正的错误原因盖成"登录已过期"。 */
    if (r.status === 401 && !path.startsWith('/auth/login')) {
      err.auth = true;
      try { if (typeof window.onAuthExpired === 'function') window.onAuthExpired(err); } catch (e) {}
    }
    throw err;
  }
  return r.status === 204 ? null : r.json();
}

/* ---------- 可视区高度（软键盘适配） ----------
   iOS / Android 键盘弹起时 `100dvh` **不缩**（dvh 跟的是布局视口），底部输入框会
   被键盘盖住；只能读 `visualViewport`。这里维护两个 CSS 变量：
   - `--vvh`：可视区高度（px），移动端的 .shell / 全屏面板改用它；
   - `--vv-top`：可视区在布局视口里的偏移（iOS 把页面顶上去时 >0），配合 margin-top
     让整块贴在可视区顶部，否则底部仍会被键盘裁掉一截。
   宽屏（>1060）直接清掉变量，布局继续走 100dvh —— 桌面浏览器缩放不该被这段逻辑影响。 */
function initViewportHeight() {
  const vv = window.visualViewport;
  const root = document.documentElement;
  const isNarrow = () => window.matchMedia('(max-width:1060px)').matches;
  let raf = 0;
  const apply = () => {
    raf = 0;
    if (!vv || !isNarrow()) {
      root.style.removeProperty('--vvh');
      root.style.removeProperty('--vv-top');
      return;
    }
    const h = Math.round(vv.height);
    if (h > 0) root.style.setProperty('--vvh', `${h}px`);
    root.style.setProperty('--vv-top', `${Math.max(0, Math.round(vv.offsetTop || 0))}px`);
  };
  const schedule = () => { if (!raf) raf = requestAnimationFrame(apply); };
  if (vv) {
    vv.addEventListener('resize', schedule);
    // iOS 顶页面时只改 offsetTop、不触发 resize，必须一起听
    vv.addEventListener('scroll', schedule);
  }
  window.addEventListener('resize', schedule);
  window.addEventListener('orientationchange', schedule);
  apply();
  return apply;
}
initViewportHeight();
