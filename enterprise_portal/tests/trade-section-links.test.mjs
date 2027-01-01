import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'

const require = createRequire(new URL('../../packages/tradeloom-shell/package.json', import.meta.url))
const { JSDOM } = require(process.env.TRADELOOM_DOM_MODULE || 'jsdom')
const page = name => readFileSync(new URL('../templates/enterprise_portal/' + name + '.html', import.meta.url), 'utf8')
const source = new URL('../static/enterprise_portal/trade-section-links.js', import.meta.url)
const address = 'https://example.invalid/enterprise/trade/?order=3&tab=plan'

function fixture(t, template, links, body) {
  const { window: w } = new JSDOM('<main>' + links.map(id => '<a href="#' + id + '"><span>jump</span></a>').join('') +
    '<textarea></textarea>' + body + '</main>', {url: address, runScripts:'outside-only'})
  t.after(() => w.close())
  const doc = w.document
  const q = selector => doc.querySelector(selector)
  const scrolled = []
  w.HTMLElement.prototype.scrollIntoView = function () { scrolled.push(this.id) }
  if (page(template).includes('enterprise_portal/trade-section-links.js')) w.eval(readFileSync(source,'utf8'))
  const desktop = () => { doc.documentElement.dataset.tradeloomDesktop = '1' }
  q('textarea').value = 'draft'
  function click(key, opts = {}) {
    const link = q('a[href="#' + key + '"]') || q('#' + key)
    const e = new w.MouseEvent('click',{bubbles:true,cancelable:true,...opts})
    link.focus()
    // Observe interception before cancelling any remaining native navigation.
    let intercepted
    w.addEventListener('click', event => { intercepted = event.defaultPrevented; event.preventDefault() }, {once:true})
    ;(link.querySelector('span') || link).dispatchEvent(e)
    return intercepted
  }
  function jump(key, focus = key) {
    assert.ok(click(key), key)
    assert.equal(doc.activeElement.id, focus)
    assert.equal(scrolled.at(-1), key)
    assert.equal(w.location.href,address)
    assert.equal(q('textarea').value,'draft')
  }
  return {q, click, desktop, jump, scrolled, doc}
}

test('purchasing: repeated jumps between replies, comparison and quote keep the same document and draft', t => {
  const ids = ['supplier-reply','supplier-comparison','customer-quote']
  const {jump, desktop} = fixture(t, 'owner_supplier_sourcing', ids, ids.map(id => '<h3 tabindex="-1" id="' + id + '"></h3>').join(''))
  desktop()
  for (const id of [...ids, ids[0]]) jump(id)
})

test('orders: steps, next station, samples and receipt history focus the visible destination', t => {
  const ids = ['order-steps','operation-31','step-form','trial','order-entry-8']
  const {q, desktop, jump} = fixture(t, 'trade', ids,
    '<div id="order-steps" tabindex="-1"></div><table><tr id="operation-31" tabindex="-1"><td>A</td></tr></table>' +
    '<form id="step-form"></form><details id="trial"><summary id="trial-title">trial</summary></details>' +
    '<details id="order-entry-8"><summary id="entry-title">receipt</summary></details>')
  desktop()
  for (const id of ids.slice(0,3)) jump(id)
  jump('trial','trial-title')
  jump('order-entry-8','entry-title')
  assert.ok(q('#trial').open && q('#order-entry-8').open)
})

test('web, query changes, hidden and unrelated targets stay untouched', t => {
  const {q,desktop,click,scrolled} = fixture(t,'trade',['order-steps','step-form','trial','operation-3','funds'],
    '<div id="order-steps"></div><div hidden><form id="step-form"></form></div><details id="trial" inert></details>' +
    '<div id="funds"></div><a id="query" href="?order=4#order-steps">next</a>')
  assert.equal(click('order-steps'),false)
  desktop()
  for (const key of ['query','step-form','trial','operation-3','funds']) assert.equal(click(key),false)
  for (const opts of [{button:1},{ctrlKey:true},{metaKey:true},{shiftKey:true},{altKey:true}])
    assert.equal(click('order-steps',opts),false)
  q('a').target = '_blank'
  assert.equal(click('order-steps'),false)
  q('a').removeAttribute('target')
  q('a').addEventListener('click', e => e.preventDefault())
  assert.equal(click('order-steps'),true)
  assert.deepEqual(scrolled,[])
})
