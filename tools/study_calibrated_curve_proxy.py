"""Small, frozen, nested material-exclusion study of calibrated-curve emulation."""
import os
for name in ['OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS']:os.environ[name]='1'
from pathlib import Path
import argparse,csv,io,json,math,re,sys,time,hashlib,warnings
import numpy as np
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import Ridge
from sklearn.dummy import DummyRegressor
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import RBF,Matern
import sklearn,joblib
from scipy.optimize import linprog
PROJECT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(PROJECT))
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--storage',type=Path,required=True)
parser.add_argument('--calibration',required=True)
parser.add_argument('--output',type=Path,required=True)
args=parser.parse_args()
if not re.fullmatch(r'cal_[a-f0-9]{12}',args.calibration):raise ValueError('Invalid saved calibration ID')
HERE=args.output.resolve();HERE.mkdir(parents=True,exist_ok=False)
from modules.material_calibration import guard_B
from modules.system_data import json_bytes,csv_bytes,sha256,workpack_bytes,WorkpackStore
SOURCE=args.storage.resolve()/'calibration'/args.calibration
report=json.loads((SOURCE/'report.json').read_bytes());bank=json.loads((SOURCE/'bank.json').read_bytes())
GRADES=report['selected_grades']
if len(GRADES)!=4 or len(set(GRADES))!=4:raise ValueError('This frozen small-cohort protocol requires exactly four distinct materials')
FEATURES=['f_Goss','theta_0_deg','halfwidth_deg','Si_content'];METHODS=['mean_control','ridge_0p1','RBF_fixed','Matern25_fixed']
protocol=dict(version='calibrated_anchor_curve_proxy_20261201_v1',source_calibration=report['id'],source_report_sha256=sha256((SOURCE/'report.json').read_bytes()),
 source_bank_sha256=report['bank_sha256'],label='known-material V2 corrected curves; computational surrogate targets, not independent experimental measurements',
 source_independence_check='each known fitted curve has weight one on its own material and zero on all other material references',
 methods=METHODS,features=FEATURES,outer_split='leave_one_entire_grade_out',inner_split='leave_one_training_grade_out; fit scaler on training rows only',
 selection_loss='mean direction-wise node RMSE on H>=100 A/m against the calibrated label',
 output_guard='existing monotone intrinsic J and Msat prior; same physical H, no axis rescaling',materials=4,curve_targets=52,
 kernel_optimizer=None,kernel_length_scale=1.0,GPR_alpha=1e-4,ridge_alpha=.1,
 source_native_quality='unchanged; no formal strict-training quality promotion',automatic_deployment=False,
 budget=dict(max_wall_seconds=120,max_cpu_threads=1,new_native_solves=0,new_GPU_jobs=0),
 limitations=['four nominal/estimated parameter vectors with coupled texture descriptors','whole-grade folds are not a new independently measured specimen cohort','legacy 24-row model metrics are a different label contract and are not a directly comparable test'])
with (HERE/'protocol.json').open('xb') as f:f.write(json_bytes(protocol))
(HERE/'source_report.json').write_bytes((SOURCE/'report.json').read_bytes());(HERE/'source_bank.json').write_bytes((SOURCE/'bank.json').read_bytes())
bykey={(row['grade'],row['direction']):row for row in report['comparisons']}
H=np.array(bykey[(GRADES[0],'RD')]['H']);mask=H>=100
for grade in GRADES:
 for direction in ['RD','TD']:
  row=bykey[(grade,direction)];assert row['H']==H.tolist()
  assert row['fit_weights']=={name:float(name==grade) for name in GRADES}
  if not np.allclose(guard_B(H,row['reference_B'])[0],row['corrected_B'],rtol=1e-12,atol=1e-12):
   raise ValueError('Known-material proxy labels must depend only on their own guarded reference')
X=np.array([[next(s for s in bank['training_samples'] if s['grade']==g)['params'][f] for f in FEATURES] for g in GRADES])
Y=np.array([np.concatenate([bykey[(g,d)]['corrected_B'] for d in ['RD','TD']]) for g in GRADES])
reference=np.array([np.concatenate([bykey[(g,d)]['reference_B'] for d in ['RD','TD']]) for g in GRADES])
started=time.monotonic();fits=0

