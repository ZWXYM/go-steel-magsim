/* Saved calibrated-material batches; polling never starts or retries a task. */
const MBB={catalog:[],selected:new Set(),record:null,loading:false,actionPending:false,preparePending:false,viewRevision:0,observedView:null,selectionCalibration:null,catalogGeneration:0,generation:0,historyGeneration:0,timer:null,plotBatch:null,plotMode:'all',plotSelected:new Set()};
let mbPowerGeneration=0;const mbPowerCache=new Map();
const mbComparison={batch:null,signature:null,generation:0,pending:false,data:null};
const mbCatalogLossProtocol='v8_2_cycle1_RD_equivalent_intrinsic_fine100_catalog_loss_v1';
const mb$=id=>document.getElementById(id),mbText=(tag,text)=>{const n=document.createElement(tag);n.textContent=text;return n};
const mbLabels={prepared:'计划已准备，尚未开始',prepared_source_changed:'准备后程序已更新，请保留旧计划',starting:'正在启动串行控制',running:'正在串行推进',completed:'批量已完成',completed_with_failures:'批量结束，包含失败或跳过项',needs_attention:'需要检查后显式接续',failed:'失败，现场保留',paused:'已暂停，阶段与结果保留'};
const mbItemLabels={pending:'待执行',importing:'导入与预检',preparing_model:'准备分析工程',analyzing:'转矩分析',completed:'新增结果已完成',reused_result:'复用已有结果',failed:'失败，现场保留',blocked:'原记录需检查'};
const mbProtocolLabels={v8_2_cycle1:'RD/TD张量 · 1周期',periodic_cycle3_v1:'RD/TD张量 · 3周期',v8_2_cycle1_smooth_bh_v1:'RD/TD张量 · 1周期平滑对照',v8_2_cycle1_RD_equivalent_v1:'RD等效/Normal · 1周期',v8_2_cycle1_TD_equivalent_v1:'TD等效/Normal · 1周期',v8_2_cycle1_RD_equivalent_stable_v1:'RD等效/Normal · 1周期平滑与迭代对照',v8_2_cycle1_RD_equivalent_intrinsic_v1:'RD等效/Intrinsic · 1周期平滑与迭代对照',v8_2_cycle1_RD_equivalent_intrinsic_nosmooth_v1:'RD等效/Intrinsic · 1周期不平滑与迭代对照',v8_2_cycle3_RD_equivalent_intrinsic_fine100_v1:'RD等效/Intrinsic · 三周期301点 · 周期性对照',v8_2_cycle1_RD_equivalent_intrinsic_fine100_v1:'RD等效/Intrinsic · 101点 / 0.1ms'};
mbProtocolLabels[mbCatalogLossProtocol]='RD等效 · 101点厂家目录铁损估计';
async function mbAPI(url,body){const response=await fetch(url,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const data=await response.json();if(!response.ok)throw Error(data.error||'请求失败');return data}
function mbEntries(options={}){
 const calibration=mb$('batchCalibration').value,previous=options.preserve===true&&MBB.selectionCalibration===calibration?new Set(MBB.selected):new Set();
 MBB.selectionCalibration=calibration;MBB.selected.clear();const out=mb$('batchMaterials');out.replaceChildren();const record=MBB.catalog.find(r=>r.id===calibration);
 const catalog=mb$('batchProtocol').value===mbCatalogLossProtocol;
 for(const entry of record?.entries||[]){if(catalog&&entry.kind!=='fit')continue;
 const label=mbText('label','');label.className='choice';const input=document.createElement('input');input.type='checkbox';input.value=entry.key;input.disabled=!entry.available;
 input.checked=entry.available&&previous.has(entry.key);if(input.checked)MBB.selected.add(entry.key);
 const text=mbText('span',({fit:'标定',holdout:'整牌号留出',prediction:'保存的预测'}[entry.kind]||entry.kind)+' · '+entry.label);text.append(mbText('small',entry.available?(entry.excluded_grades.length?'排除 '+entry.excluded_grades.join('、'):'使用全库校准'):entry.reason));input.onchange=()=>{if(input.checked)MBB.selected.add(entry.key);else MBB.selected.delete(entry.key);mbSelection()};label.append(input,text);out.append(label)}mbSelection();
}
function mbSelection(){mb$('batchSelectionStatus').textContent=`已选择 ${MBB.selected.size} 种材料；准备仅生成或复用任务，实际分析需单独开始。`}
function mbSelectFits(clear=false){MBB.selected.clear();for(const input of mb$('batchMaterials').querySelectorAll('input')){input.checked=!clear&&!input.disabled&&input.value.startsWith('fit:');if(input.checked)MBB.selected.add(input.value)}mbSelection()}
async function mbCatalog(){
 const generation=++MBB.catalogGeneration;mb$('batchCatalogRefresh').disabled=true;mb$('batchPrepareError').textContent='';
 try{const data=await mbAPI('/api/workbench/material-inputs');if(generation!==MBB.catalogGeneration)return;MBB.catalog=data.records;const select=mb$('batchCalibration'),old=select.value;select.replaceChildren();for(const r of data.records){const o=mbText('option',r.id);o.value=r.id;select.append(o)}if(data.records.some(r=>r.id===old))select.value=old;mbEntries({preserve:true});if(MBB.record)mbRender(MBB.record,MBB.canStart)}
 catch(error){if(generation===MBB.catalogGeneration)mb$('batchPrepareError').textContent=error.message}
 finally{if(generation===MBB.catalogGeneration)mb$('batchCatalogRefresh').disabled=false}
}
function mbRecipe(){const calibration=mb$('batchCalibration').value;return {materials:[...MBB.selected].map(key=>({calibration,key})),cores:Number(mb$('batchCores').value),measurement_protocol:mb$('batchProtocol').value}}
function mbPreparedMatches(data,recipe){return /^bhbatch_[a-f0-9]{12}$/.test(data?.id)&&data.cores===recipe.cores&&data.measurement_protocol===recipe.measurement_protocol&&Array.isArray(data.items)&&JSON.stringify(data.items.map(item=>({calibration:item.selection?.calibration,key:item.selection?.key})))===JSON.stringify(recipe.materials)}
function mbPrepareNotice(message,id){const out=mb$('batchPrepareStatus');out.replaceChildren();out.textContent=message;if(/^bhbatch_[a-f0-9]{12}$/.test(id)){const link=mbText('a','打开已保存计划 '+id);link.href='/calibrated-motor/batches?batch='+id;out.append(link)}}
async function mbPrepare(){
 const button=mb$('batchPrepare');if(button.disabled||MBB.preparePending)return;MBB.preparePending=true;button.disabled=true;mb$('batchPrepareError').textContent='';mbPrepareNotice('');
 const recipe=mbRecipe(),view=mb$('batchHistory').value,revision=MBB.viewRevision;
 const current=()=>revision===MBB.viewRevision&&view===mb$('batchHistory').value&&JSON.stringify(recipe)===JSON.stringify(mbRecipe());
 try{if(!recipe.materials.length||recipe.materials.length>8)throw Error('请选择1–8种材料');
 mbPrepareNotice('正在核对已提交的 '+recipe.materials.length+' 种材料并准备或查找保存计划，请稍候。下方仍显示此前查看的批量；本次准备操作不会启动求解。');
 const data=await mbAPI('/api/workbench/calibrated-motor/batches',recipe);
 if(!mbPreparedMatches(data,recipe))throw Error('准备响应与提交的材料或协议不一致，请检查保存清单；不会自动重试。');
 if(!current()){mbPrepareNotice('先前提交的计划已保存，当前选择和结果视图保持。 ',data.id);return}
 const opened=await mbHistory(data.id,current);
 mbPrepareNotice(opened?(MBB.record?.status==='prepared'?'计划已准备，尚未开始原生分析。 ':'已重开保存批量，当前状态见结果区；本次操作未启动求解。 '):'先前提交的计划已保存，可按需重开。 ',data.id);
 }catch(error){if(current())mb$('batchPrepareError').textContent=error.message;else mbPrepareNotice('先前请求未确认：'+error.message+'；当前选择保持，请先检查保存清单。')}
 finally{MBB.preparePending=false;button.disabled=false}
}
function mbName(item){const entry=MBB.catalog.find(r=>r.id===item.selection?.calibration)?.entries.find(e=>e.key===item.selection?.key);return entry?.available?entry.label:item.source.material_name}
function mbCounts(record){const results=record.items.filter(r=>r.result_available);return {reused:results.filter(r=>r.status==='reused_result').length,passed:results.filter(r=>r.metrics?.torque_numerical_acceptance===true).length,bad:results.filter(r=>r.metrics?.torque_numerical_acceptance===false).length,unknown:results.filter(r=>![true,false].includes(r.metrics?.torque_numerical_acceptance)).length}}
function mbWaveforms(record){return record.items.filter(r=>r.result_available&&Array.isArray(r.metrics?.time_ms)&&r.metrics.time_ms.length&&r.metrics.time_ms.length===r.metrics.torque_Nm?.length)}
function mbPlotSelection(record){
 const available=mbWaveforms(record);
 if(MBB.plotBatch!==record.id){MBB.plotBatch=record.id;MBB.plotMode='all';MBB.plotSelected.clear();
  const query=typeof location!=='undefined'?new URLSearchParams(location.search):null,choice=query?.get('batch')===record.id?query.get('plot'):null;
  if(['accepted','none'].includes(choice))MBB.plotMode=choice;
  else if(choice&&choice!=='all'){const ids=choice.split(',');if(ids.every(id=>record.items.some(r=>r.id===id))){MBB.plotMode='manual';MBB.plotSelected=new Set(ids)}}
 }
 if(MBB.plotMode==='all')MBB.plotSelected=new Set(available.map(r=>r.id));
 else if(MBB.plotMode==='accepted')MBB.plotSelected=new Set(available.filter(r=>r.metrics.torque_numerical_acceptance===true).map(r=>r.id));
 else if(MBB.plotMode==='none')MBB.plotSelected.clear();
 return available;
}
function mbPlotURL(record){if(typeof history==='undefined'||typeof location==='undefined')return;const query=new URLSearchParams();query.set('batch',record.id);
 const baseline=mbComparison.batch===record.id?mb$('batchBaseline').value:'',valid=record.items.some(i=>i.id===baseline&&i.result_available);
 if(valid)query.set('baseline',baseline);
 if(MBB.plotMode!=='all')query.set('plot',MBB.plotMode==='manual'?[...MBB.plotSelected].join(','):MBB.plotMode);
 const url=location.pathname+'?'+query.toString();history.replaceState(null,'',url);
 const link=mb$('batchComparisonLink');link.hidden=!valid;link.href=valid?url:'';
}
function mbPlotMode(mode){if(!MBB.record)return;MBB.plotMode=mode;mbPlot(MBB.record)}
function mbButtons(){
 const r=MBB.record,bound=r&&r.id===mb$('batchHistory').value&&!MBB.loading&&!MBB.actionPending;
 mb$('batchCompareRead').disabled=!!(MBB.loading||!r||r.id!==mb$('batchHistory').value||mbComparison.pending||!mb$('batchBaseline').value);
 mb$('batchStart').disabled=!(bound&&MBB.canStart&&r.status==='prepared'&&r.dispatch_compatible);
 mb$('batchResume').disabled=!(bound&&MBB.canStart&&['paused','needs_attention'].includes(r.status)&&r.dispatch_compatible);
 mb$('batchPause').disabled=!(bound&&['prepared','starting','running'].includes(r.status)&&!r.pause_requested);
 const settle=mb$('batchSettle');if(settle){settle.hidden=r?.interruption_recovery_available!==true;settle.disabled=!(bound&&r.interruption_recovery_available===true)}
}
function mbReset(message){
 ++mbPowerGeneration;
 mbComparisonReset();
 MBB.record=null;MBB.canStart=false;MBB.loading=false;MBB.plotBatch=null;mbButtons();
 mb$('batchStatus').textContent=message;mb$('batchBudget').textContent='';mb$('batchTotals').textContent='';mb$('batchRows').replaceChildren();
 mb$('batchBundle').hidden=true;mb$('batchBundle').href='';const windowLink=mb$('batchWindowLink');if(windowLink){windowLink.hidden=true;windowLink.href=''}mb$('batchPlotPanel').hidden=true;
 mb$('batchWaveforms').replaceChildren();mb$('batchPlotLegend').replaceChildren();mb$('batchPlotChoices').replaceChildren();
}
function mbRender(record,canStart){
 const powerGeneration=++mbPowerGeneration;
 MBB.canStart=canStart;
 const counts=mbCounts(record);MBB.record=record;mb$('batchStatus').textContent=record.id+' · '+(mbLabels[record.status]||record.status)+(counts.bad?' · 含数值异常':'')+' · 本批保存协议：'+(mbProtocolLabels[record.measurement_protocol]||record.measurement_protocol||'未记录')+'。上方选项用于准备新计划。';
 const b=record.budget;mb$('batchBudget').textContent=`最多新增 ${b.max_new_imports} 次材料导入、${b.max_new_motor_solves} 次电机分析；${b.cores}核 / ${b.gpus} GPU。每次导入${b.per_import_seconds}秒、每次电机${b.per_motor_seconds}秒；已有结果直接复用。`;
 mb$('batchError').textContent=record.error||'';mbButtons();
 mb$('batchBundle').hidden=false;mb$('batchBundle').href='/api/workbench/calibrated-motor/batches/'+record.id+'/bundle';
 const windowLink=mb$('batchWindowLink');if(windowLink){windowLink.href='/calibrated-motor/torque-windows?batch='+encodeURIComponent(record.id);windowLink.hidden=!record.items.some(row=>row.result_available)}
 mb$('batchTotals').textContent=`${record.totals.materials}种材料 · 可读取实际转矩 ${record.totals.actual_torque_results}项 · 本批新增完成 ${record.totals.new_completed_motor_solves}项 · 复用 ${counts.reused}项 · 原数值判据：通过 ${counts.passed}项 / 未通过 ${counts.bad}项 / 未报告 ${counts.unknown}项`+(record.pause_requested?(record.status==='paused'?' · 已暂停，可显式接续':' · 已请求暂停，等待当前阶段结束'):'');
 const rows=mb$('batchRows');rows.replaceChildren();const number=v=>v===null||v===undefined?'—':Number(v).toFixed(6);
 const catalog=record.measurement_protocol===mbCatalogLossProtocol;
 if(mb$('batchCatalogLossHeader'))mb$('batchCatalogLossHeader').hidden=!catalog;
 if(mb$('batchCatalogLossDeltaHeader'))mb$('batchCatalogLossDeltaHeader').hidden=!catalog;
 for(const item of record.items){const row=document.createElement('tr'),name=document.createElement('td'),m=item.result_available?item.metrics||{}:{};name.append(mbText('strong',mbName(item)),mbText('small',' · '+item.selection.key));
 name.append(mbText('p','排除：'+(item.source.excluded_grades.join('、')||'无')));const link=mbText('a','查看独立分析与原始结果');link.href=item.analysis_url;
 if(/^\/calibrated-motor\/analysis\/bhanalysis_[a-f0-9]{12}$/.test(item.analysis_url)&&/^bhexec_[a-f0-9]{12}$/.test(item.execution_id))link.href+='?execution='+encodeURIComponent(item.execution_id);name.append(link);
 const bad=item.result_available&&m.torque_numerical_acceptance===false,quality=mbText('td',!item.result_available?'尚无结果':bad?'数值异常 · 原值保留':m.torque_numerical_acceptance===true?'通过原判据':'未报告');if(bad)quality.className='error';
 const phase=mbText('td',mbItemLabels[item.status]||item.status);
 const power=mbText('td','—');power.className='derivedPower';row.append(name,phase,quality,mbText('td',number(m.T_avg_Nm)),power);
 if(catalog)row.append(mbText('td',number(item.catalog_loss_summary?.time_weighted_mean_W?.CoreLoss)));
 row.append(mbText('td',number(m.T_min_Nm)+' / '+number(m.T_max_Nm)),mbText('td',number(m.K_T_ripple_pct)),mbText('td',item.error||item.execution_id||'尚无实际转矩结果'));rows.append(row);mbLoadPower(item,power,record.id,powerGeneration)}
 mbComparisonSetup(record);mbPlot(record);
}
function mbComparisonReset(){
 ++mbComparison.generation;mbComparison.pending=false;mbComparison.data=null;mbComparison.batch=null;mbComparison.signature=null;
 const panel=mb$('batchComparePanel');if(!panel)return;panel.hidden=true;mb$('batchBaseline').replaceChildren();mbComparisonClear();
 mb$('batchComparisonLink').hidden=true;mb$('batchComparisonLink').href='';
}
function mbComparisonClear(){
 ++mbComparison.generation;mbComparison.pending=false;mbComparison.data=null;
 mb$('batchCompareRows').replaceChildren();mb$('batchCompareError').textContent='';mb$('batchCompareStatus').textContent='选择基准后点击比较，只读取已有结果。';
 for(const id of ['batchCompareCSV','batchCompareJSON','batchCompareZIP']){mb$(id).hidden=true;mb$(id).href=''}
 mb$('batchCompareRead').disabled=MBB.loading||!mb$('batchBaseline').value;
}
function mbComparisonSetup(record){
 const signature=JSON.stringify(record.items.map(i=>[i.id,i.selection,i.source,i.execution_id,i.model_version,i.measurement_protocol,i.result_available,i.metrics,i.catalog_loss_summary]));
 if(mbComparison.batch===record.id&&mbComparison.signature===signature)return;
 const sameBatch=mbComparison.batch===record.id,previous=sameBatch?mb$('batchBaseline').value:'';mbComparisonClear();
 mbComparison.batch=record.id;mbComparison.signature=signature;mb$('batchComparePanel').hidden=false;
 const select=mb$('batchBaseline');select.replaceChildren();const empty=mbText('option','请选择基准材料');empty.value='';select.append(empty);
 for(const item of record.items){const option=mbText('option',mbName(item)+' · '+item.id+(item.result_available?'':' · 尚无结果'));option.value=item.id;option.disabled=!item.result_available;select.append(option)}
 let choice=previous;
 if(!sameBatch&&typeof location!=='undefined'){
  const query=new URLSearchParams(location.search),ids=query.getAll('baseline');
  if(query.getAll('batch').length===1&&query.get('batch')===record.id&&ids.length){
   if(ids.length===1&&record.items.some(i=>i.id===ids[0]&&i.result_available))choice=ids[0];
   else mb$('batchCompareError').textContent='链接中的基准不存在、尚无结果或重复，请手动选择；未读取比较。';
  }
 }
 select.value=record.items.some(i=>i.id===choice&&i.result_available)?choice:'';mb$('batchCompareRead').disabled=MBB.loading||!select.value;
}
function mbBaselineChanged(){
 mbComparisonClear();const record=MBB.record;
 if(record&&record.id===mb$('batchHistory').value&&mbComparison.batch===record.id)mbPlotURL(record);
}
async function mbCompare(){
 const record=MBB.record,baseline=mb$('batchBaseline').value,button=mb$('batchCompareRead');
 if(!record||MBB.loading||record.id!==mb$('batchHistory').value||mbComparison.pending||!record.items.some(i=>i.id===baseline&&i.result_available))return;
 mbComparisonClear();const generation=++mbComparison.generation;mbComparison.pending=true;button.disabled=true;
 mb$('batchCompareStatus').textContent='正在读取保存工况与原转矩结果…';const url='/api/workbench/calibrated-motor/batches/'+record.id+'/comparison?baseline='+encodeURIComponent(baseline);
 const signature=mbComparison.signature;
 const current=()=>generation===mbComparison.generation&&mbComparison.batch===record.id&&mbComparison.signature===signature&&mb$('batchHistory').value===record.id&&mb$('batchBaseline').value===baseline;
 try{const data=await mbAPI(url);if(!current())return;
  if(data.version!=='batch_baseline_comparison_v1'||data.batch!==record.id||data.baseline_item!==baseline||!Array.isArray(data.entries)||JSON.stringify(data.entries.map(e=>e.item))!==JSON.stringify(record.items.map(i=>i.id)))throw Error('比较响应与当前批量或基准不一致，请刷新重开。');
  const value=v=>v===null||v===undefined?'—':typeof v==='number'&&Number.isFinite(v)?v.toFixed(6):(()=>{throw Error('比较指标不是有限数值')})();
  const rows=[];for(const entry of data.entries){const row=document.createElement('tr'),item=record.items.find(i=>i.id===entry.item),notes=[...(entry.comparison_reasons||[]),...(entry.notes||[])];
   for(const key of ['delta_T_avg_Nm','delta_T_avg_pct','delta_power_W','delta_power_pct'])value(entry[key]);
   if(entry.engineering_comparison_eligible!==true)notes.push(...(entry.engineering_comparison_reasons||['尚未核对工程比较资格']));
   if(entry.percentage_unavailable_reason)notes.push(entry.percentage_unavailable_reason);
   row.append(mbText('td',mbName(item)+(entry.item===baseline?' · 基准':'')),
    mbText('td',entry.engineering_comparison_eligible===true?'可列工程差值':entry.comparison_status==='same_saved_setup'?'同工况 · 诊断原值见下载':'不可比较'),
    ...['delta_T_avg_Nm','delta_T_avg_pct','delta_power_W','delta_power_pct'].map(key=>mbText('td',value(entry.engineering_comparison_eligible===true?entry['qualified_'+key]:null))));
   if(record.measurement_protocol===mbCatalogLossProtocol)row.append(mbText('td',value(entry.qualified_delta_catalog_CoreLoss_W)));
   row.append(mbText('td',entry.torque_numerical_acceptance===true?'通过原判据':entry.torque_numerical_acceptance===false?'数值异常 · 原值保留':'判据未报告'),mbText('td',notes.join('；')||'标定来源相同'));
   rows.push(row)}
  mb$('batchCompareRows').replaceChildren(...rows);mbComparison.data=data;mb$('batchCompareStatus').textContent='基准 '+mbName(record.items.find(i=>i.id===baseline))+'；'+(data.comparison_summary||'工程比较资格尚未核对。')+' 差值 = 当前条目 − 基准，保持材料选择顺序；下载保留全部诊断原值。';
  for(const [id,format] of [['batchCompareCSV','csv'],['batchCompareJSON','json'],['batchCompareZIP','zip']]){mb$(id).href=url+'&format='+format;mb$(id).download=record.id+'_'+baseline+'_comparison.'+format;mb$(id).hidden=false}
 }catch(error){if(current()){mb$('batchCompareError').textContent=error.message;mb$('batchCompareStatus').textContent='比较未完成；原始结果与当前批量保持。'}}
 finally{if(generation===mbComparison.generation){mbComparison.pending=false;button.disabled=MBB.loading||!mb$('batchBaseline').value}}
}
async function mbLoadPower(item,cell,batchId,generation){
 if(!item.result_available)return;
 if(typeof MotorPower!=='object'||!/^bhexec_[a-f0-9]{12}$/.test(item.execution_id)||!/^[a-f0-9]{64}$/.test(item.metrics?.torque_csv_sha256)) {cell.textContent='— · 工况未核对';return}
 const key=JSON.stringify([item.execution_id,item.metrics.torque_csv_sha256]);let pending=mbPowerCache.get(key);cell.textContent='读取工况…';
 try{if(!pending){pending=mbAPI('/api/workbench/calibrated-motor/executions/'+item.execution_id);mbPowerCache.set(key,pending);if(mbPowerCache.size>64)mbPowerCache.delete(mbPowerCache.keys().next().value)}
  const execution=await pending,power=MotorPower.fromBatchItem(item,execution);if(!power)throw Error('执行工况未核验或与本条材料/CSV不符');
  if(generation!==mbPowerGeneration||MBB.record?.id!==batchId)return;
  cell.replaceChildren();cell.textContent='';cell.append(mbText('strong',power.power_W.toFixed(3)),mbText('small',power.speed_rpm+' r/min'));cell.title='按本条结果平均转矩和保存转速折算；未扣机械损耗，非铭牌额定功率。';
 }catch(error){if(mbPowerCache.get(key)===pending)mbPowerCache.delete(key);if(generation===mbPowerGeneration&&MBB.record?.id===batchId){cell.textContent='— · 工况未核对';cell.title=error.message}}
}
function mbPlot(record){
 const svg=mb$('batchWaveforms'),legend=mb$('batchPlotLegend'),panel=mb$('batchPlotPanel');if(!svg||!legend||!panel)return;
 svg.replaceChildren();legend.replaceChildren();const available=mbPlotSelection(record),items=available.filter(r=>MBB.plotSelected.has(r.id)),choices=mb$('batchPlotChoices');
 panel.hidden=!available.length;svg.hidden=legend.hidden=!items.length;mb$('batchPlotEmpty').hidden=!!items.length;mb$('batchPlotCount').textContent=`显示 ${items.length} / ${available.length} 条原始波形；筛选仅改变显示，下载包保留全部材料和原始点。`;
 choices.replaceChildren();for(const item of available){const label=mbText('label',''),input=document.createElement('input');label.className='choice';input.type='checkbox';input.checked=MBB.plotSelected.has(item.id);input.value=item.id;
 input.onchange=()=>{if(input.checked)MBB.plotSelected.add(item.id);else MBB.plotSelected.delete(item.id);MBB.plotMode=MBB.plotSelected.size?'manual':'none';mbPlot(record)};
 const quality=item.metrics.torque_numerical_acceptance;label.append(input,mbText('span',mbName(item)+' · '+(quality===true?'通过原判据':quality===false?'数值异常':'判据未报告')));choices.append(label)}
 mbPlotURL(record);if(!items.length)return;
 const times=items.flatMap(r=>r.metrics.time_ms),values=items.flatMap(r=>r.metrics.torque_Nm),x0=Math.min(...times),x1=Math.max(...times),lo=Math.min(0,...values),hi=Math.max(...values,lo+.01),colors=['#2466ad','#c36a21','#219178','#9151b0','#a54260','#527326','#6c68cc','#6e7177'];
 const x=v=>105+760*(v-x0)/(x1-x0||1),y=v=>260-225*(v-lo)/(hi-lo);svg.setAttribute('viewBox','0 0 920 320');
 const add=(tag,attrs,text)=>{const e=document.createElementNS('http://www.w3.org/2000/svg',tag);Object.entries(attrs).forEach(([k,v])=>e.setAttribute(k,v));if(text!==undefined)e.textContent=text;svg.append(e);return e};
 const window=items[0].metrics.selected_window_ms;if(window)add('rect',{x:x(window[0]),y:25,width:x(window[1])-x(window[0]),height:235,fill:'#edf2f7'});
 add('path',{d:'M105 25V260H865',fill:'none',stroke:'#64748b'});
 for(const v of [lo,(lo+hi)/2,hi])add('text',{x:4,y:y(v)+4,'font-size':12},v.toFixed(3)+' N·m');
 for(const v of [x0,(x0+x1)/2,x1])add('text',{x:x(v),y:286,'font-size':12,'text-anchor':'middle'},v.toFixed(2)+' ms');
 items.forEach((item,i)=>{const m=item.metrics,color=colors[record.items.indexOf(item)%colors.length];add('polyline',{points:m.time_ms.map((v,k)=>`${x(v)},${y(m.torque_Nm[k])}`).join(' '),fill:'none',stroke:color,'stroke-width':2});
 m.time_ms.forEach((v,k)=>add('circle',{cx:x(v),cy:y(m.torque_Nm[k]),r:1.8,fill:color}));const label=mbText('span',mbName(item));label.style.color=color;legend.append(label)});
}
async function mbLoad(){
 const artifact=mb$('batchHistory').value,generation=++MBB.generation;if(MBB.observedView!==artifact){MBB.observedView=artifact;++MBB.viewRevision}if(MBB.timer)clearTimeout(MBB.timer);MBB.timer=null;mb$('batchError').textContent='';
 if(MBB.record?.id!==artifact)mbReset(artifact?'正在读取批量 '+artifact:'尚未选择批量计划');
 MBB.record=null;MBB.canStart=false;MBB.loading=!!artifact;mbButtons();if(!artifact)return;
 const settled=await Promise.allSettled([mbAPI('/api/workbench/calibrated-motor/batches/'+artifact),mbAPI('/api/workbench/resources')]);if(generation!==MBB.generation)return;
 if(settled[0].status!=='fulfilled'){mbReset('无法读取批量 '+artifact);mb$('batchError').textContent='批量读取失败：'+settled[0].reason.message;return}
 if(settled[0].value.id!==artifact){mbReset('批量身份不一致，未加载');mb$('batchError').textContent='返回的批量身份与当前选择不同，请刷新后重开。';return}
 MBB.loading=false;mbRender(settled[0].value,settled[1].status==='fulfilled'&&!settled[1].value.cpu_only&&settled[1].value.native_submission_allowed!==false);
 if(settled[1].status!=='fulfilled')mb$('batchError').textContent='资源状态不可读，原生开始与接续暂不可用。';
 if(settled[1].status==='fulfilled'&&settled[1].value.source_restart_required)mb$('batchError').textContent='源码已更新，请重新运行启动器打开匹配版本；仍可查看结果或请求阶段结束后暂停。';
 if(['starting','running'].includes(settled[0].value.status))MBB.timer=setTimeout(mbLoad,3000);
}
async function mbHistory(preferred,mayReplace=()=>true){
 const generation=++MBB.historyGeneration;mb$('batchError').textContent='';try{const records=await mbAPI('/api/workbench/calibrated-motor/batches?view=history');if(generation!==MBB.historyGeneration||!mayReplace())return false;
 const select=mb$('batchHistory'),old=preferred||select.value||(typeof location!=='undefined'?new URLSearchParams(location.search).get('batch'):null);++MBB.generation;if(MBB.timer)clearTimeout(MBB.timer);MBB.timer=null;select.replaceChildren();
 for(const r of records){const o=mbText('option',r.id+' · '+(mbLabels[r.status]||r.status));o.value=r.id;select.append(o)}
 if(old){if(!records.some(r=>r.id===old)){select.value='';mbReset('指定的批量记录不存在');mb$('batchError').textContent='指定的批量记录不存在，请选择现有记录。';return}select.value=old}
 if(records.length)await mbLoad();else mbReset('尚无批量计划，请先选择保存材料。');
 return !!MBB.record&&MBB.record.id===preferred&&select.value===preferred;
 }catch(error){if(generation===MBB.historyGeneration&&mayReplace()){++MBB.generation;if(MBB.timer)clearTimeout(MBB.timer);MBB.timer=null;mbReset('批量清单读取失败');mb$('batchError').textContent=error.message}return false}
}
async function mbAction(action){
 const actions={start:'batchStart',resume:'batchResume',pause:'batchPause','settle-interruption':'batchSettle'};
 if(!Object.hasOwn(actions,action)||!MBB.record||MBB.loading||MBB.actionPending||MBB.record.id!==mb$('batchHistory').value)return;
 mbButtons();if(mb$(actions[action]).disabled)return;
 const artifact=MBB.record.id;++MBB.viewRevision;MBB.actionPending=true;mbButtons();let failure='';
 try{await mbAPI('/api/workbench/calibrated-motor/batches/'+artifact+'/'+action,{})}
 catch(error){failure=error.message}
 finally{MBB.actionPending=false;if(mb$('batchHistory').value===artifact){await mbLoad();if(failure&&mb$('batchHistory').value===artifact)mb$('batchError').textContent=failure+(mb$('batchError').textContent?'；'+mb$('batchError').textContent:'')}else mbButtons()}
}
if(typeof document!=='undefined'){
 mb$('batchBaseline').onchange=mbBaselineChanged;mb$('batchCompareRead').onclick=mbCompare;
 mb$('batchPlotAll').onclick=()=>mbPlotMode('all');mb$('batchPlotAccepted').onclick=()=>mbPlotMode('accepted');mb$('batchPlotNone').onclick=()=>mbPlotMode('none');
 mb$('batchCatalogRefresh').onclick=mbCatalog;mb$('batchCalibration').onchange=mbEntries;mb$('batchSelectFit').onclick=()=>mbSelectFits();mb$('batchClearSelection').onclick=()=>mbSelectFits(true);
 mb$('batchProtocol').onchange=()=>mbEntries({preserve:true});
 mb$('batchPrepare').onclick=mbPrepare;mb$('batchRefresh').onclick=()=>mbHistory();mb$('batchHistory').onchange=mbLoad;
 mb$('batchStart').onclick=()=>mbAction('start');mb$('batchResume').onclick=()=>mbAction('resume');mb$('batchPause').onclick=()=>mbAction('pause');mbCatalog();mbHistory();
 if(mb$('batchSettle'))mb$('batchSettle').onclick=()=>mbAction('settle-interruption');
}
