/* 客户客服页（原生 JS，无构建）。公共的 $ / $$ / esc / api / toast 见 common.js */
'use strict';

/* 模型偶尔无视「不要用 Markdown」，`**加粗**` 进了纯文本气泡就是两个星号。
   服务端落库前也会清一遍，这里是给流式过程兜底（token 是逐个推过来的）。 */
const stripMd = (s) => String(s ?? '')
  .replace(/\*\*(.+?)\*\*/g, '$1')
  .replace(/^#{1,6}\s*/gm, '')
  .replace(/^(\s*)[-*+]\s+/gm, '$1· ')
  .replace(/^\s*-{3,}\s*$/gm, '')
  .replace(/`([^`\n]+)`/g, '$1')
  .replace(/\n{3,}/g, '\n\n');
const nowHM = () => new Date().toTimeString().slice(0, 5);
/* 与服务端 created_at 的日期口径保持一致（YYYY-MM-DD），否则时间分隔行会重复两遍 */
const dayKey = (d = new Date()) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;

/* 品牌头像走静态文件（奶蛙）：相对路径解析到 /app/static/...，同源受 img-src 'self' 放行；
   原来的内联 SVG 星标已不用，图在 web/static/brand/naiwa.jpg，圆形/圆角裁切交给 CSS */
const BRAND = 'static/brand/naiwa.jpg';
const AGENT = SVG('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><defs><linearGradient id="a" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#4EA8FF"/><stop offset="1" stop-color="#2F6BFF"/></linearGradient></defs><rect width="64" height="64" rx="32" fill="url(#a)"/><circle cx="32" cy="29" r="9" fill="#fff"/><path d="M21 32a11 11 0 0 1 22 0" stroke="#fff" stroke-width="4" fill="none"/><rect x="17" y="31" width="7" height="11" rx="3.5" fill="#fff"/><rect x="40" y="31" width="7" height="11" rx="3.5" fill="#fff"/></svg>');

/* 商品目录只从 /shop/products 取（配置中心的商品档案是唯一数据源）。
   以前这里写死 4 个商品：配置里改了价格、上了新品，客户看到的还是旧的；
   而且购物车/收藏只存 product_id，前端用写死的映射反查，查不到就 filter(Boolean)
   静默丢掉——商品在车里、界面却是空的。 */
let CATALOG = [];
let BY_ID = Object.create(null);
function setCatalog(list) {
  CATALOG = Array.isArray(list) ? list : [];
  BY_ID = Object.fromEntries(CATALOG.map(p => [p.id, p]));
}
/* 无图商品的占位首字：跳过数字与空格，「316 不锈钢保温杯」要显示「不」而不是「3」 */
const prodInitial = (name) => {
  const m = String(name || '').match(/[\u4e00-\u9fa5A-Za-z]/);
  return m ? m[0] : '商';
};

/* 订单缩略图按商品名匹配目录里的主图，不再靠一张中文名→图片的硬编码表 */
const orderImg = (name) => {
  const key = (name || '').trim();
  if (!key) return '';
  const p = CATALOG.find(x => x.name && (key.includes(x.name) || x.name.includes(key)));
  return (p && p.img) || '';
};
const STATUS = {pending:['待分配','orange'], handling:['处理中','blue'], confirming:['待用户确认','purple'], closed:['已关闭','green'], cancelled:['已取消','gray']};
/* 工单终态：不再有客服插话，也不该继续轮询。/ 已取消同样算结束，不能只判 closed */
const TK_DONE = ['closed', 'cancelled'];
const QUICK = ['查订单 SO20261101001','物流到哪了','退货运费谁承担','转人工'];
/* 长会话只渲染最近这么多条，往上按需展开：几百轮的会话不会一次性重建整个 DOM */
const CHAT_PAGE = 80;
/* 等待期提示：检索/查单阶段没有 token，气泡只有三个点会被当成「卡住了」。
   先给一句通用的「正在理解您的问题」，等后端的具体事件（检索/查单/整理）到了再替换；
   工具名翻成人话，直接用后端 emit 的 tool_call 事件。 */
const WAIT_INIT = '正在理解您的问题…';
const TOOL_WORD = {
  list_orders: '订单列表', get_order: '订单详情', get_logistics: '物流轨迹',
  get_refund_progress: '退款进度', apply_refund: '退款申请', calc_refund: '退款金额',
  calc_coupon: '优惠计算', calc_price_diff: '差价计算', search_knowledge: '知识库',
};

/* 首屏占位的店名全站只有一份：index.html 里的 #brandName（HTML 先画出来，才不会先空一块再跳）。
   JS 不再自带一份字面量——换品牌只改 .env 的 SHOP_NAME 或配置中心，前端这里不用动。 */
const PLACEHOLDER_SHOP = ($('#brandName')?.textContent || '').trim();

/* localStorage 里的 JSON 可能被用户/插件改坏，解析失败直接回落默认值，避免整页白屏 */
function readJSON(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key) || 'null') ?? fallback; } catch (e) { return fallback; }
}

const S = {
  // 登录态存在 httpOnly Cookie 里，JS 读不到（XSS 也拿不走）。
  // qs_user 只是用户名/昵称等展示字段的缓存，用于首屏不闪；真伪以 /auth/me 为准。
  user: readJSON('qs_user', null),
  sid: null, messages: [], ticket: null, quote: null, lastId: 0, tickets: [],
  sessions: [], sesTotal: 0,           // 历史会话（登录用户）
  sesBlocked: false,       // 有会话挂着进行中工单（决定「彻底清空」按钮露不露）
  orders: [], shop: {favorites: [], cart: {}, browse: []},
  tab: 'orders', agentNew: false, agentSeen: new Set(), busy: false,
  chatWindow: CHAT_PAGE,   // 当前渲染窗口（条）
  hasMore: false,          // 服务端还有更早的消息
  symbol: '$',             // 店铺币种符号，boot 时从 /meta 取（跨境默认 USD）
  shopName: PLACEHOLDER_SHOP,  // 首屏用 HTML 占位，boot 后换成 /meta 的真实店名
  rating: null,            // 顶栏评分：一律以 /meta 为准（null = 不显示）
  stars: 0,                // 实心星数量也由后端算好，前端不再自己四舍五入
  badge: '',               // 顶栏副行标签，空串 = 不显示
  demo: true,              // 演示模式（/meta）：登录框才预填演示账号，上线关掉
  maxChars: 2000,          // 单条消息字数上限（与后端 MAX_MESSAGE_CHARS 同源）
  voice: false,            // 语音输入开关（/meta 下发）：后端没有真实 ASR 时恒为 false
  voiceSeconds: 60,        // 单次录音时长上限（/meta 下发，与后端 ASR_MAX_SECONDS 同源）
};
let menuIdx = -1;

/* ---------- 在途请求的作废机制 ----------
   流的收尾和轮询都是异步的：用户在这期间点「新对话」/切会话/登出，回来的数据不能再往
   新状态上写。两个序号就够了：
   - `sendToken`：每发起一轮问答 +1，收尾时对不上就整轮丢弃（含 done 里的 setSid）；
   - `sessionSeq`：每次 loadSession +1，晚到的历史响应不许覆盖后一次切换。
   另外 `/chat` 必须能中断（AbortController），否则切走后那一轮还会继续读流、写气泡。 */
let sendToken = 0;
let chatAbort = null;
let sessionSeq = 0;
/* 待发送的图片：上传接口先换回一个 /uploads/xxx.jpg 的地址，挂在输入区上，
   跟下一条消息一起发出去。不直接发是因为用户通常要再补一句「这个角磕破了」。 */
let pendingImage = null;
/* 图片还在上传中（压图 + 网络，慢的时候要几秒）：这期间发送会让消息裸奔出去 ——
   图上传完才挂到输入区，用户却以为刚才那句带着图。发送前先拦住。 */
let attachBusy = false;

function abortChat() {
  /* 主动中断当前一轮：先抬序号让在途收尾失效，再 abort 掉 fetch。 */
  sendToken += 1;
  if (chatAbort) { try { chatAbort.abort(); } catch (e) {} chatAbort = null; }
  S.busy = false;
  const btn = $('#btnSend'); if (btn) btn.disabled = false;
}

/** 当前店名：初始值就是 HTML 占位，/meta 到了替换成真实店名；两者都没有才返回空串 */
/* 选择器 / 转义 / 请求 / toast 都在 common.js（三页共用一份）。
   这里只留客户页自己的东西。 */

const shop = () => S.shopName || PLACEHOLDER_SHOP;

/* 复制：优先 Clipboard API（https / localhost 才有），否则退回 textarea + execCommand */
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text || '');
  } catch (e) {
    const ta = document.createElement('textarea');
    ta.value = text || ''; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    document.execCommand('copy'); ta.remove();
  }
  toast('已复制');
}
/* 登录响应体里带 Bearer 令牌（供脚本客户端用），Web 端只用 httpOnly Cookie。
   这些字段之外的东西一律不留在内存/本地存储里，避免令牌重新泄漏到 JS 可读的位置。 */
const pickUser = (r) => ({user_id: r.user_id, username: r.username, nickname: r.nickname, is_agent: r.is_agent});
function saveAuth() {
  if (S.user) {
    const {token, ...profile} = S.user;   // 兜底：任何路径都不会把 token 写进 localStorage
    localStorage.setItem('qs_user', JSON.stringify(profile));
  } else localStorage.removeItem('qs_user');
  localStorage.removeItem('qs_token');   // 清掉旧版本遗留的长期令牌（曾存在 localStorage 里）
}
/* Cookie 是 httpOnly 的，前端看不到，只能问服务端当前是谁 */
async function refreshMe() {
  try { S.user = await api('/auth/me'); saveAuth(); }
  catch (e) { if (e.status === 401) { S.user = null; saveAuth(); } }   // 网络抖动时保留缓存
}

/* ---------- 登录态失效 ----------
 * 令牌过期或账号在别处被登出后，页面还停留在"已登录"的样子：这时带着旧 sid 发消息会拿到
 * 403「无权访问该会话」，而 /session 直接 401 —— 以前用户只能清缓存才能恢复，而且会话
 * 记录也跟着没了。现在统一收口到这里：**保留 sid、已加载的消息和输入框草稿**（重新登录后
 * 原样接着聊），只把界面切回登录态并提示一次。
 */
let authExpiredAt = 0;      // 非 0 = 本轮已经处理过一次过期（登录成功后清零）
function handleAuthExpired() {
  if (authExpiredAt) return;      // 并发请求会一起 401，只处理一次
  const wasLogged = !!(S.user || (() => { try { return localStorage.getItem('qs_user'); } catch (e) { return null; } })());
  authExpiredAt = Date.now();
  abortChat();          // 在途的流作废
  stopPolling();        // 401 之后轮询只会一直 401
  S.user = null;
  S.sessions = []; S.sesTotal = 0; S.sesBlocked = false;
  saveAuth();
  renderSide(false); renderTickets(); renderSessions();   // 后两个在未登录时只显示占位，不发请求
  if (wasLogged) toast('登录已过期，请重新登录');
}
window.onAuthExpired = handleAuthExpired;

/* ---------- 渲染：左栏 ---------- */
function renderAccount() {
  const box = $('#account');
  if (!S.user) {
    // 演示账号只在演示模式（/meta 的 demo 标志）下预填；正式环境留空，别教用户猜账密
    const demo = S.demo;
    box.innerHTML = `
      <div class="acct-name">登录后可查订单、物流与退款进度</div>
      <label class="field-lbl" for="lgUser">用户名</label>
      <input class="field" id="lgUser" placeholder="如 alice" value="${demo ? 'alice' : ''}" autocomplete="username">
      <label class="field-lbl" for="lgPass">密码</label>
      <input class="field" id="lgPass" placeholder="请输入密码" type="password" value="${demo ? '123456' : ''}" autocomplete="current-password">
      <button class="btn primary" id="lgBtn">登录</button>
      ${demo ? '<div class="acct-name">演示账号 alice / 123456</div>' : ''}`;
    $('#lgBtn').onclick = doLogin;
    $('#lgPass').onkeydown = (e) => e.key === 'Enter' && doLogin();
    return;
  }
  box.innerHTML = `
    <div class="acct-name">当前账号 · ${esc(S.user.nickname || S.user.username)}</div>
    <button class="btn" id="newChat">新对话</button>
    <button class="btn" id="logout">退出登录</button>`;
  $('#newChat').onclick = newChat;
  $('#logout').onclick = async () => {
    try { await api('/auth/logout', {method: 'POST'}); } catch (e) {}   // 服务端吊销令牌 + 清 Cookie
    abortChat(); stopPolling();     // 登出后不能让在途的流/轮询继续改本地状态
    S.user = null; S.messages = []; S.sid = null; S.ticket = null;
    S.sessions = []; S.sesTotal = 0; S.sesBlocked = false;   // 换人登录不能继承上一个人的会话状态
    S.orders = []; S.shop = {favorites: [], cart: {}, browse: []};
    S.lastId = 0; S.agentSeen.clear(); S.agentNew = false;
    S.chatWindow = CHAT_PAGE; S.hasMore = false;
    saveAuth(); history.replaceState(null, '', location.pathname);
    renderChat(); renderSide(); renderPanel(); closeDrawers();
  };
}

function renderContacts() {
  // 「官方」标签与下面的「官方客服 奶蛙」重复，去掉后标题在 270px 左栏刚好不被截断
  const name = shop();
  const rows = [`
    <div class="cc active">
      <img src="${BRAND}" alt="">
      <div class="cc-body">
        <div class="cc-name" title="${esc(name)}">${esc(name)}</div>
        <div class="cc-sub">官方客服 奶蛙 · 在线</div>
      </div>
    </div>`];
  if (S.ticket && !TK_DONE.includes(S.ticket.status)) {
    rows.push(`
      <div class="cc">
        <img src="${AGENT}" alt="">
        <div class="cc-body">
          <div class="cc-name">人工客服 <span class="tag">人工</span>${S.agentNew ? '<span class="alert">新回复</span>' : ''}</div>
          <div class="cc-sub">${esc(S.ticket.ticket_no || '')} · ${esc((STATUS[S.ticket.status] || [''])[0])}</div>
        </div>
      </div>`);
  }
  $('#contacts').innerHTML = rows.join('');
}

/* 工单行：左栏前 5 条与「全部工单」弹层共用同一份模板 */
function tkRowHTML(t) {
  const [label, color] = STATUS[t.status] || [t.status, 'gray'];
  return `<div class="tk" data-tk="${t.id}" title="查看工单详情"><div><div class="no">${esc(t.ticket_no)}</div>
    <div class="sub">${esc(t.subject || '')}</div></div>
    <span class="pill ${color}">${label}</span></div>`;
}

const TK_PREVIEW = 5;    // 左栏只露最近几条，再多会把侧栏撑成长瀑布，反而找不到对话
const TK_PAGE = 20;      // 「全部工单」每页条数

async function renderTickets() {
  const box = $('#tickets');
  if (!S.user) { box.innerHTML = '<div class="empty mini">登录后可查看工单进度</div>'; return; }
  try {
    // limit 给足：左栏要显示"共 N 条"，只拉 5 条的话这个数字是错的
    const rows = await api('/ticket?limit=50');
    S.tickets = rows;
    if (!rows.length) { box.innerHTML = '<div class="empty mini">暂无工单记录<br>转人工后会出现在这里</div>'; return; }
    const more = rows.length > TK_PREVIEW
      ? `<button class="tk-more" id="tkMore">查看全部 ${rows.length}${rows.length >= 50 ? '+' : ''} 条 ›</button>`
      : '';
    box.innerHTML = rows.slice(0, TK_PREVIEW).map(tkRowHTML).join('') + more;
    const b = $('#tkMore');
    if (b) b.onclick = openTicketList;
  } catch (e) {
    box.innerHTML = '<div class="empty mini">暂时无法获取工单</div>';
  }
}

/* ---------- 历史会话（登录用户） ---------- */
function sesRowHTML(it) {
  const when = (it.last_at || '').slice(5);          // 只显示 MM-DD HH:MM，年份占地方
  const sid = esc(it.session_id);
  return `<div class="tk" data-ses="${sid}" title="打开这个会话">
    <div><div class="no">${esc(stripMd(it.preview || '（空会话）'))}</div>
      <div class="sub">${esc(when)} · ${it.message_count} 条</div></div>
    ${it.active_ticket_id ? '<span class="pill blue">工单</span>' : ''}
    <button class="tk-del" data-del-ses="${sid}" title="删除这个会话" aria-label="删除会话">×</button></div>`;
}

/* 删除会话：服务端是软删除（客服仍可追溯），但客户侧删了就彻底看不见。
   有进行中工单时会 409，提示先取消 —— 删了会话，客服点开工单就回放不出对话。 */
async function deleteSession(sid) {
  if (!sid) return;
  const ok = window.confirm(
    '删除后这个会话不会再出现在列表里，聊天记录也无法再打开。\n' +
    '（客服侧仍保留记录，用于售后追溯）\n\n确定删除？');
  if (!ok) return;
  try {
    await api(`/session/${encodeURIComponent(sid)}`, {method: 'DELETE'});
  } catch (e) {
    // 409 = 这个会话还挂着进行中的工单。顺手刷一次列表，把「工单」标记补出来 ——
    // 列表若是旧的（建单后没刷新），用户只会看到"删不掉"而看不出原因。
    if (e.status === 409) { toast(e.message); renderSessions(); return; }
    toast('删除失败：' + e.message);
    return;
  }
  S.sessions = S.sessions.filter(s => s.session_id !== sid);
  S.sesTotal = Math.max(0, S.sesTotal - 1);
  sesList.rows = sesList.rows.filter(s => s.session_id !== sid);
  sesList.total = Math.max(0, sesList.total - 1);
  // 删的正好是当前打开的那个：不清 sid 的话轮询会永远 404，只能手动点新对话
  if (S.sid === sid) newChat();
  renderSessions();
  if (!$('#sesListModal').hidden) renderSessionList();
  toast('会话已删除');
}

/* 清空之后的本地状态：服务端是「尽力而为」，挂着工单的会话会被跳过并回传清单，
   所以按 skipped_session_ids 反推还剩哪些，而不是简单地把列表清成空。
   注意别用 S.sesTotal 做「已全部清掉」的判断 —— 它是删除前的总数。 */
function applySessionsCleared(d) {
  const kept = new Set(d.skipped_session_ids || []);
  S.sessions = (S.sessions || []).filter(s => kept.has(s.session_id));
  S.sesTotal = kept.size;
  sesList.rows = sesList.rows.filter(s => kept.has(s.session_id));
  sesList.total = kept.size;
  // 正在聊的这个被清掉了：不清 sid 的话下一轮轮询会一直 404，界面卡在「发送中」
  if (S.sid && !kept.has(S.sid)) newChat();
  if (!$('#sesListModal').hidden) renderSessionList();
  return kept;
}

async function clearAllSessions() {
  const n = S.sesTotal || 0;
  if (!n) return;
  const ok = window.confirm(
    `确定清空全部 ${n} 个历史会话？\n` +
    '清空后这些对话不会再出现在列表里，也无法再打开，操作不可撤销。\n' +
    '（客服侧仍保留记录用于售后追溯；挂着进行中工单的会话会自动保留）');
  if (!ok) return;
  let d;
  try {
    d = await api('/sessions', {method: 'DELETE'});
  } catch (e) {
    toast('清空失败：' + e.message);
    return;
  }
  applySessionsCleared(d);
  S.sesBlocked = (d.skipped || 0) > 0;
  await renderSessions();
  toast(d.skipped
    ? `已清空 ${d.deleted} 个，${d.skipped} 个有进行中工单已保留`
    : `已清空 ${d.deleted} 个会话`);
}

/* 彻底清空：先按工单先后逐张取消进行中的工单，再清空全部会话。
   服务端是一张一张走状态机的，所以这里要把「撤了几张单」如实报出来 ——
   客户得知道自己刚撤了单，否则客服回访时他一脸茫然。 */
async function purgeAllSessions() {
  const n = S.sesTotal || 0;
  if (!n) return;
  const ok = window.confirm(
    `确定彻底清空全部 ${n} 个历史会话？\n\n` +
    '会先把进行中的工单逐张取消（客服端显示为「已取消」，不再跟进），然后清空所有会话。\n' +
    '取消的工单不会自动恢复，还需要人工处理的话请重新发起转人工。\n' +
    '操作不可撤销。');
  if (!ok) return;
  let d;
  try {
    d = await api('/sessions?cancel_tickets=1', {method: 'DELETE'});
  } catch (e) {
    toast('清空失败：' + e.message);
    return;
  }
  applySessionsCleared(d);
  S.sesBlocked = (d.skipped || 0) > 0;
  await renderSessions();
  const parts = [];
  if ((d.cancelled || []).length) parts.push(`已取消 ${d.cancelled.length} 张工单`);
  parts.push(`清空 ${d.deleted} 个会话`);
  if ((d.cancel_failed || []).length) parts.push(`${d.cancel_failed.length} 张工单取消失败已保留`);
  toast(parts.join('，'));
}

async function renderSessions() {
  const label = $('#sesLabel'), box = $('#sessions'), clear = $('#sesClear'), purge = $('#sesPurge');
  if (!label || !box) return;
  // 匿名用户没有「我的会话」这个概念，整块不显示（本地 sid 单人恢复是另一条路）
  if (!S.user) {
    label.hidden = true; box.hidden = true; box.innerHTML = '';
    if (clear) clear.hidden = true;
    if (purge) purge.hidden = true;
    return;
  }
  label.hidden = false; box.hidden = false;
  try {
    const d = await api('/sessions?limit=3');
    S.sessions = d.items || []; S.sesTotal = d.total || 0;
    // 空列表时留个「清空」按钮只会让人以为有东西可清
    if (clear) {
      clear.hidden = !S.sesTotal;
      clear.onclick = clearAllSessions;
    }
    // 「彻底清空」只在真有会话挂着工单时才露出来：没有工单的时候它和「清空全部」做的事完全一样，
    // 两个按钮并排只会让人犹豫点哪个。首页只加载 3 条，老会话上的工单靠「清空全部」回传的
    // skipped 数补上（S.sesBlocked）—— 否则按钮会藏在一个用户永远看不到的分支里。
    if ((S.sessions || []).some(s => s.active_ticket_id)) S.sesBlocked = true;
    if (purge) {
      purge.hidden = !S.sesBlocked;
      purge.onclick = purgeAllSessions;
    }
    if (!S.sessions.length) {
      box.innerHTML = '<div class="empty mini">还没有历史会话<br>聊过的对话会出现在这里</div>';
      return;
    }
    box.innerHTML = S.sessions.map(sesRowHTML).join('')
      + (S.sesTotal > S.sessions.length
          ? `<button class="tk-more" id="sesMore">全部 ${S.sesTotal} 个会话 ›</button>` : '');
    const b = $('#sesMore');
    if (b) b.onclick = openSessionList;
  } catch (e) { box.innerHTML = ''; }
}

let sesList = {rows: [], total: 0};

function closeSessionList() { const m = $('#sesListModal'); if (m) m.hidden = true; }

async function openSessionList() {
  const body = $('#sesListBody');
  body.innerHTML = '<div class="empty mini">加载中…</div>';
  $('#sesListFoot').hidden = true;
  $('#sesListModal').hidden = false;
  try {
    const d = await api('/sessions?limit=20');
    sesList = {rows: d.items || [], total: d.total || 0};
    renderSessionList();
  } catch (e) {
    body.innerHTML = '<div class="empty mini">暂时无法获取会话</div>';
  }
}

function renderSessionList() {
  const body = $('#sesListBody'), foot = $('#sesListFoot');
  body.innerHTML = sesList.rows.length
    ? sesList.rows.map(sesRowHTML).join('')
    : '<div class="empty mini">还没有历史会话</div>';
  const more = sesList.total > sesList.rows.length;
  const has = sesList.total > 0;
  foot.hidden = !has;
  // 「加载更多」靠右，「清空全部 / 彻底清空」靠左且弱化：批量删除是破坏性操作，不该和主按钮一样显眼
  foot.innerHTML = (has ? '<button class="ses-clear" id="sesClearAll" title="清空全部历史会话">清空全部</button>' : '')
    + (has ? '<button class="ses-clear" id="sesPurgeAll" '
        + 'title="先逐张取消进行中的工单，再清空全部历史会话">彻底清空</button>' : '')
    + (more ? '<button class="btn" id="sesMoreBtn">加载更多</button>' : '');
  const clr = $('#sesClearAll');
  if (clr) clr.onclick = clearAllSessions;
  const prg = $('#sesPurgeAll');
  if (prg) prg.onclick = purgeAllSessions;
  const b = $('#sesMoreBtn');
  if (b) b.onclick = async () => {
    b.disabled = true;
    const d = await api(`/sessions?limit=20&offset=${sesList.rows.length}`);
    sesList.rows = sesList.rows.concat(d.items || []);
    sesList.total = d.total || sesList.total;
    renderSessionList();
  };
}

/* 切到另一个会话：清干净上一轮的内存状态，再按 id 重新拉历史。
   不清的话 lastId 还停在上一个会话的最大 id，轮询会以为「没有新消息」。 */
async function switchSession(sid) {
  if (!sid) return;
  closeSessionList();
  closeDrawers();
  if (sid === S.sid) return;
  abortChat();                       // 上一个会话可能还在流式回答，先掐掉
  S.messages = []; S.lastId = 0; S.agentSeen.clear(); S.ticket = null; S.hasMore = false;
  S.chatWindow = CHAT_PAGE;
  renderChat();
  await loadSession(sid);
}

/* 「我的工单」全部列表。分页拉取而不是一次 200 条：老客户翻半年前的工单是低频操作，
   为它拖慢首屏不划算。 */
const tkList = {rows: [], hasMore: false, loading: false};

function closeTicketList() { $('#tkListModal').hidden = true; }

async function openTicketList() {
  tkList.rows = []; tkList.hasMore = false; tkList.loading = false;
  $('#tkListModal').hidden = false;
  closeDrawers();
  $('#tkListBody').innerHTML = '<div class="empty">加载中…</div>';
  await loadTicketsPage();
}

async function loadTicketsPage() {
  if (tkList.loading) return;
  tkList.loading = true;
  try {
    const rows = await api(`/ticket?limit=${TK_PAGE}&offset=${tkList.rows.length}`);
    tkList.rows.push(...rows);
    tkList.hasMore = rows.length === TK_PAGE;
    renderTicketList();
  } catch (e) {
    $('#tkListBody').innerHTML = `<div class="empty">加载失败：${esc(e.message)}</div>`;
  } finally {
    tkList.loading = false;
  }
}

function renderTicketList() {
  const body = $('#tkListBody');
  if (!tkList.rows.length) { body.innerHTML = '<div class="empty">暂无工单记录</div>'; return; }
  body.innerHTML = `<div class="tk-all">${tkList.rows.map(tkRowHTML).join('')}</div>`
    + (tkList.hasMore ? '<button class="btn" id="tkMoreBtn">加载更多</button>' : '');
  const b = $('#tkMoreBtn');
  if (b) b.onclick = loadTicketsPage;
}

/* 左栏重绘。`fetch=false` 只按内存数据重画，不重新请求工单/会话两个列表 ——
   发消息和收消息都在调它，一次对话来回十轮就是二十个多余请求，慢网下旧响应
   还会覆盖刚删掉的会话。列表数据由 bootstrap / 切会话 / 显式操作负责刷新。 */
function renderSide(fetch = true) {
  renderAccount(); renderContacts();
  if (fetch) { renderTickets(); renderSessions(); }
}

/* ---------- 渲染：对话 ---------- */
const toMin = (hm) => { const [h, m] = String(hm).split(':').map(Number); return (h || 0) * 60 + (m || 0); };
/* 每条消息都挂时间戳太吵（一屏能出现五六次「05:34」）：
   只在与上一条间隔 ≥5 分钟、或跨天时显示。 */
function showTime(m, idx) {
  if (!m.time) return false;
  const prev = idx > 0 ? S.messages[idx - 1] : null;
  if (!prev || !prev.time) return true;
  if (prev.day !== m.day) return true;
  return toMin(m.time) - toMin(prev.time) >= 5;
}

/* 引用来源：贴在气泡下方的一条折叠标签。
   正文里模型会按 [1][2] 标注，这里的编号与之一一对应，点开才展开，
   不展开时只占一行，不打断阅读。用原生 <details>：不需要额外脚本，
   CSP 收紧后也不会失效。 */
function citesHTML(srcs, idx) {
  if (!srcs || !srcs.length) return '';
  const items = srcs.map((s, i) => {
    const n = s.index || i + 1;
    const kind = s.source || '';
    return `<li><span class="cn">${n}</span><span class="ct">${esc(s.title || '未命名资料')}</span>${
      kind ? `<span class="ck">${esc(kind)}</span>` : ''}</li>`;
  }).join('');
  return `<details class="cites" data-cites="${idx}">
    <summary><span class="dots" aria-hidden="true"></span>参考来源 ${srcs.length} 条<i class="chev" aria-hidden="true"></i></summary>
    <ol>${items}</ol></details>`;
}

/* 失败时给用户的排障凭据：只露这串编号，不露异常原文（可能含模型地址、SQL、路径）。
   普通回答不会出现这一行。 */
function traceHTML(m) {
  // 故障兜底（系统繁忙 / 查询业务数据失败）默认就亮：用户当场就得能报障。
  // 正常回答只有点过👎才亮 —— 否则每条回答下面都挂一串编号，聊天记录全是噪音。
  if (!m.traceId || (!m.fault && m.rating !== 2)) return '';
  return `<div class="trace-no" title="把追踪号发给客服，可在日志里精确定位这次失败">
    <span class="t-lab">追踪号</span><code>${esc(m.traceId)}</code>
    <button class="t-cp" data-copy="${esc(m.traceId)}">复制</button></div>`;
}

function bubbleHTML(m, idx, cls = '') {
  const t = showTime(m, idx) ? `<div class="msg-time">${esc(m.time)}</div>` : '';
  if (m.role === 'user') {
    /* 图片不是正文：放在气泡里单独一块，文字用 .bubble-text 包起来。
       图片走 <a target=_blank> 让用户能看原图 —— 破损件、面单上的字要靠放大才看得清。 */
    const pic = m.image
      ? `<a class="bubble-pic" href="${esc(m.image)}" target="_blank" rel="noopener"
            title="查看原图"><img class="bubble-img" src="${esc(m.image)}"
            alt="客户发送的图片" loading="lazy"></a>`
      : '';
    const body = m.text ? `<div class="bubble-text">${m.html ?? esc(m.text)}</div>` : '';
    return `<div class="msg user${cls}" data-idx="${idx}"><div class="bubble${pic ? ' has-img' : ''}">${pic}${body}</div>${t}</div>`;
  }
  const who = m.role === 'agent' ? '客服小美' : '奶蛙';
  const tag = m.role === 'agent' ? '<span class="tag">人工</span>' : '<span class="tag">官方</span>';
  const img = m.role === 'agent' ? AGENT : BRAND;
  // 评价按钮：仅 AI 回答、且已经拿到服务端 message_id（流式过程中先不显示）
  const fb = (m.role === 'ai' && m.messageId && !m.streaming)
    ? `<div class="fb" data-msg="${m.messageId}">
        <button data-fb="up" class="${m.rating === 5 ? 'on' : ''}" title="有帮助">👍</button>
        <button data-fb="down" class="${m.rating === 2 ? 'on' : ''}" title="没帮到">👎</button>
      </div>` : '';
  return `<div class="msg ${m.role}${cls}" data-idx="${idx}">
    <div class="sender"><img src="${img}" alt=""><span class="name">${who}</span>${tag}</div>
    <div class="bubble">${m.html ?? esc(m.text)}</div>${citesHTML(m.sources, idx)}${traceHTML(m)}${fb}${t}</div>`;
}

function ticketHTML(tk) {
  const [label, color] = STATUS[tk.status] || [tk.status, 'orange'];
  const desc = {
    pending: '已转接人工客服，正在排队等待接入。客服回复会直接显示在本对话中。',
    handling: '人工客服已接入正在处理，回复会直接显示在本对话中。',
    confirming: '客服已给出处理结果，请在「我的工单」确认是否解决。',
    closed: '工单已关闭。如仍需帮助，直接在下方继续提问即可。',
    cancelled: '工单已取消。如仍需人工处理，重新说一句「转人工」即可。',
  }[tk.status] || '已转接人工客服。';
  // 有 id 才可点开详情（历史工单也能看流转记录）
  const attrs = tk.id
    ? `class="ticket-card clickable" data-tk="${tk.id}" title="查看工单详情"`
    : `class="ticket-card"`;
  return `<div ${attrs}><div><span class="no">${esc(tk.ticket_no || '')}</span>
    <span class="pill ${color}">${label}</span></div>
    <div class="desc">${desc}${tk.reason ? '<br>原因：' + esc(tk.reason) : ''}</div></div>`;
}

/* 服务端消息 -> 本地消息结构（首屏恢复与向前翻页共用） */
function toMsg(m) {
  // 只有「当前活跃工单」才谈得上 pending/handling/confirming；
  // 非活跃工单在服务端只可能是 closed（active_of_session 只返回未关闭的），别硬写成待分配。
  const cur = S.ticket && S.ticket.id === m.ticket_id ? S.ticket : null;
  return {
    serverId: m.id,
    role: m.role === 'assistant' ? 'ai' : m.role,
    text: m.content, html: esc(stripMd(m.content)),
    // 客户发来的图片（/uploads/xxx.jpg）：有值就渲染图，content 可能是空的
    image: m.media_url || null,
    time: (m.created_at || '').slice(11, 16),
    day: (m.created_at || '').slice(0, 10),
    messageId: m.role === 'assistant' ? m.id : null,
    sources: m.sources && m.sources.length ? m.sources : null,
    // 每条回答的服务端都带 trace_id（点👎时要能报障）；fault 决定是否默认露出
    traceId: m.trace_id || null,
    fault: !!m.fault,
    // 点赞/点踩状态：从服务端恢复，否则刷新后「已点👎」丢了、追踪号又藏回去
    rating: m.rating ?? null,
    ticket: m.ticket_id
      ? {id: m.ticket_id, ticket_no: cur ? cur.ticket_no : '', status: cur ? cur.status : 'closed'}
      : null,
  };
}

/* 上一帧已经画在屏幕上的消息下标。
   renderChat() 是整表重建（innerHTML 全换），新节点会重新触发 `.msg{animation:in}` —— 
   老消息从 opacity:0 再淡入一遍，观感就是「整个画面闪一下」。所以「已经在屏幕上的」这个下标集合
   要跳过动画（`.no-anim`），只有真正新出现的消息才淡入。 */
let chatSeen = new Set();

function renderChat(keepScroll = false) {
  const chat = $('#chat');
  // 展开更早消息时用「首条可见消息」做锚点：直接拿 scrollHeight 差值不准，
  // 因为 .chat 是 smooth 滚动，读取时可能还在动画中途。
  let anchor = null, anchorTop = 0;
  if (keepScroll) {
    const top = chat.scrollTop;
    for (const el of $$('#chat .msg[data-idx]', chat)) {
      if (el.offsetTop + el.offsetHeight >= top) {
        anchor = el.dataset.idx;
        anchorTop = el.offsetTop;
        break;
      }
    }
  }
  if (!S.messages.length) {
    chatSeen = new Set();
    chat.innerHTML = `
      <div class="msg ai" data-idx="-1">
        <div class="sender"><img src="${BRAND}" alt=""><span class="name">奶蛙</span><span class="tag">官方</span></div>
        <div class="bubble">您好，我是奶蛙，${esc(shop())}官方客服 👋\n查订单、物流、退换货，随时问我。</div>
      </div>
      <div class="chips">${QUICK.map(q => `<button class="chip" data-ask="${esc(q)}">${esc(q)}</button>`).join('')}</div>`;
  } else {
    const total = S.messages.length;
    const start = Math.max(0, total - S.chatWindow);
    const parts = [];
    // 上面还有没渲染的（本地窗口截断，或服务端还有更早的历史）
    if (start > 0 || S.hasMore) {
      parts.push(`<button class="earlier" id="earlier">查看更早的消息${start ? `（还有 ${start} 条）` : ''}</button>`);
    }
    let lastDay = '';
    const seenNext = new Set();
    for (let i = start; i < total; i++) {
      const m = S.messages[i];
      if (m.day && m.day !== lastDay) { parts.push(`<div class="time-sep">${esc(m.day)}</div>`); lastDay = m.day; }
      const cls = chatSeen.has(i) ? ' no-anim' : '';
      parts.push(bubbleHTML(m, i, cls) + (m.ticket ? ticketHTML(m.ticket) : ''));
      seenNext.add(i);
    }
    chat.innerHTML = parts.join('');
    chatSeen = seenNext;
  }
  if (keepScroll && anchor !== null) {
    const el = $(`#chat .msg[data-idx="${anchor}"]`, chat);
    if (el) {
      // smooth 会让补偿失效：赋值那一刻先切成 auto，落位后再交还给 CSS
      chat.style.scrollBehavior = 'auto';
      chat.scrollTop += el.offsetTop - anchorTop;
      chat.style.scrollBehavior = '';
    }
  } else {
    chat.scrollTop = chat.scrollHeight;
  }
  $$('.chip[data-ask]', chat).forEach(b => b.onclick = () => send(b.dataset.ask));
  const e = $('#earlier', chat);
  if (e) e.onclick = showEarlier;
}

