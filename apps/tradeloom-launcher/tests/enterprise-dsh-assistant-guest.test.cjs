const { test } = require('node:test')
const { EventEmitter } = require('node:events')
const assert = require('node:assert/strict')
const path = require('node:path')
const { attachAssistantGuest } = require('../enterprise-dsh/assistant-guest.cjs')

test('assistant uses a separate ephemeral partition and grants only its exact main frame', t => exerciseGuest(t, true))
test('a matching mount acknowledgement cannot expose a role whose binding was withdrawn', t => exerciseGuest(t, false))

async function exerciseGuest(t, bindingCurrent) {
  const lifetime = new AbortController()
  const host = new AbortController()
  t.after(() => { lifetime.abort(); host.abort() })
  const handlers = new Map()
  const partition = new EventEmitter()
  let protocol, beforeRequest, beforeHeaders, granted, view, failed
  let mounted = 0
  let bindingChecks = 0
  let policy = true
  let holdGrant
  const appURL = 'dsh-app://app/'
  const themeEvents = []
  const themeListeners = new Set()
  const theme = (preference, colorScheme) => ({ preference, colorScheme,
    palette: { panel: colorScheme === 'dark' ? '#17191c' : '#fafafa' },
  })
  let snapshot = theme('dark', 'dark')
  function publishTheme(value) {
    snapshot = value
    for (const listener of themeListeners) listener()
  }
  const frame = () => ({ send: (...args) => themeEvents.push(args) })
  partition.protocol = {
    handle(scheme, handler) { assert.equal(scheme, 'dsh-app'); protocol = handler },
    unhandle(scheme) { assert.equal(scheme, 'dsh-app'); protocol = undefined },
  }
  partition.webRequest = {
    onBeforeRequest(handler) { beforeRequest = handler },
    onBeforeSendHeaders(filter, handler) { beforeHeaders = filter === null ? null : handler },
  }
  partition.setPermissionRequestHandler = () => {}
  partition.setPermissionCheckHandler = handler => assert.equal(handler(), false)
  class View {
    webContents = Object.assign(new EventEmitter(), {
      id: 83, mainFrame: frame(), ipc: { handle: (channel, handler) => handlers.set(channel, handler) },
      isDestroyed() { return this.closed === true },
      setWindowOpenHandler(handler) { assert.deepEqual(handler(), { action: 'deny' }) },
      async loadURL(url) { this.mainFrame.url = url },
      close() { this.closed = true; this.emit('destroyed') },
    })
    constructor(options) {
      assert.equal(options.webPreferences.session, partition)
      assert.equal(options.webPreferences.sandbox, true)
      assert.equal(options.webPreferences.nodeIntegration, false)
      assert.equal(options.webPreferences.contextIsolation, true)
      assert.equal(options.webPreferences.webSecurity, true)
    }
    setVisible(visible) { assert.equal(visible, false) }
  }
  const transport = {
    signal: host.signal,
    boot: () => ({ streamBaseUrl: 'http://127.0.0.1:12345', injections: [] }),
    forward: () => new Response('scoped'),
    webSocketHeaders: () => ({ requestHeaders: { origin: 'http://127.0.0.1:12345' } }),
    async issueSceneMemoryOriginGrant(event, request) {
      assert.deepEqual(Object.keys(request), ['endpoint', 'httpMethod', 'bodyBytes'])
      const seat = granted.authorizeGuest('grant', event)
      await holdGrant?.promise
      return seat
    },
  }
  await attachAssistantGuest({
    WebContentsView: View, signal: lifetime.signal,
    sessionFromPartition(name) {
      assert.match(name, /^tradeloom-enterprise-assistant-[a-f0-9-]+$/)
      return partition
    },
    nativeAssistant: {
      async open(options) {
        granted = options
        assert.equal(options.authorizeRequest(), false)
        return {
          sessionId: 'synthetic-session', bindingRevision: '4', transport,
          frontendRoot: __dirname, preloadPath: path.join(__dirname, 'fixture-preload.cjs'),
          isCurrent: () => policy,
          async verifyWorkflowBinding(valid, signal) {
            if (!policy || !valid() || signal.aborted || options.sceneId !== 'products'
                || options.panelId !== 'native-chat' || options.roleId !== 'product' || options.generation !== 2) return false
            bindingChecks++
            return bindingCurrent
          },
        }
      },
    },
    binding: { sceneId: 'products', panelId: 'native-chat', roleId: 'product', generation: 2 },
    current: () => true, authorize: async () => policy, addView: value => { view = value },
    assistantTheme: {
      getSnapshot: () => snapshot,
      subscribe(listener) {
        themeListeners.add(listener)
        return () => themeListeners.delete(listener)
      },
    },
    bounds: () => ({ width: 640, height: 300 }),
    mounted: () => { mounted++ },
    failed: () => { failed = true; lifetime.abort() },
  })
  const { webContents: guest } = view
  const event = { sender: guest, senderFrame: guest.mainFrame }
  const invoke = (channel, owner = event, ...args) => handlers.get('dsh-desktop:' + channel)(owner, ...args)
  const descriptor = await invoke('native-surface-descriptor')
  assert.equal(descriptor.sessionId, 'synthetic-session')
  assert.equal(descriptor.roleId, 'product')
  assert.equal(mounted, 0)
  const readTheme = owner => handlers.get('source-shell:themeSnapshot')(owner)
  assert.deepEqual(await readTheme(event), theme('dark', 'dark'))
  await assert.rejects(readTheme({ ...event, senderFrame: { url: appURL } }))
  assert.equal(handlers.has('source-shell:themePublish'), false)
  assert.equal(handlers.has('source-shell:themePreference'), false)
  await assert.rejects(invoke('native-surface-mounted', event, { ...descriptor, sessionId: 'foreign' }),
    /Invalid assistant mount acknowledgement/)
  await assert.rejects(invoke('native-surface-descriptor', { ...event, senderFrame: { url: appURL } }))
  await assert.rejects(invoke('boot', { ...event, sender: {} }))
  assert.equal(bindingChecks, 0)
  if (!bindingCurrent) {
    await assert.rejects(invoke('native-surface-mounted', event, { ...descriptor }), /Assistant mount binding unavailable/)
    assert.equal(bindingChecks, 1)
    assert.equal(mounted, 0)
    assert.equal(failed, true)
    assert.equal(guest.isDestroyed(), true)
    assert.equal(protocol, undefined)
    assert.equal(themeListeners.size, 0)
    return
  }
  await invoke('native-surface-mounted', event, { ...descriptor })
  assert.equal(bindingChecks, 1)
  assert.equal(mounted, 1)
  publishTheme(theme('light', 'light'))
  publishTheme(theme('system', 'dark'))
  assert.deepEqual(themeEvents, [
    ['source-shell:theme-event', theme('light', 'light')],
    ['source-shell:theme-event', theme('system', 'dark')],
  ])
  guest.mainFrame = frame()
  publishTheme(theme('system', 'light'))
  assert.equal(themeEvents.length, 2)
  await guest.loadURL(appURL)
  assert.deepEqual(await readTheme({ ...event, senderFrame: guest.mainFrame }), theme('system', 'light'))
  await assert.rejects(readTheme(event))
  guest.mainFrame = event.senderFrame
  assert.equal(await (await protocol(new Request(appURL + 'scoped'))).text(), 'scoped')
  assert.equal((await protocol(new Request('dsh-app://shell/scoped'))).status, 403)
  const requests = [
    [appURL, 'mainFrame', guest.id, false],
    [appURL, 'mainFrame', 99, true],
    [appURL, 'subFrame', guest.id, true],
    ['https://enterprise.invalid/', 'xhr', guest.id, true],
  ]
  for (const [url, resourceType, webContentsId, cancel] of requests) {
    beforeRequest({ url, resourceType, webContentsId }, value => assert.deepEqual(value, { cancel }))
  }
  const socket = { webContentsId: guest.id, frame: guest.mainFrame }
  const websocket = details => new Promise(resolve => beforeHeaders(details, resolve))
  assert.ok((await websocket(socket)).requestHeaders)
  assert.deepEqual(await websocket({ ...socket, frame: { url: appURL } }), { cancel: true })
  const grantRequest = {
    endpoint: 'session/follow', httpMethod: 'POST', bodyBytes: new Uint8Array([1]),
    sceneId: 'center', generation: 7,
  }
  const rejectedFrame = { ...event, senderFrame: { url: appURL } }
  await assert.rejects(invoke('scene-memory-origin-grant', rejectedFrame, grantRequest))
  await assert.rejects(invoke('scene-memory-origin-grant', event, { ...grantRequest, endpoint: 'session/../admin' }))
  const seat = await invoke('scene-memory-origin-grant', event, grantRequest)
  assert.deepEqual(seat, {
    scope: 'role', guestId: 83, generation: 2, sceneId: 'products', panelId: 'native-chat',
    sessionId: 'synthetic-session', bindingRevision: '4',
  })
  const api = new Request(appURL + 'api/session/follow', { method: 'POST' })
  assert.equal(granted.authorizeRequest(api), seat)
  holdGrant = Promise.withResolvers()
  const pending = invoke('scene-memory-origin-grant', event, grantRequest)
  await new Promise(resolve => setImmediate(resolve))
  policy = false
  publishTheme(theme('dark', 'dark'))
  assert.equal(themeEvents.length, 2)
  holdGrant.resolve()
  await assert.rejects(pending)
  assert.equal(granted.authorizeRequest(api), false)
  assert.equal(granted.authorizeRequest(), false)
  await assert.rejects(invoke('boot'))
  assert.deepEqual(await websocket(socket), { cancel: true })
  host.abort()
  assert.equal(failed, true)
  assert.equal(protocol, undefined)
  assert.equal(beforeRequest, null)
  assert.equal(beforeHeaders, null)
  assert.equal(guest.isDestroyed(), true)
  assert.equal(themeListeners.size, 0)
}

