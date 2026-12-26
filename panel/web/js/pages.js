// The memory API pages on the server. Other panels page their existing local snapshot.
window.NvPages = (() => {
  function controls(label, page, more, go, total) {
    const nav = document.createElement('nav');
    nav.className = 'nv-pages';
    nav.setAttribute('aria-label', label);
    const note = document.createElement('span');
    note.textContent = (total == null ? '' : '共 '+total+' 条  ·  ') + '第 '+(page+1)+' 页';
    note.setAttribute('role','status');
    nav.append(note);
    for (const [caption, next, disabled] of [['上一页',page-1,!page],['下一页',page+1,!more]]) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = caption;
      button.disabled = disabled;
      button.onclick = () => go(next);
      nav.append(button);
    }
    return nav;
  }

  function reveal(nav) {
    nav.scrollIntoView({block:'start'});
    nav.querySelector('button:not(:disabled)')?.focus({preventScroll:true});
  }

  function show(root, rows, size, render, label) {
    const last = Math.max(0,Math.ceil(rows.length/size)-1);
    function draw(page, jump) {
      root.dataset.page = page;
      const go = n => draw(n,true);
      const body = render(rows.slice(page*size,(page+1)*size));
      if (!last) { root.replaceChildren(body); return; }
      const top = controls(label, page, page<last, go, rows.length);
      root.replaceChildren(top,body,controls(label+'底部',page,page<last,go,rows.length));
      if (jump) reveal(top);
    }
    draw(Math.min(Number(root.dataset.page)||0,last),false);
  }
  return {controls,show,reveal};
})();
