"""Design study: screen insert materials and textures on a motor case with the objective function F.

Definitions as in thesis sections 2.6.3 and 4.2.4:

- indicators: mean torque, RMS ripple, first and second slot-harmonic torque; changes are relative to the
  mean of all valid no-fill cycles, improvement positive (codesign_objective);
- F is computed for the four performance preferences; `preference` selects the one used for the recommendation;
- screening: mean-torque change >= -1 % and RMS ripple lower than no fill;
- solved candidates are evaluated per valid cycle (cycles with outliers are left out; case 2 uses its last cycle);
- sampled textures are extrapolated by a linear regression of the per-cycle indicators and F of the GO basis
  cases on the insert RD B800, with a 1-sigma band from the residual standard deviation (ddof = 2);
- trusted texture = support distance <= 0.2 and RD B800 inside the B800 range of the basis cases. The recommended
  texture is the trusted, screened texture with the smallest support distance; texture ranges per preference come
  from codesign_pareto.

Studies saved before the objective function was introduced keep their own score S and stay readable.
"""
import json

import numpy as np

from modules.codesign_model import GRADES, PARAM_NAMES
from modules.codesign_objective import (METRICS, MOTOR_PREFERENCES, MOTOR_REF_PCT, check_focus, improvements,
                                        mean_indicators, motor_weights, objective, relation)
from modules.codesign_store import RecordStore, utc_now, write_text_lf

DT_MIN = -1.0
GO_B800_MIN = 1.7   # basis cases are GO fills; non-oriented steel (B800 ~ 1.5 T) is not in the regression
Q_LEVELS = (0.80, 0.84, 0.88, 0.92, 0.95)


def texture_line(reference, q_levels=Q_LEVELS, si=3.1):
    """Textures along the grade trend: theta0 and s from linear fits of the grades against q."""
    P = np.array([reference.params[g] for g in GRADES])
    k0, k1 = np.polyfit(P[:, 0], P[:, 1], 1), np.polyfit(P[:, 0], P[:, 2], 1)
    out = []
    for i, q in enumerate(q_levels):
        q = float(q)
        out.append(dict(name=f'X{i + 1}', q=q, theta0_deg=round(float(np.polyval(k0, q)), 3),
                        s_deg=round(float(np.polyval(k1, q)), 3), Si_pct=float(si)))
    return out


def default_cycles(machine):
    """Thesis rule (section 2.5.2): case 1 averages all valid cycles, case 2 takes its last cycle."""
    return 'last' if machine == 'case2' else 'valid'


def passes(delta, dt_min=DT_MIN):
    return bool(delta['T_avg'] >= dt_min and delta['rms_pct'] > 0)


def evaluate_cycles(cycles, base, weights):
    """Mean indicators, changes and F (mean and per-cycle range) of a design against the no-fill indicators."""
    per = []
    for c in cycles:
        d = improvements(c, base)
        per.append(dict({k: c[k] for k in METRICS}, cycle=c['cycle'], delta=d, F={p: objective(d, w) for p, w in weights.items()}))
    mean = mean_indicators(cycles)
    d = improvements(mean, base)
    return dict(mean, per_cycle=per, delta=d, F={p: objective(d, w) for p, w in weights.items()},
                F_min={p: min(c['F'][p] for c in per) for p in weights}, F_max={p: max(c['F'][p] for c in per) for p in weights},
                relation=relation(d))


class Regression:
    """Linear fits of per-cycle quantities against the insert RD B800."""

    def __init__(self, b800, values):
        b = np.asarray(b800, float)
        if len({round(v, 9) for v in b}) < 2 or len(b) < 3:
            raise ValueError('外推至少需要两个不同 B800 的基准材料、共 3 个以上有效周期')
        self.fits, self.sigma = {}, {}
        for k, v in values.items():
            p = np.polyfit(b, v, 1)
            self.fits[k], self.sigma[k] = p, float(np.std(np.asarray(v) - np.polyval(p, b), ddof=2))
        self.n, self.b_range = len(b), (float(b.min()), float(b.max()))

    def predict(self, key, b800):
        return float(np.polyval(self.fits[key], b800))

    def spec(self):
        return dict(n_cycles=self.n, B800_range_T=list(self.b_range),
                    fits={k: dict(slope_per_T=float(p[0]), intercept=float(p[1]), sigma=self.sigma[k]) for k, p in self.fits.items()})


