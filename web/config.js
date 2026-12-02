/* 配置中心（跨境店小蜜参数维护）：商品 / 活动 / FAQ / 跟单 / 问答流 / 知识库 / 导出
   原生 JS，无构建。依赖 agent.js 暴露的 $ / esc / api / toast。 */
'use strict';

const CFG = {
  tab: 'products',
  data: {products: [], promos: [], faqs: [], scenes: [], flows: [], kb: [], shop: null},
  editing: null,        // {kind, id}；id 为 null 表示新建
  flowNodes: [],        // 问答流编辑中的节点
  preview: '',          // 跟单话术预览
  runResult: '',        // 跟单跑批结果
  symbol: '$',          // 店铺币种符号，从 /meta 取（避免和 agent.js 的全局名撞车，统一 cfg 前缀）
  metaLoaded: false,
};

const cfgMoney = (v) => {
  const n = Number(v) || 0;
  const body = Number.isInteger(n)
    ? n.toLocaleString('en-US')
    : n.toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  return `${CFG.symbol}${body}`;
};

const CFG_LABEL = {
  products: '商品', promos: '活动', faqs: 'FAQ', scenes: '跟单', flows: '问答流',
  shop: '店铺信息', kb: '知识库', export: '导出',
};

/* ---------- 打开 / 关闭 ---------- */
async function openConfig(tab) {
  $('#cfg').hidden = false;
  if (!CFG.metaLoaded) {
    try {
      const m = await api('/meta');
      CFG.symbol = m.symbol || '$';
      CFG.metaLoaded = true;
    } catch (e) { /* 拿不到就用默认符号，不影响配置编辑 */ }
  }
  await switchCfgTab(tab || CFG.tab || 'products');
}

function closeConfig() {
  $('#cfg').hidden = true;
  CFG.editing = null;
}

async function switchCfgTab(tab) {
  CFG.tab = tab;
  CFG.editing = null;
  CFG.preview = '';
  CFG.runResult = '';
  $$('#cfgTabs button').forEach((b) => b.classList.toggle('on', b.dataset.tab === tab));
  const body = $('#cfgBody');
  body.innerHTML = '<div class="cfg-loading">加载中…</div>';
  try {
    if (tab === 'products') { CFG.data.products = await api('/cfg/products'); body.innerHTML = viewProducts(); }
    else if (tab === 'promos') { CFG.data.promos = await api('/cfg/promos'); body.innerHTML = viewPromos(); }
    else if (tab === 'faqs') { CFG.data.faqs = await api('/cfg/faqs'); body.innerHTML = viewFaqs(); }
    else if (tab === 'scenes') { CFG.data.scenes = await api('/cfg/scenes'); body.innerHTML = viewScenes(); }
    else if (tab === 'flows') { CFG.data.flows = await api('/cfg/flows'); body.innerHTML = viewFlows(); }
    else if (tab === 'shop') { CFG.data.shop = await api('/cfg/shop'); body.innerHTML = viewShop(); }
    else if (tab === 'kb') { CFG.data.kb = await api('/knowledge/documents'); body.innerHTML = viewKb(); }
    else if (tab === 'export') body.innerHTML = viewExport();
  } catch (e) {
    body.innerHTML = `<div class="cfg-empty">加载失败：${esc(e.message)}</div>`;
  }
}

/* ---------- 通用小件 ---------- */
const cfgPill = (on, onText, offText) =>
  `<span class="cfg-pill ${on ? 'blue' : 'gray'}">${esc(on ? onText : offText)}</span>`;

function rowActions(id, extra = '') {
  return `<div class="cfg-row-act">${extra}
    <button type="button" data-act="edit" data-id="${id}">编辑</button>
    <button type="button" data-act="del" data-id="${id}" class="danger">删除</button></div>`;
}

function field(lbl, html) {
  return `<label class="cfg-field"><span>${lbl}</span>${html}</label>`;
}

function lines(list) { return (list || []).join('\n'); }

function parseLines(text) {
  return String(text || '').split('\n').map((s) => s.trim()).filter(Boolean);
}

function parseSpecs(text) {
  const out = {};
  parseLines(text).forEach((line) => {
    const m = line.split(/[=:：]/);
    if (m.length < 2) return;
    const k = m.shift().trim();
    const v = m.join('=').trim();
    if (k) out[k] = v;
  });
  return out;
}

function specsToText(specs) {
  return Object.entries(specs || {}).map(([k, v]) => `${k}=${v}`).join('\n');
}

const fmtDate = (s) => (s ? String(s).replace(' ', 'T').slice(0, 16) : '');

/* ---------- 商品 ---------- */
function viewProducts() {
  const rows = CFG.data.products.map((p) => `
    <div class="cfg-row">
      <div class="cfg-row-main">
        <b>${esc(p.name)}</b>
        <span class="cfg-tag">${esc(p.code)}</span>
        <span class="cfg-tag">${cfgMoney(p.price)}</span>
        ${cfgPill(p.status === 'online', '在售', p.status === 'draft' ? '草稿' : '下架')}
        ${cfgPill(!!p.kb_doc_id, '已同步知识库', '未同步')}
      </div>
      ${rowActions(p.id, `<button type="button" data-act="sync" data-id="${p.id}">同步</button>`)}
    </div>`).join('') || '<div class="cfg-empty">还没有商品档案，点右上「新建商品」</div>';
  return `
    <div class="cfg-toolbar">
      <button type="button" class="btn primary cfg-btn" data-act="new">新建商品</button>
      <button type="button" class="btn cfg-btn" data-act="sync-all">全部同步到知识库</button>
      <span class="cfg-hint">卖点与参数同步后，Agent 回答商品咨询时会直接引用</span>
    </div>
    <div class="cfg-list">${rows}</div>
    ${CFG.editing && CFG.editing.kind === 'products' ? formProduct() : ''}`;
}

