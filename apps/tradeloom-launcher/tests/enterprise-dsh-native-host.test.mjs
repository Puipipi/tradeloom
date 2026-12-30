import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import { mkdtemp, mkdir, realpath, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { test } from 'node:test'

const handoff = 'http://127.0.0.1:49207/?token=fixture-handoff'
const app = 'dsh-app://app'
const originalFetch = globalThis.fetch
let fixture

const require = createRequire(import.meta.url)
const childProcess = require('node:child_process')
const originalSpawn = childProcess.spawn
const runtime = require('../enterprise-dsh/native-host-runtime.cjs')
const originalPrepare = runtime.prepareNativeHost
childProcess.spawn = (executable, args, options) => {
  fixture.command = { executable, args, options }
  const child = new EventEmitter()
  child.connected = true
  child.send = message => {
    fixture.sent.push(message)
    if (message.type === 'scene-memory-origin-grant') fixture.onGrant?.(message, child)
    if (message.type !== 'shutdown') return
    child.emit('message', { type: 'shutdown-complete' })
    child.connected = false
    child.exitCode = 0
    child.emit('close')
  }
  child.kill = () => assert.fail('Graceful fixture should not be killed')
  fixture.child = child
  if (fixture.ready !== null) setImmediate(() => child.emit('message', {
    type: 'ready', url: fixture.ready ?? handoff, injections: [{ fixture: 'original' }],
  }))
  return child
}
runtime.prepareNativeHost = async () => ({
  carrier: 'fixture.exe', argv: ['--expose-internals', 'fixture-entry'],
  sceneMemory: Boolean(fixture.resolveRoleHandoff && !fixture.account),
  accountStock: Boolean(fixture.readStock && fixture.account),
  home: 'fixture-home', project: 'fixture-project', temp: 'fixture-temp',
  roaming: 'fixture-roaming', local: 'fixture-local',
  releaseProfile: () => { fixture.released = true },
})
const { startNativeHost } = require('../enterprise-dsh/native-host.cjs')
childProcess.spawn = originalSpawn
runtime.prepareNativeHost = originalPrepare

function setup(t, overrides = {}) {
  fixture = { sent: [], traffic: [], allowed: true, ...overrides }
  const owner = new AbortController()
  globalThis.fetch = async (url, init) => {
    fixture.traffic.push({ url: String(url), init })
    if (String(url) === handoff) {
      if (fixture.authenticate) return fixture.authenticate()
      return new Response(null, {
        status: 303, headers: { 'set-cookie': 'dsh-auth-fixture=host; HttpOnly', location: '/' },
      })
    }
    return fixture.respond?.(url, init) ?? new Response('host response')
  }
  const pending = startNativeHost({
    runtime: {}, profileRoot: 'fixture-profile', signal: owner.signal, account: fixture.account === true,
    accountSettings: fixture.accountSettings === true, readDeepSeekKey: fixture.readDeepSeekKey,
    resolveRoleHandoff: fixture.resolveRoleHandoff,
    readStock: fixture.readStock,
    verifyAccountPluginAuthority: fixture.noPluginAuthority ? undefined : async () => fixture.scopeAllowed !== false,
    authorizeRequest: request => fixture.allowed && (fixture.allowRequest?.(request) ?? true),
    authorizeGuest: (operation, context) => context.guest === 'authorized'
      && context.frame === 'main-frame' && context.session === 'isolated-session' && fixture.allowed
      && (operation === 'grant' ? fixture.seat : true),
  })
  t.after(async () => {
    owner.abort()
    const host = await pending.catch(() => null)
    await host?.stop()
    globalThis.fetch = originalFetch
  })
  return { owner, pending }
}

test('account stock queries use only the correlated native Host channel and stop with its owner', async t => {
  const seen = []
  const { owner, pending } = setup(t, { account: true, async readStock(query, signal) {
    seen.push(query)
    if (query.offset === 20) {
      await new Promise(resolve => signal.addEventListener('abort', resolve, { once: true }))
    }
    return JSON.stringify({ doctype: 'Stock Entry', records: [] })
  } })
  await pending
  assert.equal(fixture.command.options.env.TRADELOOM_ACCOUNT_STOCK_TOOLS, '1')
  const message = { type: 'tradeloom-stock-read', requestId: '12345678-1234-1234-1234-123456789012' }
  fixture.child.emit('message', { ...message, query: { kind: 'list', offset: 10 }, extra: true })
  fixture.child.emit('message', { ...message, query: { kind: 'list', offset: 0 } })
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(seen, [{ kind: 'list', offset: 0 }])
  const replies = () => fixture.sent.filter(entry => entry.type === 'tradeloom-stock-result')
  assert.deepEqual(replies(), [{
    type: 'tradeloom-stock-result', requestId: message.requestId, data: '{"doctype":"Stock Entry","records":[]}',
  }])
  fixture.child.emit('message', { ...message, query: { kind: 'list', offset: 20 } })
  owner.abort()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(seen.length, 2)
  assert.equal(replies().length, 1)
})

test('owned Host authentication and forward isolate credentials and block invalid callers', async t => {
  const { pending } = setup(t)
  const host = await pending
  const { options } = fixture.command
  assert.equal(options.env.ELECTRON_RUN_AS_NODE, '1')
  assert.equal(options.cwd, 'fixture-project')
  assert.equal(options.env.DSH_HOME, 'fixture-home')
  assert.equal(options.env.TRADELOOM_DSH_APP_HOME, 'fixture-home')
  assert.equal(options.env.LOCALAPPDATA, 'fixture-local')
  assert.deepEqual(options.stdio, ['ignore', 'ignore', 'ignore', 'ipc'])
  assert.equal(fixture.traffic[0].init.redirect, 'manual')
  const response = await host.forward(new Request(app + '/assets/example', {
    method: 'POST', body: 'input',
    headers: {
      cookie: 'django=secret', authorization: 'Bearer secret', 'x-csrftoken': 'secret',
      origin: app, 'content-type': 'text/plain',
    },
  }))
  assert.equal(await response.text(), 'host response')
  const forwarded = fixture.traffic[1]
  assert.equal(forwarded.url, 'http://127.0.0.1:49207/assets/example')
  assert.equal(forwarded.init.headers.get('cookie'), 'dsh-auth-fixture=host')
  assert.equal(forwarded.init.headers.get('authorization'), null)
  assert.equal(forwarded.init.headers.get('x-csrftoken'), null)
  assert.equal(forwarded.init.headers.get('content-type'), 'text/plain')
  for (const url of [
    'https://portal.example/api/example', app + '/%62usiness/upload', app + '/api/pluginManager/registries',
    app + '/business%2Fupload', app + '/?token=other', 'dsh-app://app.evil/api/example',
  ]) assert.equal((await host.forward(new Request(url))).status, 403)
  assert.equal((await host.forward(new Request(app + '/assets/example', {
    headers: { 'sec-fetch-site': 'cross-site' },
  }))).status, 403)
  fixture.allowed = false
  assert.equal((await host.forward(new Request(app + '/api/example'))).status, 403)
  assert.equal(fixture.traffic.length, 2)
  fixture.child.emit('message', { type: 'native-import-confirmation', requestId: 12 })
  assert.deepEqual(fixture.sent, [
    { type: 'native-import-confirmation-response', requestId: 12, allowed: false },
  ])
})

test('same-Host redirects use the isolated app origin and withhold cookies', async t => {
  const { pending } = setup(t, {
    respond: () => new Response(null, {
      status: 302, headers: { location: '/session/read', 'set-cookie': 'dsh-auth-other=secret' },
    }),
  })
  const host = await pending
  const response = await host.forward(new Request(app + '/api/example'))
  assert.equal(response.status, 302)
  assert.equal(response.headers.get('location'), app + '/session/read')
  assert.equal(response.headers.get('set-cookie'), null)
  for (const location of ['//example.com/path', '/?token=fixture-handoff', '/business/read']) {
    fixture.respond = () => new Response(null, { status: 302, headers: { location } })
    assert.equal((await host.forward(new Request(app + '/api/example'))).status, 502)
  }
})

test('invalid owned readiness URL fails before any HTTP and shuts down its child', async t => {
  const { pending } = setup(t, { ready: 'http://localhost:49207/?token=fixture-handoff' })
  await assert.rejects(pending, /Host startup failed/u)
  assert.equal(fixture.traffic.length, 0)
  assert.deepEqual(fixture.sent, [{ type: 'shutdown' }])
  assert.equal(fixture.released, true)
})

test('account readiness gets its own deadline after slow disk checks', async t => {
  const timers = []
  const timeout = AbortSignal.timeout
  t.mock.method(AbortSignal, 'timeout', ms => {
    if (ms !== 30000) return timeout(ms)
    const clock = new AbortController()
    timers.push(clock)
    return clock.signal
  })
  const { pending } = setup(t, { account: true, ready: null })
  await new Promise(resolve => setImmediate(resolve))
  assert.ok(fixture.child)
  // The check budget expires after verification has finished and the child is starting.
  timers[0].abort()
  fixture.child.emit('message', { type: 'ready', url: handoff, injections: [] })
  const host = await pending
  assert.equal(timers.length, 2)
  assert.equal(fixture.sent.length, 0)
  await host.stop()
  assert.equal(fixture.released, true)
})

test('a stalled account still stops when its own startup deadline expires', async t => {
  const timers = []
  const timeout = AbortSignal.timeout
  t.mock.method(AbortSignal, 'timeout', ms => {
    if (ms !== 30000) return timeout(ms)
    const clock = new AbortController()
    timers.push(clock)
    return clock.signal
  })
  const { pending } = setup(t, { account: true, ready: null })
  await new Promise(resolve => setImmediate(resolve))
  timers.at(-1).abort()
  await assert.rejects(pending, /Host startup failed/u)
  assert.deepEqual(fixture.sent, [{ type: 'shutdown' }])
  assert.equal(fixture.released, true)
})

test('cancellation during readiness shuts down its child and releases the profile', async t => {
  const { owner, pending } = setup(t, { ready: null })
  await new Promise(resolve => setImmediate(resolve))
  owner.abort()
  await assert.rejects(pending, /Host startup failed/u)
  assert.deepEqual(fixture.sent, [{ type: 'shutdown' }])
  assert.equal(fixture.released, true)
})

test('revocation aborts in-flight requests and returns an acknowledged teardown', async t => {
  let complete
  const { owner, pending } = setup(t, {
    respond: () => new Promise(resolve => { complete = resolve }),
  })
  const host = await pending
  const inFlight = host.forward(new Request(app + '/api/example'))
  owner.abort()
  complete(new Response('stale result'))
  assert.equal((await inFlight).status, 503)
  assert.equal((await host.forward(new Request(app + '/api/example'))).status, 503)
  assert.deepEqual(await host.stop(), { graceful: true })
  assert.equal(fixture.released, true)
})

test('startup rejects authentication that redirects away from the clean Host root', async t => {
  const { pending } = setup(t, {
    authenticate: () => new Response(null, {
      status: 303,
      headers: { 'set-cookie': 'dsh-auth-fixture=host; HttpOnly', location: 'https://example.com/' },
    }),
  })
  await assert.rejects(pending, /Host startup failed/u)
  assert.equal(fixture.traffic.length, 1)
  assert.equal(fixture.released, true)
})

test('runtime guard rejects unknown carrier before provisioning a profile or verifying sidecars', async t => {
  const temporary = await realpath(await mkdtemp(path.join(tmpdir(), 'native-dsh-fixture-')))
  t.after(() => rm(temporary, { recursive: true, force: true }))
  const root = path.join(temporary, 'runtime')
  const resources = path.join(root, 'resources')
  const profileRoot = path.join(temporary, 'profile')
  await Promise.all([
    mkdir(path.join(resources, 'app.asar.unpacked', 'dsh'), { recursive: true }),
    mkdir(path.join(resources, 'runtime', 'primary-runtime'), { recursive: true }),
    mkdir(profileRoot),
  ])
  const carrier = path.join(root, 'fixture.exe')
  await Promise.all([
    writeFile(carrier, 'wrong carrier'),
    writeFile(path.join(resources, 'app.asar'), 'wrong archive'),
  ])
  await assert.rejects(originalPrepare({
    root, carrier,
    verifyCompanionAssets: () => assert.fail('Unpinned runtime cannot reach companion verification'),
  }, profileRoot, new AbortController().signal), /Incompatible native DSH runtime asset/u)
  await assert.rejects(realpath(path.join(profileRoot, 'native-dsh-host')), { code: 'ENOENT' })
})

test('a guest that lost authority while in flight cannot receive a Host response', async t => {
  let complete
  const { pending } = setup(t, {
    respond: () => new Promise(resolve => { complete = resolve }),
  })
  const host = await pending
  const inFlight = host.forward(new Request(app + '/api/example'))
  fixture.allowed = false
  complete(new Response('previous guest response'))
  const response = await inFlight
  assert.equal(response.status, 403)
  assert.equal(await response.text(), '')
})

test('boot and socket forward use the exact registered guest and private Host credentials', async t => {
  const { owner, pending } = setup(t)
  const host = await pending
  const guest = { guest: 'authorized', frame: 'main-frame', session: 'isolated-session' }
  assert.equal(host.boot({ ...guest, guest: 'unregistered' }), null)
  assert.equal(host.boot({ ...guest, frame: 'subframe' }), null)
  assert.equal(host.boot({ ...guest, session: 'enterprise-django' }), null)
  const bootstrap = host.boot(guest)
  assert.deepEqual(bootstrap, {
    streamBaseUrl: 'http://127.0.0.1:49207', injections: [{ fixture: 'original' }],
  })
  bootstrap.injections.pop()
  assert.equal(host.boot(guest).injections.length, 1)
  const details = {
    ...guest, url: 'ws://127.0.0.1:49207/stream',
    requestHeaders: {
      Origin: app, Cookie: 'django=secret', Authorization: 'Bearer secret',
      'Sec-WebSocket-Protocol': 'fixture-protocol',
    },
  }
  assert.deepEqual(host.webSocketHeaders(details), {
    requestHeaders: {
      origin: 'http://127.0.0.1:49207', cookie: 'dsh-auth-fixture=host',
      'sec-websocket-protocol': 'fixture-protocol', 'sec-fetch-site': 'same-origin',
    },
  })
  const forbidden = [
    { guest: 'unregistered' }, { frame: 'subframe' }, { session: 'enterprise-django' },
    { url: 'ws://127.0.0.1:49208/stream' },
    { url: 'wss://127.0.0.1:49207/stream' }, { url: 'ws://127.0.0.1:49207/business/stream' },
    { requestHeaders: { Origin: 'https://django.example' } },
  ]
  for (const override of forbidden) {
    assert.deepEqual(host.webSocketHeaders({ ...details, ...override }), { cancel: true })
  }
  fixture.allowed = false
  assert.deepEqual(host.webSocketHeaders(details), { cancel: true })
  assert.equal(host.boot(guest), null)
  fixture.allowed = true
  owner.abort()
  assert.deepEqual(host.webSocketHeaders(details), { cancel: true })
  assert.equal(host.boot(guest), null)
})

const roleEvent = { guest: 'authorized', frame: 'main-frame', session: 'isolated-session' }
const roleSeat = {
  scope: 'role', guestId: 21, generation: 2, sceneId: 'products', panelId: 'native-chat',
  sessionId: 'fixture-session', bindingRevision: '3',
}
const endpoint = 'session/projections'
const body = JSON.stringify({
  type: 'client-request', method: endpoint, rpcId: 'projection-1',
  payload: { args: { request: { sessionId: roleSeat.sessionId } } },
})
function grantRequest(overrides = {}) {
  return { endpoint, httpMethod: 'POST', bodyBytes: Buffer.from(body), ...overrides }
}
function mockGrant(child, message, token = 'A'.repeat(43)) {
  child.emit('message', {
    type: 'scene-memory-origin-grant', requestId: message.requestId,
    grant: { token, expiresAt: Date.now() + 14000, hostEpoch: 'fixture-epoch' },
  })
}
function protectedRequest(token, payload = body, route = endpoint) {
  return new Request(app + '/api/' + route, {
    method: 'POST',
    headers: token ? { 'x-tradeloom-origin-grant': token } : {},
    body: payload,
  })
}

test('role grant requires the owned frame, exact role seat, endpoint and original bytes', async t => {
  const { pending } = setup(t, {
    seat: roleSeat, allowRequest: () => fixture.seat,
    onGrant: (message, child) => mockGrant(child, message),
  })
  const host = await pending
  await assert.rejects(host.issueSceneMemoryOriginGrant({ ...roleEvent, frame: 'subframe' }, grantRequest()))
  await assert.rejects(host.issueSceneMemoryOriginGrant({ ...roleEvent, session: 'foreign' }, grantRequest()))
  await assert.rejects(host.issueSceneMemoryOriginGrant(roleEvent, grantRequest({ endpoint: 'admin/read' })))
  const foreignBody = body.replace('fixture-session', 'different-session')
  await assert.rejects(host.issueSceneMemoryOriginGrant(roleEvent, grantRequest({ bodyBytes: Buffer.from(foreignBody) })))
  assert.equal(fixture.sent.length, 0)
  assert.equal((await host.forward(protectedRequest())).status, 403)
  const grant = await host.issueSceneMemoryOriginGrant(roleEvent, grantRequest())
  assert.deepEqual(fixture.sent[0].request, {
    endpoint, httpMethod: 'POST', source: roleSeat, bodyBytesBase64: Buffer.from(body).toString('base64'),
  })
  assert.equal((await host.forward(protectedRequest(grant.token, body + ' '))).status, 403)
  assert.equal((await host.forward(protectedRequest(grant.token, body, 'session/prompt'))).status, 403)
  assert.equal((await host.forward(protectedRequest('B'.repeat(43)))).status, 403)
  assert.equal((await host.forward(protectedRequest(grant.token))).status, 200)
  assert.equal(fixture.traffic[1].init.headers.get('x-tradeloom-origin-grant'), grant.token)
  assert.equal(String(fixture.traffic[1].init.body), body)
  fixture.seat = { ...roleSeat, bindingRevision: '4' }
  assert.equal((await host.forward(protectedRequest(grant.token))).status, 403)
})

test('parking a role revokes both issued and pending origin grants even after returning', async t => {
  const { pending } = setup(t, { seat: roleSeat, allowRequest: () => fixture.seat })
  const host = await pending
  const accepted = host.issueSceneMemoryOriginGrant(roleEvent, grantRequest())
  mockGrant(fixture.child, fixture.sent[0])
  const grant = await accepted
  const waiting = host.issueSceneMemoryOriginGrant(roleEvent, grantRequest())
  host.invalidateGrants()
  mockGrant(fixture.child, fixture.sent[1])
  await assert.rejects(waiting)
  assert.equal((await host.forward(protectedRequest(grant.token))).status, 403)
})

test('role change while awaiting Host reply invalidates that grant', async t => {
  const { pending } = setup(t, {
    seat: roleSeat, allowRequest: () => fixture.seat,
  })
  const host = await pending
  const grant = host.issueSceneMemoryOriginGrant(roleEvent, grantRequest())
  fixture.seat = { ...roleSeat, generation: 3 }
  mockGrant(fixture.child, fixture.sent[0])
  await assert.rejects(grant)
  assert.equal((await host.forward(protectedRequest('A'.repeat(43)))).status, 403)
})

test('stopping Enterprise Host rejects and clears pending grant IPC immediately', async t => {
  const { owner, pending } = setup(t, { seat: roleSeat })
  const host = await pending
  const waiting = host.issueSceneMemoryOriginGrant(roleEvent, grantRequest())
  owner.abort()
  await assert.rejects(waiting)
  mockGrant(fixture.child, fixture.sent[0])
  assert.deepEqual(await host.stop(), { graceful: true })
})

test('native session catalogue returns only the bound role and hides private grant header', async t => {
  const route = 'session/list'
  const listBody = JSON.stringify({
    type: 'client-request', method: route, rpcId: 'list-1', payload: { args: { _request: {} } },
  })
  const { pending } = setup(t, {
    seat: roleSeat, allowRequest: () => fixture.seat,
    onGrant: (message, child) => mockGrant(child, message),
    respond: () => Response.json({
      type: 'server-response', rpcId: 'list-1', result: { ok: true, value: {
        cursor: 'other-data',
        items: [{ sessionId: 'unrelated' }, { sessionId: roleSeat.sessionId }],
      } },
    }, { headers: { 'x-tradeloom-origin-grant': 'private' } }),
  })
  const host = await pending
  const { token } = await host.issueSceneMemoryOriginGrant(roleEvent, grantRequest({
    endpoint: route, bodyBytes: Buffer.from(listBody),
  }))
  const response = await host.forward(protectedRequest(token, listBody, route))
  assert.equal(response.status, 200)
  assert.equal(response.headers.get('x-tradeloom-origin-grant'), null)
  assert.deepEqual((await response.json()).result.value, { items: [{ sessionId: roleSeat.sessionId }] })
})

test('binding routes are main-only and unavailable after policy change', async t => {
  const endpoint = '/tradeloom/source-shell/resolve-binding'
  const createEndpoint = '/tradeloom/session'
  const identity = { sceneId: 'products', panelId: 'native-chat', roleId: 'product' }
  let creates = 0
  let removed = false
  const { pending } = setup(t, {
    respond(url, init) {
      const input = JSON.parse(init.body)
      if (url.pathname === createEndpoint) {
        creates++
        assert.deepEqual(input, { role: identity.roleId })
        return Response.json({ role: identity.roleId, sessionId: roleSeat.sessionId })
      }
      assert.equal(url.pathname, endpoint)
      return removed || !input.expectedSessionId ? Response.json({ ...identity, bindingStatus: 'unbound' })
        : Response.json({
          ...identity, bindingStatus: 'bound', sessionId: roleSeat.sessionId,
          workspaceId: 'fixture-workspace', bindingRevision: '3',
        })
    },
  })
  const host = await pending
  for (const path of [endpoint, createEndpoint]) {
    assert.equal((await host.forward(new Request(app + path, { method: 'POST' }))).status, 403)
  }
  const isCurrent = () => fixture.allowed
  assert.deepEqual(await host.resolveRoleBinding({ ...identity, isCurrent }), {
    ...identity, sessionId: roleSeat.sessionId, workspaceId: 'fixture-workspace', bindingRevision: '3',
  })
  assert.equal(creates, 1)
  const verify = { ...identity, isCurrent, expectedSessionId: roleSeat.sessionId }
  assert.equal((await host.resolveRoleBinding(verify)).sessionId, roleSeat.sessionId)
  removed = true
  await assert.rejects(host.resolveRoleBinding(verify))
  assert.equal(creates, 1)
  fixture.allowed = false
  await assert.rejects(host.resolveRoleBinding({ ...identity, isCurrent }))
})

test('isolated native account permits only approved endpoint envelope and stream routes', async t => {
  const { owner, pending } = setup(t, { account: true })
  const host = await pending
  const post = (route, { args = {}, method = route.split('?')[0], headers = {} } = {}) =>
    host.forward(new Request(app + '/api/' + route, {
      method: 'POST',
      headers: { 'content-type': 'application/json', origin: app, ...headers },
      body: JSON.stringify({ type: 'client-request', rpcId: 'account', method, payload: { args } }),
    }))
  assert.equal((await post('session/list', { headers: {
    cookie: 'enterprise=private', authorization: 'Bearer private', 'x-csrftoken': 'private',
  } })).status, 200)
  const forwarding = fixture.traffic.at(-1)
  assert.equal(forwarding.init.headers.get('cookie'), 'dsh-auth-fixture=host')
  assert.equal(forwarding.init.headers.get('authorization'), null)
  assert.equal(forwarding.init.headers.get('x-csrftoken'), null)
  for (const [route, options] of [
    ['workspace/create'], ['session/list?query=1'], ['session/list', { method: 'workspace/create' }],
    ['llm/listProviders'], ['pluginManager/listBundles'], ['pluginInventory/list'], ['pluginManager/updateBundle'],
    ['pluginManager/installBundle'], ['pluginManager/registries'],
    ['session/list', { headers: { 'x-tradeloom-origin-grant': 'fake' } }],
    ['session/create', { args: { request: { cwd: 'D:/private' } } }],
  ]) assert.equal((await post(route, options)).status, 403)
  assert.equal(fixture.traffic.at(-1), forwarding)
  assert.equal((await host.forward(new Request(app + '/business/products/'))).status, 403)
  assert.equal(host.issueSceneMemoryOriginGrant, undefined)
  const asset = url => host.forward(new Request(app + url))
  assert.equal((await asset('/plugins/??@deepseek-ai/dsh-client-modules/client.js,@tradeloom/dsh-business-shell/client.js&rev=a722d0c5a988')).status, 200)
  assert.equal((await asset('/plugins/@deepseek-ai/dsh-client-modules/client.css?rev=a722d0c5a988')).status, 200)
  for (const url of [
    '/plugins/??outside/client.js&rev=a722d0c5a988',
    '/plugins/??@deepseek-ai/dsh-client-modules/package.json&rev=a722d0c5a988',
    '/plugins/@deepseek-ai/dsh-client-modules/client.css?rev=a722d0c5a988&private=1',
  ]) assert.equal((await asset(url)).status, 403)

  const socket = (url, frame = 'main-frame') => host.webSocketHeaders({
    guest: 'authorized', frame, session: 'isolated-session', url,
    requestHeaders: { Origin: app, Cookie: 'enterprise=private', Authorization: 'Bearer private' },
  })
  const allowed = 'ws://127.0.0.1:49207/api/remote.mux'
  assert.equal(socket(allowed).requestHeaders.cookie, 'dsh-auth-fixture=host')
  assert.equal(socket(allowed).requestHeaders.authorization, undefined)
  assert.deepEqual(socket(allowed, 'iframe'), { cancel: true })
  for (const url of [allowed + '?other=1', allowed.replace('49207', '49208'), allowed.replace('api/remote.mux', 'other')]) {
    assert.deepEqual(socket(url), { cancel: true })
  }
  owner.abort()
  assert.deepEqual(socket(allowed), { cancel: true })
})

test('Personal account reads redacted configuration metadata and rejects generic host writes', async t => {
  const namespaces = [{ ns: 'fixture', value: { key: '[REDACTED]' } }]
  const { pending } = setup(t, { account: true, accountSettings: true, respond: () => Response.json({
    type: 'server-response', rpcId: 'settings', result: { ok: true, value: {
      writable: true, hasDocument: true, namespaces,
    } },
  }) })
  const host = await pending
  const post = (method, args = {}) => host.forward(new Request(app + '/api/' + method, {
    method: 'POST', headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ type: 'client-request', rpcId: 'settings', method, payload: { args } }),
  }))
  const result = await post('settings/describe')
  assert.equal(result.status, 200)
  assert.deepEqual((await result.json()).result.value, { writable: false, hasDocument: true, namespaces })
  assert.equal((await post('llm/listProviders')).status, 200)
  const builtin = { entryId: 'fixture', moduleName: '@tradeloom/example', enabled: true, fiberPhase: 'active' }
  fixture.respond = () => Response.json({ type: 'server-response', rpcId: 'settings', result: { ok: true, value: {
    entries: [{ ...builtin, diagnostic: 'private detail' }, { ...builtin, moduleName: 'D:/private/source' }],
    managementAvailable: true,
  } } })
  const plugins = await post('pluginInventory/list')
  const inventory = (await plugins.json()).result.value
  assert.equal(inventory.managementAvailable, true)
  assert.match(inventory.entries[0].entryId, /^[0-9a-f]{64}$/)
  assert.deepEqual(inventory.entries, [{ ...builtin, entryId: inventory.entries[0].entryId }])
  const forwarded = fixture.traffic.length
  assert.equal((await post('settings/describe', { redactSecrets: false })).status, 403)
  for (const route of ['settings/update', 'settings/openSettingsDocument', 'credentials/describe', 'credentials/set', 'plugins/install']) {
    assert.equal((await post(route)).status, 403)
  }
  assert.equal(fixture.traffic.length, forwarded)
  fixture.respond = () => Response.json({ type: 'server-response', rpcId: 'other', result: { ok: true } })
  assert.equal((await post('settings/describe')).status, 502)
})

