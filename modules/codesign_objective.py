"""Objective function of the co-design platform (thesis section 2.6.3).

F = sum_k w_k u_k,  u_k = delta_k / delta_ref_k,  w_k = r_k / sum_j r_j

Motor side: delta_k is the change of an indicator relative to the no-fill design, improvement
positive, in %: mean torque, RMS ripple, first and second slot-harmonic torque (orders 9/18 for
case 1, 12/24 for case 2). delta_ref is the largest absolute change of that indicator over the nine
M-6 load cases of the two thesis motors, so |u_k| <= 1 there. F > 0: filling is better than no fill.

Material side: RD B800, RD B800 - TD B800 (both scaled by their range over the trusted textures)
and prediction credibility 1 - d_support / 0.2, all maximised.

r_k is the importance on the AHP 1-9 scale: the preferred indicators get `focus` (default 3), the
others 1. The pairwise matrix a_ij = r_i / r_j is consistent, so w is its eigenvector.
"""
import math

METRICS = ('T_avg', 'rms_pct', 'slot1', 'slot2')
METRIC_LABELS = dict(T_avg='平均转矩', rms_pct='均方根脉动', slot1='一阶槽谐波', slot2='二阶槽谐波')
SLOT_HARMONICS = dict(case1=(9, 18), case2=(12, 24))
MOTOR_REF_PCT = dict(T_avg=3.4962744, rms_pct=19.4460478, slot1=35.0806379, slot2=17.0868680)
FOCUS = 3.0
MOTOR_PREFERENCES = dict(balanced=('均衡', ()), torque=('高转矩优先', ('T_avg',)), ripple=('低脉动优先', ('rms_pct',)),
                         slot=('低槽谐波优先', ('slot1', 'slot2')))
MATERIAL_METRICS = ('B800_RD', 'dB', 'credibility')
MATERIAL_PREFERENCES = dict(balanced=('均衡', ()), permeability=('高导磁优先', ('B800_RD',)),
                            directional=('强方向性优先', ('dB',)), credible=('预测可靠优先', ('credibility',)))


def check_focus(value):
    v = FOCUS if value in (None, '') else float(value)
    if not math.isfinite(v) or not 1 <= v <= 9:
        raise ValueError('侧重指标的重要度需为 1–9')
    return v


def weights(metrics, preferred, focus=FOCUS):
    r = {k: (focus if k in preferred else 1.0) for k in metrics}
    total = sum(r.values())
    return {k: v / total for k, v in r.items()}


def motor_weights(focus=FOCUS):
    return {p: weights(METRICS, pref, focus) for p, (_, pref) in MOTOR_PREFERENCES.items()}


def material_weights(focus=FOCUS):
    return {p: weights(MATERIAL_METRICS, pref, focus) for p, (_, pref) in MATERIAL_PREFERENCES.items()}


def indicators(cycle, machine):
    """The four motor indicators of one per-cycle metric row (codesign_metrics.cycle_metrics)."""
    h1, h2 = SLOT_HARMONICS[machine]
    return dict(T_avg=cycle['T_avg'], rms_pct=cycle['rms_pct'], slot1=cycle[f'H{h1}'], slot2=cycle[f'H{h2}'])


def mean_indicators(rows):
    return {k: sum(r[k] for r in rows) / len(rows) for k in METRICS}


def improvements(value, base):
    """Change relative to the no-fill design in %, improvement positive."""
    if any(not base[k] for k in METRICS):
        raise ValueError('不填充基准的指标为 0，无法计算相对变化')
    d = {k: 100 * (1 - value[k] / base[k]) for k in METRICS}
    d['T_avg'] = -d['T_avg']
    return d


def objective(delta, w, ref=MOTOR_REF_PCT):
    return sum(w[k] * delta[k] / ref[k] for k in METRICS)


def relation(delta):
    """Pareto relation between a fill design and no fill (all changes zero)."""
    v = [delta[k] for k in METRICS]
    if all(x >= 0 for x in v) and any(x > 0 for x in v):
        return 'fill_dominates'
    if all(x <= 0 for x in v) and any(x < 0 for x in v):
        return 'nofill_dominates'
    return 'trade_off'


def info(focus=FOCUS):
    return dict(focus=focus, motor=dict(metrics=METRIC_LABELS, ref_pct=MOTOR_REF_PCT, weights=motor_weights(focus),
                                        labels={k: v[0] for k, v in MOTOR_PREFERENCES.items()}, slot_harmonics=SLOT_HARMONICS),
                material=dict(metrics=dict(B800_RD='轧向 B800', dB='轧向与横向 B800 之差', credibility='预测可信度'),
                              weights=material_weights(focus), labels={k: v[0] for k, v in MATERIAL_PREFERENCES.items()}))


def round3(value):
    """Displayed and exported numbers carry at most three decimals."""
    if isinstance(value, bool) or not isinstance(value, float):
        return value
    return round(value, 3) + 0.0
