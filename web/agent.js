/* 客服工作台（原生 JS，无构建）。公共的 $ / $$ / esc / api / toast 见 common.js */
'use strict';

/* 品牌头像与客户页共用同一张图（web/static/brand/naiwa.jpg），相对路径解析到 /app/static/... */
const BRAND = 'static/brand/naiwa.jpg';

const STATUS = {pending:['待分配','orange'], handling:['处理中','blue'], confirming:['待用户确认','purple'], closed:['已关闭','green'], cancelled:['已取消','gray']};

/* localStorage 里的 JSON 可能被改坏，解析失败回落默认值，避免整页白屏 */
function readJSON(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key) || 'null') ?? fallback; } catch (e) { return fallback; }
}

const T = {
  // 登录态在 httpOnly Cookie 里（X-Client: agent 对应的那个），JS 读不到；
  // qs_agent_user 只缓存昵称等展示字段。
  user: readJSON('qs_agent_user', null),
  filter: 'pending', selected: null,
  detail: null, replay: [], replayMore: false,
  sig: '',            // 选中工单的「状态指纹」：没变就不重拉详情/回放
  // 分组角标：/ticket/counts 一条 GROUP BY 拿全（轮询不再全量拉工单）
  counts: {pending: 0, handling: 0, confirming: 0, closed: 0, cancelled: 0},
  countsKey: '',
  rows: [],           // 当前分组的一页工单（按分组分页拉取，不再一次 200 条全量）
  hasMore: false,
  loading: false,
};

/* 每页条数：与客户页工单列表一致；「加载更多」按 offset 向后翻 */
const TK_PAGE = 50;

const pill = (status) => {
  const [label, color] = STATUS[status] || [status, 'gray'];
  return `<span class="pill ${color}">${label}</span>`;
};
/* 登录响应体带 Bearer 令牌（供脚本客户端），工作台只用 httpOnly Cookie：
   只挑展示字段，token 不留在内存、更不落 localStorage。 */
const pickUser = (r) => ({user_id: r.user_id, username: r.username, nickname: r.nickname, is_agent: r.is_agent});
function saveAgentUser(u) {
  if (u) localStorage.setItem('qs_agent_user', JSON.stringify(pickUser(u)));
  else localStorage.removeItem('qs_agent_user');
}

/* ---------- 登录 ---------- */
$('#loginForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const account = $('#acc').value.trim(), password = $('#pwd').value;
  try {
    const r = await api('/auth/login', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({username: account, password, scope: 'agent'})});
    if (!r.is_agent) { toast('该账号不是客服账号'); return; }
    T.user = pickUser(r);
    saveAgentUser(r);
    localStorage.removeItem('qs_agent_token');   // 清掉旧版本遗留的长期令牌
    startApp();
  } catch (err) { toast('登录失败：' + err.message); }
});

$('#btnLogout').onclick = async () => {
  try { await api('/auth/logout', {method: 'POST'}); } catch (e) {}   // 服务端吊销 + 清 Cookie
  localStorage.removeItem('qs_agent_user');
  location.reload();
};

/* ---------- 工单列表 ---------- */
/* 角标数量来自 /ticket/counts：以前每 8 秒全量拉 200 条工单在内存里数角标，
   单量一大常驻负载就爆，而且 200 是接口上限、超出就看不见。 */
function counts() {
  return T.counts;
}

function renderFilters() {
  const c = counts();
  const total = Object.values(c).reduce((s, n) => s + n, 0);
  const items = [['pending','待分配'],['handling','处理中'],['confirming','待确认'],['closed','已关闭'],['cancelled','已取消'],['all','全部']];
  const html = items.map(([key, label]) => {
    const n = key === 'all' ? total : c[key];
    return `<button data-f="${key}" class="${T.filter === key ? 'on' : ''}">${label}<b>${n}</b></button>`;
  }).join('');
  const box = $('#filters');
  if (box.innerHTML === html) return;   // 轮询高频调用：没变就别重建
  box.innerHTML = html;
}

