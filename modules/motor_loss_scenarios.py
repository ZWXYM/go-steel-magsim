"""Compare completed loss-law cases sharing the same frozen field inputs."""
import io
import json
import math
import zipfile

from flask import Blueprint, abort, redirect, render_template, request, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from modules.catalog_motor_loss import PROTOCOL
from modules.motor_model_audit import blocks,one,value
from modules.system_data import csv_bytes, json_bytes, sha256, workpack_bytes


VERSION = 'motor_loss_scenario_comparison_v1'
FILENAME = 'motor_loss_scenarios.zip'
REPORT = 'motor_loss_comparison.json'


def completed_loss_case(row):
    return (row.get('result_available') is True and row.get('measurement_protocol') == PROTOCOL
            and bool(row.get('catalog_loss')))


def _mean(times, values):
    return math.fsum((a+b)*.5*(end-start) for start,end,a,b in zip(times,times[1:],values,values[1:]))/(times[-1]-times[0])


def _metrics(row):
    torque, loss = row['result']['metrics'], row['result']['loss_estimate_metrics']
    mean_torque = _mean(torque['time_ms'],torque['torque_Nm'])
    result = dict(T_time_mean_Nm=mean_torque,P_em_time_mean_W=mean_torque*row['requested_protocol']['speed_rpm']*math.pi/30,
                  T_original_mean_Nm=torque['T_avg_Nm'],ripple_original_pct=torque['K_T_ripple_pct'])
    result.update({key+'_mean_W':value for key,value in loss['time_weighted_mean_W'].items()})
    breakdown = loss.get('core_loss_breakdown')
    if breakdown:
        result['insert_loss_mean_W'] = breakdown['insert_mean_W']
        result.update({key+'_loss_mean_W':value for key,value in breakdown['other_mean_W'].items()})
    return result


def compare_loss_cases(base, candidate):
    if base['id'] == candidate['id'] or not all(completed_loss_case(row) for row in (base,candidate)):
        raise ValueError('请选择两份已完成且不同的101点损耗执行记录')
    if any(base[key] != candidate[key] for key in ('measurement_protocol','requested_protocol','material_contract')):
        raise ValueError('两案的材料 B–H、方向或测量协议不同')
    for name in ('inputs/motor.aedt','inputs/material.amat','inputs/material.metadata.json'):
        if base['input_hashes'][name] != candidate['input_hashes'][name]:
            raise ValueError('两案的冻结磁场输入工程或材料来源不同')
    if (base['catalog_loss']['grade'] != candidate['catalog_loss']['grade']
            or base['result']['model_version'] != candidate['result']['model_version']
            or base['result']['catalog_loss_native_scope'] != candidate['result']['catalog_loss_native_scope']):
        raise ValueError('两案的牌号、原生模型或损耗对象范围不同')
    times = base['result']['metrics']['time_ms']
    if times != candidate['result']['metrics']['time_ms']:
        raise ValueError('两案官方转矩的时间网格不同')
    left, right = _metrics(base), _metrics(candidate)
    if left.keys() != right.keys():
        raise ValueError('两案的原生逐对象损耗输出范围不同')
    metrics = [dict(metric=key,baseline=value,candidate=right[key],difference=right[key]-value,
                    relative_difference_pct=100*(right[key]/value-1) if value else None) for key,value in left.items()]
    series = []
    for role,row in (('baseline',base),('candidate',candidate)):
        result = row['result']
        loss = result['loss_estimate_metrics']
        if loss['time_ms'] != times:
            raise ValueError('官方损耗与转矩的时间网格不同')
        series.extend(dict(role=role,time_ms=t,torque_Nm=torque,core_loss_W=core,
                           copper_loss_W=copper,solid_loss_W=solid)
                      for t,torque,core,copper,solid in zip(times,result['metrics']['torque_Nm'],
                          loss['traces_W']['CoreLoss'],loss['traces_W']['StrandedLoss'],loss['traces_W']['SolidLoss'],strict=True))
    if not all(math.isfinite(number) for row in metrics for number in row.values() if isinstance(number,(int,float))):
        raise ValueError('损耗方案差值超出有限数值范围')
    torque_difference = [b-a for a,b in zip(base['result']['metrics']['torque_Nm'],candidate['result']['metrics']['torque_Nm'],strict=True)]
    fixed_loss = ['Stator_loss_mean_W','Rotor_1_loss_mean_W']
    controls = dict(max_abs_torque_difference_Nm=max(abs(v) for v in torque_difference),
                    original_ripple_difference_pctpt=right['ripple_original_pct']-left['ripple_original_pct'],
                    fixed_component_loss_difference_W=math.fsum(right[key]-left[key] for key in fixed_loss)
                        if all(key in left for key in fixed_loss) else None,
                    comparison_type='two_independently_solved_field_cases',same_field_history_verified=False)
    return dict(version=VERSION,grade=base['catalog_loss']['grade'],measurement_protocol=PROTOCOL,
                model_version=base['result']['model_version'],requested_protocol=base['requested_protocol'],metrics=metrics,
                comparison_window_ms=[times[0],times[-1]],series=series,
                baseline=dict(id=base['id'],analysis_plan_id=base['analysis_plan_id'],loss_source=base['catalog_loss'],
                              torque_numerical_acceptance=base['result']['metrics']['torque_numerical_acceptance']),
                candidate=dict(id=candidate['id'],analysis_plan_id=candidate['analysis_plan_id'],loss_source=candidate['catalog_loss'],
                               torque_numerical_acceptance=candidate['result']['metrics']['torque_numerical_acceptance']),
                field_inputs_identical=True,response_comparison=controls,new_native_solves=0,
                scope='First-cycle comparison of independent field recalculations with different loss laws; their differences can include field-response changes')


