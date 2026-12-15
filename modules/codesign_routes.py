"""HTTP routes of the texture/motor co-design page (/codesign, /api/workbench/codesign/*)."""
import csv
import io
from pathlib import Path

from flask import Blueprint, jsonify, render_template, request, send_file

from modules.codesign_model import PARAM_NAMES
from modules.codesign_objective import METRICS, MOTOR_PREFERENCES, round3


PREFIX = '/api/workbench/codesign'
# POSTs allowed in the CPU-only window (no AEDT solve or model training is started by these).
CPU_SAFE = (r'/api/workbench/codesign/(?:evaluate|scan|materials|cases|cases/import|studies|ranges|compare/plan|library/import|surrogates/import|setup/import-review)',
            r'/api/workbench/codesign/machines/case[12]/template',
            r'/api/workbench/codesign/surrogates/tsur_[0-9a-f]{12}/activate',
            r'/api/workbench/codesign/cases/tcase_[0-9a-f]{12}/(?:cancel|clone)')
# POSTs that start new native work (refused by the source guard when code changed after start-up).
STARTS = (r'/api/workbench/codesign/cases/tcase_[0-9a-f]{12}/submit', r'/api/workbench/codesign/surrogates/train',
          r'/api/workbench/codesign/compare')


def body():
    data = request.get_json(silent=True)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError('请求体需为 JSON 对象')
    return data


def local_path(value, what):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'请填写{what}的本机路径')
    return Path(value.strip().strip('"'))


class LazyService:
    """Builds the service on first use and keeps it (one instance per server process)."""

    def __init__(self, factory):
        self.factory, self.instance = factory, None
        import threading
        self.lock = threading.Lock()

    def __getattr__(self, name):
        if self.instance is None:
            with self.lock:
                if self.instance is None:
                    self.instance = self.factory()
        return getattr(self.instance, name)


