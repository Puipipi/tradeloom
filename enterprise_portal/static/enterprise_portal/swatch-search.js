// Compare private previews on this device. Never put the chosen file in a form or request.
(() => {
  "use strict";
  const section = document.getElementById("swatch-search");
  if (!section) return;
  const field = id => section.querySelector("#swatch-" + id);
  const sample = field("sample"), name = field("name"), run = field("run");
  const status = field("status"), hits = field("hits"), hint = field("hint");
  const code = field("code"), exact = field("exact"), matches = field("matches");
  const side = 48;
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = side;
  const ctx = canvas.getContext("2d", { willReadFrequently: true });

  // Coarse RGB histogram and local brightness changes. Weight the centre to
  // reduce the influence of peripheral white space in product photos.
  async function signature(blob) {
    const bitmap = await createImageBitmap(blob, { resizeWidth: side, resizeHeight: side });
    try {
      ctx.fillStyle = "white";
      ctx.fillRect(0, 0, side, side);
      ctx.drawImage(bitmap, 0, 0, side, side);
    } finally {
      bitmap.close();
    }
    const data = ctx.getImageData(0, 0, side, side).data;
    const preview = blob instanceof File ? canvas.toDataURL() : null;
    ctx.clearRect(0, 0, side, side);
    const colors = new Float32Array(512), edges = new Float32Array(8);
    const channels = new Float32Array(3 * 64);
    const light = new Float32Array(side * side);
    let weight = 0;
    for (let y = 0; y < side; y++) {
      for (let x = 0; x < side; x++) {
        const i = y * side + x;
        const r = data[i*4], g = data[i*4+1], b = data[i*4+2];
        const w = (x >= 10 && x < side-10 && y >= 10 && y < side-10) ? 3 : 1;
        colors[(r >> 5)*64 + (g >> 5)*8 + (b >> 5)] += w;
        channels[r >> 2] += w;
        channels[64 + (g >> 2)] += w;
        channels[128 + (b >> 2)] += w;
        weight += w;
        light[i] = (r*3 + g*6 + b) / 10;
        if (x && y) {
          const delta = Math.abs(light[i]-light[i-1]) + Math.abs(light[i]-light[i-side]);
          edges[Math.min(7, Math.floor(delta/16))]++;
        }
      }
    }
    // Cumulative channel distributions distinguish near and distant colours
    // even when neither shares an exact histogram bin with the sample.
    for (let i = 0; i < channels.length; i++) {
      if (i % 64) channels[i] += channels[i-1];
    }
    return { preview, channels: channels.map(n => n/weight), colors: colors.map(n => n/weight),
      edges: edges.map(n => n/((side-1)**2)) };
  }

  function similarity(a, b) {
    const overlap = (x, y) => x.reduce((sum, n, i) => sum + Math.min(n, y[i]), 0);
    const distance = a.channels.reduce((sum, n, i) => sum + Math.abs(n-b.channels[i]), 0) / (3 * 63);
    return 0.6 * (1-distance) + 0.25 * overlap(a.colors,b.colors) + 0.15 * overlap(a.edges,b.edges);
  }

  function showCells(cells, more) {
    if (!exact) return;
    matches.replaceChildren();
    exact.hidden = !cells.length;
    field("more").hidden = !more;
    for (const cell of cells) {
      const link = document.createElement("a");
      link.href = cell.url;
      link.textContent = cell.name + " · " + cell.title + " · " + cell.coordinate + " →";
      matches.append(link);
    }
  }

  function show(results) {
    hits.replaceChildren();
    hint.hidden = !results.length;
    for (const result of results) {
      const link = document.createElement("a"), image = document.createElement("img");
      link.href = result.url;
      image.src = "data:image/jpeg;base64," + result.jpeg;
      image.alt = "";
      const label = document.createElement("strong");
      label.textContent = result.name;
      const where = document.createElement("span");
      where.textContent = result.sheet + " · " + result.coordinate + " →";
      link.append(image, label, where);
      hits.append(link);
    }
  }

  let current;
  function reset() {
    current?.controller.abort();
    current = null;
    show([]);
    showCells([], false);
    field("preview").hidden = true;
    field("preview").removeAttribute("src");
    status.textContent = "";
    run.disabled = false;
    run.textContent = "查找相似图片";
  }
  sample.addEventListener("change", reset);
  name.addEventListener("input", reset);
  code?.addEventListener("input", reset);
  field("clear").addEventListener("click", () => {
    reset();
    name.value = sample.value = "";
    if (code) code.value = "";
  });
  run.addEventListener("click", async () => {
    if (run.disabled) return;
    const file = sample.files[0];
    if (!file || !["image/jpeg","image/png"].includes(file.type) || !file.size || file.size > 8*1024*1024) {
      status.textContent = "请选择一张 8 MB 以内的 JPG 或 PNG 照片。";
      return;
    }
    if (code?.value && !code.value.trim()) {
      status.textContent = "请填写完整款号，或清空款号后重试。";
      return;
    }
    if (!current?.cursor) reset();
    const state = current ||= { controller: new AbortController(), best: [], cursor: "", count: 0,
      code: code?.value || "", cells: [], more: false };
    run.disabled = true;
    status.textContent = "正在本机比对…";
    try {
      if (!state.target) {
        const signatureData = await signature(file);
        if (current !== state) return;
        state.target = signatureData;
        field("preview").src = signatureData.preview;
        field("preview").hidden = false;
      }
      for (let batch = 0; batch < 5; batch++) {
        if (current !== state) return;
        const body = new URLSearchParams({
          swatches: "1", book_name: name.value.trim(), cursor: state.cursor,
          csrfmiddlewaretoken: document.querySelector('[name="csrfmiddlewaretoken"]').value
        });
        if (state.code) body.set("swatch_code", state.code);
        const response = await fetch("?report=recall", {
          method: "POST", body, mode: "same-origin", redirect: "error", signal: state.controller.signal
        });
        if (!response.ok) throw new Error("unavailable");
        const page = await response.json();
        if (current !== state) return;
        state.omitted ||= page.unavailable;
        if (state.code && page.cells) {
          for (const cell of page.cells) {
            if (state.cells.length < 6) state.cells.push({ ...cell, name: page.name });
            else state.more = true;
          }
          state.more ||= page.more_cells;
        }
        for (const picture of page.pictures) {
          if (current !== state) return;
          const bytes = Uint8Array.from(atob(picture.jpeg), c => c.charCodeAt(0));
          const hist = await signature(new Blob([bytes], { type: "image/jpeg" }));
          const score = similarity(hist, state.target);
          state.best.push({ ...picture, score, name: page.name, sheet: page.sheet });
          state.count++;
        }
        if (current !== state) return;
        state.cursor = page.next;
        state.best.sort((a, b) => b.score - a.score);
        state.best.length = Math.min(state.best.length, 6);
        showCells(state.cells, state.more);
        show(state.best);
        const exactStatus = !state.code ? "" : state.cells.length
          ? "列出 " + state.cells.length + " 处款号匹配。" : "已检查的工作簿中暂无款号匹配。";
        status.textContent = exactStatus + "已比对 " + state.count + " 张" + (state.cursor ? "，还有其他资料。" : "。")
          + (state.omitted ? "部分图片或原件无法读取。" : "")
          + (!state.count && !state.cursor ? "当前范围内没有可比对的图片。" : "");
        if (!state.cursor) break;
      }
      run.textContent = state.cursor ? "继续比对下一批" : "重新查找";
    } catch {
      if (current !== state) return;
      const message = state.target ? "读取中断，请检查登录、权限或连接后重试。" : "无法读取照片，请换一张 JPG 或 PNG。";
      reset();
      status.textContent = message;
    } finally {
      if (current === state) run.disabled = false;
    }
  });
})();
