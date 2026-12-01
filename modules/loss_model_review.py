"""Compare saved loss coefficients with another declared measurement series."""
import io
import json
import math
import zipfile
from pathlib import PureWindowsPath

from flask import Blueprint, abort, redirect, render_template, request, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from modules.external_bh_validation import MAX_CURVE_BYTES
from modules.frequency_loss_validation import (
    DIRECTION_LABELS, SOURCE_KINDS, FrequencyLossValidation, _peak_matching,
    read_frequency_table, read_series_source,
)
from modules.shared_loss_fit import COEFFICIENTS, VERSION as FIT_VERSION
from modules.system_data import csv_bytes, json_bytes, sha256, workpack_bytes


VERSION = 'loss_model_external_review_v1'
FILENAME = 'loss_model_review.zip'
REPORT = 'loss_model_review.json'
MODEL_LABELS = dict(saved_catalog='原目录系数', nonnegative='三项非负拟合', fixed_classical='固定 Kc 候选')


def _loss(row, coefficients):
    b = row.get('observed_peak_T', row['peak_T'])
    f = row['frequency_Hz']
    kh, kc, ke = (coefficients[key] for key in COEFFICIENTS)
    return math.fsum((kh*f*b*b, kc*f*f*b*b, ke*(f*b)**1.5))


def _metrics(points):
    if not points:
        return dict(points=0, mean_absolute_relative_pct=None, max_absolute_relative_pct=None, mean_absolute_W_kg=None)
    return dict(points=len(points),
                mean_absolute_relative_pct=math.fsum(abs(p['relative_error_pct'])/len(points) for p in points),
                max_absolute_relative_pct=max(abs(p['relative_error_pct']) for p in points),
                mean_absolute_W_kg=math.fsum(abs(p['error_W_kg'])/len(points) for p in points))


