"""Crystal-structure / magnetic-property correlation model (surrogate module, part 1).

Engineering curves of a target texture are a weighted sum of the four reference
grades' engineering curves. The weights are ridge weights on the micromagnetic
direction feature of the same direction (RD weights from the RD feature, TD
weights from the TD feature), capped in L1 norm, with no native-curve term
(beta = 0). The ridge parameter is chosen by leave-one-grade-out loss on the
training grades. Outputs are guarded: J = B - mu0 H is clipped to [0, mu0 Ms],
made monotone and B(0) = 0.

The same code gives the whole-grade nested holdout of the thesis (each grade is
removed with both directions, lambda chosen on the remaining three).
"""
import csv
import hashlib
import json
from pathlib import Path

import numpy as np

from modules.codesign_equilibrium import MS, MU0
from modules.codesign_library import DIRS

REFERENCE_DIR = Path('calibration/pilot_20261003_n8')
GRADES = ('B23R075', 'B27R090', 'B27R095', 'B30P105')
SCALES = np.array([0.5, 10.0, 10.0, 0.2])  # standardization of (q, theta0, s, Si)
PARAM_NAMES = ('q', 'theta0_deg', 's_deg', 'Si_pct')
LAMBDAS = (0.0, 0.1, 1.0)
WEIGHT_CAP = 3.0
J_CAP = MU0 * MS


def guard_B(H, B):
    J = np.clip(np.asarray(B, dtype=float) - MU0 * H, 0, J_CAP)
    J = np.maximum.accumulate(J)
    out = MU0 * H + J
    if H[0] == 0:
        out[0] = 0.0
    return out


def curve_errors(H, pred, ref):
    """RMSE over the 16 nodes with H >= 100 A/m and the error at 800 A/m (T)."""
    e = np.asarray(pred) - np.asarray(ref)
    act = H >= 100
    return float(np.sqrt(np.mean(e[act] ** 2))), float(np.interp(800, H, e))


def cap_weights(w, cap=WEIGHT_CAP):
    if np.abs(w).sum() <= cap + 1e-12:
        return w
    eqw = np.full_like(w, 1 / len(w))
    lo, hi = 0.0, 1.0
    for _ in range(60):
        t = (lo + hi) / 2
        if np.abs(eqw + t * (w - eqw)).sum() <= cap:
            lo = t
        else:
            hi = t
    return eqw + lo * (w - eqw)


def ridge_weights(train_features, target_feature, lam):
    v = np.asarray(train_features, dtype=float) / 0.1
    z = v - v.mean()
    w = 1 / len(v) + (target_feature / 0.1 - v.mean()) * z / ((z * z).sum() + lam)
    return cap_weights(w)


def reference_root(project, root=None):
    """Folder holding calibration/pilot_20261003_n8: the program copy, else the thesis root."""
    for base in (project, root):
        if base is not None and (Path(base) / REFERENCE_DIR / 'manifest.json').is_file():
            return Path(base)
    raise ValueError('找不到参考曲线 calibration/pilot_20261003_n8（程序目录与资源目录中都没有）')


class ReferenceSet:
    """Engineering reference curves and nominal parameters of the reference grades."""

    def __init__(self, H, curves, raw, params, sources):
        self.H, self.curves, self.raw, self.params, self.sources = H, curves, raw, params, sources
        blob = json.dumps(dict(H=H.tolist(), curves={f'{g}_{d}': c.tolist() for (g, d), c in curves.items()},
                               params=params), sort_keys=True).encode()
        self.sha256 = hashlib.sha256(blob).hexdigest()

    @classmethod
    def load(cls, root):
        base = Path(root) / REFERENCE_DIR
        manifest_path, table_path = base / 'manifest.json', base / 'curve_comparison.csv'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        if manifest.get('H_axis') not in (None, 'physical_A_per_m'):
            raise ValueError('参考曲线不是物理 H 轴')
        params = {}
        for m in manifest['materials']:
            p = m['params']
            params[m['grade']] = (float(p['f_Goss']), float(p['theta_0_deg']), float(p['halfwidth_deg']),
                                  float(p['Si_content']))
        with open(table_path, encoding='utf-8-sig') as stream:
            rows = list(csv.DictReader(stream))
        curves, raw, H = {}, {}, None
        for g in GRADES:
            if g not in params:
                raise ValueError('参考记录缺少牌号参数：' + g)
            for d in DIRS:
                r = [x for x in rows if x['grade'] == g and x['direction'] == d]
                h = np.array([float(x['H_A_per_m']) for x in r])
                if H is None:
                    H = h
                if len(r) != 26 or not np.array_equal(h, H):
                    raise ValueError(f'{g} {d} 参考曲线节点不符')
                curves[g, d] = np.array([float(x['B_reference_T']) for x in r])
                raw[g, d] = np.array([float(x['B_raw_T']) for x in r])
        sources = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (manifest_path, table_path)}
        return cls(H, curves, raw, {g: params[g] for g in GRADES}, sources)

    def info(self):
        return dict(grades=list(GRADES), params={g: dict(zip(PARAM_NAMES, p)) for g, p in self.params.items()},
                    H_A_per_m=self.H.tolist(), source_files=self.sources, reference_sha256=self.sha256,
                    status='existing_processed_catalog_reference_not_batch_measurement')


