"use strict";
(() => {
  let preview = document.getElementById("intake-field-preview");
  const mappingForm = document.getElementById("intake-field-mapping");
  if (!preview || !mappingForm) return;

  let pending;
  let displayedRegion;
  let range;
  const region = form => new URLSearchParams(new FormData(form)).toString();

  function showRangeTools() {
    const start = preview.querySelector("[data-intake-range-start]");
    if (!start) return; // Historical versions are read-only.
    start.hidden = Boolean(range);
    start.disabled = Boolean(pending) || region(preview.querySelector("[data-intake-field-window]")) !== displayedRegion;
    preview.querySelector("[data-intake-range-cancel]").hidden = !range;
    const apply = preview.querySelector("[data-intake-range-apply]");
    apply.hidden = !range?.cells;
    if (range?.cells) apply.textContent = range.count ? "添加 " + range.count + " 格" : "完成";
  }

  function clearRange() {
    if (!range) return;
    for (const button of preview.querySelectorAll("[data-intake-map-cell][aria-pressed]")) {
      button.removeAttribute("aria-pressed");
    }
    range = null;
    showRangeTools();
  }

  function entries(input) {
    return input.value.trim().split(/\s+/).filter(Boolean);
  }

  function newCells(previous, cells) {
    const seen = new Set(previous.map(entry => entry.toUpperCase()));
    return cells.filter(cell => !seen.has(cell));
  }

  function addCells(input, field, cells) {
    const previous = entries(input);
    const additions = newCells(previous, cells);
    if (!additions.length) {
      announce(cells.length === 1 ? "该字段已包含 " + cells[0] + "。" : "这些单元格都已添加。");
      return;
    }
    if (previous.length + additions.length > 50) {
      announce("每个字段最多选择 50 个单元格。本次未添加，请缩小范围。");
      return;
    }
    const total = Array.from(mappingForm.elements)
      .filter(control => control.name?.startsWith("field_"))
      .reduce((count, control) => count + entries(control).length, 0);
    if (total + additions.length > 400) {
      announce("所有字段合计最多 400 格。本次未添加，请减少选择。");
      return;
    }
    input.value = [...previous, ...additions].join("\n");
    const label = field.selectedOptions[0].textContent;
    const skipped = cells.length - additions.length;
    const what = cells.length === 1 ? cells[0] : additions.length + " 格";
    announce("已添加 " + what + " 到「" + label + "」。" + (skipped ? "已选的 " + skipped + " 格保留原顺序。" : ""));
  }

  function unselectable(cell) {
    return !cell || cell.disabled || cell.hidden || cell.hasAttribute("data-intake-empty") || !cell.textContent.trim();
  }

  function selectEndpoint(button, input) {
    const id = button.dataset.intakeMapCell;
    const [, column, row] = /^(\d+:[A-Z]+)(\d+)$/.exec(id);
    if (unselectable(button)) {
      announce("请点有内容的单元格。");
      return;
    }
    if (!range.first || range.cells) {
      const field = range.field;
      clearRange();
      range = { field, first: id, column, row: Number(row) };
      button.setAttribute("aria-pressed", "true");
      showRangeTools();
      announce("已选 " + id + "。请点同一列的最后一格。");
      return;
    }
    if (range.column !== column) {
      announce("请在 " + range.first + " 所在列选择最后一格。");
      return;
    }
    const cells = [];
    const top = Math.min(range.row, Number(row));
    const bottom = Math.max(range.row, Number(row));
    for (let i = top; i <= bottom; i++) {
      const cell = preview.querySelector('[data-intake-map-cell="' + column + i + '"]');
      if (unselectable(cell)) {
        announce(column + i + " 为空或不可选。请分段选择，本次未添加。");
        return;
      }
      cells.push(cell);
    }
    range.cells = cells.map(cell => cell.dataset.intakeMapCell);
    range.count = newCells(entries(input), range.cells).length;
    for (const cell of cells) cell.setAttribute("aria-pressed", "true");
    showRangeTools();
    const duplicates = cells.length - range.count;
    const notice = duplicates ? "已有 " + duplicates + " 格，保留原顺序。" : "";
    announce(column + top + " 至 " + column + bottom + "，共 " + cells.length + " 格。" + notice +
      "请排除表头与小计。只添加所选格，不自动匹配货号。");
  }

  function activate(fieldName) {
    displayedRegion = region(preview.querySelector("[data-intake-field-window]"));
    const picker = preview.querySelector("[data-intake-field-picker]");
    if (!picker) return;
    picker.hidden = false;
    showRangeTools();
    const selected = picker.querySelector("select");
    if (fieldName) selected.value = fieldName;
    for (const button of preview.querySelectorAll("[data-intake-map-cell]")) button.hidden = false;
    for (const label of preview.querySelectorAll("[data-intake-cell-label]")) label.hidden = true;
  }

  function announce(message) {
    preview.querySelector("[data-intake-field-status]").textContent = message;
  }

  function updateGrid(form, message) {
    clearRange();
    showRangeTools();
    const stale = region(form) !== displayedRegion;
    for (const button of preview.querySelectorAll("[data-intake-map-cell]")) {
      button.disabled = Boolean(pending) || stale;
    }
    preview.querySelector(".intake-grid-wrap")?.setAttribute("aria-busy", String(Boolean(pending)));
    if (displayedRegion === null && !pending) {
      announce("原件暂时无法核验，已保留填写内容。请点「查看区域」重试。");
      return;
    }
    announce(message || (stale ? "下方仍是原区域，请点「查看区域」后再选。" : ""));
  }

  function regionEdited(event) {
    if (range && event.target === mappingForm.elements.namedItem("field_" + range.field)) {
      clearRange();
      announce("已手动编辑目标字段，未添加的选区已取消。");
      return;
    }
    if (range && event.target === preview.querySelector("[data-intake-assign-field]")) {
      clearRange();
      announce("已切换目标字段，未添加的选区已取消。");
      return;
    }
    const form = event.target.form;
    if (!form?.matches("[data-intake-field-window]") || !preview.contains(form)) return;
    pending?.abort();
    pending = null;
    updateGrid(form);
  }

  activate();
  document.addEventListener("input", regionEdited);
  document.addEventListener("change", regionEdited);
  document.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button || !preview.contains(button) || button.disabled || button.hidden || pending) return;
    const form = preview.querySelector("[data-intake-field-window]");
    if (region(form) !== displayedRegion) {
      updateGrid(form);
      return;
    }
    const field = preview.querySelector("[data-intake-assign-field]");
    if (!field) return;
    const input = mappingForm.elements.namedItem("field_" + field.value);
    if (!input || input.readOnly || input.disabled) return;
    if (button === preview.querySelector("[data-intake-range-cancel]")) {
      clearRange();
      announce("已取消，原有选择保留。");
    } else if (button === preview.querySelector("[data-intake-range-start]")) {
      range = { field: field.value };
      showRangeTools();
      announce("在当前预览中点同一列的首尾两格，再点「添加」。");
    } else if (button === preview.querySelector("[data-intake-range-apply]")) {
      if (!range?.cells || range.field !== field.value) return;
      const cells = range.cells;
      clearRange();
      addCells(input, field, cells);
    } else if (button.dataset.intakeMapCell) {
      if (range && range.field !== field.value) {
        clearRange();
        announce("目标字段已变化，请重新选择。");
      } else if (range) {
        selectEndpoint(button, input);
      } else {
        addCells(input, field, [button.dataset.intakeMapCell]);
      }
    }
  });

  document.addEventListener("submit", async event => {
    if (event.target === mappingForm && range?.first && range.count !== 0) {
      event.preventDefault();
      announce("选区还没添加。请先完成选择并点「添加」，或点「取消」后再保存。");
      preview.querySelector(range.cells ? "[data-intake-range-apply]" : "[data-intake-range-cancel]").focus();
      return;
    }
    if (!event.target.matches("[data-intake-field-window]") || !preview.contains(event.target)) return;
    event.preventDefault();
    const form = event.target;
    const url = new URL(location.href);
    url.search = region(form);
    // Only the last requested window may replace the grid or announce an error.
    pending?.abort();
    const request = new AbortController();
    pending = request;
    updateGrid(form, "正在读取新区域，已填写的字段会保留。");
    try {
      const response = await fetch(url, {
        credentials: "same-origin", cache: "no-store", redirect: "error", signal: request.signal,
      });
      if (response.status === 503 && pending === request && form.isConnected) {
        // The same coordinates must not reactivate an unverified source.
        displayedRegion = null;
        preview.querySelector(".intake-grid-wrap").replaceChildren();
      }
      if (!response.ok) throw new Error();
      const html = await response.text();
      if (pending !== request || !form.isConnected) return;
      const fragment = new DOMParser().parseFromString(html, "text/html")
        .getElementById("intake-field-preview");
      if (!fragment?.querySelector("[data-intake-field-window]")) throw new Error();
      const pick = preview.querySelector("[data-intake-assign-field]")?.value;
      pending = null;
      preview.replaceWith(fragment);
      preview = fragment;
      activate(pick);
      // These links live outside the refreshed grid. Keep each target type and revision.
      const displayed = new URLSearchParams(displayedRegion);
      for (const link of document.querySelectorAll("[data-intake-keep-region]")) {
        const target = new URL(link.href);
        for (const key of ["sheet", "row", "column"]) {
          target.searchParams.set(key, displayed.get(key));
        }
        link.setAttribute("href", target.search);
      }
      history.replaceState(history.state, "", url);
    } catch {
      if (pending !== request) return;
      pending = null;
      updateGrid(form, "无法加载新区域，已保留原表和填写内容。请点「查看区域」重试。");
    }
  });
})();
