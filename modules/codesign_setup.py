"""One-step import of the thesis co-design data (library, XGBoost model, case-2 template, solved cases).

Used by the page ("模型与数据 → 一键导入论文数据", runs in a background thread with progress) and by
tools/import_codesign_data.py. Sources are only read; every item is copied into the platform storage.
Already imported items are reported as such, so the import can be repeated safely.
"""
import os
import threading
import traceback
from pathlib import Path

from modules.codesign_store import utc_now


def review_items(review):
    """Thesis review-folder layout → default source of each item."""
    r = Path(review)
    return dict(library=r / '补算' / 'A1_晶粒响应库' / 'library.npz',
                surrogate=r / '补算' / 'A3_XGBoost' / 'a3_xgb_full.json',
                case2_template=r / 'maxwell_runs' / 'motor2' / 'M2_SynRRotor_probe.aedt',
                cases=r / 'maxwell_runs' / 'cases')


def review_candidates(root, configured=None):
    """Likely review folders on this machine, best first (only existing ones)."""
    root = Path(root)
    found, seen = [], set()
    for c in (configured, os.environ.get('MAGSIM_CODESIGN_REVIEW'), root.parent / 'go-steel-claude-review' / 'review',
              root / 'review', root.parent / 'review'):
        if not c:
            continue
        p = Path(c)
        key = str(p).lower()
        if key in seen:
            continue
        seen.add(key)
        if (p / 'maxwell_runs').is_dir() or (p / '补算').is_dir():
            found.append(str(p))
    return found


def case_folders(path):
    path = Path(path)
    if (path / 'reports' / 'Torque Plots.csv').is_file():
        return [path]
    if not path.is_dir():
        return []
    return sorted(p for p in path.iterdir() if (p / 'reports' / 'Torque Plots.csv').is_file())


def import_review(svc, review=None, library=None, surrogate=None, case2_template=None, case1_template=None, cases=None,
                  check=True, progress=lambda step, text: None):
    """Import what is found; returns one result row per item: dict(item, status, text[, id])."""
    if review:
        d = review_items(review)
        library, surrogate = library or d['library'], surrogate or d['surrogate']
        case2_template, cases = case2_template or d['case2_template'], cases or d['cases']
    rows = []

    def row(item, status, text, **extra):
        rows.append(dict(item=item, status=status, text=text, **extra))
        progress(item, text)

    if library:
        library = Path(library)
        if library.is_file():
            progress('library', '导入晶粒响应库…')
            before = (svc.config().get('library') or {}).get('sha256')
            info = svc.import_library(library)
            row('library', 'exists' if before == info['sha256'] else 'imported',
                f"晶粒响应库 SHA {info['sha256'][:12]}" + ('（已存在）' if before == info['sha256'] else ''))
        else:
            row('library', 'missing', f'未找到 {library}')
    if surrogate:
        surrogate = Path(surrogate)
        if surrogate.is_file():
            known = [s for s in svc.surrogate_list() if s.get('source') == str(surrogate)]
            if known:
                row('surrogate', 'exists', f"快速预测器已存在（{known[0]['id']}）", id=known[0]['id'])
            else:
                progress('surrogate', '导入 XGBoost 模型并与精确生成器核对（约 1 分钟）…')
                m = svc.import_surrogate(surrogate, 'thesis A3 a3_xgb_full', check=check)
                c = m.get('check_against_generator')
                row('surrogate', 'imported', f"快速预测器 {m['id']}" +
                    (f"，核对 RMSE {c['rmse16_T'] * 1000:.2f} mT，最大 {c['max_abs_T'] * 1000:.2f} mT" if c else ''), id=m['id'])
        else:
            row('surrogate', 'missing', f'未找到 {surrogate}')
    for machine, path in (('case2', case2_template), ('case1', case1_template)):
        if not path:
            continue
        path = Path(path)
        if path.is_file():
            current = next((m for m in svc.motor.machines() if m['id'] == machine), {})
            if current.get('template_available') and current.get('template_source') == str(path):
                row(machine + '_template', 'exists', f'{machine} 模板已登记')
            else:
                progress(machine + '_template', f'登记 {machine} 模板（复制一份）…')
                m = svc.motor.set_template(machine, path, copy=True)
                row(machine + '_template', 'imported', f"{machine} 模板已登记：{m['template_path']}")
        else:
            row(machine + '_template', 'missing', f'未找到 {path}')
    if cases:
        folders = case_folders(cases)
        if not folders:
            row('cases', 'missing', f'{cases} 中没有含 reports/Torque Plots.csv 的算例')
        else:
            known = {svc.motor.cases.manifest(i, verify=False).get('name') for i in svc.motor.cases.ids()}
            ok = old = 0
            skipped = []
            for k, f in enumerate(folders):
                if f.name in known:
                    old += 1
                    continue
                progress('cases', f'导入 Maxwell 算例 {k + 1}/{len(folders)}：{f.name}')
                try:
                    svc.motor.import_existing(f)
                    ok += 1
                except (ValueError, KeyError, OSError) as exc:
                    skipped.append(dict(name=f.name, reason=str(exc)))
            row('cases', 'imported' if ok else 'exists', f'Maxwell 算例：新导入 {ok} 个，已存在 {old} 个，跳过 {len(skipped)} 个',
                imported=ok, existing=old, skipped=skipped)
    if review:
        svc._set_config(review_folder=str(review))
    return rows


class SetupJob:
    """Runs import_review in a background thread; one job at a time per service."""

    def __init__(self, svc):
        self.svc, self.lock = svc, threading.Lock()
        self.state = dict(status='idle')

    def start(self, review, check=True):
        review = Path(str(review).strip().strip('"'))
        if not review.is_dir():
            raise ValueError('文件夹不存在：' + str(review))
        if not any(p.exists() for p in review_items(review).values()):
            raise ValueError('该文件夹中没有找到论文数据（补算\\A1_晶粒响应库、补算\\A3_XGBoost、maxwell_runs）')
        with self.lock:
            if self.state.get('status') == 'running':
                raise ValueError('已有一个导入在进行')
            self.state = dict(status='running', review=str(review), started_utc=utc_now(), step='', text='开始…', rows=[])
        threading.Thread(target=self._run, args=(review, check), daemon=True).start()
        return self.status()

    def _run(self, review, check):
        def progress(step, text):
            with self.lock:
                self.state.update(step=step, text=text)
        try:
            rows = import_review(self.svc, review, check=check, progress=progress)
            with self.lock:
                self.state.update(status='done', rows=rows, text='完成', finished_utc=utc_now())
        except Exception as exc:  # reported on the page; the import itself is idempotent
            with self.lock:
                self.state.update(status='failed', error=str(exc), trace=traceback.format_exc()[-2000:], finished_utc=utc_now())

    def status(self):
        with self.lock:
            return dict(self.state)
