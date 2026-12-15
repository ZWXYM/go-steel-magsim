"""Motor cases of the co-design platform: machine templates, frozen cases, a serial AEDT
queue, metrics and import of the thesis' existing Maxwell results.

Two machines are built in:

- case1: 4-pole 18-slot Motor-CAD model with 48 GOES_V3_* inserts (thesis case 1,
  3000 rpm, 10 ms electrical period);
- case2: RMxprt SynRRotor 4-pole 24-slot quarter model with 20 GO strips (thesis
  case 2, 1800 rpm, 60 Hz).

A case is a fresh copy of the template plus a frozen case.json. The worker
(tools/codesign_motor_worker.py) runs in the AEDT Python in a dedicated Desktop;
this module never touches a running AEDT session and never terminates processes.
Cycles with isolated outliers (non-converged steps) are flagged and left out of
averages, which reproduces the thesis' excluded cycles.
"""
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from modules.codesign_metrics import case_metrics, waveform
from modules.codesign_materials import straight_start
from modules.codesign_objective import indicators
from modules.codesign_store import RecordStore, read_json, sha256_file, utc_now, write_json_atomic

AEDT_VERSION = '2025.1'
NAME_RE = re.compile(r'[A-Za-z0-9_\-]{1,60}')
LIBRARY_RE = re.compile(r'[A-Za-z0-9_\- .]{1,80}')
CURRENT_RE = re.compile(r'\d+(\.\d+)?A')
PHASE_RE = re.compile(r'-?\d+(\.\d+)?deg')

MACHINES = {
    'case1': dict(
        label='算例一：4 极 18 槽 Motor-CAD 模型，48 片插片',
        design='Motor-CAD 2', setup='Setup1', period_ms=10.0, speed_rpm=3000,
        default_template='motor/v8_2/cases/ak_steel_m_6_carlite/motorcad_full_v8_1_ak_steel_m_6_carlite.aedt',
        defaults=dict(steps=90, cycles=3, cores=4, ipeak='', smooth_bh=True),
        fills=('keep', 'vacuum', 'library', 'curve', 'curve2'), keep_material='AK Steel - M-6 Carlite',
        library_materials=('AK Steel - M-6 Carlite', 'M350-50A_20C', 'Nippon Steel - 23ZDKH75',
                           'Nippon Steel - 23ZDKH80', 'Nippon Steel - 23ZH90', 'Nippon Steel - 27ZDKH85',
                           'Nippon Steel - 27ZDKH95'),
        note='模板电流 IPeak 为 5 A 工况；15 A、20 A 工况在“电流”中填写。插片使用织构材料时不统计插片铁损；双曲线材料的单步求解时间约为单曲线的 3 倍。'),
    'case2': dict(
        label='算例二：RMxprt SynRRotor 4 极 24 槽 1/4 模型，20 条插条',
        design='Maxwell2DDesign1', setup='Setup1', period_ms=1000.0 / 60.0, electrical_hz=60.0, speed_rpm=1800,
        default_template=None, inserts='configs/codesign/motor2_inserts.json',
        defaults=dict(steps=90, cycles=3, cores=3, ipeak='4.9707A', phase='-35deg', smooth_bh=True),
        fills=('vacuum', 'library', 'curve', 'curve2'), keep_material=None,
        library_materials=('AK Steel - M-6 Carlite', 'Nippon Steel - 23ZDKH75', 'Nippon Steel - 23ZDKH80',
                           'Nippon Steel - 23ZH90', 'Nippon Steel - 27ZDKH85', 'Nippon Steel - 27ZDKH95'),
        note='额定电流 4.9707 A（峰值），电流角 −35°，与论文算例二一致；负载倍数 x3 为 14.9121 A。'),
}


def parse_bh_points(line):
    body = line.split('[', 1)[1].rsplit(']', 1)[0]
    vals = [float(v) for v in body.split(':', 1)[1].split(',')]
    return list(zip(vals[0::2], vals[1::2]))


