

async function loadPending(){

  const list=document.getElementById('pendingList');

  const review=document.getElementById('reviewList');

  const data=await (await fetch(API+'/api/pending')).json();

  list.innerHTML='';

  if(!data.items.length){list.innerHTML='<div style="color:#7f93c4;font-size:13px">现在没有待整理候选。</div>';}

  for(const it of data.items){

    const box=document.createElement('div');box.className='pitem';

    const t=document.createElement('div');t.className='ptext';t.textContent=it.text;

    const m=document.createElement('div');m.className='pmeta';m.textContent=`待整理 #${it.id} · ${it.category} · 置信 ${Number(it.confidence).toFixed(2)}${it.reason?' · '+it.reason:''} · 只读`;

    box.append(t,m);list.appendChild(box);

  }

  const rv=await (await fetch(API+'/api/review')).json();

  const st=await (await fetch(API+'/api/stats')).json();

  const rd=st.review_detail||{};

  document.getElementById('reviewSummary').textContent=`待复核 ${st.review}：待复核 ${rd.review||0} · 待评估 ${rd.pending_eval||0} · 已拆分原记录 ${rd.split_container||0}；已恢复来源 ${st.restored_sources||0}`;

  review.innerHTML='';

  if(!rv.items.length){review.innerHTML='<div style="color:#7f93c4;font-size:13px">现在没有待评估/待复核。</div>';}

  for(const it of rv.items){

    const box=document.createElement('div');box.className='pitem';

    const t=document.createElement('div');t.className='ptext';t.textContent=it.text;

    const m=document.createElement('div');m.className='pmeta';m.textContent=`待复核 #${it.id} · ${it.category} · ${it.review_issue||NebulaLabels.text(it.state,'state')}`;

    box.append(t,m);review.appendChild(box);

  }

}

async function loadSources(){

  const box=document.getElementById('sourcesList');

  box.textContent='读取中…';

  const data=await (await fetch(API+'/api/sources')).json();

  box.innerHTML='';

  for(const it of data.items){

    const d=document.createElement('div');d.className='sitem';d.textContent=(it.history_only?'[历史/来源] ':'[当前] ')+it.text;

    const m=document.createElement('div');m.className='smeta';

    const bits=[`#${it.id}`,`状态 ${NebulaLabels.text(it.status,'state')}`,`评估 ${NebulaLabels.text(it.state,'state')}`,`用途 ${it.history_only?'仅历史':'当前可召回'}`,`层级 ${NebulaLabels.text(it.retention,'retention')}`,`证据 ${NebulaLabels.text(it.source_type,'source')}`];

    if(it.source_ids&&it.source_ids.length)bits.push('来源 '+it.source_ids.map(x=>'#'+x).join('、'));

    if(it.container)bits.push('拆分容器');

    if(it.legacy_summary)bits.push('旧摘要引用');

    if(it.fragments&&it.fragments.length)bits.push('片段 '+it.fragments.map(x=>'#'+x.fragment_id+'/'+NebulaLabels.text(x.state,'state')).join('、'));

    m.textContent=bits.join(' · ');

    d.appendChild(m);box.appendChild(d);

  }

}

document.getElementById('sourcesBtn').onclick=async()=>{document.getElementById('sourcesPanel').style.display='block';await loadSources();};

document.getElementById('sourcesClose').onclick=()=>{document.getElementById('sourcesPanel').style.display='none';};

document.getElementById('pendingBtn').onclick=async()=>{document.getElementById('pendingPanel').style.display='block';await loadPending();};

document.getElementById('pendingClose').onclick=()=>{document.getElementById('pendingPanel').style.display='none';};

window.addEventListener('unhandledrejection',()=>{

  document.getElementById('stats').textContent='加载失败，正在重试…';

  setTimeout(load,2000);

});

async function loadDiaryDate(date){

  const box=document.getElementById('diaryEntries');

  const data=await (await fetch(API+`/api/diary/${date}`)).json();

  box.innerHTML='';

  for(const e of data.entries){

    const d=document.createElement('div');d.className='dentry';

    d.textContent=(e.time?`${e.time}\n`:'')+e.text;

    box.appendChild(d);

  }

  if(!data.entries.length)box.textContent='那天没有日记。';

}

