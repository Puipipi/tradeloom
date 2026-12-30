"use strict";
(() => {
  const panel = document.querySelector("[data-receipt-ocr]");
  const preview = document.querySelector("[data-expense-preview]");
  if (!panel || !preview || preview.hidden || panel.closest("form")) return;
  const source = preview.querySelector("textarea");
  const status = panel.querySelector("[role=status]");
  const start = panel.querySelector("[data-load]");
  const stop = panel.querySelector("[data-stop]");
  const picker = panel.querySelector("[data-picker]");
  const fileInput = picker.querySelector("input");
  const result = panel.querySelector("[data-result]");
  const output = result.querySelector("textarea");
  const root = new URL("/static/enterprise_portal/receipt-ocr/v1/", location.origin);
  const toolError = "本机识字工具暂时不可用，请改用上方的原文框手动输入。";
  let job;

  function clear(message = "") {
    clearTimeout(job?.timer);
    job?.request.abort();
    job?.worker?.terminate();
    job = null;
    fileInput.value = output.value = "";
    stop.hidden = picker.hidden = result.hidden = fileInput.disabled = true;
    start.hidden = false;
    status.textContent = message;
  }

  // Only load fixed assets and finish verification before enabling the picker.
  async function asset(name, integrity, bytes, signal) {
    const response = await fetch(new URL(name, root), {
      mode: "same-origin", credentials: "omit", redirect: "error", integrity, signal
    });
    if (!response.ok) throw Error();
    const data = await response.arrayBuffer();
    if (data.byteLength !== bytes) throw Error();
    return data;
  }

  start.addEventListener("click", async () => {
    if (job || !panel.open) return;
    const task = {request: new AbortController()};
    job = task;
    start.hidden = true;
    stop.hidden = false;
    status.textContent = "正在准备识字工具，准备好后再选图片…";
    task.timer = setTimeout(() => { if (job === task) clear(toolError); }, 45000);
    try {
      const [core, model] = await Promise.all([
        asset("tesseract-core-lstm.wasm.js",
          "sha384-lWCMZAMtmOXuoKarpaWpLArXiQPvYZg+0fqxA+vFgnwbHhJaHuJpK/DrhhbEPgVA",
          3954181, task.request.signal),
        asset("chi_sim.traineddata",
          "sha384-GhsN3+072v3RJ4ofmF8kUICeOlGlvBjdyz2cBQU8FJerfAv4skfnB3b3GaaZxDj3",
          2469156, task.request.signal)
      ]);
      if (job !== task) return;
      const worker = task.worker = new Worker(new URL("worker.js", root));
      worker.onerror = event => {
        event.preventDefault();
        if (job === task) clear(toolError);
      };
      worker.onmessage = ({data}) => {
        if (job !== task) return;
        clearTimeout(task.timer);
        if (data.ready && !task.busy) {
          picker.hidden = fileInput.disabled = false;
          status.textContent = "已准备好。选图后会自动识别，不会自动填入账单。";
          return;
        }
        if (!task.busy || data.failed || !data.text) {
          clear(task.busy ? "没有读到清晰的文字，请换图重试或手动输入。" : toolError);
          return;
        }
        worker.terminate();
        task.worker = null;
        result.hidden = false;
        output.value = data.text;
        status.textContent = data.clipped ? "只保留了前 4000 字，请裁小图片后重试。" : "请对照原图核实文字。尚未填入原文或记账。";
        output.focus();
      };
      worker.postMessage({core, model}, [core, model]);
    } catch {
      if (job === task) clear(toolError);
    }
  });

  function fits(w, h) {
    return w > 0 && h > 0 && w <= 4096 && h <= 4096 && w * h <= 8000000;
  }

  // Bound decoded pixels before allocating a bitmap. Extension and file size aren't enough.
  function validHeader(bytes, type) {
    if (bytes.byteLength < 33) return false;
    const view = new DataView(bytes);
    // Some workbook exports label PNG screenshots as .jpg. Verify the actual encoding.
    if (type !== "image/png" && type !== "image/jpeg") return false;
    if (view.getUint32(0) === 0x89504e47) {
      return view.getUint32(4) === 0x0d0a1a0a &&
        view.getUint32(8) === 13 && view.getUint32(12) === 0x49484452 &&
        fits(view.getUint32(16), view.getUint32(20));
    }
    if (view.getUint16(0) !== 0xffd8) return false;
    let i = 2;
    while (i + 4 <= bytes.byteLength && view.getUint8(i++) === 0xff) {
      while (i < bytes.byteLength && view.getUint8(i) === 0xff) i++;
      if (i + 3 > bytes.byteLength) return false;
      const marker = view.getUint8(i++);
      const length = view.getUint16(i);
      if (length < 2 || i + length > bytes.byteLength || marker === 0xda || marker === 0xd9) return false;
      if ([0xc0, 0xc1, 0xc2].includes(marker)) {
        return length >= 8 && fits(view.getUint16(i + 5), view.getUint16(i + 3));
      }
      i += length;
    }
    return false;
  }

  fileInput.addEventListener("change", async () => {
    const task = job;
    const file = fileInput.files[0];
    fileInput.value = "";
    if (!task || !file || fileInput.disabled || task.busy) return;
    task.busy = true;
    picker.hidden = fileInput.disabled = true;
    status.textContent = "正在本机识别文字…";
    task.timer = setTimeout(() => {
      if (job === task) clear("识别超时，请裁小图片后重试。");
    }, 30000);
    try {
      if (file.size > 6 * 1024 * 1024 || !validHeader(await file.arrayBuffer(), file.type)) throw Error();
      if (job !== task) return;
      const bitmap = await createImageBitmap(file);
      try {
        if (job !== task) return;
        if (!fits(bitmap.width, bitmap.height)) throw Error();
        const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
        const ctx = canvas.getContext("2d");
        ctx.fillStyle = "#fff";
        ctx.fillRect(0, 0, bitmap.width, bitmap.height);
        ctx.drawImage(bitmap, 0, 0);
        const image = await (await canvas.convertToBlob({type:"image/png"})).arrayBuffer();
        if (job === task) task.worker.postMessage({image}, [image]);
      } finally {
        bitmap.close();
      }
    } catch {
      if (job === task) clear("图片过大或无法读取，请裁剪后用 PNG 或 JPEG 重试。");
    }
  });

  panel.querySelector("[data-transfer]").addEventListener("click", () => {
    const selected = output.value.slice(output.selectionStart, output.selectionEnd);
    const text = (selected || output.value).trim();
    if (result.hidden || !text || text.length > source.maxLength) {
      status.textContent = "请保留一笔支出的原文，长度在 1 到 1200 字之间。";
      return;
    }
    if (source.value || source.disabled || source.readOnly) {
      status.textContent = "上方原文框已有内容或不可编辑，未覆盖。请先核对。";
      return;
    }
    source.value = text;
    source.dispatchEvent(new Event("input", {bubbles:true}));
    clear();
    panel.open = false;
    preview.open = true;
    source.focus();
  });
  stop.addEventListener("click", () => clear("已清除本栏内容。"));
  panel.addEventListener("toggle", () => { if (!panel.open) clear(); });
  for (const name of ["pagehide", "tradeloom:suspend"]) window.addEventListener(name, () => clear());
  panel.hidden = false;
})();
