"use strict";
(() => {
  const box = document.querySelector("[data-paste]");
  if (!box) return;
  const preview = document.querySelector("[data-mark-preview]");
  function resetMarks() {
    if (!preview?.isConnected) return;
    preview.closest("form").querySelector(".save-bar")?.remove();
    preview.remove();
  }
  preview?.closest("form").addEventListener("input", event => {
    if (event.target.name !== "confirmed_marks" && event.target.name !== "marks") resetMarks();
  });
  const fields = [...document.querySelectorAll('#step-form > .fields :is(input,select,textarea)')].filter(f => f.name !== "usage_reason" && !["hidden","checkbox","file","password"].includes(f.type));
  const labels = fields.map(f => f.closest("label").firstChild.textContent.replace(/（(?:选填|正向必选)）$/, "").trim());
  const barcodeCheck = document.querySelector('#step-form [name="other_barcodes"]');
  const barcodeEdits = new Map();
  if (barcodeCheck) {
    for (const field of fields) {
      if (field.name !== "code" && field.name !== "carton_code") continue;
      let previous = field.value;
      const edited = () => {
        if (field.value !== previous) barcodeCheck.checked = false;
        previous = field.value;
      };
      field.addEventListener("input", edited);
      field.addEventListener("change", edited);
      barcodeEdits.set(field, edited);
    }
  }
  const extra = document.querySelector("[data-extra-fields]");
  const source = fields.find(field => field.name === "source" && field.tagName === "SELECT");
  source?.addEventListener("change", () => {
    if (extra && source.value === "反推估价") extra.open = true;
  });
  box.querySelector("[data-columns]").textContent = "列顺序：" + labels.join("　|　");
  const status = box.querySelector("[role=status]");
  box.querySelector("button").addEventListener("click", () => {
    box.parentElement?.querySelector("[data-paste-result]")?.remove();
    const text = box.querySelector("textarea").value.replace(/\r/g,"").replace(/\n+$/,"");
    const updates = new Map();
    const seen = new Set();
    const named = !text.includes("\t");
    const parts = text.split(named ? "\n" : "\t");
    // Preserve the old material column order without carrying another row's pricing.
    const pricing = fields.findIndex(field => field.name === "spare_pricing");
    if (!named && pricing >= 0 && parts.length === fields.length - 1) {
      parts.splice(pricing, 0, "");
    }
    if (!named && (text.includes("\n") || parts.length !== fields.length)) {
      status.textContent = "请只复制一行，包含全部 " + fields.length + " 列。"; return;
    }
    for (let i=0;i<parts.length;i++) {
      const part = parts[i], eq = part.indexOf("=");
      const index = named ? labels.indexOf(part.slice(0,eq).trim()) : i;
      const field = fields[index];
      if (!field || (named && (eq<1 || labels.lastIndexOf(labels[index]) !== index)) || seen.has(field)) {
        status.textContent = "第 " + (i+1) + " 项名称重复或不匹配，请按上面的列名填写。"; return;
      }
      seen.add(field);
      let value = part.slice(named ? eq+1 : 0).trim();
      if (!value) {
        if (!named && index === pricing) updates.set(field, "");
        continue;
      }
      if (field.tagName === "SELECT") {
        const matches = [...field.options].filter(o => o.label === value || o.value === value);
        if (new Set(matches.map(o => o.value)).size > 1) {
          status.textContent = "第 " + (i+1) + " 项「" + labels[index] + "」匹配多个选项，请核对后再填写。";
          return;
        }
        value = matches[0]?.value || "";
      }
      const test = field.cloneNode(true);
      test.value = value;
      if (!value || test.value!==value || !test.checkValidity() || (test.maxLength>=0 && value.length>test.maxLength)) {
        status.textContent = "请核对第 " + (i+1) + " 项「" + labels[index] + "」的格式或选项。"; return;
      }
      updates.set(field,value);
    }
    if (named && pricing >= 0 && !updates.has(fields[pricing]) &&
        [...updates.keys()].some(field => field.name === "spare")) {
      updates.set(fields[pricing], "");
    }
    if (updates.size) resetMarks();
    const fees = document.querySelector("#step-form [data-process-fees]");
    const reselect = [...updates.keys()].some(field => ["item","vendor","offer","source","unit"].includes(field.name));
    if (fees && updates.size && (!named || reselect)) {
      for (const field of fees.querySelectorAll("input, select")) field.value = "";
      fees.open = true;
    }
    if (extra && named && reselect) {
      for (const field of extra.querySelectorAll('[name="design_stars"], [name="response_stars"]')) field.value = "";
    }
    if (extra && updates.size && (!named || (reselect && extra.querySelector('[name="fabric"]')))) {
      for (const field of extra.querySelectorAll("input, select, textarea")) {
        if (field.type === "checkbox") field.checked = false;
        else field.value = "";
      }
    }
    for (const [field,value] of updates) {
      field.value=value;
      // Assigning .value doesn't fire an input event.
      barcodeEdits.get(field)?.();
    }
    if (extra && source?.value === "反推估价") extra.open = true;
    const reason = document.querySelector('#step-form [name="usage_reason"]');
    if (reason && updates.size) reason.value = "";
    status.textContent="已填入 " + updates.size + " 项，请核对后手动保存。";
    if (updates.size) {
      const result=document.createElement("p");
      result.className="ok";
      result.setAttribute("role","status");
      result.textContent=status.textContent;
      result.dataset.pasteResult="true";
      box.after(result);
      box.open=false;
      result.scrollIntoView({block:"nearest"});
    }
  });
})();
