"""Train the texture -> B-H XGBoost fast predictor for a co-design surrogate record.

Started by the platform (modules/codesign_service.py) with the platform's own Python:
  python tools/codesign_train_worker.py --record-dir <storage>/codesign/surrogates/tsur_xxx --project <magsim>
Reads config.json, writes model.ubj, dataset.npz, summary.json, check.json and done.json.
"""
import argparse
import json
import sys
import time
from pathlib import Path


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--record-dir', type=Path, required=True)
    ap.add_argument('--project', type=Path, required=True)
    ap.add_argument('--reference-root', type=Path, help='folder with calibration/pilot_20261003_n8 (default: --project)')
    a = ap.parse_args()
    sys.path.insert(0, str(a.project.resolve()))
    from modules.codesign_library import GrainLibrary
    from modules.codesign_model import ReferenceSet
    from modules.codesign_surrogate import DEFAULT_TRAINING, check_against_generator, train

    folder = a.record_dir.resolve()
    cfg = json.loads((folder / 'config.json').read_text(encoding='utf-8'))
    log = lambda msg: print(time.strftime('%H:%M:%S ') + msg, flush=True)
    log('读取晶粒响应库 ' + cfg['library_path'])
    library = GrainLibrary(cfg['library_path'])
    if library.sha256 != cfg['library_sha256']:
        raise SystemExit('晶粒响应库哈希与任务配置不符')
    reference = ReferenceSet.load(a.reference_root or a.project)
    if reference.sha256 != cfg['reference_sha256']:
        raise SystemExit('参考曲线哈希与任务配置不符')
    train_cfg = {k: cfg[k] for k in DEFAULT_TRAINING}
    summary = train(reference, library, train_cfg, folder, log)
    log('测试集 RMSE {:.5f} T，R2 {:.5f}'.format(summary['test_all']['rmse16_T'], summary['test_all']['R2']))
    log('与精确生成器在 40 个新织构上核对')
    check = check_against_generator(folder / 'model.ubj', reference, library)
    (folder / 'check.json').write_text(json.dumps(check, ensure_ascii=False, indent=1), encoding='utf-8')
    log('核对 RMSE {:.5f} T，最大误差 {:.4f} T'.format(check['rmse16_T'], check['max_abs_T']))
    (folder / 'done.json').write_text(json.dumps(dict(ok=True, utc=time.time())), encoding='utf-8')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
