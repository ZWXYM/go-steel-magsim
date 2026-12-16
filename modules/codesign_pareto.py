"""Recommended texture ranges and the material-side Pareto front (thesis section 4.4).

Trusted textures (support distance <= 0.2, same Latin-hypercube samples as the fast predictor's
training set) are scored with the material objective of codesign_objective; the recommended range of
a preference is the 5-95 % quantile of q, theta0 and s over the best 5 % of the samples. NSGA-II
searches (q, theta0, s, Si) on the fast predictor for the front of RD B800, RD - TD and credibility.
No motor solve is started here. Records are kept as trng_*.
"""
import hashlib
import json
from pathlib import Path

import numpy as np

from modules.codesign_materials import evaluator_identity
from modules.codesign_model import GRADES, PARAM_NAMES, nearest_grade
from modules.codesign_objective import (MATERIAL_METRICS, MATERIAL_PREFERENCES, check_focus, material_weights)
from modules.codesign_store import RecordStore, utc_now, write_text_lf
from modules.codesign_surrogate import BOX_HI, BOX_LO, SEED, SUPPORT_MAX, sample_inputs, support_distance

TOP_SHARE = 0.05
DEFAULTS = dict(n_samples=3000, population=200, generations=200)
FRONT_SEED = 20261215


def check_config(data):
    cfg = dict(DEFAULTS)
    for k, (lo, hi) in dict(n_samples=(200, 20000), population=(20, 500), generations=(0, 500)).items():
        v = data.get(k)
        if v in (None, ''):
            continue
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            raise ValueError(f'{k} 需为 {lo}–{hi} 的整数')
        cfg[k] = v
    cfg['focus'] = check_focus(data.get('focus'))
    return cfg


def b800_pair(H, curves):
    """RD B800 and RD - TD of curves shaped (textures, 2 directions, fields)."""
    b = np.array([[np.interp(800.0, np.asarray(H, float), c) for c in pair] for pair in curves])
    return b[:, 0], b[:, 0] - b[:, 1]


def indicators(predictor, X):
    curves, dist = predictor.predict(X)
    return (*b800_pair(predictor.H, curves), np.asarray(dist, float))


def sample_indicators(evaluator, X, engine, cache=None):
    """Indicators of the sampled textures. The correlation model needs about 0.1 s per texture, so its values are
    cached by grain library, reference set and samples."""
    P = evaluator.grade_params
    dist = np.array([support_distance(x, P) for x in X])
    path = None
    if engine == 'generator' and cache is not None:
        key = hashlib.sha256('|'.join((evaluator.library.sha256, evaluator.reference.sha256)).encode() + np.asarray(X).tobytes()).hexdigest()
        path = Path(cache) / f'samples_{key[:16]}.npz'
        if path.is_file():
            with np.load(path) as z:
                return z['rd'], z['db'], dist
    rd, db = b800_pair(evaluator.reference.H, evaluator.curves(X, engine))
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(path, rd=rd, db=db)
    return rd, db, dist


class Scale:
    """Range scaling of RD B800 and RD - TD over the sampled textures; credibility is 1 - d / 0.2."""

    def __init__(self, rd, db):
        self.rd, self.db = (float(rd.min()), float(rd.max())), (float(db.min()), float(db.max()))
        if self.rd[0] == self.rd[1] or self.db[0] == self.db[1]:
            raise ValueError('样本的磁化指标没有差别，无法归一化')

    def __call__(self, rd, db, dist):
        f = lambda v, r: (v - r[0]) / (r[1] - r[0])
        return np.column_stack([f(rd, self.rd), f(db, self.db), 1 - dist / SUPPORT_MAX])


def nondominated(V):
    return np.array([not (np.all(V >= v, 1) & np.any(V > v, 1)).any() for v in V])


def search_front(predictor, scale, population, generations, seed=FRONT_SEED):
    from pymoo.algorithms.moo.nsga2 import NSGA2
    from pymoo.core.problem import Problem
    from pymoo.optimize import minimize

    class Texture(Problem):
        def __init__(self):
            super().__init__(n_var=4, n_obj=3, n_ieq_constr=1, xl=BOX_LO, xu=BOX_HI)

        def _evaluate(self, x, out, *args, **kwargs):
            rd, db, dist = indicators(predictor, x)
            out['F'], out['G'] = -scale(rd, db, dist), dist - SUPPORT_MAX

    res = minimize(Texture(), NSGA2(pop_size=population), ('n_gen', generations), seed=seed, verbose=False)
    if res.X is None:
        raise ValueError('Pareto 搜索没有得到可信织构')
    return np.atleast_2d(res.X)


