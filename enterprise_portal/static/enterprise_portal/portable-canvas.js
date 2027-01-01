(() => {
  // The editor also works without a drawing context. Recheck values on navigation:
  // accessibility tools and restored form state need not fire an input event.
  const form = document.getElementById("portable-editor");
  const refreshDraft = form && guardDraft(form);

  function guardDraft(editor) {
    const note = document.getElementById("portable-unsaved");
    const question = document.getElementById("portable-question");
    const stay = document.getElementById("portable-stay");
    const discard = document.getElementById("portable-discard");
    const fields = Array.from(editor.querySelectorAll('input:not([type="hidden"]), select'));
    let source, departure;
    const changed = field => {
      if (field.tagName !== "SELECT") return field.validity?.badInput || field.value !== field.defaultValue;
      const initial = Array.from(field.options).findIndex(option => option.defaultSelected);
      return field.selectedIndex !== Math.max(initial, 0);
    };
    // Rejected input may be in the defaults (400) or alongside the current version (409).
    const dirty = () => editor.hasAttribute("data-pending") || fields.some(changed);
    const refresh = () => {
      departure = null;
      question.hidden = true;
      discard.removeAttribute("href");
      note.hidden = !dirty();
    };
    const normalClick = event => !event.defaultPrevented && event.button === 0 &&
      !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey;
    for (const link of document.querySelectorAll("[data-portable-leave]")) {
      link.addEventListener("click", event => {
        // The desktop host may retarget the workbench link to a sibling panel.
        if (!normalClick(event) || (link.target && link.target !== "_self")) return;
        refresh();
        if (note.hidden) return;
        event.preventDefault();
        source = link;
        discard.href = link.href;
        question.hidden = false;
        stay.focus();
      });
    }
    const keep = () => {
      refresh();
      source.focus();
    };
    stay.addEventListener("click", keep);
    question.addEventListener("keydown", event => {
      if (event.key !== "Escape" || event.isComposing || event.defaultPrevented) return;
      event.preventDefault();
      keep();
    });
    discard.addEventListener("click", event => {
      if (normalClick(event) && !question.hidden) departure = event;
    });
    editor.addEventListener("submit", event => { departure = event; });
    editor.addEventListener("input", refresh);
    editor.addEventListener("change", refresh);
    window.addEventListener("pageshow", refresh);
    window.addEventListener("beforeunload", event => {
      // A later listener may veto submission. Never obstruct a policy-forced exit.
      const allowed = departure && !departure.defaultPrevented;
      departure = null;
      if (!editor.isConnected || allowed || !dirty()) return;
      event.preventDefault();
      event.returnValue = true;
    });
    refresh();
    return refresh;
  }

  const data = document.getElementById("portable-graph-data");
  if (!data) return;
  const {nodes, edges} = JSON.parse(data.textContent);
  const stage = document.querySelector(".portable-graph-stage");
  const canvas = stage.querySelector("canvas");
  const context = canvas.getContext("2d");
  if (!context) return;

  const translate = (axis, limit) => {
    const low = Math.min(...nodes.map(node => node[axis]));
    const high = Math.max(...nodes.map(node => node[axis]));
    const scale = high === low ? 1 : Math.min(1, limit / (high - low));
    return {scale, point: value => 16 + Math.round((value - low) * scale)};
  };
  const translateX = translate("x", 1620);
  const translateY = translate("y", 1380);
  const width = 142;
  const height = 46;
  const points = nodes.map(node => ({x: translateX.point(node.x), y: translateY.point(node.y)}));
  // Leave room to move the rightmost and bottommost nodes in the same view.
  const stageWidth = Math.max(...points.map(point => point.x)) + width + 96;
  const stageHeight = Math.max(...points.map(point => point.y)) + height + 96;
  canvas.style.width = stageWidth + "px";
  canvas.style.height = stageHeight + "px";
  canvas.hidden = false;
  document.getElementById("portable-graph-hint").hidden = false;

  // Use the saved topology only. Form inputs, including rejected values, stay in the editor.
  const strip = document.getElementById("portable-step");
  const kinds = { input: "输入", output: "输出", review: "人工确认", agent: "助手", external: "外部步骤" };
  const label = i => "节点 " + (i + 1) + " · " + kinds[nodes[i].kind];
  let selected = null;
  let suppressClick = null;
  function bindSummary(handle, i) {
    const status = strip.querySelector("span");
    const jump = strip.querySelector("a");
    const incoming = edges.filter(([, to]) => to === i).map(([from]) => from + 1);
    const outgoing = edges.filter(([from]) => from === i).map(([, to]) => to + 1);
    const summary = label(i) + "　上游 " + (incoming.join("、") || "无") + "　下游 " + (outgoing.join("、") || "无");
    const show = () => {
      if (selected || drag) return;
      status.textContent = summary;
      jump.hidden = true;
      strip.hidden = false;
    };
    const hide = () => { if (!selected) strip.hidden = true; };
    handle.type = "button";
    handle.dataset.kind = nodes[i].kind;
    handle.setAttribute("aria-label", summary);
    handle.setAttribute("aria-pressed", "false");
    handle.setAttribute("aria-controls", "portable-step");
    handle.addEventListener("pointerenter", event => { if (event.pointerType !== "touch") show(); });
    handle.addEventListener("pointerleave", hide);
    handle.addEventListener("focus", show);
    handle.addEventListener("blur", hide);
    handle.addEventListener("click", event => {
      if (event.detail && suppressClick === handle) return;
      const previous = selected;
      previous?.setAttribute("aria-pressed", "false");
      selected = null;
      if (previous === handle) return hide();
      show();
      selected = handle;
      handle.setAttribute("aria-pressed", "true");
      jump.href = "#node-" + (i + 1);
      jump.hidden = false;
    });
  }
  if (strip) {
    const clear = event => {
      if (event.key !== "Escape" || event.isComposing) return;
      const restore = selected && strip.contains(event.target);
      selected?.setAttribute("aria-pressed", "false");
      if (restore) selected.focus({preventScroll:true});
      selected = null;
      strip.hidden = true;
    };
    document.addEventListener("keydown", event => {
      if (stage.contains(event.target) || strip.contains(event.target) || !selected) clear(event);
    });
  }

  function draw() {
    const style = getComputedStyle(canvas);
    const theme = name => style.getPropertyValue(name).trim();
    if (strip) context.clearRect(0, 0, stageWidth, stageHeight);
    else {
      context.fillStyle = theme("--bg");
      context.fillRect(0, 0, stageWidth, stageHeight);
    }
    context.strokeStyle = theme("--dim");
    context.fillStyle = context.strokeStyle;
    for (const [start, end] of edges) {
      const source = points[start];
      const target = points[end];
      const forward = target.x >= source.x + width;
      const fromX = source.x + (forward ? width : width / 2);
      const fromY = source.y + (forward ? height / 2 : height);
      const toX = target.x + (forward ? 0 : width / 2);
      const toY = target.y + (forward ? height / 2 : 0);
      const angle = Math.atan2(toY - fromY, toX - fromX);
      context.beginPath();
      context.moveTo(fromX, fromY);
      context.lineTo(toX, toY);
      context.stroke();
      context.beginPath();
      context.moveTo(toX, toY);
      context.lineTo(toX - 9 * Math.cos(angle - 0.45), toY - 9 * Math.sin(angle - 0.45));
      context.lineTo(toX - 9 * Math.cos(angle + 0.45), toY - 9 * Math.sin(angle + 0.45));
      context.closePath();
      context.fill();
    }

    context.font = (theme("--wb-font-body") || "14px") + " " + (theme("--wb-font-family") || "sans-serif");
    context.textBaseline = "middle";
    points.forEach(({x, y}, index) => {
      context.fillStyle = theme("--panel");
      context.fillRect(x, y, width, height);
      context.strokeRect(x, y, width, height);
      context.fillStyle = theme("--text");
      const label = `${index + 1}. ${nodes[index].title}`;
      const visible = Array.from(label);
      while (context.measureText(visible.join("")).width > width - 24) visible.pop();
      context.fillText(visible.join("") + (visible.length < Array.from(label).length ? "…" : ""), x + 8, y + height / 2);
    });
  }
  const dragThreshold = 8;
  const coordinateLimit = 100000;
  const bound = (value, min, max) => Math.max(min, Math.min(max, value));
  let drag = null;

  function positionHandle(handle, point) {
    handle.style.left = `${point.x}px`;
    handle.style.top = `${point.y}px`;
  }

  function moveNode(event) {
    if (!drag || event.pointerId !== drag.pointerId) return;
    const dx = event.clientX - drag.clientX;
    const dy = event.clientY - drag.clientY;
    if (!drag.moved && Math.hypot(dx, dy) < dragThreshold) return;
    drag.moved = true;
    suppressClick = drag.handle;
    if (strip && !selected) strip.hidden = true;
    drag.handle.classList.add("is-dragging");
    const {index, originalPoint, originalNode} = drag;
    const pointX = bound(originalPoint.x + dx, 0, stageWidth - width);
    const pointY = bound(originalPoint.y + dy, 0, stageHeight - height);
    const x = bound(originalNode.x + Math.round((pointX - originalPoint.x) / translateX.scale), -coordinateLimit, coordinateLimit);
    const y = bound(originalNode.y + Math.round((pointY - originalPoint.y) / translateY.scale), -coordinateLimit, coordinateLimit);
    nodes[index] = {...nodes[index], x, y};
    points[index] = {x: translateX.point(x), y: translateY.point(y)};
    positionHandle(drag.handle, points[index]);
    draw();
  }

  function stopDrag(event, cancel = false) {
    if (!drag || event.pointerId !== drag.pointerId) return;
    const {index, originalPoint, originalNode, handle, moved} = drag;
    drag = null;
    handle.classList.remove("is-dragging");
    if (!moved) return;
    if (cancel) {
      nodes[index] = originalNode;
      points[index] = originalPoint;
      positionHandle(handle, originalPoint);
      draw();
      return;
    }
    for (const axis of ["x", "y"]) {
      document.querySelector(`input[name="${axis}_${index}"]`).value = nodes[index][axis];
    }
    refreshDraft?.();
  }

  points.forEach((point, index) => {
    const handle = document.createElement(strip ? "button" : "div");
    if (strip) bindSummary(handle, index);
    handle.className = "portable-graph-handle";
    handle.style.width = `${width}px`;
    handle.style.height = `${height}px`;
    positionHandle(handle, point);
    handle.addEventListener("pointerdown", event => {
      if (event.button !== 0 || !event.isPrimary || drag) return;
      suppressClick = null;
      handle.setPointerCapture(event.pointerId);
      drag = {
        handle, index, pointerId: event.pointerId, clientX: event.clientX, clientY: event.clientY,
        originalNode: nodes[index], originalPoint: points[index], moved: false,
      };
    });
    handle.addEventListener("pointermove", moveNode);
    handle.addEventListener("pointerup", event => stopDrag(event));
    handle.addEventListener("pointercancel", event => stopDrag(event, true));
    handle.addEventListener("lostpointercapture", event => stopDrag(event, true));
    stage.append(handle);
  });

  // Only the bitmap uses device pixels. Cap large graphs at 2x, and keep
  // pointer coordinates and the stored layout in CSS pixels on every screen.
  let resolution;
  function resizeBitmap() {
    const ratio = window.devicePixelRatio || 1;
    const scale = Math.min(2, Math.max(1, ratio));
    canvas.width = Math.round(stageWidth * scale);
    canvas.height = Math.round(stageHeight * scale);
    context.setTransform(canvas.width / stageWidth, 0, 0, canvas.height / stageHeight, 0, 0);
    draw();
    resolution?.removeEventListener("change", resizeBitmap);
    resolution = matchMedia("(resolution: " + ratio + "dppx)");
    resolution.addEventListener("change", resizeBitmap);
  }
  resizeBitmap();
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", draw);
  // Desktop themes also change independently of the OS. Observe only the
  // root so moving a node cannot trigger an extra drawing pass.
  new MutationObserver(draw).observe(document.documentElement, {
    attributes: true, attributeFilter: ["data-color-scheme", "style"],
  });
})();
