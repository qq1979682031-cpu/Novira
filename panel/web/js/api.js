const pendingReads = new Map();
function sharedFetch(input, options = {}) {
  const url = new URL(input, location.href);
  const method = (options.method || 'GET').toUpperCase();
  if (method !== 'GET' || options.signal || options.headers || options.credentials ||
      url.origin !== location.origin || !url.pathname.startsWith('/api/')) {
    return fetch(input, options);
  }
  // 只合并同时进行的相同读取，完成即移除，后续刷新重新读取。
  const key = url.href;
  let pending = pendingReads.get(key);
  if (!pending) {
    pending = fetch(url.href, {...options, cache: 'no-store'}).finally(() => pendingReads.delete(key));
    pendingReads.set(key, pending);
  }
  return pending.then(response => response.clone());
}

const API=location.origin;

async function requestJSON(path,options){const r=await sharedFetch(API+path,options);let d;try{d=await r.json();}catch{throw Error('服务没有返回完整结果，请稍后重试。');}if(!r.ok)throw Error(typeof d.detail==='string'?d.detail:'暂时没有完成，请重试。');return d;}
