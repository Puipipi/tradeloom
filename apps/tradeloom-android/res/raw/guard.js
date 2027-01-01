(function () {
  'use strict';
  if (window !== window.top || window.__tlGuard) return;
  // Restrict subsequent document actions without inspecting form contents.
  if (document.head) {
    const meta = document.createElement('meta');
    meta.httpEquiv = 'Content-Security-Policy';
    meta.content = "form-action 'self'; base-uri 'self'; frame-src 'self'; connect-src 'self'; object-src 'none'";
    document.head.appendChild(meta);
  }
  const enterprise = location.pathname.indexOf('/enterprise/') === 0;
  let changed = !!(enterprise && document.querySelector(
    '.sourcing-page form[method="post"] > input[name="request_key"] + p[role="status"],' +
    '#quick-report [role=status],form[method=post] .errorlist,' +
    'main.trade fieldset[disabled] select[name=plan],main.trade>aside[role=alert]~section #step-form input[name=good]'));
  const onEdit = function(e) {
    const el = e.target;
    if (enterprise && el && el.matches && el.matches('textarea,select,input') &&
        !el.matches('[type=password],[type=hidden],[type=button],[type=submit],[type=reset]') &&
        ((el.form && el.form.method.toLowerCase() === 'post') || el.matches('details[data-paste] textarea'))) changed = true;
  };
  document.addEventListener('input', onEdit, true);
  document.addEventListener('change', onEdit, true);
  const check = function(e, address) {
    try {
      const dest = new URL(address, document.baseURI);
      if (dest.origin === location.origin && dest.protocol === 'https:' && !dest.username && !dest.password) return true;
    } catch (ignored) {}
    e.preventDefault();
    e.stopImmediatePropagation();
    window.alert('仅允许在当前企业地址内操作。');
    return false;
  };
  document.addEventListener('submit', function(e) {
    const b = e.submitter;
    const address = b && b.hasAttribute('formaction') ? b.formAction : e.target.action;
    if (check(e,address) && changed && e.target.method === 'get' &&
        !window.confirm('本页有尚未保存的填写内容，确定离开吗？')) e.preventDefault();
  }, true);
  document.addEventListener('click', function(e) {
    const link = e.target.closest && e.target.closest('a[href]');
    if (!link || e.defaultPrevented || !check(e, link.href) || !changed ||
        link.hasAttribute('download') || link.getAttribute('href').charAt(0) === '#') return;
    if (!window.confirm('本页有尚未保存的填写内容，确定离开吗？')) {
      e.preventDefault();
      e.stopImmediatePropagation();
    }
  }, true);
  Object.defineProperty(window, '__tlGuard', {value:function(){return !changed;}});
})();
