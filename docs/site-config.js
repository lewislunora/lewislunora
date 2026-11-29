/* 共用文案載入器：從 /data/site-config.json 讀取，兩站共用同一份資料。
   用法：一般文字加 data-oc="key"；含 <b>/<br> 的加 data-oc-html="key"。
   載入完成後會丟出 oc-config 事件，供短劇等頁面重新渲染。 */
(function () {
  'use strict';
  var path = '/data/site-config.json?t=' + Date.now();

  function apply(cfg) {
    window.OC_CONFIG = cfg;
    document.querySelectorAll('[data-oc]').forEach(function (el) {
      var v = cfg[el.getAttribute('data-oc')];
      if (typeof v === 'string' && v !== el.textContent) el.textContent = v;
    });
    document.querySelectorAll('[data-oc-html]').forEach(function (el) {
      var v = cfg[el.getAttribute('data-oc-html')];
      if (typeof v === 'string' && v !== el.innerHTML) el.innerHTML = v;
    });
    document.dispatchEvent(new CustomEvent('oc-config', { detail: cfg }));
  }

  fetch(path, { cache: 'no-store' })
    .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
    .then(apply)
    .catch(function () { /* 設定檔不存在時保留 HTML 裡的預設值 */ });
})();