def model(name):
 if name=='mean_control':return DummyRegressor(strategy='mean')
 if name=='ridge_0p1':base=Ridge(alpha=.1)
 elif name=='RBF_fixed':base=GaussianProcessRegressor(kernel=RBF(1.,length_scale_bounds='fixed'),alpha=1e-4,optimizer=None,normalize_y=True,random_state=20261201)
 elif name=='Matern25_fixed':base=GaussianProcessRegressor(kernel=Matern(1.,length_scale_bounds='fixed',nu=2.5),alpha=1e-4,optimizer=None,normalize_y=True,random_state=20261201)
 else:raise ValueError(name)
 return make_pipeline(StandardScaler(),base)

def predict(name,train,test):
 global fits
 assert not set(train)&set(test)
 if time.monotonic()-started>120:raise TimeoutError('Frozen proxy study reached 120-second budget')
 estimator=model(name);estimator.fit(X[train],Y[train]);raw=estimator.predict(X[test]);fits+=1
 guarded=[]
 for curve in raw:
  guarded.append(np.concatenate([guard_B(H,segment)[0] for segment in curve.reshape(2,len(H))]))
 return np.array(guarded)

def direction_metrics(actual,target):
 a=actual.reshape(2,len(H));b=target.reshape(2,len(H))
 return [dict(direction=d,rmse_T=float(np.sqrt(np.mean((a[i,mask]-b[i,mask])**2))),mae_T=float(np.mean(abs(a[i,mask]-b[i,mask]))),
 B800_error_T=float(np.interp(800,H,a[i]-b[i])),B1000_error_T=float(np.interp(1000,H,a[i]-b[i]))) for i,d in enumerate(['RD','TD'])]

def score(actual,target):return float(np.mean([r['rmse_T'] for r in direction_metrics(actual,target)]))

def inside(point,train):
 coordinates=X[train];scale=np.ptp(coordinates,axis=0);scale[scale==0]=1
 origin=coordinates.mean(axis=0);a=(coordinates-origin)/scale;b=(point-origin)/scale
 fit=linprog(np.zeros(len(train)),A_eq=np.vstack([a.T,np.ones(len(train))]),b_eq=np.r_[b,1],bounds=[(0,None)]*len(train),method='highs')
 return bool(fit.success)

folds=[];all_metrics=[];selected_metrics=[];curves=[]
for held in range(4):
 train=[i for i in range(4) if i!=held];inner=[]
 for method in METHODS:
  errors=[]
  for inner_held in train:
   inner_train=[i for i in train if i!=inner_held];out=predict(method,inner_train,[inner_held])[0]
   errors.append(dict(heldout=GRADES[inner_held],training=[GRADES[i] for i in inner_train],rmse_T=score(out,Y[inner_held])))
  inner.append(dict(method=method,mean_rmse_T=math.fsum(r['rmse_T'] for r in errors)/len(errors),folds=errors))
 selected=min(inner,key=lambda r:(r['mean_rmse_T'],METHODS.index(r['method'])))['method']
 outside=not inside(X[held],train)
 for method in METHODS:
  out=predict(method,train,[held])[0]
  for row in direction_metrics(out,Y[held]):
   item=dict(heldout=GRADES[held],method=method,selected_by_inner=method==selected,outside_training_convex_hull=outside,target='calibrated_label',**row)
   all_metrics.append(item)
   if method==selected:selected_metrics.append(item)
  if method==selected:
   ref_error=direction_metrics(out,reference[held])
   for d,direction in enumerate(['RD','TD']):
    for j,h in enumerate(H):curves.append(dict(heldout=GRADES[held],direction=direction,H_A_per_m=float(h),surrogate_B_T=float(out.reshape(2,len(H))[d,j]),
      calibrated_label_B_T=float(Y[held].reshape(2,len(H))[d,j]),processed_reference_B_T=float(reference[held].reshape(2,len(H))[d,j]),
      selected_method=selected,outside_training_convex_hull=outside))
   folds.append(dict(heldout=GRADES[held],training=[GRADES[i] for i in train],selection=inner,selected=selected,
    outer_target_used_for_selection=False,outside_training_convex_hull=outside,selected_error_vs_processed_reference=ref_error))