function renderTickets() {
  renderFilters();
  // T.rows 已是当前分组的行（服务端按 status 过滤 + 分页）
  const box = $('#ticketList');
  const html = T.rows.length ? T.rows.map(t => {
    const urgent = t.priority === 'urgent' ? '<span class="urgent">紧急</span>' : '';
    return `<div class="tk-item ${t.id === T.selected ? 'on' : ''}" data-id="${t.id}">
      <div class="tk-top"><span class="subj">${urgent}${esc(t.subject || t.reason || '工单 #' + t.id)}</span>${pill(t.status)}</div>
      <div class="tk-meta"><span class="no">${esc(t.ticket_no)}</span>
        <span>${esc(t.intent || '')}</span></div>
    </div>`;
  }).join('') + (T.hasMore ? '<button class="tk-more" id="tkMore">加载更多</button>' : '')
    : `<div class="empty">当前分组暂无工单<br>换个状态筛选，或等待用户转人工</div>`;
  // 8 秒轮询会反复进来：内容没变就别重建 DOM（否则选中态闪烁、触屏滚动被打断）
  if (box.innerHTML === html) return;
  box.innerHTML = html;
  $$('#ticketList .tk-item').forEach(el => el.onclick = () => selectTicket(+el.dataset.id));
  const more = $('#tkMore');
  if (more) more.onclick = loadMoreTickets;
}

/* 连续失败计数与退避：工作台每 8 秒轮询一次，后端一抖就是每 8 秒弹一条 toast，
   正好盖住回复框上方。失败只提示一次，重试间隔按 8s→16→32→64→120s 拉长。 */
let pollFails = 0;
let backoffUntil = 0;

/** 当前分组的请求参数（all 分组不带 status） */
function groupQuery() {
  return T.filter === 'all' ? '' : `&status=${T.filter}`;
}

async function loadTickets(keep = true, silent = false, fallback = true) {
  if (T.loading) return;
  T.loading = true;
  try {
    // 角标（GROUP BY，很小）与当前分组一页并行拉：负载从「每 8 秒全量 200 条」
    // 降到「计数 + 当前分组 50 条」，且列表可翻页、不再受 200 条上限遮蔽
    const [c, rows] = await Promise.all([
      api('/ticket/counts'),
      api(`/ticket?limit=${TK_PAGE}&offset=0${groupQuery()}`),
    ]);
    pollFails = 0; backoffUntil = 0;
    const key = JSON.stringify(c);
    // 分组分布变了：选中的单子可能被外部流转（用户确认/撤单），强制重拉详情
    if (T.countsKey && key !== T.countsKey) T.sig = '';
    T.countsKey = key;
    T.counts = {pending: 0, handling: 0, confirming: 0, closed: 0, cancelled: 0, ...c};
    T.rows = rows || [];
    T.hasMore = rows.length === TK_PAGE;
    let visible = T.rows;
    // 首屏默认分组（待分配）没有单子时切到全部，别让客服以为系统是空的；
    // 手动切到空分组不跳（不然永远看不了空分组）
    if (fallback && !keep && !visible.length && T.filter !== 'all') {
      // 首屏默认分组（待分配）没有单子时切到全部，别让客服以为系统是空的
      T.filter = 'all';
      const all = await api(`/ticket?limit=${TK_PAGE}`);
      T.rows = all || [];
      T.hasMore = all.length === TK_PAGE;
      visible = T.rows;
    }
    if (!keep || !visible.some(t => t.id === T.selected)) {
      // 选中项被筛选掉（例如刚分配完离开「待分配」）就选当前分组第一条；分组为空则清空主区
      T.selected = visible.length ? visible[0].id : null;
      T.sig = '';                 // 换了工单，详情必须重拉
    }
    renderTickets();
    await syncDetail();
  } catch (e) {
    pollFails += 1;
    backoffUntil = Date.now() + Math.min(8000 * 2 ** pollFails, 120000);
    if (e.auth) return;         // 登录过期：已经切回登录页，别再刷一条"加载失败"
    if (!silent) toast('工单加载失败：' + e.message);
  } finally {
    T.loading = false;
  }
}