test('both queues recheck the role binding after the native grant and before forwarding', async t => {
  const lifetime = new AbortController()
  t.after(() => lifetime.abort())
  const handlers = new Map()
  const noop = () => {}
  let workflow, scheduled, guest, forwards = 0, grants = 0
  let current = true, changeDuringGrant = false
  class View {
    webContents = Object.assign(new EventEmitter(), {
      id: 42, mainFrame: {}, ipc: { handle: (name, handler) => handlers.set(name, handler) },
      setWindowOpenHandler: noop, isDestroyed: () => false, close: noop,
      async loadURL(url) { this.mainFrame.url = url },
    })
    setVisible() {}
  }
  const transport = {
    signal: lifetime.signal,
    async issueSceneMemoryOriginGrant() {
      grants++
      if (changeDuringGrant) current = false
      return { token: 'fixture', expiresAt: Date.now() + 10000 }
    },
    async forward(request) {
      forwards++
      const { rpcId } = await request.json()
      return Response.json({ type: 'server-response', rpcId, result: { ok: true, value: { accepted: true } } })
    },
  }
  await attachAssistantGuest({
    WebContentsView: View, signal: lifetime.signal,
    sessionFromPartition: () => ({
      setPermissionRequestHandler: noop, setPermissionCheckHandler: noop, on: noop,
      protocol: { handle: noop, unhandle: noop },
      webRequest: { onBeforeRequest: noop, onBeforeSendHeaders: noop },
    }),
    nativeAssistant: { open: async () => ({
      sessionId: 'materials', bindingRevision: '1', frontendRoot: __dirname, preloadPath: __filename,
      transport, isCurrent: () => true, verifyWorkflowBinding: async () => current,
    }) },
    binding: { sceneId: 'center', panelId: 'assistant-user-profile', roleId: 'user-profile', generation: 1 },
    current: () => true, authorize: async () => true, addView: view => { guest = view.webContents },
    bounds: () => ({ width: 600, height: 400 }),
    mounted(_settings, start, _navigation, deliver) { workflow = start; scheduled = deliver },
    failed: () => assert.fail('unexpected mount failure'),
  })
  const event = { sender: guest, senderFrame: guest.mainFrame }
  const call = (name, ...args) => handlers.get('dsh-desktop:' + name)(event, ...args)
  await call('native-surface-mounted', await call('native-surface-descriptor'))
  const args = [() => true, lifetime.signal]
  assert.equal(await scheduled('read', 'a'.repeat(32), ...args), 'queued')
  assert.equal(await workflow('read', ...args), true)
  changeDuringGrant = true
  assert.equal(await scheduled('read', 'b'.repeat(32), ...args), 'not_sent')
  current = true
  assert.equal(await workflow('read', ...args), false)
  assert.equal(grants, 4)
  assert.equal(forwards, 2)
})