/* 一轮回答结束时，只需要给这一条消息补上「时间戳 / 来源 / 追踪号 / 评价按钮 / 工单卡」。
   以前这里调 renderChat() 整表重建，代价是：所有消息重播入场动画、历史气泡里的图片重新解码、
   `.shell` 的 backdrop-filter 整块重新栅格化 —— 肉眼看到的就是回答刚落定时「画面闪一下」。
   现在只替换这一条消息的节点（连同它后面的工单卡），其余 DOM 一动不动。
   拿不到节点（比如流式期间轮询把窗口改过）就退回整表重绘，宁可闪一下也不能少内容。 */
function finalizeBubble(idx) {
  const m = S.messages[idx];
  const el = $(`#chat .msg[data-idx="${idx}"]`);
  if (!m || !el) { renderChat(); return false; }
  const chat = $('#chat');
  const atBottom = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 40;

  const box = document.createElement('div');
  box.innerHTML = bubbleHTML(m, idx, ' no-anim') + (m.ticket ? ticketHTML(m.ticket) : '');
  const next = box.firstElementChild;
  // oldTk 是原来那条工单卡（.msg 的兄弟节点）：不摘掉会和新卡并排出现两张
  const oldTk = el.nextElementSibling;
  if (oldTk && oldTk.classList.contains('ticket-card')) oldTk.remove();
  el.replaceWith(next);
  const tk = box.querySelector('.ticket-card');
  if (tk) next.after(tk);
  chatSeen.add(idx);
  // 补了时间戳/评价按钮后高度会变，原本贴着底的才跟着贴底；用户翻上去看历史就别拽回来
  if (atBottom) chat.scrollTop = chat.scrollHeight;
  return true;
}

