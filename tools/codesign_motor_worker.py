"""Solve one co-design motor case in a dedicated AEDT session (runs in the AEDT Python).

The case folder was prepared by modules/codesign_motor.py and holds:
  case.json      frozen configuration (machine, fill material, steps, cycles, current ...)
  model.aedt     a fresh copy of the machine template (never the template itself)
  insert_bh.csv  rolling-direction B-H table (fill kinds "curve" and "curve2")
  insert_bh_TD.csv  transverse B-H table (fill kind "curve2")
  inserts.json   strip polygons (machine "case2" only)

Machine "case1" (4p18s Motor-CAD model, 48 GOES_V3_* inserts, 10 ms period) follows
review/maxwell_runs/scripts/run_case.py; machine "case2" (RMxprt SynRRotor 4p24s quarter
model, 20 strips, 60 Hz) follows motor2_case.py. Writes reports/*.csv, maxwell/*.csv,
run.log and worker_result.json. Metrics are computed by the platform afterwards.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def write_json(path, value):
    tmp = Path(str(path) + '.tmp')
    with open(tmp, 'w', encoding='utf-8', newline='\n') as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2))
    os.replace(tmp, path)


class Log:
    def __init__(self, folder):
        self.path = folder / 'run.log'

    def __call__(self, msg):
        line = datetime.now().isoformat(timespec='seconds') + ' ' + msg
        print(line, flush=True)
        with open(self.path, 'a', encoding='utf-8') as fh:
            fh.write(line + '\n')


def export_report(app, name, expressions, path, setup='Setup1'):
    path.parent.mkdir(parents=True, exist_ok=True)
    reporter = app.odesign.GetModule('ReportSetup')
    if name in list(reporter.GetAllReportNames()):
        reporter.DeleteReports([name])
    reporter.CreateReport(name, 'Transient', 'Rectangular Plot', f'{setup} : Transient',
                          ['Domain:=', 'Sweep'], ['Time:=', ['All']],
                          ['X Component:=', 'Time', 'Y Component:=', expressions], [])
    reporter.ExportToFile(name, str(path), False)
    if not path.is_file():
        raise RuntimeError('CSV 导出失败: ' + name)
    return path


def read_bh(path):
    rows = Path(path).read_text(encoding='utf-8').strip().splitlines()[1:]
    return [[float(v) for v in r.split(',')[:2]] for r in rows if r.strip()]


def curve_material(app, name, bh_path, log):
    if name in app.materials.material_keys or app.materials.exists_material(name):
        raise ValueError('工程中已存在同名材料，未覆盖: ' + name)
    pts = read_bh(bh_path)
    mat = app.materials.add_material(name)
    mat.permeability.value = pts
    mat.conductivity = 0
    log(f'created curve material {name} ({len(pts)} points, last {pts[-1]})')
    return name


def _nonlinear(name, pts):
    return [f'NAME:{name}', 'property_type:=', 'nonlinear', 'BTypeForSingleCurve:=', 'normal', 'HUnit:=', 'A_per_meter',
            'BUnit:=', 'tesla', 'IsTemperatureDependent:=', False,
            ['NAME:BHCoordinates', ['NAME:DimUnits', '', '']] + [['NAME:Point', h, b] for h, b in pts],
            ['NAME:Temperatures']]


def two_curve_material(app, name, folder, strips, log):
    """Anisotropic nonlinear material (component1 = RD, component2 = TD) in one coordinate system per strip.

    x of every strip's own coordinate system runs along its long edge (rolling direction), y across it."""
    if name in app.materials.material_keys or app.materials.exists_material(name):
        raise ValueError('工程中已存在同名材料，未覆盖: ' + name)
    rd, td = read_bh(folder / 'insert_bh.csv'), read_bh(folder / 'insert_bh_TD.csv')
    angles = {}
    for n in strips:
        ends = [[v.position[:2] for v in e.vertices] for e in app.modeler[n].edges]
        (x0, y0), (x1, y1) = max((e for e in ends if len(e) == 2), key=lambda e: math.dist(*e))
        th = math.atan2(y1 - y0, x1 - x0) % math.pi
        c, s = math.cos(th), math.sin(th)
        o = app.modeler[n].faces[0].center
        cs = f'{n}_RDTD'
        app.modeler.set_working_coordinate_system('Global')
        app.modeler.create_coordinate_system(origin=[o[0], o[1], 0], mode='axis', name=cs, x_pointing=[c, s, 0], y_pointing=[-s, c, 0])
        app.modeler.set_working_coordinate_system('Global')
        app.modeler[n].part_coordinate_system = cs
        if str(app.modeler[n].part_coordinate_system).strip('"') != cs:
            raise ValueError('插片坐标系未实际设置: ' + n)
        angles[n] = math.degrees(th)
    app.odefinition_manager.AddMaterial(
        [f'NAME:{name}', 'CoordinateSystemType:=', 'Cartesian', 'BulkOrSurfaceType:=', 1,
         ['NAME:PhysicsTypes', 'set:=', ['Electromagnetic']],
         ['NAME:permeability', 'property_type:=', 'AnisoProperty', 'unit:=', '',
          _nonlinear('component1', rd), _nonlinear('component2', td), 'component3:=', '1000'],
         'conductivity:=', '0', 'mass_density:=', '7650'])
    app.oeditor.AssignMaterial(['NAME:Selections', 'Selections:=', ','.join(strips)],
                               ['NAME:Attributes', 'MaterialValue:=', f'"{name}"', 'SolveInside:=', True])
    write_json(folder / 'strip_angles.json', angles)
    log(f'two-curve material {name}: RD {len(rd)} and TD {len(td)} points, {len(strips)} strip coordinate systems')


