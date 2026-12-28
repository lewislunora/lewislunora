/* 翔川 Neo 登入狀態工具 — 與後端 /api/auth/* 配合 */
(function (window) {
  'use strict';

  function apiOrigin() {
    // 與 site-bridge.js 共用同一個 API Base URL，避免 GH Pages 鏡像與登入流程不一致
    if (window.SiteBridge && window.SiteBridge.API) return window.SiteBridge.API;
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

  function logout() {
    window.location.href = AUTH_API + '/logout?next=' + encodeURIComponent(window.location.origin + window.location.pathname);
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
    me: me,
    providers: providers,
    phoneConfig: phoneConfig,
    storeToken: storeToken,
    logout: logout,
    updateAuthUI: updateAuthUI,
    get user() { return currentUser; }
  };
})(window);
