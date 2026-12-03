/* Saved plans, native results and existing official references. */
const BHA={generation:0,referenceGeneration:0,plan:null,references:[],selectedExecution:typeof location!=='undefined'?new URLSearchParams(location.search).get('execution'):null};
const bha$=id=>document.getElementById(id);
const bhaText=(tag,text,cls)=>{const node=document.createElement(tag);node.textContent=text;if(cls)node.className=cls;return node};
async function bhaAPI(url,body){const response=await fetch(url,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const data=await response.json();if(!response.ok)throw Error(data.error||'读取失败');return data}
function bhaLossSource(source){
 const origin=source.reference_version==='reviewed_motor_loss_snapshot_v1'?'公开多频实测拟合 · '+(source.coefficient_model==='fixed_classical'?'固定 Kc':'三项非负'):'厂家典型值';
 return `${source.grade} ${origin}，${source.source_frequencies_Hz.join('、')} Hz → ${source.operating_electrical_frequency_Hz} Hz 工程方案`;
}
function bhaRenderPlan(plan){
 BHA.plan=plan;const labels={awaiting_native_material_import:'计划已保存，等待原生材料导入',ready_for_model_preparation:'原生导入通过，可准备分析工程',model_snapshot_ready_not_submitted:'分析工程已复制，执行状态见下方'};
 bha$('planStatus').textContent=plan.id+' · '+(labels[plan.status]||plan.status);const dl=bha$('identity');dl.replaceChildren();
 for(const [label,value] of [['材料',plan.material_name],['导入记录',plan.native_import_id],['训练样品',plan.training_grades.join('、')],['排除样品',plan.excluded_grades.join('、')||'无'],['磁场轴','物理 H / A·m⁻¹，H_scale=1'],['材料求解结果','见下方独立执行任务；既有参考单独显示']])dl.append(bhaText('dt',label),bhaText('dd',value));
 if(plan.catalog_loss)dl.append(bhaText('dt','损耗来源'),bhaText('dd',bhaLossSource(plan.catalog_loss)));
 bha$('prepareModel').disabled=Boolean(BHA.modelPending)||plan.status!=='ready_for_model_preparation';bha$('planBundle').href='/api/workbench/calibrated-motor/analysis-plans/'+plan.id+'/bundle';
 const p=plan.requested_protocol;bha$('protocol').textContent=`计划：${p.speed_rpm} rpm · ${p.cycles}周期 · ${p.source_samples}点${Number.isFinite(p.requested_time_step_s)?' · 时间步 '+(p.requested_time_step_s*1000).toPrecision(4)+' ms':''} · 取${p.selected_window_ms.join('–')} ms。实际配置应用与求解状态见独立执行记录。${p.solver_settings?.SmoothBHCurve?' 本计划为独立B-H平滑诊断，原材料节点保留，内部插值不同。':''}`;
 bha$('provenance').textContent=JSON.stringify({parent_bank_sha256:plan.parent_bank_sha256,effective_bank_sha256:plan.effective_bank_sha256,measurement_protocol:plan.measurement_protocol,requested_protocol:plan.requested_protocol,result_available:plan.result_available,efficiency_enabled:plan.efficiency_enabled,optimization_ranking_enabled:plan.optimization_ranking_enabled,input_hashes:plan.input_hashes,loss_model:plan.catalog_loss},null,2);
}
async function bhaLoadPlan(){const generation=++BHA.generation;bha$('planError').textContent='';try{const plan=await bhaAPI('/api/workbench/calibrated-motor/analysis-plans/'+document.body.dataset.artifact);if(generation===BHA.generation){bhaRenderPlan(plan);bhaLoadExecutions()}}catch(error){if(generation===BHA.generation){bha$('planError').textContent=error.message;bha$('prepareModel').disabled=true;bha$('prepareExecution').disabled=true}}}
async function bhaPrepareModel(){
 if(BHA.modelPending||BHA.plan?.status!=='ready_for_model_preparation')return;const id=BHA.plan.id;BHA.modelPending=true;bha$('prepareModel').disabled=true;bha$('planError').textContent='';
 try{await bhaAPI('/api/workbench/calibrated-motor/analysis-plans/'+id+'/prepare-model',{});await bhaLoadPlan()}
 catch(error){bha$('planError').textContent='工程准备结果未确认：'+error.message+'；请刷新原计划，不自动重试。'}
 finally{BHA.modelPending=false;bha$('prepareModel').disabled=BHA.plan?.status!=='ready_for_model_preparation'}
}
function bhaPlot(metrics,elementId='torque',valueKey='torque_Nm'){
 const svg=bha$(elementId);svg.replaceChildren();svg.setAttribute('viewBox','0 0 900 300');
 const t=metrics.time_ms,y=metrics[valueKey],x0=Math.min(...t),x1=Math.max(...t),lo=Math.min(0,...y),hi=Math.max(...y,lo+.01);
 const x=v=>60+810*(v-x0)/(x1-x0||1),yy=v=>250-215*(v-lo)/(hi-lo);
 const add=(tag,attrs,text)=>{const node=document.createElementNS('http://www.w3.org/2000/svg',tag);Object.entries(attrs).forEach(([key,value])=>node.setAttribute(key,value));if(text!==undefined)node.textContent=text;svg.append(node)};
 add('rect',{x:x(metrics.selected_window_ms[0]),y:25,width:x(metrics.selected_window_ms[1])-x(metrics.selected_window_ms[0]),height:225,fill:'#edf2f7'});
 add('path',{d:'M60 25V250H870',stroke:'#64748b',fill:'none'});
 if(elementId==='repeatTorque')add('line',{x1:60,x2:870,y1:yy(0),y2:yy(0),stroke:'#64748b','stroke-dasharray':'4 4'});
 for(const v of [lo,(lo+hi)/2,hi])add('text',{x:5,y:yy(v)+4,'font-size':12},v.toFixed(3));
 for(const v of [x0,(x0+x1)/2,x1])add('text',{x:x(v),y:272,'font-size':12,'text-anchor':'middle'},v.toFixed(2)+' ms');
 add('polyline',{points:t.map((v,i)=>`${x(v)},${yy(y[i])}`).join(' '),stroke:'#2466ad','stroke-width':2,fill:'none'});
 for(let i=0;i<t.length;i++)add('circle',{cx:x(t[i]),cy:yy(y[i]),r:2,fill:'#2466ad'});
}
function bhaRenderReference(record){
 const m=record.metrics;bha$('referenceStatus').textContent=`既有参考：${record.dataset} / ${record.case} / ${record.material} · ${record.model_version} · ${m.measurement_protocol}。不是当前校准材料结果。`;
 const out=bha$('metrics');out.replaceChildren();for(const [label,value,suffix] of [['平均转矩',m.T_avg_Nm,'N·m'],['最低转矩',m.T_min_Nm,'N·m'],['最高转矩',m.T_max_Nm,'N·m'],['转矩脉动',m.K_T_ripple_pct,'%']]){const cell=document.createElement('div');cell.append(bhaText('span',label),bhaText('strong',value===null?'—':value.toFixed(6)),bhaText('small',suffix));out.append(cell)}
 bha$('rawCSV').hidden=false;bha$('rawCSV').href=record.torque_csv_url;bhaPlot(m);
}
async function bhaLoadReference(){const generation=++BHA.referenceGeneration,selected=BHA.references[Number(bha$('reference').value)];if(!selected)return;bha$('referenceError').textContent='';bha$('metrics').replaceChildren();bha$('torque').replaceChildren();bha$('rawCSV').hidden=true;
 try{const record=await bhaAPI('/api/workbench/calibrated-motor/torque-reference/'+selected.dataset+'/'+selected.case);if(generation===BHA.referenceGeneration)bhaRenderReference(record)}catch(error){if(generation===BHA.referenceGeneration)bha$('referenceError').textContent=error.message}
}
async function bhaCatalog(){try{const data=await bhaAPI('/api/workbench/waveforms/catalog');const select=bha$('reference');select.replaceChildren();BHA.references=[];for(const d of data.datasets)for(const c of d.cases)if(c.available){const option=bhaText('option',d.id+' / '+c.id+' / '+c.material);option.value=String(BHA.references.length);select.append(option);BHA.references.push({dataset:d.id,case:c.id})}if(BHA.references.length)bhaLoadReference();else bha$('referenceStatus').textContent='当前没有可读取的完整官方CSV。'}catch(error){bha$('referenceError').textContent=error.message}}
function bhaExecutionControls(){
 bha$('prepareExecution').disabled=!BHA.executionReadable||BHA.executionBusy||BHA.plan?.status!=='model_snapshot_ready_not_submitted';
 for(const button of BHA.executionStartButtons||[])button.disabled=!BHA.executionAllowed||Boolean(BHA.executionBusy);
}
async function bhaExecutionAction(url,body){
 if(BHA.executionBusy||!BHA.executionReadable)return;
 const base='/api/workbench/calibrated-motor/executions',preparing=url===base,match=url.match(/\/executions\/(bhexec_[0-9a-f]{12})\/start$/),id=match?.[1];
 if(preparing){if(BHA.plan?.status!=='model_snapshot_ready_not_submitted'||body.analysis_plan!==document.body.dataset.artifact)return}
 else if(!id||!BHA.executionAllowed||!BHA.executionRows?.some(r=>r.id===id&&r.status==='prepared'))return;
 BHA.executionBusy=true;bhaExecutionControls();bha$('executionError').textContent='';
 try{const result=await bhaAPI(url,body);if(preparing?result.analysis_plan_id!==body.analysis_plan||!/^bhexec_[0-9a-f]{12}$/.test(result.id):result.id!==id)throw Error('返回执行记录身份与请求不符');await bhaLoadExecutions()}
 catch(error){BHA.executionReadable=false;BHA.executionAllowed=false;bha$('executionError').textContent='操作结果未确认：'+error.message+'；请刷新原记录，不自动重试。'}
 finally{BHA.executionBusy=false;bhaExecutionControls()}
}
function bhaPower(record){
 return typeof MotorPower==='object'?MotorPower.fromExecution(record):null;
}
function bhaRecordURL(id){
 const plan=document.body.dataset.artifact;if(!/^bhanalysis_[a-f0-9]{12}$/.test(plan)||!/^bhexec_[a-f0-9]{12}$/.test(id))return null;
 const query=new URLSearchParams(typeof location!=='undefined'?location.search:'');query.set('execution',id);
 return '/calibrated-motor/analysis/'+plan+'?'+query+(typeof location!=='undefined'?location.hash||'':'');
}
function bhaRenderLosses(record){
 const saved=record.result,loss=saved.loss_estimate_metrics,panel=bha$('lossPanel');
 panel.hidden=!loss;if(!loss)return;
 const source=saved.catalog_loss,stats=bha$('lossMetrics');stats.replaceChildren();
 if(bha$('lossTitle'))bha$('lossTitle').textContent=source.reference_version==='reviewed_motor_loss_snapshot_v1'?'公开实测系数电机方案':'厂家目录铁损工程估计';
 bha$('lossScope').textContent=bhaLossSource(source)+'。下列均值按 0–10 ms 原始点作时间积分。';
 const entries=[['总铁损',loss.time_weighted_mean_W.CoreLoss],['绞线铜损',loss.time_weighted_mean_W.StrandedLoss],['实体损耗',loss.time_weighted_mean_W.SolidLoss]];
 const breakdown=loss.core_loss_breakdown;
 if(breakdown?.closure_passed)entries.push(['48 插片铁损',breakdown.insert_mean_W]);
 for(const [label,value] of entries){const cell=document.createElement('div');cell.append(bhaText('span',label),bhaText('strong',value.toFixed(4)),bhaText('small','W'));stats.append(cell)}
 bha$('lossObjectStatus').textContent=breakdown?.closure_passed?'逐对象铁损与总铁损逐点核对通过。':breakdown?'逐对象合计与总铁损存在差异，原始 CSV 可下载。':'本案提供总损耗 CSV，逐对象数据见执行记录。';
 bhaPlot({time_ms:loss.time_ms,core_loss_W:loss.traces_W.CoreLoss,selected_window_ms:[0,10]},'lossCurve','core_loss_W');
 const links=bha$('lossLinks');links.replaceChildren();
 for(const path of Object.keys(loss.csv_hashes)){const link=bhaText('a',path.includes('by Object')?'逐对象铁损原 CSV':'损耗原 CSV');link.href='/api/workbench/calibrated-motor/executions/'+record.id+'/files/'+path;links.append(link)}
}
function bhaActual(record){
 const signature=JSON.stringify([record.id,record.result,record.requested_protocol]);BHA.selectedExecution=record.id;
 const fixedURL=bhaRecordURL(record.id);if(fixedURL&&typeof history!=='undefined')history.replaceState(null,'',fixedURL);
 bhaRepeatOptions(record);
 if(BHA.actualExecution===record.id&&BHA.actualSignature===signature)return;BHA.actualSignature=signature;
 BHA.actualExecution=record.id;BHA.reviewGeneration=(BHA.reviewGeneration||0)+1;bha$('savedReviewPanel').hidden=true;
 const saved=record.result,m=saved.metrics;bha$('actualPanel').hidden=false;bha$('actualStatus').textContent=`${record.id} / ${saved.material_name} · ${saved.model_version} · ${saved.measurement_protocol}`+(m.torque_numerical_acceptance===false?' · 原数值判据未通过（原值保留）':'');
 const out=bha$('actualMetrics');out.replaceChildren();for(const [label,key,suffix] of [['原平均转矩','T_avg_Nm','N·m · 采样点算术均值'],['最低转矩','T_min_Nm','N·m'],['最高转矩','T_max_Nm','N·m'],['转矩脉动','K_T_ripple_pct','%']]){const cell=document.createElement('div');const value=m[key];cell.append(bhaText('span',label),bhaText('strong',value===null?'—':value.toFixed(6)),bhaText('small',suffix));out.append(cell)}
 const integrated=typeof MotorPower==='object'&&typeof MotorPower.fromExecutionTimeMean==='function'?
  MotorPower.fromExecutionTimeMean(record):null;
 if(integrated){
  const cell=document.createElement('div');
  cell.append(bhaText('span','时间积分平均转矩'),bhaText('strong',integrated.torque_Nm.toFixed(6)),bhaText('small','N·m · '+m.selected_window_ms.join('–')+' ms'));
  out.append(cell);
 }
 const power=integrated||bhaPower(record),cell=document.createElement('div');
 const basis=integrated?'时间积分':'算术均值';
 cell.append(bhaText('span','电磁机械功率'),bhaText('strong',power?power.power_W.toFixed(3):'—'),
  bhaText('small',power?'W · '+basis+' · '+power.speed_rpm+' r/min':'W · 保存工况待核对'));
 out.append(cell);
 const stability=m.periodic_torque_stability;
 if(stability?.thresholds){
  const checks=[
   {label:'第 2、3 周期均值差',value:stability.relative_mean_torque_change,limit:stability.thresholds.mean_torque_relative,scale:100,unit:'%',precision:3},
   {label:'最大逐相位转矩差',value:stability.max_phase_torque_delta_Nm,limit:stability.thresholds.phase_torque_Nm,scale:1,unit:'N·m',precision:6}
  ];
  for(const {label,value,limit,scale,unit,precision} of checks){
   if(!Number.isFinite(value)||!Number.isFinite(limit))continue;
   const check=document.createElement('div');
   const status=value<=limit?'通过':'未通过';
   const detail=unit+' · 上限 '+limit*scale+' '+unit+' · '+status;
   check.append(bhaText('span',label),bhaText('strong',(value*scale).toFixed(precision)),bhaText('small',detail,status==='未通过'?'error':undefined));
   out.append(check);
  }
 }
 bhaPlot(m,'actualTorque');bhaRenderLosses(record);const links=bha$('actualLinks');links.replaceChildren();
 for(const [label,path] of [['原转矩CSV','case/reports/Torque Plots.csv'],['转矩汇总CSV','summary.csv'],['结果JSON','result.json']]){const link=bhaText('a',label);link.href='/api/workbench/calibrated-motor/executions/'+record.id+'/files/'+path;links.append(link)}
 if(saved.constitutive_model==='scalar_direction_equivalent_v1')for(const [label,path] of [['实际求解材料AMAT','actual_material.amat'],['实际B-H节点CSV','actual_material_BH.csv'],['实际材料来源JSON','actual_material.metadata.json']]){const link=bhaText('a',label);link.href='/api/workbench/calibrated-motor/executions/'+record.id+'/files/'+path;links.append(link)}
 if(record.catalog_loss){const link=bhaText('a','与其他损耗方案对照');link.href='/motor-loss-scenarios?candidate='+record.id;links.append(link)}
 if(record.catalog_loss){const link=bhaText('a','同场损耗系数对照');link.href='/motor-loss-basis?source='+record.id;links.append(link)}
 const review=bhaText('button','查看异常与求解记录');review.onclick=()=>bhaLoadReview(record.id);links.append(review);
 const markdown=bhaText('a','下载检查摘要');markdown.href='/api/workbench/calibrated-motor/executions/'+record.id+'/review.md';links.append(markdown);
 if(fixedURL){const permalink=bhaText('a','本条结果链接');permalink.href=fixedURL;links.append(permalink)}
}
function bhaResetRepeat(){
 BHA.repeatGeneration=(BHA.repeatGeneration||0)+1;
 bha$('repeatStatus').textContent='';
 bha$('repeatError').textContent='';
 bha$('repeatResults').hidden=true;
 bha$('repeatDownload').removeAttribute('href');
}
function bhaRepeatOptions(record){
 const options=(BHA.executionRows||[]).filter(row=>row.result_available&&row.id!==record.id&&row.analysis_plan_id===record.analysis_plan_id);
 const key=JSON.stringify([record,...options].map(row=>[row.id,row.result.metrics.torque_csv_sha256]));
 if(key===BHA.repeatOptionsKey)return;
 BHA.repeatOptionsKey=key;
 bhaResetRepeat();
 bha$('repeatPanel').hidden=!options.length;
 const select=bha$('repeatExecution');
 select.replaceChildren();
 for(const row of options){
  const option=bhaText('option',row.id);
  option.value=row.id;
  select.append(option);
 }
}
async function bhaLoadRepeat(){
 const baseline=BHA.actualExecution,repeat=bha$('repeatExecution').value;
 if(!/^bhexec_[a-f0-9]{12}$/.test(baseline)||!/^bhexec_[a-f0-9]{12}$/.test(repeat)||baseline===repeat)return;
 bhaResetRepeat();
 const generation=BHA.repeatGeneration;
 const url='/api/workbench/calibrated-motor/executions/'+baseline+'/compare/'+repeat;
 bha$('repeatStatus').textContent='正在读取两条官方转矩原表…';
 try{
  const report=await bhaAPI(url);
  if(generation!==BHA.repeatGeneration||baseline!==BHA.actualExecution)return;
  if(report.baseline.id!==baseline||report.repeat.id!==repeat)throw Error('返回的执行标识与选择不符');
  const times=report.time_ms,start=times[0],stop=times[times.length-1];
  const version=report.producer_hashes_equal?'两次执行的程序哈希一致。':'两次执行的程序哈希有差异，详见下载。';
  const late=report.repeat.status==='completed_after_budget'?' 对照执行超过预算完成。':'';
  const screen=report.repeat.original_screen_passed===false?' 对照执行的原数值判据未通过。':'';
  bha$('repeatStatus').textContent=`${repeat} 减 ${baseline}，${report.samples} 点，${start}–${stop} ms。${version}${late}${screen}`;
  const out=bha$('repeatMetrics');
  out.replaceChildren();
  for(const [label,value,note] of [
   ['最大绝对差',report.max_abs_difference_Nm,'N·m · '+report.time_of_max_abs_difference_ms+' ms'],
   ['时间加权均值差',report.time_weighted_mean_difference_Nm,'N·m'],
   ['时间加权 RMS 差',report.time_weighted_rms_difference_Nm,'N·m']
  ]){
   const cell=document.createElement('div');
   cell.append(bhaText('span',label),bhaText('strong',value.toPrecision(6)),bhaText('small',note));
   out.append(cell);
  }
  bhaPlot({time_ms:times,torque_Nm:report.difference_Nm,selected_window_ms:[start,stop]},'repeatTorque');
  bha$('repeatDownload').href=url+'/bundle';
  bha$('repeatResults').hidden=false;
 }catch(error){
  if(generation===BHA.repeatGeneration&&baseline===BHA.actualExecution){
   bha$('repeatStatus').textContent='';
   bha$('repeatError').textContent=error.message;
  }
 }
}
async function bhaLoadReview(execution){
 const generation=BHA.reviewGeneration=(BHA.reviewGeneration||0)+1;bha$('savedReviewPanel').hidden=false;bha$('savedReviewError').textContent='';bha$('savedReviewStatus').textContent='正在读取已保存结果…';bha$('savedReviewPoints').replaceChildren();bha$('savedReviewSettings').textContent='';
 try{
  const report=await bhaAPI('/api/workbench/calibrated-motor/executions/'+execution+'/review');
  if(generation!==BHA.reviewGeneration||execution!==BHA.actualExecution)return;
  bha$('savedReviewStatus').textContent=report.torque_numerical_acceptance===false?'原数值判据未通过：'+report.findings.join('；'):'原转矩判据通过。检查仅使用保存结果，不启动求解。';
  for(const p of report.nonpositive_points){const n=p.native_profile_row;const row=bhaText('p',`${p.time_ms.toFixed(6)} ms：${p.torque_Nm.toFixed(6)} N·m`+(p.within_metric_window?'（在指标窗口内）':'（在指标窗口外）')+`；前一点 ${p.previous?p.previous.torque_Nm.toFixed(6):'—'} / 后一点 ${p.next?p.next.torque_Nm.toFixed(6):'—'} N·m。`+(n?` 原profile残差字段 ${n.final_residual_raw??'—'}，矩阵调用数 ${n.matrix_calls??'—'}。`:' 未绑定唯一profile。'),'error');bha$('savedReviewPoints').append(row)}
  if(!report.nonpositive_points.length)bha$('savedReviewPoints').append(bhaText('p','未发现非正转矩点。'));
  bha$('savedReviewPoints').append(bhaText('p','原始点全部保留，不删点或重算；本检查未确定异常根因。Final Residual按原字段记录，Matrix Calls是矩阵调用数，不能据此直接判断非线性迭代是否达到上限。','muted'));
  bha$('savedReviewSettings').textContent=JSON.stringify({saved_setup:report.saved_setup,saved_report_expressions:report.saved_report_expressions,warnings:report.warnings,nonlinear_convergence_certified:report.nonlinear_convergence_certified,source_hashes:report.source_hashes},null,2);
 }catch(error){if(generation===BHA.reviewGeneration&&execution===BHA.actualExecution){bha$('savedReviewStatus').textContent='检查暂不可读取；原曲线和下载仍可使用。';bha$('savedReviewError').textContent=error.message}}
}
function bhaExecutionFailure(record){
 const failure=record.failure_detail;
 if(record.status!=='failed'||!failure||!bhaRecordURL(record.id))return null;
 const details=bhaText('details','','execution-failure');
 details.open=BHA.selectedExecution===record.id;
 details.append(bhaText('summary','查看本条原生失败记录'));
 if(Number.isFinite(failure.reported_step_ms)){
  details.append(bhaText('p','原生消息所报时刻 '+failure.reported_step_ms+' ms。','muted'));
 }
 for(const message of failure.native_messages||[])details.append(bhaText('pre',message));
 const download=bhaText('a','下载原始失败记录');
 download.href='/api/workbench/calibrated-motor/executions/'+record.id+'/failure';
 details.append(download);
 return details;
}
async function bhaLoadExecutions(){
 const generation=BHA.executionGeneration=(BHA.executionGeneration||0)+1;if(BHA.executionTimer)clearTimeout(BHA.executionTimer);
 BHA.executionReadable=false;BHA.executionAllowed=false;bhaExecutionControls();bha$('executionError').textContent='';
 const url='/api/workbench/calibrated-motor/executions?analysis_plan='+encodeURIComponent(document.body.dataset.artifact);
 const results=await Promise.allSettled([bhaAPI(url),bhaAPI('/api/workbench/resources')]);if(generation!==BHA.executionGeneration)return;
 const [rowsResult,resourceResult]=results;
 if(rowsResult.status!=='fulfilled'){bha$('executionError').textContent=rowsResult.reason.message;return}
 const canStart=resourceResult.status==='fulfilled'&&!resourceResult.value.cpu_only&&resourceResult.value.native_submission_allowed!==false;
 if(resourceResult.status!=='fulfilled')bha$('executionError').textContent='执行资源状态暂不可读；任务仍可查看。';
 if(resourceResult.status==='fulfilled'&&resourceResult.value.source_restart_required)bha$('executionError').textContent='源码已更新，请重新运行启动器打开匹配版本；现有结果仍可查看。';
 const rows=rowsResult.value.filter(r=>r.analysis_plan_id===document.body.dataset.artifact||r.status==='invalid'),out=bha$('executions');out.replaceChildren();BHA.executionRows=rows;BHA.executionReadable=true;BHA.executionAllowed=canStart;BHA.executionStartButtons=[];
 bhaExecutionControls();
 const labels={prepared:'已冻结，尚未执行',prepared_source_changed:'执行程序已更新，保留此记录',starting:'正在启动',running:'正在分析',completed:'官方结果已整理',completed_after_budget:'超预算完成，需检查',validated_not_solved:'原生预检通过 · 0 次求解',failed:'失败，现场保留',needs_attention:'需检查现场，不自动重试',invalid:'文件核验失败'};
 for(const r of rows){const row=document.createElement('p');row.append(bhaText('span',r.id+' · '+(labels[r.status]||r.status)+(r.phase?' · '+r.phase:'')+' '));if(r.error)row.append(bhaText('span',r.error,'error'));if(Number.isInteger(r.budget?.wall_seconds)&&r.budget.wall_seconds>0)row.append(bhaText('span',` 单案预算 ${r.budget.wall_seconds} 秒${!r.preflight_only&&Number.isInteger(r.requested_protocol?.source_samples)?' · '+r.requested_protocol.source_samples+'个官方点':''} `,'muted'));
 if(r.status==='prepared'){const start=bhaText('button',r.preflight_only?'运行原生预检':r.catalog_loss?'执行一次损耗工程方案':'执行一次转矩分析');start.disabled=!canStart||Boolean(BHA.executionBusy);BHA.executionStartButtons.push(start);start.onclick=()=>bhaExecutionAction('/api/workbench/calibrated-motor/executions/'+r.id+'/start',{});row.append(start)}
 if(r.status!=='invalid'){const pack=bhaText('a','下载执行包');pack.href='/api/workbench/calibrated-motor/executions/'+r.id+'/bundle';row.append(pack)}
 const recordURL=bhaRecordURL(r.id);if(recordURL){const fixed=bhaText('a','本条记录链接');fixed.href=recordURL;row.append(fixed)}
 if(r.result_available){const view=bhaText('button',r.catalog_loss?'查看转矩与损耗':'查看本材料转矩');view.onclick=()=>bhaActual(r);row.append(view)}
 out.append(row);const failure=bhaExecutionFailure(r);if(failure)out.append(failure)}
 if(!rows.length)out.append(bhaText('p','当前计划没有执行任务；需先完成原生材料导入与分析工程准备。','muted'));
 const completedRows=rows.filter(r=>r.result_available),available=BHA.selectedExecution?completedRows.find(r=>r.id===BHA.selectedExecution):completedRows[0];
 if(!available&&BHA.actualExecution){BHA.repeatOptionsKey=null;bhaResetRepeat()}
 if(available){bha$('planNotice').textContent=available.result.metrics.torque_numerical_acceptance===false?'本材料任务已完成，但原转矩数值判据未通过。原曲线完整保留，效率和最终排名保持禁用。':available.catalog_loss?'本案已保存官方转矩与损耗工程方案结果。':'本材料已有独立执行任务的官方转矩结果。仅整理转矩，效率和最终优化排名保持禁用。';bhaActual(available)}
 else{BHA.actualExecution=null;BHA.actualSignature=null;BHA.reviewGeneration=(BHA.reviewGeneration||0)+1;bha$('savedReviewPanel').hidden=true;bha$('actualPanel').hidden=true;bha$('planNotice').textContent=BHA.selectedExecution?'所选执行 '+BHA.selectedExecution+' 暂无可读结果；保留选择，请刷新或从执行记录选择其他结果。':rows.some(r=>r.status==='starting'||r.status==='running')?'本材料的独立转矩任务正在执行，请查看下方状态；效率和最终排名保持禁用。':rows.some(r=>r.status==='prepared')?'本材料的转矩任务已准备，等待手动开始；当前尚无可用转矩结果。':rows.some(r=>r.status==='failed'||r.status==='needs_attention')?'本材料暂无可用转矩结果；请检查下方失败或待处理记录，现场保留，不自动重试。':'当前校准材料尚无可用电机转矩结果。完成原生导入和分析工程准备后，可手动执行；本页不自动启动求解。'}
 if(rows.some(r=>r.id===BHA.selectedExecution&&r.status==='failed'&&r.failure_detail)){
  bha$('planNotice').textContent='所选执行 '+BHA.selectedExecution+' 已失败。原生消息和原始文件在下方对应记录。';
 }
 if(rows.some(r=>r.status==='starting'||r.status==='running'))BHA.executionTimer=setTimeout(bhaLoadExecutions,3000);
}
if(typeof document!=='undefined'){bha$('refreshPlan').onclick=bhaLoadPlan;bha$('prepareModel').onclick=bhaPrepareModel;bha$('loadReference').onclick=bhaLoadReference;bha$('reference').onchange=bhaLoadReference;
 bha$('repeatCompare').onclick=bhaLoadRepeat;bha$('repeatExecution').onchange=bhaResetRepeat;
 bha$('prepareExecution').onclick=()=>bhaExecutionAction('/api/workbench/calibrated-motor/executions',{analysis_plan:document.body.dataset.artifact});bha$('refreshExecutions').onclick=bhaLoadExecutions;bhaLoadPlan();bhaCatalog()}
