(() => {
  const form = document.getElementById("step-form");
  const hint = document.getElementById("inspection-size");
  if (!form || !hint) return;
  const { lot_units: units, draw_pct: pct, movement } = form.elements;
  if (!units || !pct || !movement) return;
  function preview() {
    hint.textContent = "";
    if (movement.value !== "到货验收" || !units.value || !pct.value ||
        !units.validity.valid || !pct.validity.valid) return;
    const scale = 100000000n;
    const millionths = BigInt(Math.round(pct.valueAsNumber * 1000000));
    const needed = (BigInt(units.valueAsNumber) * millionths + scale - 1n) / scale;
    hint.textContent = "按约定比例，本批至少抽 " + needed + " 个。";
  }
  form.addEventListener("input", preview);
  preview();
})();
