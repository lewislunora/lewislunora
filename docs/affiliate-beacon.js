/* 翔川 Neo 分潤連結點擊追蹤：Render 與 GitHub Pages 共用。
 * 點 [data-program] 聯盟卡片時，先送 beacon 到 Render 再開新分頁。
 * 只記程式代號（vultr/porkbun/...）與來源頁，不取個資。
 */
(function () {
  'use strict';
  var api = location.hostname.indexOf('github.io') >= 0
    ? 'https://lewislunora.onrender.com/api/analytics/affiliate-click'
    : '/api/analytics/affiliate-click';

  function track(program) {
    var payload = JSON.stringify({
      program: program,
      page: location.pathname + location.search,
      ref: document.referrer || ''
    });
    try {
      if (navigator.sendBeacon) {
        navigator.sendBeacon(api, new Blob([payload], { type: 'application/json' }));
      } else {
        fetch(api, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                     body: payload, keepalive: true }).catch(function () {});
      }
    } catch (e) { /* 追蹤失敗不影響導航 */ }
  }

  document.addEventListener('click', function (e) {
    var a = e.target.closest ? e.target.closest('[data-program]') : null;
    if (!a) return;
    var program = a.getAttribute('data-program');
    if (program) track(program);
  }, true);
})();