class LossModelReview:
    def __init__(self, packages, catalog, analysis=None):
        self.packages, self.catalog, self.analysis = packages, catalog, analysis
        self.frequency = FrequencyLossValidation(packages)

    def candidate(self, artifact):
        record, report = self.frequency.read(artifact)
        if report['version'] != FIT_VERSION or not report['source'].get('reported_grade'):
            raise ValueError('请选择注明牌号且已拟合共用系数的多频记录')
        return record, report

    def save(self, artifact, form, filename, blob):
        candidate, fit_report = self.candidate(artifact)
        table = read_frequency_table(blob)
        source = read_series_source(form, table)
        grade = fit_report['source']['reported_grade']
        if not source['reported_grade'] or source['reported_grade'].casefold() != grade.casefold():
            raise ValueError('复核表与拟合记录的牌号须一致')
        direction, trained_direction = source['direction'], fit_report['source']['direction']
        if direction != 'unspecified' and trained_direction != 'unspecified' and direction != trained_direction:
            raise ValueError('复核表与拟合记录的测量方向不同')
        if table['amplitude'] != 'B' or table['loss_unit'] != 'W/kg':
            raise ValueError('系数复核需要 B 峰值和质量损耗（W/kg 或每周期 J/kg）')
        matching = _peak_matching(table, form.get('peak_tolerance_T', '').strip())
        fitting, observation = fit_report['rows'], table['rows']
        def signature(row):
            return (row['frequency_Hz'], row.get('observed_peak_T', row['peak_T']), row['loss'])
        original_points = {signature(row) for row in fitting}
        if sha256(blob) == fit_report['original']['sha256'] or all(signature(row) in original_points for row in observation):
            raise ValueError('复核表重复了拟合记录的原点，请使用另一份测量表')
        shared = fit_report['shared_B_fit']
        raw_catalog, catalog = self.catalog.snapshot()
        catalog_row = next((row for row in catalog['records'] if row['grade'].casefold() == grade.casefold()), None)
        models = {name: dict(coefficients_mass=fit['coefficients_mass'], source='saved_frequency_fit')
                  for name, fit in shared['fits'].items()}
        if catalog_row:
            estimate = catalog_row['saved_estimate']
            models['saved_catalog'] = dict(coefficients_mass=dict(Kh=estimate['Kh_fit_mass'], Kc=estimate['Kc_classical_mass'],
                                                                 Ke=estimate['Ke_fit_mass']),
                                          source='saved_manufacturer_catalog_estimate')
        for model in models.values():
            values = model['coefficients_mass']
            if set(values) != set(COEFFICIENTS) or any(type(v) not in (float,int) or not math.isfinite(v) or v < 0 for v in values.values()):
                raise ValueError('保存系数包含无效数值或单位')
        bounds_b = shared['training_B_range_T']
        bounds_f = [min(shared['training_frequencies_Hz']), max(shared['training_frequencies_Hz'])]
        points = []
        try:
            for row in observation:
                b = row.get('observed_peak_T', row['peak_T'])
                inside = bounds_b[0] <= b <= bounds_b[1] and bounds_f[0] <= row['frequency_Hz'] <= bounds_f[1]
                results = {}
                for name, model in models.items():
                    predicted = _loss(row, model['coefficients_mass'])
                    delta = predicted-row['loss']
                    relative = 100*(predicted/row['loss']-1)
                    if not all(math.isfinite(v) for v in (predicted,delta,relative)):
                        raise ValueError('损耗复核超出有限数值范围，请核对原表单位和量级')
                    results[name] = dict(predicted_W_kg=predicted, error_W_kg=delta, relative_error_pct=relative)
                points.append(dict(row, used_B_T=b, in_training_bounds=inside, models=results))
        except OverflowError as error:
            raise ValueError('损耗复核超出有限数值范围，请核对原表单位和量级') from error
        summary = {name: _metrics([row['models'][name] for row in points if row['in_training_bounds']]) for name in models}
        report = dict(version=VERSION, source=source, grade=grade, candidate_source=fit_report['source'], models=models,
                      source_fit=dict(id=candidate['id'], sha256=candidate['sha256'], version=fit_report['version']),
                      original=dict(filename=PureWindowsPath(filename).name, bytes=len(blob), sha256=sha256(blob)),
                      table={key: table[key] for key in ('amplitude','loss_unit','amplitude_column','loss_column')},
                      training_bounds=dict(B_T=bounds_b, frequency_Hz=bounds_f),
                      summary=summary, points=points, inside_points=sum(row['in_training_bounds'] for row in points),
                      extrapolated_points=sum(not row['in_training_bounds'] for row in points),
                      direction_alignment_verified=direction != 'unspecified' and direction == trained_direction,
                      specimen_identity_match_verified=False, observations_used_for_fitting=False,
                      motor_coefficients_changed=False, catalog_snapshot_sha256=sha256(raw_catalog))
        if matching:
            report['table']['peak_matching'] = matching
        files = {'original/loss_table.csv':blob, REPORT:json_bytes(report), 'source/frequency_fit.zip':self.packages.read(artifact)[1],
                 'source/catalog_reference.json':raw_catalog,
                 'loss_model_comparison.csv':csv_bytes([
                     dict(source_row=row['source_row'],frequency_Hz=row['frequency_Hz'],peak_B_T=row['used_B_T'],
                          observed_W_kg=row['loss'],in_training_bounds=row['in_training_bounds'],model=name,**values)
                     for row in points for name,values in row['models'].items()])}
        return self.packages.register_bytes(workpack_bytes(files), '损耗系数外部复核 · '+source['specimen_id'][:120],
                                            '保存系数与另一份测量表的逐点对照。', source_filename=FILENAME)

    def read(self, artifact):
        record, blob = self.packages.read(artifact)
        if record.get('source_filename') != FILENAME:
            raise ValueError('损耗复核包类型不符')
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            report = json.loads(archive.read(REPORT))
            source = archive.read('source/frequency_fit.zip')
            if (report['version'] != VERSION or sha256(source) != report['source_fit']['sha256']
                    or sha256(archive.read('original/loss_table.csv')) != report['original']['sha256']
                    or sha256(archive.read('source/catalog_reference.json')) != report['catalog_snapshot_sha256']):
                raise ValueError('损耗复核包与原始资料绑定不符')
        return record, report

    def motor_plans(self, report):
        if self.analysis is None:
            return []
        return [row for row in self.analysis.records()
                if row['status'] != 'invalid' and row.get('catalog_loss',{}).get('grade') == report['grade']
                and row['catalog_loss'].get('reference_version') != 'reviewed_motor_loss_snapshot_v1'
                and row['status'] == 'model_snapshot_ready_not_submitted']

    def prepare_motor(self, artifact, form):
        from modules.motor_queue import QueueLease
        from modules.reviewed_motor_loss import MODELS
        record, report = self.read(artifact)
        if self.analysis is None or form.get('model') not in MODELS or form['model'] not in report['models']:
            raise ValueError('请选择已经复核的损耗系数和已准备工程的同牌号计划')
        base = next((row for row in self.motor_plans(report) if row['id'] == form.get('base_plan')),None)
        if base is None:
            raise ValueError('所选同牌号基础计划不可读取，请刷新原记录')
        lease = QueueLease(self.analysis.storage.parent/'reviewed_loss_plan.lease')
        if not lease.acquire():
            raise ValueError('正在准备同一存储的损耗方案，请稍后重开')
        try:
            for row in self.analysis.records():
                loss = row.get('catalog_loss',{})
                if (row['status'] != 'invalid' and row.get('native_import_id') == base['native_import_id']
                        and row.get('measurement_protocol') == base['measurement_protocol']
                        and loss.get('review_sha256') == record['sha256']
                        and loss.get('coefficient_model') == form['model']):
                    plan = row
                    break
            else:
                plan = self.analysis.prepare(dict(native_import=base['native_import_id'],cores=base['cores'],
                    measurement_protocol=base['measurement_protocol'],
                    reviewed_loss=dict(id=record['id'],sha256=record['sha256'],model=form['model'])))
            if plan['status'] == 'ready_for_model_preparation':
                plan = self.analysis.prepare_model(plan['id'])
            return plan
        finally:
            lease.release()


