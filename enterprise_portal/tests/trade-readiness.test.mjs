import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'

const require = createRequire(new URL('../../packages/tradeloom-shell/package.json', import.meta.url))
const { JSDOM } = require(process.env.TRADELOOM_DOM_MODULE || 'jsdom')
const js = readFileSync(new URL('../static/enterprise_portal/trade-readiness.js', import.meta.url), 'utf8')
const flush = () => new Promise(resolve => setImmediate(resolve))

function setup(t, mode = 'queue') {
  const html = (message, scope = 'owner') => `
    <div id="readiness-board" data-readiness-scope="${scope}" data-mode="${mode}" data-page="2">
    <button data-readiness-refresh>立即核对</button><span data-ready-status></span>
    <div data-ready-content><details data-ready-key="stock-1"><summary>记录</summary>${message}</details></div></div>`
  const dom = new JSDOM('<input id="draft">' + html('原记录'), {
    url: 'https://example.invalid/operations/?ignored=personal', runScripts: 'outside-only', pretendToBeVisual: true
  })
  const w = dom.window
  t.after(() => w.close())
  const q = s => w.document.querySelector(s)
  const requests = []
  const timers = new Map()
  let id = 0
  w.setTimeout = (f, ms) => { timers.set(++id, {f,ms}); return id }
  w.clearTimeout = k => timers.delete(k)
  w.fetch = (url, init) => new Promise(resolve => requests.push({url, init, resolve}))
  w.eval(js)
  const show = hidden => {
    Object.defineProperty(w.document, 'hidden', {value: hidden, configurable: true})
    w.document.dispatchEvent(new w.Event('visibilitychange'))
  }
  const tick = () => [...timers.values()].find(timer => timer.ms === 30000).f()
  const reply = async (index, message, scope, status = 200) => {
    requests[index].resolve({status, ok: status === 200, text: async () => html(message,scope)})
    await flush()
  }
  return {w, q, requests, tick, show, reply, button: q('button')}
}

test('visible queue refresh preserves inspection details and draft, never overlaps', async t => {
  const {q, requests, tick, reply, button} = setup(t)
  q('#draft').value = '保留'
  q('details').open = true
  q('summary').focus()
  tick()
  button.click()
  assert.equal(requests.length, 1)
  assert.equal(requests[0].url, 'https://example.invalid/operations/?report=readiness&page=2')
  assert.equal(requests[0].init.headers['X-Readiness-Scope'], 'owner')
  assert.equal(requests[0].init.cache, 'no-store')
  await reply(0, '缺 7 米')
  assert.match(q('details').textContent, /缺 7 米/)
  assert.ok(q('details').open && q('summary').matches(':focus'))
  assert.equal(q('#draft').value, '保留')
  button.click()
  await reply(1, '已齐')
  assert.doesNotMatch(q('details').textContent, /缺 7 米/)
})

test('hidden request cannot replace a newer overview, restore and retry read again', async t => {
  const {w, q, requests, tick, show, reply, button} = setup(t,'summary')
  tick()
  assert.match(requests[0].url, /report=readiness&summary=1$/)
  show(true)
  assert.ok(requests[0].init.signal.aborted)
  show(false)
  await reply(1, '齐出交期风险')
  await reply(0, '原记录')
  assert.match(q('details').textContent, /齐出交期风险/)
  w.dispatchEvent(new w.PageTransitionEvent('pageshow', {persisted:true}))
  await reply(2, '', 'owner', 503)
  assert.match(q('[data-ready-status]').textContent, /核对失败/)
  assert.match(q('details').textContent, /齐出交期风险/)
  button.click()
  await reply(3, '解除')
  assert.match(q('details').textContent, /解除/)
})

for (const [scope,status] of [['other',200],['owner',403]]) {
  test('wrong owner or revoked access clears private content ' + status, async t => {
    const {q, tick, reply, button} = setup(t)
    tick()
    await reply(0, '其他订单', scope, status)
    assert.equal(q('[data-ready-content]').textContent, '')
    assert.ok(button.disabled)
  })
}
