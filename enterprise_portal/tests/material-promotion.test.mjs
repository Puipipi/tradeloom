import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";
import { runInContext } from "node:vm";

const require = createRequire(new URL("../../packages/tradeloom-shell/package.json", import.meta.url));
const { JSDOM } = require(process.env.TRADELOOM_DOM_MODULE || "jsdom");
const read = path => readFileSync(new URL("../" + path, import.meta.url), "utf8");
const tick = () => new Promise(resolve => setImmediate(resolve));

function page(t) {
  const template = read("templates/enterprise_portal/catalog_images.html");
  const dom = new JSDOM(template.replace(/{%.*?%}/g, ""), { runScripts: "outside-only" });
  const w = dom.window;
  t.after(() => w.close());
  const $ = id => w.document.getElementById(id);
  const edit = (node, value, event = "input") => {
    if (typeof node === "string") node = $(node);
    node.value = value;
    node.dispatchEvent(new w.Event(event, { bubbles: true }));
  };
  const pick = (id, file) => {
    Object.defineProperty($(id), "files", { configurable: true, value: [file] });
    $(id).dispatchEvent(new w.Event("change", { bubbles: true }));
  };
  const copied = [], requests = [];
  w.fetch = (...args) => { requests.push(args); throw new Error("unexpected network"); };
  Object.defineProperty(w.navigator, "clipboard", { value: { writeText: async text => copied.push(text) } });
  // Feed the existing projection code opaque synthetic pixels. No canvas capture or disk images.
  w.ImageData = class {
    constructor(data, width, height) { Object.assign(this, {data, width, height}); }
  };
  w.HTMLCanvasElement.prototype.getContext = () => ({
    drawImage() {}, putImageData() {}, beginPath() {}, lineTo() {}, stroke() {}, arc() {}, fill() {},
    getImageData(x, y, width, height) {
      return new w.ImageData(new Uint8ClampedArray(width * height * 4).fill(255), width, height);
    },
  });
  w.createImageBitmap = async () => ({ width: 16, height: 16, close() {} });
  w.requestAnimationFrame = callback => queueMicrotask(callback);
  $("fabric-canvas").getBoundingClientRect = () => ({left:0, top:0, width:16, height:16});
  const picture = name => ({name, size:24, arrayBuffer: async () => {
    const bytes = new ArrayBuffer(24), view = new DataView(bytes);
    for (const [at, value] of [[0,0x89504e47],[4,0x0d0a1a0a],[12,0x49484452],[16,16],[20,16]])
      view.setUint32(at, value);
    return bytes;
  }});
  const simulate = async () => {
    pick("fabric-base", picture("private-supplier.png"));
    pick("fabric-swatch", picture("internal-cost.png"));
    await tick();
    for (const [clientX, clientY] of [[1,1],[15,1],[15,15],[1,15]]) {
      $("fabric-canvas").dispatchEvent(new w.MouseEvent("click", {clientX, clientY}));
    }
    await tick();
    assert.equal($("fabric-save").disabled, false);
  };
  assert.ok($("fabric").contains($("promo-preview")), "material preview needs local promotion text");
  assert.ok(template.includes("material-promotion.js"));
  for (const script of ["catalog-images", "material-surface", "material-preview", "material-promotion"]) {
    runInContext(read("static/enterprise_portal/" + script + ".js"), dom.getInternalVMContext());
  }
  const accept = () => { $("promo-confirm").click(); $("promo-copy").click(); };
  return { $, w, edit, pick, picture, simulate, accept, copied, requests };
}