def check_two_curve_project(project, name, strips):
    """The saved project must hold the material with two B-H tables and give it to every strip."""
    text = project.read_text(encoding='utf-8', errors='replace')
    k = text.find(f"$begin '{name}'")
    block = text[k:text.find(f"$end '{name}'", k)] if k >= 0 else ''
    used = text.count(f"MaterialValue='\"{name}\"'")
    if 'AnisoProperty' not in block or block.count("$begin 'BHCoordinates'") != 2 or used < strips:
        raise ValueError(f'双曲线材料未正确写入工程（{used}/{strips} 片）')


def configure_case1(app, cfg, folder, log):
    app['NumTorqueCycles'] = str(cfg['cycles'])
    app['NumTorquePointsPerCycle'] = str(cfg['steps'])
    if cfg.get('ipeak'):
        app['IPeak'] = cfg['ipeak']
    log(f"IPeak={app['IPeak']} PhaseAdvance={app['PhaseAdvance']} cycles={cfg['cycles']} steps={cfg['steps']}")
    inserts = sorted(n for n in app.modeler.object_names if n.startswith('GOES_V3_') and not n.endswith('_CS'))
    if len(inserts) != 48:
        raise ValueError(f'算例一模板应有 48 片插片，实际 {len(inserts)}')
    fill = cfg['fill']
    if fill['kind'] == 'curve':
        mat = curve_material(app, fill['name'], folder / 'insert_bh.csv', log)
    elif fill['kind'] == 'curve2':
        mat = None
        two_curve_material(app, fill['name'], folder, inserts, log)
    elif fill['kind'] in ('vacuum', 'library'):
        mat = 'vacuum' if fill['kind'] == 'vacuum' else fill['name']
    else:
        mat = None
    if mat is not None:
        app.assign_material(inserts, mat)
    actual = sorted({app.modeler[n].material_name for n in inserts})
    log(f'{len(inserts)} inserts, material {actual}')
    if mat is not None and [m.casefold() for m in actual] != [mat.casefold()]:
        raise ValueError('插片材料未实际赋值')
    base = [n for n in app.modeler.object_names
            if ('stator' in n.lower() or 'rotor' in n.lower()) and app.modeler[n].material_name.lower() != 'vacuum']
    insert_loss = fill['kind'] in ('keep', 'library')
    loss_objs = base + (inserts if insert_loss else [])
    ok = app.set_core_losses(loss_objs, core_loss_on_field=False)
    log(f'core loss on {len(loss_objs)} objects (inserts included: {insert_loss}) ok={ok}')
    return dict(inserts=len(inserts), insert_material=actual, core_loss_objects=len(loss_objs),
                insert_core_loss=insert_loss)