def comparison_chart(report, key):
    rows = report['series']
    times = [row['time_ms'] for row in rows]
    values = [row[key] for row in rows]
    start,stop = min(times),max(times)
    low,high = min(0,min(values)),max(values)
    high = max(high,low+.01)
    x = lambda value: 70+810*(value-start)/(stop-start)
    y = lambda value: 220-185*(value-low)/(high-low)
    traces = [dict(role=role,points=' '.join(f'{x(row["time_ms"]):.5f},{y(row[key]):.5f}' for row in rows if row['role']==role))
              for role in ('baseline','candidate')]
    return dict(traces=traces,x_ticks=[dict(x=x(start+(stop-start)*i/4),value=start+(stop-start)*i/4) for i in range(5)],
                y_ticks=[dict(y=y(low+(high-low)*i/4),value=low+(high-low)*i/4) for i in range(5)])


class MotorLossScenarios:
    def __init__(self, execution, packages):
        self.execution, self.packages = execution, packages

    def available(self):
        return [row for row in self.execution.records() if completed_loss_case(row)]

    def save(self, baseline, candidate):
        original = self.execution.get(baseline)
        proposed = self.execution.get(candidate)
        report = compare_loss_cases(original,proposed)
        files = {}
        fixed = {}
        for role,row in (('baseline',original),('candidate',proposed)):
            files[f'source/{role}_execution.json'] = json_bytes(row)
            expected = dict(row['result']['loss_estimate_metrics']['csv_hashes'])
            expected['case/reports/Torque Plots.csv'] = row['result']['metrics']['torque_csv_sha256']
            for name,digest in expected.items():
                path = (self.execution.path(row['id'])/name).resolve()
                if not path.is_relative_to(self.execution.path(row['id']).resolve()):
                    raise ValueError('损耗CSV位于执行目录之外')
                raw = path.read_bytes()
                if sha256(raw) != digest:
                    raise ValueError('损耗方案的官方CSV在读取期间改变')
                files[f'original/{role}/{name}'] = raw
            if row['result'].get('solved_project_sha256'):
                raw = (self.execution.path(row['id'])/'case/motor.aedt').read_bytes()
                if sha256(raw) != row['result']['solved_project_sha256']:
                    raise ValueError('实际保存工程在对照期间改变')
                text = raw.decode('utf-8-sig').replace('\r\n','\n')
                parts = {value(part,'Name'):value(part,'MaterialValue') for part in blocks(text,'GeometryPart')}
                fixed[role] = {}
                for name in ('Stator','Rotor_1'):
                    material = parts[name].strip('"')
                    body = '\n'.join(line for line in one(text,material).splitlines() if not line.strip().startswith('ModTime='))
                    fixed[role][name] = dict(material_name=material,body_sha256=sha256(body.encode('utf8')))
        if fixed:
            report['fixed_material_definitions'] = fixed
            report['fixed_material_definitions_identical'] = fixed.get('baseline') == fixed.get('candidate')
        files[REPORT] = json_bytes(report)
        files['comparison_metrics.csv'] = csv_bytes(report['metrics'])
        files['comparison_series.csv'] = csv_bytes(report['series'])
        return self.packages.register_bytes(workpack_bytes(files),report['grade']+' 电机损耗方案对照',
                                            '同一冻结磁场输入、官方101点转矩和损耗比较。',source_filename=FILENAME)

    def read(self, artifact):
        record, blob = self.packages.read(artifact)
        if record.get('source_filename') != FILENAME:
            raise ValueError('电机损耗方案对照包类型不符')
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            report = json.loads(archive.read(REPORT))
        if report.get('version') != VERSION:
            raise ValueError('电机损耗方案对照版本不符')
        return record, report


def create_motor_loss_scenario_routes(service):
    bp = Blueprint('motor_loss_scenarios',__name__)

    @bp.get('/motor-loss-scenarios')
    def page():
        return render_template('motor_loss_scenarios.html',cases=service.available(),form=request.args.to_dict())

    @bp.post('/motor-loss-scenarios')
    def save():
        request.max_content_length = 64*1024
        form = {}
        try:
            form = request.form.to_dict()
            record = service.save(form.get('baseline'),form.get('candidate'))
        except RequestEntityTooLarge:
            return render_template('motor_loss_scenarios.html',cases=service.available(),form=form,error='方案选择请求过大'),413
        except (ValueError,OSError,KeyError,TypeError) as error:
            return render_template('motor_loss_scenarios.html',cases=service.available(),form=form,error=str(error)),400
        return redirect(url_for('.result',artifact=record['id']),code=303)

    @bp.get('/motor-loss-scenarios/<artifact>')
    def result(artifact):
        try:
            record, report = service.read(artifact)
        except (ValueError,OSError,KeyError,TypeError):
            abort(404)
        charts = {key:comparison_chart(report,key) for key in ('torque_Nm','core_loss_W')}
        return render_template('motor_loss_scenarios.html',record=record,report=report,charts=charts)

    return bp
