import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(new URL("../../packages/tradeloom-shell/package.json", import.meta.url));
const { JSDOM } = require(process.env.TRADELOOM_DOM_MODULE || "jsdom");
const read = file => readFileSync(new URL("../" + file, import.meta.url), "utf8");
const section = read("templates/enterprise_portal/trade.html").match(/<details data-repeat-packing>[\s\S]*?<\/details>/)[0];

function form(t) {
  const packing = section.replace(/{%.*?%}/g, "").replace(/\{\{ p\.(\w+) \}\}/g, (_, name) => ({
    number: "A10", item: "R-8", paper: "纸管", printing: "&lt;样本&gt;", units: 12,
  })[name]);
  const dom = new JSDOM(packing + '<form id="step-form">' +
    ["item", "paper", "print_note", "per_box", "qty", "sample", "carton_code", "code"]
      .map(name => '<input name="' + name + '">').join("") + "</form>", {runScripts: "outside-only"});
  t.after(() => dom.window.close());
  dom.window.eval(read("static/enterprise_portal/repeat-packing.js"));
  const doc = dom.window.document;
  return {fields: doc.forms[0].elements, button: doc.querySelector("button"), doc};
}

test("reuse fills just the blank packaging fields and never submits", t => {
  const {fields, button, doc} = form(t);
  assert.equal(button.type, "button");
  fields.paper.value = "按新样";
  fields.qty.value = "48";
  fields.code.value = "0003";
  button.click();
  assert.deepEqual([...fields].map(f => f.value), ["R-8", "按新样", "<样本>", "12", "48", "", "", "0003"]);
  assert.match(doc.querySelector("[role=status]").textContent, /A10/);
  assert.equal(doc.querySelector("[data-preview]").children.length, 0);
  button.click();
  assert.match(doc.querySelector("[role=status]").textContent, /已保留/);
});

test("a different SKU leaves all fields untouched", t => {
  const {fields, button, doc} = form(t);
  fields.namedItem("item").value = "R-9";
  button.click();
  assert.match(doc.querySelector("[role=status]").textContent, /款号不同/);
  assert.ok([...fields].slice(1).every(f => !f.value));
});