test("editable copy uses only confirmed public facts and always labels the simulation", async t => {
  const { $, w, edit, simulate, accept, copied, requests } = page(t);
  assert.equal($("promo-copy").disabled, true);
  await simulate();
  const before = Array.from(new w.FormData($("photo-form")));
  edit("promo-product", "星光丝带");
  edit("promo-code", "R-21");
  assert.equal($("promo-confirm").disabled, true);
  edit("promo-material", "蓝色缎面");
  edit("promo-spec", "宽 25 mm");
  edit("promo-body", "欢迎咨询。\n<em>示例</em>");
  const preview = $("promo-preview").value;
  for (const part of ["星光丝带", "R-21", "蓝色缎面", "宽 25 mm", "<em>示例</em>", "模拟效果", "打样"])
    assert.ok(preview.includes(part), part);
  assert.doesNotMatch(preview, /private-supplier|internal-cost|现货|认证|实拍|AI/);
  assert.equal($("fabric").querySelector("em"), null);
  assert.equal($("promo-copy").disabled, true);
  accept();
  await tick();
  assert.deepEqual(copied, [preview]);
  assert.deepEqual(requests, []);
  assert.deepEqual(Array.from(new w.FormData($("photo-form"))), before);
  for (const control of $("promotion").querySelectorAll("input,textarea,select,button"))
    assert.equal(control.form, null);
  assert.equal($("fabric-save").disabled, false);
});

test("changes, comparison, replacement and clearing cannot copy stale product details", async t => {
  const { $, edit, pick, picture, simulate, accept, copied } = page(t);
  await simulate();
  edit("promo-product", "织带");
  edit("promo-material", "红色格纹");
  edit("promo-spec", "10 米每卷");
  edit("promo-body", "仅适用于这一款");
  $("promo-confirm").click();
  $("promo-material").value = "悄悄改变";
  $("promo-copy").click();
  assert.deepEqual(copied, []);
  assert.equal($("promo-confirm").checked, false);
  edit("promo-material", "红色格纹");
  $("promo-confirm").click();
  $("fabric-compare").click();
  await tick();
  assert.equal($("promo-copy").disabled, true);
  $("fabric-compare").click();
  await tick();
  assert.equal($("promo-confirm").checked, false);
  pick("fabric-swatch", picture("internal-cost.png"));
  await tick();
  assert.equal($("promo-material").value, "");
  assert.equal($("promo-product").value, "织带");
  assert.equal($("promo-spec").value, "");
  assert.doesNotMatch($("promo-body").value, /仅适用/);
  edit("promo-material", "新花纹");
  accept();
  await tick();
  assert.equal(copied.length, 1);
  assert.doesNotMatch(copied[0], /红色格纹|仅适用|10 米每卷/);
  pick("fabric-base", picture("private-supplier.png"));
  await tick();
  assert.equal($("promo-product").value, "");
  assert.equal($("promo-copy").disabled, true);
  $("fabric-clear").click();
  assert.equal($("promo-material").value, "");
  assert.equal($("promo-preview").value, "");
});

test("selecting a batch product omits private fields and detects later edits and removal", async t => {
  const { $, w, edit, pick, simulate, copied, requests } = page(t);
  await simulate();
  edit($("photo-form").elements.book, "zh");
  pick("photos", new w.File(["mock"], "private-file.png"));
  const field = key => $("gallery").querySelector('[name="book_' + key + '"]');
  edit(field("product"), "样品丝带");
  edit(field("code"), "SKU-7");
  edit(field("spec"), "原布料");
  edit(field("price"), "999.99");
  await tick();
  const source = $("promo-source");
  const select = () => edit(source, source.options[1].value, "change");
  select();
  edit("promo-material", "目标花纹");
  assert.match($("promo-preview").value, /样品丝带/);
  assert.match($("promo-preview").value, /SKU-7/);
  assert.doesNotMatch($("promo-preview").value, /原布料|999\.99|private-file/);
  $("promo-confirm").click();
  field("code").value = "DIFFERENT";
  $("promo-copy").click();
  assert.deepEqual(copied, []);
  assert.equal($("promo-copy").disabled, true);
  select();
  assert.match($("promo-preview").value, /DIFFERENT/);
  $("clear").click();
  await tick();
  assert.equal($("promo-preview").value, "");
  assert.deepEqual(requests, []);
});

