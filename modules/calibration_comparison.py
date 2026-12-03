"""Compare saved whole-material holdouts on the same source curves and folds."""
import csv
import io
import json
import math
import re
import zipfile
from pathlib import Path

from modules.calibration_transfer import digest, error_metrics
from modules.system_data import json_bytes, sha256


VERSION = 'saved_calibration_comparison_v1'
METRICS = ('rmse_T', 'mae_T', 'B800_error_T', 'B1000_error_T')
METHODS = {'calibration_fit': 'corrected_B', 'nested_material_holdout': 'holdout_B'}
FLUX_TARGETS_T = (0.5, 1.0, 1.5, 1.7, 1.8)


def _load_report(storage, artifact, expected):
    if not re.fullmatch(r'cal_[0-9a-f]{12}', artifact or '') or not re.fullmatch(r'[0-9a-f]{64}', expected or ''):
        raise ValueError('请选择两个已保存的校准记录')
    path = (storage/artifact/'report.json').resolve()
    if path.parent.parent != storage:
        raise ValueError('校准报告位于当前存储之外')
    blob = path.read_bytes()
    if sha256(blob) != expected:
        raise ValueError('所选报告已变化，请刷新后重新选择')
    report = json.loads(blob)
    if report['id'] != artifact or report['H_axis'] != 'physical_A_per_m':
        raise ValueError('报告身份或物理 H 轴不符')
    return report, blob


def _unique_rows(rows, key, expected, message):
    result = {key(row): row for row in rows}
    if len(result) != len(rows) or set(result) != expected:
        raise ValueError(message)
    return result


def _read_curves(report, grades, expected):
    folds = _unique_rows(report['nested_validation']['outer_folds'], lambda row: row['heldout'],
                         grades, '校准报告缺少完整的逐牌号留出折')
    for grade, fold in folds.items():
        training = fold['selection']['training_grades']
        if set(training) != grades - {grade} or len(training) != len(grades) - 1:
            raise ValueError('留出训练集与对应牌号不符：'+grade)
    curves = _unique_rows(report['comparisons'], lambda row: (row['grade'], row['direction']), expected,
                          '校准报告缺少完整的牌号与方向曲线')
    return curves, folds


def _saved_selection(report, curves, folds):
    validation = report['nested_validation']
    if 'protocol' not in validation:
        return None
    protocol = validation['protocol']
    protocol_sha = digest(protocol)
    if validation['protocol_sha256'] != protocol_sha or protocol['calibration_version'] != report['calibration_version']:
        raise ValueError('保存的选参协议不符')
    candidates = protocol['candidates']
    ids = [config['id'] for config in candidates]
    if not ids or len(set(ids)) != len(ids):
        raise ValueError('保存的选参候选不完整')

    details = {}
    for grade, fold in folds.items():
        selection = fold['selection']
        scores = selection['scores']
        chosen = selection['candidate']
        losses = [score['selection_loss_T'] for score in scores]
        if (selection['protocol_sha256'] != protocol_sha or [score['candidate'] for score in scores] != ids
                or not _finite_values(losses) or min(losses) < 0):
            raise ValueError('保存的内层候选评分不符：' + grade)
        index = min(range(len(losses)), key=losses.__getitem__)
        if ids[index] != chosen or any(curves[(grade, d)]['selected_candidate'] != chosen for d in ('RD','TD')):
            raise ValueError('保存候选与两方向留出曲线不符：' + grade)
        config = candidates[index]
        beta, ridge = config['native_beta'], config['ridge']
        if not _finite_values((beta, ridge)) or not 0 <= beta <= 1 or ridge < 0:
            raise ValueError('保存的候选权重或惩罚不符：' + grade)
        details[grade] = dict(candidate_id=chosen, native_beta=beta, ridge=ridge, inner_loss_T=losses[index])
    return details


