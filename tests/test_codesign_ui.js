// Run the shipped co-design page script against fake HTTP responses (no solve, no training).
// Covers the guided workflow, the hand-offs between steps and the batch case creation.
const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const script = fs.readFileSync(path.join(__dirname, '../static/js/codesign.js'), 'utf8');
const html = fs.readFileSync(path.join(__dirname, '../templates/codesign.html'), 'utf8');
const reply = (v, ok = true, status = 200) => ({ok, status, json: async () => structuredClone(v)});
const H = [0, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 800, 1000, 1500, 2000, 3000, 5000, 7500, 10000, 15000, 20000, 30000, 40000, 50000];
const machine = (id, fills, tpl) => ({id, label: id, note: '', fills, library_materials: ['AK Steel - M-6 Carlite', 'Nippon Steel - 23ZDKH80'],
  defaults: {cores: 3, ipeak: id === 'case2' ? '4.9707A' : ''}, template_available: tpl, template_path: 'x', aedt_python_available: true});
const status = {library: {available: true, sha256: 'f9c634da600b1234', info: {n_orientations: 60000}, path: 'lib.npz', source: 'src'},
  engines: ['generator', 'surrogate'], surrogates: 1, active_surrogate: 'tsur_aaaaaaaaaaaa', materials: 1, cases: 2, cases_by_status: {imported: 2}, studies: 0, storage: 'store',
  reference: {reference_sha256: 'abcdef1234567', params: {B27R090: {q: 0.87, theta0_deg: 4, s_deg: 6, Si_pct: 3.1}}},
  machines: [machine('case1', ['keep', 'vacuum', 'library', 'curve', 'curve2'], true), machine('case2', ['vacuum', 'library', 'curve'], false)],
  queue: {running: [], queued: [], blocked_reason: null}, texture_line: [{name: 'X3', q: 0.88, theta0_deg: 3.8, s_deg: 5.8, Si_pct: 3.1}],
  review_folders: ['D:\\review'], setup: {status: 'idle'}, texture_limits: {q: [0, 1], theta0_deg: [0, 45], s_deg: [0.5, 45], Si_pct: [0, 6.5]}};
const evalResult = {engine: 'generator', H_A_per_m: H, B_T: {RD: H.map(h => Math.min(1.96, h / 400)), TD: H.map(h => Math.min(1.5, h / 600))},
  B800_RD_T: 1.95, B800_TD_T: 1.41, support_distance: 0.0, in_support: true, in_verified_B800: true, trusted: true, nearest_grade: 'B27R090', nearest_grade_distance: 0.1};
const mat = {id: 'tmat_aaaaaaaaaaaa', kind: 'texture_material', name: 'X3_q088', texture: {q: 0.88, theta0_deg: 3.8, s_deg: 5.8, Si_pct: 3.1}, B800_RD_T: 1.951, B800_TD_T: 1.68,
  trusted: true, support_distance: 0, nearest_grade: 'B27R090', engine: 'generator', created_utc: '2026-12-11T08:00:00Z'};
const imported = {id: 'tcase_aaaaaaaaaaaa', kind: 'motor_case', name: 'A4_m6', machine: 'case1', origin: 'imported', config: {fill: {kind: 'keep', name: 'M-6'}, ipeak: ''},
  state: {status: 'imported', flagged_cycles: [2]}, metrics: {cycles: [{cycle: 1, T_avg: 1.87, rms_pct: 6.2, H18: 0.139}], insert_B800_RD_T: 1.82}};
const base = {id: 'tcase_bbbbbbbbbbbb', kind: 'motor_case', name: 'A5_nofill', machine: 'case1', origin: 'imported', config: {fill: {kind: 'vacuum', name: 'vacuum'}, ipeak: ''},
  state: {status: 'imported'}, metrics: {cycles: [{cycle: 1, T_avg: 1.84, rms_pct: 8.5, H18: 0.15}]}};

const F = v => ({balanced: v, torque: v, ripple: v, slot: v});
const zero = {T_avg: 1.82749683, rms_pct: 19.44604783, slot1: 35.08, slot2: 7.7};
const rangeRow = {preference: 'balanced', label: '均衡', weights: {B800_RD: 1 / 3, dB: 1 / 3, credibility: 1 / 3}, n: 150, q: [0.828, 0.911], theta0_deg: [2.608, 5.229],
  s_deg: [4.615, 7.173], B800_RD_T: [1.922, 1.961], dB_T: [0.253, 0.289], nearest_grade: 'B27R090', nearest_grade_share: 0.51,
  best: {texture: {q: 0.9030104, theta0_deg: 3.143988, s_deg: 5.160646, Si_pct: 3.1001937}}};