/* 「查看更早的消息」：先展开本地窗口；本地已到底就向服务端翻一页 */
async function showEarlier() {
  if (S.chatWindow < S.messages.length) {
    S.chatWindow += CHAT_PAGE * 2;
    renderChat(true);
    return;
  }
  if (!S.hasMore || !S.sid) return;
  const firstId = S.messages[0] && S.messages[0].serverId;
  if (!firstId) return;
  const btn = $('#earlier');
  if (btn) { btn.disabled = true; btn.textContent = '加载中…'; }
  try {
    const data = await api(`/session/${S.sid}?before_id=${firstId}`, {headers: claimHeaders(S.sid)});
    const older = (data.messages || []).map(toMsg);
    if (older.length) {
      S.messages = [...older, ...S.messages];
      S.chatWindow += older.length;   // 窗口跟着涨，保持当前可见的那一段不跳
    }
    S.hasMore = !!data.has_more;
    renderChat(true);
  } catch (err) {
    toast('加载更早消息失败：' + err.message);
    if (btn) { btn.disabled = false; btn.textContent = '查看更早的消息'; }
  }
}

/* ---------- 发送 & 流式 ---------- */
function appendBubble(m) {
  S.messages.push(m);
  renderChat();
  return $('#chat').lastElementChild;
}

