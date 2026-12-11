// Run the shipped co-design page script against fake HTTP responses (no solve, no training).
const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const script = fs.readFileSync(path.join(__dirname, '../static/js/codesign.js'), 'utf8');
const reply = (v, ok = true, status = 200) => ({ok, status, json: async () => structuredClone(v)});
const H = [0, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 800, 1000, 1500, 2000, 3000, 5000, 7500, 10000, 15000, 20000, 30000, 40000, 50000];
const machine = (id, fills) => ({id, label: id, note: '', fills, library_materials: ['AK Steel - M-6 Carlite'], defaults: {cores: 3, ipeak: id === 'case2' ? '4.9707A' : ''},
  template_available: id === 'case2', template_path: 'x', aedt_python_available: false});
const status = {library: {available: true, sha256: 'f9c634da600b1234', info: {n_orientations: 60000}, path: 'lib.npz', source: 'src'},
  engines: ['generator', 'surrogate'], surrogates: 1, active_surrogate: 'tsur_aaaaaaaaaaaa', materials: 0, cases: 0, studies: 0, storage: 'store',
  reference: {reference_sha256: 'abcdef1234567', params: {B27R090: {q: 0.87, theta0_deg: 4, s_deg: 6, Si_pct: 3.1}}},
  machines: [machine('case1', ['keep', 'vacuum', 'library', 'curve']), machine('case2', ['vacuum', 'library', 'curve'])],
  queue: {running: [], queued: [], blocked_reason: null}};
const evalResult = {engine: 'generator', H_A_per_m: H, B_T: {RD: H.map(h => Math.min(1.96, h / 400)), TD: H.map(h => Math.min(1.5, h / 600))},
  B800_RD_T: 1.95, B800_TD_T: 1.41, support_distance: 0.0, in_support: true, in_verified_B800: true, trusted: true, nearest_grade: 'B27R090', nearest_grade_distance: 0.1};
const imported = {id: 'tcase_aaaaaaaaaaaa', kind: 'motor_case', name: 'A4_m6', machine: 'case1', origin: 'imported', config: {fill: {kind: 'keep', name: 'M-6'}, ipeak: ''},
  state: {status: 'imported', flagged_cycles: [2]}, metrics: {cycles: [{cycle: 1, T_avg: 1.87, rms_pct: 6.2, H18: 0.139}], insert_B800_RD_T: 1.82}};

function harness() {
  const nodes = new Map(), calls = [];
  const node = id => {
    if (!nodes.has(id)) nodes.set(id, {id, value: '', innerHTML: '', textContent: '', className: '', style: {}, disabled: false, clientWidth: 800, clientHeight: 280,
      querySelectorAll: () => [], appendChild() {}, classList: {toggle() {}}});
    return nodes.get(id);
  };
  const c = vm.createContext({
    setTimeout: () => 0, prompt: () => null, structuredClone, console,
    document: {getElementById: node, querySelectorAll: () => [], createElement: () => ({style: {}})},
    fetch: async (url, opt = {}) => {
      const method = opt.method || 'GET', route = url.replace('/api/workbench/codesign/', '');
      calls.push({method, route, body: opt.body ? JSON.parse(opt.body) : undefined});
      if (route === 'status') return reply(status);
      if (route === 'surrogates') return reply([{id: 'tsur_aaaaaaaaaaaa', kind: 'texture_surrogate', origin: 'trained', name: 'N=3000', active: true,
        summary: {test_all: {rmse16_T: 0.0007, R2: 0.9995}}, check_against_generator: {rmse16_T: 0.00067, max_abs_T: 0.0063}}]);
      if (route === 'materials' && method === 'GET') return reply([]);
      if (route === 'evaluate') return reply(evalResult);
      if (route === 'materials' && method === 'POST') return reply({id: 'tmat_aaaaaaaaaaaa', name: 'X3'});
      if (route === 'cases' && method === 'GET') return reply([imported]);
      if (route === 'queue') return reply({running: [], queued: [], blocked_reason: null});
      if (route === 'cases' && method === 'POST') return reply({error: '算例二模板不存在'}, false, 400);
      throw Error('unexpected ' + method + ' ' + route);
    }});
  vm.runInContext(script, c);
  return {c, node, calls};
}

(async () => {
  const h = harness();
  await new Promise(r => setImmediate(r)); await new Promise(r => setImmediate(r));
  assert.match(h.node('ovStatus').innerHTML, /60000 晶粒/);
  assert.match(h.node('ovStatus').innerHTML, /1\.960 T/);
  assert.match(h.node('surList').innerHTML, /0\.00070 T/);
  // texture evaluation renders the trust flags and the nearest grade
  h.node('tq').value = '0.88'; h.node('tt').value = '3.8'; h.node('ts').value = '5.8'; h.node('tsi').value = '3.1';
  await h.node('tEval').onclick();
  const ev = h.calls.find(x => x.route === 'evaluate');
  assert.deepEqual(ev.body.texture, {q: 0.88, theta0_deg: 3.8, s_deg: 5.8, Si_pct: 3.1});
  assert.match(h.node('tResult').innerHTML, /B27R090/);
  assert.match(h.node('tResult').innerHTML, /可信/);
  assert.match(h.node('tPlot').innerHTML, /polyline/);
  // saving a material posts the name and the same texture
  h.node('mName').value = 'X3';
  await h.node('mSave').onclick();
  assert.equal(h.calls.filter(x => x.method === 'POST' && x.route === 'materials')[0].body.name, 'X3');
  assert.match(h.node('mMsg').textContent, /已保存 X3/);
  // case list shows imported thesis results and flagged cycles; a server refusal is shown, not hidden
  h.node('cRefresh').onclick && await h.node('cRefresh').onclick();
  assert.match(h.node('caseList').innerHTML, /论文结果/);
  assert.match(h.node('caseList').innerHTML, /周期 2 有离群点/);
  h.node('cMachine').value = 'case2'; h.node('cFill').value = 'vacuum'; h.node('cName').value = 'c2';
  await h.node('cPrep').onclick();
  assert.match(h.node('cMsg').textContent, /模板不存在/);
  assert.equal(h.calls.filter(x => x.route.endsWith('/submit')).length, 0);
  console.log('codesign ui ok');
})().catch(e => { console.error(e); process.exit(1); });
