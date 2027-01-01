document.getElementById("customer-detail-page")?.addEventListener("submit", event => {
  const prompt = event.submitter?.dataset.confirm;
  if (prompt && !window.confirm(prompt)) event.preventDefault();
});

(() => {
  const form = document.querySelector("#customer-detail-page [data-followup-editor]");
  if (!form) return;
  const note = form.querySelector("[data-followup-unsaved]");
  const question = form.querySelector("[data-followup-question]");
  const cancel = form.querySelector("[data-followup-cancel]");
  const stay = form.querySelector("[data-followup-stay]");
  const discard = form.querySelector("[data-followup-discard]");
  const fields = form.querySelectorAll("textarea, select, input[type=date]");
  let departure;

  // A rejected POST already has unsaved values in the server-rendered defaults.
  const changed = field => {
    if (field.tagName !== "SELECT") return field.value !== field.defaultValue;
    const initial = Array.from(field.options).findIndex(option => option.defaultSelected);
    return field.selectedIndex !== Math.max(initial, 0);
  };
  const warn = event => {
    const allowed = departure && !departure.defaultPrevented;
    departure = null;
    if (allowed) return;
    event.preventDefault();
    event.returnValue = true;
  };
  const refresh = () => {
    departure = null;
    note.hidden = !form.hasAttribute("data-pending") && !Array.from(fields).some(changed);
    if (note.hidden) {
      question.hidden = true;
      window.removeEventListener("beforeunload", warn);
    } else {
      window.addEventListener("beforeunload", warn);
    }
  };
  const normalClick = event => !event.defaultPrevented && event.button === 0 &&
    !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey;
  cancel.addEventListener("click", event => {
    if (!normalClick(event) || note.hidden) return;
    event.preventDefault();
    question.hidden = false;
    stay.focus();
  });
  const keep = () => {
    question.hidden = true;
    cancel.focus();
  };
  stay.addEventListener("click", keep);
  question.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.isComposing || event.defaultPrevented) return;
    event.preventDefault();
    keep();
  });
  // Inspect the final event state on departure in case another listener vetoed it.
  discard.addEventListener("click", event => { if (normalClick(event)) departure = event; });
  form.addEventListener("submit", event => { departure = event; });
  form.addEventListener("input", refresh);
  form.addEventListener("change", refresh);
  window.addEventListener("pageshow", refresh);
  refresh();
})();
