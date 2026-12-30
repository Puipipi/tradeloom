// A persisted document can outlive both the recorded review and the reader's access.
(() => {
  const pane = document.querySelector("[data-delivery-pane]");
  if (!pane) return;
  window.addEventListener("pagehide", event => {
    if (event.persisted) pane.textContent = "正在重新核对交付版本…";
  });
  window.addEventListener("pageshow", event => {
    if (event.persisted) location.reload();
  });
})();
