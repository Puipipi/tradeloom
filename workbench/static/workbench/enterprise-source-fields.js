"use strict";
(() => {
  let preview = document.getElementById("intake-field-preview");
  const mappingForm = document.getElementById("intake-field-mapping");
  if (!preview || !mappingForm) return;

  function activate(fieldName) {
    const picker = preview.querySelector("[data-intake-field-picker]");
    if (!picker) return;
    picker.hidden = false;
    const selected = picker.querySelector("select");
    if (fieldName) selected.value = fieldName;
    for (const button of preview.querySelectorAll("[data-intake-map-cell]")) button.hidden = false;
    for (const label of preview.querySelectorAll("[data-intake-cell-label]")) label.hidden = true;
  }

  function announce(message) {
    preview.querySelector("[data-intake-field-status]").textContent = message;
  }

  activate();
  document.addEventListener("click", event => {
    const button = event.target.closest("[data-intake-map-cell]");
    if (!button || !preview.contains(button)) return;
    const field = preview.querySelector("[data-intake-assign-field]");
    const input = mappingForm.elements.namedItem("field_" + field.value);
    if (!input || input.readOnly) return;
    const cell = button.dataset.intakeMapCell;
    const entries = input.value.trim().split(/\s+/).filter(Boolean);
    if (entries.some(entry => entry.toUpperCase() === cell)) {
      announce("该字段已包含 " + cell + "。");
      return;
    }
    if (entries.length >= 50) {
      announce("每个字段最多选择 50 个单元格。");
      return;
    }
    input.value = [...entries, cell].join("\n");
    announce("已添加 " + cell + " 到「" + field.selectedOptions[0].textContent + "」。");
  });

  document.addEventListener("submit", async event => {
    if (!event.target.matches("[data-intake-field-window]") || !preview.contains(event.target)) return;
    event.preventDefault();
    const form = event.target;
    const pick = preview.querySelector("[data-intake-assign-field]")?.value;
    const url = new URL(location.href);
    url.search = new URLSearchParams(new FormData(form));
    try {
      const response = await fetch(url, { credentials: "same-origin", cache: "no-store", redirect: "error" });
      if (!response.ok) throw new Error();
      const fragment = new DOMParser().parseFromString(await response.text(), "text/html")
        .getElementById("intake-field-preview");
      if (!fragment || !form.isConnected) return;
      preview.replaceWith(fragment);
      preview = fragment;
      activate(pick);
      history.replaceState(history.state, "", url);
    } catch {
      announce("无法加载该工作表区域，当前映射输入仍保留。");
    }
  });
})();