class CorrelationModel:
    """Feature-ridge correlation model refitted on a set of training grades."""

    def __init__(self, reference, library, train=GRADES, lam=None):
        self.ref, self.lib = reference, library
        if not np.allclose(reference.H, library.H):
            raise ValueError('参考曲线与晶粒库场强节点不符')
        self.H = reference.H
        self.train = tuple(train)
        if len(self.train) < 2 or set(self.train) - set(GRADES):
            raise ValueError('训练牌号至少两个且须为参考牌号')
        self._features = {}
        for g in GRADES:
            self._features[g] = self.texture_features(reference.params[g])
        self.lam, self.selection_loss = (lam, None) if lam is not None else self.select_lambda(self.train)

    def texture_features(self, x):
        q, t0, s, si = x
        B, _ = self.lib.integrate(q, t0, s, si, 'grain')
        return self.lib.feature(B)

    def _predict_with(self, train, lam, feats):
        out = []
        for i, d in enumerate(DIRS):
            w = ridge_weights([self._features[g][i] for g in train], feats[i], lam)
            B = sum(wj * self.ref.curves[g, d] for wj, g in zip(w, train))
            out.append((guard_B(self.H, B), w))
        return out

    def select_lambda(self, grades):
        best, best_loss = None, np.inf
        for lam in LAMBDAS:
            losses = []
            for inner in grades:
                tr = [g for g in grades if g != inner]
                for i, (p, _) in enumerate(self._predict_with(tr, lam, self._features[inner])):
                    r, e8 = curve_errors(self.H, p, self.ref.curves[inner, DIRS[i]])
                    losses.append(r + abs(e8))
            loss = float(np.mean(losses))
            if loss < best_loss - 1e-15:
                best, best_loss = lam, loss
        return best, best_loss

    def predict(self, x, with_details=False):
        feats = self.texture_features(x)
        res = self._predict_with(self.train, self.lam, feats)
        B = np.array([p for p, _ in res])
        if not with_details:
            return B
        return B, dict(features_T={d: float(feats[i]) for i, d in enumerate(DIRS)},
                       weights={d: dict(zip(self.train, map(float, res[i][1]))) for i, d in enumerate(DIRS)})

    def spec(self):
        return dict(form='feature_ridge_beta0', train_grades=list(self.train), ridge_lambda=self.lam,
                    selection_loss=self.selection_loss, weight_cap_L1=WEIGHT_CAP,
                    saturation_polarization_T=J_CAP, library_sha256=self.lib.sha256,
                    reference_sha256=self.ref.sha256, feature_band_A_per_m=[100.0, 3000.0],
                    K1_of_Si='48000 - 4000*Si J/m3')


def nested_holdout(reference, library):
    """Whole-grade nested holdout: per grade, lambda chosen on the other three."""
    rows = []
    for target in GRADES:
        train = [g for g in GRADES if g != target]
        model = CorrelationModel(reference, library, train)
        B, details = model.predict(reference.params[target], with_details=True)
        for i, d in enumerate(DIRS):
            r, e8 = curve_errors(reference.H, B[i], reference.curves[target, d])
            rows.append(dict(grade=target, direction=d, rmse16_T=r, B800_error_T=e8, ridge_lambda=model.lam,
                             weights=details['weights'][d], predicted_B_T=B[i].tolist(),
                             reference_B_T=reference.curves[target, d].tolist()))
    r = np.array([x['rmse16_T'] for x in rows])
    e = np.array([abs(x['B800_error_T']) for x in rows])
    summary = dict(mean_rmse16_T=float(r.mean()), max_abs_B800_error_T=float(e.max()),
                   RD_mean_T=float(np.mean([x['rmse16_T'] for x in rows if x['direction'] == 'RD'])),
                   TD_mean_T=float(np.mean([x['rmse16_T'] for x in rows if x['direction'] == 'TD'])),
                   n_B800_below_0p05=int((e < 0.05).sum()), n_directions=len(rows))
    return dict(summary=summary, rows=rows, H_A_per_m=reference.H.tolist(),
                library_sha256=library.sha256, reference_sha256=reference.sha256)


def standardized(x):
    return np.asarray(x, dtype=float) / SCALES


def nearest_grade(reference, x):
    z = standardized(x)
    d = {g: float(np.linalg.norm(z - standardized(p))) for g, p in reference.params.items()}
    g = min(d, key=d.get)
    return dict(grade=g, standardized_distance=d[g], all=d)