function formProduct() {
  const p = CFG.editing.id ? CFG.data.products.find((x) => x.id === CFG.editing.id) || {} : {status: 'online'};
  return `
  <form class="cfg-form" data-form="product">
    <div class="cfg-form-grid">
      ${field('商品编码（与订单/前端一致）', `<input name="code" class="field" value="${esc(p.code || '')}" required maxlength="32">`)}
      ${field('商品名称', `<input name="name" class="field" value="${esc(p.name || '')}" required maxlength="255">`)}
      ${field('类目', `<input name="category" class="field" value="${esc(p.category || '')}" maxlength="64">`)}
      ${field(`售价（${CFG.symbol}）`, `<input name="price" type="number" step="0.01" min="0" class="field" value="${p.price ?? 0}">`)}
      ${field('状态', `<select name="status" class="field">
        <option value="online"${p.status === 'online' ? ' selected' : ''}>在售</option>
        <option value="draft"${p.status === 'draft' ? ' selected' : ''}>草稿</option>
        <option value="offline"${p.status === 'offline' ? ' selected' : ''}>下架</option></select>`)}
      ${field('上市时间', `<input name="listed_at" class="field" value="${esc(p.listed_at || '')}" readonly>`)}
    </div>
    ${field('新品参数（每行一条：键=值）', `<textarea name="specs" class="field" rows="4" placeholder="容量=5L&#10;功率=25W">${esc(specsToText(p.specs))}</textarea>`)}
    ${field('卖点提炼（每行一条）', `<textarea name="selling_points" class="field" rows="3" placeholder="28dB 静音，睡眠不扰">${esc(lines(p.selling_points))}</textarea>`)}
    ${field('图文素材（每行：说明|图片链接）', `<textarea name="media_assets" class="field" rows="3" placeholder="主图：暖光氛围|/static/products/x.jpg">${esc((p.media_assets || []).map((a) => `${a.caption || ''}|${a.url || ''}`).join('\n'))}</textarea>`)}
    <div class="cfg-form-foot">
      <button type="submit" class="btn primary cfg-btn">保存</button>
      <button type="button" class="btn cfg-btn" data-act="cancel">取消</button>
      ${CFG.editing.id ? `<span class="cfg-hint">保存后需再点「同步」才会进入知识库</span>` : ''}
    </div>
  </form>`;
}

/* ---------- 活动 ---------- */
function viewPromos() {
  const rows = CFG.data.promos.map((p) => `
    <div class="cfg-row">
      <div class="cfg-row-main">
        <b>${esc(p.title)}</b>
        <span class="cfg-tag">${esc(p.channel)}</span>
        <span class="cfg-tag">${esc(p.benefit || '见规则')}</span>
        ${cfgPill(p.status === 'active', '进行中', '已暂停')}
        ${cfgPill(!!p.kb_doc_id, '已同步', '未同步')}
        <span class="cfg-sub">${esc(p.start_at || '不限')} ~ ${esc(p.end_at || '不限')}</span>
      </div>
      ${rowActions(p.id, `<button type="button" data-act="sync" data-id="${p.id}">同步</button>`)}
    </div>`).join('') || '<div class="cfg-empty">还没有活动，点右上「新建活动」</div>';
  return `
    <div class="cfg-toolbar">
      <button type="button" class="btn primary cfg-btn" data-act="new">新建活动</button>
      <span class="cfg-hint">活动规则会进 FAQ 库，用户问「现在有什么优惠」时被检索到</span>
    </div>
    <div class="cfg-list">${rows}</div>
    ${CFG.editing && CFG.editing.kind === 'promos' ? formPromo() : ''}`;
}

function formPromo() {
  const p = CFG.editing.id ? CFG.data.promos.find((x) => x.id === CFG.editing.id) || {} : {status: 'active', channel: '全渠道'};
  return `
  <form class="cfg-form" data-form="promo">
    <div class="cfg-form-grid">
      ${field('活动名称', `<input name="title" class="field" value="${esc(p.title || '')}" required maxlength="255">`)}
      ${field('渠道', `<input name="channel" class="field" value="${esc(p.channel || '')}" maxlength="32">`)}
      ${field('优惠力度（一句话）', `<input name="benefit" class="field" placeholder="满 ${CFG.symbol}300 减 ${CFG.symbol}50" value="${esc(p.benefit || '')}" maxlength="255">`)}
      ${field('状态', `<select name="status" class="field">
        <option value="active"${p.status === 'active' ? ' selected' : ''}>进行中</option>
        <option value="paused"${p.status === 'paused' ? ' selected' : ''}>已暂停</option></select>`)}
      ${field('开始时间', `<input name="start_at" type="datetime-local" class="field" value="${esc(fmtDate(p.start_at))}">`)}
      ${field('结束时间', `<input name="end_at" type="datetime-local" class="field" value="${esc(fmtDate(p.end_at))}">`)}
    </div>
    ${field('完整规则（含例外条款）', `<textarea name="rule_text" class="field" rows="5">${esc(p.rule_text || '')}</textarea>`)}
    <div class="cfg-form-foot">
      <button type="submit" class="btn primary cfg-btn">保存</button>
      <button type="button" class="btn cfg-btn" data-act="cancel">取消</button>
    </div>
  </form>`;
}

/* ---------- FAQ ---------- */
/* 停用的问答会连知识库副本一起删（后端 toggle 里 unsync），所以别显示「未同步」——
   那会让人以为点一下「同步」就能把停用的条目再塞回检索里。 */
