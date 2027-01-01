(() => {
  "use strict";
  const el = id => document.getElementById("fabric-" + id);
  const canvas = el("canvas"), ctx = canvas.getContext("2d");
  const surface = window.tradeMaterialSurface;
  const protect = el("protect");
  const photos = { base: null, swatch: null };
  const reading = { base: 0, swatch: 0 };
  const points = [], corners = ["左上", "右上", "右下", "左下"];
  let serial = 0, version = 0, job = null, queued = null;
  let worker, fallback = false, result, comparing = false, cursor;
  let cachedBase, cachedSwatch, lastFrame;
  // Only decoded pixels, never the selection guides or an unfinished texture job.
  canvas.posterFrame = kind => {
    if (kind === "photo") return reading.base ? null : photos.base;
    return kind === "mockup" && !el("save").disabled ? result?.output : null;
  };

  function releaseWorker() {
    if (worker) worker.terminate();
    worker = job = null;
    cachedBase = cachedSwatch = lastFrame = null;
  }

  // Read encoded dimensions before asking the browser to allocate the bitmap.
  function dimensions(bytes) {
    const data = new DataView(bytes);
    if (data.byteLength >= 24 && data.getUint32(0) === 0x89504e47 &&
        data.getUint32(4) === 0x0d0a1a0a && data.getUint32(12) === 0x49484452) {
      return [data.getUint32(16), data.getUint32(20)];
    }
    if (data.getUint16(0) === 0xffd8) {
      let i = 2;
      while (i+8 < data.byteLength && data.getUint8(i) === 255) {
        while (data.getUint8(i) === 255) i++;
        const tag = data.getUint8(i++);
        if ([192,193,194].includes(tag)) return [data.getUint16(i+5), data.getUint16(i+3)];
        const size = data.getUint16(i);
        if (size < 2 || tag === 218 || tag === 217) break;
        i += size;
      }
    }
    throw new Error("invalid photo");
  }

  async function decode(file, edge) {
    if (!file.size || file.size > 8*1048576) throw new Error("size");
    const [w,h] = dimensions(await file.arrayBuffer());
    if (!w || !h || w*h > 16e6) throw new Error("pixels");
    const bitmap = await createImageBitmap(file);
    try {
      const work = document.createElement("canvas");
      const scale = Math.min(1, edge / Math.max(bitmap.width, bitmap.height));
      work.width = Math.max(1, Math.round(bitmap.width*scale));
      work.height = Math.max(1, Math.round(bitmap.height*scale));
      const context = work.getContext("2d");
      context.imageSmoothingQuality = "high";
      context.drawImage(bitmap, 0, 0, work.width, work.height);
      return context.getImageData(0, 0, work.width, work.height);
    } finally {
      bitmap.close();
    }
  }

  function paint() {
    canvas.hidden = !photos.base;
    el("empty").hidden = !!photos.base;
    if (!photos.base) return;
    ctx.putImageData(comparing || protect?.checked ? photos.base : lastFrame || photos.base, 0, 0);
    if (comparing) return;
    const scale = canvas.width / (canvas.getBoundingClientRect().width || canvas.width);
    const pending = points.slice(points.length - points.length%4);
    ctx.lineWidth = 2 * scale;
    ctx.strokeStyle = "#1e66ea";
    ctx.fillStyle = "#fff";
    ctx.beginPath();
    for (const p of pending) ctx.lineTo(p.x, p.y);
    ctx.stroke();
    for (const p of pending.concat(cursor ? [cursor] : [])) {
      ctx.beginPath();
      ctx.arc(p.x, p.y, (p === cursor ? 6 : 4)*scale, 0, 2*Math.PI);
      ctx.fill();
      ctx.stroke();
    }
  }

  function status(text = "", error = false) {
    const count = Math.floor(points.length / 4);
    const applied = [];
    for (let i=0; i<count; i++) if (!points[i*4].keep) applied.push(i+1);
    const kept = count - applied.length;
    const notReady = !photos.base || !photos.swatch || reading.base || reading.swatch;
    if (protect) {
      // Reserve at least one of the eight regions for the material itself.
      protect.disabled = !!notReady || comparing || !!(points.length%4) || count === 8 || kept === 7;
    }
    el("compare").disabled = !result || !!notReady || !!protect?.checked;
    el("compare").textContent = comparing ? "回到模拟图" : "看原图";
    el("compare").setAttribute("aria-pressed", String(comparing));
    el("reset").disabled = el("undo").disabled = !points.length;
    el("save").disabled = !!notReady || comparing || !!protect?.checked || !result || !!result.empty.length || points.length%4 !== 0;
    if (!text) {
      if (reading.base || reading.swatch) text = "正在本机读取图片…";
      else if (notReady) text = "请选择款式底图和花纹。";
      else if (comparing) text = "正在对比原图，点击「回到模拟图」继续。";
      else if (result?.empty.length && points.length%4 === 0) {
        text = "第 " + result.empty.map(i => applied[i-1]).join("、") + " 块没有可见图案，请检查透明区域、保留区或重新选点。";
        error = true;
      } else if (!result && count > kept) text = "正在贴合花纹…";
      else if (points.length%4 || count === kept || protect?.checked)
        text = "第 " + (count+1) + " 块" + (protect?.checked ? "保留原样" : "贴合花纹") + "，请点" + corners[points.length%4] + "角。";
      else text = "已贴合 " + (count-kept) + " 块。" + (count < 8 ? "可继续圈下一块，或保存模拟图。" : "已达到 8 块上限。");
    }
    el("status").classList.toggle("problem", error);
    el("status").textContent = (kept ? "已保留 " + kept + " 块原样。" : "") + text;
  }

  function finish(data) {
    // Only the outstanding selection can supply a frame, and only once.
    if (!job || (data?.id != null && data.id !== job.id)) return;
    const current = job.id === version;
    job = null;
    if (current) {
      const output = data?.output;
      if (data?.id !== version || !(output instanceof ImageData) || !Array.isArray(data.empty) ||
          output.width !== photos.base.width || output.height !== photos.base.height) {
        releaseWorker();
        status("贴图未完成，请重新选点。", true);
        return;
      }
      result = data;
      lastFrame = data.output;
      paint();
      status();
    }
    pump();
  }

  function pump() {
    if (job || !queued) return;
    job = queued;
    queued = null;
    if (!fallback) {
      try {
        if (!worker) {
          worker = new Worker(document.getElementById("surface-script").src);
          worker.onmessage = event => {
            if (event.currentTarget === worker) finish(event.data);
          };
          worker.onerror = event => {
            if (event.currentTarget !== worker) return;
            worker.terminate();
            worker = null;
            fallback = true;
            if (job?.id === version) queued = job;
            job = null;
            pump();
          };
        }
        const message = { ...job };
        if (job.base === cachedBase) delete message.base;
        if (job.swatch === cachedSwatch) delete message.swatch;
        worker.postMessage(message);
        cachedBase = job.base;
        cachedSwatch = job.swatch;
        return;
      } catch {
        fallback = true;
      }
    }
    // Clearing or replacing a swatch can retire this job before the frame runs.
    const scheduled = job;
    requestAnimationFrame(() => {
      if (job !== scheduled) return;
      if (job.id !== version) return finish({ id: job.id });
      try {
        finish({ id: job.id, ...surface.project(photos.base, photos.swatch, job.faces, job.options) });
      } catch {
        job = null;
        status("贴图未完成，请缩小底图或重新选点。", true);
      }
    });
  }

  function update() {
    version++;
    comparing = false;
    queued = result = lastFrame = null;
    const faces = [], protectedFaces = [];
    for (let i=0; i+3<points.length; i+=4) {
      (points[i].keep ? protectedFaces : faces).push(points.slice(i,i+4));
    }
    if (faces.length && photos.base && photos.swatch && !reading.base && !reading.swatch) {
      queued = { id:version, faces, ...photos, options: {
        protectedFaces, x:+el("x").value, y:+el("y").value, shading:+el("shade").value/100,
      }};
      pump();
    }
    paint();
    status();
  }

  for (const key of ["base","swatch"]) {
    el(key+"-pick").onclick = () => el(key).click();
    el(key).onchange = async event => {
      const file = event.target.files[0];
      if (!file) return;
      event.target.value = "";
      el(key+"-name").textContent = el(key+"-name").title = file.name;
      releaseWorker();
      const id = reading[key] = ++serial;
      photos[key] = null;
      if (key === "base") {
        points.length = 0;
        if (protect) protect.checked = false;
        cursor = null;
        canvas.width = canvas.height = 1;
      }
      update();
      try {
        const pixels = await decode(file, key === "base" ? 1600 : 1024);
        if (reading[key] !== id) return;
        photos[key] = pixels;
        if (key === "base") {
          canvas.width = pixels.width;
          canvas.height = pixels.height;
        }
        reading[key] = 0;
        update();
      } catch {
        if (reading[key] !== id) return;
        reading[key] = 0;
        el(key+"-name").textContent = el(key+"-name").title = "需要重选";
        status("无法读取" + (key === "base" ? "底图" : "花纹") + "，请使用 8 MB、1600 万像素以内的 JPG 或 PNG。", true);
      }
    };
  }
  function add(point) {
    if (!photos.base || !photos.swatch || comparing || points.length >= 32) return;
    if (points.length%4 === 3 && !surface.validFace(points.slice(-3).concat(point))) {
      status("四角不能交叉或重合，请撤销错点后，按左上、右上、右下、左下的顺序选择。", true);
      return;
    }
    point.keep = points.length%4 ? points.at(-1).keep : !!protect?.checked;
    points.push(point);
    if (protect && points.length%4 === 0) protect.checked = false;
    update();
  }
  canvas.onclick = event => {
    const r = canvas.getBoundingClientRect();
    cursor = null;
    add({ x:(event.clientX-r.left)*canvas.width/r.width, y:(event.clientY-r.top)*canvas.height/r.height });
  };
  canvas.onkeydown = event => {
    if (event.key === "Enter" && cursor) {
      event.preventDefault();
      add({ ...cursor });
      return;
    }
    const delta = { ArrowRight:[1,0], ArrowLeft:[-1,0], ArrowUp:[0,-1], ArrowDown:[0,1] }[event.key];
    if (!delta) return;
    event.preventDefault();
    cursor ||= { x:canvas.width/2, y:canvas.height/2 };
    const step = event.shiftKey ? 10 : 1;
    cursor.x = Math.max(0, Math.min(canvas.width, cursor.x+delta[0]*step));
    cursor.y = Math.max(0, Math.min(canvas.height, cursor.y+delta[1]*step));
    paint();
  };
  canvas.onblur = () => { cursor = null; paint(); };
  if (protect) protect.onchange = () => { paint(); status(); };
  el("undo").onclick = () => {
    points.pop();
    if (protect) protect.checked = !!(points.length%4 && points.at(-1).keep);
    update();
  };
  el("reset").onclick = () => {
    if (job) releaseWorker();
    points.length = 0;
    if (protect) protect.checked = false;
    update();
  };
  el("compare").onclick = () => { comparing = !comparing; paint(); status(); };
  for (const name of ["x","y","shade"]) {
    el(name).oninput = () => {
      el(name).previousElementSibling.value = el(name).value + (name === "shade" ? "%" : " 次");
      update();
    };
  }
  el("clear").onclick = () => {
    releaseWorker();
    for (const key of ["base","swatch"]) {
      el(key).value = "";
      el(key+"-name").textContent = key === "base" ? "未选择款式" : "未选择材质";
      el(key+"-name").title = "";
      photos[key] = null;
      reading[key] = 0;
    }
    points.length = 0;
    if (protect) protect.checked = false;
    for (const name of ["x","y","shade"]) {
      el(name).value = el(name).defaultValue;
      el(name).previousElementSibling.value = el(name).value + (name === "shade" ? "%" : " 次");
    }
    canvas.width = canvas.height = 1;
    cursor = null;
    update();
  };
  el("save").onclick = () => {
    if (el("save").disabled) return;
    const image = result.output;
    const copy = document.createElement("canvas");
    copy.width = image.width;
    const size = Math.min(24, Math.max(12, copy.width/55), copy.width/6, image.height/2);
    // A protected legend or border may extend to the bottom edge.
    copy.height = image.height + (points.some(p => p.keep) ? Math.ceil(size*1.8) : 0);
    const c = copy.getContext("2d");
    c.putImageData(image, 0, 0);
    c.font = "600 " + size + "px sans-serif";
    c.fillStyle = "rgba(10,20,39,.8)";
    c.fillRect(0, copy.height-size*1.8, size*5, size*1.8);
    c.fillStyle = "#fff";
    c.fillText("模拟效果", size*.5, copy.height-size*.55);
    copy.toBlob(blob => {
      if (result?.output !== image || el("save").disabled) return;
      if (!blob) return status("保存失败，请换小一些的底图重试。", true);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = "彩带换材质-模拟效果.png";
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    }, "image/png");
  };
})();
