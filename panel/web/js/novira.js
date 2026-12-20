/* Novira navigation and presentation. Existing module handlers own every action. */
(() => {
  'use strict';
  const body = document.body;
  if (body.classList.contains('nocturne-immersive')) {
    document.documentElement.classList.remove('novira-pending');
    return;
  }
  const rail = document.querySelector('.nocturne-rail');
  if (!rail) {
    document.documentElement.classList.remove('novira-pending');
    return;
  }
  body.classList.add('novira');
  const home = body.classList.contains('nocturne-dashboard');
  const path = location.pathname;
  const groups = [
    {id:'home',label:'概览',href:'/',view:'overview',items:[['此刻','/'],['运行状态','/status'],['后台用量','/budget']]},
    {id:'mind',label:'理解',href:'/mind',items:[['理解概览','/mind'],['当前状态','/mind-state'],['行为记录','/mind-actions'],['判定卡','/understanding'],['理解记录','/mind-history'],['能力调度','/mind-tools'],['理解偏好','/mind-settings']]},
    {id:'memory',label:'记忆',href:'/?view=star',view:'star',items:[['记忆星河','/?view=star'],['记忆总览','/overview'],['导入旧记忆','/import'],['处理记录','/pending']]},
    {id:'relationship',label:'相处',href:'/behavior',items:[['相处调整','/behavior'],['愿望与约定','/wishes'],['用户画像','/profile'],['相处成长','/learning']]},
    {id:'state',label:'状态',href:'/?view=mood',view:'mood',items:[['情绪','/?view=mood'],['精力','/energy']]},
    {id:'life',label:'生活',href:'/diary',items:[['日记','/diary'],['画室','/studio'],['表情库','/memes'],['学到的知识','/lessons']]},
    {id:'settings',label:'设置',href:'/settings',items:[['功能设置','/settings'],['人格','/persona'],['聊天偏好','/prompt'],['自检','/selfcheck'],['注入追踪','/trace'],['更新日志','/changelog']]}
  ];
  const icons = {
    home:'<path d="m3 10 9-7 9 7v10H3z"/><path d="M9 20v-7h6v7"/>',
    mind:'<ellipse cx="12" cy="12" rx="7.7" ry="10.4" transform="rotate(43 12 12)"/><path d="M12 6.5Q13 11 17 12Q13 13 12 17.5Q11 13 7 12Q11 11 12 6.5Z"/><circle cx="19" cy="6" r="1.5" fill="currentColor"/>',
    memory:'<path d="m12 2 2.8 7.2L22 12l-7.2 2.8L12 22l-2.8-7.2L2 12l7.2-2.8z"/>',
    relationship:'<path d="M20 5c-4-4-8 1-8 1S8 1 4 5s0 9 8 15C20 14 24 9 20 5Z"/>',
    state:'<circle cx="12" cy="12" r="8"/><path d="M8 14c2 3 6 3 8 0M8 9h.01M16 9h.01"/>',
    life:'<path d="M4 3h16v18H4zM8 3v18M11 8h6M11 12h6"/>',
    settings:'<path d="M4 6h16M4 12h16M4 18h16"/><circle cx="9" cy="6" r="2"/><circle cx="15" cy="12" r="2"/><circle cx="9" cy="18" r="2"/>'
  };
  const original = [...rail.querySelectorAll('a,button')];
  const brand = rail.querySelector('.nocturne-brand');
  const more = rail.querySelector('.nocturne-more');
  const drawer = rail.querySelector('#nocturne-menu');
  const foot = rail.querySelector('.nocturne-version');
  const preserved = new Set([brand,more]);
  const row = document.createElement('div');
  row.className = 'nv-header-row';
  const primary = document.createElement('nav');
  primary.className = 'nv-primary';
  primary.setAttribute('aria-label','主要功能');
  const tabs = document.createElement('nav');
  tabs.className = 'nv-subnav';
  tabs.setAttribute('aria-label','当前模块');
  const utilities = document.createElement('div');
  utilities.className = 'nv-utilities';
  const version = document.createElement('span');
  version.className = 'nv-version';
  version.hidden = !foot;
  version.textContent = foot?.textContent.match(/v?\d+\.\d+\.\d+/)?.[0] || 'NOVIRA';
  if (foot) new MutationObserver(() => { version.textContent = foot.textContent.match(/v?\d+\.\d+\.\d+/)?.[0] || 'NOVIRA'; }).observe(foot,{childList:true,subtree:true,characterData:true});
  let active = groups.find(group => group.items.some(([,href]) => href === path))?.id || 'home';
  if (home) {
    active = !document.getElementById('moodView')?.hidden ? 'state' : !document.getElementById('overviewView')?.hidden ? 'home' : 'memory';
  }
  groups.forEach(group => {
    const old = home && group.view
      ? original.find(node => node.dataset.view === group.view)
      : original.find(node => node !== brand && node.getAttribute('href') === group.href && !node.closest('#nocturne-menu'));
    const node = old || document.createElement('a');
    if (!old || node.tagName === 'A') node.href = group.href;
    node.className = 'nv-primary-link' + (node.dataset.view ? ' rail-item' : '');
    node.dataset.nvGroup = group.id;
    node.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+icons[group.id]+'</svg><span>'+group.label+'</span>';
    primary.append(node);
    preserved.add(node);
  });
  if (more) {
    more.className = 'nv-menu-toggle';
    more.setAttribute('aria-label','全部功能');
    more.title = '全部功能';
    more.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true"><rect x="4" y="4" width="5" height="5" rx="1"/><rect x="15" y="4" width="5" height="5" rx="1"/><rect x="4" y="15" width="5" height="5" rx="1"/><rect x="15" y="15" width="5" height="5" rx="1"/></svg>';
  }
  const legacy = document.createElement('div');
  legacy.className = 'nv-legacy-actions';
  original.filter(node => !preserved.has(node) && !node.closest('#nocturne-menu')).forEach(node => legacy.append(node));
  if (foot) legacy.append(foot);
  if (brand) row.append(brand);
  row.append(primary);
  utilities.append(version);
  if (more) utilities.append(more);
  row.append(utilities);
  rail.replaceChildren(row,tabs,legacy);
  if (drawer) rail.append(drawer);

  function paintNavigation() {
    const group = groups.find(item => item.id === active);
    if (!group) return;
    primary.querySelectorAll('[data-nv-group]').forEach(node => {
      const selected = node.dataset.nvGroup === active;
      node.classList.toggle('is-active',selected);
      if (selected) node.setAttribute('aria-current','page');
      else node.removeAttribute('aria-current');
    });
    tabs.replaceChildren();
    group.items.forEach(([label,href]) => {
      const url = new URL(href,location.origin);
      const view = url.searchParams.get('view');
      const local = home && url.pathname === '/' && group.id !== 'settings';
      const node = document.createElement(local ? 'button' : 'a');
      if (local) { node.type = 'button'; node.dataset.view = view || 'overview'; }
      else node.href = href;
      const selected = local ? (active === 'memory' && view === 'star') || (active === 'state' && view === 'mood') || (active === 'home' && !view) : href === path;
      node.className = 'nv-tab' + (selected ? ' is-active' : '');
      if (selected) node.setAttribute('aria-current','page');
      node.textContent = label;
      tabs.append(node);
    });
    if (group.id === 'mind') {
      const current = tabs.querySelector('.is-active');
      if (current) requestAnimationFrame(()=>{
        const delta = current.getBoundingClientRect().left - tabs.getBoundingClientRect().left;
        tabs.scrollLeft += delta - (tabs.clientWidth - current.offsetWidth) / 2;
      });
    }
    if (group.id === 'home') {
      const picker = document.createElement('button');
      picker.className = 'nv-appearance';
      picker.type = 'button';
      picker.setAttribute('aria-haspopup','dialog');
      picker.innerHTML = '<i aria-hidden="true"></i>外观<span></span>';
      picker.disabled = !window.NebulaAppearance;
      picker.onclick = () => window.NebulaAppearance?.open(picker);
      tabs.append(picker);
      window.NebulaAppearance?.syncButton();
    }
  }
  paintNavigation();
  if (home) {
    const emotionCard = document.getElementById('ovMood')?.closest('.ov-card');
    const aside = document.querySelector('.nocturne-overview-aside');
    const metrics = document.querySelector('.nocturne-overview-metrics');
    if (emotionCard && aside && metrics?.contains(emotionCard)) {
      emotionCard.classList.add('nv-emotion-records');
      const heading = emotionCard.querySelector('h3');
      if (heading) heading.textContent = '情绪记录';
      aside.insertBefore(emotionCard,aside.children[1] || null);
    }
    const statusCard = aside?.querySelector('article:last-child');
    if (statusCard && metrics && statusCard !== emotionCard && !statusCard.classList.contains('nocturne-overview-mood')) {
      statusCard.classList.add('nv-overview-status');
      const heading = statusCard.querySelector('h3');
      if (heading) heading.textContent = '能力状态';
      metrics.append(statusCard);
      metrics.classList.add('nv-six-metrics');
    }
  }
  rail.addEventListener('click',event => {
    const target = event.target.closest('[data-view]');
    if (!home || !target || !['overview','star','mood'].includes(target.dataset.view)) return;
    queueMicrotask(() => {
      active = {overview:'home',star:'memory',mood:'state'}[target.dataset.view];
      paintNavigation();
    });
  });
  document.querySelectorAll('a[href="/"]').forEach(node => {
    if (node.closest('.nocturne-rail')) return;
    if (/返回|回到/.test(node.textContent)) node.classList.add('nv-return');
  });
  if (!home) {
    if (path === '/understanding') body.classList.add('nv-understanding');
    const heading = [...document.querySelectorAll('h1')].find(node => !node.closest('.nocturne-rail') && !node.closest('aside'));
    if (heading?.parentElement && ['HEADER','DIV'].includes(heading.parentElement.tagName)) heading.parentElement.classList.add('nv-page-heading');
    const description = heading?.parentElement?.querySelector('p');
    if (description) description.classList.add('nv-page-description');
    if (['/studio','/memes'].includes(path)) body.classList.add('nv-gallery');
    if (path === '/studio') {
      const wrap = document.querySelector('.wrap');
      const settings = wrap ? [...wrap.children].filter(node => node.classList.contains('panel')).slice(0,2) : [];
      if (settings.length) {
        const disclosure = document.createElement('details');
        disclosure.className = 'nv-studio-settings';
        const summary = document.createElement('summary');
        summary.innerHTML = '<span>画室设置</span><small>连接与模型 · 人脸参考图</small><span class="nv-disclosure-arrow" aria-hidden="true">⌄</span>';
        disclosure.append(summary);
        settings[0].before(disclosure);
        settings.forEach(node => disclosure.append(node));
      }
    }
  }
  document.title = (home ? '' : document.querySelector('h1')?.textContent.trim() + ' · ') + '星芽 · Novira';
  document.documentElement.classList.remove('novira-pending');
})();
