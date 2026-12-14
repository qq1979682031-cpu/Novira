/* Preserve the dashboard's opaque frame sandbox with a temporary session. */
(() => {
  let token = window.__nebulaEmbedToken;
  if (!token) return;
  const originalFetch = window.fetch.bind(window);
  window.fetch = (input, options = {}) => {
    const target = new URL(input instanceof Request ? input.url : input, location.href);
    if (target.origin !== location.origin) return originalFetch(input, options);
    const headers = new Headers(input instanceof Request ? input.headers : undefined);
    new Headers(options.headers).forEach((v, k) => headers.set(k, v));
    headers.set('X-Nebula-Embed', token);
    return originalFetch(input, {...options, headers, mode:'cors', credentials:'omit'});
  };
  document.addEventListener('click', event => {
    const link = event.target.closest('a[href]');
    if (!link) return;
    const url = new URL(link.href, location.href);
    if (url.origin === location.origin) {
      url.searchParams.set('__nebula_embed', token);
      link.href = url.href;
    }
  }, true);
  window.addEventListener('message', event => {
    if (event.source === parent && event.data?.channel === 'nebula-embed-session' && typeof event.data.token === 'string') {
      token = window.__nebulaEmbedToken = event.data.token;
      document.querySelectorAll('iframe').forEach(frame=>frame.contentWindow?.postMessage({channel:'nebula-embed-session',token},'*'));
    }
  });
  setInterval(() => parent.postMessage({channel:'nebula-embed-session', action:'refresh'}, '*'), 15 * 60 * 1000);
})();
