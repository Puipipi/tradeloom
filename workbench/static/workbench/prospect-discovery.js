(() => {
  const form = document.querySelector("[data-prospect-search-form]");
  if (!form) return;

  const status = form.querySelector("[data-prospect-pending]");
  let pending = false;

  const reset = () => {
    pending = false;
    status.textContent = "";
    status.setAttribute("style", "margin:0; min-height:0");
  };

  form.addEventListener("submit", event => {
    if (pending) {
      event.preventDefault();
      return;
    }

    pending = true;
    status.textContent = "正在查询公开网页并整理线索，请稍候；结果会在本页显示。";
    status.removeAttribute("style");
  });

  window.addEventListener("pageshow", reset);
})();