def create_codesign_routes(service):
    """service: a CodesignService or a zero-argument factory returning one."""
    if callable(service) and not hasattr(service, 'status'):
        service = LazyService(service)
    bp = Blueprint('codesign', __name__)

    @bp.errorhandler(ValueError)
    @bp.errorhandler(KeyError)
    @bp.errorhandler(FileNotFoundError)
    def bad_input(error):
        return jsonify(error=str(error)), 400

    def no_store(value):
        response = jsonify(value)
        response.cache_control.no_store = True
        return response

    @bp.get('/codesign')
    def page():
        return render_template('codesign.html')

    @bp.get(PREFIX + '/status')
    def status():
        return no_store(service.status())

    # ----- models and data -----
    @bp.get(PREFIX + '/library')
    def library():
        return no_store(service.library_info())

    @bp.post(PREFIX + '/library/import')
    def library_import():
        return no_store(service.import_library(local_path(body().get('path'), '晶粒响应库 library.npz ')))

    @bp.post(PREFIX + '/setup/import-review')
    def setup_import():
        data = body()
        return no_store(service.setup.start(local_path(data.get('path'), '论文审查目录 review '), bool(data.get('check', True))))

    @bp.get(PREFIX + '/setup')
    def setup_status():
        return no_store(service.setup.status())

    @bp.get(PREFIX + '/holdout')
    def holdout():
        return no_store(service.holdout())

    @bp.get(PREFIX + '/surrogates')
    def surrogates():
        return no_store(service.surrogate_list())

    @bp.post(PREFIX + '/surrogates/train')
    def surrogate_train():
        return no_store(service.start_training(body().get('config') or {}))

    @bp.post(PREFIX + '/surrogates/import')
    def surrogate_import():
        data = body()
        return no_store(service.import_surrogate(local_path(data.get('path'), '模型文件'), data.get('name', '')))

    @bp.post(PREFIX + '/surrogates/<sid>/activate')
    def surrogate_activate(sid):
        return no_store(service.activate_surrogate(sid))

    # ----- textures and materials -----
    @bp.post(PREFIX + '/evaluate')
    def evaluate():
        return no_store(service.evaluate(body()))

    @bp.post(PREFIX + '/scan')
    def scan():
        return no_store(service.scan(body()))

    @bp.get(PREFIX + '/texture-line')
    def texture_line_route():
        from modules.codesign_design import Q_LEVELS, texture_line
        qs = request.args.get('q')
        levels = [float(v) for v in qs.split(',')] if qs else Q_LEVELS
        return no_store(texture_line(service.reference, levels, float(request.args.get('si', 3.1))))

    @bp.get(PREFIX + '/materials')
    def materials():
        return no_store(service.materials.list())

    @bp.post(PREFIX + '/materials')
    def material_create():
        data = body()
        engine = data.get('engine') or service.default_engine()
        return no_store(service.materials.create(service.evaluator(), data.get('texture'), data.get('name'), engine,
                                                 data.get('thickness_mm'), data.get('note', '')))

    @bp.get(PREFIX + '/materials/<mid>')
    def material(mid):
        return no_store(service.materials.get(mid))

    @bp.get(PREFIX + '/materials/<mid>/files/<name>')
    def material_file(mid, name):
        m = service.materials.store.manifest(mid)
        if name not in m['files']:
            raise ValueError('该材料没有此文件')
        download = f"{m['name']}{Path(name).suffix}" if name == 'material.amat' else f"{m['name']}_{name}"
        return send_file(service.materials.store.file(mid, name), as_attachment=True, download_name=download)

    # ----- motor cases -----
    @bp.get(PREFIX + '/machines')
    def machines():
        return no_store(service.motor.machines())

    @bp.post(PREFIX + '/machines/<machine>/template')
    def machine_template(machine):
        data = body()
        return no_store(service.motor.set_template(machine, local_path(data.get('path'), '模板 .aedt '),
                                                   bool(data.get('copy', True))))

    @bp.get(PREFIX + '/cases')
    def cases():
        return no_store(service.motor.list())

    @bp.post(PREFIX + '/cases')
    def case_prepare():
        return no_store(service.motor.prepare(body()))

    @bp.post(PREFIX + '/cases/import')
    def case_import():
        data = body()
        folder = local_path(data.get('folder'), '算例文件夹')
        if not folder.is_dir():
            raise ValueError('文件夹不存在：' + str(folder))
        targets = [folder] if (folder / 'reports' / 'Torque Plots.csv').is_file() else \
            sorted(p for p in folder.iterdir() if (p / 'reports' / 'Torque Plots.csv').is_file())
        if not targets:
            raise ValueError('文件夹中没有含 reports/Torque Plots.csv 的算例')
        pattern = data.get('pattern') or ''
        done, skipped = [], []
        for t in targets:
            if pattern and pattern not in t.name:
                continue
            try:
                done.append(service.motor.import_existing(t)['name'])
            except (ValueError, KeyError, OSError) as exc:
                skipped.append(dict(name=t.name, reason=str(exc)))
        return no_store(dict(imported=done, skipped=skipped))

    @bp.get(PREFIX + '/cases/<cid>')
    def case(cid):
        return no_store(service.motor.case(cid, with_waveform=request.args.get('waveform') == '1'))

    @bp.get(PREFIX + '/cases/<cid>/summary')
    def case_summary(cid):
        return no_store(service.motor.summary(cid, request.args.get('cycles', 'valid')))

    @bp.post(PREFIX + '/cases/<cid>/submit')
    def case_submit(cid):
        return no_store(service.motor.submit(cid))

    @bp.post(PREFIX + '/cases/<cid>/cancel')
    def case_cancel(cid):
        return no_store(service.motor.cancel(cid))

    @bp.post(PREFIX + '/cases/<cid>/clone')
    def case_clone(cid):
        return no_store(service.motor.clone(cid, body().get('name')))

    @bp.get(PREFIX + '/cases/<cid>/files/<path:name>')
    def case_file(cid, name):
        m = service.motor.cases.manifest(cid, verify=False)
        allowed = set(m.get('files', {})) | {'metrics.json', 'run.log', 'worker.log', 'worker_result.json',
                                             'reports/Torque Plots.csv', 'maxwell/CoreLoss.csv', 'insert_bh.csv'}
        if name not in allowed:
            raise ValueError('不提供该文件')
        return send_file(service.motor.cases.file(cid, name), as_attachment=True,
                         download_name=f"{m['name']}_{Path(name).name}")

    @bp.get(PREFIX + '/queue')
    def queue():
        return no_store(service.motor.queue_status())

    @bp.post(PREFIX + '/queue/recover')
    def queue_recover():
        changed = service.motor.recover()
        service.motor.start_queue()
        return no_store(dict(interrupted=changed, queue=service.motor.queue_status()))

    # ----- design studies -----
    @bp.get(PREFIX + '/studies')
    def studies():
        return no_store(service.studies.list())

    @bp.post(PREFIX + '/studies')
    def study_create():
        return no_store(service.studies.create(service.motor, service.evaluator(), body()))

    @bp.get(PREFIX + '/studies/<sid>')
    def study(sid):
        return no_store(service.studies.get(sid))

    def csv_file(name, header, rows):
        """CSV download for people: UTF-8 with BOM, at most three decimals."""
        out = io.StringIO()
        w = csv.writer(out, lineterminator='\n')
        w.writerow(header)
        w.writerows([['' if v is None else round3(v) for v in r] for r in rows])
        return send_file(io.BytesIO(out.getvalue().encode('utf-8-sig')), as_attachment=True, download_name=name, mimetype='text/csv')

    delta_head = [f'd_{k}_pct' for k in METRICS]
    f_head = [f'F_{p}' for p in MOTOR_PREFERENCES]
    values = lambda r, key, names: [(r.get(key) or {}).get(k) for k in names]

    @bp.get(PREFIX + '/studies/<sid>/table.csv')
    def study_csv(sid):
        s = service.studies.get(sid)['study']
        rows = s['candidates'] + s.get('hypothetical', [])
        head = ['name', 'kind', 'B800_RD_T', 'support_distance', 'trusted']
        if 'objective' not in s:  # study saved with the former score S
            old = ['T_avg', 'rms_pct', 'g_T', 'r_T', 'S', 'S_min', 'S_max', 'S_sigma', 'passes']
            return csv_file(sid + '.csv', head + old, [[r.get(k) for k in head + old] for r in rows])
        return csv_file(sid + '.csv', head + list(METRICS) + delta_head + f_head + ['relation', 'passes'],
                        [[r.get(k) for k in head + list(METRICS)] + values(r, 'delta', METRICS) + values(r, 'F', MOTOR_PREFERENCES)
                         + [r.get('relation'), r.get('passes')] for r in rows])

    # ----- texture ranges and one-click comparisons -----
    @bp.get(PREFIX + '/ranges')
    def ranges():
        return no_store(service.ranges.list())

    @bp.post(PREFIX + '/ranges')
    def range_create():
        return no_store(service.recommend_ranges(body()))

    @bp.get(PREFIX + '/ranges/<rid>')
    def range_get(rid):
        return no_store(service.ranges.get(rid))

    @bp.get(PREFIX + '/ranges/<rid>/<table>.csv')
    def range_csv(rid, table):
        r = service.ranges.get(rid)['result']
        if table == 'ranges':
            spans = ('q', 'theta0_deg', 's_deg', 'B800_RD_T', 'dB_T')
            head = ['preference'] + [f'{k}_{e}' for k in spans for e in ('low', 'high')] + ['n', 'nearest_grade', 'nearest_grade_share']
            rows = [[x['label']] + [v for k in spans for v in x[k]] + [x['n'], x['nearest_grade'], x['nearest_grade_share']] for x in r['ranges']]
        elif table == 'front':
            keys = ('B800_RD_T', 'B800_TD_T', 'dB_T', 'support_distance', 'credibility', 'nearest_grade')
            head = list(PARAM_NAMES) + list(keys)
            rows = [[x['texture'][k] for k in PARAM_NAMES] + [x[k] for k in keys] for x in r.get('front', [])]
        else:
            raise ValueError('没有该表格')
        return csv_file(f'{rid}_{table}.csv', head, rows)

    @bp.get(PREFIX + '/compare')
    def comparisons():
        return no_store(service.comparisons.list())

    @bp.post(PREFIX + '/compare/plan')
    def compare_plan():
        return no_store(service.comparisons.plan(body()))

    @bp.post(PREFIX + '/compare')
    def compare_create():
        return no_store(service.comparisons.create(body()))

    @bp.get(PREFIX + '/compare/<cid>')
    def comparison(cid):
        return no_store(service.comparisons.get(cid))

    @bp.get(PREFIX + '/compare/<cid>/table.csv')
    def comparison_csv(cid):
        head = ['group', 'load_A', 'n_cycles', 'B800_RD_T']
        rows = service.comparisons.get(cid)['rows']
        return csv_file(cid + '.csv', head + list(METRICS) + delta_head + f_head + ['relation', 'cases'],
                        [[r.get(k) for k in head + list(METRICS)] + values(r, 'delta', METRICS) + values(r, 'F', MOTOR_PREFERENCES)
                         + [r.get('relation'), ' '.join(r['case_names'])] for r in rows])

    return bp
