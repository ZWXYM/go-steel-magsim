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
  machines: [machine('case1', ['keep', 'vacuum', 'library', 'curve'], true), machine('case2', ['vacuum', 'library', 'curve'], false)],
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
  assert.match(h.node('surList').innerHTML, /0\.00070 T/);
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
  // case filter narrows the list
  h.node('fText').value = 'nofill'; h.node('fMachine').value = ''; h.node('fOrigin').value = ''; h.node('fStatus').value = '';
  h.node('fText').handlers.input();
  assert.match(h.node('caseCount').textContent, /1 \/ 2/);
  console.log('codesign ui ok');
})().catch(e => { console.error(e); process.exit(1); });
