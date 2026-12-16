"""Texture/motor co-design subsystem: wiring of library, models, materials, cases and studies.

Storage layout (under <workbench storage>/codesign):
  config.json            active grain library and surrogate
  libraries/             imported grain-response libraries (library_<sha12>.npz)
  surrogates/tsur_*      trained or imported XGBoost predictors
  materials/tmat_*       texture materials (curves, AEDT tables, .amat)
  motor/cases/tcase_*    motor cases (platform-solved or imported thesis results)
  motor/machines/        registered machine templates
  studies/tdes_*         design studies
  ranges/trng_*          recommended texture ranges and Pareto front
  comparisons/tcmp_*     one-click comparison runs
"""
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from modules.codesign_compare import Comparisons
from modules.codesign_design import DesignStudies, texture_line
from modules.codesign_materials import INPUT_LIMITS, TextureEvaluator, TextureMaterials, parse_texture
from modules.codesign_model import GRADES, PARAM_NAMES, ReferenceSet, nested_holdout, reference_root
from modules.codesign_motor import CodesignMotor
from modules.codesign_objective import info as objective_info
from modules.codesign_pareto import TextureRanges
from modules.codesign_setup import SetupJob, review_candidates
from modules.codesign_store import RecordStore, read_json, sha256_file, utc_now, write_json_atomic
from modules.codesign_surrogate import DEFAULT_TRAINING, SUPPORT_MAX, validate_training_config

MAX_SCAN = 5000