def run_study(motor, evaluator, data):
    """motor: CodesignMotor; evaluator: TextureEvaluator (may lack engines if no textures requested)."""
    pref = data.get('preference') or 'balanced'
    if pref not in MOTOR_PREFERENCES:
        raise ValueError('未知性能取向：' + str(pref))
    focus = check_focus(data.get('focus'))
    weights = motor_weights(focus)
    dt_min = float(data.get('dT_min_pct', DT_MIN))
    base_ids, cand_ids = data.get('baseline') or [], data.get('candidates') or []
    if not base_ids or not cand_ids:
        raise ValueError('请至少选择一个不填充基准算例和一个候选算例')
    machines = {motor.cases.manifest(i, verify=False)['machine'] for i in base_ids + cand_ids}
    if len(machines) != 1:
        raise ValueError('基准与候选需为同一电机算例')
    machine = machines.pop()
    analysis = data.get('cycles') or default_cycles(machine)
    base = [motor.summary(i, analysis) for i in base_ids]
    cands = [motor.summary(i, analysis) for i in cand_ids]
    if any(s is None for s in base + cands):
        raise ValueError('所选算例中有尚未完成的算例')
    loads = {s['ipeak'] for s in base + cands}
    if len(loads) != 1:
        raise ValueError('基准与候选的电流工况不一致：' + '、'.join(sorted(loads)))
    if any(s['fill']['kind'] != 'vacuum' for s in base):
        raise ValueError('基准算例应为不填充（vacuum）')
    bcyc = [c for s in base for c in s['per_cycle']]
    if not bcyc:
        raise ValueError('基准算例没有有效周期')
    b0 = mean_indicators(bcyc)
    rows = []
    for s in cands:
        row = dict(case_id=s['id'], name=s['name'], kind='solved', fill=s['fill'], B800_RD_T=s['B800_RD_T'])
        if not s['per_cycle']:
            rows.append(dict(row, error='没有有效周期'))
            continue
        row.update(evaluate_cycles(s['per_cycle'], b0, weights), cycles_used=s['cycles_used'], cycles_flagged=s['cycles_flagged'])
        rows.append(dict(row, passes=passes(row['delta'], dt_min)))
    solved = [r for r in rows if 'per_cycle' in r]
    basis_ids = data.get('basis')
    if basis_ids is None:
        basis = [r for r in solved if r['B800_RD_T'] and r['B800_RD_T'] >= GO_B800_MIN and r['fill']['kind'] != 'vacuum']
    else:
        basis = [r for r in solved if r['case_id'] in set(basis_ids)]
    if any(not r['B800_RD_T'] for r in basis):
        raise ValueError('外推基准中有算例缺少插片 B800（材料曲线不可读）')
    feasible = [r for r in solved if r['passes'] and r['F'][pref] > 0]
    best_solved = max(feasible, key=lambda r: r['F'][pref]) if feasible else None
    label = MOTOR_PREFERENCES[pref][0]
    decision = dict(fill=bool(feasible), best_case=best_solved['name'] if best_solved else None,
                    F=best_solved['F'][pref] if best_solved else None,
                    statement=f"{label}取向下推荐填充：{best_solved['name']}（{best_solved['fill'].get('name') or '—'}）通过筛选，F = {best_solved['F'][pref]:.3f}。" if feasible
                    else f'{label}取向下推荐不填充：没有候选方案同时通过筛选且 F > 0。')
    result = dict(created_utc=utc_now(), machine=machine, ipeak=loads.pop(), cycle_rule=analysis,
                  objective=dict(preference=pref, label=label, focus=focus, weights=weights, ref_pct=MOTOR_REF_PCT),
                  screening=dict(dT_min_pct=dt_min, rms_reduction_min_pct=0.0),
                  baseline=dict(b0, case_ids=base_ids, n_cycles=len(bcyc)), candidates=rows, decision=decision,
                  basis_case_ids=[r['case_id'] for r in basis])
    if len({tuple(s['protocol']) for s in base + cands}) > 1:
        result['protocol_note'] = '所选算例的步数、周期数或 B–H 平滑设置不完全相同，F 的差别中含有计算设置的影响；作结论时宜只选设置相同的算例。'
    textures = data.get('textures') or []
    if not textures:
        return result
    if len(basis) < 2:
        raise ValueError('外推取样织构至少需要两个 GO 基准算例')
    cyc = [(r['B800_RD_T'], c) for r in basis for c in r['per_cycle']]
    reg = Regression([b for b, _ in cyc], dict({k: [c[k] for _, c in cyc] for k in METRICS},
                                               **{'F_' + p: [c['F'][p] for _, c in cyc] for p in weights}))
    lo, hi = reg.b_range
    engine = data.get('engine') or ('surrogate' if evaluator.surrogate is not None else 'generator')
    from modules.codesign_materials import parse_texture
    sampled = []
    for i, (t, d) in enumerate(zip(textures, evaluator.scan([parse_texture(t) for t in textures], engine))):
        ind = {k: reg.predict(k, d['B800_RD_T']) for k in METRICS}
        delta = improvements(ind, b0)
        in_range = lo <= d['B800_RD_T'] <= hi
        sampled.append(dict(d, **ind, name=(t.get('name') if isinstance(t, dict) else None) or f'T{i + 1}', kind='hypothetical',
                            engine=engine, in_verified_B800=in_range, trusted=bool(d['in_support'] and in_range), delta=delta,
                            F={p: reg.predict('F_' + p, d['B800_RD_T']) for p in weights},
                            F_sigma={p: reg.sigma['F_' + p] for p in weights}, relation=relation(delta), passes=passes(delta, dt_min)))
    trusted = [h for h in sampled if h['trusted']]
    ok = [h for h in trusted if h['passes'] and h['F'][pref] > 0]
    rec = min(ok, key=lambda h: h['support_distance']) if ok else None
    best = max(ok, key=lambda h: h['F'][pref]) if ok else None
    sigma = reg.sigma['F_' + pref]
    dF = abs(float(reg.fits['F_' + pref][0])) * (hi - lo)
    flat = bool(dF <= sigma)
    inherit = None
    if rec is not None:
        near = min(basis, key=lambda r: abs(r['B800_RD_T'] - rec['B800_RD_T']))
        inherit = dict(texture=rec['name'], nearest_reference_grade=rec['nearest_grade'], nearest_verified_case=near['name'],
                       nearest_verified_B800_T=near['B800_RD_T'], verified_F_range=[min(r['F'][pref] for r in basis), max(r['F'][pref] for r in basis)],
                       can_inherit=flat,
                       statement=f"已验证的 B800 范围内 F 的变化 {dF:.3f} 不超过回归残差 1σ = {sigma:.3f}，填充的收益在可信织构范围内都能保持；"
                                 f"{rec['name']} 最接近的真实牌号为 {rec['nearest_grade']}。" if flat else
                                 f"已验证的 B800 范围内 F 的变化 {dF:.3f} 超过回归残差 1σ = {sigma:.3f}，建议对 {rec['name']} 单独做电机验证。")
    result.update(regression=reg.spec(), hypothetical=sampled,
                  trusted_range=dict(support_max=0.2, B800_RD_T=[lo, hi], textures=[h['name'] for h in trusted],
                                     q_range=[min(h['texture']['q'] for h in trusted), max(h['texture']['q'] for h in trusted)] if trusted else None,
                                     dF_across_range=dF, sigma_F=sigma, performance_flat=flat),
                  recommendation=dict(most_trusted=rec['name'] if rec else None, best_score=best['name'] if best else None,
                                      rule='可信、通过筛选且 F > 0 的取样织构中支持距离最小者'), inherit=inherit)
    return result


class DesignStudies:
    def __init__(self, root):
        self.store = RecordStore(root, 'tdes')

    def create(self, motor, evaluator, data):
        result = run_study(motor, evaluator, data)
        record_id, folder = self.store.new()
        write_text_lf(folder / 'study.json', json.dumps(result, ensure_ascii=False, indent=1))
        manifest = dict(id=record_id, kind='design_study', name=str(data.get('name') or record_id)[:80],
                        created_utc=result['created_utc'], machine=result['machine'], ipeak=result['ipeak'],
                        request={k: data.get(k) for k in ('baseline', 'candidates', 'basis', 'textures', 'engine',
                                                          'preference', 'focus', 'dT_min_pct', 'cycles')},
                        objective=dict(preference=result['objective']['preference'], label=result['objective']['label']),
                        decision=result['decision'], recommendation=result.get('recommendation'))
        self.store.freeze(folder, manifest, ['study.json'])
        return self.get(record_id)

    def get(self, record_id):
        m = self.store.manifest(record_id)
        m['study'] = json.loads(self.store.file(record_id, 'study.json').read_text(encoding='utf-8'))
        return m

    def list(self):
        return [self.store.manifest(i, verify=False) for i in self.store.ids()]
