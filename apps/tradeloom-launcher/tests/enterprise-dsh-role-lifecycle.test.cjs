const assert = require('node:assert/strict')
const { test } = require('node:test')
const { EventEmitter } = require('node:events')
const { mkdtempSync, realpathSync, rmSync } = require('node:fs')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { pathToFileURL } = require('node:url')
const { setTimeout: delay } = require('node:timers/promises')
const { openEnterpriseWorkbench } = require('../enterprise-dsh/host.cjs')
const { createAssistantProvider } = require('../enterprise-dsh/assistant-provider.cjs')
const { createRoleGrantTransport } = require('../enterprise-dsh/native-host-origin-grant.cjs')
const dot = require('../enterprise-dsh/dot.cjs')

const origin = 'https://workbench.fixture.test'
const revision = 'a'.repeat(64)
const policy = {
  role: 'owner', authentication: { email_verified: true }, ui_revision: revision,
  configuration_conflict: false,
  capabilities: { local_workbench: true, owner_tools: true, business_data: true, order_followup: true, customer_insights: true },
  workbench: { personal: ['records', 'customers', 'products', 'orders', 'deliveries', 'workflows'] },
}

// Real main-window IPC, guest, provider and grant transport. Only Electron,
// the enterprise responses and the original DSH child are simulated.
class Contents extends EventEmitter {
  mainFrame = { url: '' }
  ipc = Object.assign(new EventEmitter(), {
    handlers: new Map(), handle: (name, handler) => this.ipc.handlers.set(name, handler),
  })
  setWindowOpenHandler() {}
  focus() { this.focused = true }
  isDestroyed() { return !!this.closed }
  close() { this.closed = true; this.emit('destroyed') }
  getURL() { return this.mainFrame.url }
  send(...args) { this.emit('sent', ...args) }
  invoke(name, ...args) {
    return this.ipc.handlers.get(name)({ sender: this, senderFrame: this.mainFrame }, ...args)
  }
  async loadURL(url) {
    this.mainFrame.url = url
    this.descriptor = await this.invoke('dsh-desktop:native-surface-descriptor')
    await this.invoke('dsh-desktop:native-surface-mounted', this.descriptor)
  }
}
class Window extends EventEmitter {
  webContents = new Contents()
  views = new Set()
  contentView = { addChildView: view => this.views.add(view), removeChildView: view => this.views.delete(view) }
  async loadFile(file, { query }) {
    const url = pathToFileURL(file)
    if (query) url.search = new URLSearchParams(query)
    this.webContents.mainFrame.url = url.href
  }
  getContentBounds() { return { width: 1200, height: 800 } }
  isDestroyed() { return !!this.closed }
  destroy() { this.closed = true; this.emit('closed') }
  show() {}
  focus() { this.emit('focus') }
  isMinimized() { return false }
}
class View {
  static nextId = 1
  webContents = Object.assign(new Contents(), { id: View.nextId++ })
  setVisible(value) { this.visible = value }
  setBounds() {}
}
function partition() {
  return Object.assign(new EventEmitter(), {
    protocol: { handle() {}, unhandle() {} },
    webRequest: { onBeforeRequest() {}, onBeforeSendHeaders() {} },
    setPermissionRequestHandler() {}, setPermissionCheckHandler() {}, async closeAllConnections() {},
  })
}
async function until(predicate) {
  for (let i = 0; i < 200; ++i) {
    if (predicate()) return
    await delay(5)
  }
  assert.fail('Expected workbench state did not arrive')
}
async function desktop(t) {
  const root = realpathSync.native(mkdtempSync(path.join(tmpdir(), 'tl-role-lifecycle-')))
  const state = { hosts: [], messages: [], prompts: [], reads: [], scope: 'b'.repeat(64), binding: '1', memories: 0 }
  t.mock.method(dot, 'startDot', options => { state.poll = options })
  const session = { async fetch(url, init) {
    assert.equal(new URL(url).origin, origin)
    assert.equal(init.redirect, 'error')
    if (url.endsWith('/capabilities/?ui=1')) return Response.json(policy)
    if (url.endsWith('/assistant-scope/')) return Response.json({ revision, scope: state.scope })
    if (url.endsWith('/assistant/dot/')) {
      if (!init.body) return Response.json({ enabled: true, token: 'e'.repeat(64) })
      const body = Object.fromEntries(new URLSearchParams(init.body))
      if (body.action === 'claim') return Response.json({ job: state.job })
      state.ack = body
      return Response.json({ ok: true })
    }
    assert.equal(new URL(url).pathname, '/enterprise/workbench/assistant/records/')
    assert.equal(init.headers.get('X-TradeLoom-Revision'), revision)
    const query = Object.fromEntries(new URL(url).searchParams)
    state.reads.push(query)
    await state.hold?.promise
    return Response.json({ ok: true, kind: query.kind, items: ['fixture'] })
  } }
  const nativeAssistant = createAssistantProvider({
    origin, session, runtime: { root }, profileBase: path.join(root, 'profiles'), ownsSession: () => true,
    resolveMemoryScope: async () => { state.memories++; return null },
    async launchHost(options) {
      const { enterpriseRole: role, authorizeRequest, authorizeGuest } = options
      const child = new AbortController()
      const grants = createRoleGrantTransport({
        connected: true, send({ requestId, request }) {
          state.lastSource = request.source
          grants.accept({ requestId, grant: {
            token: String(requestId).padStart(43, 'A'), hostEpoch: 'fixture', expiresAt: Date.now() + 10000,
          } })
        },
      }, child.signal, authorizeGuest)
      state.hosts.push(options)
      return {
        signal: child.signal, stop() { child.abort() }, invalidateGrants: grants.invalidate, issueSceneMemoryOriginGrant: grants.issue,
        async resolveRoleBinding(target) {
          assert.equal(target.roleId, role)
          return { ...target, workspaceId: 'workspace', bindingRevision: state.binding, sessionId: 'session-' + role }
        },
        async forward(request) {
          const proof = await grants.authorize(request, 'session/prompt', () => authorizeRequest(request))
          assert.ok(proof?.isCurrent())
          const body = JSON.parse(proof.bytes)
          state.prompts.push(body.payload.args.request)
          return Response.json({ type: 'server-response', rpcId: body.rpcId, result: { ok: true, value: { accepted: true } } })
        },
      }
    },
  })
  const windows = []
  class Workbench extends Window {
    constructor() { super(); windows.push(this) }
  }
  const win = await openEnterpriseWorkbench({ BrowserWindow: Workbench, WebContentsView: View,
    origin, session, mode: 'personal', nativeAssistant, sessionFromPartition: partition })
  t.after(() => { win.destroy(); rmSync(root, { recursive: true, force: true }) })
  const main = win.webContents
  const emit = (action, ...args) => main.ipc.emit('enterprise-dsh:' + action, { senderFrame: main.mainFrame }, ...args)
  main.on('sent', (...message) => state.messages.push(message))
  const visible = () => [...win.views].find(view => view.visible)?.webContents
  return Object.assign(state, {
    shell: main, windows,
    seats: main.invoke('enterprise-dsh:scenes').assistantSeats,
    activate: id => emit('active-local-scene', id),
    place: (id, generation) => emit('place', [id, [0, 0, 420, 360], generation]),
    leave: (id, generation) => emit('remove', id, 'scene-change', generation),
    visible, ready: () => until(visible).catch(error => {
      t.diagnostic(JSON.stringify({ messages: state.messages, opens: state.hosts.length }))
      throw error
    }),
  })
}