async function loadDiary(){

  const data=await (await fetch(API+'/api/diary')).json();

  const dates=document.getElementById('diaryDates');dates.innerHTML='';

  for(const d of data.dates){

    const b=document.createElement('span');b.className='ddate';b.textContent=`${d.date} (${d.n})`;

    b.onclick=()=>loadDiaryDate(d.date);dates.appendChild(b);

  }

  if(data.dates.length)loadDiaryDate(data.dates[data.dates.length-1].date);

}

document.getElementById('diaryBtn').onclick=async()=>{

  const p=document.getElementById('diaryPanel');

  p.style.display=p.style.display==='block'?'none':'block';

  if(p.style.display==='block')await loadDiary();

};

// Practical controls for the existing nebula; rendering and orbit controls stay in place.

const retentionWords={core:'长期保留',slow:'慢慢淡忘',fast:'短期保留',short:'有截止时间'};

const kindWords={fact:'事实',self:'自我',habit:'习惯',event:'事件',pref:'喜好',manner:'相处',affection:'疼爱',promise:'约定',boundary:'底线',relation:'关系',emotion:'情绪'};

const levelWords={core:'永久',slow:'长期',fast:'中期',short:'短期',unknown:'待归类'};

const stateWords={active:'已经启用',recovered:'恢复的历史',review:'等待确认',pending_eval:'等待评估',split_container:'已拆分的原记录',archived:'历史存档',consolidated:'合并前的来源'};

let searchTimer,searchController,searchItems=[],sourceCache=[],manualPendingId=null,detailGeneration=0;

function notify(text){const n=document.getElementById('notice');n.textContent=text;n.hidden=false;clearTimeout(notify.timer);notify.timer=setTimeout(()=>n.hidden=true,6500);}

function resultCard(item,onClick){
  const b=document.createElement('div');
  b.className='record-card';b.setAttribute('role','button');b.tabIndex=0;
  const label=document.createElement('span');label.className='record-badge';
  label.textContent=item.history_only?'历史 / 来源':'可用于聊天';
  const t=document.createElement('span');t.className='record-text';t.textContent=item.text;
  const m=document.createElement('small');
  m.textContent=`#${item.id} · ${item.category||'其他'}`+(item.deletable===false?' · 长期保留':'');
  const del=document.createElement('button');
  del.type='button';del.className='record-del';del.textContent='删除';
  del.title='删除这条记忆';
  let armed=false, timer=null;
  const disarm=()=>{armed=false;del.textContent='删除';del.classList.remove('armed');if(timer){clearTimeout(timer);timer=null;}};
  del.onclick=(e)=>{
    e.stopPropagation();e.preventDefault();
    if(del.dataset.done==='1')return;
    if(!armed){
      armed=true;del.textContent='确认删除';del.classList.add('armed');
      timer=setTimeout(disarm,4000);
      return;
    }
    if(timer){clearTimeout(timer);timer=null;}
    del.disabled=true;del.textContent='删中…';
    fetch('/api/memory/'+encodeURIComponent(item.id)+'?force=1',{method:'DELETE'})
      .then(r=>r.json().then(j=>({ok:r.ok,j})))
      .then(res=>{
        if(res.ok){
          del.dataset.done='1';del.textContent='已删';
          b.style.opacity='.45';
          sourceCache=sourceCache.filter(x=>x.id!==item.id);
          const c=document.getElementById('sourceCount');
          if(c)c.textContent='已删除 #'+item.id;
        }else{
          del.disabled=false;
          del.textContent='删除';
          const why=(res.j&&(res.j.detail||res.j.error))||'';
          const note=document.createElement('small');
          note.style.color='#e0838f';
          note.textContent='没删成：'+why;
          b.append(note);
          disarm();
        }
      })
      .catch(err=>{del.disabled=false;disarm();});
  };
  b.append(label,t,m,del);
  b.onclick=onClick;
  b.onkeydown=(e)=>{if(e.target===b&&(e.key==='Enter'||e.key===' ')){e.preventDefault();onClick();}};
  return b;
}