/** 向后翻一页：追加当前分组的下一页（角标不重拉，它由轮询负责） */
async function loadMoreTickets() {
  if (T.loading || !T.hasMore) return;
  T.loading = true;
  const btn = $('#tkMore');
  if (btn) { btn.disabled = true; btn.textContent = '加载中…'; }
  try {
    const rows = await api(`/ticket?limit=${TK_PAGE}&offset=${T.rows.length}${groupQuery()}`);
    T.rows = T.rows.concat(rows || []);
    T.hasMore = (rows || []).length === TK_PAGE;
    renderTickets();
  } catch (e) {
    if (!e.auth) toast('加载更多失败：' + e.message);
    renderTickets();
  } finally {
    T.loading = false;
  }
}

/* 详情 / 回放只在「选中项变了」或「该工单状态指纹变了」时才重新拉。
   轮询每 8 秒跑一次，无脑拉 list+detail+replay 会把请求量放大到 3 倍，回放区也跟着重建。 */
async function syncDetail() {
  if (!T.selected) {
    T.detail = null; T.replay = []; T.sig = '';
    renderEmptyMain();
    return;
  }
  const t = T.rows.find(x => x.id === T.selected);
  // 选中的单子不在当前分组页（比如停在已关闭的单上、分组切到了待分配）：
  // 退回用上一份详情当指纹。外部流转靠计数指纹（分组分布变了会清 sig）兜底。
  const d = T.detail && T.detail.id === T.selected ? T.detail : null;
  const src = t || d;
  const sig = src ? `${src.status}|${src.updated_at}|${src.assignee_id ?? ''}|${src.priority}` : '';
  if (T.detail && T.detail.id === T.selected && sig && sig === T.sig) return;
  T.sig = sig;
  await loadDetail(T.selected, true);
}

/* ---------- 详情 / 回放 ---------- */
function renderEmptyMain() {
  $('#replay').innerHTML = `<div class="empty">在左侧选择一个工单查看对话</div>`;
  $('#infoPanel').innerHTML = `<button class="drawer-x" data-close title="收起">×</button>
    <div class="empty">选择工单后显示详情</div>`;
  $('#replyArea').style.display = 'none';
}

async function selectTicket(id) {
  T.selected = id;
  T.sig = '';              // 用户主动切换，不做指纹命中判断
  renderTickets();
  await loadDetail(id);
  closeDrawers();
}

async function loadDetail(id, silent = false) {
  try {
    const [d, rep] = await Promise.all([api(`/ticket/${id}`), api(`/ticket/${id}/replay`)]);
    // 快速连点两张工单时，A 的响应可能晚于 B 到达：晚到的不许覆盖当前选中，
    // 否则左栏高亮 B、中栏内容是 A，客服写的处理意见会提交到 A 工单。
    if (id !== T.selected) return;
    T.detail = d;
    // 回放只返回最近 50 条（之前是"最早 50 条"，长会话看不到用户最新诉求）
    T.replay = (rep && rep.messages) || [];
    T.replayMore = !!(rep && rep.has_more);
    renderReplay(); renderInfo();
  } catch (e) { if (!silent && !e.auth) toast('详情加载失败：' + e.message); }
}

/** 回放区向前翻一页：拿当前第一条的 id 当游标，拼到前面并保持视口停在原处 */
async function loadEarlier() {
  if (!T.detail || !T.replay.length) return;
  const box = $('#replay');
  // 锚点 = 当前视口里第一条还没滚出去的消息；prepend 之后按它的 offsetTop 差值补回滚动量
  const list = [...box.querySelectorAll('.msg[data-mid]')];
  const anchor = list.find(el => el.offsetTop + el.offsetHeight > box.scrollTop + 1) || list[0];
  const anchorTop = anchor ? anchor.offsetTop : 0;
  const anchorId = anchor ? anchor.dataset.mid : '';
  const prevTop = box.scrollTop;
  try {
    const r = await api(`/ticket/${T.detail.id}/replay?before_id=${T.replay[0].id}`);
    T.replay = [...((r && r.messages) || []), ...T.replay];
    T.replayMore = !!(r && r.has_more);
    renderReplay(anchorTop);          // 传了锚点，滚动位置由这里接管
    const el = anchorId && box.querySelector(`.msg[data-mid="${anchorId}"]`);
    // 重建 DOM 会把 scrollTop 归零，所以是"赋值"而不是"累加"
    box.scrollTop = prevTop + (el ? el.offsetTop - anchorTop : 0);
  } catch (e) { if (!e.auth) toast('加载更早对话失败：' + e.message); }
}

