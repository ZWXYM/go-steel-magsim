// Texture/motor co-design page. Plain DOM, no external libraries.
(function () {
  'use strict';
  const API = '/api/workbench/codesign/';
  const $ = id => document.getElementById(id);
  const esc = v => String(v === null || v === undefined ? '' : v).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const f = (v, d = 4) => (v === null || v === undefined || Number.isNaN(v)) ? '—' : Number(v).toFixed(d);
  const COLORS = ['#1f4e79', '#c0504d', '#4f8f3a', '#8064a2', '#d18a00', '#2c9fa6', '#7f7f7f'];
  const state = {status: null, materials: [], cases: [], lastEval: null};

  async function api(path, body) {
    const opt = body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)};
    const r = await fetch(API + path, opt);
    let v;
    try { v = await r.json(); } catch (e) { throw Error('服务返回非 JSON（' + r.status + '）'); }
    if (!r.ok) throw Error(v.error || ('请求失败 ' + r.status));
    return v;
  }
  function msg(id, text, cls) { const el = $(id); el.className = 'msg ' + (cls || ''); el.textContent = text || ''; }
  async function guard(id, fn) {
    try { msg(id, '处理中…', 'muted'); const v = await fn(); return v; }
    catch (e) { msg(id, e.message, 'bad'); return null; }
  }
  function pill(ok, yes, no) { return `<span class="pill ${ok ? 'ok' : 'bad'}">${ok ? yes : no}</span>`; }

  // ---------- tiny SVG plot ----------
  function plot(svg, series, opt) {
    opt = opt || {};
    const W = svg.clientWidth || 800, H = svg.clientHeight || 280, L = 58, R = 14, T = 14, B = 38;
    const pts = series.flatMap(s => s.x.map((x, i) => [opt.logx ? Math.log10(Math.max(x, 1e-9)) : x, s.y[i]])).filter(p => Number.isFinite(p[0]) && Number.isFinite(p[1]));
    if (!pts.length) { svg.innerHTML = ''; return; }
    let [x0, x1] = opt.xr || [Math.min(...pts.map(p => p[0])), Math.max(...pts.map(p => p[0]))];
    let [y0, y1] = opt.yr || [Math.min(...pts.map(p => p[1])), Math.max(...pts.map(p => p[1]))];
    if (x1 === x0) { x1 += 1; x0 -= 1; } if (y1 === y0) { y1 += 1; y0 -= 1; }
    const pad = (y1 - y0) * 0.06; y0 -= pad; y1 += pad;
    const X = x => L + (x - x0) / (x1 - x0) * (W - L - R), Y = y => H - B - (y - y0) / (y1 - y0) * (H - T - B);
    let s = `<rect x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="none" stroke="#cbd5e1"/>`;
    for (let i = 0; i <= 4; i++) {
      const yv = y0 + (y1 - y0) * i / 4, xv = x0 + (x1 - x0) * i / 4;
      s += `<text x="${L - 6}" y="${Y(yv) + 4}" font-size="11" text-anchor="end" fill="#475569">${yv.toPrecision(3)}</text>`;
      s += `<text x="${X(xv)}" y="${H - B + 15}" font-size="11" text-anchor="middle" fill="#475569">${opt.logx ? '10^' + xv.toFixed(1) : xv.toPrecision(3)}</text>`;
    }
    if (opt.xlabel) s += `<text x="${(L + W - R) / 2}" y="${H - 6}" font-size="12" text-anchor="middle">${esc(opt.xlabel)}</text>`;
    if (opt.ylabel) s += `<text x="14" y="${(T + H - B) / 2}" font-size="12" text-anchor="middle" transform="rotate(-90 14 ${(T + H - B) / 2})">${esc(opt.ylabel)}</text>`;
    (opt.bands || []).forEach(b => { s += `<rect x="${X(b[0])}" y="${T}" width="${Math.max(0, X(b[1]) - X(b[0]))}" height="${H - T - B}" fill="#dcfce7" opacity="0.6"/>`; });
    series.forEach((se, k) => {
      const c = se.color || COLORS[k % COLORS.length];
      const p = se.x.map((x, i) => [opt.logx ? Math.log10(Math.max(x, 1e-9)) : x, se.y[i]]).filter(q => Number.isFinite(q[0]) && Number.isFinite(q[1]));
      if (se.points) p.forEach((q, i) => {
        const err = se.err ? se.err[i] : 0;
        if (err) s += `<line x1="${X(q[0])}" x2="${X(q[0])}" y1="${Y(q[1] - err)}" y2="${Y(q[1] + err)}" stroke="${c}"/>`;
        s += `<circle cx="${X(q[0])}" cy="${Y(q[1])}" r="${se.r || 3.5}" fill="${se.hollow ? '#fff' : c}" stroke="${c}"><title>${esc((se.labels || [])[i] || '')}</title></circle>`;
      });
      else s += `<polyline fill="none" stroke="${c}" stroke-width="1.6" ${se.dash ? 'stroke-dasharray="5 4"' : ''} points="${p.map(q => X(q[0]) + ',' + Y(q[1])).join(' ')}"/>`;
      s += `<text x="${L + 10 + 120 * k}" y="${T + 14}" font-size="12" fill="${c}">${esc(se.name || '')}</text>`;
    });
    svg.innerHTML = s;
  }

  // ---------- tabs ----------
  document.querySelectorAll('#tabs button').forEach(b => b.onclick = () => {
    document.querySelectorAll('#tabs button').forEach(x => x.classList.toggle('on', x === b));
    document.querySelectorAll('section.tab').forEach(x => x.classList.toggle('on', x.id === 'tab-' + b.dataset.tab));
    if (b.dataset.tab === 'design') loadDesign();
    if (b.dataset.tab === 'motor') loadCases();
  });

  // ---------- overview ----------
  async function loadStatus() {
    try {
      const s = await api('status'); state.status = s;
      const lib = s.library.available ? `已导入（${s.library.info ? s.library.info.n_orientations || '' : ''} 晶粒，SHA ${s.library.sha256.slice(0, 12)}）` : '未导入';
      $('ovStatus').innerHTML = `晶粒响应库：${lib} · 可用计算方式：${s.engines.join('、') || '无'} · 快速预测器 ${s.surrogates} 个（当前 ${esc(s.active_surrogate || '无')}）· 织构材料 ${s.materials} 个 · 电机算例 ${s.cases} 个 · 设计研究 ${s.studies} 个<br><span class="muted">存储：${esc(s.storage)}；参考曲线 SHA ${s.reference.reference_sha256.slice(0, 12)}；饱和磁极化上限 1.960 T（Ms = 1.56×10⁶ A/m）</span>`;
      $('libInfo').innerHTML = s.library.available ? `<code>${esc(s.library.path)}</code><br>来源 <code>${esc(s.library.source)}</code>` : '尚未导入。导入后可用精确生成器、训练快速预测器和留出检验。';
      const gb = $('gradeBtns'); gb.innerHTML = '';
      Object.entries(s.reference.params).forEach(([g, p]) => {
        const b = document.createElement('button'); b.className = 'sec'; b.textContent = g; b.style.marginRight = '6px';
        b.onclick = () => { $('tq').value = p.q; $('tt').value = p.theta0_deg; $('ts').value = p.s_deg; $('tsi').value = p.Si_pct; };
        gb.appendChild(b);
      });
      renderMachines(s.machines);
      $('qStatus').textContent = queueText(s.queue);
    } catch (e) { $('ovStatus').textContent = '读取失败：' + e.message; }
  }
  function queueText(q) { return `运行中 ${q.running.length} · 排队 ${q.queued.length}${q.blocked_reason ? ' · 等待：' + q.blocked_reason : ''}`; }
  async function loadSurrogates() {
    try {
      const list = await api('surrogates');
      if (!list.length) { $('surList').textContent = '还没有快速预测器。'; return; }
      $('surList').innerHTML = '<table><tr><th>编号</th><th>来源</th><th>测试 RMSE</th><th>与生成器核对</th><th>状态</th><th></th></tr>' + list.map(m => {
        if (!m.kind) return `<tr><td>${m.id}</td><td colspan="4">训练中/未完成：${esc((m.state || {}).status)}<pre>${esc((m.state || {}).progress_tail || '')}</pre></td><td></td></tr>`;
        const t = m.summary ? `${f(m.summary.test_all.rmse16_T, 5)} T / R² ${f(m.summary.test_all.R2, 5)}` : '—';
        const c = m.check_against_generator ? `${f(m.check_against_generator.rmse16_T, 5)} T（最大 ${f(m.check_against_generator.max_abs_T, 4)}）` : '—';
        return `<tr><td>${m.id}<br><span class="muted">${esc(m.name)}</span></td><td>${m.origin === 'trained' ? '平台训练' : '导入'}</td><td>${t}</td><td>${c}</td><td>${m.active ? '<span class="pill ok">当前使用</span>' : ''}</td><td>${m.active ? '' : `<button class="sec" data-act="${m.id}">设为当前</button>`}</td></tr>`;
      }).join('') + '</table>';
      $('surList').querySelectorAll('button[data-act]').forEach(b => b.onclick = () => guard('surMsg', async () => { await api('surrogates/' + b.dataset.act + '/activate', {}); msg('surMsg', '已切换', 'ok'); loadSurrogates(); loadStatus(); }));
      if (list.some(m => !m.kind && (m.state || {}).status === 'training')) setTimeout(loadSurrogates, 8000);
    } catch (e) { $('surList').textContent = '读取失败：' + e.message; }
  }
  $('libImport').onclick = () => guard('libMsg', async () => { await api('library/import', {path: $('libPath').value}); msg('libMsg', '已导入并核对哈希', 'ok'); loadStatus(); });
  $('holdoutBtn').onclick = () => guard('libMsg', async () => {
    $('holdout').textContent = '计算中（约 1 分钟，结果会缓存）…';
    const v = await api('holdout'); const s = v.summary;
    $('holdout').innerHTML = `平均 rmse16 <b>${f(s.mean_rmse16_T, 5)} T</b>（RD ${f(s.RD_mean_T, 5)}，TD ${f(s.TD_mean_T, 5)}），B800 最大误差 ${f(s.max_abs_B800_error_T, 4)} T<table><tr><th>牌号</th><th>方向</th><th>rmse16</th><th>ΔB800</th><th>λ</th></tr>` + v.rows.map(r => `<tr><td>${r.grade}</td><td>${r.direction}</td><td class="n">${f(r.rmse16_T, 5)}</td><td class="n">${f(r.B800_error_T, 4)}</td><td class="n">${r.ridge_lambda}</td></tr>`).join('') + '</table>';
    msg('libMsg', '');
  });
  $('trStart').onclick = () => guard('surMsg', async () => {
    const cfg = {n_samples: +$('trN').value, n_jobs: +$('trJobs').value, whole_grade_holdout: $('trHold').value === '1'};
    const v = await api('surrogates/train', {config: cfg}); msg('surMsg', '已开始训练 ' + v.id + '（后台进行，可离开本页）', 'ok'); loadSurrogates();
  });
  $('surImport').onclick = () => guard('surMsg', async () => { const v = await api('surrogates/import', {path: $('surPath').value}); msg('surMsg', '已导入 ' + v.id, 'ok'); loadSurrogates(); loadStatus(); });

  // ---------- texture ----------
  function texture() { return {q: +$('tq').value, theta0_deg: +$('tt').value, s_deg: +$('ts').value, Si_pct: +$('tsi').value}; }
  function trustHtml(v) {
    return `${pill(v.in_support, '支持域内', '超出支持域')} 支持距离 ${f(v.support_distance, 3)} · ${pill(v.in_verified_B800, 'B800 在已验证范围', 'B800 超出已验证范围')} · ${v.trusted ? '<b class="ok">可信</b>' : '<b class="warn">不在可信范围</b>'} · 最近参考牌号 <b>${esc(v.nearest_grade)}</b>（标准化距离 ${f(v.nearest_grade_distance, 3)}）`;
  }
  $('tEval').onclick = () => guard('tMsg', async () => {
    const v = await api('evaluate', {texture: texture(), engine: $('tEngine').value || undefined}); state.lastEval = v;
    $('tResult').innerHTML = `<p>计算方式：${v.engine === 'generator' ? '精确生成器' : 'XGBoost 快速预测'} · 轧向 B800 <b>${f(v.B800_RD_T, 4)} T</b> · 横向 B800 <b>${f(v.B800_TD_T, 4)} T</b></p><p>${trustHtml(v)}</p>`;
    const H = v.H_A_per_m.map((h, i) => i ? h : 0.05);
    plot($('tPlot'), [{name: 'RD', x: H, y: v.B_T.RD}, {name: 'TD', x: H, y: v.B_T.TD}], {logx: true, xlabel: 'H / (A/m)（对数）', ylabel: 'B / T'});
    msg('tMsg', '');
  });
  $('mSave').onclick = () => guard('mMsg', async () => {
    const th = $('mThick').value;
    const v = await api('materials', {texture: texture(), name: $('mName').value.trim(), engine: $('tEngine').value || undefined, thickness_mm: th ? +th : undefined});
    msg('mMsg', `已保存 ${v.name}（${v.id}）`, 'ok'); loadMaterials();
  });
  async function loadMaterials() {
    try {
      const list = await api('materials'); state.materials = list.filter(m => m.kind);
      $('matList').innerHTML = !list.length ? '还没有织构材料。' : '<table><tr><th>名称</th><th>q / θ0 / s / Si</th><th>B800 RD/TD</th><th>可信</th><th>最近牌号</th><th>文件</th></tr>' + state.materials.map(m => {
        const t = m.texture;
        return `<tr><td>${esc(m.name)}<br><span class="muted">${m.id} · ${m.engine === 'generator' ? '生成器' : 'XGBoost'}</span></td><td>${t.q} / ${t.theta0_deg} / ${t.s_deg} / ${t.Si_pct}</td><td class="n">${f(m.B800_RD_T)} / ${f(m.B800_TD_T)}</td><td>${m.trusted ? '<span class="pill ok">可信</span>' : '<span class="pill warn">否</span>'} ${f(m.support_distance, 3)}</td><td>${esc(m.nearest_grade)}</td><td>${['bh_RD.csv', 'bh_TD.csv', 'curves.csv', 'material.amat'].map(n => `<a href="${API}materials/${m.id}/files/${n}">${n}</a>`).join(' ')}</td></tr>`;
      }).join('') + '</table>';
      fillSelect($('cMat'), state.materials.map(m => [m.id, `${m.name}（B800 ${f(m.B800_RD_T, 3)} T${m.trusted ? '，可信' : ''}）`]));
    } catch (e) { $('matList').textContent = '读取失败：' + e.message; }
  }
  function fillSelect(sel, items) { const cur = sel.value; sel.innerHTML = items.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join(''); if (items.some(i => i[0] === cur)) sel.value = cur; }

  // ---------- scan ----------
  $('scRun').onclick = () => guard('scMsg', async () => {
    const q0 = +$('scQ0').value, q1 = +$('scQ1').value, n = Math.max(2, Math.min(200, +$('scN').value)), si = +$('scSi').value;
    let body;
    if ($('scMode').value === 'line') {
      const qs = Array.from({length: n}, (_, i) => +(q0 + (q1 - q0) * i / (n - 1)).toFixed(4));
      const r = await fetch(API + 'texture-line?q=' + qs.join(',') + '&si=' + si); const line = await r.json();
      body = {textures: line};
    } else {
      const [t0, t1, tn] = $('scT').value.split(',').map(Number);
      body = {grid: {q: {min: q0, max: q1, n}, theta0_deg: {min: t0, max: t1, n: tn}, s_deg: +$('scS').value, Si_pct: si}};
    }
    const v = await api('scan', body);
    msg('scMsg', `${v.n} 个织构 · 支持域内 ${v.n_in_support} · 可信 ${v.n_trusted}（${v.engine === 'surrogate' ? 'XGBoost' : '精确生成器'}）`, 'ok');
    const rows = v.rows;
    const tr = rows.filter(r => r.trusted), un = rows.filter(r => !r.trusted);
    plot($('scPlot'), [
      {name: '可信', points: true, x: tr.map(r => r.texture.q), y: tr.map(r => r.B800_RD_T), color: '#15803d', labels: tr.map(r => JSON.stringify(r.texture))},
      {name: '不可信', points: true, hollow: true, x: un.map(r => r.texture.q), y: un.map(r => r.B800_RD_T), color: '#b91c1c', labels: un.map(r => JSON.stringify(r.texture))},
    ], {xlabel: 'Goss 占比 q', ylabel: '轧向 B800 / T'});
    $('scTable').innerHTML = '<table><tr><th>q</th><th>θ0</th><th>s</th><th>Si</th><th>支持距离</th><th>B800 RD</th><th>B800 TD</th><th>可信</th><th>最近牌号</th></tr>' + rows.slice(0, 400).map(r => `<tr><td>${f(r.texture.q, 3)}</td><td>${f(r.texture.theta0_deg, 2)}</td><td>${f(r.texture.s_deg, 2)}</td><td>${r.texture.Si_pct}</td><td class="n">${f(r.support_distance, 3)}</td><td class="n">${f(r.B800_RD_T)}</td><td class="n">${f(r.B800_TD_T)}</td><td>${r.trusted ? '✓' : ''}</td><td>${esc(r.nearest_grade)}</td></tr>`).join('') + '</table>';
  });

  // ---------- motor ----------
  function renderMachines(ms) {
    $('machList').innerHTML = '<table><tr><th>算例</th><th>说明</th><th>模板</th><th>AEDT Python</th></tr>' + ms.map(m => `<tr><td>${m.id}</td><td>${esc(m.label)}<br><span class="muted">${esc(m.note)}</span></td><td>${m.template_available ? '<span class="pill ok">可用</span>' : '<span class="pill bad">缺</span>'}<br><code>${esc(m.template_path)}</code></td><td>${m.aedt_python_available ? '<span class="pill ok">可用</span>' : '<span class="pill warn">不可用（可准备与导入，不能求解）</span>'}</td></tr>`).join('') + '</table>';
    machineChanged();
  }
  function machineChanged() {
    const s = state.status; if (!s) return;
    const m = s.machines.find(x => x.id === $('cMachine').value);
    const names = {keep: '保持模板（M-6）', vacuum: '不填充', library: 'AEDT 库材料', curve: '织构材料（曲线）'};
    fillSelect($('cFill'), m.fills.map(k => [k, names[k]]));
    fillSelect($('cLib'), m.library_materials.map(x => [x, x]));
    $('cPhWrap').style.display = m.id === 'case2' ? '' : 'none';
    $('cI').placeholder = m.defaults.ipeak || '空=模板默认';
    if (!$('cI').value && m.defaults.ipeak) $('cI').value = m.defaults.ipeak;
    $('cCores').value = m.defaults.cores; $('cNote').textContent = m.note;
    fillChanged();
  }
  function fillChanged() { const k = $('cFill').value; $('cLibWrap').style.display = k === 'library' ? '' : 'none'; $('cMatWrap').style.display = k === 'curve' ? '' : 'none'; }
  $('cMachine').onchange = () => { $('cI').value = ''; machineChanged(); };
  $('cFill').onchange = fillChanged;
  $('tplSet').onclick = () => guard('tplMsg', async () => { await api('machines/' + $('tplMachine').value + '/template', {path: $('tplPath').value, copy: true}); msg('tplMsg', '模板已登记', 'ok'); loadStatus(); });
  $('cPrep').onclick = () => guard('cMsg', async () => {
    const kind = $('cFill').value, fill = {kind};
    if (kind === 'library') fill.name = $('cLib').value;
    if (kind === 'curve') fill.material_id = $('cMat').value;
    const body = {machine: $('cMachine').value, name: $('cName').value.trim(), fill, ipeak: $('cI').value.trim() || undefined,
      steps: +$('cSteps').value, cycles: +$('cCyc').value, cores: +$('cCores').value, dry_run: $('cDry').value === '1'};
    if (body.machine === 'case2') body.phase = $('cPh').value.trim();
    const v = await api('cases', body); msg('cMsg', `已准备 ${v.name}（${v.id}），在下方列表中提交求解`, 'ok'); loadCases();
  });
  const STATUS = {prepared: '已准备', queued: '排队', running: '求解中', completed: '完成', failed: '失败', interrupted: '中断', imported: '已导入', validated: '已校验'};
  async function loadCases() {
    try {
      const [list, q] = await Promise.all([api('cases'), api('queue')]); state.cases = list.filter(c => c.kind);
      $('qStatus').textContent = queueText(q);
      $('caseList').innerHTML = !state.cases.length ? '还没有算例。' : '<table><tr><th>算例</th><th>电机</th><th>插片</th><th>电流</th><th>状态</th><th>末周期 T / rms / H18</th><th></th></tr>' + state.cases.map(c => {
        const st = (c.state || {}).status, cy = c.metrics ? c.metrics.cycles : [], last = cy[cy.length - 1];
        const flag = (c.state || {}).flagged_cycles || [];
        const btns = [`<button class="sec" data-view="${c.id}">查看</button>`];
        if (st === 'prepared') btns.push(`<button class="act" data-submit="${c.id}">提交求解</button>`);
        if (st === 'queued') btns.push(`<button class="sec" data-cancel="${c.id}">撤回</button>`);
        if (c.origin === 'platform' && ['failed', 'interrupted', 'completed', 'validated'].includes(st)) btns.push(`<button class="sec" data-clone="${c.id}">按相同设置新建</button>`);
        return `<tr><td>${esc(c.name)}<br><span class="muted">${c.id}${c.origin === 'imported' ? ' · 论文结果' : ''}</span></td><td>${c.machine}</td><td>${esc(c.config.fill.name)}<br><span class="muted">${c.config.fill.kind}</span></td><td>${esc(c.config.ipeak || '模板')}</td><td>${STATUS[st] || esc(st)}${flag.length ? `<br><span class="warn">周期 ${flag.join('、')} 有离群点</span>` : ''}${(c.state || {}).error ? `<br><span class="bad">${esc(c.state.error)}</span>` : ''}</td><td class="n">${last ? `${f(last.T_avg)} / ${f(last.rms_pct, 2)}% / ${f(last.H18)}` : '—'}</td><td>${btns.join(' ')}</td></tr>`;
      }).join('') + '</table>';
      const L = $('caseList');
      L.querySelectorAll('[data-view]').forEach(b => b.onclick = () => viewCase(b.dataset.view));
      L.querySelectorAll('[data-submit]').forEach(b => b.onclick = () => guard('cMsg', async () => { await api('cases/' + b.dataset.submit + '/submit', {}); msg('cMsg', '已提交，串行队列依次求解', 'ok'); loadCases(); }));
      L.querySelectorAll('[data-cancel]').forEach(b => b.onclick = () => guard('cMsg', async () => { await api('cases/' + b.dataset.cancel + '/cancel', {}); loadCases(); }));
      L.querySelectorAll('[data-clone]').forEach(b => b.onclick = () => guard('cMsg', async () => {
        const name = prompt('新算例名'); if (!name) return; await api('cases/' + b.dataset.clone + '/clone', {name}); loadCases(); }));
      if (q.running.length || q.queued.length) setTimeout(loadCases, 15000);
    } catch (e) { $('caseList').textContent = '读取失败：' + e.message; }
  }
  async function viewCase(id) {
    const c = await api('cases/' + id + '?waveform=1');
    const cy = c.metrics ? c.metrics.cycles : [];
    const loss = c.metrics && c.metrics.loss_cycles ? Object.fromEntries(c.metrics.loss_cycles.map(l => [l.cycle, l])) : {};
    let h = `<h3>${esc(c.name)} 逐周期指标</h3>`;
    if (c.metrics && c.metrics.insert_B800_RD_T) h += `<p>插片轧向 B800 ${f(c.metrics.insert_B800_RD_T)} T</p>`;
    if (c.metrics && c.metrics.loss_note) h += `<p class="muted">铁损：${esc(c.metrics.loss_note)}</p>`;
    h += cy.length ? '<table><tr><th>周期</th><th>点数</th><th>平均转矩</th><th>rms 脉动</th><th>峰峰值</th><th>去离群峰峰值</th><th>离群点</th><th>H6</th><th>H12</th><th>H18</th><th>铁损均值 W</th></tr>' + cy.map(r => `<tr><td>${r.cycle}</td><td>${r.n}</td><td class="n">${f(r.T_avg)}</td><td class="n">${f(r.rms_pct, 2)}%</td><td class="n">${f(r.pp_pct, 1)}%</td><td class="n">${f(r.pp_clean_pct, 1)}%</td><td class="${r.outliers ? 'warn' : ''}">${r.outliers}</td><td class="n">${f(r.H6)}</td><td class="n">${f(r.H12)}</td><td class="n">${f(r.H18)}</td><td class="n">${loss[r.cycle] ? f(loss[r.cycle].P_core_W, 2) : '—'}</td></tr>`).join('') + '</table><p class="muted">铁损仅作参考：论文已说明非线性未完全收敛时铁损不可靠；曲线材料不含铁损模型。</p>' : '<p class="muted">尚无结果。</p>';
    h += `<p>下载：${['reports/Torque Plots.csv', 'maxwell/CoreLoss.csv', 'metrics.json', 'run.log', 'insert_bh.csv'].map(n => `<a href="${API}cases/${id}/files/${n}">${n}</a>`).join(' · ')}</p>`;
    if (c.log_tail) h += `<pre>${esc(c.log_tail)}</pre>`;
    h += '<svg class="plot" id="wfPlot"></svg>';
    $('caseDetail').innerHTML = h;
    if (c.waveform) plot($('wfPlot'), [{name: '转矩', x: c.waveform.t_ms, y: c.waveform.T_Nm}], {xlabel: 't / ms', ylabel: 'T / (N·m)'});
  }
  $('cRefresh').onclick = loadCases;
  $('qRecover').onclick = () => guard('cMsg', async () => { const v = await api('queue/recover', {}); msg('cMsg', `检查完成：标记中断 ${v.interrupted.length} 个；${queueText(v.queue)}`, 'ok'); loadCases(); });
  $('impRun').onclick = () => guard('impMsg', async () => {
    const v = await api('cases/import', {folder: $('impFolder').value, pattern: $('impPat').value.trim()});
    msg('impMsg', `导入 ${v.imported.length} 个；跳过 ${v.skipped.length} 个${v.skipped.length ? '（' + v.skipped.slice(0, 5).map(s => s.name + '：' + s.reason).join('；') + '）' : ''}`, 'ok'); loadCases();
  });

  // ---------- design ----------
  async function loadDesign() {
    if (!state.cases.length) { try { state.cases = (await api('cases')).filter(c => c.kind); } catch (e) { /* shown below */ } }
    const done = state.cases.filter(c => c.metrics && c.machine === $('dMachine').value);
    const loads = [...new Set(done.map(c => c.config.ipeak || ''))];
    fillSelect($('dLoad'), loads.map(l => [l, l || '模板默认电流']));
    renderDesignCases();
    loadStudies();
  }
  function renderDesignCases() {
    const done = state.cases.filter(c => c.metrics && c.machine === $('dMachine').value && (c.config.ipeak || '') === $('dLoad').value);
    const base = done.filter(c => c.config.fill.kind === 'vacuum'), cand = done.filter(c => c.config.fill.kind !== 'vacuum');
    $('dBase').innerHTML = base.length ? base.map(c => `<label style="display:block"><input type="checkbox" class="dB" value="${c.id}" checked> ${esc(c.name)}</label>`).join('') : '该工况没有不填充算例';
    $('dCand').innerHTML = cand.length ? '<table><tr><th>候选</th><th>回归</th><th>B800</th></tr>' + cand.map(c => {
      const b = c.metrics.insert_B800_RD_T;
      return `<tr><td><label><input type="checkbox" class="dC" value="${c.id}" checked> ${esc(c.name)}</label><br><span class="muted">${esc(c.config.fill.name)}</span></td><td><input type="checkbox" class="dR" value="${c.id}" ${b && b >= 1.7 ? 'checked' : ''}></td><td class="n">${f(b)}</td></tr>`;
    }).join('') + '</table>' : '该工况没有候选算例';
  }
  $('dMachine').onchange = loadDesign; $('dLoad').onchange = renderDesignCases;
  $('dRun').onclick = () => guard('dMsg', async () => {
    const ids = cls => [...document.querySelectorAll('.' + cls)].filter(x => x.checked).map(x => x.value);
    const qs = $('dQ').value.split(',').map(s => s.trim()).filter(Boolean);
    let textures = [];
    if (qs.length) { const r = await fetch(API + 'texture-line?q=' + qs.join(',')); textures = await r.json(); }
    const wr = +$('dWr').value;
    const v = await api('studies', {name: $('dName').value.trim(), baseline: ids('dB'), candidates: ids('dC'), basis: ids('dR'), textures,
      engine: $('dEngine').value || undefined, w_ripple: wr, w_torque: +(1 - wr).toFixed(6)});
    msg('dMsg', '已保存 ' + v.id, 'ok'); showStudy(v); loadStudies();
  });
  function showStudy(v) {
    const s = v.study; $('dResultCard').style.display = '';
    let h = `<p>基准 T0 = ${f(s.baseline.T0)} N·m，rms0 = ${f(s.baseline.rms0, 3)}%（${s.baseline.n_cycles} 个有效周期）；权重 w<sub>r</sub> = ${f(s.weights.w_ripple, 3)}，w<sub>T</sub> = ${f(s.weights.w_torque, 3)}</p>`;
    if (s.recommendation) {
      const tr = s.trusted_range;
      h += `<div class="notice">可信织构范围：支持距离 ≤ ${tr.support_max}，轧向 B800 ${f(tr.B800_RD_T[0], 3)}–${f(tr.B800_RD_T[1], 3)} T${tr.q_range ? `（q ${tr.q_range[0]}–${tr.q_range[1]}，${tr.textures.join('、')}）` : '（无）'}。<br>推荐：<b>${esc(s.recommendation.most_trusted || '无')}</b>（${esc(s.recommendation.rule)}）；评分最高：${esc(s.recommendation.best_score || '无')}。` + (s.inherit ? `<br>${esc(s.inherit.statement)}` : '') + '</div>';
    }
    const rows = s.candidates.concat(s.hypothetical || []);
    h += '<table><tr><th>方案</th><th>类型</th><th>B800</th><th>平均转矩</th><th>rms</th><th>g<sub>T</sub></th><th>r<sub>T</sub></th><th>S</th><th>范围 / ±1σ</th><th>筛选</th><th>可信</th></tr>' + rows.map(r => `<tr><td>${esc(r.name)}${r.nearest_grade ? `<br><span class="muted">最近 ${esc(r.nearest_grade)}，支持距离 ${f(r.support_distance, 3)}</span>` : ''}</td><td>${r.kind === 'solved' ? esc(r.fill.kind === 'curve' ? '织构材料' : r.fill.name) : '假想织构（外推）'}</td><td class="n">${f(r.B800_RD_T)}</td><td class="n">${f(r.T_avg)}</td><td class="n">${f(r.rms_pct, 2)}</td><td class="n">${f(r.g_T, 2)}</td><td class="n">${f(r.r_T, 2)}</td><td class="n"><b>${f(r.S, 2)}</b></td><td class="n">${r.S_sigma !== undefined ? '±' + f(r.S_sigma, 2) : f(r.S_min, 1) + '–' + f(r.S_max, 1)}</td><td>${r.passes ? '✓' : '<span class="bad">×</span>'}</td><td>${r.kind === 'hypothetical' ? (r.trusted ? '✓' : '') : ''}</td></tr>`).join('') + '</table>';
    h += `<p><a href="${API}studies/${v.id}/table.csv">下载表格 CSV</a></p>`;
    $('dResult').innerHTML = h;
    const so = s.candidates.filter(r => r.S !== undefined && r.B800_RD_T), hy = s.hypothetical || [];
    const series = [{name: '已求解', points: true, x: so.map(r => r.B800_RD_T), y: so.map(r => r.S), labels: so.map(r => r.name)}];
    if (hy.length) series.push({name: '假想织构', points: true, hollow: true, x: hy.map(r => r.B800_RD_T), y: hy.map(r => r.S), err: hy.map(r => r.S_sigma), labels: hy.map(r => r.name), color: '#4f8f3a'});
    plot($('dPlot'), series, {xlabel: '插片轧向 B800 / T', ylabel: '综合评分 S', bands: s.trusted_range ? [s.trusted_range.B800_RD_T] : []});
  }
  async function loadStudies() {
    try {
      const list = await api('studies');
      $('studyList').innerHTML = !list.length ? '还没有保存的研究。' : '<table><tr><th>研究</th><th>电机 / 电流</th><th>推荐</th><th></th></tr>' + list.map(m => `<tr><td>${esc(m.name)}<br><span class="muted">${m.id} · ${esc(m.created_utc)}</span></td><td>${m.machine} / ${esc(m.ipeak || '模板')}</td><td>${esc((m.recommendation || {}).most_trusted || '—')}</td><td><button class="sec" data-study="${m.id}">打开</button></td></tr>`).join('') + '</table>';
      $('studyList').querySelectorAll('[data-study]').forEach(b => b.onclick = async () => showStudy(await api('studies/' + b.dataset.study)));
    } catch (e) { $('studyList').textContent = '读取失败：' + e.message; }
  }

  loadStatus().then(() => { loadSurrogates(); loadMaterials(); });
})();
