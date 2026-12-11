"""XGBoost fast predictor and support distance (surrogate module, part 2).

The correlation model is the generator. Training textures x = (q, theta0, s, Si)
are Latin-hypercube samples in a box around the reference grades, kept only when
their standardized distance to the convex hull of the reference grades is at most
SUPPORT_MAX. Targets are J = B - mu0 H on the 25 nodes with H > 0 for RD and TD
(50 outputs). Hyper-parameters are chosen on a validation split; outputs are
guarded like the generator.

The support distance is reported with every prediction. It is the trust measure of
the platform: predictions with a distance above SUPPORT_MAX are outside the
region the reference grades cover.
"""
import hashlib
import json
import time
from pathlib import Path

import numpy as np
from scipy.optimize import nnls
from scipy.stats import qmc

from modules.codesign_equilibrium import MU0
from modules.codesign_library import DIRS
from modules.codesign_model import GRADES, PARAM_NAMES, SCALES, CorrelationModel, curve_errors, guard_B

SEED = 20261208
SUPPORT_MAX = 0.2
BOX_LO = np.array([0.74, 2.0, 4.0, 2.95])
BOX_HI = np.array([0.95, 7.0, 9.0, 3.15])
DEFAULT_TRAINING = dict(n_samples=3000, seed=SEED, support_max=SUPPORT_MAX, box_lo=BOX_LO.tolist(),
                        box_hi=BOX_HI.tolist(), max_depth=[3, 5, 7], learning_rate=[0.05, 0.1],
                        n_estimators=3000, early_stopping_rounds=100, whole_grade_holdout=False, n_jobs=8)


def support_distance(x, grades_params):
    """Distance from texture x to the convex hull of the reference textures (standardized)."""
    z = np.asarray(x, dtype=float) / SCALES
    Z = np.array([np.asarray(p, dtype=float) / SCALES for p in grades_params])
    big = 1e3
    A = np.vstack([Z.T, big * np.ones(len(Z))])
    a, _ = nnls(A, np.r_[z, big])
    return float(np.linalg.norm(z - a @ Z))


def sample_inputs(params, n, seed, support_max=SUPPORT_MAX, lo=BOX_LO, hi=BOX_HI):
    keep, rng_seed = [], seed
    while len(keep) < n:
        X = qmc.scale(qmc.LatinHypercube(d=4, seed=rng_seed).random(20 * n), lo, hi)
        rng_seed += 1
        for x in X:
            if support_distance(x, params) <= support_max:
                keep.append(x)
                if len(keep) == n:
                    break
    return np.array(keep)


def targets(model, X):
    act = model.H > 0
    return np.array([(model.predict(x) - MU0 * model.H)[:, act].reshape(-1) for x in X])


def to_curves(Y, H):
    act = H > 0
    n = int(act.sum())
    out = np.zeros((len(Y), 2, len(H)))
    for k in range(2):
        out[:, k, act] = Y[:, k * n:(k + 1) * n] + MU0 * H[act]
        for i in range(len(Y)):
            out[i, k] = guard_B(H, out[i, k])
    return out


def _xgb():
    import xgboost
    return xgboost


def fit_xgb(Xtr, Ytr, Xva, Yva, cfg):
    xgb = _xgb()
    best = None
    for depth in cfg['max_depth']:
        for lr in cfg['learning_rate']:
            m = xgb.XGBRegressor(n_estimators=cfg['n_estimators'], max_depth=depth, learning_rate=lr, subsample=0.9,
                                 colsample_bytree=1.0, tree_method='hist', multi_strategy='one_output_per_tree',
                                 early_stopping_rounds=cfg['early_stopping_rounds'], random_state=cfg['seed'],
                                 n_jobs=cfg['n_jobs'])
            m.fit(Xtr, Ytr, eval_set=[(Xva, Yva)], verbose=False)
            rm = float(np.sqrt(np.mean((m.predict(Xva) - Yva) ** 2)))
            if best is None or rm < best[0]:
                best = (rm, depth, lr, m)
    return best


def curve_metrics(H, pred, true):
    act = H >= 100
    e = pred[..., act] - true[..., act]
    ss = np.sum((true[..., act] - true[..., act].mean(0)) ** 2)
    return dict(rmse16_T=float(np.sqrt(np.mean(e ** 2))), R2=float(1 - np.sum(e ** 2) / ss))


