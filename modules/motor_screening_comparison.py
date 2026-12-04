"""Side-by-side review of two saved screening decisions and their original gates."""

import io
import json
import re
from collections import defaultdict
from pathlib import PurePosixPath

from flask import Blueprint, jsonify, render_template, request, send_file

from modules.motor_optimization import finite, validate_config
from modules.motor_waveforms import BOUND_ARCHIVE, FINAL_ARCHIVE, FILES as WAVEFORM_FILES, OPTIONAL_FILES
from modules.system_data import SHA256, csv_bytes, json_bytes, sha256, workpack_bytes
from modules.system_data_optimization import SavedOptimizationExports


SCHEMA = 'saved_motor_screening_comparison_v1'
ARCHIVES = {'v8_1', 'v8_2_archive', 'v8_2_bound_archive'}
GATES = (
    ('ripple', '脉动降幅', 'ripple_reduction_pct', 'min_ripple_reduction_pct', 1),
    ('iron_loss', '铁损增幅', 'iron_loss_reduction_pct', 'max_iron_loss_increase_pct', -1),
    ('torque', '平均转矩变化', 'torque_change_pct', 'min_torque_change_pct', 1),
)
GATE_KEYS = tuple(gate[0] for gate in GATES)
REQUIRED_WAVEFORMS = set(WAVEFORM_FILES) - set(OPTIONAL_FILES)


def material_catalog(path):
    if not path.is_file():
        return {}, None
    raw = path.read_bytes()
    manifest = json.loads(raw)
    rows = manifest['cases'] if isinstance(manifest, dict) else manifest
    names = {}
    for row in rows:
        case, name = row['case'], row['material']
        if not isinstance(name, str) or not name or case in names:
            raise ValueError('作者目录的案例身份重复或缺少材料名称')
        names[case] = name
    return names, sha256(raw)


def saved_gate(row, config, gate):
    key, label, signal, limit, sign = gate
    threshold = config[limit]
    value = row.get(signal)
    if row.get('score') is None:
        return dict(key=key, label=label, limit_pct=threshold, actual_pct=None, margin_pctpt=None)
    if not finite(value):
        raise ValueError('已评分行缺少原通过判据所用的变化率')
    actual = sign * value
    return dict(key=key, label=label, limit_pct=threshold, actual_pct=actual,
                margin_pctpt=sign * (actual - threshold))


def material_name(dataset, row, aliases):
    case, material = row['case'], row['material']
    if not isinstance(case, str) or not isinstance(material, str) or not material.strip():
        raise ValueError('保存结果缺少案例或材料名称')
    return aliases.get(case, material) if dataset in ARCHIVES and material == case else material


def describe_screen(report, source_binding, aliases, side):
    dataset = report['dataset']
    config = validate_config(report['config'])
    if config != report['config']:
        raise ValueError('保存的筛选缺少原门限或评分权重')
    records = []
    for rank, row in enumerate(report['ranked'], 1):
        case, material = row['case'], row['material']
        name = material_name(dataset['id'], row, aliases)
        if row['score'] is not None and not finite(row['score']):
            raise ValueError('保存筛选的分数为非有限值')
        gates = {gate[0]: saved_gate(row, config, gate) for gate in GATES}
        feasible = row['input_accepted'] is True and all(
            result['margin_pctpt'] is not None and result['margin_pctpt'] >= 0 for result in gates.values())
        if feasible != row['meets_limits']:
            raise ValueError('原保存结果与门限余量不一致')
        records.append(dict(side=side, analysis_id=report['id'], dataset=dataset['id'], rank=rank, case=case,
                            original_material=material, material=name, material_key=name.strip().casefold(),
                            is_reference=case in (report['reference'], report['torque_reference']),
                            input_accepted=row['input_accepted'], input_source=row.get('input_source'),
                            score=row['score'], meets_limits=row['meets_limits'], reasons=row['reasons'],
                            metrics=row['metrics'], gates=gates))
    cases = {row['case']: row for row in records}
    refs = {row['case']: material_name(dataset['id'], row, aliases) for row in dataset['references']}
    if (len(cases) != len(records) or len(refs) != len(dataset['references'])
            or not {report['reference'], report['torque_reference']} <= refs.keys()):
        raise ValueError('保存结果的案例或基准身份不符')
    ref, torque = report['reference'], report['torque_reference']
    return dict(id=report['id'], dataset=dataset['id'], model_version=dataset['version'],
                measurement_protocol=dataset['measurement_protocol'], source_scope=dataset.get('scope', ''),
                data_usage=dataset.get('data_usage', {}), config=config, reference=ref,
                reference_material=refs[ref], reference_key=refs[ref].strip().casefold(),
                torque_reference=torque, torque_reference_material=refs[torque],
                torque_reference_key=refs[torque].strip().casefold(), winner=report['best_case'],
                feasible_count=report['meets_limits_count'], source_binding_sha256=source_binding,
                rows=records)