const npmRegistry = 'https://registry.npmjs.org/'
const mirrorRegistry = 'https://registry.npmmirror.com/'
const approvedBundle = '@fixture/managed-bundle'
const updateRequestId = 'd71dcf11-abe6-413b-97dd-510a1bb297f5'
const installedVersion = '1.2.3'
const eligibleVersion = '1.3.0'

async function personalPluginFixture(t) {
  const bundle = {
    name: approvedBundle, official: false, availability: 'profile', installed: true, version: installedVersion,
    enabled: true, optional: false, removable: true, update: 'registry', source: 'D:/private/profile',
    meta: { title: 'private-title-fixture' }, overrides: ['private-override-fixture'],
    rows: [{ rowId: 'D:/private/row', entryId: 'D:/private/entry', moduleName: '@fixture/runtime' }],
  }
  const change = { changed: true, application: 'restart-required', stage: 'install', target: 'D:/private/script',
    restartReason: 'no-hmr', packageResult: { logPath: 'D:/private/log', output: 'private-output-fixture' } }
  const { owner, pending } = setup(t, { account: true, accountSettings: true })
  const host = await pending
  const state = {
    'pluginInventory/list': { managementAvailable: true, entries: [{
      entryId: 'D:/private/entry', moduleName: '@fixture/runtime', fiberPhase: 'active', enabled: true, diagnostic: 'private-entry',
    }] },
    'pluginManager/registries': { registry: null, resolved: npmRegistry, fallbackRegistries: [mirrorRegistry] },
    'pluginManager/listBundles': [
      bundle,
      { ...bundle, name: '@fixture/installed-core', availability: 'installation', official: true, installTarget: { spec: 'private-source' } },
      { ...bundle, name: '@fixture/managed-by-host', readOnlyReason: 'management-required' },
      { ...bundle, name: '@fixture/git-bundle', update: 'git' },
    ],
    'pluginManager/listPlugins': [{
      entryId: 'D:/private/entry', moduleName: '@fixture/runtime', fiberPhase: 'active', enabled: true,
      diagnostic: 'private-diagnostics', patchId: 'private-patch',
    }],
    'pluginManager/listVersions': { status: 'listed', installed: installedVersion, registry: npmRegistry, omitted: 0,
      attempts: [{ registry: npmRegistry, reason: 'private-planning-detail' }], versions: [
        { version: eligibleVersion, tags: ['latest', 'private-tag-fixture'], prerelease: false, bundle: true },
        { version: '1.4.0', tags: [], prerelease: false, bundle: true, deprecated: 'private-deprecation' },
        { version: '1.9.0', tags: [], bundle: true, incompatible: { diagnostic: 'private-incompatible' } },
        { version: '1.4.1', tags: [], bundle: false },
        { version: '1.2.2', tags: [], bundle: true },
      ] },
    'pluginManager/updateBundle': { from: installedVersion, to: eligibleVersion, step: 'install', result: change },
  }
  const reply = (request, value, rpcId = request.rpcId) => Response.json({
    type: 'server-response', rpcId, result: { ok: true, value },
  }, { headers: { 'x-private-debug': 'private-header' } })
  const defaultResponse = request => reply(request, state[request.method])
  fixture.respond = (_url, init) => defaultResponse(JSON.parse(init.body))
  const post = (method, args = {}, options = {}) => host.forward(new Request(app + '/api/' + method, {
    method: 'POST', headers: { origin: app, 'content-type': 'application/json', authorization: 'Bearer rejected' },
    ...options,
    body: JSON.stringify({ type: 'client-request', rpcId: method, method, payload: { args } }),
  }))
  const value = async (method, args = {}, options) => {
    const response = await post(method, args, options)
    assert.equal(response.status, 200, method)
    assert.equal(response.headers.get('x-private-debug'), null)
    const json = await response.json()
    assert.equal(json.rpcId, method)
    assert.equal(json.result.ok, true, method)
    assert.doesNotMatch(JSON.stringify(json), /D:\/private|private-/)
    return json.result.value
  }
  const versions = { name: approvedBundle, options: {} }
  const update = { name: approvedBundle, version: eligibleVersion, options: { registry: npmRegistry, requestId: updateRequestId } }
  const ready = async () => {
    await value('pluginInventory/list')
    await value('pluginManager/listBundles')
    return value('pluginManager/listVersions', versions)
  }
  return { owner, host, state, reply, defaultResponse, post, value, versions, update, ready }
}

