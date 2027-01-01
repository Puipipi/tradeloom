"use strict";
(() => {
  const panel = document.querySelector("details.erp-selector");
  const queue = panel?.closest('section[aria-labelledby="erp-queue"]');
  if (!queue || !panel.hidden) return;

  const get = name => panel.querySelector("[data-" + name + "]");
  const orders = [...get("orders").querySelectorAll("button")];
  const ids = new Set(orders.map(order => order.dataset.id));
  function mismatch() {
    panel.hidden = true;
    queue.querySelector("[data-selector-warning]").hidden = false;
  }
  if (!orders.length || orders.length !== Number(panel.dataset.size) || ids.size !== orders.length) return mismatch();

  // Only locate original, uniquely identified controls. Never copy an action or derive an order URL.
  function originals() {
    const targets = new Map();
    for (const article of queue.querySelectorAll('article[aria-labelledby^="erp-"]')) {
      const heading = article.getAttribute("aria-labelledby");
      const id = heading.slice(4);
      const target = article.querySelector("details > summary");
      if (!id || !ids.has(id) || targets.has(id) || !target ||
          article.querySelector(".order strong")?.id !== heading) return null;
      targets.set(id, target);
    }
    return targets.size === orders.length ? targets : null;
  }

  if (!originals()) return mismatch();
  const phases = new Map();
  const marked = new Set();
  const mark = get("mark");
  const width = get("width");
  let active;
  orders.forEach((order, index) => {
    const {id, phase} = order.dataset;
    if (!phases.has(phase)) {
      const button = document.createElement("button");
      button.type = "button";
      const number = phases.size + 1;
      const label = phase || "进度待核对";
      const text = document.createElement("span");
      text.textContent = label;
      button.append(number + " ", text);
      button.title = number + " · " + label;
      button.setAttribute("aria-label", button.title);
      get("groups").append(button);
      phases.set(phase, {button, number, label, rows: [], selected: order});
    }
    const group = phases.get(phase);
    group.rows.push(order);
    order.title = (index + 1) + " · " + order.querySelector("span").textContent + " · " + id;
    order.setAttribute("aria-label", order.title);
    order.addEventListener("click", () => {
      group.selected = order;
      display(group);
    });
  });

  const groups = [...phases.values()];
  function select(button, current) {
    button.setAttribute("aria-pressed", String(current));
    button.tabIndex = current ? 0 : -1;
  }

  // After a column reflows, scroll its own list only. Keep focus and the surrounding page still.
  function revealSelection() {
    if (!panel.open) return;
    for (const button of [active.button, active.selected]) {
      const list = button.parentElement;
      const box = list.getBoundingClientRect();
      const row = button.getBoundingClientRect();
      if (row.top < box.top || row.height > box.height) list.scrollTop += row.top - box.top;
      else if (row.bottom > box.bottom) list.scrollTop += row.bottom - box.bottom;
    }
  }

  function display(group) {
    active = group;
    for (const item of groups) select(item.button, item === group);
    for (const order of orders) {
      order.hidden = !group.rows.includes(order);
      select(order, order === group.selected);
    }
    const {id, due, handoff} = group.selected.dataset;
    get("path").textContent = group.number + " · " + group.label + " › 本页第 " +
      (orders.indexOf(group.selected) + 1) + " 单";
    get("label").textContent = group.selected.querySelector("span").textContent;
    get("key").textContent = id;
    get("info").textContent = "交货 " + (due || "待核对") + " · " + (handoff || "协作进度待核对");
    mark.checked = marked.has(id);
    revealSelection();
  }

  function showMarks() {
    const numbers = [];
    orders.forEach((order, index) => {
      const checked = marked.has(order.dataset.id);
      order.classList.toggle("is-marked", checked);
      order.setAttribute("aria-label", order.title + (checked ? "，已标记" : ""));
      if (checked) numbers.push(index + 1);
    });
    get("marked").textContent = numbers.length ? "已标记本页单据 " + numbers.join("、") : "本页尚未标记";
  }

  for (const group of groups) group.button.addEventListener("click", () => display(group));
  mark.addEventListener("change", () => {
    const id = active.selected.dataset.id;
    if (mark.checked) marked.add(id);
    else marked.delete(id);
    showMarks();
  });
  width.addEventListener("click", () => {
    width.setAttribute("aria-pressed", String(panel.classList.toggle("is-compact")));
    revealSelection();
  });
  panel.addEventListener("toggle", revealSelection);
  get("locate").addEventListener("click", () => {
    const target = originals()?.get(active.selected.dataset.id);
    if (target) target.focus();
    else mismatch();
  });

  // One tab stop per column. Arrow keys never leave the selector or check a row.
  const buttons = groups.map(group => group.button);
  panel.addEventListener("keydown", event => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.isComposing) return;
    const {target, key} = event;
    const column = buttons.includes(target) ? buttons : active.rows.includes(target) ? active.rows : null;
    let next;
    if (!column) {
      if (key === "ArrowLeft" && (target === mark || target === get("locate"))) next = active.selected;
    } else if (key === "ArrowRight") next = column === buttons ? active.selected : mark;
    else if (key === "ArrowLeft" && column !== buttons) next = active.button;
    else {
      const index = column.indexOf(target);
      const positions = {ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: column.length - 1};
      next = column[positions[key]];
      if (next) next.click();
    }
    if (next) {
      event.preventDefault();
      next.focus();
    }
  });
  display(groups[0]);
  showMarks();
  panel.hidden = false;
})();
