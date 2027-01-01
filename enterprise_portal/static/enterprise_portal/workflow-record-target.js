// Fragments never reach Django. Check only the records already rendered here.
(() => {
  const status = document.querySelector("[data-workflow-target]");
  if (!status) return;

  const step = status.dataset.workflowTarget === "step";
  const prefix = step ? "step-" : "run-";
  const missing = status.querySelector("[data-target-missing]");
  const filtered = status.querySelector("[data-target-filtered]");

  function refresh() {
    let id = location.hash.slice(1);
    try { id = decodeURIComponent(id); } catch { /* Keep the literal fragment. */ }
    const requested = id.startsWith(prefix);
    const target = requested && document.getElementById(id);
    const found = target && target.matches(step
      ? 'li[tabindex="-1"]'
      : 'li[tabindex="-1"], tr[data-run-status]');
    missing.toggleAttribute("hidden", !requested || !!found);
    if (filtered) filtered.toggleAttribute("hidden", !found || !target.hidden);
  }

  status.closest("[data-run-records]")?.querySelector("[data-run-filters]")?.addEventListener("click", refresh);
  window.addEventListener("hashchange", refresh);
  window.addEventListener("pageshow", refresh);
  window.addEventListener("popstate", refresh);
  window.navigation?.addEventListener("currententrychange", refresh);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refresh();
  });
  refresh();
})();
