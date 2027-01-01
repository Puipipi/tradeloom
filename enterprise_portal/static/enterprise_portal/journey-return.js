// Keep the return target in this history entry only. The destination stays unchanged.
(() => {
  document.addEventListener("click", event => {
    if (event.defaultPrevented || event.button || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    const link = event.target.closest("a.jr-subtotal, a.jr-metric[id], a[data-journey-item], a[data-journey-event]");
    if (!link) return;
    const url = new URL(location.href);
    if (link.classList.contains("jr-subtotal") || link.classList.contains("jr-metric")) {
      url.hash = link.id;
    } else {
      url.searchParams.set("focus", link.dataset.journeyItem || link.dataset.journeyEvent);
      url.hash = "jr-selected";
    }
    history.replaceState(history.state, "", url);
  });

  let restoreVersion = 0;
  const invalidateRestore = () => { restoreVersion++; };
  window.addEventListener("pagehide", invalidateRestore);
  window.addEventListener("tradeloom:suspend", invalidateRestore);
  window.addEventListener("pageshow", () => {
    const version = ++restoreVersion;
    const url = new URL(location.href);
    const list = document.querySelector("[data-journey-detail]");
    let target;
    if (list && url.hash === "#jr-selected") {
      const key = url.searchParams.get("focus");
      target = Array.from(list.querySelectorAll("a[data-journey-item]")).find(a => a.dataset.journeyItem === key);
      if (!target) return;
      const previous = list.querySelector("#jr-selected");
      if (previous && previous !== target) {
        previous.removeAttribute("aria-current");
        previous.removeAttribute("id");
      }
      target.id = "jr-selected";
      target.setAttribute("aria-current", "true");
      list.querySelector("[data-journey-cursor]")?.remove();
      const marker = document.createElement("mark");
      marker.dataset.journeyCursor = "";
      marker.textContent = "上次查看";
      target.before(marker, " ");
      // A reorder may have moved the selected ID to a different page.
      url.searchParams.set("page", list.dataset.journeyPage);
      history.replaceState(history.state, "", url);
    } else {
      target = document.getElementById(url.hash.slice(1));
      if (!target?.matches("a.jr-subtotal") && !target?.matches("a.jr-metric[id]")) return;
    }
    // A later navigation, keyboard choice or snapshot can supersede this return.
    const active = document.activeElement;
    const href = location.href;
    requestAnimationFrame(() => {
      if (version !== restoreVersion || location.href !== href || document.activeElement !== active ||
          document.getElementById(target.id) !== target) return;
      target.focus({preventScroll: true});
      target.scrollIntoView({block: "center"});
    });
  });
})();