async function send(text) {
  if (voiceOpen) closeVoice();   // 发消息和录音是互斥的：先把麦克风放开
  text = (text || '').trim();
  // 只发一张图不打字是正常用法（破损件、错发商品的照片），别当成空消息拦掉
  if ((!text && !pendingImage) || S.busy) return;
  // 图还在上传：等它传完再发（或先移除图片），否则这句会裸奔出去
  if (attachBusy) { toast('图片还在上传，稍等一下再发送'); return; }
  // 字数上限与后端 MAX_MESSAGE_CHARS 同源（/meta 下发）：超限在本地拦，
  // 别让用户打完一大段才收到一个 422
  if (text.length > S.maxChars) { toast(`一条消息最多 ${S.maxChars} 字，当前的有点长，删减一些再发`); return; }
  if (S.quote) { text = `引用「${S.quote.slice(0, 28)}」：${text}`; clearQuote(); }
  const img = pendingImage;
  pendingImage = null;
  clearAttach();
  const input = $('#input');
  input.value = ''; input.style.height = 'auto';
  S.busy = true; $('#btnSend').disabled = true;
  S.agentNew = false;
  S.lastActive = Date.now();     // 刚说过话：接下来 2 分钟要轮询（客服可能插话）
  closeDrawers();
  setFnPanel(false);

  /* 这一轮的编号：期间如果用户点了新对话/切了会话，abortChat() 会把它抬走，
     流收尾时对不上就直接丢弃，绝不再往新会话里写 sid / lastId / 气泡。 */
  const myToken = ++sendToken;
  const ctrl = new AbortController();
  chatAbort = ctrl;
  const hadTicket = !!S.ticket;      // 本轮之前有没有工单：用来判断"刚转人工"

  S.messages.push({role:'user', text, image: img ? img.url : null, time: nowHM(), day: dayKey()});
  const ai = {role:'ai', text:'', time:'', day: dayKey(), streaming:true};
  S.messages.push(ai);
  // 流式过程中轮询可能重建整个列表（客服恰好插话），这里只记索引、每次重新定位 DOM，
  // 否则 bubble/last 会指向已从文档里摘掉的节点，导致用户看不到后续 token。
  const aiIdx = S.messages.length - 1;
  const bubbleOf = () => $(`#chat .msg[data-idx="${aiIdx}"] .bubble`);
  renderChat();

  const typing = bubbleOf();
  if (typing) typing.innerHTML = '<span class="typing"><i></i><i></i><i></i></span>'
    + `<span class="wait-text">${esc(WAIT_INIT)}</span>`;

  try {
    const res = await fetch('/chat', {
      method: 'POST',
      credentials: 'same-origin',
      headers: {'Content-Type':'application/json', ...claimHeaders(S.sid)},
      body: JSON.stringify({content: text, session_id: S.sid, stream: true,
                            ...(img ? {image_url: img.url} : {})}),
      signal: ctrl.signal,
    });
    // 非 2xx 时后端也会回 JSON（可能带 trace_id）：只抛 `HTTP 500` 就把追踪号丢了，
    // 用户报障时只能干瞪眼。这里读一次 body，把 code/message/trace_id 都带进 Error
    //（422 校验错误的 detail 是数组，errText 负责摊平成可读文案）。
    if (!res.ok) {
      let body = null;
      try { body = await res.json(); } catch (e) {}
      const err = new Error(errText(body, `HTTP ${res.status}`));
      err.status = res.status;
      err.code = body && body.code;
      err.traceId = (body && body.trace_id) || null;
      throw err;
    }

    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = '', textBuf = '', gotToken = false, waitText = WAIT_INIT;

    /* 第一个 token 到达前，把「正在查订单…」这类进度写在三个点后面。
       一旦开始出字就再也不动它 —— 正文已经接管了气泡。 */
    const setWait = (t) => {
      if (gotToken || textBuf || !t || t === waitText) return;
      const b = bubbleOf();
      if (!b) return;
      waitText = t;
      b.innerHTML = '<span class="typing"><i></i><i></i><i></i></span>'
        + `<span class="wait-text">${esc(t)}</span>`;
    };

    const handle = (ev) => {
      if (ev.event === 'retrieving') {
        setWait('正在检索知识库…');
      } else if (ev.event === 'token_reset') {
        // 工具轮先前推出去的字是模型的过渡语（「我先帮您查一下」），不是回答：撤回来重新等。
        // 只在过渡语超过首包长度时才会走到这里。
        gotToken = false; textBuf = ''; waitText = '';
        const b0 = bubbleOf();
        if (b0) b0.innerHTML = '<span class="typing"><i></i><i></i><i></i></span>';
      } else if (ev.event === 'progress') {
        // 模型在调工具前写的那句过渡语（「我先帮您查一下最近三笔订单」）。
        // 它不会进正文，但拿来当等待文案比机械的「正在查询订单列表…」自然。
        setWait(ev.text);
      } else if (ev.event === 'tool_call') {
        setWait(`正在查询${TOOL_WORD[ev.name] || '相关信息'}…`);
      } else if (ev.event === 'generating') {
        setWait('正在整理回答…');
      } else if (ev.event === 'token') {
        gotToken = true;
        textBuf += ev.text || '';
        const b = bubbleOf();
        if (b) b.innerHTML = esc(textBuf) + '<span class="cursor"></span>';
        $('#chat').scrollTop = $('#chat').scrollHeight;
      } else if (ev.event === 'ticket') {
        ai.ticket = {ticket_no: ev.ticket_no, status: ev.status || 'pending', reason: ev.reason || ''};
        S.ticket = {ticket_no: ev.ticket_no, status: ev.status || 'pending', reason: ev.reason || ''};
        // 工单是 SSE 推来的，此刻比轮询更早：顺手把左栏会话列表拉一次，
        // 让那条会话立刻显示「工单」标记（否则用户会以为它还能直接删掉）
        renderSessions();
      } else if (ev.event === 'sources') {
        // RAG 在生成答案之前就推送来源；这里只记录，等这一轮结束统一渲染，
        // 免得回答还在打字时气泡下面先冒出一条"参考来源"
        ai.sources = ev.sources || null;
      } else if (ev.event === 'done') {
        // 只在「这一轮还是最新一轮」时才改会话指针：用户中途点了新对话，
        // 这里把 sid 改回去就等于把人拽回旧会话，下一句还发进旧会话。
        if (ev.session_id && myToken === sendToken) setSid(ev.session_id);
        // 新建匿名会话时后端下发访问凭证：存下来，不然下一次打开/轮询就没钥匙了。
        // 只在最新一轮采纳（同 sid 的守卫），中途切走的旧请求不该覆盖当前凭证。
        if (ev.claim_token && myToken === sendToken) setClaim(ev.session_id, ev.claim_token);
        // 同步轮询游标：不更新的话，有工单时第一次 pollOnce 会 since_id=0 全量拉一遍，
        // 把刚渲染完的几十条消息再下载一次（长会话尤其明显）
        if (ev.assistant_message_id) {
          ai.messageId = ev.assistant_message_id;
          S.lastId = Math.max(S.lastId, ev.assistant_message_id);
        }
        if (!textBuf && ev.answer) textBuf = ev.answer;
        // 追踪号每轮都会随 done 回来（点👎后要能报）；fault 表示这轮是故障兜底
        if (ev.trace_id) ai.traceId = ev.trace_id;
        if (ev.fault) ai.fault = true;
        // 兜底：知识库检索那条路径有独立的 sources 事件，问答流只有 done 里带
        if (ev.sources && ev.sources.length) ai.sources = ev.sources;
      } else if (ev.event === 'error') {
        // 服务端只回 trace_id 不回异常原文；把它挂在消息上，用户反馈问题时能直接报出来
        ai.traceId = ev.trace_id || null;
        ai.fault = true;
        textBuf = textBuf || `${ev.message || '出了点小状况'}。`;
      }
    };

    for (;;) {
      const {done, value} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {stream: true});
      const parts = buf.split('\n\n');
      buf = parts.pop() || '';
      for (const part of parts) {
        const line = part.split('\n').find(l => l.startsWith('data: '));
        if (!line) continue;
        try { handle(JSON.parse(line.slice(6))); } catch (e) {}
      }
    }

    ai.text = textBuf || '抱歉，我这边没有生成出答案，您可以说得具体一些，或输入「转人工」。';
    ai.html = esc(stripMd(ai.text));
    ai.time = nowHM(); ai.streaming = false;
    // 先把正文就地补上（去掉打字光标），时间戳/来源/工单卡由收尾的 finalizeBubble 统一补，
    // 否则「什么情况下才显示时间」的判定要在这里再写一份。
    if (gotToken) {
      const b = bubbleOf();
      if (b) b.innerHTML = ai.html;
    }
  } catch (e) {
    // 主动中断（新对话 / 切会话 / 登出）不是故障：不写错误气泡，也不补拉
    if (e.name === 'AbortError' || myToken !== sendToken) return;
    // 这轮没发出去（网络/401/后端报错）：图片挂回输入区，别让用户重选一遍
    if (img) setPendingImage(img.url);
    if (e.status === 401) {
      // 登录过期：这句话服务端根本没受理。把原文塞回输入框，重新登录后不用重打。
      ai.text = '登录已过期，这句话没有发出去。重新登录后再点一次发送就行。';
      ai.html = esc(ai.text); ai.time = nowHM(); ai.streaming = false;
      /* abortChat 先走：它负责抬序号、把 busy 与发送按钮复位（幂等）。
         handleAuthExpired 里有 3 秒去重 —— 首屏 /auth/me 刚 401 过的话这次不会再执行，
         状态复位不能指望它。 */
      abortChat();
      handleAuthExpired();
      if (!input.value.trim()) { input.value = text; input.dispatchEvent(new Event('input')); }
      renderChat();
      return;
    }
    // 带 traceId 说明请求已经打到服务端、是后端出错：服务端文案本身就是给人看的
    //（「服务内部错误，请稍后重试」「当前咨询人数较多」），不必再套一层前缀。
    ai.text = e.traceId ? e.message : `网络好像不太稳定，请稍后再试（${e.message}）`;
    ai.html = esc(ai.text); ai.time = nowHM(); ai.streaming = false;
    ai.traceId = e.traceId || ai.traceId || null;
    ai.fault = !!ai.traceId;   // 带号说明是后端出错，默认亮出来
    renderChat();
    // 没有 traceId 说明是连接层断了（不是服务端主动报错）。图多半照常跑完并落库了，
    // 只是 token 没送到浏览器 —— 补一次增量拉取，把真答案接回来。
    if (!e.traceId) await recoverFromBrokenStream(ai);
  } finally {
    if (chatAbort === ctrl) chatAbort = null;
  }
  // 流正常结束、但用户已经切到别的会话：这一轮的收尾（busy 复位、重绘、轮询）全部作废，
  // 状态由 abortChat() 的发起方负责清理
  if (myToken !== sendToken) return;
  S.busy = false; $('#btnSend').disabled = false;
  if (!matchMedia('(hover: none)').matches) input.focus();   // 桌面端把焦点还给输入框；触屏不抢焦点（会弹键盘）
  if (S.ticket && !hadTicket) renderTickets();   // 刚转人工：左栏工单列表要出现这张单
  renderSide(false);
  // 只补这一条回答的元信息，不整表重绘：整表重绘会让所有消息重播入场动画，画面会闪一下。
  // 断流恢复可能把 ai 从列表里摘掉了（用真答案替换了错误气泡），那就退回整表重绘。
  if (S.messages[aiIdx] === ai) finalizeBubble(aiIdx);
  else renderChat();
  if (S.ticket) pollOnce();
}

/* 流断了，服务端未必没答完。
   真实场景：手机切网、地下车库、代理超时 —— 浏览器这边读流报错，但工作线程那一轮
   graph 照样跑完、回答照样落库。不补拉的话用户看到「网络不稳定」，刷新一下才发现
   答案早就在了。拉到了就用真实回答替掉那条错误提示。 */
async function recoverFromBrokenStream(errMsg) {
  if (!S.sid) return;
  const got = await pollOnce({includeAi: true});
  if (!got) return;                       // 服务端确实没产出，保留错误提示
  const idx = S.messages.indexOf(errMsg);
  if (idx >= 0 && errMsg.traceId == null) S.messages.splice(idx, 1);   // 有真答案就别留错误气泡
  renderChat();
}

/* 当前会话 id 存一份本地：URL 里的 ?sid= 只够刷新和分享用，用户直接把页面关掉
   （或从浏览器首页图标进来）时 URL 就没了 —— 不存的话下次打开等于开新对话，
   历史全丢，而这恰恰是「我刚才说的那个订单呢」的来源。 */
const SID_KEY = 'qs_sid';

/* 匿名会话的访问凭证。sid 本身不再是访问凭据了：它会进截图、客服转发的链接、
   访问日志（?sid=），拿到就能读完整段含地址电话的对话。后端在建匿名会话时下发
   一把钥匙（done 事件的 claim_token / claim 接口轮换），这里按 sid 存本地，
   所有会话请求带 X-Claim 头回传。最多留 6 个，多了淘汰最久没碰的。 */
const CLAIM_KEY = 'qs_claims';
const CLAIM_MAX = 6;

function claims() {
  try { return JSON.parse(localStorage.getItem(CLAIM_KEY) || '{}') || {}; } catch (e) { return {}; }
}
function getClaim(sid) { return sid ? (claims()[sid] || '') : ''; }
function setClaim(sid, token) {
  if (!sid || !token) return;
  const m = claims();
  delete m[sid];                 // 删了再插 = 挪到末尾，最近用的排最后
  m[sid] = token;
  const keys = Object.keys(m);
  while (keys.length > CLAIM_MAX) delete m[keys.shift()];
  try { localStorage.setItem(CLAIM_KEY, JSON.stringify(m)); } catch (e) {}
}
function claimHeaders(sid) {
  const t = getClaim(sid);
  return t ? {'X-Claim': t} : {};
}

function setSid(sid) {
  if (!sid || S.sid === sid) return;
  S.sid = sid;
  history.replaceState(null, '', `?sid=${sid}`);
  try { localStorage.setItem(SID_KEY, sid); } catch (e) {}
}

/* ---------- 会话恢复 / 轮询 ---------- */
/** 打开一个会话。返回 'ok' | 'auth'（登录过期，sid 保留待重登） | 'gone'（打不开，已清 sid）。 */
async function loadSession(sid) {
  /* 连点两个会话时，A 的响应可能晚于 B 到达；带着序号回来对不上就丢弃，
     否则界面停在 A 的内容而 URL 是 B，下一句又发去 A。 */
  closeVoice();                    // 切会话就别继续录了：转出来的字不知道往哪条会话填
  const seq = ++sessionSeq;
  try {
    const data = await api(`/session/${sid}`, {headers: claimHeaders(sid)});
    if (seq !== sessionSeq) return 'ok';   // 已被后一次切换取代，结果丢弃即可
    S.sid = sid;
    try { localStorage.setItem(SID_KEY, sid); } catch (e) {}
    // 工单状态由 /session 一并返回，匿名会话也能看到（不必再拉一次工单列表）
    S.ticket = data.ticket
      ? {id: data.ticket.id, ticket_no: data.ticket.ticket_no, status: data.ticket.status,
         reason: data.ticket.reason || ''}
      : null;
    S.messages = (data.messages || []).map(toMsg);
    S.lastId = (data.messages || []).reduce((a, m) => Math.max(a, m.id || 0), 0);
    S.hasMore = !!data.has_more;
    S.chatWindow = CHAT_PAGE;    // 重新打开会话从最近一页开始，别把上一轮的展开状态带过来
    chatSeen = new Set();        // 换会话了，这些消息对屏幕来说全是新的，照常淡入
    renderChat(); renderSide();
    return 'ok';
  } catch (e) {
    if (seq !== sessionSeq) return 'ok';   // 已经在打开别的会话了，别把它的 sid 清掉
    if (e.status === 401) {
      // 只是登录过期，不是会话没了 —— **不能**清 sid 和 localStorage：
      // 清了以后重新登录也回不到这个会话（以前就是这样丢的）。
      // 记进当前状态：这期间发消息会带上它，登录后 doLogin 按它把会话接回来。
      S.sid = sid;
      handleAuthExpired();
      return 'auth';
    }
    // 会话被归档、或换了账号（无权访问）：留着这串 id 只会每次打开都失败一次
    const lostClaim = e.code === 'SESSION_CLAIM_REQUIRED';
    history.replaceState(null, '', location.pathname);
    try { localStorage.removeItem(SID_KEY); } catch (err) {}
    S.sid = null;
    if (lostClaim) {
      // 本地这本「钥匙」已经对不上了（清过浏览器数据、换了设备、或是升级前的旧会话）：
      // 别让页面停在一屏打不开的旧消息上，直接开新的，并说清发生了什么。
      S.messages = []; S.ticket = null; S.lastId = 0; S.hasMore = false;
      chatSeen = new Set();
      renderChat(); renderSide();
      toast('原会话已失效，已为你开启新对话');
    }
    return 'gone';
  }
}

/** 轮询失败时不要安静地什么都不发生 */
let pollFails = 0;
let pollDelay = 6000;
const POLL_MIN = 6000, POLL_MAX = 60000;

function stopPolling() { clearTimeout(pollTimer); pollTimer = 0; }

/* 只在「可能有人会给我发消息」时轮询。
   之前是无条件每 6 秒一次：用户只是打开页面看看商品、没有任何工单，也在持续打
   /session —— 1000 个在线用户就是 160+ req/s 的纯空转。 */