test('Mail reaches only the authorized local shell even when the system notification fails', async t => {
  const d = await desktop(t)
  const channel = 'enterprise-dsh:dot-mail'
  const mail = () => d.messages.filter(([name]) => name === channel)
  const text = 'watch@example.invalid · RFQ <img> · Review quantities.'
  const id = '1'.repeat(32)
  d.job = { id, mail_id: id, kind: 'mail', role: 'center', text }
  await dot.tick({ ...d.poll, notify: () => false })
  assert.equal(d.ack.status, 'not_sent')
  assert.deepEqual(mail(), [[channel, id, text]])
  d.job = { ...d.job, id: '2'.repeat(32) }
  await dot.tick({ ...d.poll, notify: () => true })
  assert.equal(d.ack.status, 'notified')
  assert.equal(d.ack.id, d.job.id)
  assert.equal(mail().at(-1)[1], id)
  assert.equal(mail().length, 1)
  const sent = mail().length
  d.job = { ...d.job, id: '3'.repeat(32), mail_id: '3'.repeat(32) }
  await dot.tick({ ...d.poll, authorize: async () => false })
  d.shell.mainFrame.url = 'https://other.invalid/'
  await dot.tick({ ...d.poll, notify: () => true })
  assert.equal(mail().length, sent)
  assert.equal(d.hosts.length + d.prompts.length + d.reads.length, 0)
})