test("silent loss of confirmation cannot be restored by the copy action", async t => {
  const { $, edit, simulate, copied } = page(t);
  await simulate();
  edit("promo-product", "丝带");
  edit("promo-material", "红色印花");
  $("promo-confirm").click();
  $("promo-confirm").checked = false;
  $("promo-copy").click();
  assert.deepEqual(copied, []);
  assert.equal($("promo-copy").disabled, true);
  assert.equal($("promo-confirm").checked, false);
});

test("denied clipboard selects the complete text and retains the manual draft", async t => {
  const { $, w, edit, simulate, accept } = page(t);
  await simulate();
  edit("promo-product", "丝带");
  edit("promo-material", "金色条纹");
  w.navigator.clipboard.writeText = async () => { throw new Error("denied"); };
  accept();
  await tick();
  const output = $("promo-preview");
  assert.equal(w.document.activeElement, output);
  assert.equal(output.selectionEnd - output.selectionStart, output.value.length);
  assert.match($("promo-status").textContent, /手动复制|Ctrl/);
  assert.equal($("promo-product").value, "丝带");
});

test("bilingual mockup copy uses the exact public fields, editable introductions and two disclosures", async t => {
  const { $, w, edit, simulate, accept, copied, requests } = page(t);
  await simulate();
  const before = Array.from(new w.FormData($("photo-form")));
  edit("promo-product", "丝带");
  edit("promo-code", "R-21");
  edit("promo-material", "白色雪纱");
  edit("promo-spec", "宽 25 mm");
  const chinese = $("promo-preview").value;
  assert.ok(chinese.includes("模拟效果"));
  assert.ok($("promo-bilingual"), "missing local bilingual draft option");
  $("promo-bilingual").click();
  assert.equal($("promo-english").hidden, false);
  assert.equal($("promo-en-product").value, "Ribbon");
  assert.equal($("promo-en-material").value, "white organza");
  assert.equal($("promo-en-spec").value, "Width 25 mm");
  assert.match($("promo-preview").value, /physical sample/);
  $("promo-confirm").click();
  edit("promo-en-body", "Which colour would you prefer? <em>Demo</em>");
  assert.equal($("promo-copy").disabled, true);
  assert.equal($("promotion").querySelector("em"), null);
  const draft = $("promo-preview").value;
  assert.ok(draft.startsWith(chinese));
  for (const fact of ["Ribbon", "R-21", "white organza", "Width 25 mm", "Which colour", "digital mockup"])
    assert.ok(draft.includes(fact), fact);
  accept();
  await tick();
  assert.deepEqual(copied, [draft]);
  $("promo-bilingual").click();
  assert.equal($("promo-copy").disabled, true);
  assert.equal($("promo-preview").value, chinese);
  assert.deepEqual(Array.from(new w.FormData($("photo-form"))), before);
  assert.deepEqual(requests, []);
});

test("unrecognised details and a custom invitation need review without invented English facts", async t => {
  const { $, edit, simulate, copied } = page(t);
  await simulate();
  edit("promo-product", "新款系列");
  edit("promo-material", "非色丁，花纹待定");
  edit("promo-spec", "宽约 25 mm 或 30 mm");
  edit("promo-body", "请确认花样。");
  assert.ok($("promo-bilingual"), "missing editable English fields");
  $("promo-bilingual").click();
  for (const id of ["product", "material", "spec", "body"]) assert.equal($("promo-en-" + id).value, "");
  assert.equal($("promo-confirm").disabled, true);
  assert.doesNotMatch($("promo-preview").value, /satin|stock|certified|Width/i);
  edit("promo-en-product", "New collection");
  edit("promo-en-material", "Pattern to confirm");
  edit("promo-en-spec", "Width to confirm");
  assert.equal($("promo-confirm").disabled, true);
  edit("promo-en-body", "Please confirm the pattern.");
  $("promo-confirm").click();
  assert.equal($("promo-copy").disabled, false);
  $("promo-en-body").value = "Changed silently";
  $("promo-copy").click();
  assert.deepEqual(copied, []);
  assert.equal($("promo-confirm").checked, false);
  edit("promo-material", "色丁");
  assert.equal($("promo-en-material").value, "satin");
  assert.doesNotMatch($("promo-preview").value, /Pattern to confirm|Changed silently/);
  for (const ambiguous of ["宽 0 mm", "宽 ２５ mm", "25 mm × 3 码", "每卷 5 码，待定"]) {
    edit("promo-spec", ambiguous);
    assert.equal($("promo-en-spec").value, "");
    assert.equal($("promo-confirm").disabled, true);
  }
});

