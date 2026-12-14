"use strict";
(() => {
  const box = document.querySelector("[data-paste]");
  if (!box) return;
  const fields = [...document.querySelectorAll('#step-form .fields :is(input,select,textarea)')].filter(f => !["hidden","checkbox","file","password"].includes(f.type));
  const labels = fields.map(f => f.closest("label").firstChild.textContent.replace(/（选填）$/, "").trim());
  box.querySelector("[data-columns]").textContent = "列顺序：" + labels.join("　|　");
  const status = box.querySelector("[role=status]");
  box.querySelector("button").addEventListener("click", () => {
    const text = box.querySelector("textarea").value.replace(/\r/g,"").replace(/\n+$/,"");
    const updates = new Map();
    const named = !text.includes("\t");
    const parts = text.split(named ? "\n" : "\t");
    if (!named && (text.includes("\n") || parts.length !== fields.length)) {
      status.textContent = "请只复制一行，包含全部 " + fields.length + " 列。"; return;
    }
    for (let i=0;i<parts.length;i++) {
      const part = parts[i], eq = part.indexOf("=");
      const index = named ? labels.indexOf(part.slice(0,eq).trim()) : i;
      const field = fields[index];
      if (!field || (named && eq<1) || updates.has(field)) {
        status.textContent = "第 " + (i+1) + " 项名称重复或不匹配，请按上面的列名填写。"; return;
      }
      let value = part.slice(named ? eq+1 : 0).trim();
      if (!value) continue;
      if (field.tagName === "SELECT") {
        const option = [...field.options].find(o => o.label===value || o.value===value);
        value = option?.value || "";
      }
      const test = field.cloneNode(true);
      test.value = value;
      if (!value || test.value!==value || !test.checkValidity() || (test.maxLength>=0 && value.length>test.maxLength)) {
        status.textContent = "请核对第 " + (i+1) + " 项「" + labels[index] + "」的格式或选项。"; return;
      }
      updates.set(field,value);
    }
    for (const [field,value] of updates) field.value=value;
    status.textContent="已填入 " + updates.size + " 项，请核对后手动保存。";
    if (updates.size) {
      const result=document.createElement("p");
      result.className="ok";
      result.setAttribute("role","status");
      result.textContent=status.textContent;
      box.parentElement?.querySelector("[data-paste-result]")?.remove();
      result.dataset.pasteResult="true";
      box.after(result);
      box.open=false;
      result.scrollIntoView({block:"nearest"});
    }
  });
})();
