"""Compare a saved same-field scenario with a different case in its saved batch."""
import io
import math

from flask import Blueprint, abort, render_template, request, send_file

from modules.motor_loss_basis import LABELS
from modules.system_data import csv_bytes, json_bytes, workpack_bytes
from modules.torque_windows import TIME_TOL_MS


def pair_source(batch, comparison):
    matches = [row for row in batch['items'] if row.get('execution_id') == comparison['source_execution']]
    if len(matches) != 1:
        raise ValueError('所选批次中需要有唯一一份与同场对照绑定的原场解')
    return matches[0]


def compare_pair(comparison, window, snapshot, basis_execution, peer_execution):
    base, peer = snapshot['records']
    if (base['execution_id'] != comparison['source_execution']
            or basis_execution['id'] != base['execution_id']
            or basis_execution['result']['solved_project_sha256'] != comparison['source_solved_project_sha256']
            or peer['execution_id'] != peer_execution['id']
            or basis_execution['catalog_loss']['grade'] == peer_execution['catalog_loss']['grade']
            or basis_execution['catalog_loss']['reference_sha256'] != peer_execution['catalog_loss']['reference_sha256']
            or basis_execution['requested_protocol'] != peer_execution['requested_protocol']):
        raise ValueError('两案需要对应原场解、不同牌号及一致的保存协议和目录来源')

    losses = []
    for case in (base, peer):
        stats = case['window_statistics']
        loss = case.get('catalog_loss_window') or {}
        if loss.get('object_report_status') != 'closed':
            raise ValueError('两案都需要通过闭合核对的逐对象官方铁损')
        if stats['sample_indices'] != window['sample_indices'] or any(
                not math.isclose(a,b,rel_tol=0,abs_tol=TIME_TOL_MS)
                for a,b in zip(stats['sampled_window_ms'],window['sampled_window_ms'],strict=True)):
            raise ValueError('两案实际选择的时刻与同场区间不一致')
        losses.append(loss)
    if ({(item['object_name'],item['group']) for item in losses[0]['core_loss_by_object']}
            != {(item['object_name'],item['group']) for item in losses[1]['core_loss_by_object']}):
        raise ValueError('两案的统计对象范围不一致')
    if losses[0]['electrical_frequency_Hz'] != losses[1]['electrical_frequency_Hz']:
        raise ValueError('两案的电频率不一致')

    duration = window['sampled_window_ms'][1] - window['sampled_window_ms'][0]
    original = losses[0]['time_weighted_mean_W']['CoreLoss'] * duration
    if not math.isclose(original,window['native_energy_mJ'],rel_tol=1e-9,abs_tol=1e-8):
        raise ValueError('基准官方铁损与同场原生积分不一致')
    breakdown = losses[1]['core_loss_breakdown']
    insert = breakdown['insert_mean_W'] * duration
    stator = breakdown['stator_mean_W'] * duration
    rotor = breakdown['rotor_mean_W'] * duration
    total = losses[1]['time_weighted_mean_W']['CoreLoss'] * duration
    metrics = []
    for row in window['metrics']:
        name = row['model']
        label = comparison['models'][name].get('label',LABELS.get(name,name))
        metrics.append(dict(model=name,label=label,basis_total_mJ=row['total_energy_mJ'],
                            peer_total_mJ=total,peer_minus_basis_mJ=total-row['total_energy_mJ'],
                            peer_minus_basis_insert_mJ=insert-row['insert_energy_mJ'],
                            peer_minus_basis_fixed_mJ=stator+rotor-row['fixed_energy_mJ']))
    return dict(version='same_field_grade_pair_v1',batch=snapshot['batch'],batch_snapshot_sha256=snapshot['snapshot_sha256'],
                comparison=window['comparison'],requested_window_ms=window['requested_window_ms'],
                sampled_window_ms=window['sampled_window_ms'],original_samples=window['n_samples'],
                measurement_protocol=base['measurement_protocol'],model_version=base['model_version'],
                frequency_Hz=losses[1]['electrical_frequency_Hz'],speed_rpm=peer['window_statistics']['speed_rpm'],
                source_grade=comparison['grade'],source_id=base['execution_id'],source_project_sha256=comparison['source_solved_project_sha256'],
                source_original_mJ=original,source_torque_numerical_acceptance=base['original_metrics']['torque_numerical_acceptance'],
                peer_grade=peer_execution['catalog_loss']['grade'],peer_id=peer['execution_id'],
                peer_project_sha256=peer_execution['result']['solved_project_sha256'],
                peer_torque_numerical_acceptance=peer['original_metrics']['torque_numerical_acceptance'],
                peer_insert_mJ=insert,peer_stator_mJ=stator,peer_rotor_mJ=rotor,peer_total_mJ=total,
                catalog_reference_sha256=basis_execution['catalog_loss']['reference_sha256'],metrics=metrics,
                per_object_csv_hashes={case['execution_id']:loss['csv_hashes'] for case,loss in zip((base,peer),losses)},
                independent_saved_fields=True,field_solution_changed=False,new_native_solves=0,
                scope='Only the basis case changes coefficients on its own saved field. The peer retains its own field and saved catalog coefficients.')


def create_grade_pair_routes(loss_basis, torque_windows):
    bp = Blueprint('same_field_grade_pair',__name__)

    @bp.get('/same-field-loss/<artifact>/grade-pair')
    def page(artifact):
        try:
            _,comparison = loss_basis.read_comparison(artifact)
        except (ValueError,OSError,KeyError,TypeError):
            abort(404)
        batch_id = request.args.get('batch','')
        item = request.args.get('item','')
        start = request.args.get('start_ms',comparison['time_window_ms'][0])
        stop = request.args.get('stop_ms',comparison['time_window_ms'][1])
        batches = [row for row in torque_windows.batches.history() if row['status'] in ('completed','completed_with_failures')]
        choices, result, error = [], None, None
        try:
            if batch_id:
                batch = torque_windows.batches.get(batch_id)
                base = pair_source(batch,comparison)
                choices = [row for row in batch['items'] if row['id'] != base['id'] and row.get('catalog_loss_summary')]
            if item or request.args.get('download'):
                if item not in {row['id'] for row in choices}:
                    raise ValueError('请选择本批次另一份带目录铁损的结果')
                window, blob = loss_basis.window(artifact,start,stop)
                snap, raw = torque_windows.snapshot(batch_id,dict(items=[base['id'],item],window_ms=window['requested_window_ms']))
                execution = torque_windows.batches.chain.execution
                source, peer = (execution.get(row['execution_id']) for row in snap['records'])
                result = compare_pair(comparison,window,snap,source,peer)
                if request.args.get('download') == 'zip':
                    files = {'grade_pair.json':json_bytes(result),'grade_pair.csv':csv_bytes(result['metrics']),
                             'source/same_field_loss_comparison.zip':blob,**raw}
                    return send_file(io.BytesIO(workpack_bytes(files)),mimetype='application/zip',as_attachment=True,
                                     download_name='same_field_grade_pair.zip',max_age=0)
        except (ValueError,OSError,KeyError,TypeError) as exc:
            error = str(exc)
            if request.args.get('download'):
                abort(400,description=error)
        return render_template('same_field_grade_pair.html',artifact=artifact,comparison=comparison,batches=batches,
                               choices=choices,batch_id=batch_id,item=item,start=start,stop=stop,result=result,error=error), (400 if error else 200)
    return bp
