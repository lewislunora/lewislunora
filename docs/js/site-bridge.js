/* 翔川 Neo 雙站串接橋：Render(主站/API) + GitHub Pages(副站/靜態後台)
 * - token 放 localStorage，用 Authorization: Bearer 送給 Render，不靠第三方 Cookie
 * - Render 暫時休眠/掛掉時，寫入操作排隊，回線後自動重送
 */
(function (window) {
  'use strict';

  var IS_PAGES = /\.github\.io$/i.test(window.location.hostname);
  var API = IS_PAGES ? 'https://lewislunora.onrender.com' : window.location.origin;
  var TOKEN_KEY = 'neo_token';
  var QUEUE_KEY = 'neo_offline_queue';
  var MAX_QUEUE = 50;

  function getToken() {
    try { return window.localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; }
  }
  function setToken(token) {
    try {
      if (token) window.localStorage.setItem(TOKEN_KEY, token);
      else window.localStorage.removeItem(TOKEN_KEY);
    } catch (e) { /* 隱私模式下忽略 */ }
  }
  function withAuth(headers) {
    var h = Object.assign({}, headers || {});
    var token = getToken();
    if (token) h['Authorization'] = 'Bearer ' + token;
    return h;
  }
  function api(path, opts) {
    opts = opts || {};
    var init = {
      method: (opts.method || 'GET').toUpperCase(),
      headers: withAuth(opts.headers),
      credentials: 'omit'
    };
    if (opts.body !== undefined) {
      if (typeof opts.body === 'string') {
        init.body = opts.body;
        if (!init.headers['Content-Type']) init.headers['Content-Type'] = 'application/json';
      } else {
        init.body = JSON.stringify(opts.body);
        init.headers['Content-Type'] = 'application/json';
      }
    }
    return window.fetch(API + path, init);
  }
  function apiJSON(path, opts) {
    return api(path, opts).then(function (res) {
      return res.json().catch(function () { return null; }).then(function (data) {
        if (!res.ok) {
          var err = new Error((data && data.detail) || ('HTTP ' + res.status));
          err.status = res.status;
          err.data = data;
          throw err;
        }
        return data;
      });
    });
  }
  function readQueue() {
    try { return JSON.parse(window.localStorage.getItem(QUEUE_KEY) || '[]'); }
    catch (e) { return []; }
  }
  function saveQueue(items) {
    try { window.localStorage.setItem(QUEUE_KEY, JSON.stringify(items.slice(-MAX_QUEUE))); }
    catch (e) { /* 忽略 */ }
  }
  function queue(path, opts) {
    var items = readQueue();
    items.push({ path: path, method: (opts && opts.method) || 'POST', body: opts && opts.body, at: Date.now() });
    saveQueue(items);
    return items.length;
  }
  function replay() {
    if (!window.navigator.onLine) return Promise.resolve(0);
    var items = readQueue();
    if (!items.length) return Promise.resolve(0);
    var failed = [];
    var sent = 0;
    return items.reduce(function (chain, item) {
      return chain.then(function () {
        return apiJSON(item.path, { method: item.method, body: item.body })
          .then(function () { sent++; })
          .catch(function () { failed.push(item); });
      });
    }, Promise.resolve()).then(function () {
      saveQueue(failed);
      window.dispatchEvent(new CustomEvent('site-bridge:replayed', {
        detail: { sent: sent, pending: failed.length }
      }));
      return sent;
    });
  }
  function write(path, opts) {
    opts = opts || {};
    return apiJSON(path, opts).catch(function (err) {
      if (err.status >= 500 || err.name === 'TypeError') {
        queue(path, opts);
        return { queued: true, path: path };
      }
      throw err;
    });
  }
  function health() {
    return window.fetch(API + '/api/health', { cache: 'no-store', credentials: 'omit' })
      .then(function (r) { return r.ok; })
      .catch(function () { return false; });
  }
  function watchStatus(el) {
    if (!el) return;
    function update(ok) {
      el.textContent = ok ? '● API 連線正常' : '● API 離線，操作會暫存並自動重送';
      el.className = ok ? 'bridge-ok' : 'bridge-off';
    }
    health().then(update);
    window.addEventListener('online', function () { health().then(update); });
    window.addEventListener('offline', function () { update(false); });
  }
  window.addEventListener('online', replay);

  window.SiteBridge = {
    IS_PAGES: IS_PAGES,
    API: API,
    getToken: getToken,
    setToken: setToken,
    api: api,
    apiJSON: apiJSON,
    write: write,
    queue: queue,
    replay: replay,
    pendingCount: function () { return readQueue().length; },
    health: health,
    watchStatus: watchStatus
  };
})(window);