const range = {id: 'trng_aaaaaaaaaaaa', config: {focus: 3}, result: {config: {n_samples: 3000, focus: 3}, top_share: 0.05, support_max: 0.2, ranges: [rangeRow],
  samples: {B800_RD_T: [1.9, 1.95], dB_T: [0.3, 0.26]}, grades: [{name: 'B27R090', B800_RD_T: 1.94, dB_T: 0.27}]}};
const planned = {n_new: 2, hours: 6.7, items: [{group: '不填充', load_A: 5, status: 'reuse', case_names: ['A5_nofill'], hours: 0}, {group: 'X3，只用轧向曲线', load_A: 5, status: 'new', case_names: [], hours: 1.7}]};
const compared = {id: 'tcmp_aaaaaaaaaaaa', name: '四组对照', done: false, failed: [], rows: [
  {group: '不填充', fill: {kind: 'vacuum'}, load_A: 5, n_cycles: 5, T_avg: 1.840670918, rms_pct: 8.5135037, slot1: 0.11, slot2: 0.15, states: ['imported']},
  {group: '无取向钢 M350-50A', fill: {kind: 'library'}, load_A: 5, n_cycles: 3, T_avg: 1.87, rms_pct: 6.9, slot1: 0.08, slot2: 0.14, states: ['imported'], F: F(0.5744421), relation: 'fill_dominates'},
  {group: 'X3，轧向和横向曲线', fill: {kind: 'curve2'}, load_A: 5, n_cycles: 0, states: ['queued']}]};
const study = {id: 'tdes_aaaaaaaaaaaa', name: 's', study: {machine: 'case1', ipeak: '', objective: {preference: 'balanced', label: '均衡', focus: 3, weights: {balanced: {T_avg: 0.25, rms_pct: 0.25, slot1: 0.25, slot2: 0.25}}},
  decision: {fill: true, statement: '均衡取向下推荐填充'}, baseline: {n_cycles: 5, T_avg: 1.840670918, rms_pct: 8.5135037, slot1: 0.11, slot2: 0.15},
  candidates: [{name: 'A4_m6', kind: 'solved', fill: {kind: 'keep', name: 'M-6'}, B800_RD_T: 1.8217018, delta: zero, F: F(0.74331636), F_min: F(0.618), F_max: F(0.887), relation: 'fill_dominates', passes: true}]}};
const oldStudy = {id: 'tdes_bbbbbbbbbbbb', name: 'old', study: {weights: {w_ripple: 0.776}, candidates: [{name: 'A4_m6', B800_RD_T: 1.82, T_avg: 1.87, rms_pct: 6.9, S: 15.4321, passes: true}]}};

function harness() {
  const nodes = new Map(), calls = [], lists = {};
  const node = id => {
    if (!nodes.has(id)) {
      const n = {id, value: '', innerHTML: '', textContent: '', className: '', style: {}, disabled: false, checked: false, dataset: {}, clientWidth: 800, clientHeight: 280,
        handlers: {}, querySelectorAll: () => [], appendChild() {}, scrollIntoView() {}, addEventListener(t, fn) { this.handlers[t] = fn; },
        classList: {set: new Set(), toggle(c, on) { if (on) this.set.add(c); else this.set.delete(c); }, contains(c) { return this.set.has(c); }}};
      if (id === 'cSubmit') n.checked = true;
      nodes.set(id, n);
    }
    return nodes.get(id);
  };
  const timers = [];
  const c = vm.createContext({
    setTimeout: (fn, ms) => { timers.push(ms); return timers.length; }, clearTimeout: () => {}, structuredClone, console, Date,
    window: {location: {hash: ''}, history: {replaceState() {}}, localStorage: {getItem: () => null, setItem() {}}, addEventListener() {}, scrollTo() {}},
    document: {getElementById: node, querySelectorAll: sel => lists[sel] || [], createElement: () => ({style: {}}), addEventListener() {}},
    fetch: async (url, opt = {}) => {
      const method = opt.method || 'GET', route = url.replace('/api/workbench/codesign/', '');
      calls.push({method, route, body: opt.body ? JSON.parse(opt.body) : undefined});
      if (route === 'status') return reply(status);
      if (route === 'surrogates') return reply([{id: 'tsur_aaaaaaaaaaaa', kind: 'texture_surrogate', origin: 'trained', name: 'N=3000', active: true,
        summary: {test_all: {rmse16_T: 0.0007, R2: 0.9995}}, check_against_generator: {rmse16_T: 0.00067, max_abs_T: 0.0063}}]);
      if (route === 'materials' && method === 'GET') return reply([mat]);
      if (route === 'studies' && method === 'GET') return reply([]);
      if (route === 'ranges') return reply(method === 'GET' ? [] : range);
      if (route === 'compare/plan') return reply(planned);
      if (route === 'compare') return reply(method === 'GET' ? [] : compared);
      if (route === 'studies' && method === 'POST') return reply(JSON.parse(opt.body).name === 'old' ? oldStudy : study);
      if (route === 'evaluate') return reply(evalResult);
      if (route === 'materials' && method === 'POST') return reply({id: 'tmat_bbbbbbbbbbbb', name: JSON.parse(opt.body).name, B800_RD_T: 1.95, trusted: true});
      if (route === 'cases' && method === 'GET') return reply([imported, base]);
      if (route === 'queue') return reply({running: [], queued: [], blocked_reason: null});
      if (route === 'setup/import-review') return reply({status: 'running', text: '导入晶粒响应库…', rows: []});
      if (route === 'cases' && method === 'POST') {
        const b = JSON.parse(opt.body);
        if (b.machine === 'case2') return reply({error: '算例二模板不存在'}, false, 400);
        return reply({id: 'tcase_' + 'c'.repeat(12), name: b.name});
      }
      if (route.endsWith('/submit')) return reply({ok: true});
      throw Error('unexpected ' + method + ' ' + route);
    }});
  vm.runInContext(script, c);
  return {c, node, calls, lists, timers};
}
const tick = async () => { for (let i = 0; i < 6; i++) await new Promise(r => setImmediate(r)); };