test('Personal official user interface wire can list, check and update only offered registry bundle releases', async t => {
  const { state, post, value, versions, update } = await personalPluginFixture(t)
  const denied = async (method, args) => assert.equal((await post(method, args)).status, 403, method)
  await denied('pluginManager/listBundles')
  state['pluginInventory/list'].managementAvailable = false
  assert.equal((await value('pluginInventory/list')).managementAvailable, undefined)
  await denied('pluginManager/listBundles')
  state['pluginInventory/list'].managementAvailable = true
  const inventory = await value('pluginInventory/list')
  assert.equal(inventory.managementAvailable, true)
  const bundles = await value('pluginManager/listBundles')
  assert.deepEqual(bundles.filter(bundle => bundle.update).map(bundle => bundle.name), [approvedBundle])
  const own = bundles.find(bundle => bundle.name === approvedBundle)
  assert.equal(own.readOnlyReason, 'unaddressable')
  assert.equal(own.removable, false)
  assert.equal(own.rows[0].entryId, inventory.entries[0].entryId)
  const entries = await value('pluginManager/listPlugins')
  assert.deepEqual(entries, [{ ...inventory.entries[0], readOnlyReason: 'unaddressable' }])
  await denied('pluginManager/updateBundle', update)
  await denied('pluginManager/listVersions', { name: '@fixture/installed-core', options: {} })
  await denied('pluginManager/listVersions', { name: '@fixture/managed-by-host', options: {} })
  await denied('pluginManager/listVersions', { name: '@fixture/git-bundle', options: {} })
  await denied('pluginManager/listVersions', { name: approvedBundle, options: { registry: npmRegistry } })
  const list = await value('pluginManager/listVersions', versions)
  assert.deepEqual(list.versions, [
    { version: eligibleVersion, tags: ['latest'], prerelease: false, bundle: true },
    { version: '1.4.0', tags: [], prerelease: false, bundle: true, deprecated: '此版本已弃用。' },
  ])
  assert.equal(list.omitted, 3)
  assert.equal(list.registry, npmRegistry)
  for (const candidate of [
    { ...update, version: '1.9.0' }, { ...update, version: '1.2.2' },
    { ...update, options: { ...update.options, registry: null } },
    { ...update, options: { ...update.options, registry: 'https://private.example/' } },
    { ...update, options: { ...update.options, registry: mirrorRegistry } },
    { ...update, options: { ...update.options, spec: 'file:D:/other' } },
    { ...update, options: { ...update.options, requestId: 'not-an-id' } },
  ]) await denied('pluginManager/updateBundle', candidate)
  for (const route of ['pluginManager/registries', 'pluginManager/installBundle', 'pluginManager/removeBundle',
    'pluginManager/setBundleEnabled', 'pluginManager/setPluginEnabled', 'pluginManager/setVersionExemption',
    'pluginManager/cancelInstall', 'settings/update']) await denied(route)
  const result = await value('pluginManager/updateBundle', update)
  assert.deepEqual(result, { from: installedVersion, to: eligibleVersion, step: 'install', result: {
    changed: true, application: 'restart-required', stage: 'install', target: approvedBundle, restartReason: 'no-hmr',
  } })
  const forwarded = fixture.traffic.at(-1)
  assert.equal(forwarded.init.headers.get('authorization'), null)
  assert.equal(forwarded.init.headers.get('cookie'), 'dsh-auth-fixture=host')
  assert.deepEqual(JSON.parse(forwarded.init.body).payload.args, {
    name: approvedBundle, version: eligibleVersion, options: { registry: npmRegistry },
  })
  assert.equal(forwarded.init.redirect, 'error')
  await denied('pluginManager/updateBundle', update)
})

