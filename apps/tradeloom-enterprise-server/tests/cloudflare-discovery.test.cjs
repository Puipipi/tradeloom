'use strict'

const assert = require('node:assert/strict')
const { test } = require('node:test')
const { setImmediate: tick } = require('node:timers/promises')
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const vm = require('node:vm')
const { listCloudflareZones } = require('../cloudflare-publish.cjs')

const token = 'x'.repeat(40)
const zone = name => ({ name, id: 'a'.repeat(32), account: { id: 'b'.repeat(32) }, status: 'active' })
const origin = 'http://127.0.0.1:41560'
function root(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'tl-zone-'))
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }))
  return dir
}
test('discovery only reads active zones, follows pages, returns no IDs and respects a prior host', async t => {
  const dataRoot = root(t)
  const pages = []
  const fetch = async (url, options) => {
    const u = new URL(url)
    assert.equal(u.origin + u.pathname, 'https://api.cloudflare.com/client/v4/zones')
    assert.equal(u.searchParams.get('status'), 'active')
    assert.equal(options.method, 'GET')
    assert.equal(options.credentials, 'omit')
    assert.equal(options.redirect, 'error')
    assert.equal(options.headers.Authorization, 'Bearer ' + token)
    const page = Number(u.searchParams.get('page'))
    pages.push(page)
    const result = [zone(page === 1 ? 'z.test' : 'a.test')]
    if (page === 1) result[0].id = 'c'.repeat(32)
    return Response.json({ success: true, result, result_info: { page, total_pages: 2 } })
  }
  const read = () => listCloudflareZones({ fetch, dataRoot, origin }, token)
  assert.deepEqual(await read(), { zones: ['a.test', 'z.test'], boundHost: '' })
  assert.deepEqual(pages, [1,2])
  assert.deepEqual(fs.readdirSync(dataRoot), [])
  const record = { hostname: 'office.a.test', origin, name: 'tradeloom-' + 'd'.repeat(32),
    zoneId: 'a'.repeat(32), accountId: 'b'.repeat(32) }
  fs.writeFileSync(path.join(dataRoot, 'cloudflare-publish.json'), JSON.stringify(record))
  assert.deepEqual(await read(), { zones: ['a.test'], boundHost: record.hostname })
  await assert.rejects(listCloudflareZones({ fetch, dataRoot, origin: 'https://outside.test' }, token))
})
test('discovery reports no zones, refuses ambiguous results and does not reflect secrets', async t => {
  const dataRoot = root(t)
  const read = fetch => listCloudflareZones({ dataRoot, origin, fetch }, token)
  const reply = result => async () => Response.json({ success: true, result })
  await assert.rejects(read(reply([])), /没有.*域名/)
  await assert.rejects(read(reply([zone('one.test'), zone('one.test')])), /重复|唯一/)
  await assert.rejects(read(async () => { throw new Error(token) }), e => !e.message.includes(token))
  await assert.rejects(read(async () => new Response(token, { status: 403 })), /Zone Read/)
})
test('token changes discard stale domains, selection builds the URL, progress stays at the button', async () => {
  const nodes = new Map()
  function get(id) {
    if (!nodes.has(id)) nodes.set(id, { value: '', textContent: '', addEventListener(e, fn) { this[e] = fn },
      replaceChildren(...items) { this.items = items; this.value = items[0]?.value || '' } })
    return nodes.get(id)
  }
  let timer, elapsed, update, sent
  const stale = Promise.withResolvers(), publish = Promise.withResolvers()
  const clientEndpoint = {
    read: async () => ({ ok: true, canActivate: true, origin, draft: '', company: { companyName: 'test' } }),
    zones: async value => value === token ? stale.promise : value.startsWith('y')
      ? { ok: true, zones: ['a.test','b.test'], boundHost: '' }
      : { ok: true, zones: ['a.test'], boundHost: 'original.a.test' },
    onPublishProgress(fn) { update = fn },
    publish: body => { sent = body; return publish.promise },
  }
  const document = { getElementById: get, querySelector: s => get(s.slice(1)), createElement: () => ({}) }
  vm.runInNewContext(fs.readFileSync(require.resolve('../client-endpoint.js'), 'utf8'), {
    window: { clientEndpoint }, document,
    setTimeout(fn) { timer = fn }, clearTimeout() {}, setInterval(fn) { elapsed = fn; return 1 }, clearInterval() { elapsed = null },
  })
  await tick()
  const type = async value => { get('publish-token').value = value; get('publish-token').input(); timer(); await tick() }
  await type(token)
  await type('y'.repeat(40))
  stale.resolve({ ok: true, zones: ['stale.test'] })
  await tick()
  assert.equal(get('publish-zone').items.length, 3)
  assert.equal(get('publish').disabled, true)
  get('publish-zone').value = 'b.test'
  get('publish-zone').change()
  assert.equal(get('publish-host').value, 'workbench.b.test')
  assert.equal(get('publish').disabled, false)
  await type('z'.repeat(40))
  assert.equal(get('publish-host').value, 'original.a.test')
  get('publish').click()
  assert.equal(sent.hostname, 'original.a.test')
  assert.equal(get('publish-token').value, '')
  assert.equal(get('publish').disabled, true)
  update('正在检查 DNS 记录…')
  elapsed()
  assert.match(get('publish-message').textContent, /DNS/)
  assert.match(get('publish-time').textContent, /秒/)
  publish.resolve({ ok: false, message: '已取消启用。' })
  await tick()
  assert.match(get('publish-message').textContent, /取消/)
  assert.equal(elapsed, null)
  assert.equal(get('publish-token').disabled, false)
  assert.equal(get('publish').disabled, true)
})

