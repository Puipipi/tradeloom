(() => {
  "use strict";
  const get = id => document.getElementById(id);
  const form = get("photo-form");
  // Open the local editor without a hash navigation in the desktop view.
  const promoLink = get("seller-preparation")?.querySelector?.('a[href="#promo-title"]');
  promoLink?.addEventListener("click", event => {
    if (document.documentElement.dataset.tradeloomDesktop !== "1" || event.defaultPrevented ||
        event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const heading = get("promo-title");
    const editor = heading?.closest("details");
    if (!editor) return;
    event.preventDefault();
    editor.open = true;
    heading.tabIndex = -1;
    heading.focus({preventScroll: true});
    heading.scrollIntoView({block: "start"});
  });
  const items = [];
  const supported = file => /\.(jpe?g|png|tiff?)$/i.test(file.name);
  const defaultCaption = file => Array.from(file.name.replace(/\.[^.]+$/, "")).slice(0, 40).join("");
  let controller = null;
  let reviewed = null;
  const mark = () => JSON.stringify([form.elements.purpose.value, form.elements.recipient.value]);
  // The browser can restore field values without firing an input event.
  const bookSelection = () => {
    const {book, book_currency, sheet, columns, title, purpose} = form.elements;
    if (book.value) return JSON.stringify([
      book.value, book_currency.value,
      items.map(item => Array.from(item.fields.querySelectorAll("input"), field => field.disabled ? null : field.value)),
    ]);
    if (!sheet.checked) return "";
    // Marked sheets use the recipient and purpose in place of internal text.
    return JSON.stringify(["sheet", columns.value, purpose.value ? null : [
      title.value, items.map(item => item.caption.disabled ? null : item.caption.value),
    ]]);
  };
  function reviewSettings() {
    const names = ["sharpness", "brightness", "color"];
    // Customer books always use JPEG at 2000 px.
    if (!form.elements.book.value) names.push("format", "edge");
    return {mark: mark(), book: bookSelection(), images: JSON.stringify(names.map(name => form.elements[name]?.value))};
  }
  function stillCurrent(expected) {
    const current = reviewSettings();
    const message = current.mark !== expected.mark ? "水印信息已变更，请重新预览后再导出。"
      : current.book !== expected.book ? "画册内容或报价已变更，请重新预览后再导出。"
      : current.images !== expected.images ? "图片设置已变更，请重新预览后再导出。" : "";
    if (!message) return true;
    reflect();
    notify(message, true);
    return false;
  }
  let matches = [];
  let lookup = null;

  function fillMatches(item) {
    item.picker.replaceChildren(new Option("从搜索结果选择款式", ""));
    matches.forEach((sku, i) => item.picker.add(new Option(sku.sku + " · " + sku.name, String(i))));
    item.picker.hidden = !matches.length;
  }
  function clearMatches() {
    lookup?.abort();
    lookup = null;
    matches = [];
    items.forEach(fillMatches);
    get("match-info").textContent = "";
  }
  get("catalog-search").addEventListener("input", clearMatches);
  get("search-skus").onclick = async () => {
    clearMatches();
    const pending = new AbortController();
    lookup = pending;
    const data = new FormData();
    for (const name of ["term","size","material","floor","ceiling","currency","csrfmiddlewaretoken"]) {
      data.set(name, form.elements.namedItem(name).value);
    }
    data.set("action", "find_skus");
    get("match-info").textContent = "正在查找…";
    try {
      const response = await fetch(location.pathname, {method:"POST", body:data, signal:pending.signal, redirect:"error"});
      const result = await response.json();
      if (lookup !== pending) return;
      if (result.error) return void (get("match-info").textContent = result.error);
      if (!response.ok) throw new Error();
      matches = result.matches;
      items.forEach(fillMatches);
      get("match-info").textContent = result.more ? "只显示前 100 款，请缩小范围。" : "找到 " + matches.length + " 款。";
    } catch {
      if (lookup === pending) get("match-info").textContent = "查询失败，请检查登录和连接。";
    }
  };

  function notify(message, error = false) {
    get("notice").textContent = message;
    get("notice").classList.toggle("problem", error);
  }
  function invalidate() {
    controller?.abort();
    get("images").value = "";
    controller = null;
    reviewed = null;
    get("export").disabled = true;
    get("enhance-batch").disabled = get("preview").disabled = !items.length;
    get("proof").hidden = true;
    get("proof").removeAttribute?.("src");
    const book = !!form.elements.book.value;
    const marked = !!form.elements.purpose.value;
    if (!marked) form.elements.recipient.value = "";
    get("recipient-mark").hidden = form.elements.recipient.disabled = !marked;
    form.elements.recipient.required = marked;
    get("preview").textContent = marked ? "预览水印版" : "预览无水印版";
    get("export").textContent = marked ? "导出水印 ZIP" : "导出无水印 ZIP";
    get("customer-options").hidden = !book;
    get("catalog-search").hidden = !book;
    get("sheet-option").hidden = book;
    form.elements.format.closest(".pair").hidden = book;
    get("layout").hidden = book || !form.elements.sheet.checked;
    for (const item of items) {
      item.caption.hidden = item.caption.disabled = book || marked;
      item.fields.hidden = !book;
      for (const input of item.fields.querySelectorAll("input")) {
        input.disabled = !book || (input.name === "book_price" && !form.elements.book_currency.value);
        input.parentElement.hidden = input.disabled;
      }
      item.image.hidden = true;
      item.image.removeAttribute?.("src");
      item.info.textContent = "";
      item.info.classList.toggle("problem", false);
    }
    notify(items.length ? "请预览当前设置，确认效果后导出。" : "请先选择照片。");
  }
  function replacePhoto(item) {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = get("photos").accept;
    input.onchange = () => {
      const file = input.files[0];
      if (!file || !items.includes(item)) return;
      if (!supported(file) || !file.size || file.size > 8 * 1048576) {
        return notify("未替换。请选择不超过 8 MB 的 JPEG、PNG 或单页 TIFF，文件不能为空。", true);
      }
      const bytes = items.reduce((n, other) => n + (other === item ? file.size : other.file.size), 0);
      if (bytes > 24 * 1048576) return notify("未替换。请将本批图片控制在 24 MB 内。", true);
      // A retry may have the same stem as a hand-written caption.
      if (item.caption.value !== defaultCaption(item.file)) item.captionEdited = true;
      if (!item.captionEdited) item.caption.value = defaultCaption(file);
      item.file = file;
      render();
      item.replace.focus();
    };
    input.click();
  }
  function clearBatch() {
    items.length = 0;
    form.elements.recipient.value = "";
    form.elements.title.value = form.elements.title.defaultValue;
    form.elements.book_currency.value = "";
    clearMatches();
    render();
  }
  function render() {
    get("gallery").replaceChildren();
    get("empty").hidden = !!items.length;
    const bytes = items.reduce((sum, item) => sum + item.file.size, 0);
    const size = bytes < 1048576 ? Math.ceil(bytes / 1024) + " KB" : (bytes / 1048576).toFixed(2) + " MB";
    get("summary").textContent = items.length + " 张 · " + size;
    for (const item of items) {
      const card = document.createElement("div");
      const filename = document.createElement("strong");
      filename.textContent = item.file.name;
      item.image.alt = item.file.name + " 处理效果";
      item.caption.setAttribute("aria-label", item.file.name + " 的图注");
      item.picker.setAttribute("aria-label", item.file.name + " 选款");
      const replace = document.createElement("button");
      replace.type = "button";
      replace.textContent = "替换";
      replace.setAttribute("aria-label", "替换 " + item.file.name);
      replace.onclick = () => replacePhoto(item);
      item.replace = replace;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "移除";
      remove.setAttribute("aria-label", "移除 " + item.file.name);
      remove.onclick = () => {
        items.splice(items.indexOf(item), 1);
        if (items.length) render();
        else clearBatch();
      };
      const actions = document.createElement("div");
      actions.className = "toolbar";
      actions.append(replace, remove);
      card.append(item.image, filename, item.caption, item.fields, item.info, actions);
      get("gallery").append(card);
    }
    invalidate();
  }
  for (const button of form.querySelectorAll("[data-select]")) {
    const input = get(button.dataset.select);
    if (input.id === "folder" && !("webkitdirectory" in input)) button.hidden = true;
    button.onclick = () => input.click();
    input.onchange = () => {
      const files = Array.from(input.files);
      input.value = "";
      const selected = files.filter(supported);
      const size = [...items.map(item => item.file), ...selected].reduce((n, file) => n + file.size, 0);
      if (items.length + selected.length > 24 || size > 24 * 1048576) {
        return notify("本次未添加。请分批选择，累计不超过 24 张、24 MB。", true);
      }
      for (const file of selected) {
        const image = new Image();
        const caption = document.createElement("input");
        caption.type = "text";
        caption.name = "caption";
        caption.maxLength = 40;
        caption.value = defaultCaption(file);
        const fields = document.createElement("div");
        const picker = document.createElement("select");
        fields.append(picker);
        const edit = {};
        for (const [key, title, limit] of [
          ["code", "对外款号", 120], ["product", "品名", 300], ["spec", "规格与材质", 430],
          ["minimum", "起订量", 9], ["unit", "单位，如 roll", 16], ["price", "对外单价", 20]
        ]) {
          const label = document.createElement("label");
          label.textContent = title;
          const field = document.createElement("input");
          field.type = "text";
          field.maxLength = limit;
          field.name = "book_" + key;
          edit[key] = field;
          label.append(field);
          fields.append(label);
        }
        picker.onchange = () => {
          const sku = matches[picker.value];
          if (!sku) return;
          edit.code.value = sku.sku;
          edit.product.value = sku.name;
          edit.spec.value = [sku.size, sku.material].filter(Boolean).join(" · ");
          edit.minimum.value = edit.unit.value = edit.price.value = "";
          picker.value = "";
          invalidate();
        };
        fillMatches({picker});
        const item = {file, caption, fields, picker, image, info: document.createElement("small"), captionEdited: false};
        caption.oninput = () => { item.captionEdited = true; };
        items.push(item);
      }
      render();
      if (selected.length !== files.length) {
        const skipped = files.filter(file => !supported(file));
        notify("已跳过 " + skipped.length + " 个不支持的文件，包括 " +
          skipped.slice(0, 3).map(file => file.name).join("、") + (skipped.length > 3 ? "…" : "。"), true);
      }
    };
  }
  get("clear").onclick = clearBatch;
  function reflect() {
    for (const slider of form.querySelectorAll("input[type=range]")) {
      slider.previousElementSibling.value = slider.value + "%";
    }
    invalidate();
  }
  get("neutral").onclick = () => {
    for (const slider of form.querySelectorAll("input[type=range]")) slider.value = 100;
    reflect();
  };
  form.addEventListener("input", event => {
    if (event.target === form.elements.book_currency) {
      for (const item of items) item.fields.querySelector('[name=book_price]').value = "";
    }
    if (event.target.type !== "file") reflect();
  });
  get("enhance-batch").onclick = () => {
    get("sharpness").value = 150;
    get("brightness").value = get("color").value = 110;
    reflect();
    get("preview").click();
  };
  get("preview").onclick = async () => {
    invalidate();
    const recipient = form.elements.recipient.value.trim();
    if (form.elements.purpose.value && !recipient) {
      notify("请先填写一家收件单位的简称或编号。", true);
      form.elements.recipient.focus();
      return;
    }
    const pending = new AbortController();
    controller = pending;
    const data = new FormData(form);
    const settings = reviewSettings();
    data.delete("images");
    for (const {file} of items) data.append("images", file, file.name);
    data.set("action", "preview");
    get("enhance-batch").disabled = get("preview").disabled = true;
    notify("正在生成预览…");
    try {
      const response = await fetch(location.pathname, {method: "POST", body: data, signal: pending.signal, redirect: "error"});
      const result = await response.json();
      if (controller !== pending || !stillCurrent(settings)) return;
      if (result.error) return notify(result.error, true);
      if (!response.ok || result.rows.length !== items.length) throw new Error();
      result.rows.forEach((row, i) => {
        const item = items[i];
        item.info.classList.toggle("problem", !!row.error);
        item.info.textContent = row.error || row.summary || row.output + " · " + row.width + " × " + row.height;
        if (!row.error) {
          item.image.src = row.src;
          item.image.hidden = false;
        }
      });
      if (result.sheet) {
        get("proof").src = result.sheet;
        get("proof").hidden = false;
      }
      const errors = result.rows.filter(row => row.error);
      const approved = result.ok && !errors.length;
      reviewed = approved ? settings : null;
      get("export").disabled = !approved;
      const ready = recipient ? "已为「" + recipient + "」添加水印。请核对收件单位和用途后导出。"
        : "无水印预览。请核对照片和图注后导出。";
      notify(approved ? ready : errors.length + " 张未通过，请替换或移除后重新预览。", !approved);
      if (errors.length) {
        const first = items[result.rows.findIndex(row => row.error)];
        const jump = document.createElement("button");
        jump.type = "button";
        jump.textContent = "定位 " + first.file.name;
        jump.onclick = () => first.replace.focus();
        get("notice").append(jump);
        if (errors.length < items.length) {
          const skip = document.createElement("button");
          skip.type = "button";
          skip.textContent = "移除未通过的 " + errors.length + " 张及其图注和报价";
          skip.onclick = () => {
            if (!skip.isConnected || !stillCurrent(settings)) return;
            // Keep each surviving File with its own controls, even for duplicate basenames.
            for (let i = result.rows.length - 1; i >= 0; i--) {
              if (result.rows[i].error) items.splice(i, 1);
            }
            render();
            notify("已移除 " + errors.length + " 张，保留 " + items.length + " 张。请重新预览并核对顺序。");
            get("preview").focus();
          };
          get("notice").append(skip);
        }
      }
    } catch {
      if (controller === pending) notify("预览未完成，请检查登录状态和连接后重试。", true);
    } finally {
      if (controller === pending) {
        controller = null;
        get("enhance-batch").disabled = get("preview").disabled = false;
      }
    }
  };
  form.onsubmit = event => {
    if (!reviewed || event.submitter !== get("export") || !stillCurrent(reviewed)) return event.preventDefault();
    try {
      const transfer = new DataTransfer();
      for (const {file} of items) {
        transfer.items.add(new File([file], file.name, {type: file.type}));
      }
      get("images").files = transfer.files;
      notify("正在生成 ZIP，请留意下载提示。");
    } catch {
      event.preventDefault();
      notify("此环境不支持批量导出，请使用新版桌面端。", true);
    }
  };
  render();
})();
