(function(root){
 'use strict';
 const colors=['#2563b8','#008674','#d08222','#b44b71','#7752ad','#374151'];
 const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const number=v=>v==null?'—':Number(v).toFixed(4);
 function plotData(records,channel,full){
  const lines=records.map((r,index)=>({record:r,color:colors[index],points:r.time_ms.map((t,i)=>({t,v:r.series[channel]?.[i]})).filter(p=>p.v!=null&&(full||(p.t>=r.selected_window_ms[0]-1e-7&&p.t<=r.selected_window_ms[1]+1e-7)))})).filter(s=>s.points.length);
  if(!lines.length)return {lines:[]};
  const times=lines.flatMap(s=>s.points.map(p=>p.t)),values=lines.flatMap(s=>s.points.map(p=>p.v));
  let min=Math.min(0,...values),max=Math.max(0,...values);const pad=Math.max((max-min)*.06,1e-6);min-=pad;max+=pad;
  return {lines,min,max,start:Math.min(...times),stop:Math.max(...times)};
 }
 function chartMarkup(plot,width=560){
  if(!plot.lines.length)return '';
  const L=62,R=16,T=15,B=43,H=300,x=t=>L+(width-L-R)*(t-plot.start)/Math.max(plot.stop-plot.start,1e-9),y=v=>H-B-(H-T-B)*(v-plot.min)/(plot.max-plot.min);
  let html='';const [lo,hi]=plot.lines[0].record.selected_window_ms;
  html+=`<rect x="${x(Math.max(lo,plot.start))}" y="${T}" width="${Math.max(0,x(Math.min(hi,plot.stop))-x(Math.max(lo,plot.start)))}" height="${H-B-T}" fill="#eef6fc"/>`;
  for(let i=0;i<=4;i++){const v=plot.min+(plot.max-plot.min)*i/4;html+=`<line x1="${L}" y1="${y(v)}" x2="${width-R}" y2="${y(v)}" stroke="#dce5ef"/><text x="${L-8}" y="${y(v)+4}" text-anchor="end" font-size="11">${Math.abs(v)<100?Number(v.toPrecision(4)):v.toFixed(0)}</text>`;const t=plot.start+(plot.stop-plot.start)*i/4;html+=`<text x="${x(t)}" y="${H-B+22}" text-anchor="middle" font-size="11">${Number(t.toPrecision(4))}</text>`}
  for(const line of plot.lines)html+=`<polyline fill="none" stroke="${line.color}" stroke-width="2" points="${line.points.map(p=>x(p.t)+','+y(p.v)).join(' ')}"/>`;
  return html+`<text x="${width/2}" y="295" font-size="12" text-anchor="middle">时间 / ms</text>`;
 }
 if(typeof module==='object'&&module.exports)module.exports={plotData,chartMarkup,esc};
 if(!root.document)return;
 const $=id=>root.document.getElementById(id),requested=root.location?new URLSearchParams(root.location.search).get('dataset'):null;let catalog,chosen=[],current,activeSelection,busy=false,revision=0;
 async function api(path,data){const r=await fetch('/api/workbench/waveforms/'+path,{method:data?'POST':'GET',headers:data?{'Content-Type':'application/json'}:{},body:data?JSON.stringify(data):undefined});const v=await r.json();if(!r.ok)throw Error(v.error||'读取失败');return v}
 function controls(){ $('compare').disabled=busy||!chosen.length;$('refresh').disabled=busy;$('frame').disabled=busy;$('download').disabled=busy||!current||!activeSelection;$('cases').querySelectorAll('input').forEach(e=>e.disabled=busy||e.dataset.available!=='true') }
 function selection(){return chosen.map(index=>({dataset:catalog.flat[index].dataset,case:catalog.flat[index].id}))}
 function caseKey(record){return JSON.stringify([record.dataset,record.id??record.case])}
 function frameChanged(options={}){
  revision++;current=null;activeSelection=null;$('result').hidden=true;const frame=$('frame').value,retaining=Array.isArray(options.keepSelection),keep=new Set(options.keepSelection||[]);let count=0;chosen=[];
  $('cases').innerHTML=catalog.flat.map((c,index)=>{if(c.frame!==frame)return '';const checked=c.available&&(retaining?keep.has(caseKey(c)):(!options.dataset||c.dataset===options.dataset)&&count++<2);if(checked)chosen.push(index);return `<label class="case"><input type="checkbox" data-index="${index}" data-available="${c.available}" ${checked?'checked':''} ${!c.available?'disabled':''}>${esc(c.material)}<small class="muted">${esc(c.dataset)} / ${esc(c.id)}${c.source_version?' · '+esc(c.source_version):''}${c.accepted===false?' · 原数值筛查未通过':''}${c.reason?' · '+esc(c.reason):''}</small></label>`}).join('');
  const selected=new Set(chosen.map(i=>caseKey(catalog.flat[i]))),lost=retaining?options.keepSelection.filter(key=>!selected.has(key)):[];
  if(!frame){$('cases').textContent=catalog.flat.length?'请选择模型与周期，再选择算例。':'暂无完整官方波形；已有材料功能和原摘要仍可在工作台使用。';$('selectionNotice').textContent=options.previousFrame?'原选择的模型与周期 '+options.previousFrame+' 已不在目录，请重新选择。':'请选择模型与周期。'}
  else if(retaining)$('selectionNotice').textContent=`目录已刷新，保留 ${chosen.length} 个已选算例。`+(lost.length?'以下选择已不再可用，请核对：'+lost.map(key=>JSON.parse(key).join(' / ')).join('；'):'');
  else $('selectionNotice').textContent=`已选择 ${chosen.length} 个可用算例，可调整后显示波形。`;
  $('cases').querySelectorAll('input').forEach(e=>e.addEventListener('change',()=>{chosen=Array.from($('cases').querySelectorAll('input:checked')).map(x=>Number(x.dataset.index));current=null;activeSelection=null;$('result').hidden=true;$('selectionNotice').textContent=`已选择 ${chosen.length} 个算例。`;$('download').disabled=true;controls()}));$('error').textContent='';controls();
 }
 async function refresh(){
  if(busy)return;const hadCatalog=Boolean(catalog),previousFrame=$('frame').value,keepSelection=hadCatalog?selection().map(caseKey):null;busy=true;controls();
  try{const data=await api('catalog');if(!Array.isArray(data.datasets)||!Array.isArray(data.errors))throw Error('目录响应格式不符');
   const next={...data,flat:data.datasets.flatMap(d=>d.cases.map(c=>({...c,dataset:d.id,frame:d.version+' | '+d.measurement_protocol})))},frames=[...new Set(next.flat.map(c=>c.frame))];
   const target=!hadCatalog&&requested?next.flat.find(c=>c.dataset===requested):null;
   const newest=next.flat.find(c=>c.dataset.startsWith('scan_'));
   const preferred=target?.frame||newest?.frame||frames[0],missing=hadCatalog?!frames.includes(previousFrame):Boolean(requested&&!target);
   const labels=new Map(data.datasets.filter(d=>!d.id.startsWith('scan_')&&d.label).map(d=>[d.version+' | '+d.measurement_protocol,d.label+' · '+d.measurement_protocol]));
   catalog=next;$('frame').innerHTML=(missing?'<option value="">请选择模型与周期</option>':'')+frames.map(f=>`<option value="${esc(f)}">${esc(labels.get(f)||f)}</option>`).join('');
   $('frame').value=missing?'':hadCatalog?previousFrame:(preferred||'');$('catalogErrors').textContent=data.errors.map(e=>e.dataset+'：'+e.error).join('；');
   frameChanged(hadCatalog?{keepSelection,previousFrame}:{dataset:requested,previousFrame:missing?requested:''});
  }catch(e){$('error').textContent='目录刷新失败，保留上次选择：'+e.message}finally{busy=false;controls()}
 }
 function drawAll(){
  if(!current)return;
  const phase=$('drivePhase').value||'current_1';
  const panels=[
   ['torque','torque'],['core_loss','core_loss'],['copper_loss','copper_loss'],
   ['solid_loss','solid_loss','solidPanel'],[phase,'driveCurrent','drivePanel']
  ];
  for(const [channel,id,panel] of panels){
   const svg=$(id),plot=plotData(current.records,channel,$('full').checked);
   if(panel)$(panel).hidden=!plot.lines.length;
   const width=Math.max(300,svg.clientWidth||560);
   svg.setAttribute('viewBox',`0 0 ${width} 300`);
   svg.innerHTML=chartMarkup(plot,width);
   svg.onmousemove=event=>{
    if(!plot.lines.length)return;
    const rect=svg.getBoundingClientRect(),t=plot.start+(event.clientX-rect.left-62)*(plot.stop-plot.start)/(rect.width-78);
    $(id+'Probe').textContent=plot.lines.map(line=>{
     const point=line.points.reduce((a,b)=>Math.abs(b.t-t)<Math.abs(a.t-t)?b:a);
     return line.record.material+'：'+number(point.v)+' @ '+number(point.t)+' ms';
    }).join(' · ');
   };
   svg.onmouseleave=()=>{$(id+'Probe').textContent=''};
  }
  const comparison=current.drive_current_comparison,label=$('driveSummary');
  if(!comparison){label.textContent='';return}
  const spans=comparison.max_between_cases_A;
  label.textContent=`${comparison.available_cases.length}/${comparison.selection_count} 案有官方电流原表`+
    (spans?' · 所示相案间最大差 '+Number(spans[phase].toPrecision(4))+' A':'');
 }
 function sourceMarkup(r){
  const headings=`<p><strong>${esc(r.dataset)} / ${esc(r.case)}</strong>${r.source_version?' · 实际 CSV '+esc(r.source_version):''}</p>`;
  const files=Object.entries(r.files).map(([k,url])=>`<p><a href="${esc(url)}">${esc(k==='drive_current'?'三相电流':k)} 原CSV</a> <code>${esc(r.csv_sha256[k])}</code></p>`).join('');
  const proofs=Object.entries(r.binding_evidence||{}).map(([name,proof])=>`<p><a href="${esc(proof.url)}">${esc(name)}</a> <code>${esc(proof.sha256)}</code></p>`).join('');
  return headings+files+(proofs?'<p>两份原报告字节一致，来源核对文件如下。</p>'+proofs:'')+
    `<pre>${esc(r.metrics.efficiency_scope)}${r.legacy_protocol_alias?'\n历史协议别名：'+esc(r.legacy_protocol_alias):''}${r.drive_current_error?'\n官方电流：'+esc(r.drive_current_error):''}</pre>`;
 }
 function render(){const rows=current.records;$('result').hidden=false;$('scope').textContent=current.model_version+' · '+current.measurement_protocol+' · '+rows.length+'案 · 新求解0';$('legend').innerHTML=rows.map((r,i)=>`<span><i class="dot" style="background:${colors[i]}"></i>${esc(r.material)} (${esc(r.case)})</span>`).join('');$('metrics').innerHTML='<table><tr><th>算例</th><th>转矩 N·m</th><th>原峰峰值脉动 %</th><th>时间加权 RMS 脉动 %</th><th>铁损 W</th><th>铜损 W</th><th>效率估计 %</th><th>指标周期 ms</th><th>原数值筛查</th></tr>'+rows.map(r=>`<tr><td>${esc(r.material)}<br><span class="muted">${esc(r.dataset)} / ${esc(r.case)}</span></td><td>${number(r.metrics.T_avg_Nm)}</td><td>${number(r.metrics.K_T_ripple_pct)}</td><td>${number(r.window_ripple?.rms_pct_of_time_mean)}</td><td>${number(r.metrics.P_Fe_W)}</td><td>${number(r.metrics.P_Cu_W)}</td><td>${number(r.metrics.eta_estimate_pct)}</td><td>${r.selected_window_ms.map(number).join('–')}</td><td>${r.accepted?'通过':'未通过，原波形保留'}</td></tr>`).join('')+'</table>';$('sources').innerHTML=rows.map(sourceMarkup).join('');drawAll()}
 async function compare(){if(busy||!chosen.length)return;const snapshot=selection(),token=revision;busy=true;$('error').textContent='';controls();try{const result=await api('compare',{selection:snapshot});if(token!==revision)return;current=result;activeSelection=snapshot;render()}catch(e){current=null;activeSelection=null;$('result').hidden=true;$('error').textContent=e.message}finally{busy=false;controls()}}
 async function download(){if(busy||!activeSelection)return;busy=true;controls();try{const r=await fetch('/api/workbench/waveforms/export',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({selection:activeSelection})});if(!r.ok){const v=await r.json();throw Error(v.error||'下载失败')}const url=URL.createObjectURL(await r.blob()),a=document.createElement('a');a.href=url;a.download='official_motor_waveforms.zip';document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000)}catch(e){$('error').textContent=e.message}finally{busy=false;controls()}}
 $('refresh').addEventListener('click',refresh);$('frame').addEventListener('change',frameChanged);$('compare').addEventListener('click',compare);$('download').addEventListener('click',download);$('full').addEventListener('change',drawAll);$('drivePhase').addEventListener('change',drawAll);root.addEventListener('resize',drawAll);refresh();
})(typeof window==='object'?window:globalThis);