function renderReplay(restoreAnchor = null) {
  const d = T.detail;
  if (!d) { renderEmptyMain(); return; }
  const box = $('#replay');
  // 8 秒轮询会反复重建回放区；客服正往上翻历史时不能把滚动条拽回底部
  const prevTop = box.scrollTop;
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  const head = `<div class="replay-head">👤 用户 #${d.user_id || '游客'} · ${esc(d.ticket_no)} ·
    ${esc(d.intent || '—')}</div>`;
  const earlier = T.replayMore
    ? `<div class="replay-more"><button id="btnEarlier">加载更早的对话</button></div>` : '';
  const msgs = T.replay.length ? T.replay.map(m => {
    const role = m.role === 'agent' ? 'agent' : (m.role === 'user' ? 'user' : 'ai');
    const who = role === 'agent' ? `客服 · ${esc(m.created_at || '')}` :
                (role === 'user' ? `用户 · ${esc(m.created_at || '')}` : `奶蛙 · ${esc(m.created_at || '')}`);
    // 客户发的图片：客服要能点开看原图（破损、错发、面单都只有图里看得清）
    const pic = m.media_url
      ? `<a class="rv-pic" href="${esc(m.media_url)}" target="_blank" rel="noopener"
            title="查看原图"><img src="${esc(m.media_url)}" alt="客户发送的图片" loading="lazy"></a>`
      : '';
    const text = m.content ? `<div class="rv-text">${esc(m.content)}</div>` : '';
    return `<div class="msg ${role}" data-mid="${m.id}">
      <div class="who">${who}</div>
      <div class="bubble">${pic}${text}</div></div>`;
  }).join('') : `<div class="empty">该工单暂无对话记录</div>`;
  box.innerHTML = head + earlier + msgs;
  if (restoreAnchor === null) box.scrollTop = atBottom ? box.scrollHeight : prevTop;
  const more = $('#btnEarlier');
  if (more) more.onclick = loadEarlier;

  const area = $('#replyArea');
  // 只控制显隐，恢复时必须交还给 CSS 的默认 display：
  // 一旦设成 flex，.reply-row 与 .row-btns 会并排，窄屏下提交按钮会被挤出屏幕
  area.style.display = ['closed', 'cancelled'].includes(d.status) ? 'none' : '';
  $('#btnSubmit').disabled = d.status !== 'handling';
  $('#btnSubmit').textContent = d.status === 'confirming'
    ? '已提交处理结果，等待用户确认' : '提交处理结果，等待用户确认';
}

function actionButtons(d) {
  const self = String(T.user?.user_id || '');
  const btn = (label, action, extra = {}) =>
    `<button data-act="${action}" data-extra='${esc(JSON.stringify(extra))}'>${label}</button>`;
  const out = [];
  if (d.status === 'pending') out.push(btn('分配给我', 'assign', {assignee_id: +self, content: '领取工单'}));
  if (['pending', 'handling'].includes(d.status)) {
    // 转派目标从 /auth/agents 选（弹层），不写死「转派给小王」——加人换账号后就派错人
    out.push(btn('转派给其他客服', 'pick'));
  }
  if (d.status === 'confirming') {
    out.push(btn('代用户确认解决', 'confirm', {content: '用户确认解决'}));
    out.push(btn('用户反馈未解决', 'reject', {content: '用户反馈未解决'}));
  }
  if (['pending', 'handling', 'confirming'].includes(d.status)) {
    out.push(btn('取消工单', 'cancel', {content: '客服取消'}));
    out.push(btn('关闭工单', 'close', {content: '客服关闭'}));
  } else if (d.status === 'closed') {
    // 已取消的单子不给「重新打开」：客户已经明确撤单了，客服重开只会让状态自相矛盾
    out.push(btn('重新打开', 'reopen', {content: '客服重开'}));
  }
  return out.join('');
}

