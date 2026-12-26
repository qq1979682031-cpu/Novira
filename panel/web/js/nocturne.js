/* Shared navigation and presentation; data and actions remain owned by each page. */
(() => {
  'use strict';
  const page = location.pathname;
  const productName = '星芽 · Novira';
  const home = page === '/' || /index(?:\.v2)?\.html$/.test(page) || page === '/preview';
  const immersive = page === '/starmap' || /starmap\.html$/.test(page);
  if (home) document.title = productName;
  else if (!document.title.includes(productName)) document.title += ' · ' + productName;
  document.documentElement.classList.add('nocturne-theme');
  document.body.classList.add('nocturne', home ? 'nocturne-dashboard' : 'nocturne-document');
  document.body.dataset.nebulaPage=page.slice(1)||'home';
  const appearanceScript = document.createElement('script');
  appearanceScript.src = '/web/js/appearance.js?v=149';
  document.head.append(appearanceScript);
  if (immersive) { document.body.classList.add('nocturne-immersive'); return; }
  const icon = (type) => {
    const paths = {
      home:'<path d="m3 10 9-7 9 7v10H3z"/><path d="M9 20v-7h6v7"/>',
      star:'<path d="m12 2 2.8 7.2L22 12l-7.2 2.8L12 22l-2.8-7.2L2 12l7.2-2.8z"/>',
      mood:'<circle cx="12" cy="12" r="8"/><path d="M8 14c2 3 6 3 8 0M8 9h.01M16 9h.01"/>',      judge:'<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 8h8M8 12h5M8 16h3"/>',      energy:'<path d="M12 3 6 13h5l-1 8 7-11h-5z"/>',      studio:'<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="1.6"/><path d="m4 17 5-4 4 3 3-3 4 4"/>',
      rules:'<path d="M4 6h16M4 12h16M4 18h10"/>',
      wishes:'<path d="M20 5c-4-4-8 1-8 1S8 1 4 5s0 9 8 15C20 14 24 9 20 5Z"/>',
      diary:'<path d="M4 3h16v18H4zM8 3v18M11 8h6M11 12h6"/>',
      settings:'<path d="M4 6h16M4 12h16M4 18h16"/><circle cx="9" cy="6" r="2"/><circle cx="15" cy="12" r="2"/><circle cx="9" cy="18" r="2"/>',
      more:'<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>'
    };
    return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[type] || paths.more}</svg>`;
  };
  const links = [
    ['home','概览','/','overview'],['star','记忆星河','/?view=star','star'],['mood','情绪','/?view=mood','mood'],
    ['judge','判定卡','/understanding'],['energy','精力','/energy'],
    ['rules','相处调整','/behavior'],['wishes','愿望与约定','/wishes'],['diary','日记','/diary'],['studio','画室','/studio']
  ];
  const extra = [
    ['相处与表达',[['聊天偏好','/prompt'],['人格','/persona'],['用户画像','/profile'],['相处成长','/learning']]],
    ['内容与记忆',[['表情库','/memes'],['导入旧记忆','/import'],['学到的知识','/lessons'],['记忆总览','/overview'],['处理记录','/pending'],['注入追踪','/trace']]],
    ['后台管理',[['后台用量','/budget'],['运行状态','/status'],['自检','/selfcheck'],['更新日志','/changelog']]]
  ];
  let rail = home ? document.getElementById('rail') : null;
  const original = rail ? [...rail.querySelectorAll('.rail-item')] : [];
  const foot = rail?.querySelector('.rail-foot');
  const hiddenActions = rail ? [...rail.querySelectorAll('button[hidden]')] : [];
  if (!rail) { rail = document.createElement('nav'); rail.id = 'nocturne-rail'; document.body.prepend(rail); }
  rail.classList.add('nocturne-rail'); rail.setAttribute('aria-label','主导航');
  const brand = document.createElement('a'); brand.className='nocturne-brand';brand.href='/';brand.setAttribute('aria-label','星芽 · Novira 首页');brand.title=productName;brand.innerHTML='<i class="nocturne-orbit" aria-hidden="true"></i><span class="nocturne-brand-name">星芽</span><span class="nocturne-brand-en">NOVIRA</span>';
  if (home) brand.addEventListener('click', event => {
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const overview = rail.querySelector('[data-view="overview"]');
    if (!overview) return;
    event.preventDefault();
    overview.click();
    const url = new URL(location.href);
    url.searchParams.delete('view');
    history.replaceState(history.state, '', url);
    window.scrollTo({top:0,left:0,behavior:'instant'});
  });
  const nav = document.createElement('div');nav.className='nocturne-primary';
  const primaryNodes = new Set();
  links.forEach(([id,label,href,view]) => {
    let item = home && view ? original.find(x=>x.dataset.view===view) : original.find(x=>x.getAttribute('href')===href);
    if (!item) { item=document.createElement('a');item.href=href; }
    item.classList.add('nocturne-link');item.innerHTML=icon(id)+`<span>${label}</span>`;
    if (page===href && !view) item.setAttribute('aria-current','page');
    if (!home && page===href) item.classList.add('is-active');
    primaryNodes.add(item);nav.append(item);
  });
  const more = document.createElement('button');more.type='button';more.className='nocturne-link nocturne-more';more.setAttribute('aria-expanded','false');more.setAttribute('aria-controls','nocturne-menu');more.innerHTML=icon('more')+'<span>更多</span>';
  const drawer=document.createElement('div');drawer.id='nocturne-menu';drawer.hidden=true;drawer.setAttribute('role','dialog');drawer.setAttribute('aria-label','全部功能');
  drawer.innerHTML='<div class="nocturne-menu-head"><div><small>星芽 · Novira</small><h2>全部功能</h2></div><button class="nocturne-menu-close" type="button" aria-label="关闭全部功能">×</button></div>';
  extra.forEach(([heading,items])=>{
    const section=document.createElement('section');const title=document.createElement('h3');title.textContent=heading;section.append(title);
    items.forEach(([label,href])=>{let item=original.find(x=>!primaryNodes.has(x)&&x.getAttribute('href')===href);if(!item){item=document.createElement('a');item.href=href;}item.textContent=label;item.className='nocturne-menu-link';if(page===href)item.setAttribute('aria-current','page');primaryNodes.add(item);section.append(item)});
    drawer.append(section);
  });
  const operations=original.filter(x=>!primaryNodes.has(x));
  if(operations.length){const section=document.createElement('section');section.innerHTML='<h3>记忆操作</h3>';operations.forEach(x=>{x.className='nocturne-menu-link';section.append(x)});drawer.append(section)}
  const settingsItem=document.createElement('a');
  settingsItem.className='nocturne-link';
  settingsItem.href='/settings';
  settingsItem.innerHTML=icon('settings')+'<span>设置</span>';
  if(page==='/settings')settingsItem.classList.add('is-active');
  rail.replaceChildren(brand,nav,more,settingsItem);
  hiddenActions.forEach(node=>rail.append(node));
  if (foot) {foot.classList.add('nocturne-version');rail.append(foot)}
  // Keep legacy action nodes inside the rail so delegated listeners still receive clicks.
  rail.append(drawer);
  const backdrop=document.createElement('button');backdrop.type='button';backdrop.className='nocturne-menu-backdrop';backdrop.hidden=true;backdrop.setAttribute('aria-label','关闭全部功能');document.body.append(backdrop);
  let previousFocus=null;
  const close=()=>{drawer.hidden=true;backdrop.hidden=true;more.setAttribute('aria-expanded','false');previousFocus?.focus()};
  more.onclick=()=>{if(!drawer.hidden)return close();previousFocus=document.activeElement;drawer.hidden=false;backdrop.hidden=false;more.setAttribute('aria-expanded','true');drawer.querySelector('button').focus()};
  drawer.querySelector('.nocturne-menu-close').onclick=close;backdrop.onclick=close;
  drawer.addEventListener('click',e=>{if(e.target.closest('.nocturne-menu-link'))close()});
  drawer.addEventListener('keydown',e=>{if(e.key==='Escape'){e.preventDefault();close()}if(e.key==='Tab'){const nodes=[...drawer.querySelectorAll('a,button')].filter(x=>!x.hidden);if(e.shiftKey&&document.activeElement===nodes[0]){e.preventDefault();nodes.at(-1).focus()}else if(!e.shiftKey&&document.activeElement===nodes.at(-1)){e.preventDefault();nodes[0].focus()}}});
  if (page==='/settings') document.body.classList.add('nocturne-settings');
  if (page==='/diary') document.body.classList.add('nocturne-diary');
  if (page==='/behavior') document.body.classList.add('nocturne-behavior');
  // Tables remain accessible in their own scroll region on narrow screens.
  const wrapTables=(node)=>node.querySelectorAll('table').forEach(table=>{if(!table.parentElement.classList.contains('nocturne-table')){const wrap=document.createElement('div');wrap.className='nocturne-table';wrap.tabIndex=0;wrap.setAttribute('role','region');wrap.setAttribute('aria-label','数据表格，可横向滚动');table.before(wrap);wrap.append(table)}});
  if(!home){wrapTables(document.body);new MutationObserver(records=>{records.forEach(r=>r.addedNodes.forEach(n=>{if(n.nodeType===1){if(n.tagName==='TABLE')wrapTables(n.parentElement);else wrapTables(n)}}))}).observe(document.body,{childList:true,subtree:true})}
  if (!home) return;
  const overview=document.getElementById('overviewView');
  if(overview){
    overview.classList.add('nocturne-overview');
    const head=overview.querySelector('.ov-head');
    const grid=overview.querySelector('.ov-grid');
    const cards=grid ? [...grid.children] : [];
    const recent=overview.querySelector('.ov-two');
    const conversation=recent?.firstElementChild;
    const status=recent?.lastElementChild;
    const diary=overview.querySelector('.ov-diary');
    const mood=overview.querySelector('.ov-mood')?.closest('article');
    const strip=overview.querySelector('#ovStrip');
    const forgetting=cards.find(card=>card.querySelector('#ovForgetBars'));
    const header=document.createElement('header');header.className='nocturne-overview-header';
    const heading=document.createElement('div');heading.className='nocturne-overview-heading';
    const title=document.createElement('h1');title.textContent='概览';
    if(head){heading.append(head);head.prepend(title)}else{heading.append(title)}
    const explore=document.createElement('button');explore.className='nocturne-overview-explore';explore.type='button';explore.textContent='查看记忆星河';
    explore.onclick=()=>rail.querySelector('[data-view=star]')?.click();
    header.append(heading,explore);
    const top=document.createElement('div');top.className='nocturne-overview-top';
    const metrics=document.createElement('div');metrics.className='nocturne-overview-metrics';
    const materials=cards.find(card=>card.querySelector('#ovShareTotal'));
    let materialSummary=null,fold=null;
    if(materials){
      materials.id='overviewMaterials';materials.classList.add('prompt-materials-card');
      materialSummary=document.createElement('article');materialSummary.className='ov-card prompt-summary-card';
      const label=document.createElement('h3');label.textContent='材料用量';
      const total=document.createElement('div');total.id='ovShareTotal';total.className='prompt-summary-estimates';
      const previous=materials.querySelector('#ovShareTotal');
      if(previous){while(previous.firstChild)total.append(previous.firstChild);previous.parentElement.remove()}
      const delta=document.createElement('p');delta.id='ovPromptSummaryDelta';delta.className='prompt-summary-delta';
      const link=document.createElement('button');link.type='button';link.className='prompt-summary-link';link.textContent='查看材料明细 ↓';link.setAttribute('aria-controls','overviewMaterials');
      fold=document.createElement('details');fold.className='nv-material-fold';
      const toggle=document.createElement('summary');toggle.textContent='材料构成与估算差额';
      fold.append(toggle,materials);
      link.setAttribute('aria-expanded','false');
      fold.ontoggle=()=>link.setAttribute('aria-expanded',String(fold.open));
      link.onclick=()=>{
        fold.open=true;
        toggle.focus({preventScroll:true});
        fold.scrollIntoView({block:'start',behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth'});
      };
      materialSummary.append(label,total,delta,link);
    }
    // Reuse each data-bearing card once, keeping its original refresh hooks.
    const order=['ovTodayTurns','ovActive','ovEnergy','ovSent','ovShareTotal','ovMood'];
    order.forEach(id=>{const card=id==='ovShareTotal'?materialSummary:cards.find(node=>node.querySelector('#'+id));if(card){card.style.removeProperty('grid-column');metrics.append(card)}});
    cards.filter(card=>card!==forgetting&&card!==materials&&!metrics.contains(card)).forEach(card=>metrics.append(card));
    const aside=document.createElement('aside');aside.className='nocturne-overview-aside';aside.setAttribute('aria-label','当前心情与能力状态');
    if(mood){mood.classList.add('nocturne-overview-mood');const h=mood.querySelector('h3');if(h?.firstChild?.nodeType===3)h.firstChild.textContent='她现在的心情 ';aside.append(mood)}
    if(status)aside.append(status);
    top.append(metrics,aside);
    const lower=document.createElement('div');lower.className='nocturne-overview-records';
    if(conversation){conversation.classList.add('nocturne-overview-conversation');lower.append(conversation)}
    if(diary){diary.classList.add('nocturne-overview-diary');lower.append(diary)}
    if(forgetting){forgetting.classList.add('nocturne-overview-forgetting');forgetting.style.removeProperty('grid-column')}
    overview.replaceChildren(header,top);
    if(strip)overview.append(strip);
    if(fold)overview.append(fold);
    if(forgetting)overview.append(forgetting);
    overview.append(lower);
    document.dispatchEvent(new Event('nebula:overview-layout'));

  }
  const view=new URLSearchParams(location.search).get('view');
  if(['star','mood'].includes(view))rail.querySelector(`[data-view="${view}"]`)?.click();
})();

// Reveal only after the shared navigation and layout are assembled.
document.documentElement.classList.remove('nocturne-pending', 'nocturne-load-failed');