async function openTestEditor(t, overrides = {}) {
  const { EventEmitter } = require('node:events')
  const { pathToFileURL } = require('node:url')
  const { createClientEndpoint } = require('../client-endpoint.cjs')
  const dataRoot = root(t)
  let invoke
  const messages = []
  class Window extends EventEmitter {
    constructor() {
      super()
      const sender = new EventEmitter()
      sender.setWindowOpenHandler = () => {}
      sender.session = { setPermissionRequestHandler() {}, setPermissionCheckHandler() {} }
      sender.ipc = { handle: (_name, handler) => {
        invoke = (action, input) => handler({ sender, senderFrame: sender.mainFrame }, action, input)
      } }
      sender.send = (channel, message) => messages.push([channel, message])
      this.webContents = sender
    }
    loadFile(file) { this.webContents.mainFrame = { url: pathToFileURL(file).href } }
    isDestroyed() { return false }
    removeMenu() {}
    show() {}
  }
  const parent = new EventEmitter()
  parent.isDestroyed = () => false
  const company = { companyId: 'eeeeeeee-cccc-4000-8000-aaaaaaaaaaaa', companyName: 'Fixture', product: 'tradeloom-enterprise', protocol: 1 }
  const { authorize, ...options } = overrides
  const editor = createClientEndpoint({
    dataRoot, BrowserWindow: Window,
    backend: async () => ({ ok: true, company, healthy: true, running: true, console_target: origin }),
    configuredConsoleOrigin: x => x,
    ...options,
  })
  assert.equal(await editor({ parent, origin, authorize, onActivationResult() {} }), true)
  return { invoke, messages, editor }
}

test('editor enforces local permissions before discovery and on return, sends safe progress before confirmation', async t => {
  let authorized = true, revoke = false, calls = 0, writes = 0, prompts = 0
  const fetch = async (url, options) => {
    calls++
    if (options.method !== 'GET') writes++
    if (revoke) authorized = false
    const result = url.includes('/zones?') ? [zone('example.test')] : url.includes('/tokens/verify') ? { status: 'active' } : []
    return Response.json({ success: true, result })
  }
  const { invoke, messages } = await openTestEditor(t, {
    session: { fromPartition: () => ({ fetch }) }, authorize: async () => authorized,
    dialog: { async showMessageBox() { prompts++; return { response: 0 } } },
    acquirePublishLock() { writes++; throw new Error('unexpected lock') },
  })
  assert.equal((await invoke('zones', token)).ok, false)
  assert.equal((await invoke('read')).ok, true)
  authorized = false
  assert.equal((await invoke('zones', token)).ok, false)
  assert.equal(calls, 0)
  authorized = true
  revoke = true
  const denied = await invoke('zones', token)
  assert.equal(denied.ok, false)
  assert.equal(denied.zones, undefined)
  revoke = false
  authorized = true
  assert.deepEqual((await invoke('zones', token)).zones, ['example.test'])
  assert.equal(prompts, 0)
  const reply = await invoke('publish', { token, hostname: 'workbench.example.test' })
  assert.match(reply.message, /取消/)
  assert.equal(prompts, 1)
  assert.equal(writes, 0)
  assert.ok(messages.every(([channel, text]) => channel === 'tl-server:publish-progress' && !text.includes(token)))
  assert.ok(messages.some(([,text]) => text.includes('DNS')))
  assert.match(messages.at(-1)[1], /确认/)
})

for (const action of ['publish', 'activate']) {
  test(action + ' cannot restart the installation if tray exit began during the final check', async t => {
    let closing = false, confirmed = false, writeAttempts = 0
    const target = 'https://workbench.example.test'
    const { invoke, editor } = await openTestEditor(t, {
      session: { fromPartition: () => ({ fetch: assert.fail }) },
      isClosing: () => closing,
      authorize: async () => {
        if (confirmed) closing = true
        return true
      },
      dialog: { async showMessageBox() { confirmed = true; return { response: 1 } } },
      resolvePublish: async () => ({ target }),
      acquirePublishLock() { writeAttempts++; throw new Error('unexpected lock') },
    })
    assert.equal((await invoke('read')).ok, true)
    const result = await invoke(action, action === 'publish' ? {} : target)
    assert.equal(confirmed && closing, true)
    assert.equal(result.ok, false)
    assert.match(result.message, /正在退出/)
    assert.equal(writeAttempts, 0)
    assert.equal(editor.isActivating(), false)
  })
}
