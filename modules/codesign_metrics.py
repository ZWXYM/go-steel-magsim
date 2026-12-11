"""Per-electrical-cycle torque and core-loss metrics of Maxwell transient exports.

Same definitions as the thesis scripts (maxwell_runs/scripts/robust_metrics.py,
motor2_summary.py and figures/src/style.cycle_metrics):

- cycle k (1-based) uses the samples with (k-1)P <= t < kP;
- T_avg is the mean, rms_pct the RMS ripple and pp_pct the peak-to-peak ripple
  relative to |T_avg|;
- harmonic h is the DFT amplitude with 2/n scaling, phase origin at the first
  sample of the cycle;
- an outlier is a sample whose deviation from the median of its two neighbours
  on each side (cyclic) exceeds 4 x 1.4826 x MAD of all such deviations;
- core loss per cycle is the mean over (a, b], so the t = 0 zero placeholder of
  AEDT's loss report is not counted in cycle 1.

Time headers in [ns], [us], [ms] or [s] and torque in [mNewtonMeter] or
[uNewtonMeter] are converted to ms and N.m.
"""
import csv
import math
from pathlib import Path

import numpy as np

TIME_TO_MS = (('[ns]', 1e-6), ('[us]', 1e-3), ('[ms]', 1.0), ('[s]', 1e3))
TORQUE_UNIT = (('[mNewtonMeter]', 1e-3), ('[uNewtonMeter]', 1e-6), ('[kNewtonMeter]', 1e3))
POWER_UNIT = (('[mW]', 1e-3), ('[uW]', 1e-6), ('[kW]', 1e3))
HARMONICS = (6, 9, 12, 18, 24, 36)


def _scale(header, table, default=1.0):
    for tag, f in table:
        if tag in header:
            return f
    return default


def time_scale_ms(header):
    for tag, f in TIME_TO_MS:
        if tag in header:
            return f
    raise ValueError('时间列没有可识别的单位：' + header)


def read_series(path, column_hint, unit_table):
    """Return (t_ms, values, header) of the first column whose header contains column_hint."""
    with open(path, encoding='utf-8-sig', newline='') as stream:
        rows = [r for r in csv.reader(stream) if r]
    if len(rows) < 2:
        raise ValueError(f'{Path(path).name} 没有数据行')
    head = rows[0]
    ti = next((i for i, h in enumerate(head) if h.strip().startswith('Time')), 0)
    cols = [i for i, h in enumerate(head) if column_hint in h and i != ti]
    if not cols:
        raise ValueError(f'{Path(path).name} 中没有包含 {column_hint} 的列')
    qi = cols[0]
    ft, fq = time_scale_ms(head[ti]), _scale(head[qi], unit_table)
    t, v = [], []
    for r in rows[1:]:
        if len(r) > qi and r[qi].strip() and r[ti].strip():
            t.append(float(r[ti]) * ft)
            v.append(float(r[qi]) * fq)
    return np.array(t), np.array(v), head[qi]


def read_torque(path):
    return read_series(path, 'Torque', TORQUE_UNIT)


def read_core_loss(path):
    t, v, head = read_series(path, 'CoreLoss', POWER_UNIT)
    return t, v, head


def harmonic(seg, ts, h, period):
    n = len(seg)
    a = float((seg * np.cos(2 * np.pi * h * ts / period)).sum() * 2 / n)
    b = float((seg * np.sin(2 * np.pi * h * ts / period)).sum() * 2 / n)
    return math.hypot(a, b)


def outlier_mask(v):
    n = len(v)
    idx = np.arange(n)
    nb = np.stack([v[(idx + d) % n] for d in (-2, -1, 1, 2)], axis=1)
    dev = v - np.median(nb, axis=1)
    mad = float(np.median(np.abs(dev))) or 1e-12
    return np.abs(dev) > 4 * 1.4826 * mad


def cycle_metrics(t_ms, T, period_ms, harmonics=HARMONICS, kmax=0):
    """List of per-cycle metric dicts. kmax > 0 adds H1..Hkmax."""
    t_ms, T = np.asarray(t_ms, float), np.asarray(T, float)
    if len(t_ms) == 0:
        return []
    ncyc = int(round(t_ms[-1] / period_ms))
    orders = sorted(set(harmonics) | set(range(1, kmax + 1)))
    out = []
    for k in range(1, ncyc + 1):
        m = (t_ms >= (k - 1) * period_ms - 1e-9) & (t_ms < k * period_ms - 1e-9)
        seg, ts = T[m], t_ms[m] - (k - 1) * period_ms
        n = len(seg)
        if n < 3:
            continue
        mean = float(seg.mean())
        rms = float(np.sqrt(((seg - mean) ** 2).mean()))
        bad = outlier_mask(seg)
        keep = seg[~bad]
        den = abs(mean) if mean else float('nan')
        row = dict(cycle=k, n=n, T_avg=mean, T_min=float(seg.min()), T_max=float(seg.max()),
                   rms_pct=100 * rms / den, pp_pct=100 * float(seg.max() - seg.min()) / den,
                   pp_clean_pct=100 * float(keep.max() - keep.min()) / den, outliers=int(bad.sum()))
        for h in orders:
            row[f'H{h}'] = harmonic(seg, ts, h, period_ms)
        out.append(row)
    return out


def loss_cycles(t_ms, P, period_ms):
    t_ms, P = np.asarray(t_ms, float), np.asarray(P, float)
    if len(t_ms) == 0:
        return []
    ncyc = int(round(t_ms[-1] / period_ms))
    out = []
    for k in range(1, ncyc + 1):
        m = (t_ms > (k - 1) * period_ms + 1e-9) & (t_ms <= k * period_ms + 1e-9)
        v = P[m]
        if len(v) == 0:
            continue
        bad = outlier_mask(v) if len(v) >= 5 else np.zeros(len(v), bool)
        out.append(dict(cycle=k, n=int(len(v)), P_core_W=float(v.mean()), P_core_median_W=float(np.median(v)),
                        P_core_clean_W=float(v[~bad].mean()), outliers=int(bad.sum())))
    return out


def case_metrics(case_dir, period_ms, kmax=0):
    """Metrics of an exported case folder (reports/Torque Plots.csv, optional maxwell/CoreLoss.csv)."""
    case_dir = Path(case_dir)
    torque = case_dir / 'reports' / 'Torque Plots.csv'
    t, T, head = read_torque(torque)
    result = dict(period_ms=period_ms, torque_column=head, n_samples=int(len(t)),
                  t_end_ms=float(t[-1]) if len(t) else 0.0, cycles=cycle_metrics(t, T, period_ms, kmax=kmax))
    loss = case_dir / 'maxwell' / 'CoreLoss.csv'
    if loss.exists():
        try:
            tl, P, lh = read_core_loss(loss)
            result['loss_column'] = lh
            result['loss_cycles'] = loss_cycles(tl, P, period_ms)
        except ValueError as exc:
            result['loss_error'] = str(exc)
    return result


def waveform(case_dir, max_points=4000):
    t, T, head = read_torque(Path(case_dir) / 'reports' / 'Torque Plots.csv')
    if len(t) > max_points:
        idx = np.linspace(0, len(t) - 1, max_points).round().astype(int)
        t, T = t[idx], T[idx]
    return dict(t_ms=t.tolist(), T_Nm=T.tolist(), column=head)
