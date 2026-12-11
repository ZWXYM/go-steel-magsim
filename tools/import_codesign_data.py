"""One-off import of the thesis co-design data into the platform storage (sources are only read).

Typical use on the thesis workstation (from the magsim folder; the platform Python is
..\\.runtime\\magsim\\Scripts\\python.exe, or .venv\\Scripts\\python.exe in a stand-alone copy):

  ..\\.runtime\\magsim\\Scripts\\python -X utf8 tools\\import_codesign_data.py ^
      --review D:\\Project\\go-steel-claude-review\\review

which, with the thesis folder layout, imports
  - the grain-response library   review\\补算\\A1_晶粒响应库\\library.npz
  - the thesis XGBoost model      review\\补算\\A3_XGBoost\\a3_xgb_full.json (checked against the generator)
  - the case-2 template           review\\maxwell_runs\\motor2\\M2_SynRRotor_probe.aedt (a private copy)
  - every solved Maxwell case     review\\maxwell_runs\\cases\\*  (CSV results only, no .aedt copied)

Each item can also be given explicitly (--library, --surrogate, --case2-template, --cases).
Storage defaults to the platform's (MAGSIM_WORKBENCH_DIR or <magsim>/data/workbench).
"""
import argparse
import os
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--review', type=Path, help='thesis review folder (fills the defaults below)')
    ap.add_argument('--library', type=Path)
    ap.add_argument('--surrogate', type=Path)
    ap.add_argument('--case2-template', type=Path)
    ap.add_argument('--case1-template', type=Path, help='only if the default thesis template is not used')
    ap.add_argument('--cases', type=Path, help='maxwell_runs\\cases folder or one case folder')
    ap.add_argument('--storage', type=Path)
    ap.add_argument('--root', type=Path)
    ap.add_argument('--skip-check', action='store_true', help='do not check an imported model against the generator')
    a = ap.parse_args()
    if a.review:
        r = a.review
        a.library = a.library or r / '补算' / 'A1_晶粒响应库' / 'library.npz'
        a.surrogate = a.surrogate or r / '补算' / 'A3_XGBoost' / 'a3_xgb_full.json'
        a.case2_template = a.case2_template or r / 'maxwell_runs' / 'motor2' / 'M2_SynRRotor_probe.aedt'
        a.cases = a.cases or r / 'maxwell_runs' / 'cases'
    root = a.root or os.environ.get('GO_STEEL_THESIS_ROOT') or (PROJECT.parent if PROJECT.name == 'magsim' else PROJECT)
    storage = a.storage or os.environ.get('MAGSIM_WORKBENCH_DIR') or PROJECT / 'data' / 'workbench'
    from modules.codesign_service import CodesignService
    svc = CodesignService(PROJECT, root, storage)
    print('存储目录', svc.base)
    if a.library:
        if a.library.is_file():
            info = svc.import_library(a.library)
            print('晶粒响应库：已导入', info['path'], info['sha256'][:12])
        else:
            print('晶粒响应库：未找到', a.library)
    if a.surrogate:
        if a.surrogate.is_file():
            known = [s for s in svc.surrogate_list() if s.get('source') == str(a.surrogate)]
            if known:
                print('快速预测器：已存在', known[0]['id'])
            else:
                m = svc.import_surrogate(a.surrogate, 'thesis A3 a3_xgb_full', check=not a.skip_check)
                c = m.get('check_against_generator')
                print('快速预测器：已导入', m['id'], '' if not c else f"核对 RMSE {c['rmse16_T']:.5f} T，最大 {c['max_abs_T']:.4f} T")
        else:
            print('快速预测器：未找到', a.surrogate)
    for machine, path in (('case2', a.case2_template), ('case1', a.case1_template)):
        if path:
            if path.is_file():
                m = svc.motor.set_template(machine, path, copy=True)
                print(f'{machine} 模板：已登记', m['template_path'])
            else:
                print(f'{machine} 模板：未找到', path)
    if a.cases:
        folders = [a.cases] if (a.cases / 'reports' / 'Torque Plots.csv').is_file() else \
            sorted(p for p in a.cases.iterdir() if (p / 'reports' / 'Torque Plots.csv').is_file()) if a.cases.is_dir() else []
        ok = skipped = 0
        for f in folders:
            try:
                svc.motor.import_existing(f)
                ok += 1
            except (ValueError, KeyError, OSError) as exc:
                skipped += 1
                print('  跳过', f.name, '：', exc)
        print(f'Maxwell 算例：导入 {ok} 个，跳过 {skipped} 个')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