function viewFaqs() {
  const rows = CFG.data.faqs.map((f) => `
    <div class="cfg-row">
      <div class="cfg-row-main">
        <b>${esc(f.question)}</b>
        <span class="cfg-tag">${esc(f.scene)}</span>
        <span class="cfg-tag">${esc(f.category)}</span>
        ${cfgPill(f.enabled, '启用', '停用')}
        ${f.enabled ? cfgPill(!!f.kb_doc_id, '已同步', '未同步') : cfgPill(false, '', '已下线')}
        <span class="cfg-sub">${esc((f.keywords || []).join('、'))}</span>
      </div>
      ${rowActions(f.id, `<button type="button" data-act="toggle" data-id="${f.id}">${f.enabled ? '停用' : '启用'}</button>
        <button type="button" data-act="sync" data-id="${f.id}">同步</button>`)}
    </div>`).join('') || '<div class="cfg-empty">还没有问答，点右上「新建问答」</div>';
  return `
    <div class="cfg-toolbar">
      <button type="button" class="btn primary cfg-btn" data-act="new">新建问答</button>
      <button type="button" class="btn cfg-btn" data-act="sync-all">同步全部启用项</button>
    </div>
    <div class="cfg-list">${rows}</div>
    ${CFG.editing && CFG.editing.kind === 'faqs' ? formFaq() : ''}`;
}

function formFaq() {
  const f = CFG.editing.id ? CFG.data.faqs.find((x) => x.id === CFG.editing.id) || {} : {scene: '售前', category: '通用', enabled: true};
  return `
  <form class="cfg-form" data-form="faq">
    <div class="cfg-form-grid">
      ${field('问题', `<input name="question" class="field" value="${esc(f.question || '')}" required maxlength="255">`)}
      ${field('分类', `<input name="category" class="field" value="${esc(f.category || '')}" maxlength="64">`)}
      ${field('场景', `<select name="scene" class="field">
        ${['售前', '售中', '售后'].map((s) => `<option value="${s}"${f.scene === s ? ' selected' : ''}>${s}</option>`).join('')}
      </select>`)}
      ${field('关键词（逗号分隔）', `<input name="keywords" class="field" value="${esc((f.keywords || []).join('，'))}">`)}
    </div>
    ${field('标准答案', `<textarea name="answer" class="field" rows="4" required>${esc(f.answer || '')}</textarea>`)}
    <label class="cfg-check"><input type="checkbox" name="enabled"${f.enabled ? ' checked' : ''}> 启用（停用后不再同步、不参与检索）</label>
    <div class="cfg-form-foot">
      <button type="submit" class="btn primary cfg-btn">保存</button>
      <button type="button" class="btn cfg-btn" data-act="cancel">取消</button>
    </div>
  </form>`;
}

/* ---------- 跟单场景 ---------- */
function viewScenes() {
  const rows = CFG.data.scenes.map((s) => `
    <div class="cfg-row">
      <div class="cfg-row-main">
        <b>${esc(s.name)}</b>
        <span class="cfg-tag">${esc(s.code)}</span>
        <span class="cfg-tag">${esc(s.trigger_status || '不限状态')} · ${esc(s.time_field)} + ${s.delay_minutes} 分钟</span>
        ${cfgPill(s.enabled, '启用', '停用')}
      </div>
      <div class="cfg-row-act">
        <button type="button" data-act="edit" data-id="${s.id}">编辑</button>
        <button type="button" data-act="preview" data-id="${s.id}">预览话术</button>
      </div>
    </div>`).join('') || '<div class="cfg-empty">没有跟单场景</div>';
  return `
    <div class="cfg-toolbar">
      <button type="button" class="btn cfg-btn" data-act="run-dry">跑一轮（只看不发）</button>
      <button type="button" class="btn primary cfg-btn" data-act="run-real">立即发送一轮</button>
      <span class="cfg-hint">发送即写入客户会话，客户页可见；同一订单同一场景只发一次</span>
    </div>
    <div class="cfg-list">${rows}</div>
    ${CFG.editing && CFG.editing.kind === 'scenes' ? formScene() : ''}
    ${CFG.preview ? `<pre class="cfg-preview" id="cfgPreview">${esc(CFG.preview)}</pre>` : ''}
    ${CFG.runResult ? `<pre class="cfg-preview" id="cfgRun">${esc(CFG.runResult)}</pre>` : ''}`;
}

function formScene() {
  const s = CFG.editing.id ? CFG.data.scenes.find((x) => x.id === CFG.editing.id) || {} : {};
  return `
  <form class="cfg-form" data-form="scene">
    <div class="cfg-form-grid">
      ${field('场景名称', `<input name="name" class="field" value="${esc(s.name || '')}" required maxlength="64">`)}
      ${field('触发订单状态（逗号分隔）', `<input name="trigger_status" class="field" value="${esc(s.trigger_status || '')}" maxlength="64" placeholder="unpaid / paid / shipped / delivered">`)}
      ${field('计时字段', `<select name="time_field" class="field">
        ${['created_at', 'paid_at', 'shipped_at'].map((v) => `<option value="${v}"${s.time_field === v ? ' selected' : ''}>${v}</option>`).join('')}
      </select>`)}
      ${field('延迟（分钟）', `<input name="delay_minutes" type="number" min="0" max="43200" class="field" value="${s.delay_minutes ?? 0}">`)}
      ${field('静默时段', `<input name="quiet_hours" class="field" value="${esc(s.quiet_hours || '22:00-08:00')}" maxlength="32" placeholder="22:00-08:00">`)}
      ${field('每用户每日上限', `<input name="user_daily_cap" type="number" min="0" max="10" class="field" value="${s.user_daily_cap ?? 1}">`)}
    </div>
    ${field('话术模板（可用变量：{nickname} {product} {order_id} {amount} {carrier} {tracking_no} {eta}）',
      `<textarea name="template" class="field" rows="4" required>${esc(s.template || '')}</textarea>`)}
    <label class="cfg-check"><input type="checkbox" name="enabled"${s.enabled ? ' checked' : ''}> 启用该场景</label>
    <div class="cfg-form-foot">
      <button type="submit" class="btn primary cfg-btn">保存</button>
      <button type="button" class="btn cfg-btn" data-act="cancel">取消</button>
      ${CFG.editing.id ? `<button type="button" class="btn cfg-btn" data-act="preview" data-id="${CFG.editing.id}">用当前模板预览</button>` : ''}
    </div>
  </form>`;
}

