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

  function mountCommunity() {
    const group = '1087886032';
    const trigger = document.createElement('button');
    const card = document.createElement('button');
    trigger.type = card.type = 'button';
    trigger.className = 'nv-group-entry';
    card.className = 'nv-group-card';
    card.id = 'nv-community';
    card.hidden = true;
    trigger.setAttribute('aria-controls', card.id);
    trigger.setAttribute('aria-expanded', 'false');
    trigger.setAttribute('aria-label', '星芽官方群 ' + group + '，点击复制群号');
    trigger.innerHTML = `
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.35" stroke-linejoin="round"><path d="M16 5a9 9 0 0 0-4-1A9 8 0 0 0 3 12q0 3 2 5l-1 4 5-2a9 8 0 0 0 12-8"/><path d="m19 1 1.35 3.65L24 6l-3.65 1.35L19 11l-1.35-3.65L14 6l3.65-1.35Z" fill="currentColor" stroke="none"/><path d="M8 12h.1m3.9 0h.1m3.9 0h.1" stroke-width="2" stroke-linecap="round"/></svg>
      <span class="ng-caption">官方群</span><strong>${group}</strong>`;
    card.innerHTML = `
      <svg width="132" height="107" class="ng-orbit" viewBox="0 0 132 107" aria-hidden="true">
      <defs><radialGradient id="nv-qq-planet" cx=".2" cy=".16" r=".87"><stop stop-color="var(--gold-bright)"/><stop offset=".6" stop-color="var(--gold)"/><stop offset="1" stop-color="var(--appearance-mist,var(--quiet))"/></radialGradient></defs>
      <g transform="translate(72 53) rotate(-28)" fill="none" stroke="#e2d5ef" stroke-width=".65"><ellipse rx="71" ry="29" opacity=".21"/><ellipse rx="52" ry="19" opacity=".3"/><ellipse rx="35" ry="10" stroke="currentColor"/><circle r="17" fill="url(#nv-qq-planet)" stroke="none"/><path d="M-35 0a35 10 0 0 0 70 0" stroke="var(--gold-bright)" stroke-width="1.6"/><circle cx="-52" r="2" fill="var(--gold-bright)"/></g><path fill="currentColor" d="m92 19 1 4 4 1-4 1-1 4-1-4-4-1 4-1zm-70 22 1 3 3 1-3 1-1 3-1-3-3-1 3-1z"/>
      </svg>
      <span class="ng-heading"><i>✦</i> 星芽 · 官方群</span>
      <span class="ng-row"><span class="ng-number">${group}</span><span class="ng-copy" aria-live="polite"><svg class="ng-double" width="14" height="14" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="7" y="7" width="10" height="11" rx="2"/><path d="M4 13H3V3h10v1"/></svg><svg class="ng-tick" width="15" height="15" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8"><path d="m3 10 5 5 9-10"/></svg><span class="ng-action">复制群号</span></span></span>
      <span class="ng-line">群内配套资源<span class="ng-free">免费分享</span></span>
      <span class="ng-tags">
      <span><svg width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8.5" cy="8.5" r="6"/><path d="m13 13 5 5"/></svg>语义检索</span>
      <span><svg width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M2 9v2m4-6v10m4-13v16m4-12v8m4-6v4"/></svg>语音服务</span>
      <span><svg width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M17 10a7 7 0 0 1-9 6.7L3 18l1-4A7.5 7.5 0 1 1 17 10Z"/><path d="M6.5 10h1m2 0h1m2 0h1"/></svg>QQ 适配</span>
      <span><svg width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><rect x="2" y="7" width="16" height="10" rx="2"/><path d="M7 7V4h6v3M2 11h16m-9-1v3h2v-3"/></svg>实用工具</span>
      </span>
      <span class="ng-foot">以上为可选增强资源，可根据需要下载。</span>`;
    utilities.prepend(trigger);
    body.append(card);
    const caption = trigger.querySelector('.ng-caption');
    const action = card.querySelector('.ng-action');
    const number = card.querySelector('.ng-number');
    const compact = matchMedia('(max-width:680px)');
    let leaveTimer, resetTimer, attempt = 0;

    function position() {
      if (card.hidden) return;
      const rect = trigger.getBoundingClientRect();
      const y = compact.matches ? rect.bottom + 8 : rect.bottom - card.offsetHeight + 32;
      card.style.top = Math.max(8, Math.min(y, innerHeight - card.offsetHeight - 8)) + 'px';
    }
    function show() {
      clearTimeout(leaveTimer);
      card.hidden = false;
      trigger.setAttribute('aria-expanded', 'true');
      position();
    }
    function reset() {
      delete card.dataset.result;
      delete trigger.dataset.result;
      caption.textContent = '官方群';
      action.textContent = '复制群号';
    }
    function hide() {
      ++attempt;
      clearTimeout(leaveTimer);
      clearTimeout(resetTimer);
      reset();
      trigger.setAttribute('aria-expanded', 'false');
      card.hidden = true;
    }
    function leave() {
      if (!card.dataset.result && !trigger.matches(':focus-visible') && !card.matches(':focus-visible')) {
        leaveTimer = setTimeout(hide, 260);
      }
    }
    function selectNumber() {
      const range = document.createRange();
      range.selectNodeContents(number);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      return selection;
    }
    async function copyGroup(event) {
      const id = ++attempt;
      show();
      clearTimeout(resetTimer);
      reset();
      const target = event.currentTarget;
      const rect = target.getBoundingClientRect();
      const wave = document.createElement('span');
      wave.className = 'ng-wave';
      wave.style.left = (event.detail ? event.clientX - rect.left : rect.width / 2) + 'px';
      wave.style.top = (event.detail ? event.clientY - rect.top : rect.height / 2) + 'px';
      target.append(wave);
      setTimeout(() => wave.remove(), 600);

      let copied = false;
      try {
        await navigator.clipboard.writeText(group);
        copied = true;
      } catch {
        // Sandboxed dashboards may only permit a selection-based copy.
        if (id !== attempt || card.hidden) return;
        try {
          const selection = selectNumber();
          copied = document.execCommand('copy');
          if (copied) selection.removeAllRanges();
        } catch { /* Keep the number selectable. */ }
      }
      if (id !== attempt) return;
      card.dataset.result = trigger.dataset.result = copied ? 'ok' : 'manual';
      caption.textContent = copied ? '已复制' : '官方群';
      action.textContent = copied ? '已复制' : '请手动复制';
      position();
      resetTimer = setTimeout(() => {
        reset();
        if (copied && (compact.matches || ![trigger,card].some(el => el.matches(':hover,:focus-visible')))) hide();
      }, copied ? 2100 : 6000);
    }
    const outside = e => {
      if (!card.hidden && !trigger.contains(e.target) && !card.contains(e.target)) hide();
    };
    for (const button of [trigger,card]) {
      button.addEventListener('pointerenter', e => { if (e.pointerType !== 'touch') show(); });
      button.addEventListener('pointerleave', e => { if (e.pointerType !== 'touch') leave(); });
      button.addEventListener('focus', show);
      button.addEventListener('click', copyGroup);
    }
    document.addEventListener('pointerdown', outside, true);
    document.addEventListener('focusin', outside);
    document.addEventListener('keydown', e => {
      if (e.key !== 'Escape' || card.hidden) return;
      if (card.contains(document.activeElement)) trigger.focus({preventScroll:true});
      hide();
    });
    window.addEventListener('resize', position);
  }
  mountCommunity();

  const diagnostics = ['/selfcheck','/status','/budget','/mind-history','/mind-actions','/mind-tools','/trace']
    .map(url => groups.flatMap(g => g.items).find(([,href]) => href === url));
  const technical = href => diagnostics.some(([,url]) => url === href);
  function paintNavigation(pro = technical(path)) {
    const group = groups.find(item => item.id === active);
    if (!group) return;
    primary.querySelectorAll('[data-nv-group]').forEach(node => {
      const selected = node.dataset.nvGroup === active;
      node.classList.toggle('is-active',selected);
      if (selected) node.setAttribute('aria-current','page');
      else node.removeAttribute('aria-current');
    });
    tabs.replaceChildren();
    const daily = group.items.filter(([,href]) => !technical(href));
    const hasTools = daily.length !== group.items.length;
    const switcher = document.createElement('button');
    switcher.type = 'button';
    switcher.className = 'nv-tab nv-diagnostics';
    switcher.textContent = pro ? '‹ 返回日常' : '诊断';
    switcher.setAttribute('aria-expanded', String(pro));
    switcher.onclick = () => {
      paintNavigation(!pro);
      tabs.querySelector('.nv-diagnostics')?.focus({preventScroll:true});
      tabs.scrollLeft = 0;
    };
    if (pro) tabs.append(switcher);
    (pro ? diagnostics : daily).forEach(([label,href]) => {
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
    if (!pro && hasTools) tabs.append(switcher);
    if (pro || group.id === 'mind') {
      const current = tabs.querySelector('.is-active');
      if (current) requestAnimationFrame(()=>{
        const delta = current.getBoundingClientRect().left - tabs.getBoundingClientRect().left;
        tabs.scrollLeft += delta - (tabs.clientWidth - current.offsetWidth) / 2;
      });
    }
    if (!pro && group.id === 'home') {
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
