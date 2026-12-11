"""HTTP routes of the texture/motor co-design page (/codesign, /api/workbench/codesign/*)."""
import io
from pathlib import Path

from flask import Blueprint, jsonify, render_template, request, send_file

PREFIX = '/api/workbench/codesign'
# POSTs allowed in the CPU-only window (no AEDT solve or model training is started by these).
CPU_SAFE = (r'/api/workbench/codesign/(?:evaluate|scan|materials|cases|cases/import|studies|library/import|surrogates/import|setup/import-review)',
            r'/api/workbench/codesign/machines/case[12]/template',
            r'/api/workbench/codesign/surrogates/tsur_[0-9a-f]{12}/activate',
            r'/api/workbench/codesign/cases/tcase_[0-9a-f]{12}/(?:cancel|clone)')
# POSTs that start new native work (refused by the source guard when code changed after start-up).
STARTS = (r'/api/workbench/codesign/cases/tcase_[0-9a-f]{12}/submit', r'/api/workbench/codesign/surrogates/train')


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

    @bp.get(PREFIX + '/studies/<sid>/table.csv')
    def study_csv(sid):
        s = service.studies.get(sid)['study']
        out = io.StringIO()
        out.write('name,kind,B800_RD_T,support_distance,trusted,T_avg_Nm,rms_pct,g_T_pct,r_T_pct,S,S_min,S_max,S_sigma,passes\n')
        for r in s['candidates'] + s.get('hypothetical', []):
            vals = [r.get('name'), r.get('kind'), r.get('B800_RD_T'), r.get('support_distance'), r.get('trusted'),
                    r.get('T_avg'), r.get('rms_pct'), r.get('g_T'), r.get('r_T'), r.get('S'), r.get('S_min'),
                    r.get('S_max'), r.get('S_sigma'), r.get('passes')]
            out.write(','.join('' if v is None else str(v) for v in vals) + '\n')
        data = io.BytesIO(out.getvalue().encode('utf-8-sig'))
        return send_file(data, as_attachment=True, download_name=sid + '.csv', mimetype='text/csv')

    return bp
