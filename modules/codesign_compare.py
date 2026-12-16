"""One-click comparison runs: the four-group comparison and the grade comparison.

- four groups: no fill, non-oriented steel, GO steel with its RD curve only, the same GO steel with RD and TD curves;
- grades: no fill plus any number of library grades or saved texture materials.

`plan` lists every group x load, reuses finished (or already queued) cases with the same machine, fill, current and
protocol, and gives the number of new solves with an estimated time; nothing is created. `create` freezes the plan
as a tcmp_* record, prepares the missing cases and puts them in the serial queue. `get` reads the metrics of the
referenced cases and reports changes against no fill, F for the four preferences and the Pareto relation.
"""
import numpy as np

from modules.codesign_design import default_cycles, evaluate_cycles
from modules.codesign_motor import MACHINES, read_aedt_material_bh, read_bh
from modules.codesign_objective import MOTOR_PREFERENCES, check_focus, mean_indicators, motor_weights
from modules.codesign_store import RecordStore, utc_now

NONORIENTED = 'M350-50A_20C'
TEMPLATE_LOAD = {'case1': 5.0}        # IPeak stored in the template, used when a case has no explicit current
PROTOCOL = ('steps', 'cycles', 'smooth_bh')
# Hours per case when the store has no finished platform case of the same kind (thesis runs, 90 steps x 3 cycles).
HOURS = {('case1', False): 1.7, ('case1', True): 5.0, ('case2', False): 0.025, ('case2', True): 0.075}
FINISHED, PENDING = ('completed', 'imported'), ('prepared', 'queued', 'running')


def amps(machine, ipeak):
    text = str(ipeak or '').strip()
    return float(text[:-1]) if text else TEMPLATE_LOAD[machine]


def fill_key(fill):
    if fill['kind'] == 'keep':
        return 'library', fill['name']
    if fill['kind'] == 'curve' and 'material_id' not in fill:   # imported thesis case: catalogue curve given as a table
        return 'library', fill['name']
    return fill['kind'], None if fill['kind'] == 'vacuum' else fill['name']