class CodesignService:
    def __init__(self, project, root, storage):
        self.project, self.root = Path(project).resolve(), Path(root).resolve()
        self.base = Path(storage).resolve() / 'codesign'
        self.base.mkdir(parents=True, exist_ok=True)
        self.reference_base = reference_root(self.project, self.root)
        self.reference = ReferenceSet.load(self.reference_base)
        self.materials = TextureMaterials(self.base / 'materials')
        self.motor = CodesignMotor(self.root, self.base / 'motor', self.project, self.materials)
        self.studies = DesignStudies(self.base / 'studies')
        self.ranges = TextureRanges(self.base / 'ranges')
        self.comparisons = Comparisons(self.base / 'comparisons', self.motor)
        self.surrogates = RecordStore(self.base / 'surrogates', 'tsur')
        self.lock = threading.RLock()
        self._library = self._surrogate = None
        self._library_key = self._surrogate_key = None
        self.trainings = {}
        self.setup = SetupJob(self)
        if os.environ.get('MAGSIM_AUTO_RESUME_QUEUE', '1') == '1' and os.environ.get('MAGSIM_CPU_ONLY') != '1':
            if self.motor.queue_status()['queued']:
                self.motor.start_queue()

    # ---------- configuration ----------
    def config(self):
        p = self.base / 'config.json'
        return read_json(p) if p.is_file() else {}

    def _set_config(self, **fields):
        with self.lock:
            cfg = self.config()
            cfg.update(fields, updated_utc=utc_now())
            write_json_atomic(self.base / 'config.json', cfg)
            return cfg

    # ---------- grain library ----------
    def library(self, required=False):
        lib = self.config().get('library')
        if not lib:
            if required:
                raise ValueError('尚未导入晶粒响应库 library.npz；请在“模型与数据”中导入或运行 tools/import_codesign_data.py')
            return None
        path = Path(lib['path'])
        key = (str(path), lib['sha256'])
        with self.lock:
            if self._library_key != key:
                from modules.codesign_library import GrainLibrary
                if not path.is_file():
                    raise ValueError('晶粒响应库文件不存在：' + str(path))
                g = GrainLibrary(path)
                if g.sha256 != lib['sha256']:
                    raise ValueError('晶粒响应库文件已变化（哈希不符），请重新导入')
                self._library, self._library_key = g, key
            return self._library

    def import_library(self, source):
        from modules.codesign_library import GrainLibrary
        source = Path(source)
        if not source.is_file() or source.suffix != '.npz':
            raise ValueError('请给出已存在的 library.npz 路径')
        g = GrainLibrary(source)  # validates keys and shapes
        target = self.base / 'libraries' / f'library_{g.sha256[:12]}.npz'
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.is_file():
            tmp = target.with_suffix('.tmp')
            shutil.copyfile(source, tmp)
            os.replace(tmp, target)
        if sha256_file(target) != g.sha256:
            raise ValueError('复制后的晶粒响应库哈希不符')
        self._set_config(library=dict(path=str(target), sha256=g.sha256, source=str(source), imported_utc=utc_now(),
                                      info=g.info()))
        return self.library_info()

    def library_info(self):
        lib = self.config().get('library')
        if not lib:
            return dict(available=False)
        return dict(available=Path(lib['path']).is_file(), **lib)

    # ---------- surrogates ----------
    def surrogate(self):
        sid = self.config().get('active_surrogate')
        if not sid:
            return None
        with self.lock:
            if self._surrogate_key != sid:
                from modules.codesign_surrogate import FastPredictor
                m = self.surrogates.manifest(sid)
                p = self.surrogates.file(sid, m['model_file'])
                fp = FastPredictor(p, self.reference, self.reference.H)
                fp.record_id = sid
                self._surrogate, self._surrogate_key = fp, sid
            return self._surrogate

    def surrogate_list(self):
        out = []
        active = self.config().get('active_surrogate')
        for folder in sorted(self.surrogates.root.glob('tsur_*')):
            if not self.surrogates.pattern.fullmatch(folder.name):
                continue
            if (folder / 'manifest.json').is_file():
                m = self.surrogates.manifest(folder.name, verify=False)
                m['active'] = folder.name == active
                out.append(m)
            else:
                state = self.surrogates.state(folder.name) or {}
                if state.get('status') == 'training' and folder.name not in self.trainings and (folder / 'done.json').is_file():
                    self._freeze_training(folder.name)
                    continue
                prog = folder / 'progress.log'
                state['progress_tail'] = prog.read_text(encoding='utf-8', errors='replace')[-2000:] if prog.is_file() else ''
                out.append(dict(id=folder.name, state=state))
        return sorted(out, key=lambda m: m.get('created_utc') or (m.get('state') or {}).get('updated_utc', ''), reverse=True)

    def activate_surrogate(self, sid):
        m = self.surrogates.manifest(sid)
        if m.get('reference_sha256') not in (None, self.reference.sha256):
            raise ValueError('该代理模型训练时使用的参考曲线与当前不同')
        self._set_config(active_surrogate=sid)
        return self.surrogate_list()

    def import_surrogate(self, model_path, name='', check=True):
        """Import an existing XGBoost model (e.g. thesis A3 a3_xgb_full.json), checked against the generator."""
        model_path = Path(model_path)
        if not model_path.is_file() or model_path.suffix not in ('.json', '.ubj'):
            raise ValueError('请给出已存在的 XGBoost 模型文件（.json 或 .ubj）')
        record_id, folder = self.surrogates.new()
        target = folder / ('model' + model_path.suffix)
        shutil.copyfile(model_path, target)
        from modules.codesign_surrogate import FastPredictor
        fp = FastPredictor(target, self.reference, self.reference.H)
        fp.predict([self.reference.params[GRADES[0]]])  # loads and runs
        manifest = dict(id=record_id, kind='texture_surrogate', origin='imported', name=str(name or model_path.stem)[:80],
                        created_utc=utc_now(), source=str(model_path), model_file=target.name,
                        reference_sha256=self.reference.sha256)
        lib = self.library()
        if check and lib is not None:
            from modules.codesign_surrogate import check_against_generator
            manifest['check_against_generator'] = check_against_generator(target, self.reference, lib)
            manifest['library_sha256'] = lib.sha256
        self.surrogates.freeze(folder, manifest, [target.name])
        if not self.config().get('active_surrogate'):
            self._set_config(active_surrogate=record_id)
        return self.surrogates.manifest(record_id)

    def start_training(self, data):
        cfg = dict(DEFAULT_TRAINING)
        cfg.update(validate_training_config(data or {}))
        lib = self.library(required=True)
        record_id, folder = self.surrogates.new()
        write_json_atomic(folder / 'config.json', dict(cfg, library_path=self.config()['library']['path'],
                                                       library_sha256=lib.sha256, reference_sha256=self.reference.sha256))
        self.surrogates.set_state(record_id, status='training', started_utc=utc_now())
        cmd = [sys.executable, '-X', 'utf8', str(self.project / 'tools/codesign_train_worker.py'),
               '--record-dir', str(folder), '--project', str(self.project), '--reference-root', str(self.reference_base)]
        log = open(folder / 'progress.log', 'a', encoding='utf-8')
        p = subprocess.Popen(cmd, cwd=self.project, stdout=log, stderr=subprocess.STDOUT)
        self.trainings[record_id] = p
        threading.Thread(target=self._wait_training, args=(record_id, p, log), daemon=True).start()
        return dict(id=record_id, state=self.surrogates.state(record_id))

    def _wait_training(self, record_id, p, log):
        code = p.wait()
        log.close()
        try:
            if code == 0:
                self._freeze_training(record_id)
            else:
                self.surrogates.set_state(record_id, status='failed', exit_code=code)
        finally:
            self.trainings.pop(record_id, None)

    def _freeze_training(self, record_id):
        folder = self.surrogates.path(record_id)
        if (folder / 'manifest.json').is_file():
            return
        summary = read_json(folder / 'summary.json')
        cfg = read_json(folder / 'config.json')
        manifest = dict(id=record_id, kind='texture_surrogate', origin='trained', name=f"XGBoost N={cfg['n_samples']}",
                        created_utc=utc_now(), model_file='model.ubj', config=cfg, summary=summary,
                        reference_sha256=cfg['reference_sha256'], library_sha256=cfg['library_sha256'])
        if (folder / 'check.json').is_file():
            manifest['check_against_generator'] = read_json(folder / 'check.json')
        self.surrogates.freeze(folder, manifest, ['model.ubj', 'summary.json', 'config.json'])
        self.surrogates.set_state(record_id, status='completed')
        if not self.config().get('active_surrogate'):
            self._set_config(active_surrogate=record_id)

    # ---------- evaluation ----------
    def evaluator(self):
        return TextureEvaluator(self.reference, self.library(), self.surrogate())

    def default_engine(self):
        return 'generator' if self.library() is not None else 'surrogate'

    def evaluate(self, data):
        engine = data.get('engine') or self.default_engine()
        return self.evaluator().evaluate(data.get('texture'), engine)

    def scan(self, data):
        """Grid or list scan with the fast predictor; returns trust flags for every texture."""
        engine = data.get('engine') or ('surrogate' if self.surrogate() is not None else 'generator')
        if data.get('textures'):
            X = [parse_texture(t) for t in data['textures']]
        else:
            grid = data.get('grid') or {}
            axes = []
            for name in PARAM_NAMES:
                spec = grid.get(name)
                if isinstance(spec, (int, float)) and not isinstance(spec, bool):
                    axes.append([float(spec)])
                elif isinstance(spec, dict):
                    lo, hi, n = float(spec['min']), float(spec['max']), int(spec['n'])
                    if not 1 <= n <= 200 or hi < lo:
                        raise ValueError(f'{name} 网格设置无效')
                    axes.append([lo + (hi - lo) * i / max(1, n - 1) for i in range(n)])
                else:
                    raise ValueError(f'缺少 {name} 的网格设置')
            import itertools
            X = [parse_texture(x) for x in itertools.product(*axes)]
        if len(X) > MAX_SCAN or (engine == 'generator' and len(X) > 400):
            raise ValueError(f'扫描点数过多（{len(X)}）；快速代理最多 {MAX_SCAN} 个，精确生成器最多 400 个')
        rows = self.evaluator().scan(X, engine)
        trusted = [r for r in rows if r['trusted']]
        return dict(engine=engine, n=len(rows), n_in_support=sum(r['in_support'] for r in rows),
                    n_trusted=len(trusted), support_max=SUPPORT_MAX, rows=rows)

    def recommend_ranges(self, data):
        return self.ranges.create(self.evaluator(), data)

    def holdout(self):
        lib = self.library(required=True)
        p = self.base / 'holdout.json'
        if p.is_file():
            v = read_json(p)
            if v.get('library_sha256') == lib.sha256 and v.get('reference_sha256') == self.reference.sha256:
                return v
        v = nested_holdout(self.reference, lib)
        write_json_atomic(p, v)
        return v

    # ---------- overview ----------
    def status(self):
        lib = self.library_info()
        sur = self.config().get('active_surrogate')
        cases = self.motor.list()
        return dict(reference=self.reference.info(), library=lib, active_surrogate=sur,
                    surrogates=len([s for s in self.surrogate_list() if 'kind' in s]),
                    materials=len(self.materials.store.ids()), cases=len(cases),
                    cases_by_status={s: sum(1 for c in cases if (c.get('state') or {}).get('status') == s)
                                     for s in {(c.get('state') or {}).get('status') for c in cases}},
                    studies=len(self.studies.store.ids()), ranges=len(self.ranges.store.ids()),
                    comparisons=len(self.comparisons.store.ids()), objective=objective_info(), machines=self.motor.machines(),
                    queue=self.motor.queue_status(), engines=self.evaluator().engines,
                    texture_line=texture_line(self.reference), storage=str(self.base),
                    review_folders=review_candidates(self.root, self.config().get('review_folder')),
                    setup=self.setup.status(), texture_limits=INPUT_LIMITS)