test("bilingual catalog preview excludes restricted rows, recipient, pricing and filenames", async t => {
  const { $, w, edit, pick, simulate, copied, requests } = page(t);
  await simulate();
  const form = $("photo-form");
  edit(form.elements.book, "zh");
  edit(form.elements.book_currency, "USD");
  pick("photos", new w.File(["mock"], "private-file.png"));
  const field = key => $("gallery").querySelector('[name="book_' + key + '"]');
  edit(field("product"), "彩带");
  edit(field("code"), "SKU-8");
  edit(field("spec"), "PRIVATE-MATERIAL");
  edit(field("price"), "999.99");
  edit(field("minimum"), "456789");
  edit(form.elements.recipient, "PRIVATE-RECIPIENT");
  await tick();
  assert.ok($("promo-bilingual"), "missing bilingual option");
  $("promo-bilingual").click();
  edit("promo-source", "1", "change");
  edit("promo-material", "红色色丁");
  edit("promo-spec", "每卷 3.50 码");
  const text = $("promo-preview").value;
  assert.match(text, /3\.50 yd per roll/);
  assert.match(text, /red satin/);
  assert.match(text, /SKU-8/);
  assert.doesNotMatch(text, /private|internal-cost|999\.99|456789|USD|[£$]|in stock/i);
  $("promo-confirm").click();
  assert.equal($("promo-copy").disabled, false);
  form.elements.purpose.value = "exclusive";
  $("promo-copy").click();
  assert.deepEqual(copied, []);
  assert.equal($("promo-preview").value, "");
  assert.equal($("promo-en-product").value, "");
  assert.deepEqual(requests, []);
});

test("comparison and replacing a swatch invalidate the reviewed English pairing", async t => {
  const { $, edit, simulate, pick, picture } = page(t);
  await simulate();
  edit("promo-product", "蝴蝶结");
  edit("promo-material", "雪纱");
  edit("promo-spec", "10 米每卷");
  assert.ok($("promo-bilingual"), "missing bilingual option");
  $("promo-bilingual").click();
  assert.equal($("promo-en-spec").value, "10 m per roll");
  edit("promo-en-body", "Review this pairing.");
  $("promo-confirm").click();
  $("fabric-compare").click();
  await tick();
  assert.equal($("promo-copy").disabled, true);
  $("fabric-compare").click();
  await tick();
  assert.equal($("promo-confirm").checked, false);
  pick("fabric-swatch", picture("replacement.png"));
  await tick();
  assert.equal($("promo-en-material").value, "");
  assert.equal($("promo-en-spec").value, "");
  assert.doesNotMatch($("promo-en-body").value, /Review this pairing/);
  assert.equal($("promo-copy").disabled, true);
});

test("the page's pattern and width examples produce a bilingual mockup without guessed technical detail", async t => {
  const { $, edit, simulate, accept, copied } = page(t);
  await simulate();
  edit("promo-product", "蝴蝶结");
  edit("promo-material", "蓝底白圆点");
  edit("promo-spec", "宽 25 mm");
  $("promo-bilingual").click();
  accept();
  await tick();
  assert.equal(copied.length, 1);
  assert.match(copied[0], /蝴蝶结.*蓝底白圆点/);
  assert.match(copied[0], /Bow.*white polka dots on blue/);
  assert.match(copied[0], /Width 25 mm/);
  assert.doesNotMatch(copied[0], /wire|satin|organza|delivery|money|certified|price|quantity/i);
  edit("promo-material", "蓝底白圆点或星形");
  assert.equal($("promo-en-material").value, "");
  assert.equal($("promo-copy").disabled, true);
});
