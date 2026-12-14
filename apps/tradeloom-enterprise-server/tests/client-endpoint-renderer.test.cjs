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
