// Texture/motor co-design page. Plain DOM, no external libraries.
// Layout: a guided five-step workflow (data → texture → texture range → motor → objective F); every step hands its
// Shown numbers carry at most three decimals; B errors are given in mT.
// result to the next one (save material → new case with it; finished cases → study; recommendation → material → case).
(function () {
  'use strict';
  const API = '/api/workbench/codesign/';
  const $ = id => document.getElementById(id);
  const esc = v => String(v === null || v === undefined ? '' : v).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const f = (v, d = 3) => (v === null || v === undefined || Number.isNaN(v)) ? '—' : Number(v).toFixed(d);
  const COLORS = ['#1f4e79', '#c0504d', '#4f8f3a', '#8064a2', '#d18a00', '#2c9fa6', '#7f7f7f'];
  const TABS = ['home', 'data', 'texture', 'scan', 'motor', 'design'];
  const STATUS = {prepared: '已准备', queued: '排队中', running: '求解中', completed: '完成', failed: '失败', interrupted: '中断', imported: '论文结果', validated: '已校验'};
  const STATUS_PILL = {completed: 'ok', imported: 'ok', validated: 'ok', failed: 'bad', interrupted: 'bad', running: 'run', queued: 'run', prepared: 'warn'};
  const FILLS = {keep: '保持模板材料（M-6）', vacuum: '不填充（基准）', library: 'AEDT 库材料', curve: '织构材料（只用轧向曲线）', curve2: '织构材料（轧向和横向曲线）'};
  const PREFS = {balanced: '均衡', torque: '高转矩优先', ripple: '低脉动优先', slot: '低槽谐波优先'};
  const METRICS = {T_avg: '平均转矩', rms_pct: '均方根脉动', slot1: '一阶槽谐波', slot2: '二阶槽谐波'};
  const RELATION = {fill_dominates: '填充占优', nofill_dominates: '不填充占优', trade_off: '互不支配'};
  const MACHINE = {case1: '算例一', case2: '算例二'};
  const PAGE = 30;
  const S = {status: null, materials: [], cases: [], studies: [], scan: null, lastEval: null, tab: 'home',
    selCases: new Set(), scanSel: new Set(), page: 0, pendingMaterials: null, pendingCases: null, gradeCurves: {}, timer: null, plan: null, compare: null};

  // ---------- helpers ----------
  async function api(path, body) {
    const opt = body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)};
    const r = await fetch(API + path, opt);
    let v;
    try { v = await r.json(); } catch (e) { throw Error('服务返回非 JSON（' + r.status + '）'); }
    if (!r.ok) throw Error((v && v.error) || ('请求失败 ' + r.status));
    return v;
  }
  function msg(id, text, cls) { const el = $(id); if (!el) return; el.className = 'msg ' + (cls || ''); el.textContent = text || ''; }
  function toast(text, cls) {
    const box = $('toast'); if (!box || !document.createElement) return;
    const d = document.createElement('div'); if (!d) return;
    d.className = cls || ''; d.textContent = text;
    if (box.appendChild) box.appendChild(d);
    setTimeout(() => { if (d.remove) d.remove(); }, 4500);
  }
  async function guard(id, fn, busyText) {
    try { msg(id, busyText || '处理中…', 'muted'); return await fn(); }
    catch (e) { msg(id, e.message, 'bad'); return null; }
  }
  const pill = (cls, text) => `<span class="pill ${cls}">${esc(text)}</span>`;
  const statusPill = st => pill(STATUS_PILL[st] || '', STATUS[st] || st || '—');
  function fillSelect(sel, items) {
    if (!sel) return;
    const cur = sel.value;
    sel.innerHTML = items.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join('');
    if (items.some(i => i[0] === cur)) sel.value = cur; else if (items.length) sel.value = items[0][0];
  }
  const each = (root, sel, fn) => { if (root && root.querySelectorAll) root.querySelectorAll(sel).forEach(fn); };
  const mT = (v, d = 2) => (v === null || v === undefined) ? '—' : f(v * 1000, d) + ' mT';
  const signed = (v, d = 2) => (v === null || v === undefined) ? '—' : (v > 0 ? '+' : '') + f(v, d);
  const r2 = v => v >= 0.9995 ? '> 0.999' : f(v, 3);
  const num = (v, d) => { const x = parseFloat(String(v).replace(/[^0-9.\-]/g, '')); return Number.isFinite(x) ? x : d; };
  const tag = x => String(Math.round(x * 100)).padStart(3, '0');

  // ---------- form memory (inputs marked data-keep) ----------
  const store = (() => { try { return window.localStorage; } catch (e) { return null; } })();
  function keepForms() {
    each(document, '[data-keep]', el => {
      const key = 'codesign.' + el.id;
      try {
        const v = store && store.getItem(key);
        if (v !== null && v !== undefined) { if (el.type === 'checkbox') el.checked = v === '1'; else el.value = v; }
      } catch (e) { /* storage unavailable */ }
      el.addEventListener('change', () => { try { store && store.setItem(key, el.type === 'checkbox' ? (el.checked ? '1' : '0') : el.value); } catch (e) { /* ignore */ } });
    });
  }

  // ---------- tiny SVG plot ----------
  function plot(svg, series, opt) {
    if (!svg) return;
    opt = opt || {};
    const W = svg.clientWidth || 800, H = svg.clientHeight || 290, L = 58, R = 14, T = 24, B = 38;
    const tx = x => opt.logx ? Math.log10(Math.max(x, 1e-9)) : x;
    const pts = series.flatMap(s => s.x.flatMap((x, i) => { const e = s.err ? (s.err[i] || 0) : 0; return [[tx(x), s.y[i] - e], [tx(x), s.y[i] + e]]; })).filter(p => Number.isFinite(p[0]) && Number.isFinite(p[1]));
    if (!pts.length) { svg.innerHTML = ''; return; }
    let [x0, x1] = opt.xr || [Math.min(...pts.map(p => p[0])), Math.max(...pts.map(p => p[0]))];
    let [y0, y1] = opt.yr || [Math.min(...pts.map(p => p[1])), Math.max(...pts.map(p => p[1]))];
    (opt.bands || []).forEach(b => { x0 = Math.min(x0, b[0]); x1 = Math.max(x1, b[1]); });
    if (x1 === x0) { x1 += 1; x0 -= 1; } if (y1 === y0) { y1 += 1; y0 -= 1; }
    const pad = (y1 - y0) * 0.06; if (!opt.yr) { y0 = opt.y0 !== undefined ? opt.y0 : y0 - pad; y1 += pad; }
    const X = x => L + (x - x0) / (x1 - x0) * (W - L - R), Y = y => H - B - (y - y0) / (y1 - y0) * (H - T - B);
    let s = `<rect x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="none" stroke="#cbd5e1"/>`;
    (opt.bands || []).forEach(b => { s += `<rect x="${X(b[0])}" y="${T}" width="${Math.max(0, X(b[1]) - X(b[0]))}" height="${H - T - B}" fill="#dcfce7" opacity="0.7"><title>${esc(b[2] || '')}</title></rect>`; });
    const nice = v => Math.abs(v) >= 100 ? v.toFixed(0) : +v.toPrecision(3);
    for (let i = 0; i <= 4; i++) {
      const yv = y0 + (y1 - y0) * i / 4;
      s += `<line x1="${L}" x2="${W - R}" y1="${Y(yv)}" y2="${Y(yv)}" stroke="#f1f5f9"/>`;
      s += `<text x="${L - 6}" y="${Y(yv) + 4}" font-size="11" text-anchor="end" fill="#475569">${nice(yv)}</text>`;
    }
    const xt = opt.logx ? Array.from({length: Math.floor(x1) - Math.ceil(x0) + 1}, (_, i) => Math.ceil(x0) + i) : [0, 1, 2, 3, 4].map(i => x0 + (x1 - x0) * i / 4);
    xt.forEach(xv => {
      const lab = opt.logx ? (xv >= 0 ? String(10 ** xv) : String(+(10 ** xv).toPrecision(1))) : nice(xv);
      s += `<line x1="${X(xv)}" x2="${X(xv)}" y1="${T}" y2="${H - B}" stroke="#f1f5f9"/><text x="${X(xv)}" y="${H - B + 15}" font-size="11" text-anchor="middle" fill="#475569">${lab}</text>`;
    });
    if (opt.xlabel) s += `<text x="${(L + W - R) / 2}" y="${H - 5}" font-size="12" text-anchor="middle">${esc(opt.xlabel)}</text>`;
    if (opt.ylabel) s += `<text x="14" y="${(T + H - B) / 2}" font-size="12" text-anchor="middle" transform="rotate(-90 14 ${(T + H - B) / 2})">${esc(opt.ylabel)}</text>`;
    let lx = L + 8;
    series.forEach((se, k) => {
      const c = se.color || COLORS[k % COLORS.length];
      const p = se.x.map((x, i) => [tx(x), se.y[i], i]).filter(q => Number.isFinite(q[0]) && Number.isFinite(q[1]));
      if (se.points) p.forEach(q => {
        const err = se.err ? se.err[q[2]] : 0;
        if (err) s += `<line x1="${X(q[0])}" x2="${X(q[0])}" y1="${Y(q[1] - err)}" y2="${Y(q[1] + err)}" stroke="${c}"/>`;
        const lab = (se.labels || [])[q[2]] || '';
        s += `<circle cx="${X(q[0])}" cy="${Y(q[1])}" r="${se.r || 4}" fill="${se.hollow ? '#fff' : c}" stroke="${c}" stroke-width="1.5"><title>${esc(lab)}</title></circle>`;
        if (se.tags && lab) s += `<text x="${X(q[0]) + 6}" y="${Y(q[1]) - 6}" font-size="11" fill="${c}" stroke="#fff" stroke-width="3" paint-order="stroke"${X(q[0]) > W - 80 ? ' text-anchor="end" dx="-12"' : ''}>${esc(lab)}</text>`;
      });
      else s += `<polyline fill="none" stroke="${c}" stroke-width="${se.width || 1.8}" ${se.dash ? 'stroke-dasharray="5 4"' : ''} points="${p.map(q => X(q[0]) + ',' + Y(q[1])).join(' ')}"/>`;
      if (se.name) { s += `<text x="${lx}" y="${T - 8}" font-size="12" fill="${c}">■ ${esc(se.name)}</text>`; lx += 36 + [...String(se.name)].reduce((n, ch) => n + (ch.charCodeAt(0) > 255 ? 12.5 : 7), 0); }
    });
    svg.innerHTML = s;
  }

  // ---------- navigation ----------
  function show(tab, push) {
    if (!TABS.includes(tab)) tab = 'home';
    S.tab = tab;
    each(document, '#steps button', b => b.classList.toggle('on', b.dataset.tab === tab));
    each(document, 'section.tab', x => x.classList.toggle('on', x.id === 'tab-' + tab));
    if (push !== false) { try { if (window.history && window.location.hash !== '#' + tab) window.history.replaceState(null, '', '#' + tab); } catch (e) { /* ignore */ } }
    if (tab === 'data') { loadSurrogates(); }
    if (tab === 'texture') { loadMaterials(); }
    if (tab === 'scan') loadRanges();
    if (tab === 'motor') { loadMaterials().then(renderMatPick); loadCases(); loadComparisons(); }
    if (tab === 'design') loadDesign();
    if (window.scrollTo) try { window.scrollTo(0, 0); } catch (e) { /* ignore */ }
  }
  each(document, '#steps button', b => { b.onclick = () => show(b.dataset.tab); });
  window.addEventListener && window.addEventListener('hashchange', () => show((window.location.hash || '').slice(1), false));
  document.addEventListener && document.addEventListener('click', e => {
    const t = e.target && e.target.closest ? e.target.closest('[data-go]') : null;
    if (t) { e.preventDefault(); show(t.dataset.go); }
  });

  // ---------- status, activity, workflow ----------
  async function loadStatus() {
    try {
      const s = await api('status'); S.status = s;
      renderStatus(s);
      return s;
    } catch (e) { $('homeData').textContent = '读取失败：' + e.message; return null; }
  }
  function busy(s) {
    const q = s.queue || {running: [], queued: []};
    return {q, training: s.training || 0, setup: (s.setup || {}).status === 'running', any: q.running.length + q.queued.length > 0 || (s.setup || {}).status === 'running'};
  }
  function renderStatus(s) {
    const b = busy(s);
    const act = $('activity');
    if (act) {
      const parts = [];
      if (b.q.running.length) parts.push(`求解中 ${b.q.running.length}`);
      if (b.q.queued.length) parts.push(`排队 ${b.q.queued.length}`);
      if (b.setup) parts.push('导入数据中');
      act.textContent = parts.length ? parts.join(' · ') : '后台空闲';
      act.className = parts.length ? 'busy' : '';
      act.onclick = () => show(b.setup ? 'data' : 'motor');
    }
    const steps = workflow(s);
    each(document, '#steps button', btn => {
      const st = steps.find(x => x.tab === btn.dataset.tab);
      btn.classList.toggle('done', !!(st && st.done)); btn.classList.toggle('todo', !!(st && st.todo));
    });
    steps.forEach(st => { const el = $('b-' + st.tab); if (el) el.textContent = st.badge || ''; });
    $('flow').innerHTML = steps.map((st, i) => `<div class="step ${st.done ? 'done' : st.todo ? 'todo' : ''}"><h3>${i + 1}. ${esc(st.title)}</h3><div class="st">${st.text}</div><button class="${st.next ? 'act' : 'sec'}" data-go="${st.tab}">${esc(st.action)}</button></div>`).join('');
    const lib = s.library.available ? `已导入（${(s.library.info || {}).n_orientations || ''} 晶粒，SHA ${s.library.sha256.slice(0, 12)}）` : '<span class="warn">未导入</span>';
    $('homeData').innerHTML = `<dl class="kv"><dt>晶粒响应库</dt><dd>${lib}</dd><dt>计算方式</dt><dd>${s.engines.map(e => e === 'generator' ? '精确生成器' : 'XGBoost 快速预测').join('、') || '<span class="warn">无</span>'}</dd>
      <dt>快速预测器</dt><dd>${s.surrogates} 个${s.active_surrogate ? '（当前 ' + esc(s.active_surrogate) + '）' : ''}</dd><dt>织构材料</dt><dd>${s.materials} 个</dd>
      <dt>电机算例</dt><dd>${s.cases} 个${Object.entries(s.cases_by_status || {}).map(([k, v]) => ` · ${STATUS[k] || k} ${v}`).join('')}</dd><dt>设计研究</dt><dd>${s.studies} 个</dd>
      <dt>饱和上限</dt><dd>J ≤ 1.960 T（Ms = 1.56×10⁶ A/m）</dd><dt>存储目录</dt><dd><code>${esc(s.storage)}</code></dd></dl>`;
    $('storageInfo').innerHTML = `存储目录 <code>${esc(s.storage)}</code>；参考曲线 SHA ${esc((s.reference.reference_sha256 || '').slice(0, 12))}。`;
    $('libInfo').innerHTML = s.library.available ? `${pill('ok', '已导入')} ${(s.library.info || {}).n_orientations || ''} 晶粒 · SHA ${esc(s.library.sha256.slice(0, 12))}<br><span class="muted">来源 <code title="${esc(s.library.source)}">${esc(String(s.library.source || '').split(/[\\/]/).slice(-2).join('/'))}</code></span>` : `${pill('warn', '未导入')} 导入后才能用精确生成器、训练预测器和做留出检验。`;
    renderMachines(s.machines);
    renderSetup(s.setup || {});
    const rl = $('revList'); if (rl) rl.innerHTML = (s.review_folders || []).map(p => `<option value="${esc(p)}">`).join('');
    if ($('revPath') && !$('revPath').value && (s.review_folders || []).length) $('revPath').value = s.review_folders[0];
    const lim = s.texture_limits || {};
    Object.entries(lim).forEach(([k, v]) => { const el = $('lim-' + k); if (el) el.textContent = `允许 ${v[0]}–${v[1]}`; });
    renderPresets(s);
    schedule(b.any ? 5000 : 30000);
  }
  function workflow(s) {
    const lib = s.library.available, sur = s.engines.includes('surrogate');
    const done = (s.cases_by_status || {}), solved = (done.completed || 0) + (done.imported || 0);
    const tpl = s.machines.filter(m => m.template_available).length;
    const q = s.queue || {running: [], queued: []};
    const steps = [
      {tab: 'data', title: '数据与模型', done: lib && sur && tpl === s.machines.length, badge: lib ? (sur ? '就绪' : '缺预测器') : '未导入',
        text: lib ? `晶粒库已导入；${sur ? 'XGBoost 预测器可用' : '<span class="warn">尚无快速预测器</span>'}；电机模板 ${tpl}/${s.machines.length}` : '先导入论文数据：晶粒响应库、XGBoost 预测器、模板和已求解算例。', action: lib ? '查看' : '导入论文数据'},
      {tab: 'texture', title: '织构设计', done: s.materials > 0, badge: s.materials ? s.materials + ' 个材料' : '',
        text: s.materials ? `已保存 ${s.materials} 个织构材料。` : '输入 q、θ0、s、Si，计算轧向/横向 B–H 曲线并保存为插片材料。', action: '设计织构'},
      {tab: 'scan', title: '织构范围', done: s.ranges > 0, badge: s.ranges ? s.ranges + ' 份推荐' : '',
        text: s.ranges ? `已保存 ${s.ranges} 份织构范围推荐。` : '按性能取向给出推荐的织构参数范围和帕累托前沿；也可扫描一批织构是否可信。', action: '推荐织构范围'},
      {tab: 'motor', title: '电机仿真', done: solved > 0, badge: q.running.length ? '求解中' : (q.queued.length ? `排队 ${q.queued.length}` : (s.cases ? s.cases + ' 个' : '')),
        text: `${s.cases} 个算例，已有结果 ${solved} 个${q.running.length ? '，<b>正在求解</b>' : ''}${q.queued.length ? `，排队 ${q.queued.length}` : ''}。`, action: '新建 / 查看算例'},
      {tab: 'design', title: '方案推荐', done: s.studies > 0, badge: s.studies ? s.studies + ' 个研究' : '',
        text: s.studies ? `已保存 ${s.studies} 个设计研究。` : '选择基准与候选算例，计算目标函数 F，判断是否填充并给出推荐织构。', action: '评价与推荐'}];
    const firstOpen = steps.findIndex(x => !x.done);
    if (firstOpen >= 0) { steps[firstOpen].next = true; if (firstOpen === 0) steps[0].todo = true; }
    return steps;
  }
  function schedule(ms) {
    if (S.timer) clearTimeout(S.timer);
    S.timer = setTimeout(async () => {
      const before = JSON.stringify((S.status || {}).queue || {});
      const s = await loadStatus();
      if (s && S.tab === 'motor' && (JSON.stringify(s.queue) !== before || s.queue.running.length)) { loadCases(); if (S.compare && !S.compare.done) openCompare(S.compare.id, false); }
      if (s && S.tab === 'data') loadSurrogates();
    }, ms);
  }

  // ---------- step 1: data ----------
  function renderSetup(st) {
    const btn = $('revImport');
    if (btn) btn.disabled = st.status === 'running';
    if (st.status === 'running') msg('revMsg', '导入中：' + (st.text || ''), 'warn');
    else if (st.status === 'failed') msg('revMsg', '导入失败：' + (st.error || ''), 'bad');
    else if (st.status === 'done') msg('revMsg', `导入完成（${st.review}）`, 'ok');
    const labels = {library: '晶粒响应库', surrogate: 'XGBoost 预测器', case2_template: '算例二模板', case1_template: '算例一模板', cases: 'Maxwell 算例'};
    const cls = {imported: 'ok', exists: '', missing: 'warn'}, word = {imported: '已导入', exists: '已存在', missing: '未找到'};
    $('revRows').innerHTML = (st.rows || []).length ? '<table><tr><th>项目</th><th>结果</th><th>说明</th></tr>' + st.rows.map(r => `<tr><td>${labels[r.item] || esc(r.item)}</td><td>${pill(cls[r.status] || '', word[r.status] || r.status)}</td><td>${esc(r.text)}${(r.skipped || []).length ? `<details><summary>跳过 ${r.skipped.length} 个</summary>${r.skipped.map(x => esc(x.name + '：' + x.reason)).join('<br>')}</details>` : ''}</td></tr>`).join('') + '</table>' : '';
  }
  $('revImport').onclick = () => guard('revMsg', async () => {
    const st = await api('setup/import-review', {path: $('revPath').value});
    renderSetup(st); schedule(1500);
  });
  async function loadSurrogates() {
    try {
      const list = await api('surrogates');
      if (!list.length) { $('surList').innerHTML = `${pill('warn', '没有预测器')} 用上方“一键导入”导入论文模型，或在下方训练。`; return; }
      $('surList').innerHTML = '<table><tr><th>编号</th><th>来源</th><th>测试 RMSE</th><th>与生成器核对</th><th></th></tr>' + list.map(m => {
        if (!m.kind) return `<tr><td>${m.id}</td><td colspan="3">${pill('run', '训练中')} ${esc((m.state || {}).status)}<pre>${esc((m.state || {}).progress_tail || '')}</pre></td><td></td></tr>`;
        const t = m.summary ? `${mT(m.summary.test_all.rmse16_T)} · R² ${r2(m.summary.test_all.R2)}` : '—';
        const c = m.check_against_generator ? `${mT(m.check_against_generator.rmse16_T)}（最大 ${mT(m.check_against_generator.max_abs_T)}）` : '—';
        return `<tr><td>${m.id}<br><span class="muted">${esc(m.name)}</span></td><td>${m.origin === 'trained' ? '平台训练' : '导入'}</td><td>${t}</td><td>${c}</td><td>${m.active ? pill('ok', '当前使用') : `<button class="sec" data-act="${m.id}">设为当前</button>`}</td></tr>`;
      }).join('') + '</table>';
      each($('surList'), 'button[data-act]', b => { b.onclick = () => guard('surMsg', async () => { await api('surrogates/' + b.dataset.act + '/activate', {}); msg('surMsg', '已切换', 'ok'); loadSurrogates(); loadStatus(); }); });
      if (list.some(m => !m.kind && (m.state || {}).status === 'training')) setTimeout(loadSurrogates, 8000);
    } catch (e) { $('surList').textContent = '读取失败：' + e.message; }
  }
  $('libImport').onclick = () => guard('libMsg', async () => { await api('library/import', {path: $('libPath').value}); msg('libMsg', '已导入并核对哈希', 'ok'); loadStatus(); });
  $('holdoutBtn').onclick = () => guard('holdout', async () => {
    msg('holdout', '计算中（约 1 分钟，结果会缓存）…', 'muted');
    const v = await api('holdout'); const s = v.summary;
    $('holdout').className = 'msg';
    $('holdout').innerHTML = `平均 rmse16 <b>${mT(s.mean_rmse16_T)}</b>（RD ${mT(s.RD_mean_T)}，TD ${mT(s.TD_mean_T)}），B800 最大误差 ${mT(s.max_abs_B800_error_T)}<table><tr><th>留出牌号</th><th>方向</th><th>rmse16 / mT</th><th>ΔB800 / mT</th><th>λ</th></tr>` + v.rows.map(r => `<tr><td>${r.grade}</td><td>${r.direction}</td><td class="n">${f(r.rmse16_T * 1000, 2)}</td><td class="n">${f(r.B800_error_T * 1000, 2)}</td><td class="n">${r.ridge_lambda}</td></tr>`).join('') + '</table>';
  });
  $('trStart').onclick = () => guard('surMsg', async () => {
    const cfg = {n_samples: +$('trN').value, n_jobs: +$('trJobs').value, whole_grade_holdout: $('trHold').value === '1'};
    const v = await api('surrogates/train', {config: cfg}); msg('surMsg', '已开始训练 ' + v.id + '（后台进行，可离开本页）', 'ok'); loadSurrogates();
  });
  $('surImport').onclick = () => guard('surMsg', async () => { const v = await api('surrogates/import', {path: $('surPath').value}); msg('surMsg', '已导入 ' + v.id, 'ok'); loadSurrogates(); loadStatus(); }, '导入并核对中（约 1 分钟）…');
  function renderMachines(ms) {
    $('machList').innerHTML = '<table><tr><th>电机</th><th>说明</th><th>模板</th><th>AEDT Python</th></tr>' + ms.map(m => `<tr><td>${MACHINE[m.id] || m.id}</td><td>${esc(m.label)}<br><span class="muted">${esc(m.note)}</span></td><td>${m.template_available ? pill('ok', '可用') : pill('bad', '缺少')}<br><code>${esc(m.template_path)}</code></td><td>${m.aedt_python_available ? pill('ok', '可用') : pill('warn', '不可用：可准备与导入，不能求解')}</td></tr>`).join('') + '</table>';
    machineChanged();
  }
  $('tplSet').onclick = () => guard('tplMsg', async () => { await api('machines/' + $('tplMachine').value + '/template', {path: $('tplPath').value, copy: true}); msg('tplMsg', '模板已登记', 'ok'); loadStatus(); });
  $('impRun').onclick = () => guard('impMsg', async () => {
    const v = await api('cases/import', {folder: $('impFolder').value, pattern: $('impPat').value.trim()});
    msg('impMsg', `导入 ${v.imported.length} 个；跳过 ${v.skipped.length} 个${v.skipped.length ? '（' + v.skipped.slice(0, 5).map(s => s.name + '：' + s.reason).join('；') + '）' : ''}`, 'ok'); loadStatus();
  });

  // ---------- step 2: texture ----------
  function texture() { return {q: +$('tq').value, theta0_deg: +$('tt').value, s_deg: +$('ts').value, Si_pct: +$('tsi').value}; }
  function setTexture(t) { $('tq').value = t.q; $('tt').value = t.theta0_deg; $('ts').value = t.s_deg; $('tsi').value = t.Si_pct; }
  function checkTexture() {
    const lim = (S.status || {}).texture_limits || {}, t = texture(), ids = {q: 'tq', theta0_deg: 'tt', s_deg: 'ts', Si_pct: 'tsi'};
    let ok = true;
    Object.entries(ids).forEach(([k, id]) => {
      const v = t[k], l = lim[k], bad = !Number.isFinite(v) || (l && (v < l[0] || v > l[1]));
      if ($(id).classList) $(id).classList.toggle('invalid', !!bad);
      if (bad) ok = false;
    });
    return ok;
  }
  const textureName = t => `T_q${tag(t.q)}_t${Math.round(t.theta0_deg * 10)}_s${Math.round(t.s_deg * 10)}`;
  function renderPresets(s) {
    const box = $('presets'); if (!box || box.dataset.ready) return;
    const items = Object.entries(s.reference.params).map(([g, p]) => [g, p, '参考牌号']).concat((s.texture_line || []).map(t => [t.name, t, '趋势线 q=' + t.q]));
    box.innerHTML = '<span class="lbl">载入：</span>' + items.map(([n, , tip], i) => `<button data-p="${i}" title="${esc(tip)}">${esc(n)}</button>`).join('');
    each(box, 'button[data-p]', b => { b.onclick = () => { const it = items[+b.dataset.p]; setTexture(it[1]); if (!$('mName').value || /^(T_|X\d|B\d)/.test($('mName').value)) $('mName').value = /^X\d/.test(it[0]) ? it[0] + '_q' + tag(it[1].q) : ''; evaluateTexture(); }; });
    box.dataset.ready = '1';
  }
  function trustHtml(v) {
    return `${pill(v.in_support ? 'ok' : 'bad', v.in_support ? '支持域内' : '超出支持域')} 支持距离 ${f(v.support_distance, 3)} &nbsp; ${pill(v.in_verified_B800 ? 'ok' : 'warn', v.in_verified_B800 ? 'B800 在已验证范围' : 'B800 超出已验证范围')} &nbsp; ${v.trusted ? '<b class="ok">可信</b>' : '<b class="warn">不在可信范围</b>'}<br>最近参考牌号 <b>${esc(v.nearest_grade)}</b>（标准化距离 ${f(v.nearest_grade_distance, 3)}）`;
  }
  async function gradeCurve(grade, engine) {
    const key = grade + '|' + engine;
    if (!S.gradeCurves[key]) S.gradeCurves[key] = await api('evaluate', {texture: S.status.reference.params[grade], engine});
    return S.gradeCurves[key];
  }
  async function evaluateTexture() {
    if (!checkTexture()) { msg('tMsg', '参数超出允许范围（红框）', 'bad'); return; }
    await guard('tMsg', async () => {
      const v = await api('evaluate', {texture: texture(), engine: $('tEngine').value || undefined}); S.lastEval = v;
      $('tResult').innerHTML = `<div class="${v.trusted ? 'good' : 'notice'}" style="margin-top:10px">轧向 B800 <b>${f(v.B800_RD_T)} T</b> · 横向 B800 <b>${f(v.B800_TD_T)} T</b> <span class="muted">（${v.engine === 'generator' ? '精确生成器' : 'XGBoost'}）</span><br>${trustHtml(v)}</div>`;
      const H = v.H_A_per_m.map(h => Math.max(h, 0.1));
      const series = [{name: '轧向 RD', x: H, y: v.B_T.RD, width: 2.2}, {name: '横向 TD', x: H, y: v.B_T.TD, width: 2.2}];
      if ($('tCompare').checked && S.status.reference.params[v.nearest_grade]) {
        try {
          const g = await gradeCurve(v.nearest_grade, v.engine);
          series.push({name: v.nearest_grade + ' RD', x: H, y: g.B_T.RD, dash: true, color: '#94a3b8'}, {name: v.nearest_grade + ' TD', x: H, y: g.B_T.TD, dash: true, color: '#cbd5e1'});
        } catch (e) { /* comparison is optional */ }
      }
      plot($('tPlot'), series, {logx: true, y0: 0, xlabel: 'H / (A/m)（对数坐标）', ylabel: 'B / T'});
      if (!$('mName').value) $('mName').placeholder = '自动：' + textureName(texture());
      msg('tMsg', '');
    }, '计算中…');
  }
  $('tEval').onclick = evaluateTexture;
  ['tq', 'tt', 'ts', 'tsi'].forEach(id => { const el = $(id); if (el && el.addEventListener) el.addEventListener('keydown', e => { if (e.key === 'Enter') evaluateTexture(); }); });
  $('mSave').onclick = () => guard('mMsg', async () => {
    if (!checkTexture()) throw Error('参数超出允许范围');
    const th = $('mThick').value, name = $('mName').value.trim() || textureName(texture());
    const v = await api('materials', {texture: texture(), name, engine: $('tEngine').value || undefined, thickness_mm: th ? +th : undefined});
    msg('mMsg', ''); $('mName').value = '';
    $('mNext').innerHTML = `<div class="good">材料 <b>${esc(v.name)}</b> 已保存（轧向 B800 ${f(v.B800_RD_T, 3)} T${v.trusted ? '，可信' : '，<span class="warn">不在可信范围</span>'}）。<br>下一步：<button class="act" id="mToCase">用它新建电机算例 →</button> <a href="${API}materials/${v.id}/files/material.amat">下载 .amat</a></div>`;
    $('mToCase').onclick = () => toMotor([v.id]);
    await loadMaterials(); loadStatus();
  });
  async function loadMaterials() {
    try {
      const list = await api('materials');
      S.materials = list.filter(m => m.kind).sort((a, b) => String(b.created_utc).localeCompare(String(a.created_utc)));
      $('matCount').textContent = S.materials.length ? `（${S.materials.length}）` : '';
      $('matList').innerHTML = !S.materials.length ? '还没有织构材料。计算出满意的曲线后点“保存材料”。' : '<table><tr><th>名称</th><th>q / θ0 / s / Si</th><th>B800 RD / TD (T)</th><th>可信</th><th>最近牌号</th><th>下载</th><th></th></tr>' + S.materials.map(m => {
        const t = m.texture;
        return `<tr><td>${esc(m.name)}<br><span class="muted">${esc((m.created_utc || '').slice(0, 16).replace('T', ' '))} · ${m.engine === 'generator' ? '生成器' : 'XGBoost'}</span></td><td>${+f(t.q)} / ${+f(t.theta0_deg)} / ${+f(t.s_deg)} / ${+f(t.Si_pct)}</td><td class="n">${f(m.B800_RD_T)} / ${f(m.B800_TD_T)}</td><td>${m.trusted ? pill('ok', '可信') : pill('warn', '否')} <span class="muted">${f(m.support_distance, 3)}</span></td><td>${esc(m.nearest_grade)}</td><td>${['material.amat', 'bh_RD.csv', 'bh_TD.csv', 'curves.csv'].map(n => `<a href="${API}materials/${m.id}/files/${n}">${n.replace('.csv', '')}</a>`).join(' ')}</td><td style="white-space:nowrap"><button class="sec" data-load="${m.id}">载入参数</button> <button class="sec" data-case="${m.id}">建算例 →</button></td></tr>`;
      }).join('') + '</table>';
      each($('matList'), '[data-load]', b => { b.onclick = () => { const m = S.materials.find(x => x.id === b.dataset.load); setTexture(m.texture); show('texture'); evaluateTexture(); }; });
      each($('matList'), '[data-case]', b => { b.onclick = () => toMotor([b.dataset.case]); });
    } catch (e) { $('matList').textContent = '读取失败：' + e.message; }
    return S.materials;
  }

  // ---------- step 3: trusted range scan ----------
  function scanModeChanged() { const g = $('scGridOpts'); if (g) g.style.display = $('scMode').value === 'grid' ? '' : 'none'; }
  $('scMode').onchange = scanModeChanged;
  $('scPresetLine').onclick = () => { $('scMode').value = 'line'; $('scQ0').value = 0.76; $('scQ1').value = 0.95; $('scN').value = 20; scanModeChanged(); runScan(); };
  $('scPresetGrid').onclick = () => { $('scMode').value = 'grid'; $('scQ0').value = 0.76; $('scQ1').value = 0.95; $('scN').value = 10; $('scT').value = '2,7,11'; $('scS').value = 6; scanModeChanged(); runScan(); };
  async function runScan() {
    await guard('scMsg', async () => {
      const q0 = +$('scQ0').value, q1 = +$('scQ1').value, n = Math.max(2, Math.min(200, +$('scN').value)), si = +$('scSi').value;
      let body;
      if ($('scMode').value === 'line') {
        const qs = Array.from({length: n}, (_, i) => +(q0 + (q1 - q0) * i / (n - 1)).toFixed(3));
        body = {textures: await api('texture-line?q=' + qs.join(',') + '&si=' + si)};
      } else {
        const [t0, t1, tn] = $('scT').value.split(',').map(Number);
        body = {grid: {q: {min: q0, max: q1, n}, theta0_deg: {min: t0, max: t1, n: tn || 5}, s_deg: +$('scS').value, Si_pct: si}};
      }
      const v = await api('scan', body); S.scan = v; S.scanSel = new Set();
      msg('scMsg', '');
      renderScan(); if (S.status) renderStatus(S.status);
    }, '扫描中…');
  }
  $('scRun').onclick = runScan;
  $('scOnlyTrusted').onchange = () => renderScan();
  function renderScan() {
    const v = S.scan; if (!v) return;
    $('scResultCard').style.display = '';
    const rows = v.rows, tr = rows.filter(r => r.trusted), un = rows.filter(r => !r.trusted);
    const qr = tr.length ? [Math.min(...tr.map(r => r.texture.q)), Math.max(...tr.map(r => r.texture.q))] : null;
    const br = tr.length ? [Math.min(...tr.map(r => r.B800_RD_T)), Math.max(...tr.map(r => r.B800_RD_T))] : null;
    const best = tr.length ? tr.reduce((a, b) => a.support_distance <= b.support_distance ? a : b) : null;
    $('scSummary').innerHTML = `<div class="${tr.length ? 'good' : 'notice'}">${v.n} 个织构 · 支持域内 ${v.n_in_support} · <b>可信 ${v.n_trusted}</b>（${v.engine === 'surrogate' ? 'XGBoost' : '精确生成器'}）` +
      (qr ? `<br>可信范围：q ${f(qr[0], 3)}–${f(qr[1], 3)}，轧向 B800 ${f(br[0], 3)}–${f(br[1], 3)} T。支持距离最小（预测最可信）的是 q=${f(best.texture.q, 3)}、θ0=${f(best.texture.theta0_deg, 2)}°、s=${f(best.texture.s_deg, 2)}°，最近牌号 ${esc(best.nearest_grade)}。 <button class="sec" id="scBest">在织构设计中打开</button>` : '<br>本次扫描没有可信织构，可放宽 q 范围或改用趋势线扫描。') + '</div>';
    if (best) $('scBest').onclick = () => openTexture(best.texture);
    plot($('scPlot'), [
      {name: '可信', points: true, x: tr.map(r => r.texture.q), y: tr.map(r => r.B800_RD_T), color: '#15803d', labels: tr.map(r => `q=${f(r.texture.q, 3)} θ0=${f(r.texture.theta0_deg, 2)} s=${f(r.texture.s_deg, 2)}`)},
      {name: '不可信', points: true, hollow: true, x: un.map(r => r.texture.q), y: un.map(r => r.B800_RD_T), color: '#b91c1c', labels: un.map(r => `q=${f(r.texture.q, 3)} θ0=${f(r.texture.theta0_deg, 2)} s=${f(r.texture.s_deg, 2)}`)},
    ], {xlabel: 'Goss 占比 q', ylabel: '轧向 B800 / T'});
    const shown = rows.map((r, i) => [r, i]).filter(([r]) => !$('scOnlyTrusted').checked || r.trusted).slice(0, 500);
    $('scTable').innerHTML = '<table><tr><th></th><th>q</th><th>θ0</th><th>s</th><th>Si</th><th>支持距离</th><th>B800 RD</th><th>B800 TD</th><th>可信</th><th>最近牌号</th><th></th></tr>' + shown.map(([r, i]) => `<tr class="${S.scanSel.has(i) ? 'sel' : ''}"><td><input type="checkbox" data-sc="${i}" ${S.scanSel.has(i) ? 'checked' : ''}></td><td>${f(r.texture.q, 3)}</td><td>${f(r.texture.theta0_deg, 2)}</td><td>${f(r.texture.s_deg, 2)}</td><td>${+f(r.texture.Si_pct)}</td><td class="n">${f(r.support_distance, 3)}</td><td class="n">${f(r.B800_RD_T)}</td><td class="n">${f(r.B800_TD_T)}</td><td>${r.trusted ? pill('ok', '可信') : ''}</td><td>${esc(r.nearest_grade)}</td><td><button class="link" data-open="${i}">打开</button></td></tr>`).join('') + '</table>';
    each($('scTable'), '[data-sc]', c => { c.onchange = () => { const i = +c.dataset.sc; if (c.checked) S.scanSel.add(i); else S.scanSel.delete(i); scanSelChanged(); }; });
    each($('scTable'), '[data-open]', b => { b.onclick = () => openTexture(rows[+b.dataset.open].texture); });
    scanSelChanged();
  }
  function scanSelChanged() { $('scSave').disabled = !S.scanSel.size; $('scSel').textContent = S.scanSel.size ? `已勾选 ${S.scanSel.size} 个` : ''; }
  function openTexture(t) { setTexture(t); $('mName').value = ''; show('texture'); evaluateTexture(); }
  $('scSave').onclick = () => guard('scSaveMsg', async () => {
    const made = [], failed = [];
    for (const i of S.scanSel) {
      const t = S.scan.rows[i].texture;
      try { made.push(await api('materials', {texture: t, name: textureName(t), engine: S.scan.engine})); }
      catch (e) { failed.push(textureName(t) + '：' + e.message); }
    }
    await loadMaterials(); loadStatus();
    $('scSaveMsg').className = 'msg';
    $('scSaveMsg').innerHTML = `已保存 ${made.length} 个材料${failed.length ? `，${failed.length} 个未保存（${esc(failed.slice(0, 3).join('；'))}）` : ''}。` + (made.length ? ` <button class="act" id="scToCase">用这些材料新建电机算例 →</button>` : '');
    if (made.length) $('scToCase').onclick = () => toMotor(made.map(m => m.id));
  }, '保存中…');

  // ---------- step 4: motor ----------
  function currentMachine() { return S.status ? S.status.machines.find(x => x.id === $('cMachine').value) : null; }
  function machineChanged() {
    const m = currentMachine(); if (!m) return;
    fillSelect($('cFill'), m.fills.map(k => [k, FILLS[k]]));
    if (S.pendingMaterials && m.fills.includes('curve') && $('cFill').value !== 'curve2') $('cFill').value = 'curve';
    fillSelect($('cLib'), m.library_materials.map(x => [x, x]));
    $('cPhWrap').style.display = m.id === 'case2' ? '' : 'none';
    if (S.formMachine !== m.id) {  // machine defaults only when the machine changes (keeps what the user typed)
      S.formMachine = m.id;
      $('cI').value = m.defaults.ipeak || ''; $('cCores').value = m.defaults.cores;
    }
    $('cI').placeholder = m.defaults.ipeak || '模板默认'; $('cNote').textContent = m.note || '';
    const problems = [];
    if (!m.template_available) problems.push(`缺少${MACHINE[m.id]}模板（<button class="link" data-go="data">去登记</button>）`);
    if (!m.aedt_python_available) problems.push('AEDT Python 不可用：可准备算例，但不能求解');
    $('mReady').className = 'msg ' + (problems.length ? 'warn' : 'ok');
    $('mReady').innerHTML = problems.length ? problems.join('；') : `${MACHINE[m.id]}模板与 AEDT 均可用。`;
    fillChanged();
  }
  function fillChanged() {
    const k = $('cFill').value;
    $('cLibWrap').style.display = k === 'library' ? '' : 'none';
    $('cMatWrap').style.display = k === 'curve' || k === 'curve2' ? '' : 'none';
    renderPreview();
  }
  function renderMatPick() {
    const box = $('cMatPick'); if (!box) return;
    const keep = new Set(S.pendingMaterials || [...document.querySelectorAll('.cMat')].filter(x => x.checked).map(x => x.value));
    box.innerHTML = S.materials.length ? S.materials.map(m => `<label><input type="checkbox" class="cMat" value="${m.id}" ${keep.has(m.id) ? 'checked' : ''}> ${esc(m.name)} <span class="muted">B800 ${f(m.B800_RD_T, 3)} T · ${esc(m.nearest_grade)}</span> ${m.trusted ? pill('ok', '可信') : ''}</label>`).join('') : '<span class="muted">还没有织构材料，请先在“织构设计”中保存。</span>';
    each(box, '.cMat', c => { c.onchange = renderPreview; });
    if (S.pendingMaterials) { S.pendingMaterials = null; }
    renderPreview(); renderComparePick();
  }
  $('cMatAll').onclick = () => { each($('cMatPick'), '.cMat', c => { c.checked = !!(S.materials.find(m => m.id === c.value) || {}).trusted; }); renderPreview(); };
  $('cMatNone').onclick = () => { each($('cMatPick'), '.cMat', c => { c.checked = false; }); renderPreview(); };
  function plannedCases() {
    const m = currentMachine(); if (!m) return [];
    const kind = $('cFill').value, I = $('cI').value.trim(), it = I ? '_' + I.replace(/[^0-9.]/g, '').replace('.', 'p') + 'A' : '';
    const base = $('cName').value.trim();
    const prefix = (m.id === 'case1' ? 'M1' : 'M2');
    let items;
    if (kind === 'curve' || kind === 'curve2') items = [...document.querySelectorAll('.cMat')].filter(x => x.checked).map(x => { const mat = S.materials.find(y => y.id === x.value) || {name: x.value}; return {fill: {kind, material_id: x.value}, label: mat.name + (kind === 'curve2' ? '_RDTD' : '')}; });
    else if (kind === 'library') items = [{fill: {kind, name: $('cLib').value}, label: $('cLib').value.split(' ').filter(w => /\d/.test(w))[0] || 'lib'}];
    else items = [{fill: {kind}, label: kind === 'vacuum' ? 'vacuum' : 'keep'}];
    const taken = new Set(S.cases.map(c => c.name));
    return items.map((x, i) => {
      let name = base ? (items.length > 1 ? `${base}_${i + 1}` : base) : `${prefix}_${x.label}${it}`.replace(/[^A-Za-z0-9_\-]/g, '_').slice(0, 56);
      let n = name, k = 2;
      while (taken.has(n)) n = `${name}_${k++}`;
      taken.add(n);
      return Object.assign(x, {name: n});
    });
  }
  function renderPreview() {
    const p = plannedCases(), b = $('cPrep');
    if (!p.length) { $('cPreview').textContent = '请至少选择一个织构材料。'; b.disabled = true; return; }
    b.disabled = false;
    const what = $('cDry').checked ? '只校验' : ($('cSubmit').checked ? '准备并提交求解' : '只准备');
    b.textContent = `新建 ${p.length} 个算例（${what}）`;
    $('cPreview').textContent = '算例名：' + p.map(x => x.name).join('、');
  }
  ['cI', 'cName', 'cPh', 'cSteps', 'cCyc', 'cLib'].forEach(id => { const el = $(id); if (el && el.addEventListener) el.addEventListener('input', renderPreview); });
  ['cSubmit', 'cDry'].forEach(id => { $(id).onchange = renderPreview; });
  $('cMachine').onchange = () => machineChanged();
  $('cFill').onchange = fillChanged;
  $('cPrep').onclick = () => guard('cMsg', async () => {
    const plan = plannedCases(), m = currentMachine(), done = [], failed = [];
    for (const p of plan) {
      const body = {machine: m.id, name: p.name, fill: p.fill, ipeak: $('cI').value.trim() || undefined,
        steps: +$('cSteps').value, cycles: +$('cCyc').value, cores: +$('cCores').value, dry_run: $('cDry').checked};
      if (m.id === 'case2') body.phase = $('cPh').value.trim();
      try {
        const v = await api('cases', body);
        if ($('cSubmit').checked || $('cDry').checked) await api('cases/' + v.id + '/submit', {});
        done.push(v.name);
      } catch (e) { failed.push(p.name + '：' + e.message); }
    }
    msg('cMsg', `${done.length ? '已新建 ' + done.join('、') + (($('cSubmit').checked || $('cDry').checked) ? '，已进入求解队列' : '（在下方列表中提交）') : ''}${failed.length ? '；未成功：' + failed.join('；') : ''}`, failed.length ? 'bad' : 'ok');
    if (done.length) { toast(`已新建 ${done.length} 个算例`, 'ok'); $('cName').value = ''; }
    await loadCases(); loadStatus();
  }, '新建中…');
  function toMotor(materialIds, machine) {
    S.pendingMaterials = materialIds;
    const ms = S.status ? S.status.machines : [];
    const cur = ms.find(m => m.id === (machine || $('cMachine').value));
    const ready = ms.find(m => m.template_available && m.fills.includes('curve'));
    $('cMachine').value = cur && cur.template_available ? cur.id : (ready || cur || {id: $('cMachine').value}).id;
    $('caseDetailCard').style.display = 'none';
    show('motor');
    machineChanged();
  }
  async function loadCases() {
    try {
      const [list, q] = await Promise.all([api('cases'), api('queue')]);
      S.cases = list.filter(c => c.kind).sort((a, b) => String((b.state || {}).queued_utc || b.created_utc || '').localeCompare(String((a.state || {}).queued_utc || a.created_utc || '')));
      renderQueue(q);
      const sts = [...new Set(S.cases.map(c => (c.state || {}).status))];
      fillSelect($('fStatus'), [['', '全部']].concat(sts.map(s => [s, STATUS[s] || s])));
      renderCases();
      renderPreview();
    } catch (e) { $('caseList').textContent = '读取失败：' + e.message; }
  }
  function renderQueue(q) {
    const name = id => (S.cases.find(c => c.id === id) || {name: id}).name;
    if (!q.running.length && !q.queued.length) { $('queueInfo').innerHTML = `<span class="muted">队列空闲。${q.blocked_reason ? '（' + esc(q.blocked_reason) + '）' : ''}</span>`; return; }
    const run = q.running.map(id => { const c = S.cases.find(x => x.id === id) || {state: {}}; const t0 = Date.parse((c.state || {}).started_utc || ''); const min = Number.isFinite(t0) ? ((Date.now() - t0) / 60000).toFixed(1) + ' 分钟' : ''; return `${pill('run', '求解中')} <b>${esc(name(id))}</b> <span class="muted">${min}</span> <button class="link" data-view="${id}">查看日志</button>`; });
    const qu = q.queued.map(id => `${pill('warn', '排队')} ${esc(name(id))} <button class="link" data-cancel="${id}">撤回</button>`);
    $('queueInfo').innerHTML = run.concat(qu).join('<br>') + (q.blocked_reason ? `<p class="warn">等待：${esc(q.blocked_reason)}</p>` : '') + '<p class="hint">算例按顺序逐个求解，每个求解单独打开一个新的 AEDT，不影响已打开的 AEDT 窗口。<button class="link" id="qRecover">检查队列</button></p>';
    each($('queueInfo'), '[data-view]', b => { b.onclick = () => viewCase(b.dataset.view); });
    each($('queueInfo'), '[data-cancel]', b => { b.onclick = () => guard('cMsg', async () => { await api('cases/' + b.dataset.cancel + '/cancel', {}); loadCases(); }); });
    if ($('qRecover')) $('qRecover').onclick = () => guard('cMsg', async () => { const v = await api('queue/recover', {}); msg('cMsg', `检查完成：标记中断 ${v.interrupted.length} 个`, 'ok'); loadCases(); });
  }
  function filteredCases() {
    const fm = $('fMachine').value, fo = $('fOrigin').value, fs = $('fStatus').value, ft = $('fText').value.trim().toLowerCase();
    return S.cases.filter(c => (!fm || c.machine === fm) && (!fo || c.origin === fo) && (!fs || (c.state || {}).status === fs) &&
      (!ft || (c.name + ' ' + (c.config.fill.name || '')).toLowerCase().includes(ft)));
  }
  function renderCases() {
    const rows = filteredCases(), pages = Math.max(1, Math.ceil(rows.length / PAGE));
    S.page = Math.min(S.page, pages - 1);
    $('caseCount').textContent = `（${rows.length} / ${S.cases.length}）`;
    const part = rows.slice(S.page * PAGE, S.page * PAGE + PAGE);
    $('caseList').innerHTML = !S.cases.length ? '还没有算例。用上方表单新建，或在“数据与模型”中一键导入论文结果。' : !rows.length ? '没有符合筛选条件的算例。' :
      '<table><tr><th><input type="checkbox" id="caseAll"></th><th>算例</th><th>电机</th><th>插片</th><th>电流</th><th>状态</th><th>末周期 T / rms / H18</th><th></th></tr>' + part.map(c => {
        const st = (c.state || {}).status, cy = c.metrics ? c.metrics.cycles : [], last = cy[cy.length - 1], flag = (c.state || {}).flagged_cycles || [];
        const can = !!c.metrics;
        const btns = [`<button class="sec" data-view="${c.id}">详情</button>`];
        if (st === 'prepared') btns.push(`<button class="act" data-submit="${c.id}">提交求解</button>`);
        if (st === 'queued') btns.push(`<button class="sec" data-cancel="${c.id}">撤回</button>`);
        return `<tr class="${S.selCases.has(c.id) ? 'sel' : ''}"><td>${can ? `<input type="checkbox" data-sel="${c.id}" ${S.selCases.has(c.id) ? 'checked' : ''}>` : ''}</td><td>${esc(c.name)}<br><span class="muted">${c.origin === 'imported' ? '论文结果' : '平台新建'}</span></td><td>${MACHINE[c.machine] || c.machine}</td><td>${esc(c.config.fill.name)}<br><span class="muted">${esc(FILLS[c.config.fill.kind] || c.config.fill.kind)}</span></td><td>${esc(c.config.ipeak || '模板')}</td><td>${statusPill(st)}${flag.length ? `<br><span class="warn">周期 ${flag.join('、')} 有离群点</span>` : ''}${(c.state || {}).error ? `<br><span class="bad">${esc(String(c.state.error).slice(0, 120))}</span>` : ''}</td><td class="n">${last ? `${f(last.T_avg)} / ${f(last.rms_pct, 2)}% / ${f(last.H18)}` : '—'}</td><td style="white-space:nowrap">${btns.join(' ')}</td></tr>`;
      }).join('') + '</table>';
    $('casePager').innerHTML = pages > 1 ? `<button class="sec" id="pgPrev" ${S.page ? '' : 'disabled'}>上一页</button><span class="muted">第 ${S.page + 1} / ${pages} 页</span><button class="sec" id="pgNext" ${S.page < pages - 1 ? '' : 'disabled'}>下一页</button>` : '';
    if ($('pgPrev')) { $('pgPrev').onclick = () => { S.page--; renderCases(); }; $('pgNext').onclick = () => { S.page++; renderCases(); }; }
    const L = $('caseList');
    each(L, '[data-view]', b => { b.onclick = () => viewCase(b.dataset.view); });
    each(L, '[data-submit]', b => { b.onclick = () => guard('cMsg', async () => { await api('cases/' + b.dataset.submit + '/submit', {}); msg('cMsg', '已提交，队列依次求解', 'ok'); loadCases(); loadStatus(); }); });
    each(L, '[data-cancel]', b => { b.onclick = () => guard('cMsg', async () => { await api('cases/' + b.dataset.cancel + '/cancel', {}); loadCases(); }); });
    each(L, '[data-sel]', c => { c.onchange = () => { if (c.checked) S.selCases.add(c.dataset.sel); else S.selCases.delete(c.dataset.sel); caseSelChanged(); }; });
    if ($('caseAll')) $('caseAll').onchange = () => { part.filter(c => c.metrics).forEach(c => { if ($('caseAll').checked) S.selCases.add(c.id); else S.selCases.delete(c.id); }); renderCases(); };
    caseSelChanged();
  }
  function caseSelChanged() {
    const sel = S.cases.filter(c => S.selCases.has(c.id)), machines = new Set(sel.map(c => c.machine)), loads = new Set(sel.map(c => c.config.ipeak || ''));
    const ok = sel.length && machines.size === 1 && loads.size === 1;
    $('caseToDesign').disabled = !ok;
    $('caseSel').textContent = !sel.length ? '勾选已完成的算例可直接做设计研究（同一电机、同一电流）。' : ok ? `已勾选 ${sel.length} 个（${MACHINE[[...machines][0]]}，${[...loads][0] || '模板电流'}）` : `已勾选 ${sel.length} 个，但电机或电流工况不一致`;
  }
  ['fMachine', 'fOrigin', 'fStatus'].forEach(id => { $(id).onchange = () => { S.page = 0; renderCases(); }; });
  if ($('fText').addEventListener) $('fText').addEventListener('input', () => { S.page = 0; renderCases(); });
  $('cRefresh').onclick = loadCases;
  $('caseToDesign').onclick = () => {
    const sel = S.cases.filter(c => S.selCases.has(c.id));
    S.pendingCases = {machine: sel[0].machine, load: sel[0].config.ipeak || '', ids: sel.map(c => c.id)};
    show('design');
  };
  async function viewCase(id) {
    const c = await api('cases/' + id + '?waveform=1');
    const cy = c.metrics ? c.metrics.cycles : [], st = (c.state || {}).status;
    const loss = c.metrics && c.metrics.loss_cycles ? Object.fromEntries(c.metrics.loss_cycles.map(l => [l.cycle, l])) : {};
    const cfg = c.config;
    let h = `<h2>${esc(c.name)} ${statusPill(st)} <button class="sec" id="cdClose" style="float:right">关闭</button></h2>`;
    h += `<dl class="kv"><dt>电机</dt><dd>${MACHINE[c.machine] || c.machine}</dd><dt>插片</dt><dd>${esc(FILLS[cfg.fill.kind] || cfg.fill.kind)}：${esc(cfg.fill.name)}</dd><dt>电流</dt><dd>${esc(cfg.ipeak || '模板')}${cfg.phase ? '，电流角 ' + esc(cfg.phase) : ''}</dd><dt>步数 / 周期</dt><dd>${cfg.steps || '—'} 步/周期 × ${cfg.cycles || '—'} 周期</dd>` +
      (c.metrics && c.metrics.insert_B800_RD_T ? `<dt>插片轧向 B800</dt><dd>${f(c.metrics.insert_B800_RD_T)} T</dd>` : '') + ((c.state || {}).wall_s ? `<dt>用时</dt><dd>${f(c.state.wall_s, 1)} s</dd>` : '') + '</dl>';
    if (c.metrics && c.metrics.loss_note) h += `<p class="muted">铁损：${esc(c.metrics.loss_note)}</p>`;
    h += cy.length ? '<h3>逐周期指标</h3><table><tr><th>周期</th><th>点数</th><th>平均转矩 N·m</th><th>rms 脉动</th><th>峰峰值</th><th>去离群峰峰值</th><th>离群点</th><th>H6</th><th>H12</th><th>H18</th><th>铁损均值 W</th></tr>' + cy.map(r => `<tr><td>${r.cycle}</td><td>${r.n}</td><td class="n">${f(r.T_avg)}</td><td class="n">${f(r.rms_pct, 2)}%</td><td class="n">${f(r.pp_pct, 1)}%</td><td class="n">${f(r.pp_clean_pct, 1)}%</td><td class="${r.outliers ? 'warn' : ''}">${r.outliers}</td><td class="n">${f(r.H6)}</td><td class="n">${f(r.H12)}</td><td class="n">${f(r.H18)}</td><td class="n">${loss[r.cycle] ? f(loss[r.cycle].P_core_W, 2) : '—'}</td></tr>`).join('') + '</table><p class="hint">铁损仅作参考：非线性未完全收敛时铁损不可靠；曲线材料不含铁损模型。</p>' : '';
    h += '<svg class="plot" id="wfPlot"></svg>';
    h += `<p>下载：${['reports/Torque Plots.csv', 'maxwell/CoreLoss.csv', 'metrics.json', 'run.log', 'insert_bh.csv'].map(n => `<a href="${API}cases/${id}/files/${n}">${n.split('/').pop()}</a>`).join(' · ')}</p>`;
    if (c.origin === 'platform' && ['failed', 'interrupted', 'completed', 'validated'].includes(st)) h += `<div class="row"><label>按相同设置新建<input id="cloneName" class="mid" value="${esc(c.name)}_2"></label><button class="act" id="cloneGo">新建并提交求解</button></div><div class="msg" id="cloneMsg"></div>`;
    if (c.log_tail) h += `<details ${['running', 'failed', 'interrupted'].includes(st) ? 'open' : ''}><summary>运行日志</summary><pre>${esc(c.log_tail)}</pre></details>`;
    $('caseDetailCard').style.display = '';
    $('caseDetail').innerHTML = h;
    $('cdClose').onclick = () => { $('caseDetailCard').style.display = 'none'; };
    if ($('cloneGo')) $('cloneGo').onclick = () => guard('cloneMsg', async () => { const v = await api('cases/' + id + '/clone', {name: $('cloneName').value.trim()}); await api('cases/' + v.id + '/submit', {}); msg('cloneMsg', '已新建并提交 ' + v.name, 'ok'); loadCases(); loadStatus(); });
    if (c.waveform) plot($('wfPlot'), [{name: '转矩', x: c.waveform.t_ms, y: c.waveform.T_Nm}], {xlabel: 't / ms', ylabel: 'T / (N·m)'});
    if ($('caseDetailCard').scrollIntoView) $('caseDetailCard').scrollIntoView({behavior: 'smooth'});
  }

  // ---------- step 5: design ----------
  const solvedFor = machine => S.cases.filter(c => c.metrics && c.machine === machine);
  async function loadDesign() {
    if (!S.cases.length) { try { S.cases = (await api('cases')).filter(c => c.kind); } catch (e) { /* shown below */ } }
    const p = S.pendingCases;
    if (p) $('dMachine').value = p.machine;
    const done = solvedFor($('dMachine').value);
    const counts = {};
    done.forEach(c => { const k = c.config.ipeak || ''; counts[k] = (counts[k] || 0) + 1; });
    const loads = Object.keys(counts).sort((a, b) => counts[b] - counts[a]);
    fillSelect($('dLoad'), loads.map(l => [l, `${l || '模板默认电流'}（${counts[l]} 个算例）`]));
    if (p) $('dLoad').value = p.load;
    if ($('dQ') && S.status && !$('dQ').dataset.touched) $('dQ').value = (S.status.texture_line || []).map(t => t.q).join(',') || $('dQ').value;
    renderDesignCases();
    loadStudies();
  }
  function renderDesignCases() {
    const p = S.pendingCases; S.pendingCases = null;
    const done = solvedFor($('dMachine').value).filter(c => (c.config.ipeak || '') === $('dLoad').value);
    const base = done.filter(c => c.config.fill.kind === 'vacuum'), cand = done.filter(c => c.config.fill.kind !== 'vacuum');
    // by default only cases solved with the same steps, cycles and B-H smoothing are compared with each other
    const proto = c => [c.config.steps, c.config.cycles, c.config.smooth_bh ? 1 : 0].join('|');
    const n = {}; cand.forEach(c => { if (base.some(b => proto(b) === proto(c))) n[proto(c)] = (n[proto(c)] || 0) + 1; });
    const main = Object.keys(n).sort((a, b) => n[b] - n[a])[0];
    const setting = c => `${c.config.steps || '—'} 步/周期 × ${c.config.cycles || '—'} 周期${c.config.smooth_bh ? '，平滑' : ''}`;
    const same = c => !main || proto(c) === main, pick = c => p ? p.ids.includes(c.id) : same(c);
    $('dBase').innerHTML = base.length ? base.map(c => `<label class="chk" style="display:flex"><input type="checkbox" class="dB" value="${c.id}" ${same(c) ? 'checked' : ''}> ${esc(c.name)} <span class="muted">${setting(c)}</span></label>`).join('') : '<span class="warn">该工况没有不填充算例：请先在“电机仿真”中新建一个“不填充（基准）”算例。</span>';
    $('dCand').innerHTML = cand.length ? '<table><tr><th>候选</th><th>回归</th><th>B800 T</th></tr>' + cand.map(c => {
      const b = c.metrics.insert_B800_RD_T;
      return `<tr><td><label class="chk"><input type="checkbox" class="dC" value="${c.id}" ${pick(c) ? 'checked' : ''}> ${esc(c.name)}</label><br><span class="muted">${esc(c.config.fill.name)} · ${setting(c)}</span></td><td><input type="checkbox" class="dR" value="${c.id}" ${b && b >= 1.7 && pick(c) && !['curve', 'curve2'].includes(c.config.fill.kind) ? 'checked' : ''}></td><td class="n">${f(b)}</td></tr>`;
    }).join('') + '</table>' : '该工况没有候选算例';
    $('dName').placeholder = `自动：${MACHINE[$('dMachine').value]} ${$('dLoad').value || '模板电流'} F`;
  }
  $('dMachine').onchange = loadDesign; $('dLoad').onchange = renderDesignCases;
  if ($('dQ').addEventListener) $('dQ').addEventListener('input', () => { $('dQ').dataset.touched = '1'; });
  $('dRun').onclick = () => guard('dMsg', async () => {
    const ids = cls => [...document.querySelectorAll('.' + cls)].filter(x => x.checked).map(x => x.value);
    const qs = $('dQ').value.split(',').map(s => s.trim()).filter(Boolean);
    const textures = qs.length ? await api('texture-line?q=' + qs.join(',')) : [];
    const name = $('dName').value.trim() || `${MACHINE[$('dMachine').value]} ${$('dLoad').value || '模板电流'} ${PREFS[$('dPref').value] || ''} ${new Date().toISOString().slice(0, 16).replace('T', ' ')}`;
    const v = await api('studies', {name, baseline: ids('dB'), candidates: ids('dC'), basis: ids('dR'), textures,
      engine: $('dEngine').value || undefined, preference: $('dPref').value || undefined, focus: +$('dFocus').value || undefined});
    msg('dMsg', '已保存研究：' + v.name, 'ok'); showStudy(v); loadStudies(); loadStatus();
  }, '计算目标函数中…');
  function showStudy(v) {
    const s = v.study; $('dResultCard').style.display = '';
    if (!s.objective) { showScoreStudy(v); return; }
    const o = s.objective, p = o.preference, tr = s.trusted_range, hy = s.hypothetical || [];
    const rec = s.recommendation && s.recommendation.most_trusted ? hy.find(r => r.name === s.recommendation.most_trusted) : null;
    let h = `<div class="${s.decision.fill ? 'hero' : 'notice'}"><div class="big">${esc(s.decision.statement)}</div>`;
    if (rec) {
      const t = rec.texture;
      h += `<div style="margin-top:8px">推荐织构 <b>${esc(rec.name)}</b>（可信、通过筛选的织构中支持距离最小），最近真实牌号 <b>${esc(rec.nearest_grade)}</b><br>
        q = ${f(t.q)}，θ0 = ${f(t.theta0_deg, 2)}°，s = ${f(t.s_deg, 2)}°，Si = ${+f(t.Si_pct)}% · 轧向 B800 ${f(rec.B800_RD_T)} T · 预计 F = ${f(rec.F[p])} ± ${f(rec.F_sigma[p])}${s.inherit ? `<br>${esc(s.inherit.statement)}` : ''}</div>
        <div class="row" style="margin-top:10px"><button class="act" id="recCase">保存为材料并新建电机验证算例 →</button><button class="sec" id="recOpen">在织构设计中查看曲线</button></div><div class="msg" id="recMsg"></div>`;
    }
    h += '</div>';
    if (tr) h += `<div class="notice">可信织构：支持距离 ≤ ${tr.support_max}，轧向 B800 ${f(tr.B800_RD_T[0])}–${f(tr.B800_RD_T[1])} T${tr.q_range ? `（q ${f(tr.q_range[0])}–${f(tr.q_range[1])}，${tr.textures.map(esc).join('、')}）` : '（无）'}；F 最高：${esc((s.recommendation || {}).best_score || '无')}。</div>`;
    if (s.protocol_note) h += `<div class="notice">${esc(s.protocol_note)}</div>`;
    h += `<p>不填充基准（${s.baseline.n_cycles} 个有效周期）：平均转矩 ${f(s.baseline.T_avg)} N·m，均方根脉动 ${f(s.baseline.rms_pct)}%，一阶槽谐波 ${f(s.baseline.slot1)} N·m，二阶槽谐波 ${f(s.baseline.slot2)} N·m。${esc(o.label)}取向的权重：${Object.keys(METRICS).map(k => `${METRICS[k]} ${f(o.weights[p][k])}`).join('，')}。</p>`;
    const rows = s.candidates.concat(hy);
    h += `<div class="scroll"><table><tr><th>方案</th><th>类型</th><th>B800 T</th>${Object.values(METRICS).map(m => `<th>${m}改善 %</th>`).join('')}${Object.entries(PREFS).map(([k, n]) => `<th>${k === p ? '★ ' : ''}F ${n}</th>`).join('')}<th>范围 / ±1σ</th><th>与不填充</th><th>筛选</th><th>可信</th></tr>` + rows.map(r => r.F ? `<tr class="${rec && r === rec ? 'sel' : ''}"><td>${esc(r.name)}${r.nearest_grade ? `<br><span class="muted">最近 ${esc(r.nearest_grade)}，支持距离 ${f(r.support_distance)}</span>` : ''}</td><td>${r.kind === 'solved' ? esc(r.fill.kind.startsWith('curve') ? '织构材料' : r.fill.name) : '取样织构（外推）'}</td><td class="n">${f(r.B800_RD_T)}</td>${Object.keys(METRICS).map(k => `<td class="n">${signed(r.delta[k])}</td>`).join('')}${Object.keys(PREFS).map(k => `<td class="n">${k === p ? '<b>' : ''}${f(r.F[k])}${k === p ? '</b>' : ''}</td>`).join('')}<td class="n">${r.F_sigma ? '±' + f(r.F_sigma[p]) : f(r.F_min[p]) + '–' + f(r.F_max[p])}</td><td>${RELATION[r.relation] || ''}</td><td>${r.passes ? '✓' : '<span class="bad">×</span>'}</td><td>${r.trusted ? '✓' : ''}</td></tr>` : `<tr><td>${esc(r.name)}</td><td colspan="14" class="bad">${esc(r.error)}</td></tr>`).join('') + '</table></div>';
    h += `<p><a href="${API}studies/${v.id}/table.csv">下载表格 CSV</a></p>`;
    $('dResult').innerHTML = h;
    if (rec) {
      $('recOpen').onclick = () => openTexture(rec.texture);
      $('recCase').onclick = () => guard('recMsg', async () => {
        await textureToMotor(rec.texture, `${rec.name}_q${tag(rec.texture.q)}`, rec.engine, s.machine);
        if (s.ipeak) { $('cI').value = s.ipeak; renderPreview(); }
      });
    }
    const so = s.candidates.filter(r => r.F && r.B800_RD_T);
    const series = [{name: '已求解', points: true, x: so.map(r => r.B800_RD_T), y: so.map(r => r.F[p]), labels: so.map(r => r.name)}];
    if (hy.length) series.push({name: '取样织构', points: true, hollow: true, tags: true, x: hy.map(r => r.B800_RD_T), y: hy.map(r => r.F[p]), err: hy.map(r => r.F_sigma[p]), labels: hy.map(r => r.name), color: '#4f8f3a'});
    plot($('dPlot'), series, {xlabel: '插片轧向 B800 / T', ylabel: `目标函数 F（${o.label}）`, bands: tr ? [[tr.B800_RD_T[0], tr.B800_RD_T[1], '可信 B800 范围']] : []});
    if ($('dResultCard').scrollIntoView) $('dResultCard').scrollIntoView({behavior: 'smooth'});
  }
  // studies saved before the objective function F was introduced: shown as saved, with their score S
  function showScoreStudy(v) {
    const s = v.study, rows = s.candidates.concat(s.hypothetical || []);
    $('dResult').innerHTML = `<div class="notice">这份研究保存于目标函数 F 启用之前，按当时的综合评分 S 显示；如需 F，请用相同算例重新运行。</div><div class="scroll"><table><tr><th>方案</th><th>B800 T</th><th>平均转矩</th><th>rms %</th><th>S</th><th>筛选</th></tr>` + rows.map(r => `<tr><td>${esc(r.name)}</td><td class="n">${f(r.B800_RD_T)}</td><td class="n">${f(r.T_avg)}</td><td class="n">${f(r.rms_pct)}</td><td class="n">${f(r.S)}</td><td>${r.passes ? '✓' : '×'}</td></tr>`).join('') + `</table></div><p><a href="${API}studies/${v.id}/table.csv">下载表格 CSV</a></p>`;
    plot($('dPlot'), [], {});
  }
  async function textureToMotor(texture, name, engine, machine) {
    let mat = S.materials.find(m => m.name === name) || (await loadMaterials()).find(m => m.name === name);
    if (!mat) mat = await api('materials', {texture, name, engine});
    await loadMaterials();
    toMotor([mat.id], machine);
  }
  async function loadStudies() {
    try {
      const list = (await api('studies')).sort((a, b) => String(b.created_utc).localeCompare(String(a.created_utc)));
      S.studies = list;
      $('studyList').innerHTML = !list.length ? '还没有保存的研究。' : '<table><tr><th>研究</th><th>电机 / 电流</th><th>方案 · 推荐织构</th><th></th></tr>' + list.map(m => `<tr><td>${esc(m.name)}<br><span class="muted">${esc((m.created_utc || '').slice(0, 16).replace('T', ' '))}</span></td><td>${MACHINE[m.machine] || m.machine} / ${esc(m.ipeak || '模板')}</td><td>${esc(m.decision ? (m.decision.fill ? '填充' : '不填充') : '—')} · ${esc((m.recommendation || {}).most_trusted || '—')}</td><td><button class="sec" data-study="${m.id}">打开</button></td></tr>`).join('') + '</table>';
      each($('studyList'), '[data-study]', b => { b.onclick = async () => showStudy(await api('studies/' + b.dataset.study)); });
      renderHomeRec(list);
    } catch (e) { $('studyList').textContent = '读取失败：' + e.message; }
  }
  function renderHomeRec(list) {
    const m = list[0];
    if (!m) return;
    $('homeRec').innerHTML = `<p><b>${esc(m.name)}</b>（${MACHINE[m.machine] || m.machine}，${esc(m.ipeak || '模板电流')}）</p><p>${m.decision ? esc(m.decision.statement) + '<br>' : ''}推荐织构：<b>${esc((m.recommendation || {}).most_trusted || '无')}</b></p><button class="sec" data-go="design">查看全部研究</button>`;
  }

  // ---------- recommended texture ranges and Pareto front ----------
  $('rgRun').onclick = () => guard('rgMsg', async () => {
    const v = await api('ranges', {focus: +$('rgFocus').value || undefined, engine: $('rgEngine').value || undefined, generations: $('rgFront').checked ? 200 : 0});
    msg('rgMsg', ''); showRange(v); loadRanges(); loadStatus();
  }, '计算中（首次由关联模型计算样本约需几分钟，之后约 1 分钟）…');
  function showRange(v) {
    const r = v.result, span = (x, d) => `${f(x[0], d)}–${f(x[1], d)}`;
    $('rgResult').innerHTML = `<p class="muted">从 ${r.config.n_samples} 组可信织构（支持距离 ≤ ${r.support_max}，曲线由${r.engine === 'surrogate' ? ' XGBoost 快速预测器' : '关联模型'}给出）中取目标函数 F 最高的 ${f(100 * r.top_share, 0)}%，各参数取其 5%–95% 分位；侧重指标的重要度为 ${r.config.focus}，其余为 1。</p>
      <div class="scroll"><table><tr><th>性能取向</th><th>权重（轧向 B800 / 两向差 / 可信度）</th><th>q</th><th>θ0 °</th><th>s °</th><th>轧向 B800 T</th><th>轧向−横向 T</th><th>最近真实牌号</th><th></th></tr>` + r.ranges.map((x, i) => `<tr><td><b>${esc(x.label)}</b></td><td>${['B800_RD', 'dB', 'credibility'].map(k => f(x.weights[k])).join(' / ')}</td><td>${span(x.q, 2)}</td><td>${span(x.theta0_deg, 1)}</td><td>${span(x.s_deg, 1)}</td><td>${span(x.B800_RD_T)}</td><td>${span(x.dB_T)}</td><td>${esc(x.nearest_grade)} <span class="muted">${f(100 * x.nearest_grade_share, 0)}%</span></td><td><button class="sec" data-rg="${i}">送去电机验证 →</button></td></tr>`).join('') + `</table></div><p><a href="${API}ranges/${v.id}/ranges.csv">下载范围 CSV</a>${r.front ? ` · <a href="${API}ranges/${v.id}/front.csv">下载前沿 CSV</a>（${r.front.length} 个解）` : ''}</p>`;
    each($('rgResult'), '[data-rg]', b => { b.onclick = () => guard('rgMsg', async () => { const t = r.ranges[+b.dataset.rg].best.texture; await textureToMotor(t, textureName(t), undefined); msg('rgMsg', ''); }, '保存为材料…'); });
    const series = [{name: '可信织构样本', points: true, r: 1.2, color: '#cbd5e1', x: r.samples.B800_RD_T, y: r.samples.dB_T}];
    if (r.front) series.push({name: '帕累托前沿', points: true, r: 2.5, color: '#1f4e79', x: r.front.map(p => p.B800_RD_T), y: r.front.map(p => p.dB_T), labels: r.front.map(p => `q=${f(p.texture.q)} θ0=${f(p.texture.theta0_deg, 2)} s=${f(p.texture.s_deg, 2)} 可信度 ${f(p.credibility)}`)});
    series.push({name: '宝钢牌号', points: true, tags: true, color: '#c0504d', x: r.grades.map(g => g.B800_RD_T), y: r.grades.map(g => g.dB_T), labels: r.grades.map(g => g.name)});
    $('rgPlot').style.display = '';
    plot($('rgPlot'), series, {xlabel: '轧向 B800 / T', ylabel: '轧向与横向 B800 之差 / T'});
  }
  async function loadRanges() {
    try {
      const list = (await api('ranges')).sort((a, b) => String(b.created_utc).localeCompare(String(a.created_utc)));
      fillSelect($('rgList'), list.map(m => [m.id, `${(m.created_utc || '').slice(0, 16).replace('T', ' ')}，重要度 ${m.config.focus}`]));
      $('rgOpen').disabled = !list.length;
    } catch (e) { msg('rgMsg', '读取失败：' + e.message, 'bad'); }
  }
  $('rgOpen').onclick = () => guard('rgMsg', async () => { showRange(await api('ranges/' + $('rgList').value)); msg('rgMsg', ''); });

  // ---------- one-click comparisons ----------
  const compareMachine = () => S.status ? S.status.machines.find(x => x.id === $('pMachine').value) : null;
  function compareMachineChanged() {
    const m = compareMachine(); if (!m) return;
    $('pLoads').value = m.id === 'case1' ? '5A, 15A, 20A' : '4.9707A, 14.9121A';
    renderComparePick();
  }
  function renderComparePick() {
    const m = compareMachine(), four = $('pKind').value !== 'grades'; if (!m) return;
    $('pFour').style.display = four ? '' : 'none'; $('pGrades').style.display = four ? 'none' : '';
    fillSelect($('pMat'), S.materials.map(x => [x.id, `${x.name}（${x.nearest_grade}）`]));
    $('pPick').innerHTML = m.library_materials.filter(x => !/^M350/.test(x)).map(x => `<label><input type="checkbox" class="pL" value="${esc(x)}"> ${esc(x)} <span class="muted">目录牌号</span></label>`).join('') + S.materials.map(x => `<label><input type="checkbox" class="pM" value="${x.id}"> ${esc(x.name)} <span class="muted">织构材料 · ${esc(x.nearest_grade)}</span></label>`).join('');
    clearPlan();
  }
  function clearPlan() { S.plan = null; $('pPlanResult').innerHTML = ''; $('pStart').style.display = 'none'; }
  function compareRequest() {
    const ids = cls => [...document.querySelectorAll('.' + cls)].filter(x => x.checked).map(x => x.value);
    const body = {kind: $('pKind').value === 'grades' ? 'grades' : 'four_groups', machine: $('pMachine').value, loads: $('pLoads').value.split(/[,，]/).map(x => x.trim()).filter(Boolean)};
    if (body.kind === 'grades') Object.assign(body, {library: ids('pL'), materials: ids('pM'), two_curves: $('pTwo').checked});
    else { if (!$('pMat').value) throw Error('请先在“织构设计”中保存一个织构材料'); body.material_id = $('pMat').value; }
    return body;
  }
  ['pKind'].forEach(id => { $(id).onchange = renderComparePick; });
  $('pMachine').onchange = compareMachineChanged;
  ['pMat', 'pLoads', 'pPick', 'pTwo'].forEach(id => { $(id).onchange = clearPlan; });
  $('pPlan').onclick = () => guard('pMsg', async () => {
    const body = compareRequest(), v = await api('compare/plan', body); S.plan = {body, n: v.n_new};
    const word = {reuse: ['ok', '用已有结果'], pending: ['run', '已在计算'], new: ['warn', '需要新算']};
    $('pPlanResult').innerHTML = '<table><tr><th>组</th><th>电流 A</th><th>状态</th><th>算例</th><th>预计用时 h</th></tr>' + v.items.map(i => `<tr><td>${esc(i.group)}</td><td class="n">${+f(i.load_A)}</td><td>${pill(...word[i.status])}</td><td>${i.case_names.map(esc).join('<br>') || '—'}</td><td class="n">${i.status === 'new' ? f(i.hours, 2) : '—'}</td></tr>`).join('') + '</table>';
    $('pStart').style.display = '';
    $('pStart').textContent = v.n_new ? `确认并开始：新算 ${v.n_new} 个，预计 ${f(v.hours, 1)} 小时` : '全部已有结果，直接汇总';
    msg('pMsg', '');
  }, '核对已有算例…');
  $('pStart').onclick = () => guard('pMsg', async () => {
    if (!S.plan) throw Error('请先查看计划');
    const v = await api('compare', Object.assign({confirm_new: S.plan.n}, S.plan.body));
    clearPlan(); msg('pMsg', v.done ? '' : '已加入求解队列，算完后自动更新', 'ok'); showCompare(v); loadComparisons(); loadCases(); loadStatus();
  }, '提交中…');
  async function openCompare(id, scroll) {
    try { showCompare(await api('compare/' + id), scroll); } catch (e) { msg('pMsg', '读取失败：' + e.message, 'bad'); }
  }
  function showCompare(v) {
    S.compare = v; $('pResult').style.display = '';
    const left = v.rows.filter(r => !r.n_cycles).length;
    $('pTable').innerHTML = `<h3>${esc(v.name)}</h3>${v.failed.length ? `<div class="notice">求解失败：${v.failed.map(esc).join('、')}；可在下方算例列表中按相同设置重算。</div>` : left ? `<p>还有 ${left} 组在计算。</p>` : ''}<div class="scroll"><table><tr><th>组</th><th>电流 A</th><th>平均转矩 N·m</th><th>均方根脉动 %</th><th>一阶槽谐波 N·m</th><th>二阶槽谐波 N·m</th>${Object.values(PREFS).map(n => `<th>F ${n}</th>`).join('')}<th>与不填充</th></tr>` + v.rows.map(r => `<tr><td>${esc(r.group)}${r.n_cycles ? '' : ` ${r.states.map(statusPill).join('')}`}</td><td class="n">${+f(r.load_A)}</td><td class="n">${f(r.T_avg)}</td><td class="n">${f(r.rms_pct)}</td><td class="n">${f(r.slot1)}</td><td class="n">${f(r.slot2)}</td>${Object.keys(PREFS).map(k => `<td class="n">${r.F ? f(r.F[k]) : '—'}</td>`).join('')}<td>${RELATION[r.relation] || (r.fill.kind === 'vacuum' ? '基准' : '—')}</td></tr>`).join('') + `</table></div><p><a href="${API}compare/${v.id}/table.csv">下载表格 CSV</a></p>`;
    const groups = [...new Set(v.rows.filter(r => r.F).map(r => r.group))];
    plot($('pPlot'), groups.map(g => { const x = v.rows.filter(r => r.group === g && r.F); return {name: g, points: true, x: x.map(r => r.load_A), y: x.map(r => r.F.balanced), labels: x.map(r => g + ' F=' + f(r.F.balanced))}; }), {xlabel: '电流峰值 / A', ylabel: '目标函数 F（均衡）'});
  }
  async function loadComparisons() {
    try {
      const list = (await api('compare')).sort((a, b) => String(b.created_utc).localeCompare(String(a.created_utc)));
      fillSelect($('pList'), list.map(m => [m.id, `${m.name}（${MACHINE[m.machine]}）`])); $('pOpen').disabled = !list.length;
    } catch (e) { msg('pMsg', '读取失败：' + e.message, 'bad'); }
  }
  $('pOpen').onclick = () => openCompare($('pList').value);

  // ---------- start ----------
  keepForms();
  scanModeChanged();
  show(((window.location || {}).hash || '').slice(1) || 'home', false);
  loadStatus().then(s => { if (s) { loadSurrogates(); loadMaterials(); loadStudies(); compareMachineChanged(); } });
})();