async function runSearch(){

  const q=document.getElementById('search').value.trim();query=q;

  const panel=document.getElementById('searchResults'),box=document.getElementById('searchList');

  if(searchController)searchController.abort();

  if(!q){panel.hidden=true;searchItems=[];return;}

  panel.hidden=false;box.textContent='正在查找…';searchController=new AbortController();

  try{const d=await requestJSON('/api/search?q='+encodeURIComponent(q)+'&scope='+document.getElementById('searchScope').value,{signal:searchController.signal});searchItems=d.items;box.replaceChildren();document.getElementById('searchCount').textContent=`找到 ${d.count} 条`;if(!d.items.length)box.textContent='没有找到这段文字。可以试试人名、原话里的几个字，或者记忆编号。';for(const it of d.items)box.append(resultCard(it,()=>openRecord(it.id,true)));}

  catch(e){if(e.name!=='AbortError')box.textContent=e.message;}

}

document.getElementById('search').oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(runSearch,180);};

document.getElementById('search').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();runSearch();}if(e.key==='Escape'){document.getElementById('search').value='';query='';document.getElementById('searchResults').hidden=true;}};

document.getElementById('searchScope').onchange=runSearch;

document.getElementById('searchClose').onclick=()=>document.getElementById('searchResults').hidden=true;

const nebulaOriginalSelect=select;

select=function(n){nebulaOriginalSelect(n);hidePanel();openRecord(n.id,false);};

