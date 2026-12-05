"""Compare loss coefficients using one saved, uncoupled magnetic field history."""
import io
import json
import math
import tempfile
import zipfile
from pathlib import Path, PureWindowsPath

import numpy as np
from flask import Blueprint, abort, redirect, render_template, request, send_file, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from modules.catalog_motor_loss import OBJECT_REPORT, SNAPSHOT, _read_report, object_expressions
from modules.external_bh_validation import MAX_CURVE_BYTES
from modules.material_loss_reference import MaterialLossReference
from modules.motor_loss_scenarios import completed_loss_case
from modules.reviewed_motor_loss import decode_snapshot
from modules.sine_volume_loss_holdout import fit_sine_volume_holdout
from modules.system_data import csv_bytes, json_bytes, sha256, workpack_bytes
from modules.torque_windows import sample_window_indices


VERSION = 'same_field_loss_basis_v1'
COMPARISON_VERSION = 'same_field_loss_comparison_v1'
FILENAME = 'motor_loss_basis.zip'
COMPARISON_FILENAME = 'same_field_loss_comparison.zip'
REPORT = 'loss_basis.json'
PARTS = dict(Kh='HysteresisLoss',Kc='EddyCurrentLoss',Ke='ExcessLoss')
LABELS = dict(solved='原生求解系数',catalog='原目录系数',nonnegative='三项非负拟合',fixed_classical='固定 Kc 候选')


def time_mean(times_ms, values):
    return math.fsum((a+b)*.5*(end-start) for start,end,a,b in zip(times_ms,times_ms[1:],values,values[1:]))/(times_ms[-1]-times_ms[0])


def rescale_basis(report, coefficients):
    if set(coefficients) != {'Kh','Kc','Ke','Y','Kdc'} or coefficients['Y'] != 2 or coefficients['Kdc'] != 0:
        raise ValueError('同场缩放需要 Electrical Steel 的 Y=2、Kdc=0 系数')
    if any(type(v) not in (int,float) or not math.isfinite(v) or v < 0 for v in coefficients.values()):
        raise ValueError('损耗系数须为非负有限数值')
    source = report['source_coefficients']
    total = np.zeros(len(report['time_ms']))
    for symbol,kind in PARTS.items():
        if source[symbol] == 0 and coefficients[symbol] != 0:
            raise ValueError(f'源场解的 {symbol} 为零，无法从该分项推得新的非零系数响应')
        ratio = coefficients[symbol]/source[symbol] if source[symbol] else 0
        total += np.asarray(report['insert_components_W'][kind])*ratio
    fixed = np.asarray(report['fixed_loss_W'])
    if not np.all(np.isfinite(total+fixed)):
        raise ValueError('同场损耗缩放超出有限数值范围')
    return dict(insert_W=total.tolist(),fixed_W=fixed.tolist(),total_W=(total+fixed).tolist(),
                insert_mean_W=time_mean(report['time_ms'],total),fixed_mean_W=time_mean(report['time_ms'],fixed),
                total_mean_W=time_mean(report['time_ms'],total+fixed))


def same_field_window(record, report, basis, start, stop):
    try:
        low, high = float(start), float(stop)
    except (TypeError,ValueError) as error:
        raise ValueError('请填写区间起点和终点（毫秒）') from error
    if not all(math.isfinite(value) for value in (low,high)) or low >= high:
        raise ValueError('请选择递增的有效时间区间')
    times = basis['time_ms']
    native = basis['native_total_W']
    if (report['same_field_history'] is not True or basis['source_execution'] != report['source_execution']
            or basis['version'] != VERSION
            or basis['source_solved_project_sha256'] != report['source_solved_project_sha256']
            or len(times) < 2 or len(times) != len(native)
            or not all(math.isfinite(t) for t in times) or any(a >= b for a,b in zip(times,times[1:]))):
        raise ValueError('保存场解的时序与同场对照不一致')
    indices = sample_window_indices(times,low,high)
    selected = [times[i] for i in indices]
    time_steps = [b-a for a,b in zip(selected,selected[1:])]
    duration = selected[-1]-selected[0]

    def energy(power):
        return math.fsum(dt*(a/2+b/2) for dt,a,b in zip(time_steps,power,power[1:]))
    original = energy([native[i] for i in indices])
    grouped = {row['model']:[] for row in report['metrics']}
    for row in report['series']:
        grouped[row['model']].append(row)
    metrics, series = [], []
    for name, rows in grouped.items():
        if [row['time_ms'] for row in rows] != times:
            raise ValueError('损耗方案的原始时刻不一致')
        points = [rows[i] for i in indices]
        insert, fixed, total = (energy([row[key] for row in points]) for key in ('insert_W','fixed_W','total_W'))
        if not all(math.isfinite(value) for value in (insert,fixed,total,original)) or not math.isclose(
                insert+fixed,total,rel_tol=1e-10,abs_tol=1e-10):
            raise ValueError('同场区间铁损未闭合或数值超出有限范围')
        metrics.append(dict(model=name,insert_energy_mJ=insert,fixed_energy_mJ=fixed,total_energy_mJ=total,
                            total_time_mean_W=total/duration,delta_native_energy_mJ=total-original))
        series.extend(points)
    return dict(version='same_field_loss_window_v1',comparison=dict(id=record['id'],sha256=record['sha256']),
                source_execution=report['source_execution'],source_solved_project_sha256=report['source_solved_project_sha256'],
                basis=report['basis'],requested_window_ms=[low,high],sampled_window_ms=[selected[0],selected[-1]],
                n_samples=len(indices),sample_indices=indices,native_energy_mJ=original,metrics=metrics,series=series,
                units=dict(time='ms', power='W', energy='mJ'),same_field_history=True,new_native_solves=0)