def comparable_materials(left, right):
    # Only labels resolved by the original catalog, or identical explicit labels, are aligned.
    groups = defaultdict(lambda: ([], []))
    for index, screen in enumerate((left, right)):
        for row in screen['rows']:
            if not row['is_reference']:
                groups[row['material_key']][index].append(row)
    pairs, ambiguous = [], []
    for a, b in groups.values():
        if len(a) == len(b) == 1:
            pairs.append(dict(material=a[0]['material'], left=a[0], right=b[0],
                              decision_changed=a[0]['meets_limits'] != b[0]['meets_limits']))
        elif a and b:
            ambiguous.append(a[0]['material'])
    return sorted(pairs, key=lambda row: row['material']), sorted(ambiguous)


def saved_waveform_sources(report):
    dataset = report['dataset']
    dataset_id = dataset['id']
    raw = dataset.get('source_hashes', {})
    if not isinstance(raw, dict):
        return {}
    sources = {name.replace('\\', '/'): digest for name, digest in raw.items()}
    if len(raw) != len(sources):
        return {}
    eligible = {}
    for row in dataset['rows']:
        if row.get('input_source') != 'official_CSV_verified':
            continue
        case = row['case']
        if dataset_id == BOUND_ARCHIVE:
            prefix = row.get('actual_csv_prefix')
            if not prefix:
                continue
            start = f'bound_archive/{case}/{prefix}_'
        elif dataset_id == FINAL_ARCHIVE:
            start = f'archive/{case}/final_resolved_'
        elif re.fullmatch(r'scan_[a-f0-9]{12}', dataset_id):
            start = f'{case}/'
        else:
            continue
        files = {}
        for signal, relative in WAVEFORM_FILES.items():
            name = start + relative
            digest = sources.get(name)
            if isinstance(digest, str) and SHA256.fullmatch(digest):
                files[signal] = dict(path=name, sha256=digest)
        if files:
            eligible[case] = files
    return eligible