function shouldPoll() {
  if (!S.sid) return false;
  if (S.busy) return true;                                    // 正在等回答
  if (S.ticket && !TK_DONE.includes(S.ticket.status)) return true;   // 工单在流转，客服可能插话
  return Date.now() - (S.lastActive || 0) < 120000;            // 刚聊过 2 分钟
}

function handlePollError(e) {
  pollFails += 1;
  // 指数退避：网络抖一下就每 6 秒猛敲一次只会让情况更糟
  pollDelay = Math.min(POLL_MAX, POLL_MIN * Math.pow(2, pollFails - 1));
  if (e.status === 401) {
    // 登录过期：钩子已经切回登录态，这里只要停掉轮询，别让它在后台一直 401
    stopPolling();
    return;
  }
  if (e.status === 404) {
    // 会话被归档或删除：继续轮询永远是 404，只会白烧请求
    stopPolling();
    toast('这个会话已结束，可以点「新对话」重新开始');
    return;
  }
  if (e.status === 429) { toast('操作过于频繁，稍后自动重试'); return; }
  if (e.status === 403 && e.code === 'SESSION_CLAIM_REQUIRED') {
    // 钥匙对不上（本地被清过 / 换了设备）：轮询下去只会每 6 秒 403 一次
    stopPolling();
    toast('原会话已失效，已为你开启新对话');
    newChat();
    return;
  }
  if (pollFails === 3) toast('连接不太稳定，正在自动重试');     // 只提示一次，不刷屏
}

/**
 * 拉一次增量消息。
 * @param {{includeAi?: boolean}} opts includeAi=true 时把服务端已有、本地没有的
 *        AI 回答也接回来 —— 流断了但服务端其实已经答完时靠它恢复。
 * @returns {Promise<boolean>} 是否有新内容
 */
async function pollOnce(opts = {}) {
  /* 先记下这次请求对应哪个会话：await 期间用户可能切走，回来的数据不能再往新会话里塞
     （否则旧会话的回复灌进新会话，lastId 还会被抬到旧会话的 id，历史再也拉不回来）。 */
  const sid = S.sid;
  if (!sid) return false;
  let data;
  try {
    // 增量拉取：只取 id 大于本地最大 id 的新消息，避免每次轮询都重传整段历史
    const qs = S.lastId ? `?since_id=${S.lastId}` : '';
    data = await api(`/session/${sid}${qs}`, {headers: claimHeaders(sid)});
  } catch (e) {
    if (sid !== S.sid) return false;
    handlePollError(e);
    return false;
  }
  if (sid !== S.sid) return false;    // 期间切了会话，这批数据属于上一个会话
  pollFails = 0; pollDelay = POLL_MIN;

  let added = false;
  for (const m of data.messages || []) {
    if (m.id) S.lastId = Math.max(S.lastId, m.id);
    if (m.role === 'agent' && !S.agentSeen.has(m.id)) {
      S.agentSeen.add(m.id);
      S.messages.push({role:'agent', text: m.content, html: esc(stripMd(m.content)),
        time: (m.created_at || '').slice(11, 16), day: (m.created_at || '').slice(0, 10)});
      S.agentNew = true; added = true;
    }
    // 断流恢复：本地没有这条回答（没有 messageId），但服务端已经落库了
    if (opts.includeAi && m.role === 'assistant' && m.id
        && !S.messages.some(x => x.messageId === m.id)) {
      S.messages.push(toMsg(m));
      added = true;
    }
  }
  // 工单状态随 /session 一起返回，不再每次轮询都拉一遍工单列表
  const tk = data.ticket;
  let repaint = false;
  // 工单有无 / 状态变化时，左栏「历史会话」那条要立刻带上（或去掉）「工单」标记 ——
  // 否则客户刚转完人工，列表里那条看起来"没有工单"，点删除才发现删不掉（后端 409）。
  let ticketChanged = false;
  if (tk) {
    if (!S.ticket || S.ticket.status !== tk.status || S.ticket.ticket_no !== tk.ticket_no) {
      S.ticket = {id: tk.id, ticket_no: tk.ticket_no, status: tk.status, reason: tk.reason || ''};
      added = true; ticketChanged = true;
    }
    // 流式 ticket 事件只带工单号，这里补回 id，气泡里的工单卡片才点得开
    for (const m of S.messages) {
      if (m.ticket && m.ticket.id == null && m.ticket.ticket_no === tk.ticket_no) {
        m.ticket.id = tk.id; repaint = true;
      }
    }
  } else if (S.ticket && !TK_DONE.includes(S.ticket.status)) {
    // 客服已关闭工单：服务端的 active_ticket_id 被清空
    S.ticket = null; added = true; ticketChanged = true;
  }
  if (added) {
    renderChat(); renderSide(false);
    // 只在工单真的变了才多拉一次列表（正常轮询不额外发请求）
    if (ticketChanged) renderSessions();
  }
  // 只是给工单卡补了 id（内容没变）：单独重绘一次让它可点，别把 added 置真 ——
  // added 是「拉到了新内容」的语义，断流恢复靠它判断要不要撤掉错误气泡。
  else if (repaint) renderChat();
  return added;
}

/* 轮询用 setTimeout 自调度而不是 setInterval：失败后要能拉长间隔，成功要能立刻复位 */
let pollTimer = 0;
function schedulePoll(delay) {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(async () => {
    if (document.visibilityState === 'visible' && shouldPoll()) await pollOnce();
    schedulePoll(shouldPoll() ? pollDelay : POLL_MIN);
  }, delay);
}
function startPolling() {
  stopPolling();
  schedulePoll(POLL_MIN);
}
document.addEventListener('visibilitychange', () => {
  // 切后台立刻释放麦克风：否则页面在后台还在录，浏览器标签一直亮着录音红点
  if (document.visibilityState === 'hidden') { closeVoice(); return; }
  // 回到前台补一次：否则切回来看到的还是几分钟前的状态
  if (document.visibilityState === 'visible' && shouldPoll()) pollOnce();
});
window.addEventListener('pagehide', closeVoice);
startPolling();

/* ---------- 右键菜单 ---------- */
function openMenu(x, y, idx) {
  menuIdx = idx;
  const menu = $('#menu');
  menu.hidden = false;
  const w = menu.offsetWidth, h = menu.offsetHeight;
  menu.style.left = Math.min(x, innerWidth - w - 10) + 'px';
  menu.style.top = Math.min(y, innerHeight - h - 10) + 'px';
}
function closeMenu() { $('#menu').hidden = true; menuIdx = -1; }

$('#menu').addEventListener('click', async (e) => {
  const act = e.target.closest('button')?.dataset.act;
  if (!act || menuIdx < 0) return;
  const m = S.messages[menuIdx];
  closeMenu();
  if (!m) return;
  if (act === 'copy') {
    await copyText(m.text || '');
  } else if (act === 'quote') {
    S.quote = m.text || '';
    $('#quoteText').textContent = S.quote.slice(0, 80);
    $('#quoteBar').hidden = false;
    $('#input').focus();
  } else if (act === 'report') {
    try {
      await api('/ticket', {method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({session_id: S.sid || '', subject:'举报客服回复', description:(m.text || '').slice(0, 200)})});
      toast('已提交举报，客服会尽快核实');
      renderTickets();
    } catch (err) { toast('提交失败：' + err.message); }
  }
});

document.addEventListener('contextmenu', (e) => {
  const el = e.target.closest('.msg[data-idx]');
  if (!el || +el.dataset.idx < 0) return;
  e.preventDefault();
  openMenu(e.clientX, e.clientY, +el.dataset.idx);
});
document.addEventListener('click', (e) => {
  if (!e.target.closest('#menu')) closeMenu();
  if (e.target.closest('.fb')) return;   // 评价按钮不弹消息菜单
  // 触屏设备：点消息打开菜单
  if (matchMedia('(hover: none)').matches) {
    const el = e.target.closest('.msg[data-idx]');
    if (el && +el.dataset.idx >= 0 && !e.target.closest('#menu')) {
      openMenu(10, innerHeight - 120, +el.dataset.idx);
    }
  }
});

/* 回答评价：POST /feedback（只记录反馈，不会再自动写进知识库） */
document.addEventListener('click', async (e) => {
  const btn = e.target.closest('[data-fb]');
  if (!btn || !S.sid) return;
  const row = btn.closest('.fb');
  const mid = Number(row?.dataset.msg || 0);
  if (!mid) return;
  const rating = btn.dataset.fb === 'up' ? 5 : 2;
  row.querySelectorAll('button').forEach(b => (b.disabled = true));
  try {
    await api('/feedback', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({session_id: S.sid, message_id: mid, rating})});
    const m = S.messages.find(x => x.messageId === mid);
    if (m) m.rating = rating;
    renderChat();
    toast(rating === 5 ? '感谢反馈，我会做得更好' : '已记录，我们会改进');
  } catch (err) {
    row.querySelectorAll('button').forEach(b => (b.disabled = false));
    toast('反馈失败：' + err.message);
  }
});

/* ---------- 工单详情（用户侧） ----------
   匿名会话下的工单要出示两样：X-Session-Id（对上工单所属会话）+ X-Claim（会话钥匙）。
   只带 sid 的话，任何拿到 sid 的人都能看回放、撤别人的单 —— sid 不是凭据。 */
function closeTicket() { $('#tkModal').hidden = true; }

function flowHTML(f) {
  const who = {agent: '客服', user: '我', system: '系统'}[f.operator_type] || '';
  const move = f.from && f.to && f.from !== f.to ? `${esc(f.from)} → ${esc(f.to)}` : esc(f.to || '');
  return `<div class="tl-item"><span class="tl-dot"></span><div class="tl-main">
    <div class="tl-top"><b>${esc(f.action_label || f.action)}</b><span class="tl-time">${esc(f.time || '')}</span></div>
    <div class="tl-sub">${move}${who ? ' · ' + who : ''}${f.content ? '：' + esc(f.content) : ''}</div>
  </div></div>`;
}

function renderTicketDetail(d, rep) {
  const [label, color] = STATUS[d.status] || [d.status_label || d.status, 'gray'];
  // 标题固定为「工单详情」，单号作为副标题：原来把一串 TK2026… 当标题，用户看不出这是什么
  $('#tkTitle').textContent = '工单详情';
  const msgs = (rep || []).map(m => `<div class="rp">
      <div class="rp-who">${m.role === 'user' ? '用户' : m.role === 'agent' ? '客服' : '奶蛙'} · ${esc(m.created_at || '')}</div>
      <div class="rp-text">${esc(m.content)}</div></div>`).join('')
    || '<div class="empty">暂无对话记录</div>';
  const upd = d.updated_at && d.updated_at !== d.created_at ? ` · 更新 ${esc(d.updated_at)}` : '';

  $('#tkBody').innerHTML = `
    <div class="tk-head"><span class="pill ${color}">${label}</span>
      <span class="tk-meta">${esc(d.ticket_no || '')} · ${esc(d.created_at || '')}${upd}</span></div>
    <div class="tk-subject">${esc(d.subject || d.reason || '工单')}</div>
    ${d.solution ? `<div class="tk-block"><div class="tk-label">客服处理结果</div>
      <div class="tk-para">${esc(d.solution)}</div></div>` : ''}
    <div class="tk-block"><div class="tk-label">流转记录</div>
      <div class="tl">${(d.flows || []).map(flowHTML).join('') || '<div class="empty">暂无记录</div>'}</div></div>
    <div class="tk-block"><div class="tk-label">对话回放</div><div class="rp-box">${msgs}</div></div>`;

  const foot = $('#tkFoot');
  if (d.status === 'confirming') {
    foot.hidden = false;
    foot.dataset.id = d.id;
    foot.innerHTML = `<button class="btn primary" data-tk-act="confirm">问题已解决</button>
      <button class="btn" data-tk-act="reject">还没解决</button>`;
  } else if (d.status === 'pending' || d.status === 'handling') {
    // 等太久 / 自己已经解决 / 点错转人工：都要能撤回，不然客户只能干等
    foot.hidden = false;
    foot.dataset.id = d.id;
    foot.innerHTML = `<button class="btn" data-tk-act="cancel">取消这个工单</button>`;
  } else {
    foot.hidden = true;
    foot.dataset.id = '';
    foot.innerHTML = '';      // 别把上一张工单的两个按钮留在隐藏区里
  }
}

async function openTicket(id) {
  if (!id) return;
  $('#tkModal').hidden = false;
  closeDrawers();
  $('#tkTitle').textContent = '工单详情';
  $('#tkBody').innerHTML = '<div class="empty">加载中…</div>';
  $('#tkFoot').hidden = true;
  const h = S.sid ? {'X-Session-Id': S.sid, ...claimHeaders(S.sid)} : {};
  try {
    const [d, rep] = await Promise.all([
      api(`/ticket/${id}`, {headers: h}),
      // 回放接口现在返回 {messages, has_more}（只给最近 50 条），拿不到就当空处理
      api(`/ticket/${id}/replay`, {headers: h}).catch(() => ({messages: []})),
    ]);
    renderTicketDetail(d, rep.messages || []);
  } catch (e) {
    $('#tkBody').innerHTML = `<div class="empty">${
      e.status === 403 ? '无权查看该工单' : '加载失败：' + esc(e.message)}</div>`;
  }
}

$('#tkClose').onclick = closeTicket;
$('#tkModal').addEventListener('click', (e) => { if (e.target.id === 'tkModal') closeTicket(); });
$('#tkListClose').onclick = closeTicketList;
$('#tkListModal').addEventListener('click', (e) => { if (e.target.id === 'tkListModal') closeTicketList(); });
$('#sesListClose').onclick = closeSessionList;
$('#sesListModal').addEventListener('click', (e) => { if (e.target.id === 'sesListModal') closeSessionList(); });
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    closeTicket(); closeTicketList(); closeSessionList();
    closeGoods(); closeRate(); setFnPanel(false);
  }
});

$('#tkFoot').addEventListener('click', async (e) => {
  const btn = e.target.closest('[data-tk-act]');
  if (!btn) return;
  const act = btn.dataset.tkAct;
  const id = $('#tkFoot').dataset.id;
  if (!id) return;
  $('#tkFoot').querySelectorAll('button').forEach(b => (b.disabled = true));
  try {
    const content = act === 'confirm' ? '问题已解决'
      : act === 'cancel' ? '用户取消工单'
      : '问题还没解决，请继续跟进';
    await api(`/ticket/${id}/${act}`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json',
                ...(S.sid ? {'X-Session-Id': S.sid, ...claimHeaders(S.sid)} : {})},
      body: JSON.stringify({content}),
    });
    toast(act === 'confirm' ? '已确认解决，感谢反馈'
      : act === 'cancel' ? '工单已取消，随时可以重新转人工'
      : '已反馈，客服会继续跟进');
    await openTicket(+id);
    renderTickets();
    await pollOnce();
  } catch (err) {
    toast('操作失败：' + err.message);
    $('#tkFoot').querySelectorAll('button').forEach(b => (b.disabled = false));
  }
});