class MotorLossBasis:
    def __init__(self, execution, packages):
        self.execution, self.packages = execution, packages

    def cases(self):
        return [row for row in self.execution.records() if completed_loss_case(row)
                and row['result']['loss_estimate_metrics']['object_report']['status'] == 'exported']

    def available(self):
        return [row for row in self.packages.records() if row.get('readable') and row.get('source_filename') == FILENAME]

    def _models(self, source):
        solved = source['catalog_loss']['coefficients']
        models = dict(solved=dict(coefficients=solved,source_kind='actual_native_material'))
        with zipfile.ZipFile(self.execution.path(source['id'])/'inputs/source_bundle.zip') as archive:
            snapshot = archive.read(SNAPSHOT)
        if source['catalog_loss']['reference_version'] == 'reviewed_motor_loss_snapshot_v1':
            decoded = decode_snapshot(snapshot)
            raw = decoded['raw_catalog']
            density = source['catalog_loss']['density_kg_per_m3']
            for name,model in decoded['fit']['shared_B_fit']['fits'].items():
                coefficients = {key:value*density for key,value in model['coefficients_mass'].items()}
                coefficients.update(Y=2,Kdc=0)
                if coefficients == solved:
                    continue
                models[name] = dict(coefficients=coefficients,source_kind='saved_published_frequency_fit',
                                    source_reference=decoded['fit']['source']['source_reference'])
        else:
            raw = snapshot
        catalog = MaterialLossReference.decode(raw)
        grade = source['catalog_loss']['grade']
        row = next(row for row in catalog['records'] if row['grade'] == grade)
        estimate = row['saved_estimate']
        coefficients = dict(Kh=estimate['Kh_fit_volumetric'],Kc=estimate['Kc_classical_volumetric'],
                            Ke=estimate['Ke_fit_volumetric'],Y=2,Kdc=0)
        models['catalog'] = dict(coefficients=coefficients,source_kind='saved_catalog_estimate',reference_sha256=sha256(raw))
        return models

    def save_basis(self, artifact, filename, blob):
        if not blob or len(blob)>MAX_CURVE_BYTES:
            raise ValueError('请选择最多 2 MiB 的官方损耗分项 CSV')
        source = self.execution.get(artifact)
        if not completed_loss_case(source) or source['catalog_loss']['coefficients'].get('Y') != 2 or source['catalog_loss']['coefficients'].get('Kdc') != 0:
            raise ValueError('请选择已完成、Y=2、Kdc=0 的101点 Electrical Steel 损耗案')
        scope = source['result']['catalog_loss_native_scope']
        if scope['core_loss_effect_on_field'] is not False:
            raise ValueError('同场系数对照需要已保存的损耗与磁场解耦设置')
        inserts = scope['inserts']
        expressions = [f'{kind}({name})' for kind in ('CoreLoss',*PARTS.values()) for name in inserts]
        expressions += ['CoreLoss(Stator)','CoreLoss(Rotor_1)','CoreLoss',*PARTS.values()]
        times_ms = source['result']['metrics']['time_ms']
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)/'components.csv'
            path.write_bytes(blob)
            _,traces,_ = _read_report(path,expressions,times_ms)
        loss = source['result']['loss_estimate_metrics']
        if not np.allclose(traces['CoreLoss'],loss['traces_W']['CoreLoss'],rtol=1e-10,atol=1e-10):
            raise ValueError('分项 CSV 的总损耗与选定场解的官方 CSV 不一致')
        object_path = self.execution.path(artifact)/OBJECT_REPORT
        if sha256(object_path.read_bytes()) != loss['csv_hashes'][OBJECT_REPORT]:
            raise ValueError('选定场解的逐对象官方CSV已变化')
        _,original,_ = _read_report(object_path,object_expressions(scope['core_loss_objects']),times_ms)
        for name in scope['core_loss_objects']:
            key = f'CoreLoss({name})'
            if not np.allclose(traces[key],original[key],rtol=1e-10,atol=1e-10):
                raise ValueError('分项 CSV 的对象损耗与选定场解不一致')
        errors = [float(np.max(abs(traces[f'CoreLoss({name})']-sum(traces[f'{kind}({name})'] for kind in PARTS.values())))) for name in inserts]
        components = {kind:sum(traces[f'{kind}({name})'] for name in inserts) for kind in PARTS.values()}
        fixed = traces['CoreLoss(Stator)']+traces['CoreLoss(Rotor_1)']
        reconstructed = sum(components.values())+fixed
        if not np.allclose(reconstructed,traces['CoreLoss'],rtol=1e-8,atol=1e-10) or any(
                not np.allclose(traces[f'CoreLoss({name})'],sum(traces[f'{kind}({name})'] for kind in PARTS.values()),rtol=1e-8,atol=1e-10) for name in inserts):
            raise ValueError('原生三分项未与对象或总 CoreLoss 闭合')
        source_blob = json_bytes(source)
        report = dict(version=VERSION,source_execution=artifact,source_execution_sha256=sha256(source_blob),
                      source_solved_project_sha256=source['result']['solved_project_sha256'],grade=source['catalog_loss']['grade'],
                      original=dict(filename=PureWindowsPath(filename).name,sha256=sha256(blob),bytes=len(blob)),
                      source_coefficients=source['catalog_loss']['coefficients'],models=self._models(source),time_ms=times_ms,
                      source_coefficient_model=source['catalog_loss'].get('coefficient_model'),
                      insert_components_W={key:values.tolist() for key,values in components.items()},fixed_loss_W=fixed.tolist(),
                      native_total_W=traces['CoreLoss'].tolist(),source_mean_torque_Nm=source['result']['metrics']['T_avg_Nm'],
                      source_torque_numerical_acceptance=source['result']['metrics']['torque_numerical_acceptance'],
                      original_insert_count=len(inserts),max_per_object_closure_W=max(errors),
                      component_source_kind='declared_official_report_matched_to_saved_object_CoreLoss',
                      max_total_closure_W=float(np.max(abs(reconstructed-traces['CoreLoss']))),
                      new_native_solves=0,scope='Coefficient response on one native field history with CoreLoss effect on field disabled')
        identity = rescale_basis(report,report['source_coefficients'])
        if not np.allclose(identity['total_W'],report['native_total_W'],rtol=1e-8,atol=1e-10):
            raise ValueError('同场原系数复算与原生总损耗不一致')
        files = {'original/loss_components.csv':blob,'source/execution.json':source_blob,REPORT:json_bytes(report)}
        return self.packages.register_bytes(workpack_bytes(files),report['grade']+' 已解场损耗分项',
                                            '原生分项、原系数闭合及可用系数来源。',source_filename=FILENAME)

    def read_basis(self, artifact):
        record,blob = self.packages.read(artifact)
        if record.get('source_filename') != FILENAME:
            raise ValueError('请选择已保存的原生分项场解')
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            report = json.loads(archive.read(REPORT))
            if (report['version'] != VERSION or sha256(archive.read('original/loss_components.csv')) != report['original']['sha256']
                    or sha256(archive.read('source/execution.json')) != report['source_execution_sha256']):
                raise ValueError('损耗分项场解来源绑定不符')
        return record,report

    def compare(self, artifact, selected):
        basis,report = self.read_basis(artifact)
        if not selected or len(selected) != len(set(selected)) or not set(selected) <= set(report['models']):
            raise ValueError('请选择已保存且不同的系数模型')
        models = {name:report['models'][name] for name in selected}
        return self._save_comparison(basis,report,models)

    def compare_sine_table(self, artifact, filename, blob, form):
        basis,report = self.read_basis(artifact)
        if not blob or len(blob) > MAX_CURVE_BYTES:
            raise ValueError('请选择最多 2 MiB 的正弦实测能量 CSV')
        grade = (form.get('published_grade') or '').strip()
        if grade.casefold() != report['grade'].casefold():
            raise ValueError('实测表牌号须与保存场解牌号一致')
        reference = (form.get('source_reference') or '').strip()
        direction = (form.get('direction') or '').strip()
        specimen = (form.get('specimen') or '').strip()
        if not 0 < len(reference) <= 240 or len(specimen) > 120:
            raise ValueError('请填写原表出处（最多 240 字），卷号可留空（最多 120 字）')
        if direction not in ('','RD','TD'):
            raise ValueError('试样方向请选择 RD、TD 或原表未注明')
        study = fit_sine_volume_holdout(blob,report['source_coefficients'])
        study.update(declared_source=dict(grade=grade,reference=reference,direction=direction or None,
                                          specimen=specimen or None),
                     table=dict(filename=PureWindowsPath(filename).name,sha256=sha256(blob),bytes=len(blob)))
        models = {'solved':report['models']['solved']}
        for fold in study['folds']:
            models[fold['model']] = dict(
                label=f"{fold['training_frequency_Hz']:g} Hz 选参",
                coefficients=fold['coefficients'],source_kind='declared_sine_volume_frequency_holdout',
                training_frequency_Hz=fold['training_frequency_Hz'],holdout_frequency_Hz=fold['holdout_frequency_Hz'],
            )
        return self._save_comparison(basis,report,models,(study,blob))

    def _save_comparison(self, basis, report, models, volume_table=None):
        rows,series = [],[]
        original = rescale_basis(report,report['source_coefficients'])
        for name,law in models.items():
            values = rescale_basis(report,law['coefficients'])
            rows.append(dict(model=name,insert_mean_W=values['insert_mean_W'],fixed_mean_W=values['fixed_mean_W'],
                             total_mean_W=values['total_mean_W'],delta_total_from_solved_W=values['total_mean_W']-original['total_mean_W']))
            series.extend(dict(model=name,time_ms=t,insert_W=i,fixed_W=f,total_W=total)
                          for t,i,f,total in zip(report['time_ms'],values['insert_W'],values['fixed_W'],values['total_W'],strict=True))
        result = dict(version=COMPARISON_VERSION,basis=dict(id=basis['id'],sha256=basis['sha256']),grade=report['grade'],
                      source_execution=report['source_execution'],source_solved_project_sha256=report['source_solved_project_sha256'],
                      source_mean_torque_Nm=report['source_mean_torque_Nm'],source_torque_numerical_acceptance=report['source_torque_numerical_acceptance'],
                      time_window_ms=[report['time_ms'][0],report['time_ms'][-1]],models=models,
                      metrics=rows,series=series,same_field_history=True,new_native_solves=0)
        extra_files = {}
        if volume_table is not None:
            study, blob = volume_table
            result['volume_sine_holdout'] = study
            extra_files = {'original/volume_sine_loss.csv':blob,'sine_frequency_holdout_points.csv':csv_bytes(study['points'])}
        files = {'source/loss_basis.zip':self.packages.read(basis['id'])[1],'same_field_loss.json':json_bytes(result),
                 'same_field_metrics.csv':csv_bytes(rows),'same_field_series.csv':csv_bytes(series),**extra_files}
        return self.packages.register_bytes(workpack_bytes(files),report['grade']+' 同场损耗系数对照',
                                            '固定原生场历史，缩放已核验的电气钢损耗三分项。',source_filename=COMPARISON_FILENAME)

    def read_comparison(self, artifact):
        record, report, _ = self._load_comparison(artifact)
        return record, report

    def window(self, artifact, start, stop):
        record, report, blob = self._load_comparison(artifact)
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            basis_bytes = archive.read('source/loss_basis.zip')
        with zipfile.ZipFile(io.BytesIO(basis_bytes)) as basis_archive:
            basis = json.loads(basis_archive.read(REPORT))
        return same_field_window(record,report,basis,start,stop),blob

    def _load_comparison(self, artifact):
        record,blob = self.packages.read(artifact)
        if record.get('source_filename') != COMPARISON_FILENAME:
            raise ValueError('同场损耗对照包类型不符')
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            report = json.loads(archive.read('same_field_loss.json'))
            if report['version'] != COMPARISON_VERSION or sha256(archive.read('source/loss_basis.zip')) != report['basis']['sha256']:
                raise ValueError('同场损耗对照来源绑定不符')
            if 'volume_sine_holdout' in report:
                study = report['volume_sine_holdout']
                original = archive.read('original/volume_sine_loss.csv')
                if sha256(original) != study['table']['sha256'] or len(original) != study['table']['bytes']:
                    raise ValueError('正弦损耗原表来源绑定不符')
        return record,report,blob


