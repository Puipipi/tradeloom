(() => {
  const form = document.querySelector("[data-prospect-search-form]");
  if (!form) return;

  const status = form.querySelector("[data-prospect-pending]");
  let updateAction = () => {};
  const action = form.querySelector("[data-prospect-action]");
  if (action) {
    const fields = ["mode", "product", "market", "usage", "url"]
      .map(name => form.elements.namedItem(name))
      .filter(Boolean);
    const initialValues = fields.map(field => field.value);
    const continuationAvailable = action.dataset.continuationAvailable === "true";
    updateAction = () => {
      const sameSearch = fields.every((field, index) => field.value === initialValues[index]);
      action.textContent = continuationAvailable && sameSearch
        ? action.dataset.continuationLabel
        : action.dataset.initialLabel;
    };
    form.addEventListener("input", updateAction);
    form.addEventListener("change", updateAction);
  }
  let pending = false;

  const reset = () => {
    pending = false;
    status.textContent = "";
    status.setAttribute("style", "margin:0; min-height:0");
    updateAction();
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
