import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import test from "node:test";

const script = readFileSync(new URL("../static/enterprise_portal/permission-filter.js", import.meta.url), "utf8");

function harness() {
  const rows = [
    { dataset: { searchText: "批次 已确认 CSV 导出" }, textContent: "批次 CSV", hidden: false },
    { dataset: { searchText: "客户名录 查看" }, textContent: "客户名录", hidden: false },
  ];
  const category = {
    hidden: false,
    querySelector: () => rows.find(row => !row.hidden) || null,
  };
  const input = { value: "", addEventListener(_event, handler) { this.onInput = handler; } };
  const count = { textContent: "" };
  const empty = { hidden: true };
  const matrix = {
    querySelector(selector) {
      return selector === "[data-permission-filter]" ? input
        : selector === "[data-permission-count]" ? count
          : selector === "[data-permission-empty]" ? empty : null;
    },
    querySelectorAll(selector) {
      return selector === "[data-permission-row]" ? rows
        : selector === "[data-permission-category]" ? [category] : [];
    },
  };
  runInNewContext(script, { document: { querySelectorAll: () => [matrix] } });
  return { rows, category, input, count, empty };
}

test("permission search filters the view and restores every row when cleared", () => {
  const { rows, category, input, count, empty } = harness();
  assert.equal(count.textContent, "2 项权限");
  assert.equal(rows.every(row => !row.hidden), true);

  input.value = "CSV";
  input.onInput();
  assert.deepEqual(rows.map(row => row.hidden), [false, true]);
  assert.equal(category.hidden, false);
  assert.equal(count.textContent, "显示 1 / 2 项权限");
  assert.equal(empty.hidden, true);
  assert.equal(rows.length, 2);

  input.value = "不存在的权限";
  input.onInput();
  assert.deepEqual(rows.map(row => row.hidden), [true, true]);
  assert.equal(category.hidden, true);
  assert.equal(empty.hidden, false);

  input.value = "";
  input.onInput();
  assert.deepEqual(rows.map(row => row.hidden), [false, false]);
  assert.equal(category.hidden, false);
  assert.equal(empty.hidden, true);
});