summary=[]
for method in METHODS:
 rows=[r for r in all_metrics if r['method']==method]
 summary.append(dict(method=method,mean_rmse_T=math.fsum(r['rmse_T'] for r in rows)/8,max_abs_B800_error_T=max(abs(r['B800_error_T']) for r in rows),
 cases=8,materials=4,statistic='fixed-method grade exclusion; not method-selected on each outer target'))
summary.append(dict(method='nested_selected',mean_rmse_T=math.fsum(r['rmse_T'] for r in selected_metrics)/8,
 max_abs_B800_error_T=max(abs(r['B800_error_T']) for r in selected_metrics),cases=8,materials=4,statistic='inner-selected whole-grade exclusion'))
deploy=min(summary[:-1],key=lambda r:(r['mean_rmse_T'],METHODS.index(r['method'])))['method']
final=model(deploy);final.fit(X,Y);fits+=1;joblib.dump(final,HERE/'calibrated_curve_proxy.joblib')
json_model_available=deploy=='ridge_0p1'
if json_model_available:
 scaler=final.named_steps['standardscaler'];regressor=final.named_steps['ridge']
 portable=dict(version='calibrated_anchor_curve_proxy_json_v1',features=FEATURES,
  H_A_per_m=H.tolist(),feature_mean=scaler.mean_.tolist(),feature_scale=scaler.scale_.tolist(),
  coefficients=regressor.coef_.tolist(),intercept=regressor.intercept_.tolist(),
  training_parameters=X.tolist(),Msat_A_per_m_prior=1.56e6,parent_calibration=report['id'],
  parent_report_sha256=protocol['source_report_sha256'],method=deploy,diagnostic_only=True,
  automatic_deployment=False,independently_experimentally_validated=False)
 (HERE/'proxy_model.json').write_bytes(json_bytes(portable))
center=X.mean(axis=0);assert inside(center,list(range(4)))
raw=final.predict(center[None])[0]
demo={direction:guard_B(H,part)[0].tolist() for direction,part in zip(['RD','TD'],raw.reshape(2,len(H)))}
result=dict(version=protocol['version'],source_calibration=report['id'],source_report_sha256=protocol['source_report_sha256'],
 materials=GRADES,feature_names=FEATURES,feature_matrix=X.tolist(),feature_centered_rank=int(np.linalg.matrix_rank(X-X.mean(axis=0))),
 H_A_per_m=H.tolist(),node_metric_min_H_A_per_m=100,summary=summary,outer_folds=folds,
 deployment_model=deploy,portable_json_model_available=json_model_available,
 deployment_selection='all-four leave-one-grade-out fixed-method comparison, separated from nested reported metrics',
 model_sha256=sha256((HERE/'calibrated_curve_proxy.joblib').read_bytes()),fitted_model_count=fits,elapsed_s=time.monotonic()-started,
 mean_parameter_prediction=dict(params=dict(zip(FEATURES,map(float,center))),inside_training_convex_hull=True,curves=demo),
 automatic_deployment=False,strict_training_eligible_promoted=False,new_native_solves=0,new_measurements=0,
 validation_scope='Computational emulation of known calibrated labels; independent experimental performance remains governed by the separate external curve comparisons')
(HERE/'results.json').write_bytes(json_bytes(result));(HERE/'material_holdout_metrics.csv').write_bytes(csv_bytes(all_metrics));(HERE/'nested_holdout_curves.csv').write_bytes(csv_bytes(curves));(HERE/'summary.csv').write_bytes(csv_bytes(summary))
print(json.dumps(dict(methods=summary,nested_choices={r['heldout']:r['selected'] for r in folds},deployment=deploy,fits=fits,seconds=result['elapsed_s'],source_label_weight_checks=8),ensure_ascii=False,indent=2))
