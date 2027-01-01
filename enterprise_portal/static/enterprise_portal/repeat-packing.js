"use strict";
(() => {
  const box = document.querySelector("[data-repeat-packing]");
  const form = document.getElementById("step-form");
  if (!box || !form) return;
  const select = box.querySelector("select");
  const status = box.querySelector('[role="status"]');
  const preview = box.querySelector("[data-preview]");
  function show() {
    const {paper, printing, units} = select.selectedOptions[0].dataset;
    preview.textContent = [
      paper && "用纸及包材 " + paper, printing && "印刷与唛头 " + printing, units && "每箱 " + units + " 件",
    ].filter(Boolean).join("　·　");
    status.textContent = "";
  }
  select.addEventListener("change", show);
  window.addEventListener("pageshow", show);
  show();
  box.querySelector("button").addEventListener("click", () => {
    const row = select.selectedOptions[0];
    const {item, paper, printing, units} = row.dataset;
    const sku = form.elements.namedItem("item").value.trim();
    if (sku && sku !== item) {
      status.textContent = "款号不同，未填入。请选择与本单相同的款号。";
      return;
    }
    const filled = [];
    for (const [name, value, label] of [["item", item, "款号"], ["paper", paper, "用纸及包材"],
        ["print_note", printing, "印刷与唛头"], ["per_box", units, "每箱件数"]]) {
      const field = form.elements.namedItem(name);
      if (!value || field.disabled || field.value.trim() || field.validity.badInput) continue;
      field.value = value;
      field.dispatchEvent(new Event("input", {bubbles: true}));
      filled.push(label);
    }
    status.textContent = filled.length
      ? "从 " + row.textContent + " 填入" + filled.join("、") + "。请核对后保存。"
      : "没有可补的空白项，原内容已保留。";
  });
})();
