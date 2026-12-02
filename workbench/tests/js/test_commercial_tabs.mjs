import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'

const markup = JSON.parse(readFileSync(0,'utf8'))
const doc = new EventTarget()
class Element extends EventTarget {
  constructor(attributes) {
    super()
    this.attributes = attributes
    this.hidden = Object.hasOwn(attributes,'hidden')
    this.dataset = { pdTab:attributes['data-pd-tab'], pdView:attributes['data-pd-view'], api:attributes['data-api'] }
    this.classList = {toggle() {}}
  }
  setAttribute(key,value) { this.attributes[key] = value }
  append(...children) { this.children = [...(this.children || []),...children] }
  focus() { doc.activeElement = this }
}
const elements = markup.map(attrs => new Element(attrs))
const tabs = elements.filter(el => el.dataset.pdTab)
const panels = elements.filter(el => el.dataset.pdView)
doc.querySelectorAll = selector => selector === '[data-pd-tab]' ? tabs : panels
doc.createElement = () => new Element({})
doc.getElementById = id => elements.find(el => el.attributes.id === id)
doc.querySelector = selector => doc.getElementById(selector.slice(1))
const fetched = []
const globals = {document:doc,localStorage:new Map(),window:{location:{hash:''}}, history:{replaceState(){}},CustomEvent,
  fetch: async url => { fetched.push(url); return {ok:true,json:async () => ({advice:{headline:'Verified selection'}})} }}
globals.localStorage.getItem = globals.localStorage.get
globals.localStorage.setItem = globals.localStorage.set
for (const file of ['advice-panel','products-tabs']) {
  runInNewContext(readFileSync(new URL('../../static/workbench/' + file + '.js',import.meta.url),'utf8'),globals)
}
const selected = name => {
  assert.deepEqual(panels.filter(el => !el.hidden).map(el => el.dataset.pdView),[name])
  assert.deepEqual(tabs.filter(el => el.attributes['aria-selected'] === 'true' && el.tabIndex === 0).map(el => el.dataset.pdTab),[name])
}
selected('sku')
assert.equal(fetched.length,0)
tabs[1].dispatchEvent(new Event('click'))
selected('trade')
function key(tab,key) { tab.dispatchEvent(Object.assign(new Event('keydown',{cancelable:true}),{key})) }
key(tabs[1],'ArrowRight')
selected('advice')
assert.equal(doc.activeElement,tabs[2])
await new Promise(resolve => setImmediate(resolve))
assert.deepEqual(fetched,[doc.getElementById('advice-panel').dataset.api])
assert.equal(doc.getElementById('advice-headline').textContent,'Verified selection')
key(tabs[2],'Home')
selected('sku')
tabs[2].dispatchEvent(new Event('click'))
assert.equal(fetched.length,1)
