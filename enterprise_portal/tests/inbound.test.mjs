import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'

const require = createRequire(new URL('../../packages/tradeloom-shell/package.json', import.meta.url))
const { JSDOM } = require(process.env.TRADELOOM_DOM_MODULE || 'jsdom')
const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8')
const source = read('static/enterprise_portal/product-post-calendar.js')
const template = read('templates/enterprise_portal/product_post_calendar.html')
const plan = {
  format: 'tradeloom-product-posts-v1', product: 'Ribbon · Cotton · 25 mm',
  entries: ['LinkedIn', 'Facebook', 'TikTok', '抖音'].map((target, n) => ({
    id: (n + 1).toString().repeat(32), title: target, copy: 'Draft ' + n,
    target, when: '2031-01-0' + (n + 1) + 'T11:15'
  }))
}

function mount(t, owner) {
  const markup = template.replace(/{% if (not plan|plan|checks or plan) %}([\s\S]*?){% endif %}/g,
    (_, expression, body) => body.split('{% else %}')[(expression === 'not plan' ? !owner : owner) ? 0 : 1] || '')
    .replace('{{ plan|json_script:"initial-social-plan" }}',
      '<script type="application/json" id="initial-social-plan">' + JSON.stringify(plan) + '</script>')
    .replace(/{%.*?%}/g, '')
  const dom = new JSDOM(markup, { url: 'http://127.0.0.1/', runScripts: 'outside-only' })
  const w = dom.window
  t.after(() => dom.window.close())
  w.TextEncoder = TextEncoder
  w.confirm = () => true
  w.eval(source.replaceAll('export function ', 'function '))
  const find = selector => w.document.querySelector(selector)
  assert.equal(find('[data-post-calendar]').hidden, false)
  return { w, find, rows: find('[data-entries]').children }
}

test('all four prepared posts need review, survive a confirmed edit and block stale submission', t => {
  const { w, find, rows } = mount(t, true)
  assert.equal(rows.length, 4)
  assert.deepEqual(Array.from(rows, r => r.querySelector('[data-target]').value), plan.entries.map(r => r.target))
  const save = find('[data-owner-save]')
  const submit = () => find('[data-owner-form]').dispatchEvent(new w.Event('submit', { cancelable: true }))
  assert.equal(save.disabled, true)
  assert.equal(submit(), false)
  const copy = find('[data-copy]')
  copy.value = 'Revised <b>draft</b>'
  find('[data-preview]').click()
  assert.equal(find('[data-review] b'), null)
  assert.ok(find('[data-review]').textContent.includes(copy.value))
  find('[data-checked]').click()
  assert.equal(save.disabled, false)
  assert.equal(submit(), true)
  const saved = JSON.parse(find('[name=plan]').value)
  assert.equal(saved.entries[0].copy, copy.value)
  assert.equal(saved.entries[0].id, plan.entries[0].id)
  copy.value += ' again'
  assert.equal(submit(), false)
  assert.equal(save.disabled, true)
  find('[data-preview]').click()
  find('[data-checked]').click()
  copy.dispatchEvent(new w.Event('input', { bubbles: true }))
  assert.equal(find('[data-checked]').checked, false)
  find('[data-add]').click()
  assert.equal(rows.length, 5)
  rows[4].querySelector('[data-remove]').click()
  assert.equal(rows.length, 4)
})

test('saved HTML review retains the original local-only calendar', t => {
  const { find, rows } = mount(t, false)
  assert.equal(find('[data-owner-form]'), null)
  assert.ok(find('[data-open]'))
  assert.equal(rows.length, 1)
  find('[data-product]').value = plan.product
  for (const key of ['title', 'copy', 'target', 'when']) find('[data-' + key + ']').value = plan.entries[0][key]
  find('[data-preview]').click()
  find('[data-checked]').click()
  assert.equal(find('[data-save]').disabled, false)
  assert.equal(find('[data-export]').disabled, false)
})
