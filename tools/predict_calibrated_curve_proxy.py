"""Predict a source-bound engineering curve candidate from a pure JSON Ridge model."""
import argparse,hashlib,json,math
from numbers import Real
from pathlib import Path
import numpy as np

def predict(model,params,allow_extrapolation=False):
 if model['version']!='calibrated_anchor_curve_proxy_json_v1' or set(params)!=set(model['features']):raise ValueError('Model or feature keys do not match')
 if any(isinstance(params[k],(bool,np.bool_)) or not isinstance(params[k],Real) for k in model['features']):raise ValueError('Parameters must be finite numeric values')
 params={k:float(params[k]) for k in model['features']}
 vector=np.array([params[k] for k in model['features']],dtype=float)
 if not np.all(np.isfinite(vector)):raise ValueError('Parameters must be finite numeric values')
 training=np.array(model['training_parameters']);center=training.mean(axis=0);scale=np.ptp(training,axis=0);scale[scale==0]=1
 A=np.vstack([((training-center)/scale).T,np.ones(len(training))]);b=np.r_[(vector-center)/scale,1]
 weights=np.linalg.lstsq(A,b,rcond=None)[0];residual=float(np.max(abs(A@weights-b)))
 inside=bool(residual<=1e-9 and weights.min()>=-1e-9)
 if not inside and not allow_extrapolation:raise ValueError('Requested parameters are outside the joint support of the four training vectors')
 transformed=(vector-np.array(model['feature_mean']))/np.array(model['feature_scale'])
 raw=np.array(model['coefficients'])@transformed+np.array(model['intercept']);H=np.array(model['H_A_per_m']);mu0=4*math.pi*1e-7
 curves={};changes={}
 for direction,values in zip(['RD','TD'],raw.reshape(2,len(H))):
  J=np.maximum.accumulate(np.clip(values-mu0*H,0,mu0*model['Msat_A_per_m_prior']));guarded=mu0*H+J
  if H[0]==0:guarded[0]=0
  curves[direction]=guarded.tolist();changes[direction]=float(np.max(abs(guarded-values)))
 return dict(version='calibrated_curve_proxy_prediction_v1',params=params,H_A_per_m=H.tolist(),B_T=curves,H_axis='physical_A_per_m',
  model_contract_sha256=hashlib.sha256(json.dumps(model,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest(),
  parent_calibration=model['parent_calibration'],parent_report_sha256=model['parent_report_sha256'],
  support=dict(inside_joint_convex_hull=inside,weights=weights.tolist(),normalized_residual=residual),guard_max_change_T=changes,
  diagnostic_only=True,independently_experimentally_validated=False,automatic_deployment=False,new_native_solves=0,
  scope='Computational prediction of calibrated anchor curves; experimental accuracy is a separate validation task')

def main():
 parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--model',type=Path,required=True);parser.add_argument('--params',type=Path,required=True);parser.add_argument('--output',type=Path,required=True);parser.add_argument('--allow-extrapolation',action='store_true');args=parser.parse_args()
 result=predict(json.loads(args.model.read_bytes()),json.loads(args.params.read_bytes()),args.allow_extrapolation)
 with args.output.open('x',encoding='utf8') as stream:json.dump(result,stream,ensure_ascii=False,indent=2,allow_nan=False)
 print(json.dumps(dict(output=str(args.output),support=result['support'],points=len(result['H_A_per_m']))))
if __name__=='__main__':main()
