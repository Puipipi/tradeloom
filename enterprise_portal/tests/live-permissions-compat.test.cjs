'use strict'
const {test} = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')

const source = fs.readFileSync(path.join(__dirname, '../static/enterprise_portal/live-permissions.js'), 'utf8')
const settle = () => new Promise(resolve => setImmediate(resolve))
const endpoint = 'https://example.test/enterprise/capabilities/?ui=1'

function fixture(modern, scenario) {
  const listeners = {}
  const timers = new Map()
  const log = {reads: 0, nav: [], timeouts: [], scenario, cleared: false}
  const revision = 'b'.repeat(64)
  const button = {
    inert: false, isConnected: true, getAttribute: () => null,
    closest: selector => selector.startsWith('button') ? button : null,
    setAttribute(k, v) { this[k] = v }, removeAttribute(k) { delete this[k] }
  }
  const body = {
    append(node) { log.last = node },
    set textContent(v) { log.cleared = v === '' }
  }
  if (modern) body.replaceChildren = node => { log.cleared = true; body.append(node) }
  const document = {
    visibilityState: 'visible', body, documentElement: {dataset: {}},
    querySelector: s => s.includes('meta') ? {content: revision} : null,
    querySelectorAll: () => [button], createElement: () => ({style: {}, setAttribute() {}}),
    addEventListener(k, f) { listeners[k] = f }
  }
  const window = { addEventListener(k, f) { listeners[k] = f }, dispatchEvent() {} }
  const location = new URL('https://example.test/enterprise/workbench/panes/trade-tasks/')
  location.replace = href => log.nav.push(href)
  function fetch(url, opts) {
    log.reads++
    log.args = {url, opts}
    if (log.scenario === 'timeout') {
      return new Promise((_, reject) => opts.signal.addEventListener('abort', () => reject(new Error('offline'))))
    }
    const policy = {role: 'member', authentication: {email_verified: true},
      ui_revision: log.scenario === 'revoke' ? 'c'.repeat(64) : revision, capabilities: {trade_tasks: false}}
    return Promise.resolve({url, ok: true, status: log.scenario === 'denied' ? 403 : 200, json: async () => policy})
  }
  vm.runInNewContext(source, {
    URL, window, document, location, fetch, Event, AbortController,
    AbortSignal: modern ? {timeout(ms) { log.timeouts.push(ms); return AbortSignal.timeout(ms) }} : {},
    setInterval(f) { log.poll = f; return 1 }, clearInterval() {},
    setTimeout(f, ms) { log.timeouts.push(ms); timers.set(f, ms); return f },
    clearTimeout(id) { timers.delete(id) }
  })
  return {log, button, timers, listeners}
}

for (const modern of [false, true]) {
  test('verified policy is checked once and action remains available, native timeout ' + modern, async () => {
    const {log, button, timers} = fixture(modern, 'ok')
    await settle()
    assert.equal(log.reads, 1)
    assert.equal(log.args.url, endpoint)
    assert.equal(log.args.opts.credentials, 'same-origin')
    assert.equal(log.args.opts.redirect, 'manual')
    assert.equal(log.args.opts.cache, 'no-store')
    assert.deepEqual(log.timeouts, [8000])
    assert.equal(timers.size, 0)
    assert.equal(button.inert, false)
    assert.equal(log.last.hidden, true)
  })
  for (const scenario of ['denied', 'revoke']) {
    test('clear restricted content before exit on ' + scenario + ', native timeout ' + modern, async () => {
      const {log, timers} = fixture(modern, scenario)
      await settle()
      assert.equal(log.cleared, true)
      assert.deepEqual(log.nav, [scenario === 'denied' ? '/enterprise/' : '/enterprise/workbench/panes/overview/'])
      assert.equal(timers.size, 0)
    })
  }
}

test('old WebView aborts stalled policy, blocks submit and recovers only after a valid reply', async () => {
  const {log, timers, button, listeners} = fixture(false, 'timeout')
  assert.equal(timers.size, 1)
  const abort = [...timers.keys()][0]
  abort()
  await settle()
  assert.equal(timers.size, 0)
  assert.equal(log.args.opts.signal.aborted, true)
  assert.equal(button.inert, true)
  assert.equal(button['aria-disabled'], 'true')
  let blocked = false
  listeners.submit({target: button, preventDefault() { blocked = true }, stopImmediatePropagation() {}})
  assert.equal(blocked, true)
  log.scenario = 'ok'
  await log.poll()
  assert.equal(log.reads, 2)
  assert.equal(button.inert, false)
  assert.equal(button['aria-disabled'], undefined)
  assert.equal(timers.size, 0)
})