async function openRecord(id,focus=false){

  const gen=++detailGeneration,panel=document.getElementById('recordDetail'),box=document.getElementById('recordDetailBody');panel.hidden=false;box.textContent='正在读取原话与来源…';

  try{const d=await requestJSON(`/api/memory/${id}/detail`);if(gen!==detailGeneration)return;

    document.getElementById('recordDetailTitle').textContent=`记忆 #${id}`;box.replaceChildren();

    const badge=document.createElement('p');badge.className='record-badge';badge.textContent=d.history_only?'这条保留作历史来源，不会直接带进聊天。':'聊到相关话题时，角色可以参考这条记忆。';box.append(badge);

    const body=document.createElement('p');body.className='record-full';body.textContent=d.text;box.append(body);

    if(d.eval){const meta=document.createElement('p');meta.className='record-meta';meta.textContent=`${retentionWords[d.eval.retention]||'保存原记录'} · ${stateWords[d.eval.state]||stateWords[d.status]||'原记录'}`;box.append(meta);}

    if(d.forgetting){

      const f=d.forgetting,strong=f.strong_recalls||0,weak=f.weak_recalls||0,total=strong+weak;

      const head=document.createElement('p');head.className='record-meta';

      head.textContent=f.permanent

        ? '永久保留 · 不会淡忘'

        : `还记得 ${Math.round((f.retention||0)*100)}% · 半衰期 ${f.half_life_days==null?'—':f.half_life_days} 天 · 被想起 ${total} 次（强 ${strong} / 弱 ${weak}）`;

      box.append(head);

      if(!f.permanent){

        const tail=document.createElement('p');tail.className='record-meta';

        const fade=f.days_to_soft==null?'已经淡到不再主动提起':`再没人提起，约 ${Math.round(f.days_to_soft)} 天后不再主动提起`;

        const gone=f.days_to_hard==null?'已经归档':`约 ${Math.round(f.days_to_hard)} 天后归档`;

        tail.textContent=`${fade}，${gone}。她重新确认一次会记更久，被翻出来放进对话也会加一点。`;

        box.append(tail);

      }

    }

    {const meta=document.createElement('p');meta.className='record-meta';meta.textContent=`${kindWords[d.kind]||'未分类'} · ${levelWords[d.mem_level]||'待归类'}${d.group_id?` · 同组 #${d.group_id}`:''}`;box.append(meta);}

    if(d.targets.length){const h=document.createElement('h3');h.textContent='整理后保留在这里';box.append(h);for(const t of d.targets)box.append(resultCard({...t,category:'整理后的内容'},()=>openRecord(t.id,true)));}

    if(d.source_ids.length){const h=document.createElement('h3');h.textContent='原记录';box.append(h);const row=document.createElement('div');for(const sid of d.source_ids){const b=document.createElement('button');b.className='small-action';b.textContent='#'+sid;b.onclick=()=>openRecord(sid);row.append(b);}box.append(row);}

    const h=document.createElement('h3');h.textContent=d.source==='manual_web_confirmed'?'手动补充的依据':'当时的原话';box.append(h);

    if(d.source==='manual_web_confirmed'){const p=document.createElement('p');p.textContent='这是在网页上明确确认后补充的内容，不冒充QQ或微信聊天记录。';box.append(p);}

    if(d.evidence.length){for(const e of d.evidence){const quote=document.createElement('blockquote'),m=document.createElement('small'),p=document.createElement('p');m.textContent=`${e.who||'说话人未注明'}${e.at?' · '+e.at.replace('T',' ').slice(0,19):''}${e.reference?' · 原消息 '+e.reference:''}`;p.textContent=e.text;quote.append(m,p);box.append(quote);}}

    else {const p=document.createElement('p');p.textContent=d.legacy_quote?'旧记录附带了以下引文，但没有完整原消息定位：':'这条没有附完整的原聊天凭证；历史摘要不能据此当成已经核实的事实。';box.append(p);if(d.legacy_quote){const q=document.createElement('blockquote');q.textContent=d.legacy_quote;box.append(q);}}

    if(d.can_review){

      const note=document.createElement('p');note.className='record-meta';note.textContent='你可以决定是否保留这条内容。确认不代表原聊天凭证已经补齐，也不会设成每轮常驻。';box.append(note);

      const actions=document.createElement('div');actions.className='ui-actions';

      for(const [label,action,message] of [['确认保留','keep','允许角色在相关话题中参考这条记忆吗？保留原保存期限，不设成每轮常驻。'],['舍弃','discard','将这条归档，不再用于聊天？原文和处理记录仍会保留。']]){

        const button=document.createElement('button');button.type='button';button.className='small-action';button.textContent=label;

        if(action==='discard')button.style.borderColor='#923d52';

        button.onclick=()=>{

          box.querySelector('.review-confirmation')?.remove();

          const confirmation=document.createElement('div');confirmation.className='review-confirmation';confirmation.setAttribute('role','group');confirmation.style.cssText='margin-top:12px;padding:12px;border:1px solid #526688;border-radius:10px;background:#101c32';

          const question=document.createElement('p');question.textContent=message;

          const execute=document.createElement('button');execute.type='button';execute.className='small-action';execute.dataset.confirmReview='true';execute.textContent=action==='keep'?'确定保留':'确定舍弃';

          const cancel=document.createElement('button');cancel.type='button';cancel.className='small-action';cancel.textContent='取消';cancel.style.marginLeft='10px';cancel.onclick=()=>confirmation.remove();

          execute.onclick=async()=>{for(const b of box.querySelectorAll('.ui-actions button,.review-confirmation button'))b.disabled=true;question.textContent='正在处理，请稍候…';

            try{const result=await requestJSON(`/api/memory/${id}/review-decision`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action,version:d.review_version,confirmed:true})});question.textContent=result.text;await openRecord(id);notify(result.text);Promise.allSettled([load(),document.getElementById('pendingPanel').style.display==='block'?loadPending():Promise.resolve()]);}

            catch(e){question.textContent=e.message;notify(e.message);for(const b of box.querySelectorAll('.ui-actions button,.review-confirmation button'))b.disabled=false;}

          };

          confirmation.append(question,execute,cancel);box.append(confirmation);confirmation.scrollIntoView({block:'nearest',behavior:'smooth'});

        };actions.append(button);

      }box.append(actions);

    }

    if(focus){const n=nodes.find(n=>n.id===id);if(n){nebulaOriginalSelect(n);hidePanel();}}

  }catch(e){box.textContent=e.message;}

}

document.getElementById('recordDetailClose').onclick=()=>{detailGeneration++;document.getElementById('recordDetail').hidden=true;};