def validate_training_config(data):
    cfg = dict(DEFAULT_TRAINING)
    if data is None:
        return cfg
    if not isinstance(data, dict) or set(data) - set(DEFAULT_TRAINING):
        raise ValueError('训练配置字段无效')
    cfg.update(data)
    if type(cfg['n_samples']) is not int or not 100 <= cfg['n_samples'] <= 20000:
        raise ValueError('训练样本数需为 100–20000 的整数')
    if type(cfg['seed']) is not int or not isinstance(cfg['whole_grade_holdout'], bool):
        raise ValueError('随机种子或留出开关无效')
    if not 0 < float(cfg['support_max']) <= 1:
        raise ValueError('支持距离上限需在 (0, 1]')
    lo, hi = np.asarray(cfg['box_lo'], float), np.asarray(cfg['box_hi'], float)
    if lo.shape != (4,) or hi.shape != (4,) or np.any(lo >= hi):
        raise ValueError('采样盒上下限无效')
    if (not cfg['max_depth'] or not cfg['learning_rate'] or any(type(d) is not int or not 1 <= d <= 12 for d in cfg['max_depth'])
            or any(not 0 < float(r) <= 1 for r in cfg['learning_rate'])):
        raise ValueError('超参数网格无效')
    if type(cfg['n_estimators']) is not int or not 10 <= cfg['n_estimators'] <= 20000:
        raise ValueError('树数量无效')
    if type(cfg['n_jobs']) is not int or not 1 <= cfg['n_jobs'] <= 64:
        raise ValueError('线程数无效')
    return cfg