def read_aedt_material_bh(path, name):
    """First BH table of material `name` in an .aedt project (line walk, read-only), or None."""
    inside, depth, loss_curve = False, 0, False
    pending = ''
    with open(path, encoding='utf-8', errors='ignore') as stream:
        for line in stream:
            s = line.strip()
            if not inside:
                if s == f"$begin '{name}'":
                    inside, depth = True, 1
                continue
            if pending:
                pending += s
                if ']' in s:
                    return parse_bh_points(pending.replace('\\', ''))
                continue
            if s.startswith('$begin'):
                depth += 1
            elif s.startswith('$end'):
                depth -= 1
                if depth == 0:
                    return None
            if s.startswith('Frequency='):
                loss_curve = True  # the next Points block is a core-loss curve, not the BH table
            elif s.startswith('Points['):
                if loss_curve:
                    loss_curve = False
                    continue
                if ']' in s:
                    return parse_bh_points(s)
                pending = s
    return None


def read_aedt_object_material(path, object_name):
    """MaterialValue of a geometry object in an .aedt project (line walk, read-only), or None."""
    target = f"Name='{object_name}'"
    found = False
    with open(path, encoding='utf-8', errors='ignore') as stream:
        for line in stream:
            s = line.strip()
            if not found:
                found = s == target
                continue
            if s.startswith('MaterialValue='):
                return s.split('=', 1)[1].strip("'").strip('"')
            if s.startswith('Name=') or s.startswith('$end'):
                found = False
    return None


def b800_of(points):
    pts = sorted(points)
    for (h0, b0), (h1, b1) in zip(pts, pts[1:]):
        if h0 <= 800 <= h1:
            return b0 + (b1 - b0) * (800 - h0) / (h1 - h0) if h1 > h0 else b0
    return None


def write_bh(path, points):
    with open(path, 'w', encoding='utf-8', newline='\n') as stream:
        stream.write('H_A_per_m,B_T\n')
        for h, b in points:
            stream.write(f'{h:.6g},{b:.6g}\n')


def read_bh(path):
    rows = Path(path).read_text(encoding='utf-8').strip().splitlines()[1:]
    return [tuple(float(v) for v in r.split(',')[:2]) for r in rows if r.strip()]


def valid_cycles(cycles, analysis='valid'):
    """Cycles used in averages: 'valid' = every cycle without outliers (thesis rule, fig 4.16);
    'steady' also drops cycle 1 when later cycles exist; 'last' = the last cycle if it is valid or repeats
    the cycle before it (a peaky but periodic waveform, such as case 2 at half load, is not a failed step)."""
    if analysis not in ('valid', 'steady', 'last'):
        raise ValueError('未知周期选取方式：' + str(analysis))
    ok = [c for c in cycles if c.get('outliers', 0) == 0]
    if analysis == 'last':
        last = sorted(cycles, key=lambda c: c['cycle'])[-2:]
        repeats = len(last) == 2 and all(math.isclose(last[0][k], last[1][k], rel_tol=1e-3) for k in ('T_avg', 'rms_pct'))
        return [c for c in last[-1:] if c in ok or repeats]
    if analysis == 'steady' and len(cycles) > 1:
        ok = [c for c in ok if c['cycle'] > 1] or ok
    return ok


