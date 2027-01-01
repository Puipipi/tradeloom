const { test } = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const { safeInbox, safeClaim, deliveryPrompt, fetchInbox, postDelivery, inboxPath } =
  require('../enterprise-dsh/sitemap-delivery.cjs')

const counts = { added: 2, removed: 1, modified: 3, total: 12, sitemaps: 2 }
const inboxItem = { task_id: 'a'.repeat(32), event_revision: 8, counts,
  delivery_status: 'ready', accepted_at: '2026-12-12T00:00:00Z' }

test('owner delivery inbox validates exact bounded fields and strips private or unrecognized data', () => {
  const parsed = safeInbox({ csrf_token: 'host-only-token', items: [inboxItem] })
  assert.deepEqual(parsed, { csrfToken: 'host-only-token', items: [inboxItem] })
  assert.equal(safeInbox({ csrf_token: 'x', private_url: 'https://private.invalid/', items: [inboxItem] }), null)
  assert.equal(safeInbox({ csrf_token: 'x', items: [{ ...inboxItem, private_url: 'https://private.invalid/' }] }), null)
  assert.equal(safeInbox({ csrf_token: 'x', items: [{ ...inboxItem, delivery_status: 'completed' }] }), null)
  assert.equal(safeInbox({ csrf_token: 'x', items: [{ ...inboxItem, counts: { ...counts, added: -1 } }] }), null)
  assert.equal(safeInbox({ csrf_token: 'x', items: [{ ...inboxItem, task_id: ['a'.repeat(32)] }] }), null)
  assert.equal(safeInbox({ csrf_token: 'x', items: Array(21).fill(inboxItem) }), null)
  assert.equal(safeInbox({ csrf_token: 'x', items: [inboxItem, inboxItem] }), null)
})

test('exact backend-shaped claim and receipt preserve the owner attempt binding', () => {
  const attemptId = 'b'.repeat(32)
  const claim = { task_id: inboxItem.task_id, attempt_id: attemptId, event_revision: 8,
    counts, delivery_status: 'sending' }
  const safe = safeClaim(claim, inboxItem.task_id, inboxItem)
  assert.deepEqual(safe, { task_id: inboxItem.task_id, event_revision: 8,
    counts: inboxItem.counts, delivery_status: 'sending', attempt_id: attemptId })
  assert.equal(safeClaim({ ...claim, task_id: 'c'.repeat(32) }, inboxItem.task_id, inboxItem), null)
  assert.equal(safeClaim({ ...claim, event_revision: 9 }, inboxItem.task_id, inboxItem), null)
  assert.equal(safeClaim({ ...claim, attempt_id: 'B'.repeat(32) }, inboxItem.task_id, inboxItem), null)
  assert.equal(safeClaim({ ...claim, attempt_id: ['b'.repeat(32)] }, inboxItem.task_id, inboxItem), null)
  assert.equal(safeClaim({ ...claim, extra: true }, inboxItem.task_id, inboxItem), null)
  assert.match(deliveryPrompt(safe), /草拟审核建议/)
  assert.match(deliveryPrompt(safe), /不要写入业务数据.*不要访问外部网站/)
  assert.match(deliveryPrompt(safe), /新增 2，移除 1，修改 3，合计 12，站点地图 2/)
  assert.doesNotMatch(deliveryPrompt(safe), /[a-f0-9]{32}|https?:\/\/|任务编号/)
})

