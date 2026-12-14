// 所有页面的操作反馈。
//
// 以前按钮用的是浏览器弹窗（alert / prompt），弹窗被拦掉以后，
// 点了按钮既没动作也没提示，看着就像"没有反应"。
// 这个脚本做两件事，不需要改任何页面的业务代码：
//   1. 把 alert 换成右下角的浮层，永远不会被拦
//   2. 给 fetch 套一层：改数据的请求不管成功失败，都出一行字
// 以后新页面只要引这个脚本，就自动有反馈。
(function () {
  if (window.__ngInstalled) return;
  window.__ngInstalled = true;

  var style = document.createElement('style');
  style.textContent = [
    '#ng-box{position:fixed;right:18px;bottom:18px;z-index:2147483000;display:flex;flex-direction:column;gap:8px;max-width:min(440px,82vw);font:14px/1.55 system-ui,-apple-system,"Microsoft YaHei",sans-serif}',
    '.ng-toast{background:#111b30;border:1px solid #4d6c9d;color:#e5ecfa;padding:10px 14px;border-radius:10px;box-shadow:0 10px 28px rgba(0,0,0,.5);cursor:pointer;white-space:pre-wrap;word-break:break-word}',
    '.ng-toast.bad{border-color:#a5544a;color:#ffd2cb}',
    '.ng-toast.good{border-color:#3d7a53;color:#c8f3d6}'
  ].join('');
  (document.head || document.documentElement).appendChild(style);

  function box() {
    var b = document.getElementById('ng-box');
    if (!b) {
      b = document.createElement('div');
      b.id = 'ng-box';
      (document.body || document.documentElement).appendChild(b);
    }
    return b;
  }

  function toast(text, kind) {
    try {
      var el = document.createElement('div');
      el.className = 'ng-toast' + (kind ? ' ' + kind : '');
      el.textContent = String(text == null ? '' : text).slice(0, 400);
      el.title = '点一下关掉';
      el.onclick = function () { el.remove(); };
      var b = box();
      b.appendChild(el);
      while (b.children.length > 3) b.firstChild.remove();
      setTimeout(function () { el.remove(); }, kind === 'bad' ? 10000 : 4000);
    } catch (e) {}
  }

  window.ngToast = toast;
  window.alert = function (msg) { toast(msg, ''); };

  var origFetch = window.fetch;
  if (origFetch) {
    window.fetch = function (input, init) {
      var opts = init || {};
      var method = String(opts.method || (input && input.method) || 'GET').toUpperCase();
      var requestPath = '';
      try { requestPath = new URL((input && input.url) || String(input), location.href).pathname; } catch (e) {}
      // Preview requests calculate a view without saving settings.
      // Callers with validated local feedback suppress the generic HTTP-only toast.
      var isWrite = method !== 'GET' && method !== 'HEAD' && requestPath !== '/api/prompt/preview' && !opts.nebulaFeedbackHandled;
      return origFetch.apply(this, arguments).then(function (res) {
        if (isWrite) {
          if (res && res.ok) {
            toast('已保存', 'good');
          } else if (res) {
            res.clone().text().then(function (t) {
              toast('没成功（' + res.status + '）：' + (t || ''), 'bad');
            }).catch(function () {
              toast('没成功（' + res.status + '）', 'bad');
            });
          }
        }
        return res;
      }).catch(function (err) {
        if (isWrite) {
          toast('请求失败：' + ((err && err.message) ? err.message : err), 'bad');
        }
        throw err;
      });
    };
  }
})();