function filterSources(){
  const box=document.getElementById('sourcesList');
  const q=document.getElementById('sourceSearch').value.trim().toLocaleLowerCase();
  const scope=document.getElementById('sourceScope').value;
  const items=sourceCache.filter(it=>(!q||(it.text||'').toLocaleLowerCase().includes(q)||('#'+it.id).includes(q))&&(scope==='all'||(scope==='history'?it.history_only:!it.history_only)));
  box.replaceChildren();
  document.getElementById('sourceCount').textContent=`显示 ${items.length} 条，共 ${sourceCache.length} 条记录`;
  if(!items.length){const empty=document.createElement('p');empty.className='source-empty';empty.textContent='没有匹配的记录，换个关键词或范围试试。';box.append(empty);}
  for(const it of items){const card=resultCard(it,()=>openRecord(it.id));card.dataset.history=String(!!it.history_only);box.append(card);}
  box.scrollTop=0;
}

loadSources=async function(){
  const box=document.getElementById('sourcesList');box.textContent='正在读取…';
  try{const data=await requestJSON('/api/sources');sourceCache=data.items;filterSources();}
  catch(error){box.textContent=error.message;}
};
document.getElementById('sourceSearch').oninput=filterSources;
document.getElementById('sourceScope').onchange=filterSources;
let sourcesPreviousFocus=null;
document.getElementById('sourcesBtn').onclick=async()=>{
  sourcesPreviousFocus=document.activeElement;
  document.getElementById('sourcesPanel').style.display='flex';
  document.getElementById('sourceSearch').focus({preventScroll:true});
  await loadSources();
};
document.getElementById('sourcesClose').onclick=()=>{
  document.getElementById('sourcesPanel').style.display='none';
  if(sourcesPreviousFocus?.isConnected)sourcesPreviousFocus.focus({preventScroll:true});
};
document.getElementById('sourcesPanel').addEventListener('keydown',event=>{
  if(event.key==='Escape'&&document.getElementById('recordDetail').hidden){
    event.preventDefault();event.stopPropagation();document.getElementById('sourcesClose').click();
  }
});

// Use the active persona for memory editor labels.

let personaName='她';

requestJSON('/api/persona').then(d=>{if(d&&d.name)personaName=d.name;}).catch(()=>{});

function manualFields(){const pending=document.getElementById('manualMode').value==='pending',kind=document.getElementById('manualRetention').value;document.getElementById('manualConfirmedRow').hidden=pending;document.getElementById('manualRetentionRow').hidden=pending;document.getElementById('manualUntilRow').hidden=pending||kind!=='short';document.getElementById('manualSave').textContent=pending?'先留待整理':'确认记住';}

function openManual(item=null){manualPendingId=item?item.id:null;document.getElementById('manualTitle').textContent=item?'确认这条候选':`给${personaName}补充一条记忆`;document.getElementById('manualHint').textContent=`写清楚希望${personaName}记住的内容。手动补充会留记录，不冒充聊天原话。`;document.getElementById('manualText').value=item?item.text:'';document.getElementById('manualCategory').innerHTML=document.getElementById('fcat').innerHTML;document.getElementById('manualCategory').value=item?item.category:'其他';document.getElementById('manualMode').value='confirmed';document.getElementById('manualModeRow').hidden=!!item;document.getElementById('manualRetention').value='slow';document.getElementById('manualConfirmed').checked=false;document.getElementById('manualStatus').textContent='';document.getElementById('manualPanel').hidden=false;manualFields();document.getElementById('manualText').focus();}

document.getElementById('add').onclick=()=>openManual();document.getElementById('manualClose').onclick=()=>document.getElementById('manualPanel').hidden=true;document.getElementById('manualMode').onchange=manualFields;document.getElementById('manualRetention').onchange=manualFields;

document.getElementById('manualSave').onclick=async()=>{const button=document.getElementById('manualSave'),status=document.getElementById('manualStatus');const text=document.getElementById('manualText').value.trim(),mode=document.getElementById('manualMode').value,retention=document.getElementById('manualRetention').value,confirmed=document.getElementById('manualConfirmed').checked;

  if(!text)return status.textContent='先写下希望留下的内容。';if(mode==='confirmed'&&!confirmed)return status.textContent='请勾选确认，避免把随手草稿当成事实。';const local=document.getElementById('manualUntil').value;if(mode==='confirmed'&&retention==='short'&&!local)return status.textContent='请填写这件事的结束时间。';

  button.disabled=true;status.textContent='正在保存…';try{const data=await requestJSON(manualPendingId?`/api/pending/${manualPendingId}/confirm`:'/api/manual-memory',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text,category:document.getElementById('manualCategory').value,mode,retention,valid_until:local&&retention==='short'?new Date(local).toISOString():null,confirmed})});document.getElementById('manualPanel').hidden=true;notify(data.text);await load();if(document.getElementById('pendingPanel').style.display==='block')await loadPending();if(data.id&&data.enabled)await openRecord(data.id,true);}catch(e){status.textContent=e.message;}finally{button.disabled=false;}};