function renderInfo() {
  const d = T.detail;
  if (!d) { renderEmptyMain(); return; }
  const pri = {urgent:'紧急', high:'高', normal:'普通'}[d.priority] || '普通';
  const flow = (d.flows || []).slice().reverse().map(f => `
    <div class="flow"><div class="ft"><span>${esc(f.time || '')} · ${esc(f.action_label || f.action)}</span>
      <span>${esc(f.from || '—')} → ${esc(f.to || '')}</span></div>
      ${f.operator ? `<div class="fa">操作人：${esc(f.operator)}（${esc(f.operator_type || '')}）</div>` : ''}
      ${f.content ? `<div class="fc">${esc(f.content)}</div>` : ''}</div>`).join('')
    || '<div class="info-row"><span class="k">暂无流转记录</span></div>';
  const tools = d.tool_results && Object.keys(d.tool_results).length
    ? `<div class="info-card"><div class="info-title">Agent 调用的工具结果</div>
       <pre class="tools">${esc(JSON.stringify(d.tool_results, null, 2))}</pre></div>` : '';

  $('#infoPanel').innerHTML = `
    <button class="drawer-x" data-close title="收起">×</button>
    <div class="info-card">
      <div class="info-title">工单信息</div>
      <div class="info-row"><span class="k">工单号</span><span class="v"><b>${esc(d.ticket_no)}</b></span></div>
      <div class="info-row"><span class="k">状态</span><span class="v">${pill(d.status)}</span></div>
      <div class="info-row"><span class="k">优先级</span><span class="v">${pri}</span></div>
      <div class="info-row"><span class="k">风险</span><span class="v">${d.risk_level === 'high' ? '高风险' : '正常'}</span></div>
      <div class="info-row"><span class="k">意图</span><span class="v">${esc(d.intent || '—')}</span></div>
      <div class="info-row"><span class="k">原因</span><span class="v">${esc(d.reason || '—')}</span></div>
      <div class="info-row"><span class="k">创建时间</span><span class="v">${esc(d.created_at || '—')}</span></div>
    </div>
    ${d.summary ? `<div class="info-card"><div class="info-title">交接摘要</div>
      <div class="info-body">${esc(d.summary)}</div></div>` : ''}
    <div class="info-card"><div class="info-title">流转操作</div>
      <div class="row-btns">${actionButtons(d)}</div></div>
    <div class="info-card"><div class="info-title">流转记录</div>${flow}</div>
    ${tools}`;

  $$('#infoPanel [data-act]').forEach(b => b.onclick = () => {
    if (b.dataset.act === 'pick') { openTransferPicker(); return; }
    runAction(b.dataset.act, JSON.parse(b.dataset.extra || '{}'));
  });
}

/* ---------- 转派：从 /auth/agents 拉真实客服清单里选 ---------- */
function closePicker() { $('#pickModal').hidden = true; }

async function openTransferPicker() {
  if (!T.detail) return;
  const body = $('#pickBody');
  $('#pickModal').hidden = false;
  body.innerHTML = '<div class="empty">加载中…</div>';
  let list;
  try {
    list = await api('/auth/agents');
  } catch (e) {
    body.innerHTML = `<div class="empty">加载失败：${esc(e.message)}</div>`;
    return;
  }
  if (!list.length) {
    body.innerHTML = '<div class="empty">没有其他客服账号可转派</div>';
    return;
  }
  body.innerHTML = list.map(a => `
    <button class="pick-item" data-pick="${a.user_id}" data-name="${esc(a.nickname)}">
      <span class="pick-avatar">${esc((a.nickname || '?').slice(0, 1))}</span>
      <span class="pick-info"><b>${esc(a.nickname)}</b><i>${esc(a.username)} · #${a.user_id}</i></span>
    </button>`).join('');
  $$('#pickBody .pick-item').forEach(el => el.onclick = async () => {
    closePicker();
    const id = +el.dataset.pick;
    const ok = await runAction('transfer', {assignee_id: id, content: `转派给 ${el.dataset.name}`});
    if (ok) toast(`已转派给 ${el.dataset.name}`);
  });
}

$('#pickClose').onclick = closePicker;
$('#pickModal').addEventListener('click', (e) => { if (e.target.id === 'pickModal') closePicker(); });

