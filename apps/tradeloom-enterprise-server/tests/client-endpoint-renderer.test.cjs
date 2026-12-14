'use strict'

const assert = require('node:assert/strict')
const fs = require('node:fs')
const { test } = require('node:test')
const vm = require('node:vm')
const { setImmediate: tick } = require('node:timers/promises')

test('endpoint read can retry and a slow HTTPS probe does not lock editing or report a stale address', async () => {
  const elements = new Map()
  const element = id => {
    if (!elements.has(id)) elements.set(id, {
      addEventListener(event, handler) { this[event] = handler },
    })
    return elements.get(id)
  }
  const document = { getElementById: element, querySelector: selector => element(selector.slice(1)) }
  let reads = 0
  const probe = Promise.withResolvers()
  const clientEndpoint = {
    async read() {
      if (++reads === 1) return { ok: false, message: '读取失败' }
      return { ok: true, origin: 'https://example.test', draft: 'https://first.test',
        company: { companyName: 'Test' }, canActivate: false }
    },
    probe: () => probe.promise,
    save: async draft => ({ ok: true, draft, message: '草稿已保存' }),
  }
  vm.runInNewContext(fs.readFileSync(require.resolve('../client-endpoint.js'), 'utf8'),
    { document, window: { clientEndpoint } })
  await tick()
  assert.equal(element('retry-read').hidden, false)
  assert.equal(element('publication-status').textContent, '读取失败')
  assert.equal(element('copy').disabled, true)
  assert.equal(element('publish').disabled, true)
  element('retry-read').click()
  await tick()
  assert.equal(element('retry-read').hidden, true)
  const pending = element('probe').click()
  assert.equal(element('probe').disabled, true)
  for (const id of ['draft', 'company-name', 'copy', 'save', 'save-company']) {
    assert.equal(element(id).disabled, false, id)
  }
  for (const id of ['activate', 'publish']) assert.equal(element(id).disabled, true, id)
  element('draft').value = 'https://second.test'
  element('draft').input()
  element('save').click()
  await tick()
  probe.resolve({ ok: true, message: '旧地址正常' })
  await pending
  assert.equal(element('result').textContent, '草稿已保存')
  assert.match(element('probe-result').textContent, /地址已更改/)
  assert.equal(element('probe').disabled, false)
})

test('endpoint offers setup only on eligible local sessions and preserves current and draft addresses', async () => {
  const html = fs.readFileSync(require.resolve('../client-endpoint.html'), 'utf8')
  assert.ok(html.includes('<details id="access-options" class="endpoint-option">'))
  assert.ok(html.includes('<details id="publish-controls" hidden>'))
  assert.ok(html.includes('<div id="connection-settings" hidden>'))
  for (const [origin, canActivate, reusePublished] of [
    ['https://example.test', false, true], ['https://example.test', false, false],
    ['http://127.0.0.1:40123', false, false], ['http://127.0.0.1:40123', true, false],
  ]) {
    const elements = new Map()
    const get = id => {
      if (!elements.has(id)) elements.set(id, { value: '', addEventListener(event, handler) { this[event] = handler } })
      return elements.get(id)
    }
    const draft = 'https://saved.test'
    const document = { getElementById: get, querySelector: selector => get(selector.slice(1)) }
    const clientEndpoint = { read: async () => ({
      ok: true, origin, canActivate, reusePublished, draft, company: { companyName: 'Test' },
    }) }
    vm.runInNewContext(fs.readFileSync(require.resolve('../client-endpoint.js'), 'utf8'), { document, window: { clientEndpoint } })
    await tick()
    const https = origin.startsWith('https:')
    assert.equal(get('connection-settings').hidden, false)
    assert.equal(get('current').textContent, origin)
    assert.equal(get('draft').value, draft)
    assert.equal(get('copy').hidden, !https)
    assert.equal(get('copy').disabled, !https)
    assert.equal(get('publish-controls').hidden, !canActivate)
    assert.equal(get('publish-token').disabled, !canActivate)
    assert.equal(get('activate').disabled, !canActivate)
    assert.equal(get('zone-fields').hidden, true)
    assert.equal(get('host-fields').hidden, true)
    if (https) assert.match(get('publication-status').textContent, reusePublished ? /本机有此/ : /未找到/)
  }
})