loadPending=async function(){const list=document.getElementById('pendingList'),review=document.getElementById('reviewList');list.textContent='正在读取…';try{const [data,rv,st]=await Promise.all([requestJSON('/api/pending'),requestJSON('/api/review'),requestJSON('/api/stats')]);list.replaceChildren();if(!data.items.length)list.textContent='现在没有待整理候选。';for(const it of data.items){const card=document.createElement('div');card.className='pitem';const p=document.createElement('p');p.textContent=it.text;const why=document.createElement('p');why.className='record-meta';why.textContent=it.reason?'留下的原因 / 待核对点：'+it.reason:'这条还没有确认进入聊天记忆。';const actions=document.createElement('div');actions.className='ui-actions';

  for(const [label,handler] of [['查看原话',async()=>{const d=await requestJSON(`/api/pending/${it.id}/detail`);const evidence=card.querySelector('.pending-evidence')||document.createElement('div');evidence.className='pending-evidence';evidence.replaceChildren();if(!d.evidence.length)evidence.textContent='旧候选没有带上完整原话。可以核对后手动确认，不会冒充已查到的聊天证据。';for(const e of d.evidence){const q=document.createElement('blockquote');q.textContent=(e.who||'')+'：'+e.text;evidence.append(q);}card.append(evidence);}],['确认收下',()=>openManual(it)],['不收录',async()=>{if(!confirm('保留候选处理记录，但不让这条进入聊天记忆？'))return;const d=await requestJSON(`/api/pending/${it.id}/dismiss`,{method:'POST'});notify(d.text);await loadPending();await load();}]]){const b=document.createElement('button');b.type='button';b.className='small-action';b.textContent=label;b.onclick=()=>Promise.resolve().then(handler).catch(e=>notify(e.message));actions.append(b);}card.append(p,why,actions);list.append(card);}

  const rd=st.review_detail||{};document.getElementById('reviewSummary').textContent=`真正待确认 ${st.review} 条`;review.replaceChildren();if(!rv.items.length)review.textContent='现在没有待评估/待复核。';for(const it of rv.items){review.append(resultCard({...it,history_only:true},()=>openRecord(it.id)));}

}catch(e){list.textContent=e.message;}};



const diaryOriginalLoad=loadDiary;

loadDiary=async function(){await diaryOriginalLoad();try{const d=await requestJSON('/api/diary-schedule');document.getElementById('diarySchedule').textContent=d.enabled?'每天23:30写睡前日记，回顾当天00:00到23:30。可以写心情、碎碎念、想说的话和愿望，不必抄成记忆清单。':'睡前日记尚未启用。';}catch(e){document.getElementById('diarySchedule').textContent=e.message;}};



for(const id of ['graphKind','graphLevel']){const el=document.getElementById(id);if(el)el.onchange=()=>load();}

load();loop();

if(new URLSearchParams(location.search).has('diary')) setTimeout(()=>document.getElementById('diaryBtn').click(),500);

if(new URLSearchParams(location.search).has('pending')) setTimeout(()=>document.getElementById('pendingBtn').click(),400);

if(new URLSearchParams(location.search).has('sources')) setTimeout(()=>document.getElementById('sourcesBtn').click(),400);



// Refresh visible read-only panels without resetting their scroll position.

setInterval(async () => {

  if (document.hidden) return;

  const panel = document.getElementById('sourcesPanel');

  if (panel && panel.style.display === 'block') {

    try {

      const d = await requestJSON('/api/sources');

      const before = JSON.stringify(sourceCache);

      sourceCache = d.items;

      if (before !== JSON.stringify(sourceCache)) filterSources();

    } catch (e) { document.getElementById('sourceCount').textContent = '刷新失败 ' + e.message; }

  }

}, 15000);