class MotorScreeningComparison:
    def __init__(self, optimization, waveforms=None):
        self.saved = SavedOptimizationExports(optimization)
        self.waveforms = waveforms
        self.author_catalog = optimization.root / 'motor/v8_1/manifest.json'

    def screen(self, analysis_id):
        report, originals, binding = self.saved.read(analysis_id)
        aliases, _ = material_catalog(self.author_catalog)
        return describe_screen(report, binding, aliases, 'left'), originals

    def compare(self, left_id, right_id):
        if left_id == right_id:
            raise ValueError('请选择两份不同的已保存筛选')
        aliases, catalog_sha = material_catalog(self.author_catalog)
        first, left_files, left_sha = self.saved.read(left_id)
        second, right_files, right_sha = self.saved.read(right_id)
        left = describe_screen(first, left_sha, aliases, 'left')
        right = describe_screen(second, right_sha, aliases, 'right')
        requirements = dict(same_config=left['config'] == right['config'],
                            same_measurement_protocol=left['measurement_protocol'] == right['measurement_protocol'],
                            same_reference_material=left['reference_key'] == right['reference_key'],
                            same_torque_reference_material=left['torque_reference_key'] == right['torque_reference_key'])
        aligned = all(requirements.values())
        pairs, ambiguous = comparable_materials(left, right) if aligned else ([], [])
        binding = sha256(json_bytes(dict(schema=SCHEMA, left=left_sha, right=right_sha, material_catalog=catalog_sha)))
        comparison = dict(schema=SCHEMA, source_pair_sha256=binding, author_material_catalog_sha256=catalog_sha,
                          left=left, right=right, requirements=requirements, can_align_rules=aligned,
                          same_model_version=left['model_version'] == right['model_version'],
                          material_pairs=pairs, ambiguous_materials=ambiguous, new_native_solves=0, new_analyses=0,
                          scope='逐份报告按原门限计算余量。并列材料决策使用各自的场解、基准和损耗对象。')
        return comparison, {'left': left_files, 'right': right_files}

    def _official_pair(self, analysis_id, case, binding, required):
        report, originals, current = self.saved.read(analysis_id)
        if binding != current:
            raise ValueError('筛选来源已变化，请重新打开对照页')
        sources = saved_waveform_sources(report)
        roles = dict(candidate=case, ripple_reference=report['reference'], torque_reference=report['torque_reference'])
        if (self.waveforms is None or case in (report['reference'], report['torque_reference'])
                or any(not required <= sources.get(value, {}).keys() for value in roles.values())):
            raise ValueError('本筛选缺少已绑定的候选或基准官方波形原表')
        return report['dataset'], originals, roles, sources

    def torque_pair(self, analysis_id, case, binding):
        dataset, originals, roles, sources = self._official_pair(analysis_id, case, binding, {'torque'})
        files = {'source/analysis.json': originals['analysis.json']}
        indexed, checked = {}, {}
        for role, value in roles.items():
            bound = sources[value]['torque']
            if value not in checked:
                native, blob = self.waveforms.torque_source(dataset['id'], value)
                if (sha256(blob) != bound['sha256']
                        or native['measurement_protocol'] != dataset['measurement_protocol']):
                    raise ValueError('当前官方转矩与保存筛选源哈希或协议不符')
                target = 'official/' + role + '.csv'
                files[target] = blob
                checked[value] = dict(case=value, **bound, package_path=target, sample_count=len(native['time_ms']),
                                      selected_window_ms=native['selected_window_ms'],
                                      accepted=native['accepted'])
            indexed[role] = checked[value]
        files['index.json'] = json_bytes(dict(
            schema='screening_official_torque_pair_v1', analysis=analysis_id, dataset=dataset['id'],
            model_version=dataset['version'], measurement_protocol=dataset['measurement_protocol'],
            source_binding_sha256=binding, source_analysis_sha256=sha256(originals['analysis.json']),
            roles=indexed, new_native_solves=0))
        return io.BytesIO(workpack_bytes(files))

    def waveform_pair(self, analysis_id, case, binding):
        dataset, originals, roles, sources = self._official_pair(analysis_id, case, binding, REQUIRED_WAVEFORMS)
        rows = {row['case']: row for row in dataset['rows']}
        files = {'source/analysis.json': originals['analysis.json']}
        indexed, checked, time_grids = {}, {}, []
        for role, value in roles.items():
            if value not in checked:
                native, blobs = self.waveforms.original_sources(dataset['id'], value)
                if (native['measurement_protocol'] != dataset['measurement_protocol']
                        or not REQUIRED_WAVEFORMS <= blobs.keys()):
                    raise ValueError('当前官方波形缺少原表或与保存筛选协议不符')
                bound = sources[value]
                exported, omitted = {}, {}
                for signal, relative in WAVEFORM_FILES.items():
                    if signal not in bound:
                        omitted[signal] = '保存筛选未绑定该原表'
                        continue
                    if signal not in blobs:
                        if signal == 'drive_current' and native.get('drive_current_error'):
                            omitted[signal] = native['drive_current_error']
                            continue
                        raise ValueError('保存筛选已绑定的官方波形当前不可核对：'+signal)
                    blob = blobs[signal]
                    if sha256(blob) != bound[signal]['sha256']:
                        raise ValueError('当前官方波形与保存筛选源哈希不符：'+signal)
                    target = f'official/{role}/{PurePosixPath(relative).name}'
                    files[target] = blob
                    exported[signal] = dict(**bound[signal], package_path=target)
                time_grids.append(native['time_ms'])
                checked[value] = dict(case=value, material=rows[value]['material'], files=exported, omitted=omitted,
                                      source_version=native.get('source_version') or native['model_version'],
                                      sample_count=len(native['time_ms']), selected_window_ms=native['selected_window_ms'],
                                      accepted=native['accepted'])
            indexed[role] = checked[value]
        files['index.json'] = json_bytes(dict(
            schema='screening_official_waveform_pair_v1', analysis=analysis_id, dataset=dataset['id'],
            model_version=dataset['version'], measurement_protocol=dataset['measurement_protocol'],
            source_binding_sha256=binding, source_analysis_sha256=sha256(originals['analysis.json']),
            source_scope=dataset.get('scope'), roles=indexed, new_native_solves=0,
            shared_time_grid=all(grid == time_grids[0] for grid in time_grids)))
        return io.BytesIO(workpack_bytes(files))

    def bundle(self, left, right, binding):
        comparison, sources = self.compare(left, right)
        if comparison['source_pair_sha256'] != binding:
            raise ValueError('筛选来源已变化，请重新打开对照页')
        csv_rows = []
        for side in ('left', 'right'):
            screen = comparison[side]
            for row in screen['rows']:
                for key, gate in row['gates'].items():
                    csv_rows.append(dict(side=side, analysis_id=screen['id'], dataset=screen['dataset'],
                                         model_version=screen['model_version'], protocol=screen['measurement_protocol'],
                                         case=row['case'], material=row['material'], reference=screen['reference'],
                                         torque_reference=screen['torque_reference'], input_accepted=row['input_accepted'],
                                         meets_limits=row['meets_limits'], score=row['score'], gate=key,
                                         actual_pct=gate['actual_pct'], limit_pct=gate['limit_pct'],
                                         margin_pctpt=gate['margin_pctpt'], reasons=' / '.join(row['reasons'])))
        files = {'comparison.json': json_bytes(comparison), 'constraint_margins.csv': csv_bytes(csv_rows)}
        for side, source in sources.items():
            files.update({f'{side}/{name}': blob for name, blob in source.items()})
        return io.BytesIO(workpack_bytes(files))


