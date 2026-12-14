function esc(s){return String(s||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
function renderLinks(n){
  const box=document.getElementById('plinks');
  if(!n){box.innerHTML='';return;}
  const rel=edges.filter(e=>e.a_id===n.id||e.b_id===n.id).map(e=>{
    const oid=e.a_id===n.id?e.b_id:e.a_id;const o=nodes.find(x=>x.id===oid);
    return o?{text:o.text,reason:e.reason||'',kind:e.kind||''}:null;
  }).filter(Boolean);
  if(!rel.length){box.innerHTML='还没有关联。';return;}
  box.innerHTML='<b style="color:#cfe0ff">关联</b><br>'+rel.map(r=>`↔ ${esc(r.text).slice(0,30)}${r.reason?`<br><span style="color:#6f86b8">　${esc(r.reason)}</span>`:''}`).join('<br>');
}
function showPanel(n){
  document.getElementById('panel').style.display='block';
  document.getElementById('ptitle').textContent=n?`记忆 #${n.id}`:'新记忆';
  document.getElementById('ftext').value=n?n.text:'';
  document.getElementById('fcat').value=n?(COLORS[n.category]?n.category:'其他'):'其他';
  document.getElementById('fimp').value=n?(n.importance??0.6):0.6;
  document.getElementById('flock').checked=!!(n&&n.core_retention);
  const meta=document.getElementById('pmeta');
  if(n){
    const bits=[`重要性：${Number(n.effective_importance??n.importance??0).toFixed(2)}（base ${Number(n.base_importance??n.importance??0).toFixed(2)} + boost ${Number(n.repeat_boost||0).toFixed(2)}，强调 ${n.repeat_count||0} 次）`,`用途：${n.usage||'未知'}`,`层级：${n.retention||'未评估'}`,`状态：${n.state||'未知'}`,`每轮常驻：${n.always_inject?'是':'否'}`,`起算：${n.basis||'未知'}`,`期限：${n.expires_at||'未知'}`,`证据：${n.evidence_present?'有原话':'缺失/未知'}`,`来源：${n.source_type||'未知'}`,n.legacy_summary?'⚠ 旧摘要引用（不可升级为事实）':(n.evidence_unverified?'⚠ 证据/来源未核实':'')];
    if(n.source_ids&&n.source_ids.length)bits.push('来源ID：'+n.source_ids.map(x=>'#'+x).join('、'));
    if(n.container)bits.push('⚠ 拆分容器（全文不注入）');
    meta.innerHTML=bits.filter(Boolean).map(x=>`<div>${esc(x)}</div>`).join('');
  } else meta.innerHTML='';
  const existing=!!n;
  document.getElementById('ftext').readOnly=existing;
  document.getElementById('fcat').disabled=existing;
  document.getElementById('fimp').disabled=existing;
  document.getElementById('flock').disabled=existing;
  document.getElementById('save').style.display=existing?'none':'inline-block';
  document.getElementById('del').style.display='none';
  renderLinks(n);
  selected=n;
}
function hidePanel(){document.getElementById('panel').style.display='none';}
function select(n){showPanel(n);const c=clusterCenters.find(c=>c.cat===(n.category||'其他'));if(c){orbitCenter={x:c.cx-W/2,y:c.cy-H/2,z:c.cz*2,category:c.cat};flyTo(c.cx,c.cy,2,c.cz);if(document.getElementById('fly'))document.getElementById('fly').textContent='返回全景';}else{orbitCenter={x:n.x-W/2,y:n.y-H/2,z:n.z*2,category:null};flyTo(n.x,n.y,Math.max(zoom,1.8),n.z);}}

document.getElementById('add').onclick=()=>{selected=null;showPanel(null);};
if(document.getElementById('fullscreen'))document.getElementById('fullscreen').onclick=()=>{window.open('/?bare=1','_blank','noopener');};
document.addEventListener('fullscreenchange',()=>{if(document.getElementById('fullscreen'))document.getElementById('fullscreen').textContent='全屏';});
function returnToHub(){selected=null;hidePanel();orbitCenter={x:0,y:0,z:0,category:null};cameraTarget={x:0,y:0,z:-1650,yaw:0,pitch:0};if(document.getElementById('fly'))document.getElementById('fly').textContent='进入记忆星河';}

if(document.getElementById('fly'))document.getElementById('fly').onclick=()=>{selected=null;hidePanel();if(orbitCenter.category||Math.hypot(camera.x,camera.y,camera.z)<1300){returnToHub();}else{orbitCenter={x:0,y:0,z:0,category:null};flyTo(W/2,H/2,2.5);if(document.getElementById('fly'))document.getElementById('fly').textContent='返回全景';}};
if(document.getElementById('relayout'))document.getElementById('relayout').onclick=()=>{layoutClusters(true);};
document.getElementById('save').onclick=async()=>{
  const text=document.getElementById('ftext').value.trim();if(!text)return alert('内容不能为空');
  const body={text,category:document.getElementById('fcat').value,importance:parseFloat(document.getElementById('fimp').value)||0.6,protected:document.getElementById('flock').checked};
  const id=selected?selected.id:null;
  const r=await fetch(id?API+`/api/memory/${id}`:API+'/api/memory',{method:id?'PATCH':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  if(!r.ok){alert('保存失败');return;}
  await load();if(id){const n=nodes.find(x=>x.id===id);if(n)showPanel(n);}else hidePanel();
};
let deleteTarget=null,deleteBusy=false,deletePreviousFocus=null;
const deleteModal=document.getElementById('deleteModal');
const deleteConfirm=document.getElementById('deleteConfirm');
const deleteCancel=document.getElementById('deleteCancel');
function closeDeleteModal(){
  if(deleteBusy)return;
  deleteModal.hidden=true;deleteTarget=null;
  if(deletePreviousFocus)deletePreviousFocus.focus();
}
document.getElementById('del').onclick=()=>{
  if(!selected||deleteBusy)return;
  deleteTarget={id:selected.id,text:selected.text};
  deletePreviousFocus=document.activeElement;
  document.getElementById('deleteTitle').textContent=`删除记忆 #${deleteTarget.id}？`;
  document.getElementById('deletePreview').textContent=deleteTarget.text;
  document.getElementById('deleteError').textContent='删除后，这条记忆及其关联将从记忆库移除。';
  deleteModal.hidden=false;deleteCancel.focus();
};
deleteCancel.onclick=closeDeleteModal;
deleteModal.addEventListener('click',ev=>{if(ev.target===deleteModal)closeDeleteModal();});
deleteModal.addEventListener('keydown',ev=>{
  if(ev.key==='Escape'){ev.preventDefault();ev.stopPropagation();closeDeleteModal();}
  if(ev.key==='Tab'){
    const first=deleteCancel,last=deleteConfirm;
    if(ev.shiftKey&&document.activeElement===first){ev.preventDefault();last.focus();}
    else if(!ev.shiftKey&&document.activeElement===last){ev.preventDefault();first.focus();}
  }
});
deleteConfirm.onclick=async()=>{
  if(deleteBusy||!deleteTarget)return;
  const id=deleteTarget.id;
  deleteBusy=true;deleteConfirm.disabled=true;deleteCancel.disabled=true;
  deleteConfirm.textContent='删除中…';document.getElementById('deleteError').textContent='';
  try{
    const r=await fetch(API+`/api/memory/${id}`,{method:'DELETE'});
    if(!r.ok)throw new Error(`删除未成功（${r.status}），请稍后重试。`);
  }catch(error){
    document.getElementById('deleteError').textContent=error.message||'无法连接记忆服务，请稍后重试。';
    deleteBusy=false;deleteConfirm.disabled=false;deleteCancel.disabled=false;deleteConfirm.textContent='确认删除';
    return;
  }
  deleteBusy=false;deleteConfirm.disabled=false;deleteCancel.disabled=false;deleteConfirm.textContent='确认删除';
  closeDeleteModal();selected=null;hidePanel();
  try{await load();}catch(error){
    document.getElementById('stats').textContent='记忆已删除，记忆星河刷新失败，请刷新页面。';
  }
};
document.getElementById('search').oninput=ev=>{query=ev.target.value.trim();};
