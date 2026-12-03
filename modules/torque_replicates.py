"""Pair official transient torque samples from two executions of the same frozen plan."""
import csv
import io
import json
import math
import re
import zipfile

from modules.material_library import sha


TORQUE_CSV = 'case/reports/Torque Plots.csv'
PHYSICAL_INPUTS = ('inputs/motor.aedt', 'inputs/material.amat', 'inputs/material.metadata.json')
MATCHING_SETTINGS = ('analysis_plan_id', 'design', 'setup', 'measurement_protocol',
                     'requested_protocol', 'aedt_version', 'aedt_transport', 'cores')


def compare_replicates(executions, baseline_id, repeat_id):
    """Validate immutable inputs and return the original CSV bytes with the comparison."""
    ids = (baseline_id, repeat_id)
    if baseline_id == repeat_id or any(not re.fullmatch(r'bhexec_[0-9a-f]{12}', item) for item in ids):
        raise ValueError('请选择两项不同的执行记录')
    records = [executions.get(item) for item in ids]
    baseline, repeat = records
    if any(not record['result_available'] for record in records):
        raise ValueError('两项执行均须保存可用的官方转矩')
    if any(baseline.get(key) != repeat.get(key) for key in MATCHING_SETTINGS):
        raise ValueError('复算对照要求同一分析计划与执行设置')
    if baseline.get('catalog_loss') != repeat.get('catalog_loss'):
        raise ValueError('两项执行的损耗设置不同')
    inputs = {name: baseline['input_hashes'][name] for name in PHYSICAL_INPUTS}
    if any(repeat['input_hashes'][name] != digest for name, digest in inputs.items()):
        raise ValueError('两项执行的原工程或材料输入不同')

    metrics = [record['result']['metrics'] for record in records]
    left, right = metrics
    times = left['time_ms']
    if len(times) < 2 or times != right['time_ms']:
        raise ValueError('官方转矩需要相同的时间点才能逐点对照')
    first, second = (metric['torque_Nm'] for metric in metrics)
    delta = [b - a for a, b in zip(first, second)]
    peak_index = max(range(len(delta)), key=lambda i: abs(delta[i]))
    duration = times[-1] - times[0]

    def time_mean(samples):
        return math.fsum((a + b) * (end - start) / 2
                         for start, end, a, b in zip(times, times[1:], samples, samples[1:])) / duration

    sources = {}
    summaries = []
    for record, metric in zip(records, metrics):
        artifact = record['id']
        raw = (executions.path(artifact) / TORQUE_CSV).read_bytes()
        if sha(raw) != metric['torque_csv_sha256']:
            raise ValueError('官方转矩原表在读取时改变')
        sources[artifact + '/' + TORQUE_CSV] = raw
        summaries.append(dict(id=artifact, status=record['status'], raw_sha256=metric['torque_csv_sha256'],
                              original_screen_passed=metric['torque_numerical_acceptance'],
                              producer_hashes=record['producer_hashes']))
    return dict(
        version='saved_torque_replicates_v1',
        analysis_plan_id=baseline['analysis_plan_id'],
        measurement_protocol=baseline['measurement_protocol'],
        execution_settings={key: baseline.get(key) for key in MATCHING_SETTINGS},
        input_hashes=inputs, baseline=summaries[0], repeat=summaries[1],
        producer_hashes_equal=baseline['producer_hashes'] == repeat['producer_hashes'],
        time_ms=times, baseline_torque_Nm=first, repeat_torque_Nm=second, difference_Nm=delta,
        samples=len(times), duration_ms=duration, max_abs_difference_Nm=abs(delta[peak_index]),
        time_of_max_abs_difference_ms=times[peak_index],
        time_weighted_mean_difference_Nm=time_mean(delta),
        time_weighted_rms_difference_Nm=math.sqrt(time_mean([value**2 for value in delta])),
        scope='Repeat minus baseline; all paired official samples, trapezoidal time weights, no interpolation.',
        new_native_solves=0,
    ), sources


def replicate_bundle(report, sources):
    table = io.StringIO(newline='')
    writer = csv.writer(table)
    writer.writerow(['time_ms', 'baseline_torque_Nm', 'repeat_torque_Nm', 'repeat_minus_baseline_Nm'])
    writer.writerows(zip(report['time_ms'], report['baseline_torque_Nm'],
                         report['repeat_torque_Nm'], report['difference_Nm']))
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('comparison.json', json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)+'\n')
        archive.writestr('paired_torque.csv', table.getvalue())
        for name, raw in sources.items():
            archive.writestr(name, raw)
    output.seek(0)
    return output
