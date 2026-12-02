/* 运行监控面板（原生 JS，无构建）
 *
 * 数据源只有一个：GET /metrics 的 Prometheus 文本。
 * 不另开聚合接口 —— 面板和 Prometheus / 告警读的是同一份数字，
 * 一旦两边各算一套，「面板说 12 条、告警说 30 条」就必然发生。
 *
 * 三种失败要分开处理，否则运维看一眼不知道该修哪：
 *   401/403 -> 要令牌（配了 METRICS_TOKEN 就得带 X-Metrics-Token）
 *   404     -> 接口被关掉（METRICS_ENABLED=false）
 *   网络错误 -> 服务没起来 / 挂了
 */
'use strict';

/* $ / esc 在 common.js（三页共用），这里只留监控面板自己的东西 */
const TOKEN_KEY = 'qs_metrics_token';

const S = {
  timer: null,
  busy: false,
  token: sessionStorage.getItem(TOKEN_KEY) || '',
  raw: '',
  // 上一次抓取的请求总数（算 QPS 用差值，计数器本身不提供速率）
  prev: null,       // {t, total}
  last: null,       // 上一次回答总数 {t, answers, faults}
  history: [],      // [{t, qps, faultsPerMin}]
  MAX_POINTS: 60,   // 5 分钟 × 每 5 秒
};

/* ---------- Prometheus 文本解析 ---------- */
/* 只解析需要的两种行：`name{a="b",c="d"} 1.5` 与 `name 1.5`；
   # TYPE / # HELP 跳过（类型对渲染没影响，原始文本会在底部原样给出）。 */
function parseProm(text) {
  const out = [];
  for (const line of String(text || '').split('\n')) {
    const s = line.trim();
    if (!s || s.startsWith('#')) continue;
    const sp = s.lastIndexOf(' ');
    if (sp < 0) continue;
    const head = s.slice(0, sp).trim();
    const val = Number(s.slice(sp + 1));
    if (!Number.isFinite(val)) continue;
    const brace = head.indexOf('{');
    const name = brace < 0 ? head : head.slice(0, brace);
    const labels = {};
    if (brace >= 0) {
      const body = head.slice(brace + 1, head.lastIndexOf('}'));
      // 值里可能有逗号（不是这里的情况），但引号内不切更稳：按 `","`、`"` 边界扫
      const re = /([A-Za-z_][\w]*)\s*=\s*"((?:[^"\\]|\\.)*)"/g;
      let m;
      while ((m = re.exec(body))) labels[m[1]] = m[2];
    }
    out.push({name, labels, value: val});
  }
  return out;
}

/* 按某个标签分组求和。注意标签在 `x.labels[key]` 里、不在 `x[key]`：
   写错这一层不会报错，只会让所有序列合并成一条空标签，页面看起来"只有一个 2xx"。 */
const sumBy = (items, pred, key) => items
  .filter(pred)
  .reduce((acc, x) => {
    const k = x.labels[key] || '';
    acc[k] = (acc[k] || 0) + x.value;
    return acc;
  }, {});

const total = (items, name, pred = () => true) =>
  items.filter((x) => x.name === name && pred(x)).reduce((a, x) => a + x.value, 0);

/* summary 的 sum/count 分开存，平均值 = sum / count；count 为 0 时不产生 0ms 的假象 */
function summaries(items, base) {
  const acc = {};
  for (const x of items) {
    const m = new RegExp(`^${base}_(sum|count)$`).exec(x.name);
    if (!m) continue;
    const key = Object.entries(x.labels).map(([k, v]) => `${k}="${v}"`).join(',') || '-';
    const slot = acc[key] = acc[key] || {labels: x.labels, sum: 0, count: 0};
    slot[m[1]] = x.value;
  }
  for (const k of Object.keys(acc)) {
    const s = acc[k];
    s.avg = s.count ? s.sum / s.count : null;
  }
  return Object.values(acc);
}

