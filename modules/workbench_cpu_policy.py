"""CPU-only local workbench mode; read routes and explicit analysis are allowed."""
import re
from flask import request,jsonify


ANALYSIS_POSTS = frozenset((
    '/api/workbench/system-data/packages', '/api/workbench/optimization/sensitivity',
    '/external-bh-validation', '/measured-loop-loss', '/frequency-loss-validation', '/frequency-loss-validation/loops',
    '/measured-loop-workbook',
))


from modules.codesign_routes import CPU_SAFE as CODESIGN_CPU_SAFE


def install_cpu_policy(app):
    @app.before_request
    def cpu_only_submissions():
        if request.method == 'POST' and request.path in ANALYSIS_POSTS:
            return None
        if request.method not in ('GET','HEAD','OPTIONS'):
            path=request.path
            safe=request.method=='POST' and (path in ('/api/workbench/native-material-runs','/api/workbench/native-pairs','/api/workbench/calibrated-motor/batches','/api/workbench/material-motor/prepare-or-reuse','/api/workbench/calibrated-motor/executions','/api/workbench/calibrated-motor/analysis-plans','/api/workbench/calibrated-motor/native-imports','/api/workbench/calibrated-motor','/api/workbench/calibrate','/api/workbench/motor/jobs','/api/workbench/motor/archive/export','/api/workbench/optimization/analyze','/api/workbench/optimization/plans','/api/workbench/waveforms/compare','/api/workbench/waveforms/export')
                or re.fullmatch(r'/external-bh-validation/pack_[0-9a-f]{16}/candidate',path)
                or re.fullmatch(r'/api/workbench/native-material-runs/nativerun_[0-9a-f]{12}/(?:pause|reconcile)',path)
                or re.fullmatch(r'/api/workbench/calibrated-motor/batches/bhbatch_[0-9a-f]{12}/pause',path)
                or re.fullmatch(r'/api/workbench/calibrated-motor/analysis-plans/bhanalysis_[0-9a-f]{12}/prepare-model',path)
                or re.fullmatch(r'/api/workbench/optimization/plans/plan_[0-9a-f]{12}/refresh',path)
                or re.fullmatch(r'/api/workbench/optimization/plans/plan_[0-9a-f]{12}/result-package',path)
                or re.fullmatch(r'/api/workbench/optimization/sensitivity/csens_[0-9a-f]{12}/applications',path)
                or re.fullmatch(r'/api/workbench/optimization/study-applications/sapply_[0-9a-f]{16}/scan-plan',path)
                or re.fullmatch(r'/api/workbench/calibrations/cal_[0-9a-f]{12}/predict(?:-excluded)?',path)
                or re.fullmatch(r'/api/workbench/motor/jobs/scan_[0-9a-f]{12}/export',path)
                or any(re.fullmatch(pattern,path) for pattern in CODESIGN_CPU_SAFE))
            if not safe:
                return jsonify(error='当前窗口为 CPU 分析模式；校准、准备和整理可用，求解与训练请从普通模式工作台提交'),423