/* ---------- 右栏 ---------- */
/* 金额按店铺币种展示：$199 / S$199.50。整数不补两位小数，避免「$199.00」的后台味。 */
const cur = () => S.symbol || '$';
const money = (n) => {
  const v = Number(n) || 0;
  // 千分位与后端 app/core/money.py 对齐：$1,299 / $199.50 / $199
  const body = Number.isInteger(v)
    ? v.toLocaleString('en-US')
    : v.toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  return `${cur()}${body}`;
};

/* 一屏只有 340px 宽，一卡两个同权重按钮会把卡片撑高、还制造视觉噪音。
   现在只留最高频的「查物流」，订单号本身可点 = 把单号发给客服。 */
function orderCard(o) {
  const img = orderImg(o.product_name);
  const thumb = img ? `<img src="${img}" alt="">` : `<div class="ph">${esc(prodInitial(o.product_name))}</div>`;
  return `<div class="card">
    <div class="order-top">
      <span class="no" data-ask="查订单 ${esc(o.order_id)}" title="点击把订单号发给客服">${esc(o.order_id)}</span>
      <span class="stat">${esc(o.status_text||'')}</span></div>
    <div class="prod">${thumb}<div class="pinfo">
      <div class="nm">${esc(o.product_name)} ×${o.quantity || 1}</div>
      <div class="pr">${money(o.pay_amount || 0)}</div></div></div>
    <div class="order-bot"><span>${esc(o.created_at || '')}</span>
      <button class="mini" data-ask="${esc(o.order_id)} 快递到哪了">查物流 →</button></div>
  </div>`;
}

function prodCard(p, sub, buttons, rowCls = '') {
  // 没有主图（档案里没素材 / 文件缺失）就用首字占位，别显示浏览器默认的碎图图标
  const thumb = p.img ? `<img src="${esc(p.img)}" alt="${esc(p.name)}">`
                      : `<div class="ph">${esc(prodInitial(p.name))}</div>`;
  return `<div class="card"><div class="prod">${thumb}
    <div class="pinfo"><div class="nm">${esc(p.name)}</div>
    <div class="sub">${esc(sub)}</div><div class="pr">${money(p.price)}</div></div></div>
    ${buttons ? `<div class="row-btns ${rowCls}">${buttons}</div>` : ''}</div>`;
}

function renderPanel() {
  const box = $('#panel');
  const fav = new Set(S.shop.favorites || []);
  if (S.tab === 'orders') {
    if (!S.user) { box.innerHTML = `<div class="empty">登录后可查看订单${S.demo ? '<br>演示账号 alice / 123456' : ''}</div>`; return; }
    if (!S.orders.length) { box.innerHTML = `<div class="empty">暂无订单</div>`; return; }
    box.innerHTML = S.orders.slice(0, 8).map(orderCard).join('');
  } else if (S.tab === 'browse') {
    const online = CATALOG.filter(p => p.status === 'online');
    const ids = (S.shop.browse && S.shop.browse.length) ? S.shop.browse : online.map(p => p.id);
    const items = ids.map(id => BY_ID[id]).filter(Boolean).slice(0, 6);
    if (!items.length) {
      box.innerHTML = CATALOG.length
        ? `<div class="empty">最近浏览里没有可显示的商品</div>`
        : `<div class="empty">暂无在售商品<br>可在工作台「配置中心 → 商品」添加</div>`;
      return;
    }
    box.innerHTML = items.map(p => prodCard(p, p.point || '最近浏览',
      `<button data-ask="${esc(p.ask)}" data-browse="${p.id}">问问</button>
       <button data-cart="${p.id}">加购</button>
       <button data-fav="${p.id}">${fav.has(p.id) ? '已收藏' : '收藏'}</button>`)).join('');
  } else if (S.tab === 'fav') {
    const items = [...fav].map(id => BY_ID[id]).filter(Boolean);
    if (!items.length) { box.innerHTML = `<div class="empty">还没有收藏的商品<br>去「浏览」里点收藏即可</div>`; return; }
    box.innerHTML = items.map(p => prodCard(p, '已收藏',
      `<button data-ask="${esc(p.ask)}" data-browse="${p.id}">问问客服</button>
       <button data-fav="${p.id}">取消收藏</button>`)).join('');
  } else {
    const items = Object.entries(S.shop.cart || {}).map(([id, q]) => [BY_ID[id], q]).filter(([p, q]) => p && q > 0);
    if (!items.length) { box.innerHTML = `<div class="empty">购物车是空的<br>去「浏览」挑几件吧</div>`; return; }
    const total = items.reduce((s, [p, q]) => s + p.price * q, 0);
    // 数量由独立的计数控件展示（原来「购物车 ×1」粘在商品名后面，读起来像标题的一部分）
    box.innerHTML = items.map(([p, q]) => prodCard(p, `单价 ${money(p.price)}`,
      `<button class="qty-btn" data-cart="${p.id}" data-delta="-1" title="减少一件" aria-label="减少一件">－</button>
       <span class="qty-num" aria-label="当前数量">${q}</span>
       <button class="qty-btn" data-cart="${p.id}" data-delta="1" title="增加一件" aria-label="增加一件">＋</button>
       <button class="ask-btn" data-ask="${esc(p.name)} 现在有什么优惠">询问优惠</button>`,
      'qty-row')).join('') +
      `<div class="total">共 ${items.reduce((s, [, q]) => s + q, 0)} 件　合计 <b>${money(total)}</b></div>
       <div class="row-btns"><button class="main" data-ask="购物车里的商品一起买，能便宜多少">让客服帮我算最终价</button></div>`;
  }
}

async function shopPost(path, body) {
  try {
    S.shop = await api(path, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
    renderPanel();
  } catch (e) { toast('操作失败：' + e.message); }
}

document.addEventListener('click', (e) => {
  const cp = e.target.closest('[data-copy]');
  if (cp) { copyText(cp.dataset.copy); return; }
  // 删除按钮在 .tk[data-ses] 内部：必须先于「打开会话」判断，
  // 否则点 × 会先被 data-ses 接走，直接切过去而不是询问删除
  const delSes = e.target.closest('[data-del-ses]');
  if (delSes) { e.stopPropagation(); deleteSession(delSes.dataset.delSes); return; }
  const ses = e.target.closest('[data-ses]');
  if (ses) { switchSession(ses.dataset.ses); return; }
  const tk = e.target.closest('[data-tk]');
  if (tk) {
    // 从「全部工单」列表点进详情：先收起列表，否则两层弹层叠在一起
    if (!$('#tkListModal').hidden) closeTicketList();
    openTicket(+tk.dataset.tk); return;
  }
  const ask = e.target.closest('[data-ask]');
  if (ask) {
    // 点商品相关问题就算一次浏览：右栏「最近浏览」靠它排序，否则永远是兜底的全量列表
    const pid = ask.dataset.browse;
    if (pid && S.user) {
      api('/shop/browse', {method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({product_id: pid})})
        .then((st) => { S.shop = st; renderPanel(); })
        .catch(() => {});
    }
    send(ask.dataset.ask);
    return;
  }
  const cart = e.target.closest('[data-cart]');
  if (cart && S.user) {
    shopPost('/shop/cart', {product_id: cart.dataset.cart, delta: +(cart.dataset.delta || 1)});
    return;
  }
  const fav = e.target.closest('[data-fav]');
  if (fav && S.user) {
    const on = !(S.shop.favorites || []).includes(fav.dataset.fav);
    shopPost('/shop/favorite', {product_id: fav.dataset.fav, on});
  }
});

$('#seg').addEventListener('click', (e) => {
  const b = e.target.closest('button[data-tab]');
  if (!b) return;
  S.tab = b.dataset.tab;
  $$('#seg button').forEach(x => x.classList.toggle('on', x === b));
  renderPanel();
});

/* ---------- 登录 / 新会话 ---------- */

/** 把当前匿名会话认领给刚登录的账号；成功返回 true。
 *  必须显式认领：后端不再「登录用户带 sid 就自动接手」，否则任何人拿一个泄露的 sid
 *  都能顺走别人的对话。认领成功后后端会换发新钥匙，这里要覆盖存下来。 */
async function claimSession(sid) {
  const token = getClaim(sid);
  if (!sid || !token) return false;
  try {
    const r = await api(`/session/${sid}/claim`, {method:'POST', headers: {'X-Claim': token}});
    if (r && r.claim_token) setClaim(sid, r.claim_token);
    return true;
  } catch (e) { return false; }
}

async function doLogin() {
  const username = $('#lgUser').value.trim(), password = $('#lgPass').value;
  try {
    const r = await api('/auth/login', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({username, password})});
    S.user = pickUser(r); saveAuth();
    authExpiredAt = 0;
    S.sessions = []; S.sesTotal = 0; S.sesBlocked = false;
    await bootstrapData();
    /* 登录前手里那个会话要分两种情况：
       - 匿名会话（登录前聊的）：先认领，成功后才能按原 sid 接回来 —— 否则它仍属于「游客」，
         历史列表里看不到；认领不上（钥匙对不上）就开新的，别让页面停在打不开的旧内容上。
       - 本身是登录会话（令牌过期后重新登录）：没有匿名钥匙，认领是空操作，
         但 loadSession 按 user_id 鉴权照样能接回来。
       过期期间一直保留 sid，就是因为这条路径。 */
    if (S.sid) {
      const sid = S.sid;
      await claimSession(sid);
      if (await loadSession(sid) === 'gone') newChat();
    }
    renderSide(); closeDrawers();
    toast(`欢迎回来，${r.nickname || r.username}`);
  } catch (e) { toast('登录失败：' + e.message); }
}

function newChat() {
  closeVoice();                    // 录音中切新会话：先把麦克风放开，别让轨道一直亮着
  abortChat();                     // 旧会话可能还在流式输出，别让它把 sid 写回来
  S.messages = []; S.sid = null; S.ticket = null; S.agentSeen.clear(); S.agentNew = false; S.lastId = 0;
  S.chatWindow = CHAT_PAGE; S.hasMore = false;
  history.replaceState(null, '', location.pathname);
  try { localStorage.removeItem(SID_KEY); } catch (e) {}
  renderChat(); renderSide(); closeDrawers();
}

function clearQuote() { S.quote = null; $('#quoteBar').hidden = true; }

async function loadMeta() {
  try {
    const m = await api('/meta');
    S.symbol = m.symbol || '$';
    if (m.shop) S.shopName = m.shop;
    // 输入框上限跟后端同一个数（MAX_MESSAGE_CHARS）：用户打超限前就该知道，不是发送失败才报错
    if (Number.isInteger(m.max_chars) && m.max_chars > 0) {
      S.maxChars = m.max_chars;
      $('#input').setAttribute('maxlength', String(m.max_chars));
    }
    if (typeof m.demo === 'boolean') S.demo = m.demo;
    // 语音输入：后端说了算。true 才渲染麦克风，绝不自己猜"浏览器应该支持吧"
    S.voice = m.voice === true;
    if (Number.isInteger(m.voice_seconds) && m.voice_seconds >= 5) S.voiceSeconds = m.voice_seconds;
    // 星数与评分必须成对可信：后端契约里 stars 是 0–5 的整数（app/api/meta.py 会校验）。
    // 万一是别的类型就整行不显示——不能出现「4.9 分 + 零颗实心星」这种自相矛盾的顶栏。
    const starsOk = typeof m.stars === 'number' && Number.isInteger(m.stars) && m.stars >= 0 && m.stars <= 5;
    S.rating = starsOk && m.rating !== null && m.rating !== undefined ? Number(m.rating) : null;
    S.stars = starsOk ? m.stars : 0;
    if (!starsOk) console.warn('[meta] stars 不是 0–5 的整数，已隐藏评分行：', m.stars);
    if (typeof m.badge === 'string') S.badge = m.badge;
  } catch (e) { /* 取不到就只留 HTML 里的占位店名：宁可少一行，也别挂一个写死的评分 */ }
  finally { applyBrand(); applyVoiceBtn(); }   // 成功失败都同步一次，标签页标题不会停在没店名的静态值
}

/** 商品目录：配置中心的商品档案是唯一数据源，右栏三个页签都吃这一份。
    公开接口（不需要登录），失败就留空——宁可少一排商品，也不要回落到写死的旧清单。 */
async function loadCatalog() {
  try {
    setCatalog(await api('/shop/products'));
  } catch (e) {
    console.warn('[catalog] 商品目录加载失败：', e.message);
  }
  renderPanel();
}

/** 商品图加载失败（文件被删 / 档案里填错）时换成首字占位。
    error 事件不冒泡，只能用捕获阶段监听；CSP 禁内联 handler，所以放这儿统一处理。 */
document.addEventListener('error', (e) => {
  const img = e.target;
  if (!(img instanceof HTMLImageElement) || !img.closest('.prod')) return;
  const ph = document.createElement('div');
  ph.className = 'ph';
  ph.textContent = prodInitial(img.alt);
  img.replaceWith(ph);
}, true);

/** 顶栏店名、副行（评分 / 自营标签）与标签页标题都走同一份 /meta。
    之前这些全写死在 HTML 里：换 SHOP_NAME 页面上还是旧店名，
    而「官方旗舰店」是平台店口径，跨境独立站不该出现。
    店名只有 HTML 那一份占位，标签页标题里不再放字面量，一律由这里拼。 */
function applyBrand() {
  const name = shop();
  const el = $('#brandName');
  if (el) { el.textContent = name; el.title = name; }
  renderBrandMeta();
  document.title = name ? `${name} · 在线客服` : '在线客服';
}

/** 副行：评分（实心星数量由后端给）+ 自营标签，任一项为空就不渲染。
    结构必须和配置中心的预览一致：空 span.dot 靠 flex gap 撑出分隔间距。 */
function renderBrandMeta() {
  const box = $('#brandMeta');
  if (!box) return;
  const parts = [];
  if (S.rating !== null) {
    const filled = S.stars;
    parts.push(`<span class="stars">${'★'.repeat(filled)}${'☆'.repeat(5 - filled)}</span>`,
               S.rating.toFixed(1));
  }
  // 分隔点只在评分存在时才插，否则行首会多出 6px 空白（空 span 也是个 flex item）
  if (S.badge) parts.push(...(S.rating !== null ? ['<span class="dot"></span>'] : []), esc(S.badge));
  box.innerHTML = parts.join(' ');
  box.hidden = !parts.length;   // 两项都没有时整行不占位，别留一条空边距
}

