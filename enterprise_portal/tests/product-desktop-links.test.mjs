import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'

const require = createRequire(new URL('../../packages/tradeloom-shell/package.json', import.meta.url))
const { JSDOM } = require(process.env.TRADELOOM_DOM_MODULE || 'jsdom')
const read = file => readFileSync(new URL('../../' + file, import.meta.url), 'utf8')
const base = 'http://127.0.0.1/enterprise/workbench/panes/products/'
const sku = `
  <button data-pd-tab="sku">SKU</button><button data-pd-tab="advice">选品建议</button>
  <div id="sku-panel" data-pd-view="sku" data-start="sku">
    <a href="#existing-product-catalog"><span>查看批次商品</span></a>
    <details><summary>展开表格</summary><input value="draft"><section id="existing-product-catalog"></section></details>
    <details><summary>期间费用</summary><div id="owner-sku-period"></div></details>
    <a href="#missing">缺少目标</a><a href="?x=2#owner-sku-period">另一月份</a>
  </div>
  <div data-pd-view="advice"><a href="#owner-sku-period">登记月度估算</a></div>`
function open(t, desktop, images = false, fragment = '') {
  const markup = images ? read('enterprise_portal/templates/enterprise_portal/catalog_images.html').replace(/{%.*?%}/g, '') : sku
  const dom = new JSDOM(markup, { url: base + (images ? 'catalog/images/' : '') + '?x=1' + fragment, runScripts: 'outside-only' })
  const w = dom.window
  t.after(() => w.close())
  if (desktop) w.document.documentElement.dataset.tradeloomDesktop = '1'
  const scrolls = []
  w.HTMLElement.prototype.scrollIntoView = function () { scrolls.push(this.id) }
  w.eval(read(images ? 'enterprise_portal/static/enterprise_portal/catalog-images.js' : 'workbench/static/workbench/products-tabs.js'))
  const query = selector => w.document.querySelector(selector)
  function click(selector, options = {}) {
    const event = new w.MouseEvent('click', { bubbles: true, cancelable: true, ...options })
    query(selector).dispatchEvent(event)
    return event.defaultPrevented
  }
  return { w, query, click, scrolls }
}

test('desktop switches SKU tabs and jumps across disclosures without navigating the guest', t => {
  const { w, query, click, scrolls } = open(t, true)
  query('input').value = '25'
  const url = w.location.href
  click('[data-pd-tab="advice"]')
  assert.equal(query('#sku-panel').hidden, true)
  assert.equal(w.location.href, url)
  query('[data-pd-view="advice"] a').focus()
  assert.equal(click('[data-pd-view="advice"] a'), true)
  assert.equal(w.document.activeElement, query('#owner-sku-period'))
  assert.equal(query('#sku-panel').hidden, false)
  assert.equal(query('#owner-sku-period').parentElement.open, true)
  for (let i = 0; i < 2; i++) {
    query('details').open = false
    query('a').focus()
    assert.equal(click('a span'), true)
    assert.equal(w.document.activeElement, query('#existing-product-catalog'))
    assert.equal(query('details').open, true)
  }
  assert.equal(query('input').value, '25')
  assert.deepEqual(scrolls, ['owner-sku-period', 'existing-product-catalog', 'existing-product-catalog'])
  query('[data-pd-tab="sku"]').dispatchEvent(new w.KeyboardEvent('keydown', {key:'ArrowRight', bubbles:true}))
  assert.equal(query('[data-pd-tab="advice"]').getAttribute('aria-selected'), 'true')
  assert.equal(w.location.href, url)
})

test('desktop seller guide reveals the existing promo form in place', t => {
  const { w, query, click, scrolls } = open(t, true, true)
  const before = w.location.href
  const draft = query('#promotion input')
  draft.value = '样品'
  assert.equal(click('a[href="#promo-title"]'), true)
  assert.equal(query('#fabric').open, true)
  assert.equal(draft.value, '样品')
  assert.equal(w.location.href, before)
  assert.deepEqual(scrolls, ['promo-title'])
})

test('preserve browser deep links, native modified clicks and links with a new query', t => {
  const web = open(t, false, false, '#owner-sku-period')
  assert.equal(web.query('#owner-sku-period').parentElement.open, true)
  web.click('[data-pd-tab="advice"]')
  assert.equal(web.w.location.hash, '#advice')
  assert.equal(web.click('a span'), false)
  assert.equal(open(t, false, true).click('a[href="#promo-title"]'), false)
  const desk = open(t, true)
  assert.equal(desk.click('a span', {ctrlKey:true}), false)
  assert.equal(desk.click('a[href="#missing"]'), false)
  assert.equal(desk.click('a[href^="?"]'), false)
  assert.equal(open(t, true, true).click('a[href="#promo-title"]', {shiftKey:true}), false)
})