/* ---------- 动作 ---------- */
async function runAction(action, extra) {
  if (!T.detail) return false;
  const body = {
    action,
    operator_id: String(T.user?.user_id || 'agent'),
    content: extra.content || '',
    assignee_id: extra.assignee_id ?? null,
  };
  try {
    const id = T.detail.id;
    await api(`/ticket/${id}/${action}`, {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify(body)});
    toast('操作成功');
    // 动作会把工单流转到新状态：自动切到该分组并保持选中，避免操作后页面被清空
    const nextFilter = {assign:'handling', transfer:'handling', submit:'confirming',
      confirm:'closed', reject:'handling', close:'closed', reopen:'handling', cancel:'cancelled'}[action];
    if (nextFilter) { T.filter = nextFilter; T.selected = id; }
    await loadTickets();
    return true;
  } catch (e) {
    if (e.auth) return false;        // 登录过期：钩子已切回登录页，不必再报"操作失败"
    if (e.status === 409) {
      /* 别人抢先改了这个动作的前提状态（两个客服抢同一张单）。
         这不是"操作失败"：原样重试只会再撞一次，正确动作是刷到最新再看一眼。
         T.sig 清空 → syncDetail 会重拉详情与回放。 */
      toast(e.message || '这张工单刚被别人处理过，已刷新');
      T.sig = '';
      await loadTickets();
      return false;
    }
    toast('操作失败：' + e.message);
    // 必须把失败回给调用方：提交处理结果失败时输入框不能清空，
    // 客服写了几百字处置意见，网络一抖就没了。
    return false;
  }
}

async function sendReply() {
  const box = $('#reply');
  const content = box.value.trim();
  if (!content || !T.detail) return;
  try {
    await api(`/ticket/${T.detail.id}/reply`, {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({operator_id: String(T.user?.user_id || 'agent'), content})});
    box.value = ''; box.style.height = 'auto';
    toast('已发送给用户');
    T.sig = '';                 // 刚发的回复要立刻出现在回放里
    await loadTickets();        // 内部会 syncDetail，不必再单独 loadDetail
  } catch (e) {
    if (e.auth) return;              // 登录过期：钩子已切回登录页（输入框内容保留）
    if (e.status === 409) {
      // 这张单在写回复的瞬间被别的客服接走/关掉了：刷新到最新状态再看，
      // 输入框里的内容不清（await 没走到，value 原样还在）
      toast(e.message || '这张工单刚被别人处理过，已刷新');
      T.sig = ''; await loadTickets(); return;
    }
    toast('发送失败：' + e.message);
  }
}

$('#btnReply').onclick = sendReply;
$('#reply').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); sendReply(); }
});
$('#btnSubmit').onclick = async () => {
  if (!T.detail) return;
  // 处理结果必须由客服真的写出来：这段文字就是工单的 solution，
  // 用户确认后会被沉淀进知识库当作标准答案。之前写死成「客服已处理完毕，请确认」，
  // 等于把所有工单的处理结果都存成同一句废话。
  const content = $('#reply').value.trim();
  if (!content) {
    toast('请先在下方输入处理结果，再提交');
    $('#reply').focus();
    return;
  }
  const ok = await runAction('submit', {content});
  // 提交失败时保留正文：这段文字就是工单的 solution，丢了要让客服重写一遍
  if (ok) { $('#reply').value = ''; $('#reply').style.height = 'auto'; }
};

/* ---------- 交互 ---------- */
$('#filters').addEventListener('click', (e) => {
  const b = e.target.closest('button[data-f]');
  if (!b || b.dataset.f === T.filter) return;
  T.filter = b.dataset.f;
  // 分组数据服务端过滤：切换分组 = 重拉该分组第一页（选中项若在新页里则保留）
  T.rows = []; T.hasMore = false;
  loadTickets(false, false, false);
});
$('#btnRefresh').onclick = () => { T.sig = ''; loadTickets(); };   // 手动刷新：强制重拉详情
$('#reply').addEventListener('input', (e) => {
  e.target.style.height = 'auto';
  e.target.style.height = Math.min(e.target.scrollHeight, 120) + 'px';
});

/* ---------- 抽屉 ---------- */
const DRAWERS = {side: '#shell .side', orders: '#shell .orders'};

