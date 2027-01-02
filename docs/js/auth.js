/* 翔川 Neo 登入狀態工具 — 與後端 /api/auth/* 配合 */
(function (window) {
  'use strict';

  function apiOrigin() {
    if (/\.github\.io/i.test(window.location.hostname)) return 'https://lewislunora.onrender.com';
    return window.location.origin;
  }
  function siteBase() {
    if (/\.github\.io/i.test(window.location.hostname)) {
      var m = window.location.pathname.match(/^\/([^/]+)/);
      return m ? '/' + m[1] + '/' : '/';
    }
    return '/';
  }

  var AUTH_API = apiOrigin() + '/api/auth';
  var currentUser = null;

  function storeToken(token) {
    if (window.SiteBridge) window.SiteBridge.setToken(token);
    else { try { window.localStorage.setItem('neo_token', token); } catch (e) {} }
  }

  function api(path, opts) {
    opts = opts || {};
    var headers = Object.assign({}, opts.headers || {});
    var token = window.SiteBridge ? window.SiteBridge.getToken() : '';
    if (token) headers['Authorization'] = 'Bearer ' + token;
    return fetch(AUTH_API + path, Object.assign({ credentials: 'omit' }, opts, { headers: headers }));
  }

  async function phoneConfig() {
    try {
      var res = await api('/phone/config');
      return res.ok ? await res.json() : { enabled: false };
    } catch (e) { return { enabled: false }; }
  }

  async function me() {
    try {
      var res = await api('/me');
      if (!res.ok) return null;
      currentUser = await res.json();
      return currentUser;
    } catch (e) {
      return null;
    }
  }

  async function providers() {
    try {
      var res = await api('/providers');
      if (!res.ok) return [];
      var data = await res.json();
      return data.providers || [];
    } catch (e) {
      return [];
    }
  }

  function homeUrl() {
    return siteBase();
  }

  function safeNext(raw, fallback) {
    var fb = fallback || (window.location.origin + homeUrl());
    if (!raw) return fb;
    try {
      var u = new URL(raw, window.location.origin);
      if (u.origin !== window.location.origin) return fb;
      if (!/^(\/|\?|#)/.test(u.pathname + u.search + u.hash) && u.href.indexOf(window.location.origin) !== 0) return fb;
      return u.href;
    } catch (e) {
      if (/^(\/[^\\]|[A-Za-z0-9._~\-]+([?#].*)?$)/.test(String(raw)) && !/^\/\//.test(String(raw))) {
        return new URL(raw, window.location.origin).href;
      }
      return fb;
    }
  }

  function logout() {
    var next = safeNext(window.location.origin + window.location.pathname, window.location.origin + homeUrl());
    window.location.href = AUTH_API + '/logout?next=' + encodeURIComponent(next);
  }

  function updateAuthUI() {
    var loggedIn = document.querySelector('[data-auth="in"]');
    var loggedOut = document.querySelector('[data-auth="out"]');
    if (!loggedIn && !loggedOut) return;
    me().then(function (u) {
      if (u) {
        if (loggedIn) {
          loggedIn.hidden = false;
          var nameEl = loggedIn.querySelector('[data-user-name]');
          var avatarEl = loggedIn.querySelector('[data-user-avatar]');
          if (nameEl) nameEl.textContent = u.name || u.email || '使用者';
          if (avatarEl && u.avatar) avatarEl.src = u.avatar;
          var logoutBtn = loggedIn.querySelector('[data-action="logout"]');
          if (logoutBtn) logoutBtn.addEventListener('click', logout);
        }
        if (loggedOut) loggedOut.hidden = true;
      } else {
        if (loggedIn) loggedIn.hidden = true;
        if (loggedOut) loggedOut.hidden = false;
      }
    });
  }

  window.Auth = {
    API_ORIGIN: apiOrigin(),
    SITE_BASE: siteBase(),
    HOME_URL: homeUrl(),
    safeNext: safeNext,
    me: me,
    providers: providers,
    phoneConfig: phoneConfig,
    storeToken: storeToken,
    logout: logout,
    updateAuthUI: updateAuthUI,
    get user() { return currentUser; }
  };
})(window);
