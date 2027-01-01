const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

const source = fs.readFileSync(path.resolve(__dirname, "../../static/workbench/run-filters.js"), "utf8");
function records(...items) {
  const rows = items.map(([runStatus, runCheck]) => ({ dataset: { runStatus, runCheck }, hidden: false }));
  const controls = { hidden: true, buttons: {}, appendChild(button) {
    this.buttons[button.dataset.runFilter] = button;
  } };
  const summary = { hidden: true };
  const empty = { hidden: true };
  const panel = {
    querySelector: selector => ({ "[data-run-filters]": controls,
      "[data-run-filter-summary]": summary, "[data-run-filter-empty]": empty })[selector],
    querySelectorAll: selector => selector === "tbody [data-run-status]" ? rows : [],
  };
  const document = {
    querySelectorAll: selector => selector === "[data-run-records]" ? [panel] : [],
    createElement(tag) {
      assert.equal(tag, "button");
      return { dataset: {}, setAttribute(k, v) { this[k] = v; }, addEventListener(k, fn) { this[k] = fn; } };
    },
  };
  vm.runInNewContext(source, { document });
  function select(group) {
    const button = controls.buttons[group];
    assert.equal(button.type, "button");
    assert.equal(button["aria-controls"], "run-records-table");
    button.click();
    assert.equal(button["aria-pressed"], "true");
    assert.equal(Object.values(controls.buttons).filter(b => b["aria-pressed"] === "true").length, 1);
    return rows.flatMap((row, i) => row.hidden ? [] : [i]);
  }
  return { controls, summary, empty, rows, select };
}

test("only timed attempts with a consistent status use the ordinary filters", () => {
  const r = records(["completed"], ["completed", "incomplete"], ["failed"], ["unknown"],
    ["queued", "conflict"], ["running"], ["cancelled"], ["needs_review"]);
  assert.equal(r.controls.hidden, false);
  assert.equal(r.controls.buttons.attention.textContent, "需关注 · 4");
  assert.deepEqual(r.select("ended"), [0, 6]);
  assert.deepEqual(r.select("active"), [5]);
  assert.deepEqual(r.select("attention"), [1, 2, 4, 7]);
  assert.deepEqual(r.select("other"), [3]);
  assert.match(r.summary.textContent, /8 条，筛选后 1 条/);
  assert.deepEqual(r.select("all"), [0, 1, 2, 3, 4, 5, 6, 7]);
  assert.equal(r.empty.hidden, true);
});

test("empty, focused, and unrelated ordinary record lists stay independent", () => {
  assert.equal(records().controls.hidden, true);
  const ordinary = records(["queued"], ["succeeded"], ["unavailable"], ["future"]);
  const focused = records(["succeeded", "incomplete"]);
  assert.equal(focused.controls.buttons.ended, undefined);
  assert.deepEqual(focused.select("attention"), [0]);
  assert.deepEqual(ordinary.select("active"), [0]);
  assert.deepEqual(ordinary.select("ended"), [1]);
  assert.deepEqual(ordinary.select("other"), [3]);
  assert.equal(focused.rows[0].hidden, false);
});