async function bootstrapData() {
  if (!S.user) { renderPanel(); return; }
  try {
    const [orders, shop] = await Promise.all([api('/orders'), api('/shop/state')]);
    S.orders = orders || [];
    S.shop = shop || {favorites: [], cart: {}, browse: []};
  } catch (e) {}
  renderPanel(); renderSide();
}

/* ---------- 抽屉 / 工具栏 ---------- */
const DRAWERS = {side: '#side', orders: '#orders'};

/** 打开/收起抽屉（传 null 全收）。底部切换条的文案、高亮、aria 都在这里一并同步，
    否则会出现「抽屉已经关了但按钮还写着收起」的错位 */
function setDrawer(name) {
  for (const key of Object.keys(DRAWERS)) {
    const on = key === name;
    $(DRAWERS[key]).classList.toggle('open', on);
    const btn = $(`#drawerSwitch [data-drawer="${key}"]`);
    if (!btn) continue;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-expanded', String(on));
    btn.querySelector('.dsw-lbl').textContent = on ? '收起' : btn.dataset.label;
  }
  $('#mask').hidden = !name;
}
function closeDrawers() { setDrawer(null); }
$('#btnSide').onclick = () => setDrawer('side');
$('#btnRight').onclick = () => setDrawer('orders');
$('#mask').onclick = closeDrawers;
document.addEventListener('click', (e) => { if (e.target.closest('[data-close]')) closeDrawers(); });
// 常驻条：点开着的那个 = 收起；点另一个 = 切过去
$('#drawerSwitch').addEventListener('click', (e) => {
  const b = e.target.closest('[data-drawer]');
  if (!b) return;
  const key = b.dataset.drawer;
  setDrawer($(DRAWERS[key]).classList.contains('open') ? null : key);
});
$('#btnBack').onclick = newChat;
$('#quoteClear').onclick = clearQuote;

/* ---------- 语音输入：点开面板 → 按住说话 → 松手转文字 ----------
   点输入框左侧麦克风**先进入待命面板**（不立刻录音），用户在面板里按住大麦克风说话。
   录音 → POST /asr → 文字回填输入框（**不自动发送**：识别错字要留给用户改）。
   后端没有真实 ASR 时 /meta 的 voice=false，小麦克风根本不渲染——按钮能出现就等于
   "这条链路是真的"，不再重复 2026-11 那次"转出来全是同一句话"的假功能。
   ---------------------------------------------------------------------- */
let voice = null;      // 本次录音：{state:'starting'|'recording'|'thinking', ...}
let voiceOpen = false; // 面板是否打开（待命状态也算，用来接 Esc / 点遮罩退出）
/* 转写是异步的（1–3 秒）：这期间用户切换会话 / 取消 / 重新录音，回来的文字不能
   再往输入框里塞。每次开始与取消都 +1，await 回来对不上就丢弃。 */
let voiceSeq = 0;
const VOICE_MIMES = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus'];

