/* assistant-link.js —— 顶栏"中心助手"入口（✦ 按钮）
 * 打开工作台的 assistant-center 页面（连接 / 建议 / 派发）。
 * 优先应用内新窗口（Electron renderer 的 window.open）；
 * 不可用时回退系统浏览器（window.app.app.openPath）。无新依赖。
 */
(function () {
  var WORKBENCH_URL = 'http://127.0.0.1:8000/assistant-center';

  function openAssistant() {
    try {
      var popup = window.open(WORKBENCH_URL, 'tradeloom-assistant', 'width=1280,height=840');
      if (popup) { popup.focus(); return true; }
    } catch (e) { /* ignore */ }
    try {
      if (window.app && window.app.app && window.app.app.openPath) {
        window.app.app.openPath(WORKBENCH_URL);
        return true;
      }
    } catch (e) { /* ignore */ }
    return false;
  }

  function bind() {
    var el = document.getElementById('btn-assistant');
    if (!el || el.getAttribute('data-bound') === '1') return;
    el.setAttribute('data-bound', '1');
    el.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      openAssistant();
    });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind);
  else bind();
  setInterval(bind, 1500);   // 顶栏重绘后仍能挂上（幂等）
})();