test('plugin registry plans, rollback response, concurrent requests and permission revocation are fenced', async t => {
  const { state, defaultResponse, reply, post, value, ready, versions, update } = await personalPluginFixture(t)
  await ready()
  state['pluginManager/registries'].fallbackRegistries.push('https://private.example/')
  const refusal = await post('pluginManager/updateBundle', update)
  assert.equal((await refusal.json()).result.ok, false)
  assert.match(fixture.traffic.at(-1).url, /pluginManager\/registries$/)
  state['pluginManager/registries'].fallbackRegistries.pop()
  await ready()
  const gate = Promise.withResolvers(), didStart = Promise.withResolvers()
  const initiating = new AbortController()
  fixture.respond = (_url, init) => {
    const body = JSON.parse(init.body)
    if (body.method !== 'pluginManager/updateBundle') return defaultResponse(body)
    assert.notEqual(init.signal, initiating.signal)
    didStart.resolve()
    return gate.promise.then(() => reply(body, {
      from: installedVersion, to: eligibleVersion, step: 'install',
      result: { changed: false, application: 'failed', stage: 'install', error: { code: 'not-bundle', diagnostic: 'private-message' } },
      restore: { changed: true, application: 'applied', stage: 'install' },
    }))
  }
  const running = post('pluginManager/updateBundle', update, { signal: initiating.signal })
  await didStart.promise
  initiating.abort()
  assert.equal((await post('pluginManager/updateBundle', update)).status, 403)
  assert.equal((await post('pluginManager/listBundles')).status, 403)
  gate.resolve()
  assert.equal((await running).status, 503)
  await ready()
  const restored = await value('pluginManager/updateBundle', update)
  assert.equal(restored.restore.application, 'applied')
  assert.deepEqual(restored.result.error, { code: 'not-bundle' })

  await ready()
  fixture.respond = (_url, init) => {
    const body = JSON.parse(init.body)
    if (body.method === 'pluginManager/registries') fixture.scopeAllowed = false
    return defaultResponse(body)
  }
  assert.equal((await post('pluginManager/updateBundle', update)).status, 403)
  assert.match(fixture.traffic.at(-1).url, /pluginManager\/registries$/)
  fixture.scopeAllowed = true
  fixture.respond = (_url, init) => defaultResponse(JSON.parse(init.body))
  await ready()
  fixture.respond = (_url, init) => {
    const body = JSON.parse(init.body)
    return body.method === 'pluginManager/updateBundle' ? reply(body, {}, 'wrong-rpc') : defaultResponse(body)
  }
  assert.equal((await (await post('pluginManager/updateBundle', update)).json()).result.ok, false)
  assert.equal((await value('pluginManager/listBundles')).find(bundle => bundle.name === approvedBundle).update, undefined)
  assert.equal((await post('pluginManager/listVersions', versions)).status, 403)
})

