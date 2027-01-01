import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import {runInNewContext} from "node:vm";

const script = readFileSync(new URL("../static/enterprise_portal/portable-canvas.js", import.meta.url), "utf8");

function editor({pending = false, draw = false, list = false} = {}) {
  let active;
  function element(props = {}) {
    const handlers = {};
    return {
      hidden: true, isConnected: true, style: {}, ...props,
      focus() { active = this; },
      addEventListener(type, fn) { (handlers[type] ??= new Set()).add(fn); },
      removeEventListener(type, fn) { handlers[type]?.delete(fn); },
      emit(type, init = {}) {
        const event = {button: 0, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...init};
        for (const fn of handlers[type] ?? []) fn(event);
        return event;
      },
    };
  }
  const field = value => element({value, defaultValue: value, tagName: "INPUT"});
  const title = field("本周工作流"), node = field("输入"), x = field("0"), y = field("0");
  const kind = element({tagName: "SELECT", selectedIndex: 0, options: [{}, {}]});
  const edge = element({tagName: "SELECT", selectedIndex: 1, options: [{}, {defaultSelected: true}]});
  const fields = [title, node, x, y, kind, edge];
  const form = element({
    querySelectorAll: () => fields,
    hasAttribute: name => pending && name === "data-pending",
  });
  const back = element({href: "/enterprise/portable-canvas/"});
  const open = element({href: "/enterprise/workbench/panes/workflow-canvas/?canvas=fixture"});
  const reload = element({href: "/enterprise/portable-canvas/fixture/"});
  const note = element(), question = element(), stay = element(), discard = element({
    removeAttribute(name) { delete this[name]; },
  });
  const data = {textContent: JSON.stringify({nodes: [{title:"输入",x:0,y:0}],edges:[]})};
  const window = element();
  const canvas = element({getContext: () => draw ? {
    setTransform() {}, fillRect() {}, strokeRect() {}, fillText() {}, measureText() { return {width: 20}; },
  } : null});
  const stage = element({querySelector: () => canvas, append(handle) { this.handle = handle; }});
  const ids = {"portable-graph-data":list ? null : data, "portable-graph-hint":element(), "portable-editor":list ? null : form,
    "portable-unsaved":note, "portable-question":question, "portable-stay":stay, "portable-discard":discard};
  const document = {
    getElementById: id => ids[id],
    querySelectorAll: selector => selector === "[data-portable-leave]" ? [back, open, reload] : [],
    querySelector: name => ({".portable-graph-stage":stage, 'input[name="x_0"]':x, 'input[name="y_0"]':y})[name],
    createElement: () => element({classList:{add(){},remove(){}},setPointerCapture(){}}),
  };
  runInNewContext(script, {document, window, getComputedStyle: () => ({getPropertyValue: () => ""}),
    matchMedia: () => element(), MutationObserver: class { observe() {} }});
  return {form, title, node, x, y, kind, edge, back, open, reload, note, question, stay, discard, stage,
    active: () => active, unload: () => window.emit("beforeunload").defaultPrevented, restore: () => window.emit("pageshow")};
}

test("return checks both current title and node even without input/change events", () => {
  for (const key of ["title","node","both"]) {
    const e = editor();
    if (key !== "node") e.title.value = "修改过的工作流";
    if (key !== "title") e.node.value = "修改过的输入";
    assert.equal(e.back.emit("click").defaultPrevented, true);
    assert.equal(e.question.hidden, false);
    assert.equal(e.active(),e.stay);
    e.stay.emit("click");
    assert.equal(e.question.hidden,true);
    assert.equal(e.active(),e.back);
    assert.equal(e.unload(),true);
    if (key !== "node") assert.equal(e.title.value,"修改过的工作流");
    if (key !== "title") assert.equal(e.node.value,"修改过的输入");
  }
});

test("escape stays, deliberate discard follows the original destination only once", () => {
  const e = editor({pending:true});
  for (const link of [e.back,e.open,e.reload]) {
    assert.equal(link.emit("click").defaultPrevented,true);
    assert.equal(e.discard.href,link.href);
    assert.equal(e.question.emit("keydown",{key:"Escape",isComposing:true}).defaultPrevented,false);
    assert.equal(e.question.emit("keydown",{key:"Escape"}).defaultPrevented,true);
    assert.equal(e.active(),link);
    link.emit("click");
    assert.equal(e.discard.emit("click").defaultPrevented,false);
    assert.equal(e.unload(),false);
    e.restore();
    assert.equal(e.note.hidden,false);
    assert.equal(e.unload(),true);
  }
});

test("ordinary form submits are allowed but a later veto never grants departure", () => {
  const e = editor();
  e.title.value = "修订";
  e.form.emit("input");
  assert.equal(e.note.hidden,false);
  assert.equal(e.form.emit("submit").defaultPrevented,false);
  assert.equal(e.unload(),false);
  e.restore();
  assert.equal(e.unload(),true);
  e.form.emit("submit").preventDefault();
  assert.equal(e.unload(),true);
  e.back.emit("click");
  e.discard.emit("click").preventDefault();
  assert.equal(e.unload(),true);
  e.form.isConnected=false;
  assert.equal(e.unload(),false);
});

test("unchanged, reverted, modified clicks and host sibling remain native", () => {
  const e = editor();
  assert.equal(e.back.emit("click").defaultPrevented,false);
  assert.equal(e.unload(),false);
  for (const choice of [e.kind,e.edge]) {
    const original = choice.selectedIndex;
    choice.selectedIndex = 1 - original;
    e.form.emit("change");
    assert.equal(e.unload(),true);
    choice.selectedIndex = original;
    e.form.emit("change");
    assert.equal(e.note.hidden,true);
    assert.equal(e.unload(),false);
  }
  e.node.value = "本地";
  e.open.target="tradeloom-workflow-canvas";
  assert.equal(e.open.emit("click").defaultPrevented,false);
  for (const mod of [{ctrlKey:true},{shiftKey:true},{metaKey:true},{altKey:true},{button:1}]) {
    assert.equal(e.back.emit("click",mod).defaultPrevented,false);
  }
  assert.equal(e.question.hidden,true);
  assert.equal(e.unload(),true);
  assert.equal(editor({list:true}).unload(),false);
});

test("only a committed drag changes draft coordinates and dirty state", () => {
  const e = editor({draw:true});
  const move = type => {
    const ptr = {pointerId:7,isPrimary:true,clientX:20,clientY:35};
    e.stage.handle.emit("pointerdown",ptr);
    e.stage.handle.emit("pointermove",{...ptr,clientX:42,clientY:78});
    e.stage.handle.emit(type,ptr);
  };
  move("pointercancel");
  assert.equal(e.unload(),false);
  move("pointerup");
  assert.deepEqual([Number(e.x.value),Number(e.y.value)],[22,43]);
  assert.equal(e.note.hidden,false);
  assert.equal(e.back.emit("click").defaultPrevented,true);
  e.form.emit("input");
  assert.equal(e.question.hidden,true);
  assert.equal(e.unload(),true);
});
