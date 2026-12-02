"use strict";
(() => {
  const form = document.querySelector("[data-testid='intake-execution-plan-form']");
  if (!form) return;
  const candidates = JSON.parse(document.getElementById("enterprise-plan-source-choices")?.textContent || "[]");
  const sourceLabels = new Map();
  for (const candidate of candidates) {
    for (const field of Object.values(candidate.fields)) {
      for (const cell of field.cells) sourceLabels.set(cell.token, candidate.label + " · " + field.label + " · " + cell.label);
    }
  }

  function selectItems(select, placeholder, items) {
    select.replaceChildren(new Option(placeholder, ""), ...items.map(([value, label]) => new Option(label, value)));
    select.disabled = !items.length;
  }

  function refreshSourcePicker(editor) {
    const type = editor.querySelector("[data-plan-source-type]");
    const candidate = editor.querySelector("[data-plan-source-candidate]");
    const field = editor.querySelector("[data-plan-source-field]");
    const cell = editor.querySelector("[data-plan-source-cell]");
    const add = editor.querySelector("[data-plan-source-add]");
    const choices = candidates.filter(item => item.type === type.value);
    const previous = [candidate.value, field.value, cell.value];
    selectItems(candidate, "选择候选工作簿", choices.map(item => [item.id, item.label]));
    candidate.value = choices.some(item => item.id === previous[0]) ? previous[0] : "";
    const selected = choices.find(item => item.id === candidate.value);
    const fields = Object.entries(selected?.fields || {});
    selectItems(field, "选择字段", fields.map(([key, item]) => [key, item.label]));
    field.value = fields.some(([key]) => key === previous[1]) ? previous[1] : "";
    const cells = selected?.fields[field.value]?.cells || [];
    selectItems(cell, "选择工作表和单元格", cells.map(item => [item.token, item.label]));
    cell.value = cells.some(item => item.token === previous[2]) ? previous[2] : "";
    add.disabled = !cell.value;
  }

  function sourceTokens(editor) {
    return editor.closest("[data-plan-row]").querySelector("[data-plan-source-tokens]");
  }

  function selectedTokens(editor) {
    return sourceTokens(editor).value.split(",").map(token => token.trim()).filter(Boolean);
  }

  function renderSources(editor) {
    const list = editor.querySelector("[data-plan-source-linked]");
    list.replaceChildren();
    selectedTokens(editor).forEach(token => {
      const item = document.createElement("div");
      const label = document.createElement("small");
      label.textContent = sourceLabels.get(token) || "来源不可用，请移除后重新选择。";
      const remove = document.createElement("button");
      remove.className = "button secondary small";
      remove.type = "button";
      remove.dataset.planSourceRemove = token;
      remove.textContent = "移除来源";
      item.append(label, remove);
      list.append(item);
    });
  }

  function activate(root) {
    for (const row of root.querySelectorAll("[data-plan-row]")) {
      row.querySelector("[data-plan-picker]").hidden = false;
      row.querySelector("[data-plan-keys]").hidden = true;
      row.querySelector("[data-plan-remove]").hidden = false;
      const editor = row.querySelector("[data-plan-source-editor]");
      editor.hidden = false;
      refreshSourcePicker(editor);
      renderSources(editor);
    }
  }

  activate(form);
  for (const button of form.querySelectorAll("[data-plan-add]")) button.hidden = false;
  form.addEventListener("click", event => {
    const add = event.target.closest("[data-plan-add]");
    const remove = event.target.closest("[data-plan-remove]");
    const addSource = event.target.closest("[data-plan-source-add]");
    const removeSource = event.target.closest("[data-plan-source-remove]");
    if (add) {
      const kind = add.dataset.planAdd;
      const fragment = form.querySelector('[data-plan-template="' + kind + '"]').content.cloneNode(true);
      activate(fragment);
      form.querySelector('[data-plan-rows="' + kind + '"]').append(fragment);
    } else if (remove) remove.closest("[data-plan-row]").remove();
    else if (addSource || removeSource) {
      const editor = event.target.closest("[data-plan-source-editor]");
      let tokens = selectedTokens(editor);
      if (addSource) {
        const token = editor.querySelector("[data-plan-source-cell]").value;
        if (token && !tokens.includes(token)) tokens.push(token);
        editor.querySelector("[data-plan-source-status]").textContent = "来源将随计划草稿保存。";
      } else {
        tokens = tokens.filter(token => token !== removeSource.dataset.planSourceRemove);
      }
      sourceTokens(editor).value = tokens.join(",");
      renderSources(editor);
    }
  });
  form.addEventListener("change", event => {
    const picker = event.target.closest("[data-plan-ref-picker]");
    if (picker) picker.closest("[data-plan-row]").querySelector("[data-plan-ref-keys]").value =
      Array.from(picker.selectedOptions, option => option.value).join(",");
    const editor = event.target.closest("[data-plan-source-editor]");
    if (editor) refreshSourcePicker(editor);
  });
})();