test('Personal official catalog can install only its first-time exact registry target', async t => {
  const { state, post, value } = await personalPluginFixture(t)
  const name = '@deepseek-ai/dsh-subagent-codex'
  const version = '0.2.2-rc.3'
  const spec = `${name}@${version}`
  const catalog = { name, official: true, optional: false, availability: 'missing', installed: false,
    installTarget: { spec, version }, rows: [] }
  const bundleList = state['pluginManager/listBundles']
  bundleList.push(catalog, { ...catalog, name: '@deepseek-ai/dsh-local', installTarget: { spec: 'link:D:/private/local', version } },
    { ...catalog, name: '@fixture/third-party', official: false, installTarget: { spec: `@fixture/third-party@${version}`, version } })
  const method = 'pluginManager/installBundle'
  const args = { spec, options: { requestId: updateRequestId, registry: null, saveExact: true, enabled: true } }
  await value('pluginInventory/list')
  assert.equal((await post(method, args)).status, 403)
  const rows = await value('pluginManager/listBundles')
  assert.deepEqual(rows.filter(row => row.installTarget).map(row => row.installTarget), [{ spec, version }])
  assert.equal(rows.find(row => row.name === name).readOnlyReason, undefined)
  assert.deepEqual(await value('pluginManager/registries'), state['pluginManager/registries'])
  for (const candidate of [
    { ...args, spec: `${name}@latest` }, { ...args, spec: `${name}@0.2.3` }, { ...args, spec: 'link:D:/private/local' },
    { ...args, spec: 'https://example.test/package.tgz' }, { ...args, spec: `@fixture/third-party@${version}` },
    { ...args, options: { ...args.options, registry: 'https://example.test/' } },
    { ...args, options: { ...args.options, saveExact: false } },
    { ...args, options: { ...args.options, approvedBuilds: ['@fixture/bad'] } },
  ]) assert.equal((await post(method, candidate)).status, 403)
  fixture.allowRequest = request => request.headers.get('x-frame-fixture') !== 'unowned'
  assert.equal((await post(method, args, { headers: {
    origin: app, 'content-type': 'application/json', 'x-frame-fixture': 'unowned',
  } })).status, 403)
  fixture.scopeAllowed = false
  assert.equal((await post(method, args)).status, 403)
  fixture.scopeAllowed = true
  state[method] = { changed: true, application: 'restart-required', stage: 'enable', target: name,
    bundle: name, version, enabled: true, restartReason: 'no-hmr', packageResult: { logPath: 'D:/private/log' } }
  assert.deepEqual(await value(method, args), { changed: true, application: 'restart-required', stage: 'enable',
    target: name, bundle: name, version, enabled: true, restartReason: 'no-hmr' })
  assert.deepEqual(JSON.parse(fixture.traffic.at(-1).init.body).payload.args, {
    spec, options: { registry: npmRegistry, saveExact: true, enabled: true, expected: { name, version } },
  })
  assert.equal((await post(method, args)).status, 403)
  catalog.installed = true
  await value('pluginManager/listBundles')
  assert.equal((await post(method, args)).status, 403)
})

