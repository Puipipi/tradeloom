import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { runInContext } from "node:vm";

const require = createRequire(new URL("../../packages/tradeloom-shell/package.json", import.meta.url));
const { JSDOM } = require(process.env.TRADELOOM_DOM_MODULE || "jsdom");
const read = path => readFileSync(new URL("../" + path, import.meta.url), "utf8");
const recorded = { day: "2025-09-02", amount: "1377.000000", ref: "QA-01", category: "", container: "",
  lines: [["850", "拖车"], ["27", "过磅"], ["500", "报关"]] };
const receipt = "报关500 拖车850 过磅27 = RMB1377 (9月2日微信支付)";

function page(t, records = [recorded]) {
  const html = read("templates/enterprise_portal/expense_preview.html").replace(/{%.*?%}/g, "")
    .replaceAll("{{ order.currency }}", "CNY")
    .replace('{{ expense_ledger|json_script:"expense-ledger" }}',
      '<script type="application/json" id="expense-ledger">' + JSON.stringify(records) + '</script>');
  const dom = new JSDOM(html + `<form id="step-form"><input name="direction" value="实际支出">
    <input type="date" name="day" value="2025-09-02"><input name="amount" type="number">
    <input name="ref" value="QA-01"><textarea name="expense_lines" maxlength="1200"></textarea>
    <input name="expense_type"><input name="container_no"></form>`, {runScripts: "outside-only"});
  t.after(() => dom.window.close());
  const w = dom.window;
  const get = selector => w.document.querySelector(selector);
  const form = get("#step-form"), fields = form.elements, source = get("[data-expense-preview] textarea");
  const confirm = get("[data-review] input"), result = get("[data-expense-comparison]");
  let requests = 0;
  w.fetch = () => { requests++; throw Error("unexpected request"); };
  form.addEventListener("submit", e => { e.preventDefault(); requests++; });
  runInContext(read("static/enterprise_portal/expense-preview.js"), dom.getInternalVMContext());
  const values = () => Array.from(new w.FormData(form));
  const preview = (text = receipt, verify = true) => {
    source.value = text;
    const before = values();
    get("[data-preview]").click();
    if (verify && !get("[data-review]").hidden) confirm.click();
    assert.equal(requests, 0);
    assert.deepEqual(values(), before);
    return result.hidden ? "" : result.querySelector("p").textContent;
  };
  return { w, fields, confirm, result, preview, get };
}

test("read-only comparison requires confirmation, ignores line order and resets on edits", t => {
  const h = page(t);
  assert.match(h.preview(receipt, false), /含年份/);
  assert.match(h.preview(), /待核对候选.*QA-01.*2025-09-02.*CNY 1377.*分项一致/);
  h.fields.ref.dispatchEvent(new h.w.Event("input", {bubbles: true}));
  assert.ok(h.result.hidden);
  assert.equal(h.result.querySelector("p").textContent, "");
  h.preview(receipt, false);
  h.fields.container_no.value = "NEW";
  h.confirm.click();
  assert.ok(h.result.hidden);
  assert.ok(h.get("[data-fill]").disabled);
});

test("no source, ambiguous references, date, amount, currency or direction conflicts give no candidate", t => {
  const h = page(t, [recorded, {...recorded, ref: "QA-02"}]);
  h.fields.ref.value = "";
  assert.match(h.preview(), /同日同额有 2 笔.*凭证编号/);
  h.fields.ref.value = "QA-03";
  assert.match(h.preview(), /没有完全相同/);
  h.fields.ref.value = "QA-01";
  h.fields.day.value = "";
  assert.match(h.preview("报关 RMB1377"), /缺完整记账日/);
  h.fields.day.value = "2024-09-02";
  assert.match(h.preview(), /记账日或金额不同/);
  h.fields.day.value = recorded.day;
  assert.match(h.preview("报关 RMB1377.000001"), /记账日或金额不同/);
  assert.match(h.preview("报关 1377"), /没有标明币种/);
  for (const invalid of ["报关 USD1377", "报关 1377 = RMB1378", "报关 RMB1377 (9月1日)"])
    assert.equal(h.preview(invalid), "");
  for (const direction of ["客户到账", "客户退款"]) {
    h.fields.direction.value = direction;
    assert.equal(h.preview(), "");
  }
  assert.match(page(t, [recorded, {...recorded, ref: "qa-01"}]).preview(), /编号重复/);
});

test("supplier, withdrawn, unclassified and private descriptions cannot become expense candidates", t => {
  for (const [entry, message] of [
    [{ref: "QA-01", supplier: "linked"}, /已关联采购/],
    [{ref: "QA-01", supplier: "withdrawn"}, /已撤回/],
    [{...recorded, lines: null}, /缺少可核对/],
    [{...recorded, lines: []}, /自由文字/],
    [{...recorded, amount: null}, /缺少有效/],
    [{...recorded, container: "CN-1"}, /柜号/],
    [{...recorded, category: "工资"}, /费用类别/],
  ]) assert.match(page(t, [entry]).preview(), message);
  const h = page(t);
  assert.match(h.preview("报关499 拖车851 过磅27 = RMB1377"), /分项不同/);
});

test("single-category expenses and repeated labour lines keep exact amounts and multiplicity", t => {
  const row = {...recorded, amount: "400", category: "装柜劳务", lines: null};
  const p = page(t, [row]);
  assert.match(p.preview("装柜费 RMB400"), /费用类别一致，原流水未列分项/);
  p.fields.expense_type.value = "货代";
  assert.match(p.preview("装柜费 RMB400"), /费用类别不同/);
  const split = page(t, [{...row, lines: [["100.0","装柜费"],["100","装柜费"],["200","装柜费"]]}]);
  assert.match(split.preview("装柜费 RMB200+100+100"), /分项一致/);
  assert.match(split.preview("装柜费 RMB200+200"), /分项不同/);
});
