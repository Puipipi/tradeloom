const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(
  path.resolve(__dirname, "../../static/workbench/prospect-discovery.js"),
  "utf8",
);
const template = fs.readFileSync(
  path.resolve(__dirname, "../../templates/workbench/prospect_discovery.html"),
  "utf8",
);

assert.match(template, /<form method="post" data-prospect-search-form>/);
const statusMarkup = template.match(/<p class="intake-message" data-prospect-pending[^>]*><\/p>/)?.[0];
assert.ok(statusMarkup, "the search has a permanently rendered polite status region");
assert.match(statusMarkup, /role="status" aria-live="polite"/);
assert.doesNotMatch(statusMarkup, /\shidden(?:=|\s|>)/);

function target() {
  const listeners = new Map();
  return {
    listeners,
    addEventListener(name, callback) { listeners.set(name, callback); },
    fire(name, event = {}) { listeners.get(name)?.(event); },
  };
}

const statusAttributes = new Map();
const status = Object.assign(target(), {
  textContent: "",
  setAttribute(name, value) { statusAttributes.set(name, value); },
  removeAttribute(name) { statusAttributes.delete(name); },
});
const button = {
  disabled: false,
  textContent: "继续下一批",
  dataset: {
    continuationAvailable: "true",
    initialLabel: "查找公开网页",
    continuationLabel: "继续下一批",
  },
};
const fields = {
  mode: { value: "retailer" },
  product: { value: "ribbon gift box" },
  market: { value: "UK" },
  usage: { value: "" },
  url: { value: "" },
};
const form = Object.assign(target(), {
  elements: { namedItem(name) { return fields[name] || null; } },
  querySelector(selector) {
    if (selector === "[data-prospect-pending]") return status;
    if (selector === "[data-prospect-action]") return button;
    return null;
  },
});
const field = fields.product;
const window = target();
const document = { querySelector(selector) { return selector === "[data-prospect-search-form]" ? form : null; } };

vm.runInNewContext(source, { document, window, Array });
assert.equal(button.textContent, "继续下一批", "an available same-query continuation is labeled clearly");
field.value = "gift bows";
form.fire("input");
assert.equal(button.textContent, "查找公开网页", "edited search criteria switch back to the initial action");
field.value = "ribbon gift box";
form.fire("change");
assert.equal(button.textContent, "继续下一批", "restoring the criteria restores the continuation action");

let prevented = false;
form.fire("submit", { preventDefault() { prevented = true; } });
assert.equal(prevented, false, "the first submission keeps the browser's normal POST");
assert.equal(statusAttributes.has("hidden"), false, "the polite status region remains rendered");
assert.match(status.textContent, /正在查询公开网页/);
assert.equal(statusAttributes.has("aria-busy"), false, "busy is not set on the status ancestor");
assert.equal(statusAttributes.has("style"), false, "populated status uses the existing message spacing");
assert.equal(button.disabled, false, "the main submit control is not altered");
assert.equal(field.value, "ribbon gift box", "editable form controls remain unchanged");

prevented = false;
form.fire("submit", { preventDefault() { prevented = true; } });
assert.equal(prevented, true, "a second submission is stopped while the first is pending");

window.fire("pageshow");
assert.equal(statusAttributes.has("hidden"), false);
assert.equal(status.textContent, "");
assert.equal(statusAttributes.get("style"), "margin:0; min-height:0");
assert.equal(button.textContent, "继续下一批", "pageshow recomputes the action label after BFCache restore");
assert.equal(button.disabled, false);
assert.equal(field.value, "ribbon gift box");
