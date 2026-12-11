"""Design study: screen and score insert materials and textures on a motor case.

Same definitions as thesis figure 4.16 (section 2.6.3):

- score S = w_r * r_T + w_T * g_T, with r_T = 100 (1 - rms / rms0) the RMS-ripple
  reduction and g_T = 100 (T / T0 - 1) the mean-torque change relative to the
  no-fill baseline (T0, rms0 = means over all valid baseline cycles);
- default weights are the AHP weights of ripple (0.478) and mean torque (0.138)
  renormalised: w_r = 0.776, w_T = 0.224;
- screening: g_T >= -1 % and r_T > 0;
- solved candidates are scored per valid cycle (cycles with outliers are left out);
- hypothetical textures are extrapolated by a linear regression of the per-cycle
  T_avg and rms_pct of the GO basis cases on the insert RD B800, with a 1-sigma
  band from the residual standard deviation (ddof = 2);
- trusted texture = support distance <= 0.2 and RD B800 inside the B800 range of
  the basis cases (the range whose motor results are verified). The recommended
  texture is the trusted, screened texture with the smallest support distance;
  its nearest reference grade is reported, and the study states whether motor
  performance over the trusted range is flat enough that verified results can be
  inherited (regression change across the range within the 1-sigma noise).
"""
import math

import numpy as np

from modules.codesign_model import GRADES, PARAM_NAMES
from modules.codesign_store import RecordStore, utc_now

W_RIPPLE, W_TORQUE = 0.478 / (0.478 + 0.138), 0.138 / (0.478 + 0.138)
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


def score(T, rms, T0, rms0, wr=W_RIPPLE, wt=W_TORQUE):
    g = 100 * (T / T0 - 1)
    r = 100 * (1 - rms / rms0)
    return g, r, wr * r + wt * g


def passes(g, r, dt_min=DT_MIN):
    return bool(g >= dt_min and r > 0)


class Regression:
    def __init__(self, rows):
        if len({round(r['B800'], 9) for r in rows}) < 2 or len(rows) < 3:
            raise ValueError('外推至少需要两个不同 B800 的基准材料、共 3 个以上有效周期')
        b = np.array([r['B800'] for r in rows])
        T = np.array([r['T_avg'] for r in rows])
        R = np.array([r['rms_pct'] for r in rows])
        self.pT, self.pR = np.polyfit(b, T, 1), np.polyfit(b, R, 1)
        self.sT = float(np.std(T - np.polyval(self.pT, b), ddof=2)) if len(rows) > 2 else 0.0
        self.sR = float(np.std(R - np.polyval(self.pR, b), ddof=2)) if len(rows) > 2 else 0.0
        self.n = len(rows)
        self.b_range = (float(b.min()), float(b.max()))

    def predict(self, b800):
        return float(np.polyval(self.pT, b800)), float(np.polyval(self.pR, b800))

    def spec(self):
        return dict(T_slope_per_T=float(self.pT[0]), T_intercept=float(self.pT[1]), T_sigma=self.sT,
                    rms_slope_per_T=float(self.pR[0]), rms_intercept=float(self.pR[1]), rms_sigma=self.sR,
                    n_cycles=self.n, B800_range_T=list(self.b_range))


