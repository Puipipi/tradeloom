import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'

const require = createRequire(new URL('../../packages/tradeloom-shell/package.json', import.meta.url))
const { JSDOM } = require(process.env.TRADELOOM_DOM_MODULE || 'jsdom')
const code = readFileSync(new URL('../static/enterprise_portal/trade-balance.js', import.meta.url), 'utf8')
const flush = () => new Promise(resolve => setImmediate(resolve))
function page(snapshot, scope='owner', eligible=true) {
  return `<main id="balance-watch" data-scope="${scope}"><button data-refresh></button>
    <span data-status></span><section data-wip>WIP-${snapshot}</section><form>
    <input name="revision" value="${snapshot}"><input name="snapshot" value="${snapshot}">
    <select name="origin"><option value="1">Source</option></select>
    <select name="target"><option value=""></option>${eligible?'<option value="2" selected>Target</option>':''}</select>
    <input name="people" value="1"><input name="checked" type="checkbox" checked></form>
    <section id="comparison">Old prediction</section></main>`
}

function setup(t) {
  const w = new JSDOM(page(1), {runScripts:'outside-only', pretendToBeVisual:true,
    url:'https://example.invalid/operations/?order=2&tab=report&balance=1'}).window
  t.after(() => w.close())
  const calls = []
  w.fetch = (url, opts) => new Promise(resolve => calls.push({url,opts,resolve}))
  const q = s => w.document.querySelector(s)
  const field = k => q('form').elements.namedItem(k)
  const respond = async (index, html, status=200) => {
    calls[index].resolve({ok:status === 200, status, text:async () => html})
    await flush()
  }
  w.eval(code)
  const refresh = () => q('[data-refresh]').click()
  return {w, calls, q, field, respond, refresh}
}

test('recheck updates WIP and options, preserving draft quantities and invalidating the trial', async t => {
  const {calls, q, field, respond, refresh} = setup(t)
  field('people').value = '2'
  refresh()
  refresh()
  assert.equal(calls.length, 1)
  assert.equal(calls[0].opts.headers['X-Balance-Scope'],'owner')
  assert.equal(calls[0].url,'/operations/?order=2&tab=report&balance=1')
  await respond(0,page(2))
  assert.equal(q('[data-wip]').textContent,'WIP-2')
  assert.equal(field('people').value,'2')
  assert.equal(field('target').value,'2')
  assert.equal(field('checked').checked,false)
  assert.equal(field('snapshot').value,'2')
  assert.match(q('#comparison').textContent,/已失效/)
  refresh()
  await respond(1,page(3,'owner',false))
  assert.equal(field('target').value,'')
})

test('late delivery after navigation, transport failure and lost scope', async t => {
  const {w, calls, q, respond, refresh} = setup(t)
  refresh()
  w.dispatchEvent(new w.Event('pagehide'))
  assert.ok(calls[0].opts.signal.aborted)
  w.dispatchEvent(new w.PageTransitionEvent('pageshow',{persisted:true}))
  await respond(1,page(3))
  await respond(0,page(2))
  assert.equal(q('[data-wip]').textContent,'WIP-3')
  refresh()
  await respond(2,'',503)
  assert.match(q('[data-status]').textContent,/刷新失败/)
  refresh()
  await respond(3,page(4,'other'))
  assert.equal(q('form'),null)
  assert.equal(q('[data-wip]'),null)
})
