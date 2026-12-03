"""Derived failure details; keep producer states and native messages unchanged."""
import copy
import hashlib
import json
import math
import re
import zipfile
from decimal import Decimal, DecimalException
from pathlib import Path

from modules.material_calibration import file_hash
from modules.motor_workbench import MotorWorkbench,write_json


def readable_motor_jobs(motor):
    """Isolate damaged saved states for views; keep the native queue reader strict."""
    if not isinstance(motor,MotorWorkbench):return motor.jobs()
    rows=[]
    for folder in motor.storage.glob('scan_*'):
        if not (folder/'state.json').is_file():continue
        try:
            value=motor.state(folder.name)
            if (not isinstance(value,dict) or value.get('id')!=folder.name
                    or not isinstance(value.get('status'),str) or not value['status']):
                raise ValueError('扫描身份或状态字段不完整')
            if 'cases' in value and (not isinstance(value['cases'],list) or any(not isinstance(c,dict) for c in value['cases'])):
                raise ValueError('扫描案例字段格式不正确')
            for key in ('completed','total'):
                if key in value and (type(value[key]) is not int or value[key]<0):raise ValueError('扫描计数字段格式不正确：'+key)
            if value.get('created_utc') is not None and not isinstance(value['created_utc'],str):raise ValueError('扫描创建时间格式不正确')
            summary=value.get('summary')
            if summary is not None and (not isinstance(summary,dict) or not isinstance(summary.get('results'),list) or any(not isinstance(row,dict) for row in summary['results'])):
                raise ValueError('扫描汇总字段格式不正确')
            json.dumps(value,allow_nan=False)
            rows.append(value)
        except (ValueError,KeyError,TypeError,AttributeError,OSError) as error:
            rows.append(dict(id=folder.name,status='invalid',cases=[],completed=None,total=None,error='保存扫描状态不可读：'+str(error)))
    return sorted(rows,key=lambda row:row.get('created_utc') or '',reverse=True)


def _native_reason(text):
    if re.search(r'find factorization fail|mfs solver failed',text,re.I):
        kind='solver_factorization_failure'
        reason='Maxwell矩阵分解失败；保留当前工程/网格和原生消息，需按错误位置检查该案'
    elif re.search(r'license.*(?:fail|not available|denied)|checkout.*fail',text,re.I):
        kind,reason='license_checkout_failure','原生许可获取失败；检查当前许可，不自动重提任务'
    elif re.search(r'(?:out of|insufficient) memory',text,re.I):
        kind,reason='solver_memory_failure','原生求解内存不足；检查资源与单案配置'
    elif re.search(r'mesh.*fail|TAU.*fail',text,re.I):
        kind,reason='mesh_generation_failure','原生网格生成失败；检查当前隔离副本的几何与网格'
    else:
        kind,reason='native_solver_failure','原生求解器报错；查看保存的原始错误消息'
    return kind, reason


def saved_execution_failure(executions, record):
    """Return the terminal diagnostic and its original bytes without changing a task."""
    if record.get('status') != 'failed':
        return None
    folder = executions.path(record['id']).resolve()
    source = (folder/'failure.json').resolve()
    if not source.is_relative_to(folder):
        return None
    try:
        raw = source.read_bytes()
        failure = json.loads(raw)
    except (OSError,ValueError):
        return None
    if not isinstance(failure,dict):
        return None
    capture = failure.get('native_messages')
    capture = capture if isinstance(capture,dict) else {}
    saved_messages = capture.get('messages')
    messages = [m for m in saved_messages if isinstance(m,str)] if isinstance(saved_messages,list) else []
    errors = [m for m in messages if '[error]' in m.casefold()] or messages
    text = '\n'.join(errors)
    kind, _ = _native_reason(text) if text else ('','')
    reported = set()
    for marker in re.findall(r'Time step at ([0-9.eE+-]+) sec completed',text):
        try:
            ms = float(Decimal(marker)*1000)
        except (DecimalException, OverflowError):
            continue
        if math.isfinite(ms) and ms >= 0:
            reported.add(ms)
    summary = dict(kind=kind,source_sha256=hashlib.sha256(raw).hexdigest(),
                   solve_attempted=failure.get('solve_attempted') is True,
                   native_messages=errors[:6],reported_step_ms=next(iter(reported)) if len(reported)==1 else None)
    return summary, raw


def diagnose_job(motor, job):
    value=copy.deepcopy(job)
    base=motor.path(value['id']).resolve()
    diagnostics=[]
    for case in value.get('cases',[]):
        if case.get('status')!='failed' or not re.fullmatch(r'case_\d{2,}',str(case.get('id',''))):
            continue
        source=(base/case['id']/'desktop_failure_messages.json').resolve()
        if not source.is_relative_to(base) or not source.is_file():
            continue
        try:
            data=json.loads(source.read_text(encoding='utf-8'))
            if not isinstance(data,dict) or not isinstance(data.get('messages'),list):
                continue
            messages=[str(m) for m in data.get('messages',[]) if '[error]' in str(m).casefold()]
            if not messages:
                continue
            text='\n'.join(messages)
            kind,reason=_native_reason(text)
            diagnostic=dict(case_id=case['id'],material=case.get('material'),kind=kind,reason=reason,
                            messages=messages,source_file=source.relative_to(base).as_posix(),source_sha256=file_hash(source),
                            source_state_changed=False,automatic_retry=False)
            case['native_failure']=diagnostic
            diagnostics.append(diagnostic)
        except (ValueError,OSError,TypeError):
            continue
    value['native_failure_diagnostics']=diagnostics
    return value


def append_export_diagnostics(motor, result):
    """Attach a derived review to this newly created export, never a raw result."""
    job=diagnose_job(motor,motor.state(result['job_id']))
    relative=Path(result['files']['reports_bundle.zip'])
    folder=(motor.path(result['job_id'])/relative.parent).resolve()
    if not folder.is_relative_to((motor.path(result['job_id'])/'exports').resolve()):
        raise ValueError('只能为新汇总目录附加原生错误说明')
    report=dict(source_job=result['job_id'],derived_review=True,
                source_state_sha256=file_hash(motor.path(result['job_id'])/'state.json'),
                failures=job['native_failure_diagnostics'],new_native_solves=0,raw_results_changed=False,
                review_version='native_failure_review_v1',producer_sha256=file_hash(Path(__file__)))
    if (folder/'native_failures.json').exists():
        raise ValueError('该新汇总已附加错误说明')
    write_json(folder/'native_failures.json',report)
    with zipfile.ZipFile(folder/'reports_bundle.zip','a',zipfile.ZIP_DEFLATED) as bundle:
        if 'native_failures.json' in bundle.namelist():
            raise ValueError('该新汇总已附加错误说明')
        bundle.write(folder/'native_failures.json','native_failures.json')
    result['files']['native_failures.json']=(relative.parent/'native_failures.json').as_posix()
    result['native_failure_diagnostics']=job['native_failure_diagnostics']
    return result