def create_screening_comparison_routes(manager):
    bp = Blueprint('motor_screening_comparison', __name__)

    def selection():
        if any(len(request.args.getlist(field)) != 1 for field in ('left', 'right')):
            raise ValueError('请明确选择左右两份筛选')
        return request.args['left'], request.args['right']

    @bp.get('/motor-screening-comparison')
    def page():
        data, error, details, torque_cases, waveform_cases = None, None, [], {}, {}
        left = request.args.getlist('left')
        right = request.args.getlist('right')
        if left or right:
            try:
                if len(left) != 1 or not left[0] or len(right) > 1:
                    raise ValueError('请明确选择筛选 A，也可选择筛选 B 一起对照')
                if right and right[0]:
                    data, originals = manager.compare(left[0], right[0])
                    details = [('筛选 A', data['left']), ('筛选 B', data['right'])]
                else:
                    single, source = manager.screen(left[0])
                    originals = {'left': source}
                    details = [('保存筛选', single)]
                for source in originals.values():
                    report = json.loads(source['analysis.json'])
                    references = {report['reference'], report['torque_reference']}
                    sources = saved_waveform_sources(report)
                    if manager.waveforms is not None:
                        for required, cases in (({'torque'}, torque_cases), (REQUIRED_WAVEFORMS, waveform_cases)):
                            available = {case for case, files in sources.items() if required <= files.keys()}
                            if references <= available:
                                cases[report['id']] = available - references
            except (ValueError, KeyError, OSError, TypeError) as failure:
                error = str(failure)
        return render_template('motor_screening_comparison.html', screens=manager.saved.catalog(),
                               data=data, error=error, details=details, gate_keys=GATE_KEYS, torque_cases=torque_cases,
                               waveform_cases=waveform_cases,
                               left=request.args.get('left'), right=request.args.get('right')), 400 if error else 200

    @bp.get('/api/workbench/optimization/screening-comparison')
    def snapshot():
        data, _ = manager.compare(*selection())
        response = jsonify(data)
        response.cache_control.no_store = True
        return response

    @bp.get('/api/workbench/optimization/screening-comparison.zip')
    def download():
        if len(request.args.getlist('source')) != 1:
            raise ValueError('请使用已核对筛选来源的下载链接')
        response = send_file(manager.bundle(*selection(), request.args['source']), as_attachment=True,
                             mimetype='application/zip', download_name='motor_screening_comparison.zip')
        response.cache_control.no_store = True
        return response

    @bp.get('/api/workbench/optimization/<analysis_id>/official-torque.zip')
    def official_torque(analysis_id):
        if any(len(request.args.getlist(name)) != 1 for name in ('case', 'source')):
            raise ValueError('请选择已绑定原筛选的候选转矩')
        result = manager.torque_pair(analysis_id, request.args['case'], request.args['source'])
        response = send_file(result, as_attachment=True, mimetype='application/zip',
                             download_name='screening_official_torque.zip')
        response.cache_control.no_store = True
        return response

    @bp.get('/api/workbench/optimization/<analysis_id>/official-waveforms.zip')
    def official_waveforms(analysis_id):
        if any(len(request.args.getlist(name)) != 1 for name in ('case', 'source')):
            raise ValueError('请选择已绑定原筛选的候选波形')
        result = manager.waveform_pair(analysis_id, request.args['case'], request.args['source'])
        response = send_file(result, as_attachment=True, mimetype='application/zip',
                             download_name='screening_official_waveforms.zip')
        response.cache_control.no_store = True
        return response

    @bp.errorhandler(OSError)
    @bp.errorhandler(TypeError)
    def unavailable(error):
        return jsonify(error=str(error)), 400

    return bp
