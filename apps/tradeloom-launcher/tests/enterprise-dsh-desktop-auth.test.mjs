import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { test } from 'node:test'

const require = createRequire(import.meta.url)
const runtime = require('../enterprise-dsh/native-host-runtime.cjs')
const cp = require('node:child_process')
const spawn = cp.spawn, prepare = runtime.prepareNativeHost
let fixture
const source = `
  const mode = process.argv[1]
  const start = { type: 'starting', runId: require('node:crypto').randomUUID() }
  const ready = { type: 'ready', url: 'http://127.0.0.1:45678/', injections: [{ demo: true }] }
  let received = false
  if (mode === 'stock') process.send({
    type: 'tradeloom-stock-read', requestId: require('node:crypto').randomUUID(), query: { phase: 'starting' },
  })
  process.on('message', message => {
    if (message.type === 'tradeloom-stock-result') {
      if (message.data !== null) process.send({ type: 'fatal' })
      return
    }
    if (message.type === 'shutdown') {
      process.send({ type: 'shutdown-complete' }, () => process.disconnect())
      return
    }
    if (received || message.type !== 'desktop-auth' || Object.keys(message).length !== 2
        || typeof message.secret !== 'string' || message.secret.length !== 43
        || Buffer.from(message.secret, 'base64url').toString('base64url') !== message.secret) {
      process.send({ type: 'fatal' })
      return
    }
    received = true
    if (mode === 'token') ready.url += '?token=test'
    if (mode === 'foreign') ready.url = 'http://localhost:45678/'
    if (mode === 'bad-port') ready.url = 'http://127.0.0.1:1023/'
    if (mode === 'echo') ready.injections = [message.secret]
    if (mode === 'missing') delete ready.injections
    if (mode === 'duplicate') process.send(start)
    else if (mode !== 'abort') process.send(ready)
  })
  if (mode === 'early') process.send(ready)
  else process.send(mode === 'bad-id' ? { ...start, runId: 'bad' } : start)
`
runtime.prepareNativeHost = async () => ({
  carrier: process.execPath, argv: ['-e', source, fixture.mode],
  home: process.cwd(), temp: process.cwd(), project: process.cwd(), local: process.cwd(), roaming: process.cwd(),
  authenticationProtocol: fixture.protocol, roleOriginGrants: fixture.grants, modelApi: fixture.modelApi,
  accountStock: fixture.mode === 'stock',
  releaseProfile() { fixture.releases++ },
})
cp.spawn = (...args) => {
  const child = spawn(...args)
  fixture.child = child
  const send = child.send.bind(child)
  child.send = (message, callback) => {
    if (message.type !== 'desktop-auth') return send(message, callback)
    fixture.count++
    fixture.matches = value => value === 'dsh-desktop-session=' + message.secret
    if (fixture.mode === 'throw') throw new Error('synthetic private send error')
    if (fixture.mode === 'fail') return callback(new Error('synthetic private send error'))
    if (fixture.mode === 'abort') fixture.owner.abort()
    if (fixture.mode === 'late') {
      child.once('message', () => setImmediate(() => {
        fixture.delivered = true
        callback(null)
      }))
      return send(message)
    }
    return send(message, callback)
  }
  return child
}
const { startNativeHost } = require('../enterprise-dsh/native-host.cjs')
cp.spawn = spawn
runtime.prepareNativeHost = prepare

function launch(t, mode, options = {}) {
  const owner = new AbortController()
  fixture = { mode, owner, count: 0, releases: 0, requests: 0, protocol: 'desktop-auth-v1', ...options }
  const original = globalThis.fetch
  globalThis.fetch = async (url, init) => {
    fixture.requests++
    if (fixture.modelApi) fixture.forwarded = { path: new URL(url).pathname, body: JSON.parse(init.body.toString()) }
    fixture.authenticated = fixture.matches(init.headers.get('cookie'))
    return new Response('ok')
  }
  const pending = startNativeHost({
    runtime: { release: 'future-test' }, profileRoot: process.cwd(), signal: owner.signal,
    account: !options.role, authorizeRequest: () => true,
    accountSettings: options.settings === true, verifyAccountPluginAuthority: options.verify,
    readStock: options.readStock,
    authorizeGuest: options.noGuest ? undefined : (_, ctx) => ctx.owned === true,
  })
  t.after(async () => {
    owner.abort()
    const host = await pending.catch(() => null)
    await host?.stop()
    globalThis.fetch = original
    fixture = null
  })
  return pending
}