const fmtInt = (n) => (Number.isFinite(n) ? Math.round(n).toLocaleString('en-US') : '—');
const fmtNum = (n, d = 1) => (Number.isFinite(n) ? n.toFixed(d) : '—');
function fmtMs(sec) {
  if (sec === null || !Number.isFinite(sec)) return '—';
  if (sec < 1) return `${Math.round(sec * 1000)} ms`;
  if (sec < 60) return `${sec.toFixed(2)} s`;
  return `${(sec / 60).toFixed(1)} min`;
}
const pct = (v) => `${(v * 100).toFixed(1)}%`;

/* ---------- 卡片 ---------- */
function card({k, v, d, tone = ''}) {
  return `<div class="card ${tone}"><div class="k">${esc(k)}</div>`
       + `<div class="v">${esc(v)}</div><div class="d">${d || '&nbsp;'}</div></div>`;
}

/* ---------- 条形（共用：延迟 / 状态 / route） ----------
 * 宽度与颜色一律走 CSSOM（`el.style.width = ...`），**不能**写进 innerHTML 的
 * `style="..."` 属性：CSP 是 `style-src 'self'`，内联样式属性会被浏览器直接拦掉，
 * 条形会全部停在 0 宽 —— 页面不报错，只是看起来"没数据"。 */
function barRows(target, rows, colorOf) {
  const el = typeof target === 'string' ? $(target) : target;
  if (!el) return;
  if (!rows.length) {
    el.innerHTML = '<p class="empty">暂无数据</p>';
    return;
  }
  const max = Math.max(...rows.map((r) => r.value), 0.000001);
  el.innerHTML = rows.map((r) =>
    `<div class="row${r.value ? '' : ' dim'}">`
    + `<span class="lbl" title="${esc(r.label)}">${esc(r.label)}</span>`
    + `<span class="track"><span class="fill"></span></span>`
    + `<span class="num">${esc(r.text)}</span></div>`
  ).join('');
  const fills = el.querySelectorAll('.fill');
  rows.forEach((r, i) => {
    const f = fills[i];
    if (!f) return;
    f.style.width = `${Math.max(1.5, (r.value / max) * 100).toFixed(1)}%`;
    f.style.background = colorOf(r);
  });
}