def recommend(evaluator, data, cache=None):
    cfg = check_config(data)
    reference, predictor = evaluator.reference, evaluator.surrogate
    engine = data.get('engine') or evaluator.engines[0]
    if engine not in evaluator.engines:
        raise ValueError('该计算方式不可用：' + str(engine))
    params = [reference.params[g] for g in GRADES]
    X = sample_inputs(params, cfg['n_samples'], SEED)
    rd, db, dist = sample_indicators(evaluator, X, engine, cache)
    scale = Scale(rd, db)
    V = scale(rd, db, dist)
    near = lambda x: nearest_grade(reference, tuple(x))['grade']
    W = material_weights(cfg['focus'])
    point = lambda x, r, b, d, F: dict(texture=dict(zip(PARAM_NAMES, map(float, x))), B800_RD_T=float(r),
                                       B800_TD_T=float(r - b), dB_T=float(b), support_distance=float(d),
                                       nearest_grade=near(x), F=float(F))
    ranges = []
    for pref, (label, _) in MATERIAL_PREFERENCES.items():
        w = np.array([W[pref][k] for k in MATERIAL_METRICS])
        F = V @ w
        top = F >= np.quantile(F, 1 - TOP_SHARE)
        span = lambda v: [float(q) for q in np.quantile(v[top], [0.05, 0.95])]
        grades = [near(x) for x in X[top]]
        best_grade = max(sorted(set(grades)), key=grades.count)
        i = int(F.argmax())
        ranges.append(dict(preference=pref, label=label, weights=W[pref], n=int(top.sum()), q=span(X[:, 0]),
                           theta0_deg=span(X[:, 1]), s_deg=span(X[:, 2]), B800_RD_T=span(rd), dB_T=span(db),
                           support_distance_max=float(dist[top].max()), nearest_grade=best_grade,
                           nearest_grade_share=grades.count(best_grade) / len(grades),
                           best=point(X[i], rd[i], db[i], dist[i], F[i])))
    result = dict(created_utc=utc_now(), config=cfg, engine=engine, top_share=TOP_SHARE, support_max=SUPPORT_MAX, ranges=ranges,
                  scale=dict(B800_RD_T=scale.rd, dB_T=scale.db), correlation_RD_dB=float(np.corrcoef(rd, db)[0, 1]),
                  samples=dict(B800_RD_T=rd.tolist(), dB_T=db.tolist(), q=X[:, 0].tolist(), theta0_deg=X[:, 1].tolist()))
    g_rd, g_db = b800_pair(reference.H, evaluator.curves(params, engine))
    result['grades'] = [dict(name=g, q=float(p[0]), theta0_deg=float(p[1]), B800_RD_T=float(a), dB_T=float(b))
                        for g, p, a, b in zip(GRADES, params, g_rd, g_db)]
    if cfg['generations']:
        P = search_front(predictor, scale, cfg['population'], cfg['generations'])
        r, b, s = indicators(predictor, P)
        Vf = scale(r, b, s)
        scores = {p: Vf @ np.array([W[p][k] for k in MATERIAL_METRICS]) for p in MATERIAL_PREFERENCES}
        result['front'] = [dict(point(P[i], r[i], b[i], s[i], scores['balanced'][i]), credibility=float(Vf[i, 2]))
                           for i in np.argsort(r)]
        result['front_best'] = {p: point(P[i], r[i], b[i], s[i], F[i]) for p, F in scores.items() for i in [int(F.argmax())]}
    return result


class TextureRanges:
    def __init__(self, root):
        self.store, self.cache = RecordStore(root, 'trng'), Path(root) / 'cache'

    def create(self, evaluator, data):
        predictor = evaluator.surrogate
        if predictor is None:
            raise ValueError('尚无可用的快速预测器；请先导入或训练')
        result = recommend(evaluator, data, self.cache)
        record_id, folder = self.store.new()
        write_text_lf(folder / 'result.json', json.dumps(result, ensure_ascii=False))
        manifest = dict(id=record_id, kind='texture_range', created_utc=result['created_utc'], config=result['config'],
                        engine_identity=evaluator_identity(evaluator, result['engine']), surrogate_sha256=predictor.sha256, surrogate_id=getattr(predictor, 'record_id', None),
                        ranges=result['ranges'])
        self.store.freeze(folder, manifest, ['result.json'])
        return self.get(record_id)

    def get(self, record_id):
        m = self.store.manifest(record_id)
        m['result'] = json.loads(self.store.file(record_id, 'result.json').read_text(encoding='utf-8'))
        return m

    def list(self):
        return [self.store.manifest(i, verify=False) for i in self.store.ids()]