test('Customers can query through the visible shared Product guest without recalling Product handoff notes', async t => {
  const d = await desktop(t)
  const id = d.seats.find(seat => seat.id === 'customers/native-chat').sharedSurfaceId
  assert.equal(id, 'products/native-chat')
  d.activate('customers')
  d.place(id, 1)
  await d.ready()
  const { sessionId } = d.visible().descriptor
  const host = d.hosts[0]
  const read = (kind, session = sessionId) => host.readRecords(session, { kind }, host.signal)
  assert.equal(await read('source'), null)
  assert.equal(await read('customer', 'session-center'), null)
  assert.equal(JSON.parse(await read('customer'))?.kind, 'customer')
  assert.equal(await host.resolveRoleHandoff(sessionId, host.signal), null)
  assert.equal(d.memories, 0)
  d.activate('order-production')
  assert.equal(await read('customer'), null)
  d.leave(id, 1)
  d.activate('products')
  d.place(id, 2)
  await d.ready()
  assert.equal(d.hosts.length, 1)
  assert.equal(JSON.parse(await read('sku')).kind, 'sku')
  assert.deepEqual(d.reads, [{ kind: 'customer' }, { kind: 'sku' }])
})

test('failed resume reports the current generation so Refresh can reopen the assistant', async t => {
  const d = await desktop(t)
  const id = 'user-profile/native-chat'
  d.activate('user-profile')
  d.place(id, 1)
  await d.ready()
  const original = d.visible()
  d.activate('center')
  d.leave(id, 1)
  d.binding = '2'
  d.activate('user-profile')
  d.place(id, 2)
  await until(() => original.isDestroyed())
  assert.equal(d.visible(), undefined)
  assert.deepEqual(d.messages.filter(([name]) => name === 'enterprise-dsh:panel-unavailable'),
    [['enterprise-dsh:panel-unavailable', id, 2]])
  d.place(id, 2)
  await d.ready()
  assert.notEqual(d.visible(), original)
  assert.equal(d.visible().descriptor.bindingRevision, '2')
})

test('a pending workbook result from before suspension cannot return after reactivation', async t => {
  const d = await desktop(t)
  const id = 'user-profile/native-chat'
  d.activate('user-profile')
  d.place(id, 1)
  await d.ready()
  const guest = d.visible()
  const host = d.hosts[0]
  const read = () => host.readRecords(guest.descriptor.sessionId, { kind: 'source' }, host.signal)
  d.hold = Promise.withResolvers()
  const pending = read()
  await until(() => d.reads.length === 1)
  d.activate('center')
  d.leave(id, 1)
  assert.equal(await read(), null)
  d.activate('user-profile')
  d.place(id, 2)
  await d.ready()
  assert.equal(d.visible(), guest)
  d.hold.resolve()
  assert.equal(await pending, null)
  assert.deepEqual(JSON.parse(await read()).items, ['fixture'])
})

