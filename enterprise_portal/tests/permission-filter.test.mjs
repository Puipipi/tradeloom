import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import test from "node:test";

const script = readFileSync(new URL("../static/enterprise_portal/permission-filter.js", import.meta.url), "utf8");

function makeMatrix(rows) {
  const categoryIds = [...new Set(rows.map(row => row.dataset.categoryId))];
  const categories = categoryIds.map(categoryId => ({
    dataset: { categoryId },
    hidden: false,
    querySelector: () => rows.find(row => row.dataset.categoryId === categoryId && !row.hidden) || null,
  }));
  const buttons = ["", ...categoryIds].map(categoryId => ({
    dataset: { categoryId },
    pressed: "false",
    addEventListener(_event, handler) { this.onClick = handler; },
    setAttribute(name, value) { if (name === "aria-pressed") this.pressed = value; },
  }));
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
        : selector === "[data-permission-category]" ? categories
          : selector === "[data-permission-category-button]" ? buttons : [];
    },
  };
  return { matrix, rows, categories, buttons, input, count, empty };
}

function harness(rowSets = [[
  { dataset: { categoryId: "A", searchText: "批次 已确认 CSV 导出" }, textContent: "批次 CSV", hidden: false },
  { dataset: { categoryId: "A", searchText: "批次 编辑" }, textContent: "批次 编辑", hidden: false },
  { dataset: { categoryId: "B", searchText: "客户名录 查看" }, textContent: "客户名录", hidden: false },
]]) {
  const views = rowSets.map(rows => makeMatrix(rows));
  runInNewContext(script, { document: { querySelectorAll: () => views.map(view => view.matrix) } });
  return views;
}

test("permission search filters the view and restores every row when cleared", () => {
  const [{ rows, categories, input, count, empty }] = harness();
  const [categoryA, categoryB] = categories;
  assert.equal(count.textContent, "3 项权限");
  assert.equal(rows.every(row => !row.hidden), true);

  input.value = "CSV";
  input.onInput();
  assert.deepEqual(rows.map(row => row.hidden), [false, true, true]);
  assert.equal(categoryA.hidden, false);
  assert.equal(categoryB.hidden, true);
  assert.equal(count.textContent, "显示 1 / 3 项权限");
  assert.equal(empty.hidden, true);
  assert.equal(rows.length, 3);

  input.value = "不存在的权限";
  input.onInput();
  assert.deepEqual(rows.map(row => row.hidden), [true, true, true]);
  assert.equal(categoryA.hidden, true);
  assert.equal(categoryB.hidden, true);
  assert.equal(empty.hidden, false);

  input.value = "";
  input.onInput();
  assert.deepEqual(rows.map(row => row.hidden), [false, false, false]);
  assert.equal(categoryA.hidden, false);
  assert.equal(categoryB.hidden, false);
  assert.equal(empty.hidden, true);
});

test("category selection composes with search and All clears only the category", () => {
  const [{ rows, categories, buttons, input, count, empty }] = harness();
  const [all, categoryA, categoryB] = buttons;

  categoryA.onClick();
  assert.deepEqual(rows.map(row => row.hidden), [false, false, true]);
  assert.equal(categories[0].hidden, false);
  assert.equal(categories[1].hidden, true);
  assert.equal(count.textContent, "2 项权限");
  assert.deepEqual(buttons.map(button => button.pressed), ["false", "true", "false"]);

  input.value = "CSV";
  input.onInput();
  assert.deepEqual(rows.map(row => row.hidden), [false, true, true]);
  assert.equal(count.textContent, "显示 1 / 2 项权限");
  assert.equal(empty.hidden, true);

  input.value = "";
  input.onInput();
  assert.deepEqual(rows.map(row => row.hidden), [false, false, true]);

  categoryB.onClick();
  input.value = "CSV";
  input.onInput();
  assert.deepEqual(rows.map(row => row.hidden), [true, true, true]);
  assert.equal(empty.hidden, false);
  all.onClick();
  assert.deepEqual(rows.map(row => row.hidden), [false, true, true]);
  assert.equal(buttons[0].pressed, "true");
  assert.equal(buttons[2].pressed, "false");
});

test("effective and group matrices keep category selection independent", () => {
  const [effective, group] = harness([
    [
      { dataset: { categoryId: "E1", searchText: "有效权限一" }, textContent: "有效权限一", hidden: false },
      { dataset: { categoryId: "E2", searchText: "有效权限二" }, textContent: "有效权限二", hidden: false },
    ],
    [
      { dataset: { categoryId: "G1", searchText: "组权限一" }, textContent: "组权限一", hidden: false },
      { dataset: { categoryId: "G2", searchText: "组权限二" }, textContent: "组权限二", hidden: false },
    ],
  ]);
  effective.buttons[1].onClick();
  assert.deepEqual(effective.rows.map(row => row.hidden), [false, true]);
  assert.deepEqual(group.rows.map(row => row.hidden), [false, false]);
  assert.equal(effective.count.textContent, "1 项权限");
  assert.equal(group.count.textContent, "2 项权限");
});