/** 打开/收起抽屉（传 null 全收）。底部常驻条的文案、高亮、aria 一起同步，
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
const closeDrawers = () => setDrawer(null);
$('#btnSide').onclick = () => setDrawer('side');
$('#btnInfo').onclick = () => setDrawer('orders');
$('#mask').onclick = closeDrawers;
// 抽屉右上角的 × ：renderInfo() 会重建 infoPanel，所以用委托而不是逐个绑定
document.addEventListener('click', (e) => {
  if (e.target.closest('[data-close]')) closeDrawers();
});
// 常驻条：点开着的那个 = 收起；点另一个 = 切过去
$('#drawerSwitch').addEventListener('click', (e) => {
  const b = e.target.closest('[data-drawer]');
  if (!b) return;
  const key = b.dataset.drawer;
  setDrawer($(DRAWERS[key]).classList.contains('open') ? null : key);
});

/* ---------- 启动 / 轮询 ---------- */
function tick() { $('#updated').textContent = '更新于 ' + new Date().toTimeString().slice(0, 8); }

/* 只在页面可见时轮询：工作台一轮要拉「工单列表 + 当前工单详情」两个请求，
   切到后台标签页还每 8 秒跑一次纯属浪费（客户页已经这么做过了）。
   回到前台立刻补一次，不会出现「切回来看到的还是十分钟前的状态」。 */
let pollTimer = 0;
function startPolling() {
  clearInterval(pollTimer);      // startApp 万一被重入，不能留两个定时器互相打架
  pollTimer = setInterval(() => {
    if (document.visibilityState !== 'visible') return;
    if (Date.now() < backoffUntil) return;        // 刚失败过：跳过这一轮，别继续打
    tick(); loadTickets(true, true);               // 轮询失败不弹 toast，状态由首屏加载负责提示
  }, 8000);
}
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState !== 'visible') return;
  if (!$('#loginMask').hidden) return;   // 还没登录，列表接口只会回 401
  tick(); loadTickets();
});

/* ---------- 登录态失效 ----------
 * 令牌过期 / 账号在别处被登出：直接切回登录页。
 * 工作台的每个请求都要求登录，停在主界面只会让客服觉得"按钮点不动"然后反复点 ——
 * 而每点一次都是一次 401。轮询也要停，否则后台每 8 秒打一次。
 */
let authExpiredAt = 0;      // 非 0 = 本轮已经处理过一次过期（登录成功后清零）
function handleAuthExpired() {
  if (authExpiredAt) return;          // 并发请求会一起 401，只处理一次
  const wasLogged = !!T.user;
  authExpiredAt = Date.now();
  clearInterval(pollTimer);
  T.user = null;
  T.detail = null;
  saveAgentUser(null);
  $('#shell').hidden = true;
  $('#loginMask').hidden = false;
  if (wasLogged) toast('登录已过期，请重新登录');
}
window.onAuthExpired = handleAuthExpired;

async function startApp() {
  $('#loginMask').hidden = true;
  $('#shell').hidden = false;
  authExpiredAt = 0;
  $('#who').textContent = `${T.user.nickname || T.user.username} · 在线接单`;
  $('#logo1').src = BRAND; $('#logo2').src = BRAND;
  tick();
  await loadTickets(false);
  startPolling();
}

/** 标签页标题的店名从 /meta 取（换 SHOP_NAME 时不用改 HTML，前端也不留第二份字面量）；
    取不到就保留静态标题「客服工作台」——少个店名不影响任何功能。
    顺带带 demo 标志：正式环境把登录框里的演示账号预填清掉。 */
async function loadBrand() {
  try {
    const m = await api('/meta');
    if (m.shop) document.title = `客服工作台 · ${m.shop}`;
    if (m.demo === false) {
      $('#acc').value = '';
      $('#pwd').value = '';
      const tip = $('.login-tip');
      if (tip) tip.textContent = '';
    }
  } catch (e) { /* 取不到不影响工作台任何功能 */ }
}

async function boot() {
  $('#logo1').src = BRAND;
  loadBrand();              // 不 await：店名只影响标题栏，别拖慢登录判断
  try {
    // Cookie 是 httpOnly 的，前端看不到，只能问服务端当前登录的是谁
    const me = await api('/auth/me');
    if (me.is_agent) {
      T.user = pickUser(me);
      saveAgentUser(me);
      startApp();
      return;
    }
  } catch (e) { /* 未登录 / 已过期 / 已登出：停在登录页 */ }
  T.user = null;
  saveAgentUser(null);
}
boot();