def create_loss_model_review_routes(service):
    bp = Blueprint('loss_model_review', __name__)
    labels = dict(source_kinds=SOURCE_KINDS, direction_labels=DIRECTION_LABELS, model_labels=MODEL_LABELS)

    @bp.get('/frequency-loss-validation/<artifact>/review')
    def page(artifact):
        try:
            candidate, fit = service.candidate(artifact)
        except (ValueError,OSError,KeyError,TypeError):
            abort(404)
        return render_template('loss_model_review.html', candidate=candidate, fit=fit, form={}, **labels)

    @bp.post('/frequency-loss-validation/<artifact>/review')
    def save(artifact):
        request.max_content_length = MAX_CURVE_BYTES+64*1024
        try:
            candidate, fit = service.candidate(artifact)
        except (ValueError,OSError,KeyError,TypeError):
            abort(404)
        form = {}
        try:
            form = request.form.to_dict()
            upload = request.files.get('loss_table')
            if upload is None or not upload.filename:
                raise ValueError('请选择另一份损耗测量 CSV')
            record = service.save(artifact,form,upload.filename,upload.stream.read(MAX_CURVE_BYTES+1))
        except RequestEntityTooLarge:
            return render_template('loss_model_review.html',candidate=candidate,fit=fit,form=form,error='损耗表最多 2 MiB',**labels),413
        except (ValueError,OSError,KeyError,TypeError) as error:
            return render_template('loss_model_review.html',candidate=candidate,fit=fit,form=form,error=str(error),**labels),400
        return redirect(url_for('.result',artifact=record['id']),code=303)

    @bp.get('/loss-model-review/<artifact>')
    def result(artifact):
        try:
            record, report = service.read(artifact)
        except (ValueError,OSError,KeyError,TypeError):
            abort(404)
        return render_template('loss_model_review.html',record=record,report=report,motor_plans=service.motor_plans(report),**labels)

    @bp.post('/loss-model-review/<artifact>/motor-plan')
    def motor_plan(artifact):
        request.max_content_length = 64*1024
        try:
            record, report = service.read(artifact)
        except (ValueError,OSError,KeyError,TypeError):
            abort(404)
        try:
            plan = service.prepare_motor(artifact,request.form.to_dict())
        except RequestEntityTooLarge:
            return render_template('loss_model_review.html',record=record,report=report,motor_plans=service.motor_plans(report),
                                   motor_error='方案请求过大',**labels),413
        except (ValueError,OSError,KeyError,TypeError) as error:
            return render_template('loss_model_review.html',record=record,report=report,motor_plans=service.motor_plans(report),
                                   motor_error=str(error),**labels),400
        return redirect('/calibrated-motor/analysis/'+plan['id'],code=303)

    return bp
