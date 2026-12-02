/* Signed SI power and exact material/CSV binding; no I/O in the helper. */
const assert=require('node:assert/strict'),Power=require('../static/js/motor_power.js');
const metrics={T_avg_Nm:1.8803492794215666,torque_csv_sha256:'a'.repeat(64)},record={id:'bhexec_aaaaaaaaaaaa',analysis_plan_id:'bhanalysis_bbbbbbbbbbbb',result_available:true,material_name:'WB_material',effective_bank_sha256:'bank',excluded_grades:['B30P105'],measurement_protocol:'cycle',requested_protocol:{speed_rpm:3000},result:{native_configuration_verified:true,native_analyze_succeeded:true,material_name:'WB_material',model_version:'model',metrics}};
const item={result_available:true,execution_id:record.id,records:{execution:{id:record.id},analysis_plan:{id:record.analysis_plan_id}},source:{material_name:record.material_name,effective_bank_sha256:'bank',excluded_grades:['B30P105']},measurement_protocol:'cycle',model_version:'model',metrics};
const before=JSON.stringify({record,item});assert(Math.abs(Power.fromExecution(record).power_W-590.7291482413655)<1e-10);assert.deepEqual(Power.fromBatchItem(item,record),Power.fromExecution(record));
for(const rpm of [undefined,null,0,-1,Infinity,'3000'])assert.equal(Power.fromExecution({...record,requested_protocol:{speed_rpm:rpm}}),null);
for(const avg of [undefined,null,NaN,Infinity,'1'])assert.equal(Power.fromExecution({...record,result:{...record.result,metrics:{...metrics,T_avg_Nm:avg}}}),null);
assert.equal(Power.fromExecution({...record,result:{...record.result,metrics:{...metrics,T_avg_Nm:0}}}).power_W,0);
assert(Power.fromExecution({...record,result:{...record.result,metrics:{...metrics,T_avg_Nm:-1}}}).power_W<0);
for(const changed of [{id:'bhexec_cccccccccccc'},{analysis_plan_id:'other'},{effective_bank_sha256:'different'},{material_name:'other'},{excluded_grades:[]},{measurement_protocol:'other'},{result_available:false},{result:{...record.result,native_configuration_verified:false}},{result:{...record.result,model_version:'other'}},{result:{...record.result,metrics:{...metrics,torque_csv_sha256:'b'.repeat(64)}}},{result:{...record.result,metrics:{...metrics,T_avg_Nm:9}}}])assert.equal(Power.fromBatchItem(item,{...record,...changed}),null);
assert.equal(Power.fromBatchItem({...item,records:{...item.records,execution:{id:'other'}}},record),null);assert.equal(Power.fromExecution(null),null);assert.equal(JSON.stringify({record,item}),before);
assert.equal(Power.fromExecution({result_available:true}),null);assert.equal(Power.fromBatchItem({...item,source:{...item.source,material_name:undefined}},{...record,material_name:undefined,result:{...record.result,material_name:undefined}}),null);
const wave={...metrics,time_ms:[0,8,20,21,24,30.00000000001],torque_Nm:[80,90,-2,2,8,2],
 selected_window_ms:[20,30],n_samples:4,T_avg_Nm:2.5};
const withWave=(fields={})=>({...record,result:{...record.result,metrics:{...wave,...fields}}});
const derived=Power.fromExecutionTimeMean(withWave());
assert(Math.abs(derived.torque_Nm-4.5)<1e-10);
assert(Math.abs(derived.power_W-450*Math.PI)<1e-8);
assert(Power.fromExecutionTimeMean(withWave({torque_Nm:wave.torque_Nm.map(v=>-v)})).power_W<0);
for(const bad of [{n_samples:5},{selected_window_ms:[20.5,30]},{selected_window_ms:[20,31]},
 {time_ms:[0,8,20,20,24,30]},{torque_Nm:[0,0,-2,2,Infinity,2]},{time_ms:null}]){
 assert.equal(Power.fromExecutionTimeMean(withWave(bad)),null);
}
assert.equal(Power.fromExecutionTimeMean(record),null);
assert.deepEqual(wave.time_ms,[0,8,20,21,24,30.00000000001]);
console.log('Motor power UI: verified SI speed, zero/signed values, exact execution/material/protocol/CSV binding and immutable inputs: PASS');
