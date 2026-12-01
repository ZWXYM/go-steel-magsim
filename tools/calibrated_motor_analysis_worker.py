"""Dedicated motor analysis and official reports for frozen material models."""
import argparse
import csv
import math
import os
import re
import shutil
import sys
import subprocess
import time
import traceback
from datetime import datetime,timezone
from pathlib import Path

PROJECT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(PROJECT))
from modules.calibrated_motor_analysis import (
    band_mapping_snapshot, collect_torque, execution_model_version, verify_solver_settings,
)
from modules.calibrated_motor_execution import read,verify_inputs,verify_model,execution_budget,execution_material_name,BUDGET,BUDGET_STOP_POLICY
from modules.catalog_motor_loss import (
    REPORT, OBJECT_REPORT, QUANTITIES, catalog_native_arguments, collect_catalog_losses,
    object_expressions, verify_catalog_material,
)
from modules.material_library import sha
from modules.motor_queue import QueueLease,process_identity,identity_status,require_native_pid,configure_native_transport,bind_new_native_session,connect_owned_stop_client
from modules.motor_workbench import write_json,license_config
from modules.maxwell_native_readiness import require_configured_license_connection
from modules.maxwell_material_transport import equivalent_material_name,equivalent_native_arguments,verify_saved_equivalent_material
from tools.motor_scan_worker import export_report

