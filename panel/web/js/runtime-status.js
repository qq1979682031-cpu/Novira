/* Render witnessed outcomes; switches remain in the original configuration area. */
(() => {
  'use strict';
  const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const names={done:'已完成',choice:'她的决定',waiting:'等待条件',recorded:'已有记录',failed:'执行未完成',unknown:'待核对',recent:'近期有检查'};
  let busy=false,lastGood=null;
  const date=value=>value?new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(value*1000)):'暂无时间记录';
  const age=value=>{if(!value)return '尚无记录';const seconds=Math.max(0,Date.now()/1000-value);if(seconds<60)return '刚刚';if(seconds<3600)return Math.floor(seconds/60)+' 分钟前';if(seconds<86400)return Math.floor(seconds/3600)+' 小时前';return Math.floor(seconds/86400)+' 天前'};
  const badge=(state,stale)=>`<span class="runtime-badge ${esc(stale?'old':state)}">${esc(stale?'记录较旧':names[state]||'待核对')}</span>`;
  const reasons={source_changed:'原记录已有变化',source_expired:'已到期',invalid_snapshot:'缺少完整的原记录',recovery_scope_mismatch:'原会话不匹配',source_exceeds_automatic_budget:'原文太长，超出自动处理范围',budget_accounting_unknown:'用量未确认',semantic_uncertain:'语义不够明确',repair_source_not_bound:'未能核实对应的原文',extract_truncated:'提取结果被截断',repair_requires_one_explicit_decision:'复核没有得到唯一明确的决定',no_explicit_decision:'没有明确结论',interrupted_batch_result_unknown:'批次中断，结果待核对',budget_transport_unknown:'请求中断，服务商是否处理未知',parse_invalid_json:'返回格式无法解析',request_exceeds_daily_limit:'单次请求超过日额度',token_budget_exhausted:'当天额度不足',call_budget_exhausted:'当天调用次数已满',purpose_call_budget_exhausted:'该用途调用次数已满',budget_configured_zero:'后台额度配置为零',interrupted_request_unknown:'中断请求的结果未知',unknown_request:'调用结果尚未核实',budget_deferred:'等待额度恢复'};
  function render(data){
    const recent=data.loops.filter(x=>x.state==='recent').length;
    const witnessed=data.items.filter(x=>x.at).length;
    document.getElementById('runtime-stats').innerHTML=[['后台检查',recent+' / '+data.loops.length,'按各自检查周期核对'],['已接入的功能',String(data.items.length),'其中 '+witnessed+' 项有带时间的记录'],['需要留意',String(data.attention.length),'包含等待和结果未知'],['最近一次记录',age(data.timeline[0]?.at),'完整时间见每项记录']].map(([label,value,note])=>`<div class="runtime-stat"><span>${esc(label)}</span><strong>${esc(value)}</strong><small>${esc(note)}</small></div>`).join('');
    const alerts=document.getElementById('runtime-attention');
    alerts.innerHTML=`<div class="runtime-section-heading"><h2>当前需要留意</h2><span>等待不等于失败</span></div>`+(data.attention.length?`<div class="runtime-alerts">${data.attention.map(x=>`<article class="runtime-alert ${esc(x.state)}"><strong>${esc(x.title)}</strong><span>${esc(x.detail)}</span>${x.records?.length?`<details class="runtime-wait-details"><summary>查看处理建议（最近 ${x.records.length} 项）</summary><ul>${x.records.map(r=>`<li><b>任务 #${esc(r.id)} · ${esc(r.kind==='batch'?'批次记忆处理':r.kind==='memory'?'单条记忆复核':r.kind)}</b><span>${esc(r.category)} · ${esc(reasons[r.reason]||r.reason)}</span><small>${esc(r.advice)}</small><small>最近记录 ${esc(date(r.at))}${r.due_at?' · 原计划 '+esc(date(r.due_at)):''}</small></li>`).join('')}</ul></details>`:''}<a href="${esc(x.link||'/status')}">查看相关页面</a></article>`).join('')}</div>`:'<p class="runtime-empty">这些记录中没有发现需要单列的等待或错误；这不代表所有功能都经过了实际执行验证。</p>');
    document.getElementById('runtime-loops').innerHTML=data.loops.map(x=>`<div class="runtime-loop ${esc(x.state)}"><div><i aria-hidden="true"></i><strong>${esc(x.title)}</strong></div><span>${esc(x.state==='recent'?'最近检查 '+date(x.at):x.state==='failed'?'最近检查报错':'未见近期检查')}</span></div>`).join('');
    const order=['reply','memory','diary','signature','qzone','proactive','learning','study','commitments','browse'];
    document.getElementById('runtime-outcomes').innerHTML=[...data.items].sort((a,b)=>order.indexOf(a.key)-order.indexOf(b.key)).map(x=>`<article class="runtime-outcome" data-operation="${esc(x.key)}"><header><h3>${esc(x.title)}</h3>${badge(x.state,x.stale)}</header><p class="runtime-headline">${esc(x.headline)}</p><p class="runtime-reason">${esc(x.detail)}</p><footer><div><time>${esc(date(x.at))}</time><small>${esc(x.source||'暂无记录来源')}</small></div>${x.link?`<a href="${esc(x.link)}">查看详情</a>`:''}</footer>${x.stale?'<p class="runtime-old-note">这是历史记录，不能代表当前仍在执行。</p>':''}</article>`).join('');
    document.getElementById('runtime-timeline').innerHTML=data.timeline.length?data.timeline.map(x=>`<li><time>${esc(date(x.at))}</time><div><strong>${esc(x.title)}</strong><span>${esc(x.headline)}</span></div>${badge(x.state,x.stale)}</li>`).join(''):'<li class="runtime-empty">暂时没有可确认时间的运行记录。</li>';
    document.getElementById('runtime-gaps').textContent=(data.gaps||[]).join(' ');
    document.getElementById('runtime-asof').textContent='记录核对于 '+date(data.as_of);
    document.getElementById('runtime-error').hidden=true;
  }
  async function refresh(){
    if(busy)return;busy=true;const button=document.getElementById('runtime-refresh');button.disabled=true;button.textContent='正在核对…';
    const control=new AbortController();const timer=setTimeout(()=>control.abort(),12000);
    try{const response=await fetch('/api/runtime-evidence',{cache:'no-store',signal:control.signal});if(!response.ok)throw new Error('unavailable');const data=await response.json();if(!data.ok||!Array.isArray(data.items)||!Array.isArray(data.loops))throw new Error('invalid');render(data);lastGood=data;}
    catch(error){const box=document.getElementById('runtime-error');box.hidden=false;box.textContent=lastGood?'最近记录刷新失败。下方保留的是上次核对结果，时间未更新。':'最近运行记录暂时读不到，不能据此判断正常或失败。下方原有配置概况仍可查看。';if(!lastGood){document.getElementById('runtime-stats').innerHTML='<p class="runtime-empty">尚未取得可用的运行记录。</p>';document.getElementById('runtime-asof').textContent='本次未能完成核对';}}
    finally{clearTimeout(timer);busy=false;button.disabled=false;button.textContent='重新核对';}
  }
  document.getElementById('runtime-refresh').onclick=refresh;
  refresh();setInterval(()=>{if(!document.hidden)refresh()},30000);
})();
