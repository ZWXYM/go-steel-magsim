"""Read and compare official V8_2 waveforms without running or changing a solve."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import numpy as np

from modules.material_calibration import file_hash
from modules.motor_archive_bindings import BoundMotorArchive, DATASET_ID as BOUND_ARCHIVE, VERSION as BOUND_VERSION
from modules.motor_workbench import collect_metrics, numeric_csv, unit

VERSION = 'official_motor_waveforms_v1'
FINAL_ARCHIVE = 'v8_2_archive'
FINAL_VERSION = 'V8_2/final_resolved'
BINDING_PROOFS = ('final_resolved_official_report.json',
                  'clean_resolved2_official_report.json', '_binding_contract.json')
LEGACY_PROTOCOL = 'v8_2_torque_all_core_drop_first_copper_all_v1'
FILES = {'torque': 'reports/Torque Plots.csv',
         'core_loss': 'maxwell_reports/CoreLoss.csv',
         'copper_loss': 'maxwell_reports/StrandedLoss.csv',
         'solid_loss': 'maxwell_reports/SolidLoss.csv',
         'drive_current': 'reports/Drive Current Plots.csv'}
OPTIONAL_FILES = ('solid_loss', 'drive_current')
CURRENT_CHANNELS = {
    f'current_{i}': f'InputCurrent(WG_Ph{i}_P1)' for i in (1, 2, 3)
}
TIME_UNITS_MS = {'s':1000, 'ms':1, 'us':.001, 'ns':1e-6}


def waveform_rms(time_ms, torque_Nm, window_ms):
    time = np.asarray(time_ms, dtype=float)
    torque = np.asarray(torque_Nm, dtype=float)
    start, stop = window_ms
    selected = (time >= start-1e-7) & (time <= stop+1e-7)
    t, y = time[selected], torque[selected]
    if len(t) < 2 or not np.isfinite(t).all() or not np.isfinite(y).all():
        return None
    widths = np.diff(t)
    if np.any(widths <= 0):
        return None
    weights = widths / (t[-1]-t[0])
    with np.errstate(over='ignore', invalid='ignore'):
        average = float(np.dot(weights, y[:-1]*.5 + y[1:]*.5))
        left, right = y[:-1]-average, y[1:]-average
        integral = float(np.dot(weights, (left**2+left*right+right**2)/3))
    if not np.isfinite(average) or not np.isfinite(integral) or integral < 0:
        return None
    rms = integral**.5
    relative = 100*(rms/abs(average)) if average else None
    return dict(time_mean_Nm=average, rms_Nm=rms, n_samples=len(t),
                rms_pct_of_time_mean=relative if relative is not None and np.isfinite(relative) else None)


def read_drive_current(path, time_ms):
    headers, values = numeric_csv(path)
    axis = next((column for column in headers if column.startswith('Time [')), None)
    if axis is None:
        raise ValueError('电流报告缺少官方时间列')
    timestamps = values(axis)*unit(axis, TIME_UNITS_MS)
    if len(timestamps)!=len(time_ms) or not np.allclose(timestamps,time_ms,atol=1e-7,rtol=1e-8):
        raise ValueError('原生三相电流与转矩的时间网格不同')
    series = {}
    for channel, quantity in CURRENT_CHANNELS.items():
        columns = [column for column in headers if column.split(' [',1)[0]==quantity]
        if len(columns)!=1:
            raise ValueError('电流报告缺少唯一的原生相电流字段 '+quantity)
        column = columns[0]
        current = values(column)*unit(column, {'A':1,'mA':1e-3,'kA':1e3,'uA':1e-6,'µA':1e-6})
        if not np.isfinite(current).all():
            raise ValueError('原生相电流包含无效值')
        series[channel] = current.tolist()
    return series


class MotorWaveforms:
    def __init__(self, motor, bound_archive=None):
        self.motor = motor
        self.bound_archive = bound_archive if bound_archive is not None else BoundMotorArchive(motor.root, motor)

    @staticmethod
    def _archive_catalog(dataset, label, version, rows):
        cases = []
        for row in rows:
            verified = row['csv_verified']
            case = dict(id=row['case'], material=row['case'], available=verified,
                        accepted=(row.get('metrics') or {}).get('accepted'),
                        reason=row.get('reason'), source='official_CSV' if verified else 'saved_summary_only')
            if dataset == BOUND_ARCHIVE:
                case['source_version'] = 'V8_2/'+row['actual_csv_prefix']
            cases.append(case)
        return dict(id=dataset, label=label, version=version, measurement_protocol='v8_2_cycle1', cases=cases)

    def catalog(self):
        datasets, errors = [], []
        archived = self.motor.archived_results()
        if archived:
            datasets.append(self._archive_catalog(FINAL_ARCHIVE, 'V8_2 final 原官方结果', FINAL_VERSION, archived))
            if self.bound_archive.available():
                try:
                    bound = self.bound_archive.records(archived)
                    datasets.append(self._archive_catalog(BOUND_ARCHIVE, 'V8_2 同报告绑定原库', BOUND_VERSION, bound))
                except (OSError, ValueError, KeyError, TypeError) as error:
                    errors.append(dict(dataset=BOUND_ARCHIVE, error=str(error)))
        for job in self.motor.jobs():
            if job['status'] not in ('completed', 'completed_with_failures'):
                continue
            try:
                folder = self.motor.path(job['id'])
                manifest = json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
                cases = []
                for c in manifest['cases']:
                    if not re.fullmatch(r'case_\d{2}', c['id']):
                        raise ValueError('无效算例 ID')
                    path = folder/c['id']/'result.json'
                    row = dict(id=c['id'], material=c['material'], available=False, accepted=None)
                    if path.is_file():
                        result = json.loads(path.read_text(encoding='utf-8'))
                        row.update(available=True, accepted=result.get('accepted'), source='official_CSV')
                    else:
                        row['reason'] = '该案未生成完整官方结果；失败现场保留'
                    cases.append(row)
                datasets.append(dict(id=job['id'], label=job['id'], version=manifest['model_version'],
                    measurement_protocol=manifest.get('measurement_protocol', 'v8_2_cycle1'), cases=cases))
            except (OSError, ValueError, KeyError, TypeError) as error:
                errors.append(dict(dataset=job['id'], error=str(error)))
        return dict(version=VERSION, datasets=datasets, errors=errors, new_native_solves=0)

    def _archive_paths(self, dataset, case):
        rows = self.motor.archived_results(case_id=case)
        if not rows:
            raise ValueError('历史算例不存在')
        bound = dataset == BOUND_ARCHIVE
        row = (self.bound_archive.records(rows) if bound else rows)[0]
        if not row['csv_verified']:
            raise ValueError(row.get('reason') or '该归档没有完整官方 CSV')
        prefix = row.get('actual_csv_prefix', 'final_resolved')
        resolve = self.bound_archive.source_file if bound else self.motor.archive_file
        route = ('/api/workbench/waveforms/bound-archive/' if bound else '/api/workbench/motor/archive/')
        url_prefix = route + quote(case, safe='') + '/files/'
        names = {key: prefix+'_'+relative for key, relative in FILES.items()}
        names = {key: name for key, name in names.items()
                 if key not in OPTIONAL_FILES or name in row['files']}
        paths = {key: resolve(case, name) for key, name in names.items()}
        record = dict(dataset=dataset, case=case, material=case,
            model_version=BOUND_VERSION if bound else FINAL_VERSION, measurement_protocol='v8_2_cycle1',
            metrics=row['metrics'], files={k: url_prefix+quote(name, safe='/') for k, name in names.items()},
            legacy_protocol_alias=None)
        if bound:
            record.update(source_version='V8_2/'+prefix, waveform_source_files=names)
            if 'report_binding' in row:
                record['report_binding'] = row['report_binding']
                record['binding_evidence'] = {
                    name: dict(url=url_prefix+quote(name, safe='/'), sha256=row['files'][name]['sha256'])
                    for name in BINDING_PROOFS
                }
        return paths, record

    def _paths(self, dataset, case):
        if not isinstance(case, str):
            raise ValueError('无效算例 ID')
        if dataset in (FINAL_ARCHIVE, BOUND_ARCHIVE):
            return self._archive_paths(dataset, case)
        if not isinstance(dataset, str) or not re.fullmatch(r'scan_[0-9a-f]{12}', dataset):
            raise ValueError('请选择当前目录内的官方 V8_2 数据集')
        if not re.fullmatch(r'case_\d{2}', case):
            raise ValueError('无效算例 ID')
        if self.motor.state(dataset)['status'] not in ('completed', 'completed_with_failures'):
            raise ValueError('扫描结束后才能比较官方波形')
        job = self.motor.path(dataset)
        manifest = json.loads((job/'manifest.json').read_text(encoding='utf-8'))
        matches = [c for c in manifest['cases'] if c['id'] == case]
        if len(matches) != 1:
            raise ValueError('该算例不属于所选任务')
        folder = (job/case).resolve()
        if not folder.is_relative_to(job.resolve()):
            raise ValueError('算例路径不属于所选任务')
        if not (folder/'result.json').is_file():
            raise ValueError('该案没有完整官方结果；不能用其他算例替代')
        saved = json.loads((folder/'result.json').read_text(encoding='utf-8'))
        protocol = manifest.get('measurement_protocol', 'v8_2_cycle1')
        alias = 'measurement_protocol' not in manifest and saved['metric_protocol'] == LEGACY_PROTOCOL
        if saved['metric_protocol'] != protocol and not (alias and protocol == 'v8_2_cycle1'):
            raise ValueError('结果与任务测量协议不同')
        for name, digest in saved['csv_hashes'].items():
            source = (folder/name).resolve()
            if not source.is_relative_to(folder) or file_hash(source) != digest:
                raise ValueError('官方 CSV 路径或哈希改变，停止比较')
        paths = {k: folder/v for k, v in FILES.items()
                 if k not in OPTIONAL_FILES or (folder/v).is_file()}
        if str(Path(FILES['drive_current'])) not in saved['csv_hashes']:
            paths.pop('drive_current', None)
        for path in paths.values():
            if str(path.relative_to(folder)) not in saved['csv_hashes']:
                raise ValueError('波形 CSV 未绑定到保存结果')
        computed = collect_metrics(folder, protocol)
        for key in ('T_avg_Nm', 'K_T_ripple_pct', 'P_Fe_W', 'P_Cu_W', 'eta_estimate_pct'):
            a, b = saved[key], computed[key]
            if a != b and (a is None or b is None or abs(a-b) > 1e-10):
                raise ValueError('官方波形与保存指标不符: '+key)
        if saved['accepted'] != computed['accepted']:
            raise ValueError('保存数值筛查与官方波形不符')
        return paths, dict(dataset=dataset, case=case, material=matches[0]['material'],
            model_version=manifest['model_version'], measurement_protocol=protocol, metrics=computed,
            files={k: '/api/workbench/files/motor/'+dataset+'/'+case+'/'+quote(FILES[k], safe='/') for k in paths},
            legacy_protocol_alias=LEGACY_PROTOCOL if alias else None)

    def _read(self, dataset, case):
        paths, record = self._paths(dataset, case)
        series, time, hashes = {}, None, {}
        current_path = paths.pop('drive_current', None)
        for name, path in paths.items():
            before = file_hash(path)
            if before != record['metrics']['csv_hashes'].get(str(Path(FILES[name]))):
                raise ValueError('官方波形与已核对指标的源哈希不符')
            headers, values = numeric_csv(path)
            tc = next((c for c in headers if 'Time' in c), None)
            match = '-Moving1.Torque' if name == 'torque' else {'core_loss':'CoreLoss', 'copper_loss':'StrandedLoss', 'solid_loss':'SolidLoss'}[name]
            yc = next((c for c in headers if c.split(' [', 1)[0] == match), None)
            if tc is None or yc is None:
                raise ValueError('缺少已知的官方时间或波形字段')
            ts = values(tc)*unit(tc, TIME_UNITS_MS)
            if time is None:
                time = ts
            elif len(time) != len(ts) or not np.allclose(time, ts, atol=1e-7, rtol=1e-8):
                raise ValueError('所选案转矩与损耗时间网格不同')
            scale = unit(yc, {'NewtonMeter':1, 'Nm':1, 'mNewtonMeter':.001} if name == 'torque' else {'W':1, 'mW':.001, 'kW':1000})
            series[name] = (values(yc)*scale).tolist()
            if file_hash(path) != before:
                raise ValueError('官方波形在读取期间改变')
            hashes[name] = before
        if current_path is not None:
            key = 'drive_current'
            expected = record['metrics']['csv_hashes'].get(str(Path(FILES[key])))
            if file_hash(current_path)!=expected:
                raise ValueError('三相电流与已核对指标的源哈希不符')
            try:
                current = read_drive_current(current_path, time)
            except (OSError, ValueError) as error:
                record['drive_current_error'] = str(error)
                record['files'].pop(key)
                if 'waveform_source_files' in record:
                    record['waveform_source_files'].pop(key)
            else:
                if file_hash(current_path)!=expected:
                    raise ValueError('官方电流在读取期间改变')
                paths[key] = current_path
                hashes[key] = expected
                series.update(current)
        record.update(time_ms=time.tolist(), series=series, csv_sha256=hashes,
                      selected_window_ms=record['metrics']['selected_window_ms'],
                      accepted=record['metrics']['accepted'])
        record['window_ripple'] = waveform_rms(time, series['torque'], record['selected_window_ms'])
        record['metrics'] = {k: v for k, v in record['metrics'].items()
                             if k not in ('model_physics_audit', 'comparison_eligibility')}
        return record, paths

    def original_sources(self, dataset, case, signals=None):
        record, paths = self._read(dataset, case)
        blobs = {}
        for signal in paths if signals is None else signals:
            blob = paths[signal].read_bytes()
            if hashlib.sha256(blob).hexdigest() != record['csv_sha256'][signal]:
                raise ValueError('已核对的官方波形在读取期间改变：'+signal)
            blobs[signal] = blob
        return record, blobs

    def torque_source(self, dataset, case):
        record, blobs = self.original_sources(dataset, case, ('torque',))
        return record, blobs['torque']

    def compare(self, data):
        if not isinstance(data, dict) or set(data) != {'selection'}:
            raise ValueError('请明确选择官方算例')
        selection = data['selection']
        if not isinstance(selection, list) or not 1 <= len(selection) <= 6:
            raise ValueError('每次选择1至6个官方算例')
        seen, records, sources = set(), [], []
        for item in selection:
            if not isinstance(item, dict) or set(item) != {'dataset', 'case'} or not all(isinstance(v, str) for v in item.values()):
                raise ValueError('无效的波形选择')
            identity = (item['dataset'], item['case'])
            if identity in seen:
                raise ValueError('不能重复选择同一算例')
            seen.add(identity)
            record, paths = self._read(*identity)
            records.append(record)
            sources.append(paths)
        versions = {(r['model_version'], r['measurement_protocol']) for r in records}
        if len(versions) != 1:
            raise ValueError('同图比较需要同一模型版本和测量协议；请分别查看不同版本')
        base = records[0]['time_ms']
        if any(len(r['time_ms']) != len(base) or not np.allclose(r['time_ms'], base, atol=1e-7, rtol=1e-8) for r in records):
            raise ValueError('不同时间网格不能叠加比较；请分别查看')
        payload = dict(version=VERSION, created_utc=datetime.now(timezone.utc).isoformat(), records=records,
            model_version=records[0]['model_version'], measurement_protocol=records[0]['measurement_protocol'],
            scope='Official raw CSV, no smoothing or resampling; same model/protocol/time grid',
            new_native_solves=0, raw_results_changed=False)
        with_current = [row for row in records if 'drive_current' in row['files']]
        if with_current:
            differences = None
            if len(with_current)>1:
                differences = {key: float(np.max(np.ptp([r['series'][key] for r in with_current], axis=0)))
                               for key in CURRENT_CHANNELS}
            payload['drive_current_comparison'] = dict(
                available_cases=[dict(dataset=r['dataset'],case=r['case']) for r in with_current],
                selection_count=len(records), max_between_cases_A=differences)
        return payload, sources

    def export(self, data):
        payload, sources = self.compare(data)
        stream = io.StringIO(newline='')
        writer = csv.writer(stream)
        writer.writerow(['dataset','case','material','time_ms','torque_Nm','core_loss_W','copper_loss_W','solid_loss_W','in_metric_window'])
        for r in payload['records']:
            for i, t in enumerate(r['time_ms']):
                lo, hi = r['selected_window_ms']
                writer.writerow([r['dataset'],r['case'],r['material'],t,r['series']['torque'][i],
                    r['series']['core_loss'][i],r['series']['copper_loss'][i],
                    r['series'].get('solid_loss', ['']*len(r['time_ms']))[i],lo-1e-7 <= t <= hi+1e-7])
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr('comparison.json', json.dumps(payload,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
            bundle.writestr('comparison.csv', '\ufeff'+stream.getvalue())
            if 'drive_current_comparison' in payload:
                current_stream = io.StringIO(newline='')
                current_writer = csv.writer(current_stream)
                current_writer.writerow(['dataset','case','material','time_ms','phase_1_A','phase_2_A','phase_3_A'])
                for r in payload['records']:
                    if 'drive_current' in r['files']:
                        for i, t in enumerate(r['time_ms']):
                            current_writer.writerow([r['dataset'],r['case'],r['material'],t,
                                *[r['series'][channel][i] for channel in CURRENT_CHANNELS]])
                bundle.writestr('drive_currents.csv', '\ufeff'+current_stream.getvalue())
            for r, paths in zip(payload['records'], sources):
                for name, path in paths.items():
                    raw = path.read_bytes()
                    if hashlib.sha256(raw).hexdigest() != r['csv_sha256'][name]:
                        raise ValueError('官方文件在下载准备期间改变')
                    actual = r.get('waveform_source_files', {}).get(name, path.name)
                    bundle.writestr(r['dataset']+'/'+r['case']+'/'+actual, raw)
                for name, proof in r.get('binding_evidence', {}).items():
                    raw = self.bound_archive.source_file(r['case'], name).read_bytes()
                    if hashlib.sha256(raw).hexdigest() != proof['sha256']:
                        raise ValueError('报告绑定证据在下载准备期间改变')
                    bundle.writestr(r['dataset']+'/'+r['case']+'/'+name, raw)
        output.seek(0)
        return output