/* ---------- 问答流 ---------- */
function viewFlows() {
  const rows = CFG.data.flows.map((f) => `
    <div class="cfg-row">
      <div class="cfg-row-main">
        <b>${esc(f.name)}</b>
        <span class="cfg-tag">${esc(f.code)}</span>
        <span class="cfg-tag">优先级 ${f.priority}</span>
        <span class="cfg-tag">${f.nodes.length} 节点 · 命中 ${f.hits} 次</span>
        ${cfgPill(f.enabled, '启用', '停用')}
        <span class="cfg-sub">触发词：${esc((f.trigger_keywords || []).join('、'))}</span>
      </div>
      <div class="cfg-row-act">
        <button type="button" data-act="edit" data-id="${f.id}">编辑</button>
        <button type="button" data-act="del" data-id="${f.id}" class="danger">删除</button>
      </div>
    </div>`).join('') || '<div class="cfg-empty">还没有问答流，点右上「新建流程」</div>';
  return `
    <div class="cfg-toolbar">
      <button type="button" class="btn primary cfg-btn" data-act="new">新建流程</button>
      <span class="cfg-hint">命中触发词后按固定话术作答，优先于大模型；「转人工/投诉」不走流程</span>
    </div>
    <div class="cfg-list">${rows}</div>
    ${CFG.editing && CFG.editing.kind === 'flows' ? formFlow() : ''}`;
}

function formFlow() {
  const f = CFG.editing.id ? CFG.data.flows.find((x) => x.id === CFG.editing.id) || {} : {priority: 0, enabled: true, nodes: []};
  if (!CFG.editing.nodesLoaded) {
    CFG.flowNodes = JSON.parse(JSON.stringify(f.nodes || []));
    CFG.editing.nodesLoaded = true;
  }
  return `
  <form class="cfg-form" data-form="flow">
    <div class="cfg-form-grid">
      ${field('流程编码', `<input name="code" class="field" value="${esc(f.code || '')}" required maxlength="32">`)}
      ${field('流程名称', `<input name="name" class="field" value="${esc(f.name || '')}" required maxlength="64">`)}
      ${field('触发词（逗号分隔）', `<input name="trigger_keywords" class="field" value="${esc((f.trigger_keywords || []).join('，'))}" placeholder="怎么退货，退货流程">`)}
      ${field('优先级（大者优先）', `<input name="priority" type="number" min="0" max="100" class="field" value="${f.priority ?? 0}">`)}
    </div>
    ${field('选项未命中时的兜底话术', `<textarea name="fallback_text" class="field" rows="2">${esc(f.fallback_text || '')}</textarea>`)}
    <div class="cfg-nodes">
      <div class="cfg-nodes-head"><b>话术节点</b><span class="cfg-hint">第一个节点为入口；ask 节点会等用户选择再往下走</span></div>
      <div id="flowNodeList">${CFG.flowNodes.map((n, i) => nodeCard(n, i)).join('') || '<div class="cfg-empty">还没有节点</div>'}</div>
      <button type="button" class="btn cfg-btn" data-act="add-node">添加节点</button>
    </div>
    <label class="cfg-check"><input type="checkbox" name="enabled"${f.enabled ? ' checked' : ''}> 启用该流程</label>
    <div class="cfg-form-foot">
      <button type="submit" class="btn primary cfg-btn">保存流程</button>
      <button type="button" class="btn cfg-btn" data-act="cancel">取消</button>
    </div>
    <div class="cfg-preview-box">
      <input class="field" id="flowTest" placeholder="试跑：输入一句用户消息，如「怎么退货」">
      <button type="button" class="btn cfg-btn" data-act="test-flow">试跑</button>
      <pre class="cfg-preview" id="flowTestOut" hidden></pre>
    </div>
  </form>`;
}

function nodeCard(n, i) {
  const ids = CFG.flowNodes.map((x) => x.id);
  const opts = (n.options || []).map((o, oi) => `
    <div class="cfg-opt">
      <input class="field" data-opt="label" data-node="${i}" data-opt-idx="${oi}" value="${esc(o.label || '')}" placeholder="选项文案">
      <select class="field" data-opt="next" data-node="${i}" data-opt-idx="${oi}">
        <option value="">结束后</option>
        ${ids.map((id) => `<option value="${esc(id)}"${o.next === id ? ' selected' : ''}>→ ${esc(id)}</option>`).join('')}
      </select>
      <button type="button" class="cfg-mini danger" data-act="del-opt" data-node="${i}" data-opt-idx="${oi}">×</button>
    </div>`).join('');
  return `
  <div class="cfg-node" data-node="${i}">
    <div class="cfg-node-head">
      <input class="field cfg-node-id" data-node="id" data-node-idx="${i}" value="${esc(n.id || '')}" placeholder="节点 id">
      <select class="field" data-node="type" data-node-idx="${i}">
        ${['say', 'ask', 'end'].map((t) => `<option value="${t}"${n.type === t ? ' selected' : ''}>${t}</option>`).join('')}
      </select>
      <button type="button" class="cfg-mini" data-act="up-node" data-node-idx="${i}" title="上移">↑</button>
      <button type="button" class="cfg-mini danger" data-act="del-node" data-node-idx="${i}" title="删除">×</button>
    </div>
    <textarea class="field" data-node="text" data-node-idx="${i}" rows="2" placeholder="说给用户的话">${esc(n.text || '')}</textarea>
    ${n.type === 'ask' ? `<div class="cfg-opts">${opts}
      <button type="button" class="cfg-mini" data-act="add-opt" data-node-idx="${i}">+ 选项</button>
      <span class="cfg-hint">用户回复选项文案或编号 A/B/C 都能命中；next 为空表示选完即结束</span></div>` : ''}
  </div>`;
}