def configure_case2(app, cfg, folder, log):
    f_e = float(cfg['electrical_hz'])
    app['IPeak'] = cfg['ipeak']
    app['PhaseAng'] = cfg['phase']
    for k, name in enumerate(('PhaseA', 'PhaseB', 'PhaseC')):
        b = [x for x in app.boundaries if x.name == name][0]
        b.props['Type'] = 'Current'
        b.props['Current'] = f'IPeak*sin(2*pi*{f_e:g}*time+PhaseAng' + ('' if k == 0 else f'-{2 * k}*pi/3') + ')'
        b.update()
        log(f"{name}: Type={b.props['Type']} Current={b.props['Current']}")
    strips = json.loads((folder / 'inserts.json').read_text(encoding='utf-8'))['strips']
    names = []
    for i, s in enumerate(strips):
        n = f'GO_M2_{i + 1:02d}'
        if n not in app.modeler.object_names:
            obj = app.modeler.create_polyline([[x, y, 0] for x, y in s['poly']], close_surface=True,
                                              cover_surface=True, name=n, material='vacuum')
            n = obj.name
        names.append(n)
    fill = cfg['fill']
    if fill['kind'] == 'curve':
        mat = curve_material(app, fill['name'], folder / 'insert_bh.csv', log)
    elif fill['kind'] == 'curve2':
        mat = None
        two_curve_material(app, fill['name'], folder, names, log)
    elif fill['kind'] == 'vacuum':
        mat = 'vacuum'
    else:
        mat = fill['name']
    if mat is not None:
        app.assign_material(names, mat)
    actual = sorted({app.modeler[n].material_name for n in names})
    area = sum(app.modeler[n].faces[0].area for n in names)
    log(f'{len(names)} GO strips, material {actual}, total area {area:.2f} mm2 (quarter model)')
    if mat is not None and [m.casefold() for m in actual] != [mat.casefold()]:
        raise ValueError('插条材料未实际赋值')
    setup = app.get_setup(cfg['setup'])
    setup.props['StopTime'] = f"{cfg['cycles'] / f_e:.10g}s"
    setup.props['TimeStep'] = f"{1.0 / f_e / cfg['steps']:.10g}s"
    setup.props['FastReachSteadyState'] = False
    setup.props['AutoDetectSteadyState'] = False
    setup.update()
    return dict(strips=len(names), insert_material=actual, strip_area_quarter_mm2=area)