test('first open from Overview and from the workbook seat binds the same profile, with fresh model grants', async t => {
  const d = await desktop(t)
  const optional = 'center/assistant-user-profile'
  const fixed = 'user-profile/native-chat'
  d.activate('center')
  d.place(optional, 1)
  await d.ready()
  const original = d.visible()
  const issue = (guest, method, args) => guest.invoke('dsh-desktop:scene-memory-origin-grant', {
    endpoint: method, httpMethod: 'POST', bodyBytes: Buffer.from(JSON.stringify({
      type: 'client-request', rpcId: 'model-check', method, payload: { args },
    })),
  })
  assert.equal(original.descriptor.roleId, 'user-profile')
  const { sessionId } = original.descriptor
  await issue(original, 'session/modelCatalog', {})
  assert.equal(d.lastSource.sessionId, sessionId)
  await assert.rejects(issue(original, 'session/modelCatalog', { request: {} }))
  await assert.rejects(issue(original, 'session/selectModel', { request: { sessionId: 'session-center' } }))
  d.activate('user-profile')
  d.leave(optional, 1)
  d.place(fixed, 2)
  await d.ready()
  await assert.rejects(issue(original, 'session/modelCatalog', {}))
  assert.equal(d.hosts[0].profileRoot, d.hosts[1].profileRoot)
  assert.equal(d.visible().descriptor.sessionId, sessionId)
  await issue(d.visible(), 'session/selectModel', { request: { sessionId, provider: 'fixture', model: 'sample' } })
  assert.equal(d.lastSource.sceneId, 'user-profile')
  assert.equal(d.lastSource.guestId, d.visible().id)
  d.scope = 'c'.repeat(64)
  const current = d.hosts[1]
  assert.equal(await current.readRecords(sessionId, { kind: 'source' }, current.signal), null)
  assert.equal(d.reads.length, 0)
})

test('daily claims queue only to the verified role, including a parked workbook. Mail stays local', async t => {
  const d = await desktop(t)
  const id = 'user-profile/native-chat'
  d.activate('user-profile')
  d.place(id, 1)
  await d.ready()
  const original = d.visible()
  d.activate('center')
  d.leave(id, 1)
  let seq = 0
  async function claim(kind, role) {
    const id = String(++seq).padStart(32, '0')
    d.job = { id, kind, role, text: 'Synthetic ' + role }
    await dot.tick({ ...d.poll, notify: text => text === 'Synthetic center' })
    assert.equal(d.ack.id, id)
    return d.ack.status
  }
  for (const role of ['user-profile', 'center', 'product', 'order-production', 'delivery']) {
    assert.equal(await claim('daily', role), 'queued')
    assert.equal(d.visible(), undefined)
    const prompt = d.prompts.at(-1)
    assert.equal(prompt.sessionId, 'session-' + role)
    assert.equal(d.lastSource.sessionId, prompt.sessionId)
    assert.deepEqual(prompt.content, [{ type: 'text', text: d.job.text }])
    if (role === 'user-profile') assert.equal(d.lastSource.guestId, original.id)
  }
  assert.equal(await claim('mail', 'center'), 'notified')
  d.binding = '2'
  assert.equal(await claim('daily', 'user-profile'), 'not_sent')
  assert.equal(d.prompts.length, 5)
  assert.equal(d.messages.filter(([name]) => name === 'enterprise-dsh:dot-mail').length, 1)
  assert.equal(d.hosts.length, 5)
})