class CodesignMotor:
    def __init__(self, root, storage, project, materials):
        self.root, self.storage, self.project = Path(root).resolve(), Path(storage).resolve(), Path(project).resolve()
        self.materials = materials
        self.cases = RecordStore(self.storage / 'cases', 'tcase')
        self.machine_dir = self.storage / 'machines'
        self.machine_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.queue_thread = None
        self.stop = threading.Event()

    # ---------- machines ----------
    def _machine_config(self):
        p = self.machine_dir / 'machines.json'
        return read_json(p) if p.is_file() else {}

    def template_path(self, machine):
        spec = MACHINES[machine]
        cfg = self._machine_config().get(machine, {})
        if cfg.get('template'):
            return Path(cfg['template'])
        if spec['default_template']:
            return self.root / spec['default_template']
        return self.machine_dir / machine / 'template.aedt'

    def set_template(self, machine, source, copy=True):
        """Register a machine template. copy=True stores a private copy (the source is only read)."""
        if machine not in MACHINES:
            raise ValueError('未知电机算例：' + str(machine))
        source = Path(source)
        if not source.is_file() or source.suffix.lower() != '.aedt':
            raise ValueError('模板需为已存在的 .aedt 文件')
        if copy:
            target = self.machine_dir / machine / 'template.aedt'
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix('.tmp')
            shutil.copyfile(source, tmp)
            os.replace(tmp, target)
        else:
            target = source.resolve()
        cfg = self._machine_config()
        cfg[machine] = dict(template=str(target), source=str(source), sha256=sha256_file(target), registered_utc=utc_now())
        write_json_atomic(self.machine_dir / 'machines.json', cfg)
        return self.machine(machine)

    def aedt_python(self):
        p = os.environ.get('MAGSIM_AEDT_PYTHON')
        return Path(p) if p else self.root / '.runtime/aedt/Scripts/python.exe'

    def machine(self, machine):
        spec = MACHINES[machine]
        t = self.template_path(machine)
        out = dict(id=machine, **{k: v for k, v in spec.items() if k != 'default_template'})
        out['library_materials'] = list(spec['library_materials'])
        out['fills'] = list(spec['fills'])
        out.update(template_path=str(t), template_available=t.is_file(),
                   template_source=self._machine_config().get(machine, {}).get('source'),
                   aedt_python_available=self.aedt_python().is_file())
        if spec.get('inserts'):
            out['inserts_available'] = (self.project / spec['inserts']).is_file()
        return out

    def machines(self):
        return [self.machine(m) for m in MACHINES]

    # ---------- cases ----------
    def _check_config(self, machine, data):
        spec = MACHINES[machine]
        cfg = dict(spec['defaults'])
        for k in ('steps', 'cycles', 'cores'):
            if k in data and data[k] not in (None, ''):
                v = data[k]
                if isinstance(v, bool) or not isinstance(v, int):
                    raise ValueError(f'{k} 必须为整数')
                cfg[k] = v
        if not 36 <= cfg['steps'] <= 360:
            raise ValueError('每周期步数需为 36–360（18 次槽谐波至少需 36 步）')
        if not 1 <= cfg['cycles'] <= 10:
            raise ValueError('周期数需为 1–10')
        if not 1 <= cfg['cores'] <= 32:
            raise ValueError('核数需为 1–32')
        if data.get('ipeak'):
            if not isinstance(data['ipeak'], str) or not CURRENT_RE.fullmatch(data['ipeak']):
                raise ValueError('电流需写成如 4.9707A')
            cfg['ipeak'] = data['ipeak']
        if machine == 'case2':
            if data.get('phase'):
                if not isinstance(data['phase'], str) or not PHASE_RE.fullmatch(data['phase']):
                    raise ValueError('电流角需写成如 -35deg')
                cfg['phase'] = data['phase']
            if not cfg.get('ipeak'):
                raise ValueError('算例二需要电流')
        if 'smooth_bh' in data:
            cfg['smooth_bh'] = bool(data['smooth_bh'])
        sf = data.get('save_fields_cycle', 0) or 0
        if isinstance(sf, bool) or not isinstance(sf, int) or not 0 <= sf <= cfg['cycles']:
            raise ValueError('保存场的周期需为 0（不保存）或 1–周期数')
        cfg['save_fields_cycle'] = sf
        cfg['dry_run'] = bool(data.get('dry_run', False))
        return cfg

    def _fill(self, machine, data):
        spec = MACHINES[machine]
        fill = data.get('fill') or {}
        kind = fill.get('kind')
        if kind not in spec['fills']:
            raise ValueError('该算例不支持的插片方式：' + str(kind))
        out = dict(kind=kind)
        if kind == 'keep':
            out['name'] = spec['keep_material']
        elif kind == 'vacuum':
            out['name'] = 'vacuum'
        elif kind == 'library':
            name = fill.get('name')
            if not isinstance(name, str) or not LIBRARY_RE.fullmatch(name):
                raise ValueError('AEDT 材料库名称无效')
            out['name'] = name
        else:
            material = self.materials.get(fill.get('material_id'))
            out.update(name=material['name'], material_id=material['id'], texture=material['texture'],
                       support_distance=material['support_distance'], trusted=material['trusted'],
                       B800_RD_T=material['B800_RD_T'], nearest_grade=material['nearest_grade'], low_field='straight_start')
        return out

    def insert_tables(self, fill):
        """B-H tables a curve fill writes into the case folder: RD, and TD for the two-curve fill."""
        dirs = {'curve': {'insert_bh.csv': 'RD'}, 'curve2': {'insert_bh.csv': 'RD', 'insert_bh_TD.csv': 'TD'}}.get(fill['kind'], {})
        return {name: straight_start(read_bh(self.materials.store.file(fill['material_id'], f'bh_{d}.csv')))
                for name, d in dirs.items()}

    def prepare(self, data):
        machine = data.get('machine')
        if machine not in MACHINES:
            raise ValueError('未知电机算例')
        spec = MACHINES[machine]
        name = data.get('name') or ''
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise ValueError('算例名需为 1–60 个字母、数字、- 或 _')
        if any(self.cases.manifest(i, verify=False).get('name') == name for i in self.cases.ids()):
            raise ValueError('已有同名算例：' + name)
        template = self.template_path(machine)
        if not template.is_file():
            raise ValueError(f'{machine} 模板不存在：{template}；请先导入模板（见文档）')
        cfg = self._check_config(machine, data)
        fill = self._fill(machine, data)
        worker = self.project / 'tools/codesign_motor_worker.py'
        with self.lock:
            record_id, folder = self.cases.new()
            project = folder / 'model.aedt'
            shutil.copyfile(template, project)
            files = ['model.aedt', 'case.json']
            for name_, pts in self.insert_tables(fill).items():
                write_bh(folder / name_, pts)
                files.append(name_)
            if machine == 'case2':
                shutil.copyfile(self.project / spec['inserts'], folder / 'inserts.json')
                files.append('inserts.json')
            case = dict(id=record_id, name=name, machine=machine, project='model.aedt',
                        project_sha256=sha256_file(project), design=spec['design'], setup=spec['setup'],
                        period_ms=spec['period_ms'], electrical_hz=spec.get('electrical_hz'),
                        aedt_version=AEDT_VERSION, aedt_transport=os.environ.get('MAGSIM_AEDT_TRANSPORT', 'auto'),
                        worker_sha256=sha256_file(worker), fill=fill, **cfg)
            write_json_atomic(folder / 'case.json', case)
            manifest = dict(id=record_id, kind='motor_case', origin='platform', name=name, machine=machine,
                            created_utc=utc_now(), template_path=str(template), template_sha256=sha256_file(template),
                            config=case, note=str(data.get('note', ''))[:500])
            manifest = self.cases.freeze(folder, manifest, files)
            self.cases.set_state(record_id, status='prepared')
        return self.case(record_id)

    def case(self, record_id, with_waveform=False):
        m = self.cases.manifest(record_id, verify=False)
        m['state'] = self.cases.state(record_id) or {}
        folder = self.cases.path(record_id)
        mp = folder / 'metrics.json'
        if mp.is_file():
            m['metrics'] = read_json(mp)
        log = folder / 'run.log'
        if log.is_file():
            m['log_tail'] = log.read_text(encoding='utf-8', errors='replace')[-4000:]
        if with_waveform and (folder / 'reports/Torque Plots.csv').is_file():
            m['waveform'] = waveform(folder)
        return m

    def list(self):
        out = []
        for i in self.cases.ids():
            try:
                c = self.case(i)
                c.pop('log_tail', None)
                out.append(c)
            except (ValueError, OSError) as exc:
                out.append(dict(id=i, error=str(exc)))
        return out

    def summary(self, record_id, analysis='valid'):
        """Operating point, fill and averaged metrics over valid cycles of a finished case."""
        c = self.case(record_id)
        if 'metrics' not in c:
            return None
        cfg = c['config']
        cycles = c['metrics']['cycles']
        use = valid_cycles(cycles, analysis)
        mean = lambda k, rows: sum(r[k] for r in rows) / len(rows) if rows else None
        loss = [lc for lc in c['metrics'].get('loss_cycles', []) if lc['cycle'] in {u['cycle'] for u in use}]
        return dict(id=c['id'], name=c['name'], machine=c['machine'], origin=c['origin'],
                    ipeak=cfg.get('ipeak') or '', phase=cfg.get('phase', ''), steps=cfg.get('steps'),
                    protocol=[cfg.get('steps'), cfg.get('cycles'), bool(cfg.get('smooth_bh'))],
                    fill=cfg['fill'], B800_RD_T=c['metrics'].get('insert_B800_RD_T', cfg['fill'].get('B800_RD_T')),
                    cycles_used=[u['cycle'] for u in use], cycles_flagged=[x['cycle'] for x in cycles if x.get('outliers')],
                    per_cycle=[dict(indicators(u, c['machine']), cycle=u['cycle']) for u in use],
                    **{k: mean(k, [indicators(u, c['machine']) for u in use]) for k in ('slot1', 'slot2')},
                    T_avg=mean('T_avg', use), rms_pct=mean('rms_pct', use), pp_pct=mean('pp_pct', use),
                    P_core_W=mean('P_core_W', loss))

    def finish(self, record_id):
        """Compute metrics from the exported CSVs of a solved or imported case."""
        folder = self.cases.path(record_id)
        m = self.cases.manifest(record_id, verify=False)
        cfg = m['config']
        metrics = case_metrics(folder, cfg['period_ms'], kmax=40)
        bh = folder / 'insert_bh.csv'
        if not bh.is_file() and cfg['fill']['kind'] in ('keep', 'library') and (folder / 'model.aedt').is_file():
            name = cfg['fill']['name']
            if cfg['fill']['kind'] == 'keep' and cfg['machine'] == 'case1':
                name = read_aedt_object_material(folder / 'model.aedt', 'GOES_V3_01') or name
                metrics['insert_material'] = name
            pts = read_aedt_material_bh(folder / 'model.aedt', name)
            if pts:
                write_bh(bh, pts)
        if bh.is_file():
            metrics['insert_B800_RD_T'] = b800_of(read_bh(bh))
        if metrics.get('loss_cycles') and all(c['P_core_W'] == 0 for c in metrics['loss_cycles']):
            metrics.pop('loss_cycles')
            metrics['loss_note'] = '未计算：模型未设置铁损对象（报告全为 0）'
        write_json_atomic(folder / 'metrics.json', metrics)
        return metrics

    def material_curve(self, record_id):
        p = self.cases.path(record_id) / 'insert_bh.csv'
        return read_bh(p) if p.is_file() else None

    # ---------- queue ----------
    def submit(self, record_id):
        with self.lock:
            state = self.cases.state(record_id) or {}
            if state.get('status') != 'prepared':
                raise ValueError('只有新准备的算例可以提交；重算请用“按相同设置新建”')
            m = self.cases.manifest(record_id)  # verifies the frozen copy
            if m.get('origin') != 'platform':
                raise ValueError('导入的历史算例不能重新求解')
            if not self.aedt_python().is_file():
                raise ValueError('本机 AEDT Python 不可用：' + str(self.aedt_python()))
            if sha256_file(self.project / 'tools/codesign_motor_worker.py') != m['config']['worker_sha256']:
                raise ValueError('求解程序在算例准备后改变；请按相同设置新建算例')
            self.cases.set_state(record_id, status='queued', queued_utc=utc_now())
        self.start_queue()
        return self.case(record_id)

    def clone(self, record_id, name):
        m = self.cases.manifest(record_id, verify=False)
        if m.get('origin') != 'platform':
            raise ValueError('导入的历史算例不能复制为新算例')
        cfg = m['config']
        data = {k: cfg[k] for k in ('steps', 'cycles', 'cores', 'ipeak', 'smooth_bh', 'save_fields_cycle') if k in cfg}
        if cfg['machine'] == 'case2':
            data['phase'] = cfg['phase']
        fill = dict(kind=cfg['fill']['kind'], name=cfg['fill'].get('name'), material_id=cfg['fill'].get('material_id'))
        return self.prepare(dict(machine=cfg['machine'], name=name, fill=fill, note='重算自 ' + m['name'], **data))

    def cancel(self, record_id):
        with self.lock:
            state = self.cases.state(record_id) or {}
            if state.get('status') != 'queued':
                raise ValueError('只能撤回尚未开始的排队算例；运行中的求解不会被强行终止')
            self.cases.set_state(record_id, status='prepared', queued_utc=None)
        return self.case(record_id)

    def queue_status(self):
        states = [(i, self.cases.state(i) or {}) for i in self.cases.ids()]
        return dict(running=[i for i, s in states if s.get('status') == 'running'],
                    queued=[i for i, s in states if s.get('status') == 'queued'],
                    worker_alive=bool(self.queue_thread and self.queue_thread.is_alive()),
                    blocked_reason=getattr(self, 'blocked_reason', None))

    def start_queue(self):
        with self.lock:
            if self.queue_thread and self.queue_thread.is_alive():
                return
            self.queue_thread = threading.Thread(target=self._drain, daemon=True, name='codesign-queue')
            self.queue_thread.start()

    def _obstacle(self):
        """Another platform AEDT/MuMax job that must finish first, or None."""
        from modules.motor_queue import identity_status
        lock = self.storage.parent.parent / 'motor' / 'queue.lock'
        if lock.is_file():
            try:
                if identity_status(read_json(lock)) != 'dead':
                    return '电机扫描队列正在运行'
            except (OSError, ValueError):
                return '电机扫描队列状态不可读'
        for p in (self.storage.parent.parent / 'native_material_runs').glob('nativerun_*/state.json'):
            try:
                if read_json(p).get('status') in ('starting', 'running'):
                    return '材料 MuMax 仿真正在运行'
            except (OSError, ValueError):
                return '材料仿真状态不可读'
        return None

    def recover(self):
        """Mark cases left 'running' by a dead worker as interrupted (files kept)."""
        from modules.motor_queue import identity_status
        changed = []
        with self.lock:
            for i in self.cases.ids():
                s = self.cases.state(i) or {}
                if s.get('status') != 'running':
                    continue
                if self.queue_thread and self.queue_thread.is_alive() and s.get('controller_pid') == os.getpid():
                    continue
                folder = self.cases.path(i)
                alive = False
                for rec in ('dispatch.json', 'desktop_session.json'):
                    p = folder / rec
                    if p.is_file():
                        try:
                            if identity_status(read_json(p)['identity']) != 'dead':
                                alive = True
                        except (OSError, ValueError, KeyError):
                            alive = True
                if not alive:
                    self.cases.set_state(i, status='interrupted', error='求解进程已不在运行；现场保留，可按相同设置新建重算')
                    changed.append(i)
        return changed

    def _drain(self):
        from modules.motor_queue import QueueLease, process_identity
        lease = QueueLease(self.storage / 'queue.guard')
        if not lease.acquire():
            return
        try:
            self.recover()
            while not self.stop.is_set():
                queued = sorted(((self.cases.state(i) or {}).get('queued_utc') or '', i) for i in self.cases.ids()
                                if (self.cases.state(i) or {}).get('status') == 'queued')
                if not queued:
                    break
                reason = self._obstacle()
                self.blocked_reason = reason
                if reason:
                    if self.stop.wait(30):
                        break
                    continue
                self._run_one(queued[0][1], process_identity)
        finally:
            self.blocked_reason = None
            lease.release()

    def _worker_cmd(self, folder):
        return [str(self.aedt_python()), '-X', 'utf8', str(self.project / 'tools/codesign_motor_worker.py'),
                '--case-dir', str(folder)]

    def _run_one(self, record_id, process_identity):
        folder = self.cases.path(record_id)
        try:
            m = self.cases.manifest(record_id)
        except ValueError as exc:
            self.cases.set_state(record_id, status='failed', error=str(exc))
            return
        self.cases.set_state(record_id, status='running', started_utc=utc_now(), controller_pid=os.getpid())
        cmd = self._worker_cmd(folder)
        t0 = time.time()
        try:
            with open(folder / 'worker.log', 'a', encoding='utf-8') as log:
                p = subprocess.Popen(cmd, cwd=folder, stdout=log, stderr=subprocess.STDOUT)
                try:
                    ident = process_identity(p.pid)
                except Exception:
                    ident = dict(pid=p.pid)
                write_json_atomic(folder / 'dispatch.json', dict(identity=ident, utc=utc_now()))
                code = p.wait()
            res = read_json(folder / 'worker_result.json') if (folder / 'worker_result.json').is_file() else {}
            if code == 0 and res.get('ok') and res.get('dry_run'):
                self.cases.set_state(record_id, status='validated', finished_utc=utc_now(), wall_s=time.time() - t0)
            elif code == 0 and res.get('ok'):
                metrics = self.finish(record_id)
                flagged = [c['cycle'] for c in metrics['cycles'] if c.get('outliers')]
                self.cases.set_state(record_id, status='completed', finished_utc=utc_now(), wall_s=time.time() - t0,
                                     flagged_cycles=flagged)
            else:
                self.cases.set_state(record_id, status='failed', finished_utc=utc_now(), exit_code=code,
                                     error=res.get('error') or f'求解进程退出码 {code}，请查看日志')
        except Exception as exc:
            self.cases.set_state(record_id, status='failed', error=f'{type(exc).__name__}: {exc}')

    # ---------- import of existing Maxwell results ----------
    def import_existing(self, case_dir, bh_search=()):
        """Import a solved thesis case folder (review/maxwell_runs/cases/<name>) without copying the .aedt."""
        case_dir = Path(case_dir)
        name = case_dir.name
        torque = case_dir / 'reports' / 'Torque Plots.csv'
        if not torque.is_file():
            raise ValueError(f'{name}: 没有 reports/Torque Plots.csv')
        if any(self.cases.manifest(i, verify=False).get('name') == name for i in self.cases.ids()):
            raise ValueError('已导入：' + name)
        machine = 'case2' if name.startswith('M2') else 'case1'
        spec = MACHINES[machine]
        cfg = dict(machine=machine, design=spec['design'], setup=spec['setup'], period_ms=spec['period_ms'],
                   electrical_hz=spec.get('electrical_hz'))
        source = {}
        if machine == 'case2':
            try:
                log = (case_dir / 'run.log').read_text(encoding='utf-8')
                args = json.loads(log.splitlines()[0].split(' args ', 1)[1])
                args['fill'], args['ipeak']
            except (OSError, IndexError, KeyError, ValueError):
                raise ValueError(f'{name}: run.log 首行没有算例二参数记录，未导入') from None
            source['args'] = args
            fill_name = args['fill']
            cfg.update(steps=args.get('steps', 90), cycles=args.get('cycles', 3), ipeak=args['ipeak'],
                       phase=args.get('phase', '-12.6005deg'), smooth_bh=True)
            if fill_name == 'vacuum':
                fill = dict(kind='vacuum', name='vacuum')
            elif args.get('bh_csv'):
                fill = dict(kind='curve', name=fill_name, bh_csv=args['bh_csv'])
            else:
                fill = dict(kind='library', name=fill_name)
        else:
            meta = read_json(case_dir / 'case_meta.json')
            source['case_meta'] = meta
            mat = meta.get('insert_material', 'keep')
            fill = (dict(kind='keep', name=spec['keep_material']) if mat == 'keep' else
                    dict(kind='vacuum', name='vacuum') if mat == 'vacuum' else dict(kind='library', name=mat))
            cfg.update(steps=meta.get('steps'), cycles=meta.get('cycles'), ipeak=meta.get('ipeak') or '',
                       smooth_bh=bool(meta.get('smooth_bh')), cores=meta.get('cores'))
            if not cfg['ipeak'] and name.startswith(('L15', 'F15')):
                cfg['ipeak'] = '15A'
            elif not cfg['ipeak'] and name.startswith('L20'):
                cfg['ipeak'] = '20A'
        cfg['fill'] = fill
        with self.lock:
            record_id, folder = self.cases.new()
            files = []
            for rel in ('reports/Torque Plots.csv', 'maxwell/CoreLoss.csv', 'run.log', 'case_meta.json', 'result.json'):
                src = case_dir / rel
                if src.is_file():
                    (folder / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, folder / rel)
                    files.append(rel)
            pts = None
            if fill['kind'] == 'curve':
                for base in [case_dir.parent.parent, *map(Path, bh_search)]:
                    p = base / fill['bh_csv']
                    if p.is_file():
                        pts = read_bh(p)
                        break
            elif fill['kind'] in ('keep', 'library'):
                aedt = next(iter(sorted(case_dir.glob('*.aedt'))), None)
                if aedt is not None:
                    if fill['kind'] == 'keep' and machine == 'case1':
                        actual = read_aedt_object_material(aedt, 'GOES_V3_01')
                        if actual:
                            fill['name'] = actual
                    pts = read_aedt_material_bh(aedt, fill['name'])
            if pts:
                write_bh(folder / 'insert_bh.csv', pts)
                files.append('insert_bh.csv')
            manifest = dict(id=record_id, kind='motor_case', origin='imported', name=name, machine=machine,
                            created_utc=utc_now(), source_folder=str(case_dir), source=source, config=cfg,
                            note='论文已有 Maxwell 结果（只读导入，未复制工程文件）')
            self.cases.freeze(folder, manifest, files)
            metrics = self.finish(record_id)
            self.cases.set_state(record_id, status='imported',
                                 flagged_cycles=[c['cycle'] for c in metrics['cycles'] if c.get('outliers')])
        return self.case(record_id)
