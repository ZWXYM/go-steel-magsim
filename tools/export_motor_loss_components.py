"""Export existing Electrical Steel loss components from an isolated solved copy."""
import argparse
import json
import os
import shutil
import sys
import time
import uuid
from importlib import import_module
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(PROJECT))

from modules.material_motor_batches import workspace_chain
from modules.motor_queue import identity_status, require_native_pid
from modules.motor_workbench import write_json
from modules.material_library import sha
from modules.system_runtime import default_root
from tools.calibrated_motor_analysis_worker import create_session, open_app
from tools.motor_scan_worker import export_report


def export_components(chain, source, folder, transport):
    if source.get('result_available') is not True or not source.get('catalog_loss'):
        raise ValueError('请选择已经完成且有官方损耗数据的执行记录')
    folder = Path(folder).resolve()
    folder.mkdir(parents=True,exist_ok=False)
    original = chain.execution.path(source['id'])/'case/motor.aedt'
    expected = source['result']['solved_project_sha256']
    if sha(original.read_bytes()) != expected:
        raise ValueError('已完成工程与保存哈希不符')
    case = folder/'case'
    case.mkdir()
    project = case/'motor.aedt'
    shutil.copy2(original,project)
    shutil.copytree(original.with_suffix('.aedtresults'),project.with_suffix('.aedtresults'))
    write_json(folder/'source_execution.json',source)
    receipt = dict(version='native_motor_loss_components_export_v1',source_execution=source['id'],
                   source_solved_project_sha256=expected,new_native_solves=0,analyze_invoked=False,
                   csv_export_completed=False,project_copy_saved=False,
                   budget=dict(native_sessions=1,new_field_solves=0,wall_seconds=240),
                   producer_hashes={name:sha((PROJECT/name).read_bytes()) for name in
                       ('tools/export_motor_loss_components.py','tools/calibrated_motor_analysis_worker.py',
                        'tools/motor_scan_worker.py','modules/motor_queue.py')})
    write_json(folder/'export_receipt.json',dict(receipt,status='prepared'))
    started = time.monotonic()
    desktop = identity = None
    try:
        settings = dict(aedt_version=source['aedt_version'],aedt_transport=transport,design=source['design'])
        desktop,identity = create_session(project,settings,folder)
        app = open_app(project,settings,identity)
        available = app.post.available_report_quantities(report_category='Transient',display_type='Rectangular Plot',
                                                        solution='Setup1 : Transient',quantities_category='Loss')
        write_json(folder/'available_quantities.json',available)
        inserts = source['result']['catalog_loss_native_scope']['inserts']
        expressions = [f'{kind}({name})' for kind in ('CoreLoss','HysteresisLoss','EddyCurrentLoss','ExcessLoss') for name in inserts]
        expressions += ['CoreLoss(Stator)','CoreLoss(Rotor_1)','CoreLoss','EddyCurrentLoss','ExcessLoss','HysteresisLoss']
        missing = set(expressions)-set(available)
        if missing:
            raise ValueError('原生场解缺少分项量 '+', '.join(sorted(missing)[:8]))
        if time.monotonic()-started > 240:
            raise TimeoutError('原生分项准备达到240秒预算，保留导出副本')
        output = folder/'Official Loss Components.csv'
        export_report(app,'WB_LossComponents',expressions,output)
        receipt.update(csv_export_completed=True,csv_filename=output.name,csv_sha256=sha(output.read_bytes()),
                       expressions=expressions)
        if app.save_project() is False:
            raise RuntimeError('原生 CSV 已导出，AEDT 未确认保存副本')
        receipt.update(status='exported',project_copy_saved=True,elapsed_s=time.monotonic()-started)
    except Exception as error:
        receipt.update(status='failed',error=str(error),elapsed_s=time.monotonic()-started)
        raise
    finally:
        write_json(folder/'export_receipt.json',receipt)
        cleanup = dict(status='no_owned_session')
        try:
            if desktop is not None and identity is not None and identity_status(identity) == 'alive':
                require_native_pid(desktop.odesktop,identity['pid'])
                if list(desktop.odesktop.GetProjectList()) != ['motor']:
                    raise ValueError('专用导出会话出现其他工程，保留会话')
                path = Path(desktop.odesktop.GetActiveProject().GetPath()).resolve()
                if path.suffix.casefold() == '.aedt':
                    path = path.parent
                if path != case.resolve():
                    raise ValueError('专用导出会话路径与副本不符，保留会话')
                if desktop.release_desktop(close_projects=True,close_on_exit=True) is False:
                    raise ValueError('原生API未确认释放导出会话')
                owned = json.loads((folder/'desktop_session.json').read_bytes())
                owned['closed'] = True
                write_json(folder/'desktop_session.json',owned)
                cleanup.update(status='closed',identity=identity)
        except Exception as error:
            cleanup.update(status='needs_attention',error=str(error),identity=identity)
            raise
        finally:
            receipt['cleanup_status'] = cleanup['status']
            write_json(folder/'cleanup_receipt.json',cleanup)
            write_json(folder/'export_receipt.json',receipt)
        if sha(original.read_bytes()) != expected:
            raise ValueError('原已完成工程在导出期间改变')
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=default_root(PROJECT))
    parser.add_argument('--storage',type=Path,default=Path(os.environ.get('MAGSIM_WORKBENCH_DIR',PROJECT/'data/system_workbench')))
    parser.add_argument('--execution',required=True)
    parser.add_argument('--output',type=Path)
    parser.add_argument('--transport',choices=('auto','com','grpc'),default='com' if os.name=='nt' else 'auto')
    parser.add_argument('--check-only',action='store_true',help='Read and verify the saved source record without creating an output or opening AEDT')
    args = parser.parse_args()
    chain = workspace_chain(PROJECT,args.root,args.storage)
    source = chain.execution.get(args.execution)
    if args.check_only:
        print(json.dumps(dict(execution=source['id'],status=source['status'],result_available=source['result_available'],
                              source_project_sha256=(source.get('result') or {}).get('solved_project_sha256'),new_native_solves=0),indent=2))
        return
    try:
        import_module('ansys.aedt.core')
    except ModuleNotFoundError as error:
        parser.error(f'请用已安装 PyAEDT 的 Python 执行原生导出（{error}）')
    output = args.output or args.storage/'loss_component_exports'/('losscomponents_'+uuid.uuid4().hex[:12])
    receipt = export_components(chain,source,output,args.transport)
    print(json.dumps(receipt,ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