test('malformed official install results fence both first-time install and existing update', async t => {
  const { state, post, value, versions, ready } = await personalPluginFixture(t)
  const name = '@deepseek-ai/dsh-fixture'
  const version = '0.2.2-rc.3'
  const spec = `${name}@${version}`
  state['pluginManager/listBundles'].push({ name, official: true, optional: true, availability: 'missing', installed: false,
    installTarget: { spec, version }, rows: [] })
  await ready()
  const method = 'pluginManager/installBundle'
  const args = { spec, options: { requestId: updateRequestId, registry: npmRegistry, saveExact: true, enabled: false } }
  state[method] = { changed: true, application: 'applied', stage: 'enable', target: name, bundle: name, version: '0.2.3' }
  assert.equal((await (await post(method, args)).json()).result.ok, false)
  assert.equal((await value('pluginManager/listBundles')).some(row => row.installTarget || row.update), false)
  assert.equal((await post(method, args)).status, 403)
  assert.equal((await post('pluginManager/listVersions', versions)).status, 403)
})

test('both Account modes forward one revision-fenced appearance preference and no other Settings mutation', async t => {
  for (const accountSettings of [false, true]) {
    await t.test(accountSettings ? 'Personal' : 'Server', async t => {
      const { pending, owner } = setup(t, { account: true, accountSettings })
      const host = await pending
      const theme = { ns: 'ui-theme', revision: 4, value: { preference: 'dark', fontSize: 14, codeFontFamily: 'Cascadia Code' },
        schema: {}, secrets: [] }
      const privateTheme = { ...theme, path: 'D:/private/config', arbitrary: 'hidden',
        value: { ...theme.value, path: 'D:/private/config' }, base: { private: true },
        user: { private: true }, secrets: [{ path: ['private'], set: true }] }
      const foreign = { ns: 'credentials', revision: 9, value: { key: '[REDACTED]' } }
      const response = (value, rpcId = 'official', result = { ok: true, value }) =>
        Response.json({ type: 'server-response', rpcId, result })
      const args = { ns: 'ui-theme', ops: [{ op: 'set', path: ['preference'], value: 'dark' }], expectedRevision: 3 }
      const body = { type: 'client-request', rpcId: 'official', method: 'settings/mutate', payload: { args } }
      const forward = (route, envelope, method = 'POST', origin = app) => host.forward(new Request(app + '/api/' + route, {
        method, headers: { origin, 'content-type': 'application/json', authorization: 'Bearer private' },
        ...(method === 'GET' ? {} : { body: JSON.stringify(envelope) }),
      }))
      fixture.respond = () => response(privateTheme)
      for (const value of ['light', 'dark', 'system']) {
        const valid = { ...body, payload: { args: { ...args, ops: [{ ...args.ops[0], value }] } } }
        const result = await forward('settings/mutate', valid)
        assert.equal(result.status, 200)
        assert.deepEqual((await result.json()).result.value, theme)
        const forwarded = fixture.traffic.at(-1)
        assert.deepEqual(JSON.parse(forwarded.init.body), valid)
        assert.equal(forwarded.init.headers.get('authorization'), null)
      }
      const count = fixture.traffic.length
      const entry = args.ops[0]
      for (const next of [
        { ...args, ns: 'providers' }, { ...args, ops: [] }, { ...args, ops: [entry, entry] },
        { ...args, ops: [{ ...entry, path: ['fontSize'] }] },
        { ...args, ops: [{ ...entry, path: 'preference' }] },
        { ...args, ops: [{ ...entry, path: ['preference', 'nested'] }] },
        { ...args, ops: [{ ...entry, op: 'unset' }] },
        { ...args, ops: [{ ...entry, value: 'Dark' }] },
        { ...args, ops: [{ ...entry, value: ['dark'] }] },
        { ...args, ops: [{ ...entry, extra: true }] },
        { ...args, expectedRevision: undefined }, { ...args, expectedRevision: -1 },
        { ...args, expectedRevision: '3' }, { ...args, expectedRevision: 3.5 },
        { ...args, expectedRevision: Number.MAX_SAFE_INTEGER + 1 }, { ...args, extra: true },
      ]) assert.equal((await forward('settings/mutate', { ...body, payload: { args: next } })).status, 403)
      for (const [route, envelope, method, origin] of [
        ['settings/mutate', { ...body, extra: true }],
        ['settings/mutate', { ...body, method: 'settings/update' }],
        ['settings/mutate', { ...body, payload: { args, extra: true } }],
        ['settings/mutate?other=1', body],
        ['settings/mutate', body, 'PUT'],
        ['settings/mutate', body, 'GET'],
        ['settings/mutate', body, 'POST', 'https://foreign.test'],
        ['settings/update', { ...body, method: 'settings/update' }],
        ['settings/replace', { ...body, method: 'settings/replace' }],
      ]) assert.equal((await forward(route, envelope, method, origin)).status, 403)
      assert.equal(fixture.traffic.length, count)

      fixture.respond = () => response(foreign)
      assert.equal((await forward('settings/mutate', body)).status, 502)
      fixture.respond = () => response(theme, 'other')
      assert.equal((await forward('settings/mutate', body)).status, 502)
      fixture.respond = () => response(null, 'official', { ok: false, error: {
        code: 'settings/conflict', message: 'private path', data: { secret: 'private' },
      } })
      const refused = await forward('settings/mutate', body)
      const refusal = (await refused.json()).result
      assert.equal(refusal.error.code, 'settings/conflict')
      assert.doesNotMatch(JSON.stringify(refusal), /private|secret/)

      if (!accountSettings) {
        const describe = { ...body, method: 'settings/describe', payload: { args: {} } }
        fixture.respond = () => response({ namespaces: [privateTheme, foreign], hasDocument: true, writable: true })
        const result = await forward('settings/describe', describe)
        assert.deepEqual((await result.json()).result.value, { namespaces: [theme], hasDocument: false, writable: false })
        fixture.respond = () => response({ namespaces: [foreign], hasDocument: true, writable: true })
        assert.equal((await forward('settings/describe', describe)).status, 502)
        fixture.respond = () => response({ namespaces: [privateTheme, privateTheme], hasDocument: true })
        assert.equal((await forward('settings/describe', describe)).status, 502)
        assert.equal((await forward('settings/describe', { ...describe, payload: { args: { ns: 'credentials' } } })).status, 403)
        assert.equal((await forward('llm/listProviders', { ...body, method: 'llm/listProviders' })).status, 403)
      }
      owner.abort()
      assert.equal((await forward('settings/mutate', body)).status, 503)
    })
  }
})


