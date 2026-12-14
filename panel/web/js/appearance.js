/* Novira: display preferences only. Same theme IDs as 1.4.8. */
(() => {
  'use strict';
  if (window.NebulaAppearance) return;
  const root=document.documentElement, body=document.body;
  const login=body.classList.contains('novira-login');
  const immersive=body.classList.contains('nocturne-immersive');
  const energy=body.id==='energyPage';
  const themes=Object.freeze({
    dust:{name:'深空',night:'#0a0e16',surface:'#171a23',raised:'#20232c',accent:'#efd39f',bright:'#ffebcc',paper:'#fff9ee',quiet:'#b7b8c2',mist:'#ac8552',border:'#dfc39830'},
    galaxy:{name:'银河',night:'#070e20',surface:'#101f3d',raised:'#1a2e50',accent:'#a9d6ff',bright:'#e0eeff',paper:'#f0f8ff',quiet:'#aec0df',mist:'#5078cb',border:'#b5d9ff34'},
    nebula:{name:'幻境',night:'#120e22',surface:'#291c3a',raised:'#37254a',accent:'#ffbde8',bright:'#ffe1fa',paper:'#fff2fc',quiet:'#d0bddf',mist:'#b861b9',border:'#f1b9ff38'},
    constellation:{name:'极光',night:'#07141d',surface:'#102a36',raised:'#1b3944',accent:'#88f0da',bright:'#cdfff6',paper:'#e9ffff',quiet:'#adccd3',mist:'#298388',border:'#93e1d537'}
  });
  const key='novira.appearance.149';
  const reduced=matchMedia('(prefers-reduced-motion: reduce)');
  const sheet=document.createElement('link');
  sheet.rel='stylesheet';sheet.href='/web/css/appearance.css?v=149';document.head.append(sheet);
  const lights=['night','dawn','day','dusk','auto'];
  function normalize(data){
    return {theme:Object.hasOwn(themes,data?.theme)?data.theme:'dust',
      motion:typeof data?.motion==='boolean'?data.motion:true,
      light:lights.includes(data?.light)?data.light:'night'};
  }
  let cached;
  try{cached=JSON.parse(localStorage.getItem(key))}catch{}
  if(login&&body.dataset.sky)cached={theme:body.dataset.sky,light:body.dataset.light,motion:false};
  let saved=normalize(cached),current={...saved},writing=false,loadingError='',serial=0;
  let dialog,opener,preview=null,frame=0,count=0,last=0;
  const clock=()=>{const h=new Date().getHours();return h<5?'night':h<8?'dawn':h<17?'day':h<20?'dusk':'night'};
  const cache=()=>{try{localStorage.setItem(key,JSON.stringify(saved))}catch{}};
  // A light decorative layer never runs underneath a dedicated scene.
  const sky=document.createElement('div');
  sky.id='nv-atmosphere';sky.setAttribute('aria-hidden','true');
  if(!immersive&&!energy)body.prepend(sky);
  const canvas=document.createElement('canvas');
  canvas.id='nebula-appearance-background';
  const ctx=!immersive&&!energy&&!login?canvas.getContext('2d'):null;
  if(ctx)sky.append(canvas);
  let seed=481;
  const random=()=>((seed=seed*16807%2147483647)/2147483647);
  const stars=Array.from({length:138},()=>[random(),random(),.46+random()*.96,random()*6.28]);
  function draw(t){
    if(!ctx)return;
    const w=canvas.width,h=canvas.height;
    ctx.clearRect(0,0,w,h);
    ctx.fillStyle=themes[current.theme].bright;
    const i=Object.keys(themes).indexOf(current.theme);
    stars.forEach(([u,v,r,p])=>{
      const a=p+t*.00013;
      const x=u*w+Math.sin(a)*(i===1?16:5),y=v*h+Math.cos(a)*(i===2?10:3);
      ctx.globalAlpha=.25+.18*Math.sin(t*.00073+p);
      ctx.beginPath();ctx.arc(x,y,r,0,Math.PI*2);ctx.fill();
    });
    count++;
  }
  function tick(now){
    if(now-last>80){last=now;draw(now)}
    frame=requestAnimationFrame(tick);
  }
  function syncMotion(){
    if(frame)cancelAnimationFrame(frame);
    frame=0;
    const custom=immersive||energy||body.classList.contains('instarmap')||
      (body.classList.contains('nocturne-dashboard')&&document.querySelector('#overviewView')?.hidden);
    body.classList.toggle('nv-standalone-scene',!!custom);
    const run=!custom&&current.motion&&!reduced.matches&&!document.hidden;
    root.dataset.nvMotion=run?'on':'off';
    if(!ctx||custom||document.hidden)return;
    canvas.width=innerWidth;canvas.height=innerHeight;draw(0);
    if(run)frame=requestAnimationFrame(tick);
  }
  function syncButton(){
    const btn=document.querySelector('.nv-appearance');
    if(!btn)return;
    btn.disabled=false;
    btn.querySelector('span').textContent=themes[current.theme].name;
    btn.setAttribute('aria-label','外观 · '+themes[current.theme].name);
    btn.setAttribute('aria-expanded',String(!!dialog?.open));
  }
  function setLight(){
    root.dataset.nvLight=current.light==='auto'?clock():current.light;
  }
  function apply(value){
    current=normalize(value);
    const p=themes[current.theme];
    root.dataset.appearance=current.theme;
    setLight();
    Object.entries({'--night':p.night,'--surface':p.surface,'--surface-raised':p.raised,'--paper':p.paper,
      '--gold':p.accent,'--gold-bright':p.bright,'--quiet':p.quiet,'--border':p.border,'--appearance-mist':p.mist,
      '--nv-art':'url("/web/assets/nv-'+current.theme+'.webp")'}).forEach(([k,v])=>root.style.setProperty(k,v));
    syncButton();syncMotion();
    dispatchEvent(new CustomEvent('nebula:appearance-change',{detail:{...current}}));
  }
  async function request(options={}){
    const abort=new AbortController(),limit=setTimeout(()=>abort.abort(),8500);
    try{
      const response=await fetch('/api/appearance',{...options,cache:'no-store',signal:abort.signal,nebulaFeedbackHandled:true});
      if(!response.ok)throw Error();
      const data=await response.json();
      if(!data.ok||!Object.hasOwn(themes,data.theme))throw Error();
      return normalize(data);
    }finally{clearTimeout(limit)}
  }
  async function refresh(){
    if(writing||login)return {...saved};
    const id=++serial;
    try{
      const data=await request();
      if(id!==serial)return {...saved};
      saved=data;loadingError='';cache();apply(saved);
    }catch{
      if(id===serial)loadingError='未能读取外观。重新选择后可再次保存。';
    }
    return {...saved}
  }
  async function save(value){
    if(writing)throw Error('正在保存，请稍候。');
    writing=true;serial++;
    try{
      saved=await request({method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(normalize(value))});
      cache();loadingError='';apply(saved);return {...saved};
    }catch{
      apply(saved);throw Error('外观未能保存，请重试。');
    }finally{writing=false}
  }
  apply(saved);
  if(login){
    if(current.light==='auto')setInterval(setLight,60000);
    return;
  }
  const ready=refresh();
  const buttons=()=>dialog.querySelectorAll('[data-pick]');
  function update(){
    buttons().forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.pick===saved.theme)));
    dialog.querySelector('input').checked=saved.motion;
    dialog.querySelector('select').value=saved.light;
    dialog.querySelector('output').textContent=loadingError;
  }
  async function commit(change,finish){
    if(writing)return;
    preview=null;
    const next={...saved,...change};
    apply(next);
    const controls=dialog.querySelectorAll('button,input,select');
    controls.forEach(b=>b.disabled=true);
    dialog.querySelector('output').textContent='正在保存…';
    try{
      await save(next);
      update();
      if(finish)dialog.close();
    }catch(e){update();dialog.querySelector('output').textContent=e.message}
    finally{controls.forEach(b=>b.disabled=false)}
  }
  function createPicker(){
    dialog=document.createElement('dialog');
    dialog.id='nv-looks';
    dialog.setAttribute('aria-labelledby','nv-looks-title');
    dialog.innerHTML='<div class="nv-pick-head"><strong id="nv-looks-title">外观</strong><button type="button" aria-label="关闭外观" autofocus>×</button></div>'+
      '<div class="nv-picks">'+Object.entries(themes).map(([id,t])=>'<button type="button" data-pick="'+id+'" style="--pic:url(/web/assets/nv-'+id+'.webp)">'+t.name+'</button>').join('')+'</div>'+
      '<div class="nv-lights"><label>动态背景<input type="checkbox" role="switch"><i aria-hidden="true"></i></label>'+
      '<select aria-label="光照时段"><option value="night">夜晚</option><option value="dawn">清晨</option><option value="day">白天</option><option value="dusk">黄昏</option><option value="auto">随昼夜变化</option></select></div><output role="status"></output>';
    body.append(dialog);
    const leave=()=>{if(preview&&!writing){preview=null;apply(saved)}};
    for(const b of buttons()){
      const hover=()=>{if(!writing&&dialog.open){preview=b.dataset.pick;apply({...saved,theme:preview})}};
      b.onpointerenter=e=>{if(e.pointerType==='mouse')hover()};
      b.onpointerleave=leave;
      b.onfocus=()=>{if(b.matches(':focus-visible'))hover()};
      b.onblur=leave;
      b.onclick=()=>commit({theme:b.dataset.pick},true);
    }
    dialog.querySelector('input').onchange=e=>commit({motion:e.target.checked},false);
    dialog.querySelector('select').onchange=e=>commit({light:e.target.value},false);
    dialog.querySelector('button').onclick=()=>dialog.close();
    dialog.oncancel=e=>{if(writing)e.preventDefault()};
    dialog.onclose=()=>{leave();syncButton();opener?.focus({preventScroll:true})};
    dialog.onclick=e=>{
      if(writing||e.target!==dialog)return;
      const r=dialog.getBoundingClientRect();
      if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)dialog.close();
    };
  }
  async function open(button){
    await ready;
    if(!button?.isConnected||dialog?.open)return;
    opener=button;
    if(!dialog)createPicker();
    update();
    const overview=document.querySelector('#overviewView:not([hidden])');
    if(overview)overview.scrollTop=0;
    const header=overview?.querySelector('.nocturne-overview-header');
    dialog.style.setProperty('--pick-y',(header?.getBoundingClientRect().bottom||72)+'px');
    dialog.showModal();syncButton();
  }
  window.NebulaAppearance=Object.freeze({themes,ready,save,preview:apply,open,syncButton,
    get settings(){return {...saved}},get current(){return {...current}},get error(){return loadingError},
    get animationRunning(){return !!frame},get paintCount(){return count}});
  function init(){
    syncButton();syncMotion();
    const button=document.querySelector('.nv-appearance'),url=new URL(location.href);
    if(button&&url.searchParams.get('appearance')==='open'){
      open(button);
      url.searchParams.delete('appearance');
      try{history.replaceState(history.state,'',url)}catch{}
    }
  }
  if(document.readyState==='complete')init();else addEventListener('load',init,{once:true});
  const view=document.getElementById('overviewView');
  if(view)new MutationObserver(syncMotion).observe(view,{attributes:true,attributeFilter:['hidden']});
  new MutationObserver(records=>{
    if(records.some(r=>r.oldValue?.split(' ').includes('instarmap')!==body.classList.contains('instarmap')))syncMotion();
  }).observe(body,{attributes:true,attributeFilter:['class'],attributeOldValue:true});
  addEventListener('resize',syncMotion);
  reduced.addEventListener('change',syncMotion);
  document.addEventListener('visibilitychange',()=>{setLight();syncMotion()});
  addEventListener('pagehide',()=>{cancelAnimationFrame(frame);frame=0});
  addEventListener('pageshow',e=>{if(e.persisted){if(dialog?.open)dialog.close();refresh();syncMotion()}});
  addEventListener('storage',e=>{if(e.key===key&&!writing&&!dialog?.open)refresh()});
  setInterval(()=>{if(current.light==='auto'&&!document.hidden)setLight()},60000);
})();