/* ---------- 知识库 ---------- */
function viewKb() {
  const rows = CFG.data.kb.map((d) => `
    <div class="cfg-row">
      <div class="cfg-row-main">
        <b>${esc(d.title)}</b>
        <span class="cfg-tag">${esc(d.collection)}</span>
        <span class="cfg-tag">${d.chunk_count} 片段</span>
        <span class="cfg-tag">${esc(d.source)}</span>
        <span class="cfg-sub">${esc(d.created_at)}</span>
      </div>
      <div class="cfg-row-act"><button type="button" data-act="del-doc" data-id="${d.id}" class="danger">删除</button></div>
    </div>`).join('') || '<div class="cfg-empty">知识库还是空的</div>';
  return `
    <div class="cfg-toolbar">
      <input type="file" id="kbFile" accept=".txt,.md,.pdf,.docx">
      <select id="kbCol" class="field cfg-col">
        <option value="faq">FAQ 库</option>
        <option value="product">产品知识库</option>
        <option value="history">历史对话库</option>
      </select>
      <button type="button" class="btn primary cfg-btn" data-act="upload">上传并入库</button>
      <span class="cfg-hint">支持 txt / md / pdf / docx，单文件 ≤ 10MB</span>
    </div>
    <div class="cfg-list">${rows}</div>`;
}

/* ---------- 店铺信息（客户页顶栏：店名 / 评分 / 自营标签） ---------- */
/** 顶栏预览。星数用接口给的 stars，不在前端重新四舍五入——
    前后端各算一遍的话，4.5 这种半颗位置会给出不同结果（详见 app/core/shop.py）。 */
function shopPreview(s) {
  const name = String(s.name || '').trim() || '（未填写店铺名）';
  const hasRating = s.rating !== null && s.rating !== undefined;
  const filled = Math.min(5, Math.max(0, Math.round(Number(s.stars) || 0)));
  let meta = '';
  if (hasRating) meta = `<span class="s">${'★'.repeat(filled)}${'☆'.repeat(5 - filled)}</span> ${Number(s.rating).toFixed(1)}`;
  if (s.badge) meta += `${meta ? ' · ' : ''}${esc(s.badge)}`;
  return `
    <div class="cfg-brand">
      <div class="cfg-brand-logo">★</div>
      <div class="cfg-brand-body">
        <div class="cfg-brand-name">${esc(name)}</div>
        ${meta ? `<div class="cfg-brand-meta">${meta}</div>` : ''}
      </div>
    </div>`;
}

function viewShop() {
  const s = CFG.data.shop || {};
  const rating = (s.rating === null || s.rating === undefined) ? '' : Number(s.rating).toFixed(1);
  const d = s.defaults || {};
  const dRating = (d.rating === null || d.rating === undefined) ? '不显示' : Number(d.rating).toFixed(1);
  return `
    <div class="cfg-card">
      <h3>客户页顶栏预览</h3>
      ${shopPreview(s)}
      <p class="cfg-hint">访客在客户页头部看到的就是这块。保存后刷新客户页即生效，不用重启服务。</p>
      <h3>默认值（恢复默认后生效）</h3>
      <p><code>${esc(d.name || '')}</code> · 评分 <code>${esc(dRating)}</code> · 标签 <code>${esc(d.badge || '不显示')}</code>
         —— 来自 <code>.env</code> 的 SHOP_NAME / SHOP_RATING / SHOP_BADGE。</p>
    </div>
    <form class="cfg-form" data-form="shop">
      <div class="cfg-form-grid">
        ${field('店铺名', `<input name="name" class="field" value="${esc(s.name || '')}" required maxlength="64">`)}
        ${field('评分（0–5，留空不显示）', `<input name="rating" class="field" inputmode="decimal" placeholder="4.9" value="${esc(rating)}">`)}
        ${field('自营标签（留空不显示）', `<input name="badge" class="field" placeholder="官方自营" value="${esc(s.badge || '')}" maxlength="32">`)}
        ${field('计价币种（部署级，改 .env 重启生效）', `<input class="field" value="${esc(s.currency || '')} ${esc(s.symbol || '')}" readonly>`)}
      </div>
      <div class="cfg-form-foot">
        <button type="submit" class="btn primary cfg-btn">保存</button>
        <button type="button" class="btn cfg-btn" data-act="reset-shop">恢复默认</button>
        <span class="cfg-hint">${s.source === 'db' ? '当前使用配置中心保存的值' : '当前使用 .env 默认值'}</span>
      </div>
    </form>`;
}