def train(reference, library, cfg, out_dir, progress=lambda msg: None):
    """Train the fast predictor and write model.ubj, dataset.npz and summary.json into out_dir."""
    cfg = validate_training_config(cfg)
    out_dir = Path(out_dir)
    t_all = time.time()
    lo, hi = np.asarray(cfg['box_lo'], float), np.asarray(cfg['box_hi'], float)
    params = [reference.params[g] for g in GRADES]
    progress('选取关联模型参数')
    gen = CorrelationModel(reference, library)
    progress(f'采样 {cfg["n_samples"]} 组织构并由关联模型生成曲线')
    t = time.time()
    X = sample_inputs(params, cfg['n_samples'], cfg['seed'], cfg['support_max'], lo, hi)
    Y = targets(gen, X)
    gen_seconds = (time.time() - t) / len(X)
    rng = np.random.default_rng(cfg['seed'])
    idx = rng.permutation(len(X))
    ntr, nva = int(0.7 * len(X)), int(0.15 * len(X))
    tr, va, te = idx[:ntr], idx[ntr:ntr + nva], idx[ntr + nva:]
    progress('训练 XGBoost 并在验证集上选超参数')
    rm, depth, lr, model = fit_xgb(X[tr], Y[tr], X[va], Y[va], cfg)
    H = gen.H
    true_te, pred_te = to_curves(Y[te], H), to_curves(model.predict(X[te]), H)
    t = time.time()
    model.predict(X[te])
    batch_seconds = (time.time() - t) / len(te)
    summary = dict(training_config=cfg, generator=gen.spec(), generator_seconds_per_sample=gen_seconds,
                   xgb=dict(max_depth=depth, learning_rate=lr, best_iteration=int(model.best_iteration),
                            val_rmse_J_T=rm), xgb_seconds_per_sample_batch=batch_seconds,
                   n_train=len(tr), n_val=len(va), n_test=len(te),
                   test={d: curve_metrics(H, pred_te[:, k], true_te[:, k]) for k, d in enumerate(DIRS)},
                   test_all=curve_metrics(H, pred_te, true_te))
    real = {}
    for g in GRADES:
        p = to_curves(model.predict(np.array([reference.params[g]])), H)[0]
        real[g] = {d: curve_errors(H, p[k], reference.curves[g, d])[0] for k, d in enumerate(DIRS)}
    summary['in_sample_grade_rmse16_T'] = real
    imp = model.get_booster().get_score(importance_type='gain')
    tot = sum(imp.values()) or 1
    summary['feature_importance_gain'] = {PARAM_NAMES[int(k[1:])]: v / tot for k, v in imp.items()}
    if cfg['whole_grade_holdout']:
        hold = {}
        for target in GRADES:
            progress('整牌号留出：' + target)
            train_g = [g for g in GRADES if g != target]
            gen_t = CorrelationModel(reference, library, train_g)
            Xt = sample_inputs([reference.params[g] for g in train_g], cfg['n_samples'], cfg['seed'] + 100,
                               cfg['support_max'], lo, hi)
            Yt = targets(gen_t, Xt)
            idt = rng.permutation(len(Xt))
            nt = int(0.85 * len(Xt))
            _, _, _, m_t = fit_xgb(Xt[idt[:nt]], Yt[idt[:nt]], Xt[idt[nt:]], Yt[idt[nt:]], cfg)
            x = np.array(reference.params[target])
            p = to_curves(m_t.predict(x[None]), H)[0]
            pg = gen_t.predict(x)
            hold[target] = dict(ridge_lambda=gen_t.lam,
                                support_distance=support_distance(x, [reference.params[g] for g in train_g]))
            for k, d in enumerate(DIRS):
                r, e8 = curve_errors(H, p[k], reference.curves[target, d])
                rg, e8g = curve_errors(H, pg[k], reference.curves[target, d])
                hold[target][d] = dict(xgb_rmse16_T=r, xgb_B800_error_T=e8, generator_rmse16_T=rg,
                                       generator_B800_error_T=e8g)
        summary['whole_grade_holdout'] = hold
        xs = [hold[g][d]['xgb_rmse16_T'] for g in GRADES for d in DIRS]
        summary['whole_grade_holdout_mean'] = dict(xgb_rmse16_T=float(np.mean(xs)), xgb_max_T=float(np.max(xs)),
                                                   generator_rmse16_T=float(np.mean(
                                                       [hold[g][d]['generator_rmse16_T'] for g in GRADES for d in DIRS])))
    summary['total_seconds'] = time.time() - t_all
    out_dir.mkdir(parents=True, exist_ok=True)
    model.save_model(str(out_dir / 'model.ubj'))
    np.savez_compressed(out_dir / 'dataset.npz', X=X, Y=Y, H=H, tr=tr, va=va, te=te, pred_te=pred_te, true_te=true_te)
    with open(out_dir / 'summary.json', 'w', encoding='utf-8', newline='\n') as stream:
        stream.write(json.dumps(summary, ensure_ascii=False, indent=1))
    return summary


def check_against_generator(model_path, reference, library, n=40, seed=SEED + 7, support_max=SUPPORT_MAX):
    """Compare a saved predictor with the generator on fresh in-support textures."""
    xgb = _xgb()
    m = xgb.XGBRegressor()
    m.load_model(str(model_path))
    gen = CorrelationModel(reference, library)
    X = sample_inputs([reference.params[g] for g in GRADES], n, seed, support_max)
    pred = to_curves(m.predict(X), gen.H)
    true = np.array([gen.predict(x) for x in X])
    return dict(n=n, seed=seed, **curve_metrics(gen.H, pred, true),
                max_abs_T=float(np.abs(pred[..., gen.H >= 100] - true[..., gen.H >= 100]).max()))


class FastPredictor:
    """A saved predictor bound to the library and reference set it was trained with."""

    def __init__(self, model_path, reference, H):
        xgb = _xgb()
        self.model = xgb.XGBRegressor()
        self.model.load_model(str(model_path))
        self.reference, self.H = reference, np.asarray(H, float)
        self.grade_params = [reference.params[g] for g in GRADES]
        self.sha256 = hashlib.sha256(Path(model_path).read_bytes()).hexdigest()

    def predict(self, X):
        X = np.atleast_2d(np.asarray(X, dtype=float))
        if X.shape[1] != 4 or not np.all(np.isfinite(X)):
            raise ValueError('织构输入需为 (q, θ0, s, Si) 四个有限数')
        curves = to_curves(self.model.predict(X), self.H)
        dist = [support_distance(x, self.grade_params) for x in X]
        return curves, dist
