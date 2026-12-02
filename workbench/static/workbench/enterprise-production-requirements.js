"use strict";
(() => {
  const form = document.querySelector("[data-intake-enterprise-requirement-fields]");
  const confirm = document.querySelector("[data-confirm-requirement]");
  const hint = document.querySelector("[data-unsaved-requirement]");
  if (!form || !confirm || !hint) return;
  const blocked = confirm.disabled;
  const initial = Array.from(new FormData(form));
  function update() {
    const values = new FormData(form);
    const dirty = initial.some(([name, value]) => values.get(name) !== value);
    confirm.disabled = blocked || dirty;
    hint.hidden = !dirty;
  }
  form.addEventListener("input", update);
  form.addEventListener("change", update);
  window.addEventListener("pageshow", update);
})();