/* ---------- 导出 ---------- */
function viewExport() {
  return `
    <div class="cfg-toolbar">
      <a class="btn primary cfg-btn" href="/cfg/export?fmt=text" download>下载文案包（txt）</a>
      <a class="btn cfg-btn" href="/cfg/export?fmt=json" download>下载结构化配置（json）</a>
    </div>
    <div class="cfg-card">
      <h3>文案包包含</h3>
      <p>商品参数与卖点、活动政策、常见问答、跟单话术、问答流全量内容，按分节排版，可直接粘进跨境店小蜜后台（独立站 / 平台店客服后台）的知识条目与话术模板。</p>
      <h3>话术变量</h3>
      <p><code>{nickname}</code> 客户昵称 · <code>{product}</code> 商品名 · <code>{order_id}</code> 订单号 ·
         <code>{amount}</code> 实付金额 · <code>{carrier}</code> 快递公司 · <code>{tracking_no}</code> 运单号 ·
         <code>{eta}</code> 预计送达。没赋值的变量会被清空，不会把占位符发给客户。</p>
      <h3>生效方式</h3>
      <p>商品 / 活动 / FAQ 需点「同步」才进知识库；跟单按场景条件由后台每 5 分钟扫一次；问答流保存即生效。</p>
    </div>`;
}

/* ---------- 表单提交 ---------- */
function collect(form, kind) {
  const d = new FormData(form);
  const v = (k) => String(d.get(k) || '').trim();
  const checked = (k) => form.querySelector(`[name="${k}"]`).checked;
  if (kind === 'product') {
    const assets = parseLines(v('media_assets')).map((line) => {
      const [caption, url] = line.split('|');
      return {type: 'image', caption: (caption || '').trim(), url: (url || '').trim()};
    });
    return {
      code: v('code'), name: v('name'), category: v('category'),
      price: Number(v('price') || 0), status: v('status'),
      specs: parseSpecs(v('specs')), selling_points: parseLines(v('selling_points')),
      media_assets: assets,
    };
  }
  if (kind === 'promo') {
    return {
      title: v('title'), channel: v('channel'), benefit: v('benefit'), rule_text: v('rule_text'),
      start_at: v('start_at').replace('T', ' '), end_at: v('end_at').replace('T', ' '), status: v('status'),
    };
  }
  if (kind === 'faq') {
    return {
      question: v('question'), answer: v('answer'), category: v('category') || '通用',
      scene: v('scene'), enabled: checked('enabled'),
      keywords: v('keywords').split(/[,，、]/).map((s) => s.trim()).filter(Boolean),
    };
  }
  if (kind === 'shop') {
    const rating = v('rating');
    return {name: v('name'), rating: rating === '' ? null : rating, badge: v('badge')};
  }
  if (kind === 'scene') {
    return {
      name: v('name'), trigger_status: v('trigger_status'), time_field: v('time_field'),
      delay_minutes: Number(v('delay_minutes') || 0), template: v('template'),
      quiet_hours: v('quiet_hours'), user_daily_cap: Number(v('user_daily_cap') || 0),
      enabled: checked('enabled'),
    };
  }
  return null;
}

