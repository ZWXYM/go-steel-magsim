"""Fit a fixed-Kc electrical-steel loss law to volume energy at two frequencies."""

import csv
import io
import math

import numpy as np
from scipy.optimize import nnls


CSV_FIELDS = ('frequency_Hz', 'peak_B_T', 'energy_J_m3_per_cycle')
FORMULA = 'E = Kh*B^2 + Kc*f*B^2 + Ke*sqrt(f)*B^1.5'
COEFFICIENT_UNITS = {
    'Kh': 'W m^-3 Hz^-1 T^-2',
    'Kc': 'W m^-3 Hz^-2 T^-2',
    'Ke': 'W m^-3 Hz^-1.5 T^-1.5',
}


def _samples(blob):
    try:
        table = csv.reader(io.StringIO(blob.decode('utf-8-sig')), strict=True)
        header = next(table, [])
        if tuple(header) != CSV_FIELDS:
            raise ValueError('CSV 首行须使用 frequency_Hz,peak_B_T,energy_J_m3_per_cycle')
        groups = {}
        for row in table:
            line = table.line_num
            if not row:
                continue
            if len(row) != len(CSV_FIELDS):
                raise ValueError(f'CSV 第 {line} 行须有频率、磁密峰值、每周期体积能量三列')
            try:
                f, b, energy = map(float, row)
            except ValueError as error:
                raise ValueError(f'CSV 第 {line} 行存在无法读取的数值') from error
            if not all(math.isfinite(v) and v > 0 for v in (f, b, energy)):
                raise ValueError(f'CSV 第 {line} 行数值须为正且有限')
            group = groups.setdefault(f, {})
            if b in group:
                raise ValueError(f'CSV 第 {line} 行重复记录了相同频率和磁密峰值')
            group[b] = (line, energy)
    except (csv.Error, UnicodeError) as error:
        raise ValueError('请使用 UTF-8 编码的正弦实测能量 CSV') from error
    if len(groups) != 2:
        raise ValueError('需要两个不同频率的正弦损耗测量')
    first, second = groups.values()
    if len(first) < 2 or first.keys() != second.keys():
        raise ValueError('两频率须各有至少两个相同的磁密峰值')
    return groups


def _columns(frequency, peaks):
    return np.column_stack((peaks**2, frequency * peaks**2, math.sqrt(frequency) * peaks**1.5))


def _fit(columns, observed, kc):
    design = columns[:, (0, 2)] / observed[:, None]
    target = 1 - kc * columns[:, 1] / observed
    scales = np.linalg.norm(design, axis=0)
    if np.any(scales <= 0) or not np.all(np.isfinite(scales)):
        raise ValueError('训练点无法区分磁滞损耗与附加损耗')
    normalized = design / scales
    if np.linalg.matrix_rank(normalized) < 2:
        raise ValueError('训练点无法区分磁滞损耗与附加损耗')
    weights, _ = nnls(normalized, target)
    kh, ke = map(float, weights / scales)
    return dict(Kh=kh, Kc=kc, Ke=ke, Y=2, Kdc=0)


def fit_sine_volume_holdout(blob, baseline):
    """Use each frequency to fit Kh and Ke and the other frequency to test."""
    groups = _samples(blob)
    frequencies = sorted(groups)
    peaks = sorted(groups[frequencies[0]])
    folds, points = [], []
    keys = ('Kh', 'Kc', 'Ke')
    base_coeff = [baseline[key] for key in keys]
    try:
        with np.errstate(over='raise', invalid='raise', divide='raise', under='ignore'):
            design = {f: _columns(f, np.asarray(peaks)) for f in frequencies}
            energy = {f: np.asarray([groups[f][b][1] for b in peaks]) for f in frequencies}
            for index, (training, heldout) in enumerate(zip(frequencies,reversed(frequencies)), 1):
                model = f'sine_fit_{index}'
                coefficients = _fit(design[training], energy[training], baseline['Kc'])
                original = design[heldout] @ base_coeff
                estimate = design[heldout] @ [coefficients[key] for key in keys]
                original_error = 100 * (original / energy[heldout] - 1)
                estimate_error = 100 * (estimate / energy[heldout] - 1)
                if not all(np.all(np.isfinite(v)) for v in (original, estimate, original_error, estimate_error)):
                    raise ValueError('损耗预测或相对误差超出有限数值范围')
                folds.append(dict(
                    model=model, training_frequency_Hz=training, holdout_frequency_Hz=heldout,
                    training_rows=[groups[training][peak][0] for peak in peaks],
                    holdout_rows=[groups[heldout][peak][0] for peak in peaks],
                    original_MAPE_pct=float(np.mean(abs(original_error))),
                    fitted_MAPE_pct=float(np.mean(abs(estimate_error))),
                    coefficients=coefficients,
                ))
                for i, b in enumerate(peaks):
                    row, measured = groups[heldout][b]
                    points.append(dict(
                        model=model, training_frequency_Hz=training, holdout_frequency_Hz=heldout,
                        csv_row=row, peak_B_T=b, observed_J_m3_per_cycle=measured,
                        original_J_m3_per_cycle=float(original[i]), fitted_J_m3_per_cycle=float(estimate[i]),
                        original_signed_error_pct=float(original_error[i]), fitted_signed_error_pct=float(estimate_error[i]),
                    ))
    except (FloatingPointError, RuntimeError, OverflowError, np.linalg.LinAlgError) as error:
        raise ValueError('体积损耗拟合超出可解范围，请核对单位及磁密跨度') from error
    return dict(formula=FORMULA, loss_unit='J/m^3/cycle', coefficient_units=COEFFICIENT_UNITS,
                weighting='squared_relative_error', fixed_Kc=baseline['Kc'],
                measured_peak_range_T=[peaks[0], peaks[-1]], total_input_rows=len(points),
                folds=folds, points=points)