def _verify_metrics(report, curves):
    metrics = _unique_rows([row for row in report['metrics'] if row['method'] in METHODS],
                           lambda row: (row['grade'], row['direction'], row['method']),
                           {(*key, method) for key in curves for method in METHODS}, '保存的拟合或整牌号留出指标不完整')
    for key, curve in curves.items():
        h = curve['H']
        if not h or h[0] > 800 or h[-1] < 1000:
            raise ValueError('物理 H 范围没有覆盖 B800 和 B1000：' + ' / '.join(key))
        for method, column in METHODS.items():
            calculated = error_metrics(h, curve[column], curve['reference_B'])
            saved = metrics[(*key, method)]
            for metric in METRICS:
                if not math.isclose(saved[metric], calculated[metric], abs_tol=1e-12, rel_tol=1e-10):
                    raise ValueError('保存误差与原曲线不符：' + ' / '.join((*key, method, metric)))
    return metrics


def _first_flux_crossing(fields, flux, target):
    if target < flux[0]:
        return None
    if target == flux[0]:
        return fields[0]
    for h0, h1, b0, b1 in zip(fields, fields[1:], flux, flux[1:]):
        if b0 < target <= b1:
            return h0 + (h1 - h0) * ((target - b0) / (b1 - b0))
    return None


def _finite_values(values):
    return all(type(value) in (int, float) and math.isfinite(value) for value in values)


def _fields_at_flux_density(grade, direction, baseline, candidate):
    fields = baseline['H']
    curves = {'reference': baseline['reference_B'], 'raw': baseline['raw_B']}
    for side, curve in (('baseline', baseline), ('candidate', candidate)):
        for label, key in (('fit', 'corrected_B'), ('holdout', 'holdout_B'),
                           ('reference_only', 'reference_only_B')):
            curves[f'{side}_{label}'] = curve.get(key)
    if (len(fields) < 2 or not _finite_values(fields) or fields[0] < 0
            or any(a >= b for a, b in zip(fields, fields[1:]))
            or any(len(curve) != len(fields) or not _finite_values(curve)
                   for curve in curves.values() if curve is not None)):
        raise ValueError('反算场强需要完整的非负物理 H 网格及有限的磁密：' + ' / '.join((grade, direction)))
    for target in FLUX_TARGETS_T:
        values = {key + '_H_A_per_m': _first_flux_crossing(fields, curve, target) if curve is not None else None
                  for key, curve in curves.items()}
        reference = values['reference_H_A_per_m']
        for side in ('baseline', 'candidate'):
            holdout = values[side + '_holdout_H_A_per_m']
            values[side + '_holdout_error_A_per_m'] = (
                holdout - reference if holdout is not None and reference is not None else None)
        yield dict(grade=grade, direction=direction, target_B_T=target, **values)