class Comparisons:
    def __init__(self, root, motor):
        self.store, self.motor = RecordStore(root, 'tcmp'), motor

    # ---------- plan ----------
    def _groups(self, data):
        kind = data.get('kind')
        material = lambda mid, two: dict(kind='curve2' if two else 'curve', material_id=mid)
        groups = [dict(label='不填充', fill=dict(kind='vacuum'))]
        if kind == 'four_groups':
            name = self.motor.materials.store.manifest(data.get('material_id'))['name']
            return groups + [dict(label='无取向钢 M350-50A', fill=dict(kind='library', name=NONORIENTED)),
                             dict(label=f'{name}，只用轧向曲线', fill=material(data['material_id'], False)),
                             dict(label=f'{name}，轧向和横向曲线', fill=material(data['material_id'], True))]
        if kind == 'grades':
            two = bool(data.get('two_curves', False))
            for name in data.get('library') or []:
                groups.append(dict(label=str(name), fill=dict(kind='library', name=name)))
            for mid in data.get('materials') or []:
                groups.append(dict(label=self.motor.materials.store.manifest(mid)['name'], fill=material(mid, two)))
            if len(groups) < 2:
                raise ValueError('请至少选择一个牌号或织构材料')
            return groups
        raise ValueError('未知对照类型：' + str(kind))

    def _find(self, machine, fill, cfg, cases):
        """Cases with the same machine, fill, current and protocol: all finished ones, else one pending case."""
        want, tables = fill_key(fill), self.motor.insert_tables(fill)
        done, pending = [], []
        for c in cases:
            k = c.get('config') or {}
            if c.get('machine') != machine or k.get('dry_run') or any(k.get(p) != cfg[p] for p in PROTOCOL):
                continue
            if abs(amps(machine, k.get('ipeak')) - amps(machine, cfg['ipeak'])) > 0.01 or (machine == 'case2' and k.get('phase') != cfg['phase']):
                continue
            if tables:
                if k['fill']['kind'] != fill['kind'] or not self._same_tables(c['id'], tables):
                    continue
            elif fill_key(k['fill']) != want:
                continue
            status = (c.get('state') or {}).get('status')
            if status in FINISHED and c.get('metrics'):
                done.append(c)
            elif status in PENDING:
                pending.append(c)
        return done or pending[:1]

    def _same_tables(self, case_id, tables):
        folder = self.motor.cases.path(case_id)
        for name, pts in tables.items():
            if not (folder / name).is_file():
                return False
            a, b = np.array(read_bh(folder / name)), np.array(pts)
            if a.shape != b.shape or not np.allclose(a, b, rtol=1e-5, atol=1e-9):
                return False
        return True

    def _hours(self, machine, two, cases):
        t = [c['state']['wall_s'] / 3600 for c in cases if c.get('machine') == machine and c.get('origin') == 'platform'
             and (c.get('state') or {}).get('status') == 'completed' and c['state'].get('wall_s')
             and (c['config']['fill']['kind'] == 'curve2') == two and c['config'].get('steps') == 90 and c['config'].get('cycles') == 3]
        return float(np.median(t)) if t else HOURS[machine, two]

    def plan(self, data):
        machine = data.get('machine')
        if machine not in MACHINES:
            raise ValueError('未知电机算例')
        loads = data.get('loads') or [MACHINES[machine]['defaults']['ipeak']]
        if not isinstance(loads, list) or len(loads) > 10:
            raise ValueError('电流工况需为 1–10 个')
        common = {k: data[k] for k in ('steps', 'cycles', 'cores', 'phase') if data.get(k) not in (None, '')}
        groups, cases, items = self._groups(data), self.motor.list(), []
        for load in loads:
            for g in groups:
                fill = self.motor._fill(machine, dict(fill=g['fill']))
                cfg = self.motor._check_config(machine, dict(common, ipeak=load))
                found = self._find(machine, fill, cfg, cases)
                if not found and fill['name'] == NONORIENTED and not read_aedt_material_bh(self.motor.template_path(machine), NONORIENTED):
                    raise ValueError(f'该电机模板中没有 {NONORIENTED} 材料，且没有同工况的已有结果；请先导入论文算例')
                done = bool(found) and (found[0].get('state') or {}).get('status') in FINISHED
                items.append(dict(group=g['label'], fill=g['fill'], ipeak=cfg['ipeak'], load_A=amps(machine, cfg['ipeak']),
                                  status='reuse' if done else 'pending' if found else 'new', case_ids=[c['id'] for c in found],
                                  case_names=[c['name'] for c in found],
                                  hours=0.0 if found else self._hours(machine, fill['kind'] == 'curve2', cases)
                                  * cfg['steps'] * cfg['cycles'] / 270))
        if len({i['load_A'] for i in items}) != len(loads):
            raise ValueError('电流工况有重复')
        return dict(kind=data['kind'], machine=machine, config=common, focus=check_focus(data.get('focus')), items=items,
                    n_new=sum(i['status'] == 'new' for i in items), hours=sum(i['hours'] for i in items))

    # ---------- run ----------
    def create(self, data):
        plan = self.plan(data)
        if data.get('confirm_new') != plan['n_new']:
            raise ValueError(f"需要新算 {plan['n_new']} 个算例，与确认的数目不一致；请重新查看计划后再开始")
        if plan['n_new']:
            if not self.motor.template_path(plan['machine']).is_file():
                raise ValueError('电机模板不存在；请先登记模板')
            if not self.motor.aedt_python().is_file():
                raise ValueError('本机 AEDT Python 不可用，不能求解')
        record_id, folder = self.store.new()
        created = []
        for n, item in enumerate(plan['items']):
            if item['status'] != 'new':
                continue
            c = self.motor.prepare(dict(plan['config'], machine=plan['machine'], name=f'{record_id}_{n + 1:02d}', fill=item['fill'],
                                        ipeak=item['ipeak'], note=f"一键对照：{item['group']}，{item['load_A']:g} A"))
            item.update(case_ids=[c['id']], case_names=[c['name']])
            created.append(c['id'])
        name = str(data.get('name') or '').strip()[:80] or f"{'四组对照' if plan['kind'] == 'four_groups' else '牌号对照'} {utc_now()[:16].replace('T', ' ')}"
        self.store.freeze(folder, dict(plan, id=record_id, comparison=plan['kind'], kind='comparison', name=name, created_utc=utc_now()))
        waiting = [i['case_ids'][0] for i in plan['items'] if i['status'] == 'pending']
        for cid in created + [c for c in waiting if (self.motor.cases.state(c) or {}).get('status') == 'prepared']:
            self.motor.submit(cid)
        return self.get(record_id)

    # ---------- results ----------
    def get(self, record_id):
        m = self.store.manifest(record_id)
        w, analysis = motor_weights(m['focus']), default_cycles(m['machine'])
        cells = []
        for item in m['items']:
            sums = [s for s in (self.motor.summary(i, analysis) for i in item['case_ids']) if s]
            states = [(self.motor.cases.state(i) or {}).get('status') for i in item['case_ids']]
            cells.append(dict(item, states=states, cycles=[c for s in sums for c in s['per_cycle']],
                              B800_RD_T=next((s['B800_RD_T'] for s in sums if s['B800_RD_T']), None)))
        base = {c['load_A']: mean_indicators(c['cycles']) for c in cells if c['fill']['kind'] == 'vacuum' and c['cycles']}
        rows = []
        for c in cells:
            cyc = c.pop('cycles')
            c['n_cycles'] = len(cyc)
            if cyc:
                c.update(mean_indicators(cyc))
                if c['fill']['kind'] != 'vacuum' and c['load_A'] in base:
                    r = evaluate_cycles(cyc, base[c['load_A']], w)
                    c.update({k: r[k] for k in ('delta', 'F', 'F_min', 'F_max', 'relation')})
            rows.append(c)
        return dict(m, rows=rows, weights=w, labels={k: v[0] for k, v in MOTOR_PREFERENCES.items()},
                    done=all(r['n_cycles'] for r in rows), failed=[n for r in rows for n, s in zip(r['case_names'], r['states'])
                                                                   if s in ('failed', 'interrupted')])

    def list(self):
        return [self.store.manifest(i, verify=False) for i in self.store.ids()]