def launch_budget_watch(folder,deadline):
    """Independent CPU watcher remains alive if the web server exits."""
    state=read(folder/'state.json');budget=read(folder/'manifest.json')['budget']
    record=dict(execution_id=state['id'],queue_token=state['queue_token'],policy=BUDGET_STOP_POLICY,
        deadline_monotonic=deadline,start_monotonic=deadline-budget['wall_seconds'],worker_identity=process_identity())
    if (folder/'budget_watch.json').exists():raise ValueError('预算观察记录已经存在，不重复启动')
    write_json(folder/'budget_watch.json',record)
    python=Path(sys.prefix)/'Scripts/python.exe'
    if not python.is_file():python=Path(sys.executable)
    with (folder/'budget_watch.log').open('x',encoding='utf8') as output:
        process=subprocess.Popen([str(python),'-X','utf8',str(Path(__file__).resolve()),'--folder',str(folder),'--watch-budget'],
            cwd=folder,stdout=output,stderr=subprocess.STDOUT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    write_json(folder/'budget_watch_dispatch.json',dict(identity=process_identity(process.pid)))
    ready_deadline=time.monotonic()+10
    while time.monotonic()<ready_deadline:
        if (folder/'budget_watch_ready.json').exists():
            ready=read(folder/'budget_watch_ready.json')
            if (ready.get('execution_id')==state['id'] and ready.get('queue_token')==state['queue_token'] and
                ready.get('target_identity')==read(folder/'desktop_session.json')['identity'] and ready.get('target_verified') is True and
                identity_status(ready.get('identity',{}))=='alive'):
                return
            raise ValueError('预算守护身份未确认，未开始求解')
        if process.poll() is not None:raise ValueError('预算守护未就绪已退出，未开始求解')
        time.sleep(.1)
    raise ValueError('预算守护10秒内未就绪，未开始求解')



def stop_owned_at_budget(folder,desktop_factory=None,*,prepare_only=False):
    """Stop one verified, dedicated Desktop; never close or kill a process."""
    folder=Path(folder).resolve();m=read(folder/'manifest.json');watch=read(folder/'budget_watch.json');state=read(folder/'state.json')
    if (folder.parent.name!='calibrated_motor_execution' or m['id']!=folder.name or
        m.get('budget_stop_policy')!=BUDGET_STOP_POLICY or watch['policy']!=BUDGET_STOP_POLICY or
        watch['execution_id']!=m['id'] or watch['queue_token']!=state.get('queue_token') or
        m.get('budget')!=execution_budget(m['measurement_protocol']) or
        not math.isclose(watch['deadline_monotonic']-watch['start_monotonic'],m['budget']['wall_seconds'],abs_tol=1e-5)):
        raise ValueError('预算观察身份/范围不符')
    if not prepare_only and time.monotonic()<watch['deadline_monotonic']:raise ValueError('预算尚未到达，不停止求解')
    if state.get('phase')!='solving' or (folder/'result.json').exists():return dict(status='already_finished',stop_attempted=False)
    session=read(folder/'desktop_session.json');identity=session['identity']
    if session.get('closed') is True or identity_status(identity)=='dead':return dict(status='already_closed',stop_attempted=False)
    if session.get('dedicated_session') is not True or identity_status(identity)!='alive':raise ValueError('专用会话身份无法确认，未停止')
    if (folder/'budget_stop.json').exists():
        previous=read(folder/'budget_stop.json')
        if previous.get('execution_id')!=m['id'] or previous.get('identity')!=identity:raise ValueError('已有停止记录与会话不符')
        return previous
    queue=read(folder.parent.parent/'motor/queue.lock')
    if queue.get('torque_execution_id')!=m['id'] or queue.get('token')!=state['queue_token']:raise ValueError('本次队列归属不符，未停止')
    record=dict(execution_id=m['id'],identity=identity,native_project=str(folder/'case/motor.aedt'),
        reason='budget',policy=BUDGET_STOP_POLICY,stop_attempted=False,close_or_kill_requested=False,
        utc=datetime.now(timezone.utc).isoformat())
    if desktop_factory is None:
        desktop=connect_owned_stop_client(identity,m['aedt_version'])
    else:
        desktop=desktop_factory(version=m['aedt_version'],non_graphical=True,new_desktop=False,
            aedt_process_id=identity['pid'],close_on_exit=False)
    if desktop.aedt_process_id!=identity['pid'] or identity_status(identity)!='alive':raise ValueError('连接的会话不是原专用会话，未停止')
    require_native_pid(desktop.odesktop,identity['pid'])
    projects=list(desktop.odesktop.GetProjectList())
    if projects!=['motor']:raise ValueError('专用会话包含非本案工程，未停止')
    path=Path(desktop.odesktop.GetActiveProject().GetPath()).resolve()
    if path.suffix.casefold()=='.aedt':path=path.parent
    if path!=(folder/'case').resolve():raise ValueError('活动工程路径不是本次副本，未停止')
    if read(folder/'state.json').get('phase')!='solving' or (folder/'result.json').exists():return dict(status='already_finished',stop_attempted=False)
    if identity_status(identity)!='alive':raise ValueError('停止前专用会话身份变化，未停止')
    if prepare_only:return desktop
    record.update(status='requesting_clean_stop',stop_attempted=True)
    write_json(folder/'budget_stop.json',record)
    answer=desktop.stop_simulations(clean_stop=True)
    confirmed=str(answer).strip().lower()=='stopped'
    record.update(status='clean_stop_requested' if confirmed else 'stop_request_unconfirmed',native_return=str(answer))
    write_json(folder/'budget_stop.json',record)
    if not confirmed:raise RuntimeError('原生停止请求未确认；保留现场，不自动重试')
    # Only the original native worker owns save/release; this client disconnects.
    return record


def watch_budget(folder):
    folder=Path(folder).resolve();lease=QueueLease(folder/'budget_watch.lease')
    if not lease.acquire():return 0
    try:
        m=verify_inputs(folder,PROJECT,dispatch=True);watch=read(folder/'budget_watch.json')
        if read(folder/'state.json').get('phase')!='solving' or (folder/'result.json').exists():return 0
        if (folder/'budget_stop.json').exists():return 0
        target=stop_owned_at_budget(folder,prepare_only=True)
        if isinstance(target,dict):return 0
        target_identity=read(folder/'desktop_session.json')['identity']
        attachment=getattr(target,'attachment',{})
        if not isinstance(attachment,dict):attachment={}
        write_json(folder/'budget_watch_ready.json',dict(execution_id=folder.name,queue_token=watch['queue_token'],identity=process_identity(),
            target_identity=target_identity,target_verified=True,attachment=attachment))
        while time.monotonic()<watch['deadline_monotonic']:
            state=read(folder/'state.json')
            if state.get('phase')!='solving' or (folder/'result.json').exists():return 0
            time.sleep(min(2,max(0,watch['deadline_monotonic']-time.monotonic())))
        if (folder/'budget_stop.json').exists():return 0
        write_json(folder/'attention.json',dict(error=f'达到{m["budget"]["wall_seconds"]}秒预算，正在核对专用会话并请求停止；现场保留，不重试'))
        record=stop_owned_at_budget(folder,desktop_factory=lambda **_:target);write_json(folder/'budget_watch_result.json',record)
        return 0
    except Exception as exc:
        write_json(folder/'budget_watch_failure.json',dict(error=str(exc),traceback=traceback.format_exc(),stop_not_confirmed=True))
        return 1
    finally:lease.release()


def check_budget(folder,deadline):
    if (folder/'attention.json').exists() or time.monotonic()>deadline:raise TimeoutError('预算已超时，停止下发后续步骤，现场保留')

def collect_solve_messages(desktop, identity, project, design):
    """Read messages for the failed design while its owned session is available."""
    if desktop is None or identity is None or identity_status(identity) != 'alive':
        return dict(status='session_unavailable')
    try:
        native=desktop.odesktop
        require_native_pid(native,identity['pid'])
        messages=native.GetMessages(project,design,0)
        if isinstance(messages,str):
            messages=[messages]
        return dict(status='captured',project=project,design=design,
                    messages=[str(message) for message in (messages or ())])
    except Exception as error:
        return dict(status='query_failed',error=str(error))

def seconds(value):
    match=re.fullmatch(r'([0-9.eE+-]+)\s*(s|ms|us|ns)',str(value))
    if not match:raise ValueError('保存时间参数不是可核对的显式SI时间：'+str(value))
    return float(match[1])*{'s':1,'ms':1e-3,'us':1e-6,'ns':1e-9}[match[2]]


def configure_band_mapping(app, project, protocol):
    """Align the existing 2D band at fixed speed, time step and initial position."""
    angle = protocol['band_mapping_angle_deg']
    initial = float(app.get_evaluated_value('InitialPositionMD', units='deg'))
    step = protocol['speed_rpm'] * 6 * protocol['requested_time_step_s']
    offsets = [360 / angle, initial / angle, step / angle]
    if any(not math.isfinite(v) or not math.isclose(v, round(v), abs_tol=1e-8, rel_tol=0) for v in offsets):
        raise ValueError('运动带映射角与整周、初始角或每步转角未对齐')
    preserve = protocol.get('preserve_native_band', False)
    before = band_mapping_snapshot(project.read_text(encoding='utf-8-sig'), angle if preserve else None)
    if not preserve:
        operation = before['operation']
        app.odesign.GetModule('MeshSetup').EditCylindricalGapOp(
            operation, ['NAME:' + operation, 'UseBandMappingAngle:=', True,
                        'BandMappingAngle:=', f'{angle:.12g}deg'])
    return dict(initial_position_deg=initial, mechanical_step_deg=step, before=before,
                mesh_operation_edited=not preserve)


def configure(app,project,m,folder):
    before=verify_model(project,m);p=m['requested_protocol']
    direction=p.get('equivalent_direction');representation=p.get('curve_representation','Normal')
    if direction:
        name=execution_material_name(m)
        if name.casefold() in {n.casefold() for n in app.materials.odefinition_manager.GetProjectMaterialNames()}:
            raise ValueError('新执行副本已有同名方向等效材料；不覆盖')
        catalog = m.get('catalog_loss')
        args = (catalog_native_arguments(m['material_contract'], catalog) if catalog else
                equivalent_native_arguments(m['material_contract'],direction,representation))
        app.materials.odefinition_manager.AddMaterial(args)
        for row in before['inserts']:app.modeler[row['name']].material_name=name
        app.save_project(str(project))
        text = project.read_text(encoding='utf-8-sig')
        transported = (verify_catalog_material(text, m['material_contract'], catalog) if catalog else
                       verify_saved_equivalent_material(text,m['material_contract'],direction,representation))
        write_json(folder/'equivalent_material.json',transported)
    app['NumTorqueCycles']=str(p['cycles']);app['NumTorquePointsPerCycle']=str(p['points_per_cycle'])
    if (abs(float(app.get_evaluated_value('NumTorqueCycles'))-p['cycles'])>1e-8 or
        abs(float(app.get_evaluated_value('NumTorquePointsPerCycle'))-p['points_per_cycle'])>1e-8):raise ValueError('周期/采样变量未实际应用')
    setup=app.get_setup(m['setup'])
    setup.props.update(StopTime=format(p['stop_s'],'.12g')+'s',TimeStep=format(p['requested_time_step_s'],'.12g')+'s',
        UseAdaptiveTimeStep=False,AutoDetectSteadyState=False,FastReachSteadyState=False,
        SaveFieldsType='Every N Steps',**{'N Steps':'1','Steps From':'0s','Steps To':format(p['stop_s'],'.12g')+'s'})
    if p.get('solver_settings'):setup.props.update(p['solver_settings'])
    if setup.update() is not True:raise ValueError('原生时间设置更新失败')
    band_change = None
    if 'band_mapping_angle_deg' in p:
        band_change = configure_band_mapping(app, project, p)
    app.save_project(str(project));after=verify_model(project,m,execution_material=True)
    if (after['operating_point']['cycles']!=str(p['cycles']) or after['operating_point']['points_per_cycle']!=str(p['points_per_cycle']) or
        not math.isclose(seconds(after['setup']['StopTime']),p['stop_s'],rel_tol=1e-10,abs_tol=1e-12) or
        not math.isclose(seconds(after['setup']['TimeStep']),p['requested_time_step_s'],rel_tol=1e-10,abs_tol=1e-12) or
        after['setup']['UseAdaptiveTimeStep']!='false' or after['setup']['AutoDetectSteadyState']!='false' or
        after['setup']['FastReachSteadyState']!='false' or
        set(before['core_loss']['enabled_object_names'])!=set(after['core_loss']['enabled_object_names'])):
        raise ValueError('实际保存周期/时间设置或原损耗对象与请求不符')
    saved_solver=verify_solver_settings(project.read_text(encoding='utf-8-sig'),p.get('solver_settings'))
    valid=app.validate_simple(str(folder/'validation.log'))
    if valid!=1:raise ValueError('实际分析工程预检未通过：'+str(valid))
    record=dict(native_configuration_verified=True,requested_protocol=p,setup=after['setup'],operating_point=after['operating_point'],
        validation=valid,configured_project_sha256=sha(project.read_bytes()),core_loss_object_names=after['core_loss']['enabled_object_names'],
        original_loss_selection_preserved=True,solver_settings_requested=p.get('solver_settings',{}),solver_settings_saved=saved_solver,efficiency_enabled=False,optimization_ranking_enabled=False)
    if 'catalog_loss' in m:
        record['catalog_loss_native_scope'] = after['catalog_loss_native_scope']
    if band_change is not None:
        if band_change['before']['band_object_id'] != after['band_mapping']['band_object_id']:
            raise ValueError('运动带网格操作的对象绑定改变')
        record['band_mapping_change'] = dict(band_change, after=after['band_mapping'])
    write_json(folder/'configuration.json',record);return record

def export_catalog_loss_reports(app, folder, configuration, torque):
    scope = configuration['catalog_loss_native_scope']
    export_report(app, 'WB_Catalog_Losses', list(QUANTITIES), folder / REPORT)
    expected = object_expressions(scope['core_loss_objects'])
    status = dict(status='exported', requested_objects=len(expected))
    try:
        setup = 'Setup1 : Transient'
        categories = app.post.available_quantities_categories('Transient', solution=setup)
        available = set()
        for category in categories:
            if 'loss' in category.casefold():
                available.update(app.post.available_report_quantities('Transient', solution=setup, quantities_category=category))
        missing = [name for name in expected if name not in available]
        if missing:
            status.update(status='native_quantities_unavailable', missing_expressions=missing)
        else:
            export_report(app, 'WB_Catalog_CoreLoss_by_Object', expected, folder / OBJECT_REPORT)
    except Exception as exc:
        status.update(status='object_export_failed', error=str(exc))
    write_json(folder/'loss_report_scope.json', status)
    return collect_catalog_losses(folder, torque['time_ms'], scope, status)

def execute(app,project,m,folder,deadline,phase):
    check_budget(folder,deadline);phase('configuring');configuration=configure(app,project,m,folder)
    check_budget(folder,deadline)
    if m.get('preflight_only'):
        return None
    phase('solving')
    if m.get('budget_stop_policy')==BUDGET_STOP_POLICY:launch_budget_watch(folder,deadline)
    check_budget(folder,deadline)
    write_json(folder/'solve_attempt.json',dict(setup=m['setup'],utc=datetime.now(timezone.utc).isoformat(),cores=m['cores'],gpus=0))
    if app.analyze_setup(m['setup'],cores=m['cores'],gpus=0,use_auto_settings=False,revert_to_initial_mesh=False) is not True:
        raise RuntimeError('Maxwell转矩分析失败；不自动重试')
    if (folder/'budget_stop.json').exists():
        raise TimeoutError(f'达到{m["budget"]["wall_seconds"]}秒预算并已请求停止，保留现场，不将停止后的数据当完整结果')
    band_control = 'band_mapping_change' in configuration
    if 'catalog_loss' in m or band_control:
        write_json(folder/'solve_completed.json', dict(execution_id=m['id'], native_analyze_succeeded=True))
    # Collect a late solve as late, never silently turn an over-budget run into normal completion.
    phase('collecting');report=folder/'case/reports/Torque Plots.csv'
    export_report(app,'WB_BH_Torque',['-Moving1.Torque'],report)
    metrics=collect_torque(report,m['measurement_protocol'])
    losses = export_catalog_loss_reports(app, folder, configuration, metrics) if 'catalog_loss' in m else None
    app.save_project(str(project));solved = verify_model(project,m,execution_material=True)
    result=dict(execution_id=m['id'],analysis_plan_id=m['analysis_plan_id'],native_import_id=m['native_import_id'],
        material_name=m['material_name'],model_version=execution_model_version(m['measurement_protocol']),measurement_protocol=m['measurement_protocol'],
        parent_bank_sha256=m['parent_bank_sha256'],effective_bank_sha256=m['effective_bank_sha256'],
        training_grades=m['training_grades'],excluded_grades=m['excluded_grades'],H_axis='physical_A_per_m',H_scale=1,
        native_analyze_succeeded=True,native_configuration_verified=configuration['native_configuration_verified'],
        new_Maxwell_solves=1,metrics=metrics,initial_project_sha256=m['input_hashes']['inputs/motor.aedt'],
        solved_project_sha256=sha(project.read_bytes()),budget_exceeded=bool((folder/'attention.json').exists() or time.monotonic()>deadline),
        efficiency_enabled=False,optimization_ranking_enabled=False,source_scope='actual_calibrated_material_motor_torque_only')
    if m['requested_protocol'].get('solver_settings'):
        result['solver_settings']=m['requested_protocol']['solver_settings']
    if m['requested_protocol'].get('equivalent_direction'):
        result.update(constitutive_model='scalar_direction_equivalent_v1',equivalent_direction=m['requested_protocol']['equivalent_direction'],
            actual_material_name=execution_material_name(m),
            model_scope='Direction-equivalent scalar B-H engineering comparison; not local RD/TD anisotropy',
            equivalent_material_verification=read(folder/'equivalent_material.json'))
        if m['requested_protocol'].get('curve_representation')=='Intrinsic':result['curve_representation']='Intrinsic'
    if losses is not None:
        result.update(catalog_loss=m['catalog_loss'], catalog_loss_native_scope=configuration['catalog_loss_native_scope'],
                      loss_estimate_metrics=losses, source_scope='catalog_loss_engineering_motor_estimate',
                      model_scope='Scalar RD-equivalent B-H with catalog loss estimates at the saved operating point.')
        if m['catalog_loss'].get('reference_version') == 'reviewed_motor_loss_snapshot_v1':
            result.update(source_scope='reviewed_loss_engineering_motor_estimate',
                          model_scope='Scalar RD-equivalent B-H with frozen published multi-frequency loss coefficients at the saved operating point.')
    if band_control:
        result['band_mapping'] = solved['band_mapping']
        if solved['band_mapping'] != configuration['band_mapping_change']['after']:
            raise ValueError('求解后的运动带设置与预检不符')
        identity = read(folder/'desktop_session.json')['identity']
        write_json(folder/'native_messages.json', collect_solve_messages(app, identity, project.stem, m['design']))
    write_json(folder/'result.json',result)
    names=['execution_id','material_name','measurement_protocol','T_avg_Nm','T_min_Nm','T_max_Nm','K_T_ripple_pct','torque_csv_sha256']
    summary = {key:(result[key] if key in result else metrics[key]) for key in names}
    if losses is not None:
        summary.update({name+'_time_weighted_mean_W': number for name, number in losses['time_weighted_mean_W'].items()})
    with (folder/'summary.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(summary));writer.writeheader()
        writer.writerow(summary)
    return result

def create_session(project,m,folder):
    import psutil
    os.environ.setdefault('ANSYS_WAIT_FOR_LICENSE','0')
    configured,_=license_config()
    if configured:os.environ.setdefault('ANSYSLMD_LICENSE_FILE',configured)
    from ansys.aedt.core import Desktop
    configure_native_transport(m.get('aedt_transport','auto'))
    existing={p.pid for p in psutil.process_iter()}
    desktop=Desktop(version=m['aedt_version'],non_graphical=True,new_desktop=True,close_on_exit=False)
    try:identity=bind_new_native_session(desktop,existing)
    except Exception as error:
        write_json(folder/'desktop_unowned.json',dict(pid=desktop.aedt_process_id,reason=str(error),untouched=True));raise
    write_json(folder/'desktop_session.json',dict(identity=identity,dedicated_session=True,closed=False,
        requested_transport=m.get('aedt_transport','auto'),actual_transport='grpc' if desktop.is_grpc_api else 'com',native_PID_verified=True))
    # Record ownership before app construction, which can fail independently.
    return desktop,identity

def open_app(project,m,identity):
    from ansys.aedt.core import Maxwell2d
    app=Maxwell2d(project=str(project),design=m['design'],version=m['aedt_version'],non_graphical=True,
        new_desktop=False,aedt_process_id=identity['pid'],close_on_exit=False,remove_lock=False)
    require_native_pid(app.odesktop,identity['pid'])
    return app

def claim_queue(folder,motor_storage,state):
    # Windows venv python.exe is a launcher that waits for its real child.
    # Accept only this saved live owner or its direct child, then bind the
    # queue to the actual worker. A token or an unrelated live PID is not enough.
    owner_path=motor_storage/'queue.lock';owner=read(owner_path)
    if (owner.get('token')!=state['queue_token'] or owner.get('torque_execution_id')!=state['id'] or
        identity_status(owner)!='alive'):
        raise ValueError('未确认本任务的队列归属，不启动AEDT')
    if owner['pid']!=os.getpid():
        import psutil
        parent=psutil.Process().parent()
        if parent is None or parent.pid!=owner['pid'] or abs(parent.create_time()-owner['create_time'])>=.01:
            raise ValueError('队列启动器不是当前工作进程的已核对父进程，不启动AEDT')
    current=process_identity()
    write_json(folder/'worker_identity.json',dict(identity=current,
        launcher_identity={k:owner[k] for k in ('pid','create_time')},
        launcher_is_self_or_verified_direct_parent=True))
    write_json(owner_path,dict(owner,**current))


def run(folder,motor_storage,native_storage):
    folder=Path(folder).resolve();motor_storage=Path(motor_storage).resolve();native_storage=Path(native_storage).resolve()
    if (folder.parent.name!='calibrated_motor_execution' or motor_storage!=folder.parent.parent/'motor' or
        native_storage!=folder.parent.parent/'calibrated_motor_native'):raise ValueError('执行/扫描/导入目录不是同一存储的隔离子目录')
    state=read(folder/'state.json')
    if state['status']!='starting' or (folder/'case').exists():raise ValueError('仅允许尚未执行的starting任务，禁止重提原目录')
    locks=[];desktop=None;identity=None;result=None;owned_queue=False;started=time.monotonic();deadline=None
    def phase(name):
        state.update(status='running',phase=name);write_json(folder/'state.json',state)
    try:
        # Native start/scan controllers use these same OS locks. Wait only for the launch handoff.
        handoff_deadline=time.monotonic()+5
        while True:
            for path in (motor_storage/'queue.guard',native_storage/'dispatch.lease',native_storage/'execution.lease'):
                lease=QueueLease(path)
                if not lease.acquire():break
                locks.append(lease)
            if len(locks)==3:break
            for lease in reversed(locks):lease.release()
            locks=[]
            if time.monotonic()>handoff_deadline:raise ValueError('扫描/导入仍占用执行锁，不启动AEDT')
            time.sleep(.1)
        m=verify_inputs(folder,PROJECT,dispatch=True)
        deadline=started+m['budget']['wall_seconds']
        claim_queue(folder,motor_storage,state)
        owned_queue=True;require_configured_license_connection()
        check_budget(folder,deadline);phase('opening');case=folder/'case';case.mkdir();project=case/'motor.aedt'
        shutil.copy2(folder/'inputs/motor.aedt',project)
        if project.with_suffix('.aedtresults').exists() or Path(str(project)+'.lock').exists():raise ValueError('新副本已有结果或锁，禁止执行')
        desktop,identity=create_session(project,m,folder)
        app=open_app(project,m,identity)
        result=execute(app,project,m,folder,deadline,phase)
        if m.get('preflight_only'):
            state.update(status='validated_not_solved', phase='finished', new_Maxwell_solves=0)
        else:
            state.update(status='completed_after_budget' if result['budget_exceeded'] else 'completed',phase='finished',new_Maxwell_solves=1)
    except Exception as exc:
        completed = int(bool(result) or (folder/'solve_completed.json').exists())
        failure=dict(error=str(exc),traceback=traceback.format_exc(),phase=state.get('phase'),
                     solve_attempted=(folder/'solve_attempt.json').exists(),new_completed_Maxwell_solves=completed)
        if failure['phase']=='solving' and failure['solve_attempted']:
            if (time.monotonic()>=deadline or (folder/'budget_stop.json').exists() or (folder/'attention.json').exists()):
                failure['native_messages']=dict(status='skipped_at_budget')
            else:
                failure['native_messages']=collect_solve_messages(desktop,identity,project.stem,m['design'])
        state.update(status='failed',phase='failed',error=str(exc))
        state['new_Maxwell_solves'] = completed
        write_json(folder/'failure.json',failure)
    finally:
        cleanup_error=None
        if desktop is not None and identity is not None:
            status=identity_status(identity)
            if status=='alive':
                try:
                    require_native_pid(desktop.odesktop,identity['pid'])
                    if desktop.release_desktop(close_projects=True,close_on_exit=True) is False:raise ValueError('原生API未确认释放')
                    session_path=folder/'desktop_session.json'
                    opened=read(session_path)
                    if opened.get('identity')!=identity or opened.get('dedicated_session') is not True:
                        raise ValueError('专用会话原记录与已释放的进程不符')
                    write_json(session_path,dict(opened,closed=True,closed_utc=datetime.now(timezone.utc).isoformat()))
                except Exception as exc:cleanup_error=str(exc)
            elif status!='dead':cleanup_error='专用会话身份无法确认，未关闭'
        if (folder/'desktop_unowned.json').exists() or ((folder/'desktop_session.json').exists() and identity is None):
            cleanup_error='AEDT归属无法确认，未关闭'
        if cleanup_error:state.update(status='needs_attention',error=cleanup_error)
        state['finished_utc']=datetime.now(timezone.utc).isoformat();write_json(folder/'state.json',state)
        if owned_queue and not cleanup_error:
            owner=motor_storage/'queue.lock'
            if owner.exists() and read(owner).get('token')==state['queue_token']:
                owner.rename(folder/'queue_owner_released.json')
        for lease in reversed(locks):lease.release()
    return state

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--folder',type=Path,required=True);parser.add_argument('--motor-storage',type=Path)
    parser.add_argument('--native-storage',type=Path);parser.add_argument('--watch-budget',action='store_true');args=parser.parse_args()
    if args.watch_budget:raise SystemExit(watch_budget(args.folder))
    if args.motor_storage is None or args.native_storage is None:parser.error('normal worker requires both storage paths')
    outcome=run(args.folder,args.motor_storage,args.native_storage)
    raise SystemExit(0 if outcome['status'] in ('completed','validated_not_solved') else 1)