test('desktop auth waits for successful delivery before exposing the owned account', async t => {
  const host = await launch(t, 'late')
  assert.equal(fixture.delivered, true)
  assert.equal(fixture.requests, 0)
  assert.equal(fixture.count, 1)
  assert.equal(host.boot({}), null)
  const boot = host.boot({ owned: true })
  assert.ok(JSON.stringify(boot) === '{"streamBaseUrl":"http://127.0.0.1:45678","injections":[{"demo":true}]}')
  const socket = host.webSocketHeaders({ owned: true, url: 'ws://127.0.0.1:45678/api/remote.mux',
    requestHeaders: { Origin: 'dsh-app://app' } })
  assert.ok(fixture.matches(socket.requestHeaders.cookie))
  const response = await host.forward(new Request('dsh-app://app/plugins/events'))
  assert.equal(response.status, 200)
  assert.equal(fixture.authenticated, true)
  assert.equal(fixture.requests, 1)
  assert.equal((await host.stop()).graceful, true)
  assert.equal(fixture.releases, 1)
  assert.equal(host.boot({ owned: true }), null)
})

test('desktop auth will not replace role origin grants', async t => {
  const host = await launch(t, 'role', { role: true, grants: true })
  const denied = await host.forward(new Request('dsh-app://app/api/session/list', { method: 'POST', body: '{}' }))
  assert.equal(denied.status, 403)
  assert.equal(fixture.requests, 0)
})

for (const [label, options] of Object.entries({
  unknown: { protocol: 'unrecognized' }, unmarked: { protocol: undefined },
  missingGrants: { role: true }, missingGuest: { role: true, grants: true, noGuest: true },
})) {
  test('no launch: ' + label, async t => {
    await assert.rejects(launch(t, label, options), /launch interrupted/)
    assert.ok(!fixture.child)
    assert.equal(fixture.releases, 1)
  })
}

for (const mode of ['early', 'bad-id', 'token', 'foreign', 'bad-port', 'echo', 'missing', 'duplicate', 'throw', 'fail', 'abort']) {
  test('desktop auth fails closed: ' + mode, async t => {
    await assert.rejects(launch(t, mode), { message: 'Native DSH Host startup failed' })
    assert.equal(fixture.requests, 0)
    assert.equal(fixture.count, ['early', 'bad-id'].includes(mode) ? 0 : 1)
    assert.equal(fixture.releases, 1)
    assert.equal(fixture.child.exitCode, 0)
  })
}


test('desktop stock reads cannot arrive before authentication and ready', async t => {
  const phases = []
  await launch(t, 'stock', { readStock: async query => { phases.push(query.phase); return null } })
  assert.deepEqual(phases, [])
  fixture.child.emit('message', {
    type: 'tradeloom-stock-read', requestId: '00000000-0000-4000-8000-000000000001', query: { phase: 'ready' },
  })
  assert.deepEqual(phases, ['ready'])
})

function modelRequest(method, args = {}, override = {}) {
  return new Request('dsh-app://app/api/' + method, {
    method: 'POST', headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ type: 'client-request', rpcId: 'sample', method, payload: { args }, ...override }),
  })
}

test('pinned model service admits exact operations and rechecks owner scope', async t => {
  let checks = 0, granted = true
  const host = await launch(t, 'models', {
    modelApi: 'models-v1', settings: true, verify: async () => { checks++; return granted },
  })
  for (const method of ['models/catalog', 'models/initializeDefaultModel']) {
    assert.equal((await host.forward(modelRequest(method))).status, 200)
    assert.deepEqual(fixture.forwarded, { path: '/api/' + method,
      body: { type: 'client-request', rpcId: 'sample', method, payload: { args: {} } } })
    assert.equal((await host.forward(modelRequest(method, { unexpected: true }))).status, 403)
    assert.equal((await host.forward(modelRequest(method, {}, { method: 'session/selectModel' }))).status, 403)
  }
  assert.ok(checks >= 2)
  granted = false
  for (const method of ['models/saveSelection', 'session/modelCatalog', 'session/initializeDefaultModel', 'models/initializeDefaultModel']) {
    assert.equal((await host.forward(modelRequest(method))).status, 403)
  }
  assert.equal(fixture.requests, 2)
})

test('catalog readers may list but cannot initialize the login default', async t => {
  const host = await launch(t, 'models', { modelApi: 'models-v1' })
  assert.equal((await host.forward(modelRequest('models/catalog'))).status, 200)
  assert.equal((await host.forward(modelRequest('models/initializeDefaultModel'))).status, 403)
  assert.equal(fixture.requests, 1)
})

for (const [label, options] of Object.entries({
  noService: {}, unknownService: { modelApi: 'future' },
  role: { role: true, grants: true, modelApi: 'models-v1' },
})) {
  test('no new model authority for ' + label, async t => {
    const host = await launch(t, 'models', options)
    for (const method of ['models/catalog', 'models/initializeDefaultModel']) {
      assert.equal((await host.forward(modelRequest(method))).status, 403)
    }
    assert.equal(fixture.requests, 0)
  })
}
