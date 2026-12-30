import test from "node:test";
import assert from "node:assert/strict";
import {createRequire} from "node:module";
import {readFileSync} from "node:fs";
import {runInContext} from "node:vm";

const {JSDOM} = createRequire(import.meta.url)(process.env.TRADELOOM_DOM_MODULE || "jsdom");
const read = path => readFileSync(new URL("../" + path, import.meta.url), "utf8");
const tick = () => new Promise(resolve => setImmediate(resolve));

function setup(t) {
  const dom = new JSDOM(read("templates/enterprise_portal/catalog_images.html").replace(/{%.*?%}/g, ""),
    {runScripts:"outside-only", url:"https://example.test/catalog/"});
  t.after(() => dom.window.close());
  const w = dom.window, get = id => w.document.getElementById(id);
  const form = get("photo-form"), folder = get("folder");
  assert.ok(folder.hasAttribute("webkitdirectory") && folder.multiple);
  Object.defineProperty(folder, "webkitdirectory", {value:true});
  Object.defineProperty(get("images"), "files", {writable:true, value:[]});
  w.DataTransfer = class {
    files = [];
    items = {add:file => this.files.push(file)};
  };
  const calls = [];
  w.fetch = async (url, {body}) => {
    calls.push(body);
    const rows = body.getAll("images").map(f => f.name.startsWith("bad") ? {error:"损坏"} :
      {output:f.name, src:"data:image/jpeg;base64,AA==", width:10, height:10});
    return {ok:true, json:async () => ({rows, ok:rows.every(r => !r.error)})};
  };
  runInContext(read("static/enterprise_portal/catalog-images.js"), dom.getInternalVMContext());
  function choose(paths) {
    folder.onclick = event => {
      event.preventDefault();
      const files = paths.map((path, i) => {
        const f = new w.File(["x".repeat(i+1)], path.split("/").pop());
        return Object.defineProperty(f, "webkitRelativePath", {value:path});
      });
      Object.defineProperty(folder, "files", {configurable:true, value:files});
      folder.dispatchEvent(new w.Event("change", {bubbles:true}));
    };
    form.querySelector('[data-select="folder"]').click();
  }
  return {get, form, choose, calls, w};
}

test("folder selection, mixed exclusions, explicit re-preview and ZIP submission preserve paired rows", async t => {
  const {get, form, choose, calls} = setup(t);
  assert.ok(get("enhance-batch").disabled);
  choose(["root/private-A/same.png","root/bad.tiff","root/notes.txt","root/private-B/same.png","root/bad.JPG"]);
  assert.match(get("notice").textContent, /已跳过 1.*notes.txt/);
  assert.equal(get("gallery").children.length, 4);
  Array.from(form.elements.caption).forEach((input, i) => input.value = "label-" + i);
  form.elements.format.value = "tiff";
  get("enhance-batch").click();
  assert.ok(get("enhance-batch").disabled);
  await tick();
  assert.equal(calls.length, 1);
  assert.deepEqual(["sharpness","brightness","color","format","action"].map(k=>calls[0].get(k)),
                   ["150","110","110","tiff","preview"]);
  assert.deepEqual(Array.from(calls[0].getAll("images"), f=>f.name), ["same.png","bad.tiff","same.png","bad.JPG"]);
  assert.ok(get("export").disabled);
  const skip = get("notice").lastElementChild;
  assert.match(skip.textContent,/移除未通过的 2 张/);
  skip.click();
  assert.ok(get("export").disabled);
  assert.equal(calls.length, 1);
  get("preview").click();
  await tick();
  assert.deepEqual(Array.from(calls[1].getAll("caption")), ["label-0","label-2"]);
  assert.deepEqual(Array.from(calls[1].getAll("images"), f=>f.size), [1,4]);
  assert.ok(!get("export").disabled);
  form.onsubmit({submitter:get("export"), preventDefault:()=>assert.fail()});
  assert.deepEqual(get("images").files.map(f=>[f.name,f.size]), [["same.png",1],["same.png",4]]);
  get("neutral").click();
  assert.ok(get("export").disabled);
  for (const key of ["sharpness","brightness","color"]) assert.equal(get(key).value, "100");
});

test("disconnected or stale exclusions cannot drop a replacement or a revised quote", async t => {
  const {get, form, choose, calls, w} = setup(t);
  choose(["batch/a.png","batch/bad.png","batch/c.tif"]);
  form.elements.book.value = "en";
  form.elements.book_currency.value = "USD";
  form.elements.book.dispatchEvent(new w.Event("input",{bubbles:true}));
  Array.from(form.elements.book_price).forEach((input, i) => input.value = String(i+1));
  get("preview").click();
  await tick();
  const skip = get("notice").lastElementChild;
  form.elements.book_price[0].value = "9";
  skip.click();
  assert.equal(get("gallery").children.length, 3);
  assert.match(get("notice").textContent,/报价已变更/);
  get("preview").click();
  await tick();
  get("notice").lastElementChild.click();
  get("preview").click();
  await tick();
  assert.deepEqual(Array.from(calls.at(-1).getAll("book_price")), ["9","3"]);
  get("clear").click();
  choose(["other/a.png","other/new.png"]);
  skip.click();
  assert.equal(get("gallery").children.length, 2);
});

test("no bulk removal for an entirely failed batch and no partial import above limit", async t => {
  const {get, choose} = setup(t);
  choose(["folder/bad.png"]);
  get("enhance-batch").click();
  await tick();
  assert.equal(get("notice").querySelectorAll("button").length, 1);
  assert.ok(get("export").disabled);
  choose(Array(24).fill("new/large.jpg"));
  assert.match(get("notice").textContent, /本次未添加/);
  assert.equal(get("gallery").children.length, 1);
});
