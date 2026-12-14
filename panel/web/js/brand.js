// 页面的名字和称呼跟着配置走，不在页面里写死。
// 用法：标题或正文里写 {name} / {address} 占位；元素上写 data-persona / data-address，脚本自己填。
// 名字取 /api/persona 的 name，称呼取 /api/relationship 的 address。
(function () {
  function fill(node, name, address) {
    if (name) {
      node.querySelectorAll('[data-persona]').forEach(function (el) { el.textContent = name; });
    }
    if (address) {
      node.querySelectorAll('[data-address]').forEach(function (el) { el.textContent = address; });
    }
  }

  function sub(text, name, address) {
    var out = String(text || '');
    if (name) out = out.replace(/\{name\}/g, name);
    if (address) out = out.replace(/\{address\}/g, address);
    return out;
  }

  function apply(name, address) {
    window.BRAND_NAME = name || '';
    window.BRAND_ADDRESS = address || '';
    document.title = sub(document.title, name, address);
    document.querySelectorAll('h1, .sub, .brand-title h1, header h1').forEach(function (el) {
      if (!el.textContent) return;
      // 里面已经有 data-persona / data-address 的，交给 fill()，别把 span 拍平
      if (el.querySelector('[data-persona],[data-address]')) return;
      var next = sub(el.textContent, name, address);
      if (next !== el.textContent) el.textContent = next;
    });
    fill(document, name, address);
  }

  window.BRAND_READY = Promise.all([
    fetch('/api/persona', { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .catch(function () { return null; }),
    fetch('/api/relationship', { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .catch(function () { return null; })
  ]).then(function (res) {
    var name = res[0] && res[0].name;
    var address = res[1] && res[1].address;
    apply(name, address);
    return { name: name || '', address: address || '' };
  }).catch(function () { return { name: '', address: '' }; });
})();
