(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const field = key => byId("promo-" + key);
  const product = field("product"), code = field("code"), material = field("material");
  const spec = field("spec"), body = field("body"), preview = field("preview"), source = field("source");
  const check = field("confirm"), copy = field("copy"), status = field("status");
  const gallery = byId("gallery"), save = byId("fabric-save");
  const bilingual = field("bilingual"), english = field("english");
  const enName = field("en-product"), enMaterial = field("en-material");
  const enSpec = field("en-spec"), enBody = field("en-body");
  let choices = [], chosen, reviewed = "", facts;

  // Only whole public terms. trade_terms.describe reads complete production
  // instructions in the opposite direction. Never infer wire, edges or colours.
  const products = new Map([["丝带", "Ribbon"], ["彩带", "Ribbon"], ["缎带", "Satin ribbon"],
    ["雪纱带", "Organza ribbon"], ["蝴蝶结", "Bow"]]);
  const fabrics = new Map([["雪纱", "organza"], ["色丁", "satin"], ["缎面", "satin"]]);
  const colours = new Map([["红色", "red"], ["白色", "white"], ["黑色", "black"]]);

  function materialTerm(text) {
    if (text === "蓝底白圆点") return "white polka dots on blue";
    const match = /^(红色|白色|黑色)?(雪纱|色丁|缎面)$/.exec(text);
    return match ? [colours.get(match[1]), fabrics.get(match[2])].filter(Boolean).join(" ") : "";
  }

  function dimension(text) {
    const match = /^(带宽|宽|每卷)?\s*(\d{1,6}(?:\.\d{1,6})?)\s*(毫米|mm|米|m|码|yd)\s*(每卷)?$/i.exec(text);
    if (!match || Number(match[2]) <= 0) return "";
    const [, prefix, value, unit, suffix] = match;
    if (/^(毫米|mm)$/i.test(unit)) return prefix && prefix !== "每卷" && !suffix ? "Width " + value + " mm" : "";
    if (!(prefix === "每卷" && !suffix || !prefix && suffix)) return "";
    return value + (/^(米|m)$/i.test(unit) ? " m" : " yd") + " per roll";
  }

  function englishDraft(name, style, target) {
    const size = spec.value.trim(), intro = body.value.trim();
    if (!facts || facts.name !== name) enName.value = products.get(name) || "";
    if (!facts || facts.target !== target) enMaterial.value = materialTerm(target);
    if (!facts || facts.size !== size) enSpec.value = dimension(size);
    if (!facts || facts.name !== name || facts.style !== style || facts.target !== target ||
        facts.size !== size || facts.intro !== intro) {
      enBody.value = intro === body.defaultValue.trim() ? enBody.defaultValue : "";
    }
    facts = { name, style, target, size, intro };
    english.hidden = !bilingual.checked;
    enSpec.disabled = !size;
    if (!bilingual.checked || !enName.value.trim() || !enMaterial.value.trim() ||
        (size && !enSpec.value.trim()) || (intro && !enBody.value.trim())) return "";
    const title = enName.value.trim() + (style ? " (style " + style + ")" : "") +
      " · " + enMaterial.value.trim() + " preview";
    return [title, size && enSpec.value.trim(), enBody.value.trim(),
      "This image is a digital mockup. Please check colour and texture against a physical sample.",
    ].filter(Boolean).join("\n\n");
  }

  function selectProduct(row) {
    chosen = row;
    facts = null;
    product.readOnly = code.readOnly = !!row;
    product.value = row?.name || "";
    code.value = row?.code || "";
    spec.value = "";
    body.value = body.defaultValue;
    reviewed = "";
  }

  // Use only the two public fields of an active catalog row. A row's input
  // survives gallery reordering, unlike its position or the photo's name.
  function refreshChoices() {
    if (chosen?.input !== choices[Number(source.value) - 1]?.input) reviewed = "";
    choices = [];
    source.replaceChildren(new Option("手动填写", ""));
    const marked = bilingual.checked && byId("photo-form").elements.purpose.value;
    for (const card of marked ? [] : gallery.children) {
      const input = card.querySelector('[name="book_product"]:enabled');
      const name = input?.value.trim();
      if (!name) continue;
      const style = card.querySelector('[name="book_code"]').value.trim();
      choices.push({ input, name, code: style });
      source.add(new Option(name + (style ? " · " + style : ""), String(choices.length)));
    }
    field("source-label").hidden = !choices.length;
    if (chosen) {
      const i = choices.findIndex(row => row.input === chosen.input &&
        row.name === chosen.name && row.code === chosen.code);
      if (i < 0) selectProduct();
      else source.value = String(i + 1);
    }
    render();
  }

  function render() {
    const name = product.value.trim(), target = material.value.trim(), style = code.value.trim();
    const title = name + (style ? "（款号 " + style + "）" : "") + " · " + target + "搭配提案";
    const translation = englishDraft(name, style, target);
    const incomplete = bilingual.checked && !translation;
    const text = !save.disabled && name && target ? [
      title, spec.value.trim(), body.value.trim(), "配图为模拟效果，颜色和纹理以实物打样为准。",
      translation,
    ].filter(Boolean).join("\n\n") : "";
    if (incomplete || !check.checked || reviewed !== text || preview.value !== text) reviewed = "";
    if (preview.value !== text) preview.value = text;
    preview.rows = bilingual.checked ? 16 : 8;
    check.disabled = !text || incomplete;
    check.checked = !!reviewed;
    copy.disabled = !reviewed;
    status.textContent = save.disabled ? "请先完成贴图并切回模拟图。" :
      !text ? "请填写品名和目标材质或花纹。" :
      incomplete ? "请按已核实的中文内容补齐英文空白项，再核对双语预览。" :
      reviewed ? "将复制完整文案，图片可在上方单独保存。" : "核对预览后勾选确认，即可复制。";
  }

  source.addEventListener("change", () => {
    selectProduct(choices[Number(source.value) - 1]);
    render();
  });
  bilingual.addEventListener("change", refreshChoices);
  for (const input of [product, code, material, spec, body, enName, enMaterial, enSpec, enBody])
    input.addEventListener("input", render);
  for (const event of ["input", "change"]) {
    byId("photo-form").addEventListener(event, e => {
      if (gallery.contains(e.target) || ["book", "purpose"].includes(e.target.name)) refreshChoices();
    });
  }
  new MutationObserver(refreshChoices).observe(gallery, {childList: true});
  new MutationObserver(render).observe(save, {attributes: true, attributeFilter: ["disabled"]});

  // The material picker clears its file control during change. Capture
  // replacements even when two different files have the same display name.
  for (const key of ["base", "swatch"]) {
    byId("fabric-" + key).addEventListener("change", e => {
      if (!e.target.files.length) return;
      if (byId("fabric-" + key + "-name").title) {
        if (key === "base") {
          source.value = "";
          selectProduct();
        } else {
          material.value = spec.value = "";
          body.value = body.defaultValue;
        }
      }
      reviewed = "";
      render();
    }, true);
  }
  byId("fabric-clear").addEventListener("click", () => {
    source.value = material.value = "";
    selectProduct();
    render();
  });
  check.addEventListener("change", () => {
    const accepted = check.checked, seen = preview.value;
    refreshChoices();
    if (!check.disabled && accepted && seen && seen === preview.value) {
      reviewed = seen;
      check.checked = true;
    }
    render();
  });
  copy.addEventListener("click", async () => {
    // Recheck silent value changes and removal of the selected catalog row.
    refreshChoices();
    const text = reviewed;
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      if (reviewed === text) status.textContent = "已复制完整文案。";
    } catch {
      if (reviewed !== text) return;
      preview.focus();
      preview.select();
      status.textContent = "请按 Ctrl+C 手动复制选中的完整文案。";
    }
  });
  refreshChoices();
})();