function voiceSupported() {
  return !!(S.voice && window.isSecureContext
    && navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
}

function applyVoiceBtn() {
  const btn = $('#btnVoice');
  if (!btn) return;
  const ok = voiceSupported();
  btn.hidden = !ok;
  const wrap = $('.inputwrap');
  if (wrap) wrap.classList.toggle('has-mic', ok);
  // 局域网 http 访问时浏览器根本不给麦克风（非安全上下文）：按钮收起来，但留个线索给排障
  if (S.voice && !ok) console.warn('[voice] 当前环境不支持录音：需要 https 或 localhost');
}

/** 点小麦克风：在输入框下方就地摊开面板待命，别一上来就开录，也别遮住整屏。 */
function openVoicePanel() {
  if (voiceOpen) return;
  if (!voiceSupported()) { toast('当前浏览器不支持语音输入，请用文字'); return; }
  voiceOpen = true;
  setFnPanel(false);             // 「+」面板同时开着会挤成两层
  const panel = $('#voicePanel');
  if (panel) panel.hidden = false;
  setVoiceStage('idle');
  $('#input').blur();            // 手机上先收键盘，否则面板被顶出屏幕
  // 面板占掉一截高度，聊天区变矮：贴回底部，别让最后一句被挤出去
  requestAnimationFrame(() => {
    const chat = $('#chat');
    if (chat) chat.scrollTop = chat.scrollHeight;
  });
}

function voiceErrText(err) {
  const name = err && err.name;
  if (name === 'NotAllowedError' || name === 'SecurityError')
    return '麦克风权限被拒绝，请在浏览器地址栏的锁形图标里允许后重试';
  if (name === 'NotFoundError' || name === 'DevicesNotFoundError') return '没有检测到麦克风，请改用文字输入';
  if (name === 'NotReadableError' || name === 'TrackStartError') return '麦克风被其他程序占用了，关掉再试';
  return '打不开麦克风，请检查系统权限';
}

function setVoiceStage(stage) {
  const mic = $('#voiceMic');
  if (mic) {
    mic.classList.toggle('rec', stage === 'recording');
    mic.classList.toggle('wait', stage === 'starting' || stage === 'thinking');
    // starting 时**不能** disable：松手要靠 pointerup 落回同一个按钮，disabled 会把事件吞掉
    mic.disabled = stage === 'thinking';
    mic.setAttribute('aria-label', stage === 'recording' ? '松手结束' : '按住说话');
  }
  const tip = $('#voiceTip'), time = $('#voiceTime');
  if (tip) {
    tip.textContent = {
      idle: '按住说话转文字',
      starting: '正在打开麦克风…',
      recording: '正在听，松手结束',
      thinking: '正在转成文字…',
    }[stage] || '按住说话转文字';
  }
  if (time && stage !== 'recording') time.textContent = '';
  // 转写中不允许再点「完成」，避免被当成重录；「清除」任何时候都能取消
  const done = $('#voiceDone');
  if (done) done.disabled = stage === 'thinking';
  const clear = $('#voiceClear');
  if (clear) clear.disabled = false;
}

function hideVoicePanel() {
  voiceOpen = false;
  const panel = $('#voicePanel');
  if (panel) panel.hidden = true;
  const mic = $('#voiceMic');
  if (mic) { mic.classList.remove('rec', 'wait'); mic.disabled = false; mic.setAttribute('aria-label', '按住说话'); }
  const tip = $('#voiceTip'); if (tip) tip.textContent = '按住说话转文字';
  const time = $('#voiceTime'); if (time) time.textContent = '';
  const done = $('#voiceDone'); if (done) done.disabled = false;
  const clear = $('#voiceClear'); if (clear) clear.disabled = false;
}

/** 计时 + 到点自动结束。上限与后端 ASR_MAX_SECONDS 同源（/meta 的 voice_seconds）。 */
function tickVoice() {
  if (!voice || voice.state !== 'recording') return;
  const limit = S.voiceSeconds || 60;
  const secs = (performance.now() - voice.t0) / 1000;
  const fmt = (s) => `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
  const time = $('#voiceTime');
  if (secs >= limit) {
    if (time) time.textContent = `已达 ${fmt(limit)} 上限，正在转文字…`;
    stopVoice();                 // state 立刻变 thinking，下一 tick 不会再进来
    return;
  }
  if (time) time.textContent = `${fmt(secs)} / ${fmt(limit)}`;
}

async function startVoice() {
  if (voice) return;             // 已经在录 / 正在转写
  if (!voiceOpen) openVoicePanel();   // 兜底：直接调用也能把面板摊开
  if (!voiceOpen) return;        // 环境不支持，openVoicePanel 已经提示过
  voiceSeq += 1;                 // 让上一次还在路上的转写作废（结果不许再往输入框写）

  const v = {state: 'starting', stream: null, rec: null, chunks: [], mime: 'audio/webm',
             t0: 0, timer: 0, released: false, ctrl: null};
  voice = v;
  setVoiceStage('starting');

  try {
    const stream = await navigator.mediaDevices.getUserMedia({audio: {
      channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true}});
    if (voice !== v) { stream.getTracks().forEach((t) => t.stop()); return; }   // 等待期间被取消了

    // 首次使用会弹系统权限框：用户往往在弹框期间就松手了。这时别拿一段几十毫秒的
    // 音频去转写（只会得到「说话时间太短」），回到待命并明确告诉他下一步。
    if (v.released) {
      stream.getTracks().forEach((t) => t.stop());
      voice = null;
      setVoiceStage('idle');
      toast('麦克风已就绪，按住中间按钮说话');
      return;
    }

    const mime = VOICE_MIMES.find((m) => MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(m)) || '';
    // 32kbps 单声道：60s 约 240KB，远低于后端 512KB 上限，识别效果也够用
    const rec = mime ? new MediaRecorder(stream, {mimeType: mime, audioBitsPerSecond: 32000})
                     : new MediaRecorder(stream);
    v.stream = stream; v.rec = rec;
    v.mime = (rec.mimeType || mime || 'audio/webm').split(';')[0];
    rec.ondataavailable = (ev) => { if (ev.data && ev.data.size && voice === v) v.chunks.push(ev.data); };
    // 闭包带上 v：取消后立刻重录时，旧 recorder 的 onstop 不能去结束新的一次
    rec.onstop = () => finishVoice(v);
    rec.start(200);
    v.state = 'recording';
    v.t0 = performance.now();
    setVoiceStage('recording');
    tickVoice();
    v.timer = setInterval(tickVoice, 200);
  } catch (err) {
    // 用户已经点「清除」取消过了：权限失败不该再弹一次错误提示
    if (voice !== v) return;
    closeVoice();
    toast(voiceErrText(err));
  }
}

function stopVoice() {
  if (!voice) return;
  // 还在等权限/设备：先记下"已松手"，拿到麦克风后由 startVoice 决定回待命，
  // 不拿几十毫秒的音频去转写（首次授权时几乎必然发生）
  if (voice.state === 'starting') { voice.released = true; return; }
  if (voice.state !== 'recording') return;
  voice.state = 'thinking';
  setVoiceStage('thinking');
  try { voice.rec.stop(); } catch (e) { finishVoice(voice); }
}

/** 取消这一次：停轨道、丢掉已录的分片、关面板。转写中的请求也会被中止。 */
function closeVoice() {
  voiceSeq += 1;                 // 转写中的结果一并作废
  const v = voice;
  voice = null;
  if (v) {
    clearInterval(v.timer);
    if (v.stream) { try { v.stream.getTracks().forEach((t) => t.stop()); } catch (e) {} }
    if (v.rec && v.rec.state !== 'inactive') { try { v.rec.stop(); } catch (e) {} }
    if (v.ctrl) { try { v.ctrl.abort(); } catch (e) {} }   // 别让已经发出去的请求白等 35 秒
    v.chunks = [];
  }
  hideVoicePanel();
}

/** 把转写结果接在已有草稿后面。返回是否被字数上限截断。 */
function fillVoiceText(text) {
  const input = $('#input');
  const cur = input.value;
  // 中文标点后直接接（不再补空格）；英文标点/空白后补一个空格；其余补「，」。
  // 旧写法对所有标点都补空格，会出现「你好， 帮我查一下」这种多余空格。
  const sep = !cur ? ''
    : (/[，。！？、；：]$/.test(cur) ? ''
      : (/[\s,.;!?]$/.test(cur) ? ' ' : '，'));
  let next = cur + sep + text;
  let cut = false;
  if (next.length > S.maxChars) { next = next.slice(0, S.maxChars); cut = true; }
  input.value = next;
  input.style.height = 'auto';
  input.style.height = Math.min(input.scrollHeight, 120) + 'px';
  input.focus();
  return cut;
}

async function finishVoice(v) {
  if (voice !== v) return;       // 已被「清除」或页面切换取消
  voice = null;
  clearInterval(v.timer);
  const secs = v.t0 ? (performance.now() - v.t0) / 1000 : 0;
  if (v.stream) { try { v.stream.getTracks().forEach((t) => t.stop()); } catch (e) {} }

  const blob = new Blob(v.chunks, {type: v.mime || 'audio/webm'});
  v.chunks = [];
  // 太短多半是误触（点一下就松）：面板留着让人直接重来，别关掉再让他点一次
  if (secs < 0.6 || blob.size < 1200) {
    setVoiceStage('idle');
    toast('说话时间太短，按住多说一会儿再松手');
    return;
  }

  const seq = voiceSeq;          // 上传期间的取消 / 重录会让它变掉
  // 后端是 30s 超时 + 1 次重试，最坏能拖到 60s 以上；这里给 35s 兜底，
  // 否则面板会一直停在「正在转成文字…」，用户不知道还要等多久。
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 35000);
  v.ctrl = ctrl;
  try {
    const ext = {'audio/mp4': 'm4a', 'audio/ogg': 'ogg', 'audio/webm': 'webm'}[v.mime] || 'webm';
    const fd = new FormData();
    fd.append('file', blob, `voice.${ext}`);
    // 走 FormData 不能用 common.js 的 api()（它会替我们设 JSON 头）
    const r = await fetch('/asr', {method: 'POST', body: fd, credentials: 'same-origin',
                                   signal: ctrl.signal});
    let body = null;
    try { body = await r.json(); } catch (e) {}
    if (seq !== voiceSeq) return;   // 回来晚了：用户已经取消或开始新的一次
    if (!r.ok) {
      const err = new Error(errText(body, `HTTP ${r.status}`));
      err.status = r.status;
      err.code = body && body.code;
      throw err;
    }
    hideVoicePanel();
    const cut = fillVoiceText((body && body.text || '').trim());
    toast(cut ? `已填入，超出 ${S.maxChars} 字的部分被截掉了` : '已转成文字，确认后发送');
  } catch (e) {
    if (seq !== voiceSeq) return;   // 已取消：网络错误也不必再打扰用户
    hideVoicePanel();
    if (e.name === 'AbortError') {
      toast('语音识别超时了，重试一次或改用文字输入');
      return;
    }
    // 后端把语音关了（改了配置 / 页面缓存了旧 meta）：按钮一起收掉，别留个永远失败的入口
    if (e.code === 'ASR_DISABLED') { S.voice = false; applyVoiceBtn(); }
    toast(`语音识别失败：${e.message}`);
  } finally {
    clearTimeout(timer);
    v.ctrl = null;
  }
}

/* ---------- 输入区功能面板：相册 / 订单 / 商品 / 服务评价 ----------
   每个入口都必须落到真实接口，不做「敬请期待」占位：
   - 相册 → /upload/image，图片挂在输入区，随下一条消息发出去；
   - 订单 → 右栏订单 tab（窄屏直接把抽屉推出来）；
   - 商品 → 弹层选一件，点一下就是「问问这个商品」；
   - 服务评价 → /feedback（1–5 星，绑最近一条回答）。
   ---------------------------------------------------------------------- */

function setFnPanel(open) {
  const panel = $('#fnPanel');
  if (!panel || panel.hidden === !open) return;
  if (open) closeVoice();        // 两个面板一上一下同时开着会把输入区挤成两层
  panel.hidden = !open;
  $('#btnFn').setAttribute('aria-expanded', String(open));
  // 移动端点开面板时先把键盘收掉，否则面板被键盘顶上去只剩一条缝
  if (open && matchMedia('(hover: none)').matches) $('#input').blur();
}

/* --- 图片（相册） --- */
function setAttachBusy(on) {
  const bar = $('#attachBar');
  const thumb = $('.attach-thumb', bar);
  const tip = $('.attach-tip', bar);
  bar.hidden = false;
  thumb.hidden = on;
  tip.classList.toggle('attach-busy', on);
  tip.textContent = on ? '正在上传图片…' : '图片会随下一条消息一起发给客服';
}

function clearAttach() {
  const bar = $('#attachBar');
  bar.hidden = true;
  $('.attach-thumb', bar).hidden = false;
  $('.attach-tip', bar).classList.remove('attach-busy');
  $('#attachImg').removeAttribute('src');
}

function setPendingImage(url) {
  if (!url) return;
  pendingImage = {url};
  $('#attachImg').src = url;
  setAttachBusy(false);
}

/** 选文件：用页面上预置的 input。动态创建 input 再 click()，iOS Safari 有概率不弹框。 */
function pickImage() {
  const inp = $('#fileAlbum');
  inp.value = '';           // 同一张图连选两次也要触发 change
  inp.click();
}

function loadImageFile(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const im = new Image();
    im.onload = () => { URL.revokeObjectURL(url); resolve(im); };
    im.onerror = () => { URL.revokeObjectURL(url); reject(new Error('图片读取失败')); };
    im.src = url;
  });
}

/** 大图先压到长边 1400 / JPEG 0.86：手机原图 5–12MB，上传慢还把 5MB 上限撞满。
 *  小图原样上传，避免二次压缩把面单上的小字糊掉。 */
async function shrinkImage(file) {
  if (file.size <= 1.2 * 1024 * 1024) return file;
  const im = await loadImageFile(file);
  const scale = Math.min(1, 1400 / Math.max(im.width, im.height));
  const w = Math.max(1, Math.round(im.width * scale));
  const h = Math.max(1, Math.round(im.height * scale));
  const cv = document.createElement('canvas');
  cv.width = w; cv.height = h;
  cv.getContext('2d').drawImage(im, 0, 0, w, h);
  const blob = await new Promise((r) => cv.toBlob(r, 'image/jpeg', 0.86));
  return blob ? new File([blob], 'photo.jpg', {type: 'image/jpeg'}) : file;
}

async function uploadImage(file) {
  if (!file) return;
  if (!/^image\//.test(file.type || '')) { toast('请选择图片文件'); return; }
  if (file.size > 20 * 1024 * 1024) { toast('这张图太大了，换一张试试'); return; }
  attachBusy = true;
  setAttachBusy(true);
  try {
    const small = await shrinkImage(file);
    const fd = new FormData();
    fd.append('file', small, small.name || 'photo.jpg');
    // 上传走 FormData，不能用 common.js 的 api()（它会替我们设 JSON 头）
    const r = await fetch('/upload/image', {method: 'POST', body: fd, credentials: 'same-origin'});
    let body = null;
    try { body = await r.json(); } catch (e) {}
    if (!r.ok) {
      const err = new Error(errText(body, `HTTP ${r.status}`));
      err.status = r.status;
      throw err;
    }
    setPendingImage(body.url);
    toast('图片已添加，说一句话就能一起发出去');
  } catch (e) {
    clearAttach();
    toast('图片上传失败：' + e.message);
  } finally {
    attachBusy = false;
  }
}

/* --- 订单：不是「打开一个空面板」，而是把右栏切到订单 tab --- */
function openOrdersTab() {
  S.tab = 'orders';
  $$('#seg button').forEach((b) => b.classList.toggle('on', b.dataset.tab === 'orders'));
  renderPanel();
  if (matchMedia('(max-width:1000px)').matches) { setDrawer('orders'); return; }
  // 桌面端右栏一直显示着，切 tab 的动作要能被看出来：描一下边
  const box = $('#orders');
  box.classList.remove('flash');
  void box.offsetWidth;          // 强制回流，否则连续点两次第二次不动画
  box.classList.add('flash');
  setTimeout(() => box.classList.remove('flash'), 900);
}

/* --- 商品：弹层里选一件，点一下直接发问 --- */
function closeGoods() { $('#goodsModal').hidden = true; }

function openGoods() {
  const list = CATALOG.filter((p) => p.status !== 'draft');
  const box = $('#goodsBody');
  box.innerHTML = list.length
    ? `<div class="goods-list">${list.map((p) => `
        <button class="goods-item" data-ask="${esc(p.ask)}" data-browse="${esc(p.id)}">
          ${p.img ? `<img src="${esc(p.img)}" alt="">` : `<div class="ph">${esc(prodInitial(p.name))}</div>`}
          <div><div class="nm">${esc(p.name)}</div><div class="pr">${money(p.price)}</div></div>
        </button>`).join('')}</div>`
    : `<div class="empty">暂无在售商品<br>可在工作台「配置中心 → 商品」添加</div>`;
  $('#goodsModal').hidden = false;
}

/* --- 服务评价：绑最近一条回答的 message_id，落 /feedback --- */
const RATE_WORDS = ['请点星星打分', '很不满意', '不满意', '一般', '满意', '非常满意'];
const RATE_TAGS = ['响应快', '态度好', '回答准确', '问题解决了', '等待太久', '答非所问'];
let rateStar = 0;
let rateTags = new Set();
let rateTarget = null;

function renderRate() {
  $$('#rateStars button').forEach((b) => {
    const on = +b.dataset.star <= rateStar;
    b.classList.toggle('on', on);
    b.setAttribute('aria-checked', String(+b.dataset.star === rateStar));
  });
  $('#rateWord').textContent = RATE_WORDS[rateStar] || RATE_WORDS[0];
  $$('#rateTags button').forEach((b) => b.classList.toggle('on', rateTags.has(b.dataset.tag)));
}

function closeRate() { $('#rateModal').hidden = true; }

function openRate() {
  // 评价必须落到一条真实的回答上：没有 message_id 就不知道在评谁
  const last = [...S.messages].reverse().find((m) => m.role === 'ai' && m.messageId);
  if (!S.sid || !last) { toast('先和奶蛙聊一句，再来评价这次服务'); return; }
  rateTarget = last;
  rateStar = 0;
  rateTags = new Set();
  $('#rateText').value = '';
  $('#rateTags').innerHTML = RATE_TAGS.map((t) => `
    <button type="button" data-tag="${esc(t)}">${esc(t)}</button>`).join('');
  renderRate();
  $('#rateModal').hidden = false;
}

async function submitRate() {
  if (!rateStar) { toast('先点星星打个分吧'); return; }
  const btn = $('#rateSubmit');
  btn.disabled = true;
  const parts = [$('#rateText').value.trim(), [...rateTags].join('、')].filter(Boolean);
  try {
    await api('/feedback', {
      method: 'POST',
      // 匿名会话的反馈也要过访问校验（后端 authorize_session），别漏了 X-Claim
      headers: {'Content-Type': 'application/json', ...claimHeaders(S.sid)},
      body: JSON.stringify({session_id: S.sid, message_id: rateTarget.messageId,
                            rating: rateStar, comment: parts.join('；').slice(0, 500)}),
    });
    // 顺手把这条回答的👍/👎状态点亮，聊天里能看到评价过的痕迹
    rateTarget.rating = rateStar >= 4 ? 5 : (rateStar <= 2 ? 2 : null);
    const idx = S.messages.indexOf(rateTarget);
    if (idx >= 0) finalizeBubble(idx);
    closeRate();
    toast('谢谢你的评价，我们会继续改进');
  } catch (e) {
    toast('提交失败：' + e.message);
  } finally {
    btn.disabled = false;
  }
}

$('#btnFn').onclick = () => setFnPanel($('#fnPanel').hidden);
$('#fnClose').onclick = () => setFnPanel(false);
$('#fnPanel').addEventListener('click', (e) => {
  const item = e.target.closest('[data-fn]');
  if (!item) return;
  const fn = item.dataset.fn;
  setFnPanel(false);
  if (fn === 'album') pickImage();
  else if (fn === 'orders') openOrdersTab();
  else if (fn === 'goods') openGoods();
  else if (fn === 'rate') openRate();
});
$('#fileAlbum').addEventListener('change', (e) => uploadImage(e.target.files && e.target.files[0]));
$('#attachClear').onclick = () => { pendingImage = null; clearAttach(); };

$('#goodsClose').onclick = closeGoods;
$('#goodsModal').addEventListener('click', (e) => { if (e.target.id === 'goodsModal') closeGoods(); });
// 点商品 = 发问：先收起弹层，再让全局的 [data-ask] 处理器把这句发出去
$('#goodsBody').addEventListener('click', (e) => {
  if (e.target.closest('[data-ask]')) closeGoods();
});

$('#rateClose').onclick = closeRate;
$('#rateModal').addEventListener('click', (e) => { if (e.target.id === 'rateModal') closeRate(); });
$('#rateStars').addEventListener('click', (e) => {
  const b = e.target.closest('button[data-star]');
  if (!b) return;
  rateStar = +b.dataset.star;
  renderRate();
});
$('#rateTags').addEventListener('click', (e) => {
  const b = e.target.closest('button[data-tag]');
  if (!b) return;
  const t = b.dataset.tag;
  if (rateTags.has(t)) rateTags.delete(t); else rateTags.add(t);
  renderRate();
});
$('#rateSubmit').onclick = submitRate;

// 点输入区以外就收起面板：面板贴着输入框，不点掉会一直占着屏幕下半截
document.addEventListener('click', (e) => {
  if (!e.target.closest('.composer')) setFnPanel(false);
});

const input = $('#input');
// 面板占着输入框下方：一旦回到输入框打字（尤其手机上键盘弹起），先把它收起来，
// 否则键盘 + 面板同时占位，聊天区会被压成一条缝
input.addEventListener('focus', () => { if (voiceOpen) closeVoice(); });
input.addEventListener('input', () => {
  input.style.height = 'auto';
  input.style.height = Math.min(input.scrollHeight, 120) + 'px';
});
input.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(input.value); }
});
$('#btnSend').onclick = () => send(input.value);

/* 输入框里的小麦克风：点一下就进面板待命（不是一上来就录）；真正录音在面板里。
   面板里的大麦克风：按下开始、松手结束。pointer capture 保证手指滑出按钮后
   pointerup 仍落在麦克风上（否则会出现「松手了还在录」）；contextmenu 必须拦，
   移动端长按会弹系统菜单。 */
const micBtn = $('#btnVoice');
if (micBtn) {
  micBtn.addEventListener('click', openVoicePanel);
  micBtn.addEventListener('contextmenu', (e) => e.preventDefault());
}

const bigMic = $('#voiceMic');
if (bigMic) {
  bigMic.addEventListener('pointerdown', (e) => {
    if (e.button && e.button !== 0) return;      // 只认左键 / 触摸
    e.preventDefault();
    try { bigMic.setPointerCapture(e.pointerId); } catch (err) {}
    startVoice();
  });
  bigMic.addEventListener('pointerup', (e) => { e.preventDefault(); stopVoice(); });
  bigMic.addEventListener('pointercancel', () => stopVoice());
  bigMic.addEventListener('contextmenu', (e) => e.preventDefault());
  // 键盘用户：按住空格 / 回车说话，松开结束
  bigMic.addEventListener('keydown', (e) => {
    if ((e.key === ' ' || e.key === 'Enter') && !e.repeat) { e.preventDefault(); startVoice(); }
  });
  bigMic.addEventListener('keyup', (e) => {
    if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); stopVoice(); }
  });
}

const voiceClearBtn = $('#voiceClear');
if (voiceClearBtn) voiceClearBtn.onclick = closeVoice;
const voiceDoneBtn = $('#voiceDone');
if (voiceDoneBtn) voiceDoneBtn.onclick = () => {
  if (voice) stopVoice();        // 录音中：结束并转文字（结果仍回填输入框）
  else closeVoice();             // 待命：直接收起面板
};
// 按 Esc 退出（面板就在输入框下方，没有遮罩可点，退出靠「清除」/「完成」/Esc）
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && voiceOpen) closeVoice();
});

/* 键盘弹起/收起会改变可视区高度（common.js 的 --vvh）：正在看最新消息时贴回底部，
   否则输入区上移后最后一条回答会被挤出视野。只在原本就贴着底部时动，别打断翻历史。 */
if (window.visualViewport) {
  let vvRaf = 0;
  window.visualViewport.addEventListener('resize', () => {
    if (vvRaf) return;
    vvRaf = requestAnimationFrame(() => {
      vvRaf = 0;
      const chat = $('#chat');
      if (!chat) return;
      if (chat.scrollHeight - chat.scrollTop - chat.clientHeight < 120) {
        chat.scrollTop = chat.scrollHeight;
      }
    });
  });
}

/* ---------- 启动 ---------- */
async function boot() {
  $('#brandLogo').src = BRAND;
  // /meta 与商品目录都不需要登录态，和 refreshMe 并行发：店名、币种、右栏商品能早一点到位
  const meta = loadMeta();
  const catalog = loadCatalog();
  await refreshMe();        // 先确认 Cookie 登录态，避免首屏按缓存用户渲染出错误状态
  await Promise.all([meta, catalog]);   // 首屏渲染前必须就绪，否则会先闪一下占位店名 / $ 符号
  renderChat(); renderSide();
  await bootstrapData();
  // URL 优先（分享链接 / 刷新），其次本地存的（用户直接关掉页面再进来）
  const sid = new URLSearchParams(location.search).get('sid')
    || (() => { try { return localStorage.getItem(SID_KEY); } catch (e) { return null; } })();
  if (sid) await loadSession(sid);
  // 窄屏：未登录时自动展开左栏，否则登录入口在抽屉里看不到（断点与 app.css 保持一致）
  if (!S.user && matchMedia('(max-width:1000px)').matches) setDrawer('side');
}
boot();