def run_study(motor, evaluator, data):
    """motor: CodesignMotor; evaluator: TextureEvaluator (may lack engines if no textures requested)."""
    wr = float(data.get('w_ripple', W_RIPPLE))
    wt = float(data.get('w_torque', 1 - wr if 'w_ripple' in data else W_TORQUE))
    if not (0 <= wr <= 1 and 0 <= wt <= 1 and abs(wr + wt - 1) < 1e-6):
        raise ValueError('权重需在 0–1 之间且和为 1')
    dt_min = float(data.get('dT_min_pct', DT_MIN))
    analysis = data.get('cycles', 'valid')
    base_ids, cand_ids = data.get('baseline') or [], data.get('candidates') or []
    if not base_ids or not cand_ids:
        raise ValueError('请至少选择一个不填充基准算例和一个候选算例')
    base = [motor.summary(i, analysis) for i in base_ids]
    cands = [motor.summary(i, analysis) for i in cand_ids]
    if any(s is None for s in base + cands):
        raise ValueError('所选算例中有尚未完成的算例')
    machines = {s['machine'] for s in base + cands}
    if len(machines) != 1:
        raise ValueError('基准与候选需为同一电机算例')
    loads = {s['ipeak'] for s in base + cands}
    if len(loads) != 1:
        raise ValueError('基准与候选的电流工况不一致：' + '、'.join(sorted(loads)))
    if any(s['fill']['kind'] != 'vacuum' for s in base):
        raise ValueError('基准算例应为不填充（vacuum）')
    bcyc = [c for s in base for c in s['per_cycle']]
    if not bcyc:
        raise ValueError('基准算例没有有效周期')
    T0 = sum(c['T_avg'] for c in bcyc) / len(bcyc)
    R0 = sum(c['rms_pct'] for c in bcyc) / len(bcyc)
    rows = []
    for s in cands:
        per = []
        for c in s['per_cycle']:
            g, r, sc = score(c['T_avg'], c['rms_pct'], T0, R0, wr, wt)
            per.append(dict(cycle=c['cycle'], T_avg=c['T_avg'], rms_pct=c['rms_pct'], g_T=g, r_T=r, S=sc))
        if not per:
            rows.append(dict(case_id=s['id'], name=s['name'], kind='solved', fill=s['fill'], B800_RD_T=s['B800_RD_T'],
                             error='没有有效周期'))
            continue
        m = lambda k: sum(p[k] for p in per) / len(per)
        rows.append(dict(case_id=s['id'], name=s['name'], kind='solved', fill=s['fill'], B800_RD_T=s['B800_RD_T'],
                         cycles_used=s['cycles_used'], cycles_flagged=s['cycles_flagged'], per_cycle=per,
                         T_avg=m('T_avg'), rms_pct=m('rms_pct'), g_T=m('g_T'), r_T=m('r_T'), S=m('S'),
                         S_min=min(p['S'] for p in per), S_max=max(p['S'] for p in per),
                         passes=passes(m('g_T'), m('r_T'), dt_min)))
    basis_ids = data.get('basis')
    if basis_ids is None:
        basis = [r for r in rows if 'per_cycle' in r and r['B800_RD_T'] and r['B800_RD_T'] >= GO_B800_MIN
                 and r['fill']['kind'] != 'vacuum']
    else:
        basis = [r for r in rows if r['case_id'] in set(basis_ids) and 'per_cycle' in r]
    if any(not r['B800_RD_T'] for r in basis):
        raise ValueError('外推基准中有算例缺少插片 B800（材料曲线不可读）')
    result = dict(created_utc=utc_now(), machine=machines.pop(), ipeak=loads.pop(), weights=dict(w_ripple=wr, w_torque=wt),
                  screening=dict(dT_min_pct=dt_min, r_T_min_pct=0.0), cycle_rule=analysis,
                  baseline=dict(case_ids=base_ids, n_cycles=len(bcyc), T0=T0, rms0=R0), candidates=rows,
                  basis_case_ids=[r['case_id'] for r in basis])
    textures = data.get('textures') or []
    if not textures:
        return result
    if len(basis) < 2:
        raise ValueError('外推假想织构至少需要两个 GO 基准算例')
    reg = Regression([dict(B800=r['B800_RD_T'], T_avg=p['T_avg'], rms_pct=p['rms_pct'])
                      for r in basis for p in r['per_cycle']])
    lo, hi = reg.b_range
    engine = data.get('engine', 'surrogate' if evaluator.surrogate is not None else 'generator')
    from modules.codesign_materials import parse_texture
    X = [parse_texture(t) for t in textures]
    described = evaluator.scan(X, engine)
    hyp = []
    for t, d in zip(textures, described):
        T, R = reg.predict(d['B800_RD_T'])
        g, r, sc = score(T, R, T0, R0, wr, wt)
        sig = math.hypot(wr * 100 * reg.sR / R0, wt * 100 * reg.sT / T0)
        in_range = lo <= d['B800_RD_T'] <= hi
        hyp.append(dict(name=t.get('name') if isinstance(t, dict) else None, kind='hypothetical', engine=engine,
                        texture=d['texture'], support_distance=d['support_distance'], in_support=d['in_support'],
                        B800_RD_T=d['B800_RD_T'], B800_TD_T=d['B800_TD_T'], in_verified_B800=in_range,
                        trusted=bool(d['in_support'] and in_range), nearest_grade=d['nearest_grade'],
                        nearest_grade_distance=d['nearest_grade_distance'],
                        T_avg=T, rms_pct=R, g_T=g, r_T=r, S=sc, S_sigma=sig, passes=passes(g, r, dt_min)))
    for i, h in enumerate(hyp):
        h['name'] = h['name'] or f'T{i + 1}'
    trusted = [h for h in hyp if h['trusted']]
    ok = [h for h in trusted if h['passes']]
    rec = min(ok, key=lambda h: h['support_distance']) if ok else None
    best = max(ok, key=lambda h: h['S']) if ok else None
    dT = abs(reg.pT[0]) * (hi - lo)
    dR = abs(reg.pR[0]) * (hi - lo)
    dS = abs(wr * 100 * (-reg.pR[0]) / R0 + wt * 100 * reg.pT[0] / T0) * (hi - lo)
    sig = math.hypot(wr * 100 * reg.sR / R0, wt * 100 * reg.sT / T0)
    flat = bool(dS <= sig)
    verified = sorted(basis, key=lambda r: r['B800_RD_T'])
    inherit = None
    if rec is not None:
        nearest_case = min(basis, key=lambda r: abs(r['B800_RD_T'] - rec['B800_RD_T']))
        inherit = dict(texture=rec['name'], nearest_reference_grade=rec['nearest_grade'],
                       nearest_verified_case=nearest_case['name'], nearest_verified_B800_T=nearest_case['B800_RD_T'],
                       verified_S_range=[min(r['S'] for r in verified), max(r['S'] for r in verified)],
                       can_inherit=flat,
                       statement=(f"可信范围内电机评分随 B800 的变化 {dS:.2f} 不超过重复噪声 1σ={sig:.2f}，"
                                  f"范围内的牌号或织构可直接继承已验证的电机性能；{rec['name']} 最接近的真实牌号为 {rec['nearest_grade']}。")
                       if flat else
                       (f"可信范围内电机评分随 B800 的变化 {dS:.2f} 超过重复噪声 1σ={sig:.2f}，"
                        f"建议对 {rec['name']} 单独做电机验证。"))
    result.update(regression=reg.spec(), hypothetical=hyp,
                  trusted_range=dict(support_max=0.2, B800_RD_T=[lo, hi],
                                     textures=[h['name'] for h in trusted],
                                     q_range=[min(h['texture']['q'] for h in trusted), max(h['texture']['q'] for h in trusted)] if trusted else None,
                                     dT_across_range=dT, drms_across_range=dR, dS_across_range=dS, sigma_S=sig,
                                     performance_flat=flat),
                  recommendation=dict(most_trusted=rec['name'] if rec else None, best_score=best['name'] if best else None,
                                      rule='可信且通过筛选的织构中支持距离最小者'),
                  inherit=inherit)
    return result


class DesignStudies:
    def __init__(self, root):
        self.store = RecordStore(root, 'tdes')

    def create(self, motor, evaluator, data):
        result = run_study(motor, evaluator, data)
        record_id, folder = self.store.new()
        import json
        (folder / 'study.json').write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding='utf-8')
        manifest = dict(id=record_id, kind='design_study', name=str(data.get('name') or record_id)[:80],
                        created_utc=result['created_utc'], machine=result['machine'], ipeak=result['ipeak'],
                        request={k: data.get(k) for k in ('baseline', 'candidates', 'basis', 'textures', 'engine',
                                                          'w_ripple', 'w_torque', 'dT_min_pct', 'cycles')},
                        recommendation=result.get('recommendation'))
        self.store.freeze(folder, manifest, ['study.json'])
        return self.get(record_id)

    def get(self, record_id):
        import json
        m = self.store.manifest(record_id)
        m['study'] = json.loads(self.store.file(record_id, 'study.json').read_text(encoding='utf-8'))
        return m

    def list(self):
        return [self.store.manifest(i, verify=False) for i in self.store.ids()]