async function submitForm(form, kind) {
  if (kind === 'flow') return submitFlow(form);
  if (kind === 'shop') return submitShop(form);
  const body = collect(form, kind);
  if (!body) return;
  const id = CFG.editing && CFG.editing.id;
  const url = {product: '/cfg/products', promo: '/cfg/promos', faq: '/cfg/faqs', scene: '/cfg/scenes'}[kind];
  try {
    if (id) await api(`${url}/${id}`, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    else await api(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    toast(id ? '已保存' : '已创建');
    CFG.editing = null;
    await switchCfgTab(CFG.tab);
  } catch (e) { toast('保存失败：' + e.message); }
}

async function submitShop(form) {
  const body = collect(form, 'shop');
  if (!body) return;
  try {
    CFG.data.shop = await api('/cfg/shop', {
      method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    });
    toast('店铺信息已保存');
    await switchCfgTab('shop');     // 重新拉一次，预览与「当前使用…」提示跟着更新
  } catch (e) { toast('保存失败：' + e.message); }
}

function collectFlowNodes() {
  const nodes = CFG.flowNodes;
  $$('#flowNodeList .cfg-node').forEach((card) => {
    const i = Number(card.dataset.node);
    const n = nodes[i];
    if (!n) return;
    const idEl = card.querySelector('[data-node="id"]');
    const typeEl = card.querySelector('[data-node="type"]');
    const textEl = card.querySelector('[data-node="text"]');
    if (idEl) n.id = idEl.value.trim();
    if (typeEl) n.type = typeEl.value;
    if (textEl) n.text = textEl.value;
    (n.options || []).forEach((o, oi) => {
      const label = card.querySelector(`[data-opt="label"][data-opt-idx="${oi}"]`);
      const next = card.querySelector(`[data-opt="next"][data-opt-idx="${oi}"]`);
      if (label) o.label = label.value.trim();
      if (next) o.next = next.value;
    });
  });
  return nodes;
}

/** 新增节点的 id：取「现存 id 里最大的序号 + 1」，不是数组长度 + 1。
    删过中间节点之后，长度+1 会和现存 id 撞车（n1,n2,n3 删掉 n2 再加一个就是 n3），
    保存时被后端「节点 id 必须唯一」挡回来，界面上还看不出是哪两个重了。 */
function nextNodeId() {
  const nums = (CFG.flowNodes || [])
    .map((n) => /^n(\d+)$/.exec((n.id || '').trim()))
    .filter(Boolean)
    .map((m) => Number(m[1]));
  return `n${(nums.length ? Math.max(...nums) : 0) + 1}`;
}

async function submitFlow(form) {
  collectFlowNodes();
  const d = new FormData(form);
  const nodes = CFG.flowNodes.map((n, i) => ({
    id: (n.id || `n${i + 1}`).trim(),
    type: n.type || 'say',
    text: (n.text || '').trim(),
    ...(n.type === 'ask' ? {options: (n.options || []).filter((o) => (o.label || '').trim())} : {}),
  }));
  const body = {
    code: String(d.get('code') || '').trim(),
    name: String(d.get('name') || '').trim(),
    trigger_keywords: String(d.get('trigger_keywords') || '').split(/[,，、]/).map((s) => s.trim()).filter(Boolean),
    priority: Number(d.get('priority') || 0),
    fallback_text: String(d.get('fallback_text') || '').trim(),
    enabled: form.querySelector('[name="enabled"]').checked,
    nodes,
  };
  const id = CFG.editing && CFG.editing.id;
  try {
    if (id) await api(`/cfg/flows/${id}`, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    else await api('/cfg/flows', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    toast(id ? '流程已保存' : '流程已创建');
    CFG.editing = null;
    await switchCfgTab('flows');
  } catch (e) { toast('保存失败：' + e.message); }
}

/* ---------- 事件 ---------- */
$('#btnCfg').onclick = () => openConfig();
$('#cfgClose').onclick = closeConfig;
$('#cfg').addEventListener('click', (e) => { if (e.target.id === 'cfg') closeConfig(); });
$('#cfgTabs').addEventListener('click', (e) => {
  const b = e.target.closest('button[data-tab]');
  if (b) switchCfgTab(b.dataset.tab);
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && !$('#cfg').hidden) closeConfig();
});

$('#cfgBody').addEventListener('submit', (e) => {
  const form = e.target.closest('form[data-form]');
  if (!form) return;
  e.preventDefault();
  submitForm(form, form.dataset.form);
});

$('#cfgBody').addEventListener('change', (e) => {
  // 节点类型切换：先收集已有输入，再重绘（ask 才有选项区）
  const type = e.target.closest('[data-node="type"]');
  if (!type) return;
  collectFlowNodes();
  const i = Number(type.dataset.nodeIdx);
  CFG.flowNodes[i].type = type.value;
  if (type.value === 'ask' && !CFG.flowNodes[i].options) CFG.flowNodes[i].options = [{label: '', next: ''}];
  const list = $('#flowNodeList');
  if (list) list.innerHTML = CFG.flowNodes.map((n, idx) => nodeCard(n, idx)).join('');
});

$('#cfgBody').addEventListener('click', async (e) => {
  const b = e.target.closest('[data-act]');
  if (!b) return;
  const act = b.dataset.act;
  const id = Number(b.dataset.id || 0);

  if (act === 'new') {
    CFG.flowNodes = [];
    await switchCfgTab(CFG.tab);       // 拉最新列表，同时清空 editing
    CFG.editing = {kind: CFG.tab, id: null, nodesLoaded: true};
    rerenderEditor();
    return;
  }
  if (act === 'cancel') { CFG.editing = null; rerenderEditor(); return; }
  if (act === 'reset-shop') {
    if (!confirm('恢复默认后，配置中心保存的店铺信息会被清掉（回到 .env 的值），确定继续？')) return;
    try {
      CFG.data.shop = await api('/cfg/shop', {method: 'DELETE'});
      toast('已恢复默认');
      await switchCfgTab('shop');
    } catch (err) { toast('恢复失败：' + err.message); }
    return;
  }
  if (act === 'edit') {
    CFG.editing = {kind: CFG.tab, id, nodesLoaded: false};
    CFG.flowNodes = [];
    rerenderEditor();
    return;
  }
  if (act === 'del') {
    if (!confirm('删除后不可恢复，确定删除？')) return;
    const url = {products: '/cfg/products', promos: '/cfg/promos', faqs: '/cfg/faqs', flows: '/cfg/flows'}[CFG.tab];
    try { await api(`${url}/${id}`, {method: 'DELETE'}); toast('已删除'); await switchCfgTab(CFG.tab); }
    catch (err) { toast('删除失败：' + err.message); }
    return;
  }
  if (act === 'sync') {
    const url = {products: `/cfg/products/${id}/sync`, promos: `/cfg/promos/${id}/sync`, faqs: `/cfg/faqs/${id}/sync`}[CFG.tab];
    if (!url) return;
    b.disabled = true;
    try { const r = await api(url, {method: 'POST'}); toast(`已同步（文档 ${r.kb_doc_id}）`); await switchCfgTab(CFG.tab); }
    catch (err) { toast('同步失败：' + err.message); b.disabled = false; }
    return;
  }
  if (act === 'sync-all') {
    const url = CFG.tab === 'products' ? '/cfg/products/sync' : '/cfg/faqs/sync';
    b.disabled = true;
    let done = 0, failed = 0, rounds = 0;
    try {
      /* 后端按批同步（每次最多 50 条，每条都要走一次 embedding）。这里循环到 remaining
         归零：单个请求不会跑几分钟被网关掐断，运营也能看到进度。
         两个退出条件防死循环：轮数上限；以及「这一批一条都没成功」时不再重试。 */
      for (;;) {
        const r = await api(url, {method: 'POST'});
        done += r.count || 0;
        failed += r.failed || 0;
        if (!r.remaining || !r.count || ++rounds >= 40) break;
        toast(`同步中… 已完成 ${done} 条，剩余约 ${r.remaining} 条`);
      }
      toast(failed ? `已同步 ${done} 条，${failed} 条失败` : `已同步 ${done} 条`);
      await switchCfgTab(CFG.tab);
    } catch (err) { toast('同步失败：' + err.message); b.disabled = false; }
    return;
  }
  if (act === 'toggle') {
    try { await api(`/cfg/faqs/${id}/toggle`, {method: 'POST'}); await switchCfgTab('faqs'); }
    catch (err) { toast('操作失败：' + err.message); }
    return;
  }
  if (act === 'preview') {
    const form = $('#cfgBody form[data-form="scene"]');
    const tpl = form ? form.querySelector('[name="template"]').value : '';
    const quiet = form ? form.querySelector('[name="quiet_hours"]').value : '';
    try {
      const r = await api(`/cfg/scenes/${id}/preview`, {method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({template: tpl, quiet_hours: quiet, order_id: ''})});
      CFG.preview = `【示例订单 ${r.order_id || '-'} / ${r.customer || '-'} / ${r.product || '-'}】\n${r.text}`;
      /* 只更新预览块，不整块重绘编辑器：重绘会用 CFG.data 里的旧值重建表单，
         运营改了模板还没保存，点一下「预览话术」输入框就被打回服务端旧值。 */
      const box = $('#cfgPreview');
      if (box) {
        box.textContent = CFG.preview;
      } else if (form) {
        form.insertAdjacentHTML('afterend', `<pre class="cfg-preview" id="cfgPreview">${esc(CFG.preview)}</pre>`);
      } else {
        rerenderEditor();
      }
      const el = $('#cfgPreview');
      if (el) el.scrollIntoView({behavior: 'smooth', block: 'center'});
    } catch (err) { toast('预览失败：' + err.message); }
    return;
  }
  if (act === 'run-dry' || act === 'run-real') {
    const dry = act === 'run-dry';
    if (!dry && !confirm('会真的往客户会话里发消息，确定？')) return;
    b.disabled = true;
    try {
      const r = await api('/cfg/followup/run', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({dry_run: dry})});
      CFG.runResult = r.count
        ? r.items.map((x) => `${x.status === 'sent' || x.status === 'dry_run' ? '✓' : '·'} ${x.scene} ${x.order_id} ${x.status}${x.reason ? '（' + x.reason + '）' : ''}${x.content ? '\n  ' + x.content : ''}`).join('\n')
        : '本轮没有命中任何订单（检查场景的触发状态与延迟）';
      rerenderEditor();
    } catch (err) { toast('执行失败：' + err.message); }
    b.disabled = false;
    return;
  }
  if (act === 'add-node') {
    collectFlowNodes();
    CFG.flowNodes.push({id: nextNodeId(), type: 'say', text: '', options: []});
    rerenderNodes();
    return;
  }
  if (act === 'del-node') {
    collectFlowNodes();
    CFG.flowNodes.splice(Number(b.dataset.nodeIdx), 1);
    rerenderNodes();
    return;
  }
  if (act === 'up-node') {
    collectFlowNodes();
    const i = Number(b.dataset.nodeIdx);
    if (i > 0) { const t = CFG.flowNodes[i - 1]; CFG.flowNodes[i - 1] = CFG.flowNodes[i]; CFG.flowNodes[i] = t; }
    rerenderNodes();
    return;
  }
  if (act === 'add-opt') {
    collectFlowNodes();
    const i = Number(b.dataset.nodeIdx);
    CFG.flowNodes[i].options = CFG.flowNodes[i].options || [];
    CFG.flowNodes[i].options.push({label: '', next: ''});
    rerenderNodes();
    return;
  }
  if (act === 'del-opt') {
    collectFlowNodes();
    CFG.flowNodes[Number(b.dataset.node)].options.splice(Number(b.dataset.optIdx), 1);
    rerenderNodes();
    return;
  }
  if (act === 'test-flow') {
    const fid = CFG.editing && CFG.editing.id;
    const text = $('#flowTest').value.trim();
    if (!fid) { toast('先保存流程再试跑'); return; }
    if (!text) { toast('输入一句用户消息'); return; }
    try {
      const r = await api(`/cfg/flows/${fid}/preview`, {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({text})});
      const out = $('#flowTestOut');
      out.hidden = false;
      out.textContent = r.matched ? r.answer : `未命中：${r.hint || r.answer || '触发词没对上'}`;
    } catch (err) { toast('试跑失败：' + err.message); }
    return;
  }
  if (act === 'upload') {
    const f = $('#kbFile').files[0];
    if (!f) { toast('请先选择文件'); return; }
    const fd = new FormData();
    fd.append('file', f);
    fd.append('collection', $('#kbCol').value);
    fd.append('title', f.name.replace(/\.[^.]+$/, ''));
    b.disabled = true;
    try {
      const r = await fetch('/knowledge/upload', {method: 'POST', credentials: 'same-origin',
        headers: {'X-Client': 'agent'}, body: fd});
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).message || r.status);
      const j = await r.json();
      toast(`已入库 ${j.chunk_count} 个片段`);
      await switchCfgTab('kb');
    } catch (err) { toast('上传失败：' + err.message); b.disabled = false; }
    return;
  }
  if (act === 'del-doc') {
    if (!confirm('删除该文档及其向量？')) return;
    try { await api(`/knowledge/documents/${id}`, {method: 'DELETE'}); toast('已删除'); await switchCfgTab('kb'); }
    catch (err) { toast('删除失败：' + err.message); }
  }
});

/* 只重绘编辑区，避免整页闪一下 */
function rerenderEditor() {
  const body = $('#cfgBody');
  const views = {products: viewProducts, promos: viewPromos, faqs: viewFaqs,
                 scenes: viewScenes, flows: viewFlows};
  const fn = views[CFG.tab];
  if (fn) body.innerHTML = fn();
  const form = body.querySelector('.cfg-form');
  if (form) form.scrollIntoView({behavior: 'smooth', block: 'nearest'});
}

function rerenderNodes() {
  const list = $('#flowNodeList');
  if (list) list.innerHTML = CFG.flowNodes.map((n, i) => nodeCard(n, i)).join('');
}