test('only the trusted fixed DeepSeek key reaches the native child environment', async t => {
  const { randomUUID } = await import('node:crypto')
  const value = randomUUID()
  const { pending } = setup(t, { readDeepSeekKey: async () => value })
  const host = await pending
  assert.ok(fixture.command.options.env.DEEPSEEK_API_KEY === value)
  assert.ok(process.env.DEEPSEEK_API_KEY !== value)
  assert.ok(!JSON.stringify(fixture.command.args).includes(value))
  assert.ok(!JSON.stringify(fixture.sent).includes(value))
  assert.ok(!JSON.stringify(fixture.traffic).includes(value))
  assert.deepEqual(fixture.command.options.stdio, ['ignore', 'ignore', 'ignore', 'ipc'])
  assert.equal((await host.forward(new Request(app + '/api/credentials/describe', { method: 'POST' }))).status, 403)
})

test('only the opted-in owned role child can ask main for one bounded handoff by session ID', async t => {
  const requested = []
  const { owner, pending } = setup(t, { resolveRoleHandoff: async (sessionId, signal) => {
    requested.push({ sessionId, signal })
    return 'scene-private'
  } })
  await pending
  const requestId = '36cc3149-4c4a-4108-a45b-0e4a9d6968a4'
  const request = { type: 'tradeloom-scene-handoff', requestId, sessionId: 'fixture-session' }
  assert.equal(fixture.command.options.env.TRADELOOM_SCENE_HANDOFF_PROMPT, '1')
  fixture.child.emit('message', { ...request, sceneId: 'arbitrary-scene' })
  fixture.child.emit('message', { ...request, sessionId: 'not a session ID' })
  assert.equal(requested.length, 0)
  fixture.child.emit('message', request)
  fixture.child.emit('message', request)
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(requested.length, 1)
  assert.equal(requested[0].sessionId, 'fixture-session')
  assert.deepEqual(fixture.sent, [{ type: 'tradeloom-scene-handoff-result', requestId, text: 'scene-private' }])
  owner.abort()
  fixture.child.emit('message', request)
  assert.equal(requested.length, 1)
  assert.equal(requested[0].signal.aborted, true)
})

test('account scheduler catalog is read-only and rechecks authority', async t => {
  const { state, post } = await personalPluginFixture(t)
  state['schedule/catalog'] = { tasks: [] }
  assert.equal((await post('schedule/catalog')).status, 200)
  assert.equal((await post('schedule/catalog', { extra: 1 })).status, 403)
  assert.equal((await post('schedule/deleteInactive')).status, 403)
  fixture.scopeAllowed = false
  try { assert.equal((await post('schedule/catalog')).status, 403) }
  finally { fixture.scopeAllowed = true }
})
