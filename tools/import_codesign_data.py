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
    root = a.root or os.environ.get('GO_STEEL_THESIS_ROOT') or (PROJECT.parent if PROJECT.name == 'magsim' else PROJECT)
    storage = a.storage or os.environ.get('MAGSIM_WORKBENCH_DIR') or PROJECT / 'data' / 'workbench'
    from modules.codesign_service import CodesignService
    from modules.codesign_setup import import_review
    svc = CodesignService(PROJECT, root, storage)
    print('存储目录', svc.base)
    rows = import_review(svc, a.review, a.library, a.surrogate, a.case2_template, a.case1_template, a.cases,
                         check=not a.skip_check, progress=lambda step, text: print('  …', text, flush=True))
    labels = dict(imported='已导入', exists='已存在', missing='未找到')
    for r in rows:
        print(f"[{labels.get(r['status'], r['status'])}] {r['text']}")
        for s in r.get('skipped', []):
            print('  跳过', s['name'], '：', s['reason'])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