(async () => {
  // every element the script looks up exists in the page template
  for (const m of script.matchAll(/\$\('([A-Za-z0-9_-]+)'\)/g)) {
    const id = m[1];
    if (['mToCase', 'scBest', 'scToCase', 'recCase', 'recOpen', 'cdClose', 'cloneGo', 'cloneName', 'cloneMsg', 'wfPlot', 'pgPrev', 'pgNext', 'caseAll', 'qRecover'].includes(id)) continue;
    assert.ok(html.includes(`id="${id}"`), 'template lacks #' + id);
  }
  const h = harness();
  await tick();
  // status: overview, workflow badges, data summary, review-folder suggestion, input limits
  assert.match(h.node('homeData').innerHTML, /60000 晶粒/);
  assert.match(h.node('homeData').innerHTML, /1\.960 T/);
  assert.match(h.node('flow').innerHTML, /数据与模型/);
  assert.match(h.node('flow').innerHTML, /电机模板 1\/2/);
  assert.equal(h.node('revPath').value, 'D:\\review');
  assert.equal(h.node('lim-q').textContent, '允许 0–1');
  assert.match(h.node('surList').innerHTML, /0\.70 mT · R² > 0\.999/);
  assert.match(h.node('activity').textContent, /空闲/);
  // one-step import posts the review folder and polls quickly
  await h.node('revImport').onclick();
  assert.equal(h.calls.find(x => x.route === 'setup/import-review').body.path, 'D:\\review');
  assert.match(h.node('revMsg').textContent, /导入中/);
  // texture evaluation renders the trust flags and the nearest grade, with the grade overlay
  h.node('tq').value = '0.88'; h.node('tt').value = '3.8'; h.node('ts').value = '5.8'; h.node('tsi').value = '3.1'; h.node('tCompare').checked = true;
  await h.node('tEval').onclick();
  const ev = h.calls.filter(x => x.route === 'evaluate');
  assert.deepEqual(ev[0].body.texture, {q: 0.88, theta0_deg: 3.8, s_deg: 5.8, Si_pct: 3.1});
  assert.equal(ev.length, 2, 'nearest grade curve evaluated for the overlay');
  assert.match(h.node('tResult').innerHTML, /B27R090/);
  assert.match(h.node('tResult').innerHTML, /可信/);
  assert.match(h.node('tPlot').innerHTML, /polyline/);
  // out-of-range input is refused before any request
  h.node('tq').value = '1.5'; const before = h.calls.length;
  await h.node('tEval').onclick();
  assert.equal(h.calls.length, before); assert.match(h.node('tMsg').textContent, /超出允许范围/);
  h.node('tq').value = '0.88';
  // saving a material with an empty name uses the automatic name and offers the next step
  h.node('mName').value = '';
  await h.node('mSave').onclick();
  assert.equal(h.calls.filter(x => x.method === 'POST' && x.route === 'materials')[0].body.name, 'T_q088_t38_s58');
  assert.match(h.node('mNext').innerHTML, /用它新建电机算例/);
  // motor: batch creation from two materials, each prepared and submitted, names unique and automatic
  await h.node('cRefresh').onclick();
  assert.match(h.node('caseList').innerHTML, /论文结果/);
  assert.match(h.node('caseList').innerHTML, /周期 2 有离群点/);
  h.node('cMachine').value = 'case1'; h.node('cFill').value = 'curve'; h.node('cName').value = ''; h.node('cI').value = '';
  h.lists['.cMat'] = [{checked: true, value: 'tmat_aaaaaaaaaaaa'}, {checked: true, value: 'tmat_bbbbbbbbbbbb'}];
  await h.node('cPrep').onclick();
  const prepared = h.calls.filter(x => x.method === 'POST' && x.route === 'cases');
  assert.equal(prepared.length, 2);
  assert.equal(prepared[0].body.name, 'M1_X3_q088');
  assert.deepEqual(prepared[0].body.fill, {kind: 'curve', material_id: 'tmat_aaaaaaaaaaaa'});
  assert.equal(h.calls.filter(x => x.route.endsWith('/submit')).length, 2);
  assert.match(h.node('cMsg').textContent, /已进入求解队列/);
  // a server refusal is shown, not hidden, and nothing is submitted
  const subs = h.calls.filter(x => x.route.endsWith('/submit')).length;
  h.node('cMachine').value = 'case2'; h.node('cFill').value = 'vacuum';
  await h.node('cPrep').onclick();
  assert.match(h.node('cMsg').textContent, /模板不存在/);
  assert.equal(h.calls.filter(x => x.route.endsWith('/submit')).length, subs);
  // two-curve fill is passed through
  h.node('cMachine').value = 'case1'; h.node('cFill').value = 'curve2'; h.node('cI').value = '';
  h.lists['.cMat'] = [{checked: true, value: 'tmat_aaaaaaaaaaaa'}];
  await h.node('cPrep').onclick();
  const two = h.calls.filter(x => x.method === 'POST' && x.route === 'cases').pop().body;
  assert.deepEqual([two.fill.kind, two.name], ['curve2', 'M1_X3_q088_RDTD']);
  // texture ranges: table, then the best texture of a preference becomes a material for a motor case
  h.node('rgFocus').value = '3'; h.node('rgFront').checked = true;
  await h.node('rgRun').onclick();
  assert.deepEqual(h.calls.find(x => x.method === 'POST' && x.route === 'ranges').body, {focus: 3, generations: 200});
  assert.match(h.node('rgResult').innerHTML, /0\.83–0\.91/); assert.match(h.node('rgResult').innerHTML, /2\.6–5\.2/);
  assert.match(h.node('rgPlot').innerHTML, /circle/);
  // one-click comparison: nothing is started before the plan is confirmed
  h.node('pKind').value = 'four_groups'; h.node('pMachine').value = 'case1'; h.node('pLoads').value = '5A'; h.node('pMat').value = 'tmat_aaaaaaaaaaaa';
  await h.node('pStart').onclick();
  assert.ok(!h.calls.some(x => x.method === 'POST' && x.route === 'compare')); assert.match(h.node('pMsg').textContent, /先查看计划/);
  await h.node('pPlan').onclick();
  assert.match(h.node('pStart').textContent, /新算 2 个，预计 6\.7 小时/);
  await h.node('pStart').onclick();
  assert.deepEqual(h.calls.find(x => x.method === 'POST' && x.route === 'compare').body,
    {confirm_new: 2, kind: 'four_groups', machine: 'case1', loads: ['5A'], material_id: 'tmat_aaaaaaaaaaaa'});
  assert.match(h.node('pTable').innerHTML, /0\.574/); assert.match(h.node('pTable').innerHTML, /还有 1 组在计算/);
  // design study with F, and a study saved with the former score S
  h.node('dMachine').value = 'case1'; h.node('dQ').value = ''; h.node('dPref').value = 'balanced'; h.node('dFocus').value = '3'; h.node('dName').value = 's';
  await h.node('dRun').onclick();
  const asked = h.calls.filter(x => x.method === 'POST' && x.route === 'studies').pop().body;
  assert.deepEqual([asked.preference, asked.focus], ['balanced', 3]);
  assert.match(h.node('dResult').innerHTML, /0\.743/); assert.match(h.node('dResult').innerHTML, /填充占优/);
  // no number on the page carries more than three decimals
  for (const id of ['dResult', 'pTable', 'rgResult', 'pPlanResult', 'surList', 'tResult', 'caseList', 'matList']) {
    const text = h.node(id).innerHTML.replace(/<[^>]*>/g, ' ');
    assert.doesNotMatch(text, /\d\.\d{4,}/, id);
  }
  h.node('dName').value = 'old';
  await h.node('dRun').onclick();
  assert.match(h.node('dResult').innerHTML, /综合评分 S/); assert.match(h.node('dResult').innerHTML, /15\.432/);
  // case filter narrows the list
  h.node('fText').value = 'nofill'; h.node('fMachine').value = ''; h.node('fOrigin').value = ''; h.node('fStatus').value = '';
  h.node('fText').handlers.input();
  assert.match(h.node('caseCount').textContent, /1 \/ 2/);
  console.log('codesign ui ok');
})().catch(e => { console.error(e); process.exit(1); });