test('delivery HTTP helpers keep CSRF host-side and bind same-origin no-cache requests', async () => {
  const base = 'https://enterprise.fixture.test'
  const source = base + '/enterprise/workbench/panes/products/?q=sku#owner-market-trials'
  const calls = []
  const session = { async fetch(url, options) {
    calls.push({ url, options })
    if (options.method === 'GET') return Response.json({ csrf_token: 'host-only-token', items: [inboxItem] })
    const body = JSON.parse(options.body)
    return Response.json(body.attempt_id
      ? { task_id: inboxItem.task_id, delivery_status: body.status }
      : { task_id: inboxItem.task_id, attempt_id: 'b'.repeat(32), event_revision: 8, counts, delivery_status: 'sending' })
  } }
  const inbox = await fetchInbox({ session, base, source, signal: new AbortController().signal })
  assert.deepEqual(inbox.items, [inboxItem])
  assert.equal(inbox.csrfToken, 'host-only-token')
  const common = calls[0].options
  assert.equal(common.cache, 'no-store')
  assert.equal(common.credentials, 'include')
  assert.equal(common.redirect, 'error')
  assert.equal(common.headers.Origin, base)
  assert.equal(common.headers.Referer, source)
  const claimUrl = base + inboxPath + inboxItem.task_id + '/claim/'
  const claim = await postDelivery({ session, base, source, url: claimUrl,
    csrfToken: inbox.csrfToken, body: {}, signal: new AbortController().signal })
  assert.deepEqual(claim, { task_id: inboxItem.task_id, attempt_id: 'b'.repeat(32),
    event_revision: 8, counts, delivery_status: 'sending' })
  const receiptUrl = base + inboxPath + inboxItem.task_id + '/receipt/'
  assert.deepEqual(await postDelivery({ session, base, source, url: receiptUrl,
    csrfToken: inbox.csrfToken, body: { attempt_id: 'b'.repeat(32), status: 'queued' },
    signal: new AbortController().signal }), { task_id: inboxItem.task_id, delivery_status: 'queued' })
  for (const call of calls.slice(1)) {
    assert.equal(call.options.headers['x-csrftoken'], 'host-only-token')
    assert.equal(call.options.headers.Origin, base)
    assert.equal(call.options.headers.Referer, source)
    assert.equal(call.options.credentials, 'include')
    assert.equal(call.options.redirect, 'error')
    assert.equal(call.options.cache, 'no-store')
  }
})

test('production stage script includes the restricted Product preload and validator helper', () => {
  const root = path.resolve(__dirname, '../../..')
  const source = readFileSync(path.join(root, 'scripts/stage-enterprise-dsh.ps1'), 'utf8')
  assert.match(source, /'sitemap-delivery\.cjs'/)
  assert.match(source, /'sitemap-delivery-preload\.cjs'/)
})

test('Product preload waits for the matching host readiness signal before its single inbox fetch', async () => {
  const source = readFileSync(path.resolve(__dirname, '../enterprise-dsh/sitemap-delivery-preload.cjs'), 'utf8')
  const listeners = new Map()
  const windowListeners = new Map()
  const requests = []
  const list = { replaceChildren() {} }
  const count = { textContent: '' }
  const status = { hidden: true, textContent: '' }
  const root = { hidden: true, parentElement: { querySelector: () => status },
    querySelector: selector => selector === '[data-sitemap-delivery-list]' ? list : count }
  const document = { visibilityState: 'hidden', addEventListener() {}, removeEventListener() {},
    querySelector: selector => selector === '[data-owner-sitemap-deliveries]' ? root : null }
  const ipcRenderer = {
    on(name, listener) { listeners.set(name, listener) },
    send(name, nonce) { requests.push({ type: 'ready', name, nonce }) },
    async invoke(name) {
      requests.push({ type: 'fetch', name })
      return { status: 'ok', items: [] }
    },
  }
  const context = { require: name => {
    assert.equal(name, 'electron')
    return { ipcRenderer }
  }, process: { isMainFrame: true, argv: ['--tradeloom-sitemap-delivery'] },
  location: { protocol: 'https:', pathname: '/enterprise/workbench/panes/products/' },
  document, window: { addEventListener: (name, listener) => windowListeners.set(name, listener) },
  Date, Math, setTimeout }
  vm.runInNewContext(source, context)
  assert.equal(typeof listeners.get('enterprise-dsh:sitemap-delivery-host-ready'), 'function',
    'host-ready listener is installed before DOMContentLoaded')
  windowListeners.get('DOMContentLoaded')()
  const ready = requests.filter(request => request.type === 'ready')
  assert.equal(ready.length, 1)
  assert.equal(requests.filter(request => request.type === 'fetch').length, 0,
    'hidden and not-yet-ready Product view makes no inbox request')
  const nonce = ready[0].nonce
  listeners.get('enterprise-dsh:sitemap-delivery-host-ready')({}, 'stale-document')
  assert.equal(requests.filter(request => request.type === 'fetch').length, 0)
  document.visibilityState = 'visible'
  listeners.get('enterprise-dsh:sitemap-delivery-host-ready')({}, nonce)
  await new Promise(resolve => setImmediate(resolve))
  listeners.get('enterprise-dsh:sitemap-delivery-host-ready')({}, nonce)
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(requests.filter(request => request.type === 'fetch').length, 1,
    'matching host readiness triggers exactly one authenticated inbox IPC request')
  assert.equal(root.hidden, true, 'empty inbox remains visually hidden')
})
