/* Three presentations share one emotion state and the existing ledger endpoint. */
(() => {
  'use strict';
  const root = document.getElementById('moodView');
  if (!root) return;
  const dims = ['joy','anger','sadness','fear','affection','aversion','desire'];
  const names = ['喜','怒','哀','惧','爱','恶','欲'];
  const full = ['喜悦','愤怒','低落','担心','爱意','厌恶','渴望'];
  const positions = [[40,15],[76,24],[84,58],[66,80],[34,70],[14,46],[18,18]];
  const storageKey = 'novira.emotion.design';
  let design = 'constellation', storageRestricted = false, designRevision = 0;
  try { const saved = localStorage.getItem(storageKey); if (['orbital','spectrum','constellation'].includes(saved)) design = saved; } catch {storageRestricted=true;}
  let preferenceLoading=storageRestricted&&parent!==window;
  let preferenceQueue=Promise.resolve(),preferenceCounter=0;
  const preferenceRequests=new Map();
  let values = null, baseline = null, summary = null, selected = 4, lastBefore = null;
  let revision = 0, submittedRevision = -1, dirty = false, writing = false, queued = null, builtDesign = '';
  let armTimer = null, initialRead = null;
  const chart = document.getElementById('moodRadar');
  const picker = document.getElementById('emotionDesign');
  const buttons = document.getElementById('moodBars');
  const range = document.getElementById('emotionRange');
  const number = document.getElementById('emotionNumber');
  const status = document.getElementById('affectSaved');
  const retry = document.getElementById('emotionRetry');
  const reset = document.getElementById('resetAffect');
  const undo = document.getElementById('undoAffect');
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const valid = v => v && dims.every(k => typeof v[k] === 'number' && Number.isFinite(v[k]) && v[k] >= 0 && v[k] <= 1);
  buttons.innerHTML = dims.map((key,i) => `<button type="button" class="np-dimension" data-dim="${key}" aria-pressed="${i===selected}" disabled>${names[i]}<span id="v-${key}">—</span></button>`).join('');

  async function readJSON(path) {
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),15000);
    try {
      const response=await sharedFetch(path,{cache:'no-store',signal:controller.signal});
      const data=await response.json();
      if(!response.ok)throw Error('Emotion read failed');
      return data;
    } finally {clearTimeout(timer);}
  }

  function framePreference(action, choice) {
    return new Promise((resolve,reject)=>{
      const requestId='emotion-view-'+Date.now()+'-'+(++preferenceCounter);
      const timer=setTimeout(()=>{preferenceRequests.delete(requestId);reject(Error('Preference response timeout'));},8000);
      preferenceRequests.set(requestId,{resolve,reject,timer});
      parent.postMessage({channel:'novira-emotion-view',requestId,action,design:choice},'*');
    });
  }
  window.addEventListener('message',event=>{
    if(event.source!==parent||event.data?.channel!=='novira-emotion-view')return;
    const pending=preferenceRequests.get(event.data.requestId);if(!pending)return;
    clearTimeout(pending.timer);preferenceRequests.delete(event.data.requestId);
    const result=event.data.result;
    if(result?.ok&&['orbital','spectrum','constellation'].includes(result.design))pending.resolve(result.design);
    else pending.reject(Error('Preference save failed'));
  });

  function render() {
    root.dataset.design = design;
    picker.querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.design === design)));
    range.disabled = number.disabled = !values || preferenceLoading;
    reset.disabled = !values || !baseline || preferenceLoading;
    undo.disabled = !values || !lastBefore || writing;
    if (!values || preferenceLoading) { chart.innerHTML = '<p class="np-empty">正在读取情绪…</p>'; return; }
    const dominant = dims.reduce((best,k) => values[k] > values[best] ? k : best, dims[0]);
    const primaryName=summary?.name || full[dims.indexOf(dominant)],primaryValue=summary?.value ?? values[dominant];
    root.querySelectorAll('[data-primary-name]').forEach(n => n.textContent = primaryName);
    root.querySelectorAll('[data-primary-value]').forEach(n => n.textContent = primaryValue.toFixed(2));
    root.querySelector('[data-selected-name]').textContent = full[selected];
    root.querySelector('[data-selected-value]').textContent = values[dims[selected]].toFixed(2);
    root.querySelector('.np-selected-label').textContent = names[selected];
    range.value = values[dims[selected]];
    range.style.setProperty('--np-percent', (values[dims[selected]] * 100) + '%');
    range.setAttribute('aria-label', full[selected] + '强度');
    range.setAttribute('aria-valuetext', values[dims[selected]].toFixed(2));
    if (document.activeElement !== number) number.value = values[dims[selected]].toFixed(2);
    number.setAttribute('aria-label', full[selected] + '精确数值');
    buttons.querySelectorAll('button').forEach((b,i) => {
      b.disabled = false; b.setAttribute('aria-pressed', String(i === selected));
      b.querySelector('span').textContent = values[dims[i]].toFixed(2);
    });
    if (design === 'orbital') {
      const accent = getComputedStyle(root).getPropertyValue('--em-accent').trim();
      const point = (i,f) => { const a = -Math.PI/2+i*2*Math.PI/7; return [220+Math.cos(a)*131*f,181+Math.sin(a)*131*f]; };
      let svg = '<svg viewBox="0 0 440 390" class="np-orbit-chart" role="img" aria-label="七维情绪星盘，内轨为零，外轨为一"><defs><radialGradient id="emotionHalo"><stop offset="0" stop-color="'+accent+'" stop-opacity=".09"/><stop offset="1" stop-color="'+accent+'" stop-opacity="0"/></radialGradient></defs><circle cx="220" cy="181" r="148" fill="url(#emotionHalo)"/>';
      [0,.25,.5,.75,1].forEach(f => { svg += `<circle cx="220" cy="181" r="${45+86*f}" fill="none" stroke="${accent}" stroke-opacity="${f===1?0.25:0.11}" stroke-width=".7"/>`; });
      dims.forEach((k,i) => {
        const end = point(i,1), start = point(i,45/131), p = point(i,(45+86*values[k])/131), label = point(i,1.23);
        svg += `<line x1="${start[0]}" y1="${start[1]}" x2="${end[0]}" y2="${end[1]}" stroke="${accent}" stroke-opacity=".10" stroke-width=".6"/><circle cx="${p[0]}" cy="${p[1]}" r="${i===selected?4.2:2.5}" fill="${accent}" opacity="${i===selected?1:.7}"/><text x="${label[0]}" y="${label[1]}" text-anchor="${label[0]<180?'end':label[0]>260?'start':'middle'}" dominant-baseline="middle">${names[i]}</text>`;
      });
      svg += `<polygon points="${dims.map((k,i)=>point(i,(45+86*values[k])/131).join(',')).join(' ')}" fill="${accent}" fill-opacity=".08" stroke="${accent}" stroke-width="1" stroke-opacity=".7"/><circle cx="220" cy="181" r="37" class="np-orbit-center"/><text class="np-chart-name" x="220" y="178" text-anchor="middle">${esc(primaryName)}</text><text class="np-chart-value" x="220" y="203" text-anchor="middle">${primaryValue.toFixed(2)}</text><text class="np-chart-tick" x="232" y="43">1.00</text><text class="np-chart-tick" x="230" y="132">0</text></svg>`;
      chart.innerHTML = svg;
    } else if (design === 'spectrum') {
      if (builtDesign !== design) chart.innerHTML = `<div class="np-spectrum-field">${dims.map((k,i)=>`<label class="np-light-column"><span class="np-light-space"><span class="np-light-axis"></span><span class="np-light-shaft"></span><input type="range" min="0" max="1" step="0.01" data-dim="${k}" aria-label="${full[i]}强度"></span><span class="np-light-name">${names[i]}</span><output class="np-light-number"></output></label>`).join('')}</div>`;
      chart.querySelectorAll('.np-light-column').forEach((n,i) => {
        n.style.setProperty('--em-value',values[dims[i]]); n.querySelector('output').textContent=values[dims[i]].toFixed(2);
        n.querySelector('input').value=values[dims[i]];n.querySelector('input').setAttribute('aria-valuetext',values[dims[i]].toFixed(2));
      });
    } else {
      if (builtDesign !== design) {
        chart.innerHTML = '<div class="np-star-map" role="group" aria-label="七维情绪星图，光点大小表示强度"></div>';
        const map = chart.firstElementChild;
        for (let i=0;i<78;i++) {
          const speck=document.createElement('span');speck.className='np-sky-speck';speck.style.left=((i*43.13+4)%97)+'%';speck.style.top=((i*27.71+2)%95)+'%';speck.style.opacity=String(.1+(i%5)*.055);map.append(speck);
        }
        const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 100 100');svg.setAttribute('preserveAspectRatio','none');svg.setAttribute('class','np-star-lines');svg.setAttribute('aria-hidden','true');
        for(let i=0;i<positions.length-1;i++) {
          const line=document.createElementNS('http://www.w3.org/2000/svg','line');line.setAttribute('x1',positions[i][0]);line.setAttribute('y1',positions[i][1]);line.setAttribute('x2',positions[i+1][0]);line.setAttribute('y2',positions[i+1][1]);line.setAttribute('stroke','currentColor');line.setAttribute('stroke-width','.16');svg.append(line);
        }
        map.append(svg);
        dims.forEach((k,i) => {
          const b=document.createElement('button');b.type='button';b.className='np-star-button';b.dataset.dim=k;b.style.left=positions[i][0]+'%';b.style.top=positions[i][1]+'%';b.innerHTML='<span class="np-star-core"></span><span></span>';map.append(b);
        });
      }
      chart.querySelectorAll('.np-star-button').forEach((b,i) => {
        b.style.setProperty('--em-value',values[dims[i]]);b.setAttribute('aria-pressed',String(i===selected));b.setAttribute('aria-label',full[i]+'，强度 '+values[dims[i]].toFixed(2));b.lastElementChild.textContent=names[i]+' '+values[dims[i]].toFixed(2);
      });
    }
    builtDesign = design;
  }

  async function save(note) {
    if (!values) return;
    queued = {dimensions:{...values},revision,note};
    if (writing) return;
    writing = true; render();
    while (queued) {
      const job=queued;queued=null;status.textContent='正在保存…';status.dataset.state='saving';retry.hidden=true;
      const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),15000);
      try {
        const response=await sharedFetch('/api/affect/adjust',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({dimensions:job.dimensions}),signal:controller.signal,nebulaFeedbackHandled:true});
        const data=await response.json();
        if (!response.ok || data.ok !== true || !valid(data.dimensions)) throw Error('Emotion save failed');
        if (valid(data.before)) lastBefore={...data.before};
        if (job.revision===revision) {
          values={...data.dimensions};dirty=false;
          summary=typeof data.intensity==='number'&&Number.isFinite(data.intensity)?{name:NebulaLabels.text(data.primary_emotion,'emotion'),value:data.intensity}:null;
          status.textContent=job.note || '已保存';status.dataset.state='saved';
          document.getElementById('moodKicker').textContent='已写入当前心情';
          window.dispatchEvent(new CustomEvent('novira:emotion-saved',{detail:data}));
          if (document.activeElement===number) number.value=values[dims[selected]].toFixed(2);
        }
      } catch {
        if (!queued) {status.textContent='保存未确认，请重试';status.dataset.state='error';retry.hidden=false;}
      } finally {clearTimeout(timer);}
      render();
    }
    writing=false;render();
  }

  async function loadMood() {
    if (dirty || writing || root.contains(document.activeElement) && document.activeElement.matches('input')) return;
    if (initialRead) return initialRead;
    const started=revision;
    initialRead=(async()=>{
      try {
        const data=await readJSON('/api/affect');
        if (!valid(data.dimensions)) throw Error('Emotion read failed');
        if (started!==revision || dirty || writing) return;
        values={...data.dimensions};if(valid(data.baseline)) baseline={...data.baseline};
        summary=typeof data.intensity==='number'&&Number.isFinite(data.intensity)?{name:NebulaLabels.text(data.primary_emotion,'emotion'),value:data.intensity}:null;
        document.getElementById('moodKicker').textContent=data.updated_at ? new Date(data.updated_at).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false})+' 更新' : '初始基线';
        if(status.dataset.state==='error'&&!dirty){status.textContent='';retry.hidden=true;}
        render();
      } catch {
        if(!values) chart.innerHTML='<p class="np-empty">暂时无法读取情绪</p>';
        status.textContent='读取失败，请重试';status.dataset.state='error';retry.hidden=false;
      } finally {initialRead=null;}
    })();
    return initialRead;
  }

  async function loadRecords() {
    const trace=document.getElementById('moodTrace'),waiting=document.getElementById('moodWaiting');
    await Promise.allSettled([
      (async()=>{
        try {
          const data=await readJSON('/api/affect/trace');
          if(!Array.isArray(data.items)) throw Error('Emotion history read failed');
          trace.innerHTML=data.items.slice(0,6).map(item=>{
            let key=null,delta=0;
            dims.forEach(k=>{const n=Number(item.after?.[k]||0)-Number(item.before?.[k]||0);if(Math.abs(n)>Math.abs(delta)){key=k;delta=n;}});
            const when=item.at ? new Date(item.at).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',hour12:false}) : '';
            const who=({'他':'他','群友':'群友','私聊来人':'私聊','不确定':'来源不确定'})[item.speaker]||'';
            const appraisal=typeof item.appraisal==='object' ? item.appraisal?.appraisal : item.appraisal;
            return `<li><div class="np-event-meta"><time>${esc(when)}</time>${who?'<span>'+esc(who)+(item.sender?' '+esc(item.sender):'')+'</span>':''}${key&&Math.abs(delta)>=.005?'<strong>'+names[dims.indexOf(key)]+' '+(delta>=0?'+':'')+delta.toFixed(2)+'</strong>':''}</div><p>${esc(item.text||item.summary||appraisal||'等待中的情绪累积')}</p></li>`;
          }).join('') || '<li class="np-empty">还没有变化记录</li>';
        } catch {trace.innerHTML='<li class="np-empty">变化记录暂时无法读取</li>';}
      })(),
      (async()=>{
        try {
          const data=await readJSON('/api/affect/waiting');
          const rows=data.items||data.waiting||(data.row?[data.row]:[]);
          if(!Array.isArray(rows)) throw Error('Invalid emotion waiting data');
          waiting.innerHTML=rows.slice(0,6).map(item=>'<li><span>'+esc(({'waiting':'等待中','paused':'暂停中'})[item.status]||'等待中')+'</span><p>'+esc(item.text||item.summary||item.reason||'')+'</p></li>').join('') || '<li class="np-empty">此刻，没有悬着的事。</li>';
        } catch {waiting.innerHTML='<li class="np-empty">等待事项暂时无法读取</li>';}
      })()
    ]);
  }

  picker.addEventListener('click',event=>{
    const b=event.target.closest('button[data-design]');if(!b)return;
    design=b.dataset.design;designRevision++;preferenceLoading=false;
    try{localStorage.setItem(storageKey,design);}catch{
      const choice=design;
      preferenceQueue=preferenceQueue.catch(()=>{}).then(()=>framePreference('set',choice)).catch(()=>window.ngToast?.('外观已切换，偏好未能保存，请重新选择。','bad'));
    }
    render();
  });
  root.addEventListener('click',event=>{
    const b=event.target.closest('button[data-dim]');if(!b||!values)return;
    selected=dims.indexOf(b.dataset.dim);render();
  });
  root.addEventListener('input',event=>{
    const input=event.target;
    if (!values || !input.matches('#emotionRange,#emotionNumber,.np-light-space input')) return;
    if(input.value===''||!Number.isFinite(Number(input.value)))return;
    const key=input.dataset.dim||dims[selected];
    values[key]=Math.min(1,Math.max(0,Number(input.value)));summary=null;revision++;dirty=true;
    status.textContent='调整中';status.dataset.state='draft';render();
  });
  root.addEventListener('change',event=>{
    if(!values||!event.target.matches('#emotionRange,#emotionNumber,.np-light-space input'))return;
    if(event.target===number) number.value=values[dims[selected]].toFixed(2);
    if(!dirty||revision===submittedRevision)return;
    submittedRevision=revision;
    save();
  });
  reset.addEventListener('click',()=>{
    if(!baseline)return;
    if(reset.dataset.armed!=='true'){
      reset.dataset.armed='true';reset.textContent='再点一次确认';clearTimeout(armTimer);
      armTimer=setTimeout(()=>{reset.dataset.armed='false';reset.textContent='恢复基线';},4000);return;
    }
    clearTimeout(armTimer);reset.dataset.armed='false';reset.textContent='恢复基线';
    values={...baseline};summary=null;revision++;dirty=true;render();save('已恢复基线');
  });
  undo.addEventListener('click',()=>{if(!lastBefore)return;values={...lastBefore};summary=null;revision++;dirty=true;render();save('已撤销修改');});
  retry.addEventListener('click',()=>{if(dirty)save();else{loadMood();loadRecords();}});
  window.addEventListener('xiaop:mood',()=>{loadMood();loadRecords();});
  (window.__xiaopRefreshers=window.__xiaopRefreshers||[]).push(loadMood);
  render();loadMood();loadRecords();
  if(storageRestricted&&parent!==window){
    framePreference('get').then(saved=>{if(!designRevision)design=saved;}).catch(()=>{}).finally(()=>{preferenceLoading=false;render();});
  }
})();