def run(folder):
    folder = folder.resolve()
    cfg = json.loads((folder / 'case.json').read_text(encoding='utf-8'))
    log = Log(folder)
    project = folder / cfg['project']
    if sha256(project) != cfg['project_sha256']:
        raise ValueError('工程副本已改变；请重新创建算例')
    if project.with_suffix('.aedtresults').exists() or Path(str(project) + '.lock').exists():
        raise ValueError('工程副本已有结果或锁；保留现场，请重新创建算例')
    if cfg.get('worker_sha256') and sha256(Path(__file__)) != cfg['worker_sha256']:
        raise ValueError('求解程序在算例准备后改变；请重新创建算例')
    import psutil
    from modules.motor_queue import bind_new_native_session, configure_native_transport, require_native_pid
    os.environ.setdefault('ANSWAIT', '0')
    if not os.environ.get('ANSYSLMD_LICENSE_FILE'):
        from modules.motor_workbench import license_config
        value, _ = license_config()
        if value:
            os.environ['ANSYSLMD_LICENSE_FILE'] = value
    from ansys.aedt.core import Desktop, Maxwell2d
    configure_native_transport(cfg.get('aedt_transport', 'auto'))
    existing = {p.pid for p in psutil.process_iter()}
    t0 = time.time()
    desktop = app = None
    pid = None
    result = dict(case_id=cfg['id'], ok=False, started_utc=datetime.now(timezone.utc).isoformat())
    try:
        desktop = Desktop(version=cfg['aedt_version'], non_graphical=True, new_desktop=True, close_on_exit=False)
        identity = bind_new_native_session(desktop, existing)
        pid = identity['pid']
        write_json(folder / 'desktop_session.json', dict(identity=identity, dedicated_session=True,
                                                         created_utc=datetime.now(timezone.utc).isoformat()))
        app = Maxwell2d(project=str(project), design=cfg['design'], solution_type='Transient',
                        version=cfg['aedt_version'], non_graphical=True, new_desktop=False,
                        aedt_process_id=pid, close_on_exit=False, remove_lock=False)
        require_native_pid(app.odesktop, pid)
        log(f"opened {project.name} design={cfg['design']} pid={pid}")
        model = configure_case1(app, cfg, folder, log) if cfg['machine'] == 'case1' else configure_case2(app, cfg, folder, log)
        setup = app.get_setup(cfg['setup'])
        if cfg.get('smooth_bh', True):
            setup.props['SmoothBHCurve'] = True
        sf = int(cfg.get('save_fields_cycle') or 0)
        if sf:
            period = cfg['period_ms'] / 1000.0
            setup.props['SaveFieldsType'] = 'Every N Steps'
            setup.props['N Steps'] = str(max(1, cfg['steps'] // 6))
            setup.props['Steps From'] = f'{(sf - 1) * period:.10g}s'
            setup.props['Steps To'] = f'{sf * period:.10g}s'
        else:
            setup.props['SaveFieldsType'] = 'None'
        setup.update()
        log('setup: ' + ', '.join(f'{k}={setup.props.get(k)}' for k in (
            'StopTime', 'TimeStep', 'SmoothBHCurve', 'NonlinearSolverResidual', 'SaveFieldsType')))
        app.save_project()
        if cfg['fill']['kind'] == 'curve2':
            check_two_curve_project(project, cfg['fill']['name'], model.get('inserts') or model['strips'])
        validation = app.validate_simple(str(folder / 'validation.log'))
        if validation != 1:
            raise ValueError('AEDT 模型验证未通过: ' + str(validation))
        result['model'] = model
        if cfg.get('dry_run'):
            log('dry run: settings saved and validated, no solve')
            result.update(ok=True, dry_run=True)
            return 0
        ok = app.analyze_setup(cfg['setup'], cores=cfg['cores'], use_auto_settings=False)
        log(f'analyze ok={ok} after {time.time() - t0:.0f} s')
        if not ok:
            raise RuntimeError('Maxwell 求解失败（AEDT 返回 False）；偶发 MFS 分解失败时可用相同设置重算')
        app.save_project()
        torque_csv = folder / 'reports' / 'Torque Plots.csv'
        if cfg['machine'] == 'case1':
            export_report(app, 'CD_Torque', ['-Moving1.Torque'], torque_csv, cfg['setup'])
        else:
            # the RMxprt-generated design carries a "Torque" report (Moving1.Torque), as in motor2_case.py
            torque_csv.parent.mkdir(parents=True, exist_ok=True)
            exported = app.post.export_report_to_csv(str(torque_csv.parent), 'Torque')
            if exported and Path(exported).is_file():
                shutil.copy2(exported, torque_csv)
            else:
                export_report(app, 'CD_Torque', ['Moving1.Torque'], torque_csv, cfg['setup'])
        exports = ['reports/Torque Plots.csv']
        # case 2 has no core-loss objects (as in the thesis runs): a CoreLoss report would be all zeros
        for name in (('CoreLoss', 'StrandedLoss', 'SolidLoss') if cfg['machine'] == 'case1' else ('StrandedLoss',)):
            try:
                export_report(app, 'CD_' + name, [name], folder / 'maxwell' / f'{name}.csv', cfg['setup'])
                exports.append(f'maxwell/{name}.csv')
            except Exception as exc:
                log(f'{name} export failed: {exc}')
        result.update(ok=True, exports=exports)
        return 0
    except Exception as exc:
        result.update(error=f'{type(exc).__name__}: {exc}', traceback=traceback.format_exc())
        log('ERROR ' + result['error'])
        if desktop is not None and pid is not None:
            try:
                write_json(folder / 'desktop_messages.json', dict(messages=list(desktop.odesktop.GetMessages('', '', 0))))
            except Exception:
                pass
        return 1
    finally:
        result.update(wall_s=time.time() - t0, finished_utc=datetime.now(timezone.utc).isoformat())
        write_json(folder / 'worker_result.json', result)
        if desktop is not None and pid is not None:
            try:
                require_native_pid(desktop.odesktop, pid)
                desktop.release_desktop(close_projects=True, close_on_exit=True)
            except Exception as exc:
                log(f'release failed: {exc}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case-dir', type=Path, required=True)
    raise SystemExit(run(parser.parse_args().case_dir))