/* ---------- 折线 ---------- */
function drawTrend() {
  const cv = $('#trend');
  const rect = cv.getBoundingClientRect();
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = Math.max(1, Math.round(rect.width));
  const h = Math.max(1, Math.round(rect.height));
  if (cv.width !== w * dpr || cv.height !== h * dpr) {
    cv.width = w * dpr;
    cv.height = h * dpr;
  }
  const ctx = cv.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const data = S.history;
  const pad = {l: 34, r: 8, t: 8, b: 18};
  const iw = w - pad.l - pad.r;
  const ih = h - pad.t - pad.b;

  // Y 轴上限留 15% 余量，否则峰值会正好压在顶线上
  const maxV = Math.max(1, ...data.map((d) => Math.max(d.qps, d.faultsPerMin))) * 1.15;

  ctx.strokeStyle = 'rgba(60,60,67,.10)';
  ctx.fillStyle = '#8A8A8E';
  ctx.font = '10px -apple-system,"PingFang SC",sans-serif';
  ctx.textBaseline = 'middle';
  ctx.lineWidth = 1;
  for (let i = 0; i <= 3; i++) {
    const y = pad.t + (ih * i) / 3;
    ctx.beginPath();
    ctx.moveTo(pad.l, y + 0.5);
    ctx.lineTo(pad.l + iw, y + 0.5);
    ctx.stroke();
    ctx.textAlign = 'right';
    ctx.fillText((maxV * (1 - i / 3)).toFixed(maxV < 10 ? 1 : 0), pad.l - 6, y);
  }

  if (data.length < 2) {
    ctx.fillStyle = '#8A8A8E';
    ctx.textAlign = 'center';
    ctx.fillText('再等一个采样点…', pad.l + iw / 2, pad.t + ih / 2);
    return;
  }

  const xOf = (i) => pad.l + (iw * i) / (S.MAX_POINTS - 1);
  const yOf = (v) => pad.t + ih - (ih * Math.min(v, maxV)) / maxV;

  const line = (key, color, fill) => {
    ctx.beginPath();
    data.forEach((d, i) => {
      const x = xOf(i);
      const y = yOf(d[key]);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.8;
    ctx.lineJoin = 'round';
    ctx.stroke();
    if (fill) {
      ctx.lineTo(xOf(data.length - 1), pad.t + ih);
      ctx.lineTo(xOf(0), pad.t + ih);
      ctx.closePath();
      const g = ctx.createLinearGradient(0, pad.t, 0, pad.t + ih);
      g.addColorStop(0, fill);
      g.addColorStop(1, 'rgba(255,255,255,0)');
      ctx.fillStyle = g;
      ctx.fill();
    }
  };

  line('faultsPerMin', '#FF3B30', null);
  line('qps', '#0A84FF', 'rgba(10,132,255,.16)');

  // 全窗口都是 0 时给一句解释：否则一片空白读起来像"面板坏了"，
  // 实际只是这段时间没有对话进来（QPS 靠两次抓取的差值，静默期天然为 0）
  if (data.every((d) => d.qps < 0.005 && d.faultsPerMin < 0.005)) {
    ctx.fillStyle = '#8A8A8E';
    ctx.textAlign = 'center';
    ctx.font = '11px -apple-system,"PingFang SC",sans-serif';
    ctx.fillText('这个时间窗口没有新请求', pad.l + iw / 2, pad.t + ih / 2);
  }
}

/* ---------- 主渲染 ---------- */
function render(text) {
  S.raw = text;
  const items = parseProm(text);
  const now = Date.now();

  const reqTotal = total(items, 'http_requests_total');
  const answers = total(items, 'chat_answers_total');
  const faults = total(items, 'chat_answers_total', (x) => x.labels.fault === 'true');
  const ragEmpty = total(items, 'rag_empty_total');
  const ragHits = total(items, 'rag_hits_total');
  const emptyRatio = total(items, 'rag_empty_ratio');
  const tickets = total(items, 'tickets_pending');
  const sessions = total(items, 'sessions_open');
  const faults1h = total(items, 'chat_faults_1h');
  const llmErr = total(items, 'llm_errors_total');

  // 空召回率：优先用服务端算好的 gauge（口径与告警一致），没有再用累计计数推
  const emptyRate = emptyRatio > 0 ? emptyRatio
    : (ragEmpty + ragHits > 0 ? ragEmpty / (ragEmpty + ragHits) : 0);

  // QPS 只能靠差值：计数器给的是累计量
  let qps = 0;
  if (S.prev && now > S.prev.t && reqTotal >= S.prev.total) {
    qps = (reqTotal - S.prev.total) / ((now - S.prev.t) / 1000);
  }
  S.prev = {t: now, total: reqTotal};

  let faultsPerMin = 0;
  if (S.last && now > S.last.t && answers >= S.last.answers) {
    const dm = (answers - S.last.answers);
    const df = (faults - S.last.faults);
    faultsPerMin = df / Math.max((now - S.last.t) / 60000, 0.001);
    S.last = {t: now, answers, faults, dm};
  } else {
    S.last = {t: now, answers, faults, dm: 0};
  }

  S.history.push({t: now, qps, faultsPerMin});
  if (S.history.length > S.MAX_POINTS) S.history.splice(0, S.history.length - S.MAX_POINTS);

  const faultRate = answers ? faults / answers : 0;

  /* 卡片 */
  const activeAlerts = items.filter((x) => x.name === 'alert_active' && x.value > 0);
  $('#cards').innerHTML = [
    card({k: 'QPS', v: fmtNum(qps, 2), d: `累计请求 ${fmtInt(reqTotal)}`}),
    card({k: '回答数', v: fmtInt(answers), d: `故障 ${fmtInt(faults)} · ${pct(faultRate)}`,
          tone: faultRate > 0.05 ? 'hot' : ''}),
    card({k: '近 1 小时故障', v: fmtInt(faults1h),
          d: faults1h > 0 ? '有兜底回答，点开原始指标看 trace' : '无',
          tone: faults1h > 0 ? 'hot' : 'good'}),
    card({k: '待处理工单', v: fmtInt(tickets), d: 'pending / handling / confirming',
          tone: tickets >= 20 ? 'hot' : ''}),
    card({k: '活跃会话', v: fmtInt(sessions), d: '近 24h 有消息'}),
    card({k: '空召回率', v: pct(emptyRate), d: `检索 ${fmtInt(ragEmpty + ragHits)} 次`,
          tone: emptyRate >= 0.6 && (ragEmpty + ragHits) >= 20 ? 'warm' : ''}),
    card({k: '模型调用失败', v: fmtInt(llmErr), d: 'chat / embed / 流式',
          tone: llmErr > 0 ? 'warm' : ''}),
    card({k: '活跃告警', v: fmtInt(activeAlerts.length), d: activeAlerts.length ? '见下方告警区' : '全部正常',
          tone: activeAlerts.length ? 'hot' : 'good'}),
  ].join('');

  /* 延迟（按路由模板） */
  const lat = summaries(items, 'http_request_duration_seconds')
    .filter((s) => s.count > 0)
    .sort((a, b) => (b.avg || 0) - (a.avg || 0))
    .slice(0, 10)
    .map((s) => ({label: s.labels.path || '-', value: s.avg || 0,
                  text: `${fmtMs(s.avg)} · ${fmtInt(s.count)} 次`}));
  barRows('#latency', lat, () => '#0A84FF');

  /* 状态码 */
  const st = sumBy(items, (x) => x.name === 'http_requests_total', 'status');
  const stRows = Object.keys(st).sort().map((k) => ({
    label: k, value: st[k], text: fmtInt(st[k]),
  }));
  barRows('#status', stRows,
    (r) => (r.label === '2xx' ? '#34C759' : r.label === '3xx' ? '#AF52DE'
         : r.label === '4xx' ? '#FF9500' : '#FF3B30'));
  $('#statusNote').textContent = reqTotal
    ? `共 ${fmtInt(reqTotal)} 次请求；4xx 多为未登录或参数校验，5xx 才是真故障。`
    : '';

  /* 回答按 route */
  const byRoute = sumBy(items, (x) => x.name === 'chat_answers_total', 'route');
  const routeRows = Object.keys(byRoute).sort((a, b) => byRoute[b] - byRoute[a])
    .map((k) => ({label: k === '' ? '(未标注)' : k, value: byRoute[k], text: fmtInt(byRoute[k])}));
  barRows('#routes', routeRows, (r) => (r.label === 'unknown' ? '#8A8A8E' : '#0A84FF'));

  /* 告警 */
  const alertBox = $('#alerts');
  if (!activeAlerts.length) {
    alertBox.innerHTML = '<p class="empty">全部正常。巡检每 5 分钟一次，故障回答 / 工单积压 / 空召回率超阈值才会在这里出现。</p>';
  } else {
    alertBox.innerHTML = activeAlerts.map((a) => {
      const name = a.labels.alert || '-';
      const hits = items.filter((x) => x.name === 'alerts_total' && x.labels.alert === name)
        .reduce((s, x) => s + x.value, 0);
      return `<div class="alert"><span class="dot"></span><div>`
           + `<div class="t">${esc(ALERT_LABEL[name] || name)}</div>`
           + `<div class="s">已累计触发 ${fmtInt(hits)} 次 · 阈值与处置见 README 2.7</div>`
           + `</div></div>`;
    }).join('');
  }

  $('#raw').textContent = text.trim() || '(空)';
  // 折线是每 5 秒一个点、各自的时间窗口，读数只看当前值 + 窗口峰值，别当精确刻度用
  const peakQ = Math.max(0, ...S.history.map((d) => d.qps));
  const peakF = Math.max(0, ...S.history.map((d) => d.faultsPerMin));
  $('#trendPeak').textContent = S.history.length > 1
    ? `窗口峰值 ${peakQ.toFixed(2)} QPS / ${peakF.toFixed(1)} 次每分钟（${S.history.length} 个采样点）`
    : '';
  drawTrend();

  /* 顶栏状态 */
  const pill = $('#health');
  if (activeAlerts.length) {
    pill.className = 'pill bad';
    pill.innerHTML = `<i></i>${activeAlerts.length} 项告警`;
  } else if (faults1h > 0) {
    pill.className = 'pill warn';
    pill.innerHTML = '<i></i>有兜底回答';
  } else {
    pill.className = 'pill ok';
    pill.innerHTML = '<i></i>正常';
  }
  $('#sub').textContent = `更新于 ${new Date().toLocaleTimeString('zh-CN', {hour12: false})}`
    + ` · 自动刷新${$('#auto').checked ? '开' : '关'}`;
}

const ALERT_LABEL = {
  chat_faults_1h: '故障兜底回答偏多（近 1 小时）',
  tickets_pending: '工单积压',
  rag_empty_ratio: '空召回率偏高',
};

/* ---------- 抓取 ---------- */
async function pull() {
  if (S.busy || document.visibilityState === 'hidden') return;
  S.busy = true;
  try {
    const headers = {};
    if (S.token) headers['X-Metrics-Token'] = S.token;
    const res = await fetch('/metrics', {headers, credentials: 'same-origin'});
    if (res.ok) {
      const text = await res.text();
      render(text);
      $('#tokenBar').hidden = true;
      return;
    }
    // 错误分支必须读 body：FastAPI 把原因放在 JSON 里（这里是 BizError 的 message）
    let msg = `HTTP ${res.status}`;
    try {
      const j = await res.json();
      if (j && j.message) msg = j.message;
    } catch (_) { /* 非 JSON 就沿用状态码 */ }
    if (res.status === 401 || res.status === 403) {
      $('#tokenBar').hidden = false;
      $('#tokenHint').textContent = msg;
    }
    fail(msg, res.status === 404 ? 'warn' : 'bad');
  } catch (e) {
    fail('无法连接服务，请确认后端已启动（start.bat）', 'bad');
  } finally {
    S.busy = false;
  }
}

function fail(msg, tone) {
  const pill = $('#health');
  pill.className = `pill ${tone}`;
  pill.innerHTML = '<i></i>抓取失败';
  $('#sub').textContent = msg;
  $('#foot').textContent = `抓取失败：${msg}`;
}

/* ---------- 调度 ---------- */
function schedule() {
  clearInterval(S.timer);
  S.timer = null;
  if (!$('#auto').checked) return;
  S.timer = setInterval(pull, 5000);
}

function bind() {
  $('#btnRefresh').addEventListener('click', pull);
  $('#auto').addEventListener('change', () => { schedule(); if ($('#auto').checked) pull(); });
  $('#btnToken').addEventListener('click', () => {
    S.token = $('#token').value.trim();
    if (S.token) sessionStorage.setItem(TOKEN_KEY, S.token);
    else sessionStorage.removeItem(TOKEN_KEY);
    pull();
  });
  $('#token').addEventListener('keydown', (e) => { if (e.key === 'Enter') $('#btnToken').click(); });
  // 回前台立刻补一次：后台期间定时器被跳过，不补就会看到一个"停在十分钟前"的面板
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && $('#auto').checked) pull();
  });
  window.addEventListener('resize', () => drawTrend());
}

function init() {
  // 图标用内联 data URI，避免为一个 34px 的方块多跑一次请求（也不受 CSP 影响：img-src 含 data:）
  const sq = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    + '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
    + '<stop offset="0" stop-color="#4EA8FF"/><stop offset="1" stop-color="#2F6BFF"/></linearGradient></defs>'
    + '<rect width="64" height="64" rx="16" fill="url(#g)"/>'
    + '<path d="M14 40l10-10 8 6 9-13 9 7" fill="none" stroke="#fff" stroke-width="4" '
    + 'stroke-linecap="round" stroke-linejoin="round"/></svg>';
  $('#logo').src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(sq);
  $('#foot').textContent = '数据来自 GET /metrics（与 Prometheus 抓取、巡检告警同源）；'
    + '进程内计数在服务重启后归零。';
  bind();
  pull();
  schedule();
}

init();