def compare_calibrations(storage, baseline, candidate, baseline_sha, candidate_sha):
    if baseline == candidate:
        raise ValueError('请选择两个不同的校准记录')
    storage = Path(storage).resolve()
    left, left_bytes = _load_report(storage, baseline, baseline_sha)
    right, right_bytes = _load_report(storage, candidate, candidate_sha)
    source_fields = ('source_manifest_sha256', 'source_bank_sha256', 'physics_version',
                     'texture_sampling_version', 'source_native_evidence', 'evidence_status')
    if any(left[key] != right[key] for key in source_fields):
        raise ValueError('两个报告的材料来源或仿真协议不同，不能配对比较')
    grades = set(left['selected_grades'])
    if (len(grades) < 2 or set(right['selected_grades']) != grades
            or any(len(report['selected_grades']) != len(grades) for report in (left,right))):
        raise ValueError('两个报告须包含相同的一组留出牌号')
    keys = {(grade, direction) for grade in grades for direction in ('RD', 'TD')}
    (lc, lf), (rc, rf) = [_read_curves(report, grades, keys) for report in (left, right)]
    for key in keys:
        if any(lc[key][field] != rc[key][field] for field in ('H', 'raw_B', 'reference_B')):
            raise ValueError('原始、参考曲线或物理场节点不同：'+' / '.join(key))
    lm, rm = _verify_metrics(left, lc), _verify_metrics(right, rc)
    rows = []
    for grade, direction in sorted(keys):
        row = dict(grade=grade, direction=direction, source_H_points=len(lc[(grade,direction)]['H']))
        for method, prefix in (('calibration_fit','fit'), ('nested_material_holdout','holdout')):
            a, b = [values[(grade,direction,method)] for values in (lm,rm)]
            for metric in METRICS:
                row[prefix+'_baseline_'+metric] = a[metric]
                row[prefix+'_candidate_'+metric] = b[metric]
            row[prefix+'_delta_rmse_T'] = b['rmse_T']-a['rmse_T']
            row[prefix+'_delta_abs_B800_error_T'] = abs(b['B800_error_T'])-abs(a['B800_error_T'])
        rows.append(row)

    def identity(report, digest, side):
        holdout = [row['holdout_'+side+'_rmse_T'] for row in rows]
        b800 = [abs(row['holdout_'+side+'_B800_error_T']) for row in rows]
        fit = [row['fit_'+side+'_rmse_T'] for row in rows]
        return dict(id=report['id'], report_sha256=digest, calibration_version=report['calibration_version'],
                    bank_sha256=report['bank_sha256'], fit_mean_rmse_T=math.fsum(fit)/len(fit),
                    material_holdout_mean_rmse_T=math.fsum(holdout)/len(holdout),
                    material_holdout_max_abs_B800_error_T=max(b800))

    deltas = [row['holdout_delta_rmse_T'] for row in rows]
    field_diagnostic = dict(targets_T=list(FLUX_TARGETS_T), method='piecewise_linear_first_upward_crossing',
        rows=[row for key in sorted(keys) for row in _fields_at_flux_density(*key, lc[key], rc[key])],
        scope='First crossing on saved nonnegative physical H nodes. Missing crossings are blank. Fit and whole-grade holdout refer to the saved processed reference.')
    result = dict(version=VERSION, metric_window=dict(node_rmse_min_H_A_per_m=100), baseline=identity(left,baseline_sha,'baseline'),
                  candidate=identity(right,candidate_sha,'candidate'), rows=rows, grades=sorted(grades),
                  improved_holdout_directions=sum(delta < -1e-12 for delta in deltas),
                  worsened_holdout_directions=sum(delta > 1e-12 for delta in deltas),
                  source_manifest_sha256=left['source_manifest_sha256'], H_axis=left['H_axis'],
                  field_at_flux_density=field_diagnostic,
                  scope='Existing same-source nested whole-material holdouts and fits; retrospective development comparison.',
                  new_fits=0, new_predictions=0, new_native_solves=0)
    baseline_choice = _saved_selection(left, lc, lf)
    candidate_choice = _saved_selection(right, rc, rf)
    if baseline_choice is not None and candidate_choice is not None:
        choices = []
        for grade in sorted(grades):
            row = dict(heldout_grade=grade, training_grades=' / '.join(lf[grade]['selection']['training_grades']))
            for side, detail in (('baseline', baseline_choice[grade]), ('candidate', candidate_choice[grade])):
                row.update({side + '_' + key: value for key, value in detail.items()})
            choices.append(row)
        result['outer_candidate_selection'] = dict(rows=choices, scope='Saved inner selection, shared by RD and TD.')
    return result, {'baseline/report.json': left_bytes, 'candidate/report.json': right_bytes}


def _rows_csv(rows):
    stream = io.StringIO(newline='')
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode('utf-8-sig')


def comparison_csv(result):
    return _rows_csv(result['rows'])


def field_at_flux_density_csv(result):
    return _rows_csv(result['field_at_flux_density']['rows'])


def outer_candidate_selection_csv(result):
    if 'outer_candidate_selection' not in result:
        raise ValueError('所选历史报告缺少逐牌号选参明细')
    return _rows_csv(result['outer_candidate_selection']['rows'])


def comparison_bundle(result, reports):
    files = dict(reports, **{'comparison.json':json_bytes(result), 'comparison.csv':comparison_csv(result),
                            'field_at_flux_density.csv':field_at_flux_density_csv(result)})
    if 'outer_candidate_selection' in result:
        files['outer_candidate_selection.csv'] = outer_candidate_selection_csv(result)
    files['manifest.json'] = json_bytes(dict(version='system_data_workpack_v5',private_only=True,
                                              files={name:sha256(blob) for name,blob in files.items()}))
    stream = io.BytesIO()
    with zipfile.ZipFile(stream,'w',zipfile.ZIP_DEFLATED) as archive:
        for name, blob in files.items():
            archive.writestr(zipfile.ZipInfo(name), blob, compress_type=zipfile.ZIP_DEFLATED)
    stream.seek(0)
    return stream