async function workbookTabs(d, scene = 'user-profile') {
  const { readFileSync } = require('node:fs')
  const { runInNewContext } = require('node:vm')
  const noop = () => {}
  class Node {
    constructor(tag, cls, textContent) {
      Object.assign(this, { tag, cls, textContent, dataset: {}, style: {}, children: [], isConnected: true })
    }
    append(...nodes) { this.children.push(...nodes); for (const node of nodes) node.parentElement = this }
    replaceChildren(...nodes) { this.children = []; this.append(...nodes) }
    remove() { this.parentElement.children = this.parentElement.children.filter(n => n !== this) }
    after(node) { this.parentElement.append(node) }
    querySelector(q) {
      return this.children.find(n => n.tag === q || '.' + n.cls === q || (q.includes('aria-selected') && n.selected))
        || this.children.map(n => n.querySelector(q)).find(Boolean)
    }
    addEventListener(k, fn) { this[k] = fn }
    #attributes = new Map()
    getAttribute(k) { return this.#attributes.get(k) ?? null }
    setAttribute(k, v) { this.#attributes.set(k, String(v)) }
    removeAttribute(k) { this.#attributes.delete(k) }
    get role() { return this.getAttribute('role') }
    get selected() { return this.getAttribute('aria-selected') === 'true' }
    closest() {}
    focus() {}
    getBoundingClientRect() { return { left: 0, top: 0, right: 420, bottom: 360, width: 420, height: 360 } }
    classList = { contains: () => false }
  }
  const el = (...args) => new Node(...args)
  const events = { addEventListener: noop, removeEventListener: noop }
  const doc = { ...events, body: el('body'), getElementById: noop, querySelector: noop, querySelectorAll: () => [] }
  const emit = (action, ...args) => d.shell.ipc.emit('enterprise-dsh:' + action, { senderFrame: d.shell.mainFrame }, ...args)
  const listen = channel => handler => {
    const receive = (name, ...args) => { if (name === 'enterprise-dsh:' + channel) handler(...args) }
    d.shell.on('sent', receive)
    return () => d.shell.off('sent', receive)
  }
  const bridge = {
    placePanel: (...args) => emit('place', args), removePanel: (...args) => emit('remove', ...args),
    closeAssistantTab: id => emit('close-assistant-tab', id),
    assistantPlacement: (...args) => d.shell.invoke('enterprise-dsh:assistant-placement', ...args),
    onPanelUnavailable: listen('panel-unavailable'), onAssistantPlacement: listen('assistant-placement'),
  }
  const window = { ...events, enterpriseWorkbench: bridge,
    sourcePanelInteractions: { dismissMenu: menu => menu.remove(), adoptMenu: noop } }
  class Observer { observe() {} disconnect() {} }
  let slow
  const context = { window, document: doc, el, MutationObserver: Observer, ResizeObserver: Observer,
    getComputedStyle: () => ({ display: 'block' }), requestAnimationFrame: fn => setImmediate(fn),
    cancelAnimationFrame: clearImmediate, setTimeout(fn, ms) { if (ms === 2200) slow = fn }, clearTimeout: noop }
  for (const file of ['panel-renderers.js', 'assistant-tabs.js']) {
    runInNewContext(readFileSync(path.join(__dirname, '../enterprise-dsh', file), 'utf8'), context)
  }
  d.activate(scene)
  const seats = (await d.seats).filter(seat => seat.sceneId === scene)
  const fixedAssistant = seats.find(seat => seat.fixed)
  const optionalAssistants = seats.filter(seat => !seat.fixed)
  const viewport = el('section'), header = el('header', 'panel-header'), content = el('div')
  header.append(el('span', 'panel-title', fixedAssistant.label), el('div', 'panel-controls'))
  viewport.append(header, content)
  const dispose = window.enterprisePanelRenderers['enterprise-assistant-tabs']({ fixedAssistant, optionalAssistants }, content)
  const click = node => node.click({ stopPropagation: noop })
  return {
    dispose,
    afterSlow: () => slow(),
    title: header.querySelector('.panel-title'),
    selectedTab: () => viewport.querySelector('.business-assistant-tabs').querySelector('[aria-selected="true"]'),
    status: () => content.querySelector('.reserved-copy'),
    popout: () => header.querySelector('.icon-control'),
    product() {
      window.enterpriseAssistantTabs.open(viewport)
      click(doc.body.children[0].children.find(node => node.textContent === '商品助手'))
    },
    workbook: () => click(viewport.querySelector('.business-assistant-tabs').children[0]),
    optional: () => click(viewport.querySelector('.business-assistant-tabs-scroll').children[0].querySelector('button')),
    close: () => click(viewport.querySelector('.business-assistant-tab-close')),
  }
}

test('a popped-out Product seat can be reached again from the Products scene', async t => {
  const d = await desktop(t)
  const seat = 'user-profile/assistant-product'
  d.activate('user-profile')
  d.place(seat, 1)
  await d.ready()
  const guest = d.visible()
  const action = 'enterprise-dsh:assistant-placement'
  assert.equal(await d.shell.invoke(action, seat, 'open'), 'popped-out')
  guest.focused = false
  d.leave(seat, 1)
  d.activate('products')
  d.place('products/native-chat', 2)
  await until(() => guest.focused)
  assert.equal(await d.shell.invoke(action, 'products/native-chat', 'status'), 'owned-elsewhere')
  assert.equal(d.hosts.length, 1)
})

for (const childFirst of [false, true]) {
  test('only one workbook guest across scene windows; reconnect on release, child first=' + childFirst, async t => {
    const d = await desktop(t)
    assert.equal(await d.shell.invoke('enterprise-dsh:detach', 'user-profile'), true)
    const child = d.windows.at(-1)
    const detached = {
      shell: child.webContents,
      seats: child.webContents.invoke('enterprise-dsh:scenes').assistantSeats,
      activate: id => child.webContents.ipc.emit('enterprise-dsh:active-local-scene',
        { senderFrame: child.webContents.mainFrame }, id),
    }
    const [first, second] = childFirst ? [detached, d] : [d, detached]
    const owner = await workbookTabs(first)
    await until(() => d.hosts.length === 1 && owner.status().textContent === '')
    const waiting = await workbookTabs(second)
    await until(() => waiting.status().textContent.includes('自动连接') || waiting.status().textContent.includes('暂不可用'))
    assert.match(waiting.status().textContent, childFirst ? /独立场景窗口/ : /主窗口/)
    assert.ok(waiting.popout().disabled)
    assert.equal(d.hosts.length, 1)
    if (childFirst) child.destroy()
    else owner.dispose('discard')
    await until(() => waiting.status().textContent === '' && !waiting.popout().disabled)
    const receiver = childFirst ? d.windows[0] : child
    const [view] = receiver.views
    assert.equal(view.webContents.descriptor.roleId, 'user-profile')
    assert.equal(d.hosts.length, 2)
    waiting.dispose('discard')
  })
}

for (const order of ['before switch', 'after switch', 'return to waiting tab']) {
  test('a detached workbook takes a parked main seat; demand ' + order, async t => {
    const d = await desktop(t)
    const id = 'user-profile/native-chat'
    d.activate('user-profile')
    d.place(id, 1)
    await d.ready()
    const original = d.visible()
    assert.equal(await d.shell.invoke('enterprise-dsh:detach', 'user-profile'), true)
    const child = d.windows.at(-1)
    const shell = child.webContents
    const event = { senderFrame: shell.mainFrame }
    shell.ipc.emit('enterprise-dsh:active-local-scene', event, 'user-profile')
    const request = () => shell.ipc.emit('enterprise-dsh:place', event, [id, [0, 0, 400, 300], 1])
    if (order !== 'after switch') {
      request()
      assert.equal(await shell.invoke('enterprise-dsh:assistant-placement', id, 'status'), 'in-main-window')
      assert.equal(child.views.size, 0)
      assert.equal(d.visible(), original)
    }
    if (order === 'return to waiting tab') shell.ipc.emit('enterprise-dsh:place', event, [id, null, 1, true])
    d.activate('products')
    d.leave(id, 1)
    if (order !== 'before switch') {
      await new Promise(resolve => setImmediate(resolve))
      assert.equal(child.views.size, 0)
      assert.equal(original.isDestroyed(), false)
      request()
    }
    await until(() => [...child.views].some(view => view.visible))
    const [receiver] = child.views
    assert.equal(receiver.webContents.descriptor.roleId, 'user-profile')
    assert.notEqual(receiver.webContents, original)
    assert.ok(original.isDestroyed())
    assert.equal(d.hosts.length, 2)
  })
}

test('a detached workbook that was waiting must re-check its scope on release', async t => {
  const d = await desktop(t)
  const owner = await workbookTabs(d)
  await d.ready()
  assert.equal(await d.shell.invoke('enterprise-dsh:detach', 'user-profile'), true)
  const child = d.windows.at(-1)
  const shell = child.webContents
  const id = 'user-profile/native-chat'
  const event = { senderFrame: shell.mainFrame }
  const failures = []
  shell.on('sent', (name, ...args) => { if (name === 'enterprise-dsh:panel-unavailable') failures.push(args) })
  shell.ipc.emit('enterprise-dsh:active-local-scene', event, 'user-profile')
  for (let n = 1; n <= 3; n++) shell.ipc.emit('enterprise-dsh:place', event, [id, [0, 0, 400, 300], n])
  assert.equal(await shell.invoke('enterprise-dsh:assistant-placement', id, 'status'), 'in-main-window')
  d.scope = ''
  owner.dispose('discard')
  await until(() => failures.length)
  assert.deepEqual(failures, [[id, 3]])
  assert.equal(d.hosts.length, 1)
  assert.equal(child.views.size, 0)
})

test('closing a waiting scene cannot reopen an assistant after its owner releases it', async t => {
  const d = await desktop(t)
  const owner = await workbookTabs(d)
  await d.ready()
  assert.equal(await d.shell.invoke('enterprise-dsh:detach', 'user-profile'), true)
  const child = d.windows.at(-1)
  const shell = child.webContents
  const event = { senderFrame: shell.mainFrame }
  const id = 'user-profile/native-chat'
  shell.ipc.emit('enterprise-dsh:active-local-scene', event, 'user-profile')
  shell.ipc.emit('enterprise-dsh:place', event, [id, [0, 0, 400, 300], 1])
  assert.equal(await shell.invoke('enterprise-dsh:assistant-placement', id, 'status'), 'in-main-window')
  child.destroy()
  owner.dispose('discard')
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(d.hosts.length, 1)
})

test('an ordinary slow assistant still shows the connection hint', async t => {
  const d = await desktop(t)
  const tabs = await workbookTabs(d)
  tabs.afterSlow()
  assert.equal(tabs.status().textContent, '正在连接此场景的助手，可先处理其他业务。')
  await d.ready()
  assert.equal(tabs.status().textContent, '')
  tabs.dispose('discard')
})

for (const fail of [false, true]) {
  test('a reserved Product seat explains its wait until ' + (fail ? 'failure' : 'readiness'), async t => {
    const d = await desktop(t)
    const receiver = 'user-profile/assistant-product'
    d.activate('user-profile')
    d.place(receiver, 1)
    await d.ready()
    const original = d.visible()
    const timers = []
    const schedule = setTimeout
    t.mock.method(global, 'setTimeout', (fn, ms, ...args) => {
      if (ms !== 120000) return schedule(fn, ms, ...args)
      timers.push(fn)
      return { unref() {} }
    })
    d.job = { id: '1'.repeat(32), kind: 'daily', role: 'product', text: 'Synthetic Product request' }
    await dot.tick(d.poll)
    assert.equal(d.ack.status, 'queued')
    assert.equal(timers.length, 1)
    d.activate('products')
    d.leave(receiver, 1)
    const tabs = await workbookTabs(d, 'products')
    await until(() => d.messages.some(([name, id]) =>
      name === 'enterprise-dsh:assistant-placement' && id === 'products/native-chat'))
    const status = tabs.status()
    const waiting = status.textContent
    tabs.afterSlow()
    assert.match(status.textContent, /定时任务.*自动重试/)
    assert.equal(status.textContent, waiting)
    assert.equal(status.role, 'status')
    assert.equal(tabs.popout().disabled, true)
    assert.equal(d.visible(), undefined)
    assert.equal(original.isDestroyed(), false)
    assert.equal(d.hosts.length, 1)
    if (fail) d.scope = 'invalid'
    timers[0]()
    if (fail) {
      await until(() => status.textContent === '助手暂不可用。请刷新面板。')
      assert.equal(d.visible(), undefined)
      assert.equal(tabs.popout().disabled, true)
    } else {
      await d.ready()
      assert.equal(d.visible().descriptor.roleId, 'product')
      assert.equal(status.textContent, '')
      assert.equal(tabs.popout().disabled, false)
    }
    assert.equal(original.isDestroyed(), true)
    assert.deepEqual(d.prompts.map(p => p.sessionId), ['session-product'])
    tabs.dispose('discard')
  })
}

test('a temporary tab switch revalidates the fixed workbook guest without restarting it', async t => {
  const d = await desktop(t)
  const tabs = await workbookTabs(d)
  await d.ready()
  const original = d.visible()
  const catalog = guest => guest.invoke('dsh-desktop:scene-memory-origin-grant', {
    endpoint: 'session/modelCatalog', httpMethod: 'POST', bodyBytes: Buffer.from(JSON.stringify({
      type: 'client-request', rpcId: 'catalog', method: 'session/modelCatalog', payload: { args: {} },
    })),
  })
  const before = await catalog(original)
  const workbook = tabs.selectedTab()
  assert.equal(workbook.role, 'tab')
  assert.equal(workbook.dataset.assistantTabRole, 'user-profile')
  assert.equal(tabs.title.getAttribute('aria-hidden'), 'true')
  const hint = workbook.getAttribute('aria-description')
  assert.match(hint, /确认是否读到单元格/)
  assert.ok(workbook.title.includes(hint))
  tabs.product()
  await d.ready()
  const product = d.visible()
  assert.equal(product.descriptor.roleId, 'product')
  assert.equal(tabs.selectedTab().dataset.assistantTabRole, 'product')
  assert.equal(tabs.selectedTab().getAttribute('aria-description'), null)
  await assert.rejects(catalog(original))
  tabs.close()
  await d.ready()
  assert.equal(d.visible().descriptor.roleId, 'user-profile')
  assert.equal(tabs.selectedTab().getAttribute('aria-description'), hint)
  assert.equal(d.hosts.length, 2)
  assert.equal(d.visible(), original)
  assert.ok(product.isDestroyed())
  assert.notEqual((await catalog(original)).token, before.token)
  tabs.product()
  await d.ready()
  assert.equal(original.isDestroyed(), false)
  tabs.dispose('discard')
  assert.equal(tabs.title.getAttribute('aria-hidden'), null)
  assert.ok(original.isDestroyed())
})

test('returning to the workbook tab refuses a changed binding', async t => {
  const d = await desktop(t)
  const tabs = await workbookTabs(d)
  await d.ready()
  const original = d.visible()
  tabs.product()
  await d.ready()
  d.binding = '2'
  tabs.workbook()
  await until(() => d.messages.some(([name, id]) => name === 'enterprise-dsh:panel-unavailable' && id === 'user-profile/native-chat'))
  assert.ok(original.isDestroyed())
  assert.equal(d.visible(), undefined)
  assert.equal(d.hosts.length, 2)
  tabs.dispose('discard')
})

test('discard still releases the parked assistant if a returning tab never placed its view', async t => {
  const d = await desktop(t)
  const tabs = await workbookTabs(d)
  await d.ready()
  const original = d.visible()
  tabs.product()
  await d.ready()
  assert.equal(original.isDestroyed(), false)
  tabs.workbook()
  tabs.optional()
  tabs.dispose('discard')
  assert.ok(original.isDestroyed())
})