def create_motor_loss_basis_routes(service):
    bp = Blueprint('motor_loss_basis',__name__)

    @bp.get('/motor-loss-basis')
    def page():
        if request.args.get('source'):
            for row in service.available():
                _,report = service.read_basis(row['id'])
                if report['source_execution'] == request.args['source']:
                    return redirect(url_for('.basis',artifact=row['id']))
        return render_template('motor_loss_basis.html',cases=service.cases(),bases=service.available(),labels=LABELS)

    @bp.post('/motor-loss-basis')
    def save():
        request.max_content_length = MAX_CURVE_BYTES+64*1024
        try:
            upload = request.files.get('components')
            if upload is None or not upload.filename:
                raise ValueError('请选择官方分项 CSV')
            record = service.save_basis(request.form.get('source'),upload.filename,upload.stream.read(MAX_CURVE_BYTES+1))
        except RequestEntityTooLarge:
            return render_template('motor_loss_basis.html',cases=service.cases(),bases=service.available(),labels=LABELS,error='分项 CSV 最多 2 MiB'),413
        except (ValueError,OSError,KeyError,TypeError) as error:
            return render_template('motor_loss_basis.html',cases=service.cases(),bases=service.available(),labels=LABELS,error=str(error)),400
        return redirect(url_for('.basis',artifact=record['id']),code=303)

    @bp.get('/motor-loss-basis/<artifact>')
    def basis(artifact):
        try:
            record,report = service.read_basis(artifact)
        except (ValueError,OSError,KeyError,TypeError):
            abort(404)
        return render_template('motor_loss_basis.html',record=record,basis=report,labels=LABELS)

    @bp.post('/motor-loss-basis/<artifact>/compare')
    def compare(artifact):
        request.max_content_length = 64*1024
        try:
            record = service.compare(artifact,request.form.getlist('model'))
        except (ValueError,OSError,KeyError,TypeError) as error:
            return render_template('motor_loss_basis.html',cases=service.cases(),bases=service.available(),labels=LABELS,error=str(error)),400
        return redirect(url_for('.result',artifact=record['id']),code=303)

    @bp.post('/motor-loss-basis/<artifact>/sine-holdout')
    def sine_holdout(artifact):
        try:
            record,report = service.read_basis(artifact)
        except (ValueError,OSError,KeyError,TypeError):
            abort(404)
        request.max_content_length = MAX_CURVE_BYTES+64*1024
        form = {}
        try:
            form = request.form.to_dict()
            upload = request.files.get('sine_table')
            if upload is None or not upload.filename:
                raise ValueError('请选择正弦实测能量 CSV')
            comparison = service.compare_sine_table(artifact,upload.filename,upload.stream.read(MAX_CURVE_BYTES+1),form)
        except RequestEntityTooLarge:
            return render_template('motor_loss_basis.html',record=record,basis=report,labels=LABELS,
                                   sine_form=form,sine_error='实测能量 CSV 最多 2 MiB'),413
        except (ValueError,OSError,KeyError,TypeError) as error:
            return render_template('motor_loss_basis.html',record=record,basis=report,labels=LABELS,
                                   sine_form=form,sine_error=str(error)),400
        return redirect(url_for('.result',artifact=comparison['id']),code=303)

    @bp.get('/same-field-loss/<artifact>')
    def result(artifact):
        try:
            record,report = service.read_comparison(artifact)
        except (ValueError,OSError,KeyError,TypeError):
            abort(404)
        values = request.args.to_dict()
        window = None
        if 'start_ms' in values or 'stop_ms' in values:
            try:
                window,_ = service.window(artifact,values.get('start_ms'),values.get('stop_ms'))
            except (ValueError,OSError,KeyError,TypeError) as error:
                return render_template('motor_loss_basis.html',record=record,report=report,labels=LABELS,
                                       window_form=values,window_error=str(error)),400
        return render_template('motor_loss_basis.html',record=record,report=report,labels=LABELS,
                               window_form=values,window_result=window)

    @bp.get('/same-field-loss/<artifact>/window.zip')
    def window_download(artifact):
        try:
            window, blob = service.window(artifact,request.args.get('start_ms'),request.args.get('stop_ms'))
        except (ValueError,OSError,KeyError,TypeError) as error:
            abort(400,description=str(error))
        files = {'source/same_field_loss_comparison.zip':blob,'window.json':json_bytes(window),
                 'window_energy.csv':csv_bytes(window['metrics']),'window_series.csv':csv_bytes(window['series'])}
        return send_file(io.BytesIO(workpack_bytes(files)),mimetype='application/zip',as_attachment=True,
                         download_name='same_field_loss_window.zip', max_age=0)

    return bp
