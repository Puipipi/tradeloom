const { test } = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { compileFunction, runInNewContext } = require('node:vm')
const { createRequire } = require('node:module')
const { pathToFileURL } = require('node:url')
const { setImmediate: turn } = require('node:timers/promises')
const path = require('node:path')
const fs = require('node:fs')

// Use the real host, guest, prompt, status reader and preload. No Electron,
// browser, live session, clipboard, model, project folder or background polling.
const dir = path.resolve(__dirname, '../enterprise-dsh')
const load = createRequire(path.join(dir, 'host.cjs'))
function isolated(name, overrides, runtime = process) {
  const filename = path.join(dir, name)
  const mod = {}
  compileFunction(fs.readFileSync(filename, 'utf8'),
    ['module', 'require', '__dirname', 'setInterval', 'clearInterval', 'process'], { filename })(
    mod, id => overrides[id] ?? load(id), dir, () => ({ unref() {} }), () => {}, runtime)
  return mod.exports
}
const route = '/enterprise/workbench/panes/workflow-canvas/'
const selection = { id: '12345678-1234-4123-abcd-123456789012', revision: '7' }
const ticketURL = revision => 'https://example.test' + route + '?canvas=' + selection.id + '&ticket=1&revision=' + revision
const event = sender => ({ sender, senderFrame: sender.mainFrame })
const trusted = { isTrusted: true }
const prefix = 'enterprise-dsh:workflow-'
const policy = { ui_revision: 'a'.repeat(64), role: 'owner', authentication: { email_verified: true },
  configuration_conflict: false, workbench: { personal: ['records','workflows'], server: [], agents: [] } }

class Contents extends EventEmitter {
  static next = 0
  id = ++Contents.next
  ipc = Object.assign(new EventEmitter(), { handle(name, handler) { this[name] = handler } })
  mainFrame = { send: (...args) => this.send(...args) }
  focusedFrame = this.mainFrame
  focus() {}
  isFocused() { return true }
  send(...args) { this.emit(...args) }
  setWindowOpenHandler() {}
  getURL() { return this.mainFrame.url }
  async loadURL(url) { this.mainFrame.url = url }
  async executeJavaScript() {}
  isDestroyed() { return !!this.closed }
  close() { this.closed = true }
}
class View {
  webContents = new Contents()
  constructor({ webPreferences }) { this.webContents.session = webPreferences.session }
  setVisible(value) { this.visible = value }
  getVisible() { return this.visible }
  setBounds() {}
}
async function fixture(t, mounted = true, runtime = process) {
  const f = { inputs: [], targets: [], grants: [], forwarded: [], pages: [], events: [], copied: [], urls: [], reads: [],
    ack: Promise.withResolvers(), phase: [], calls: [], rebind: {}, policy }
  class Window extends EventEmitter {
    constructor(options) {
      super()
      if (options.modal) f.preview = this
    }
    isMinimized() { return false }
    isVisible() { return true }
    focus() {}
    webContents = new Contents()
    views = new Set()
    contentView = { addChildView: v => this.views.add(v), removeChildView: v => this.views.delete(v) }
    async loadFile(file) { this.webContents.mainFrame.url = pathToFileURL(file).href }
    getContentBounds() { return { x: 0, y: 0, width: 900, height: 620 } }
    show() {}
    isDestroyed() { return !!this.closed }
    destroy() { this.closed = true; this.emit('closed') }
  }
  const { openEnterpriseWorkbench } = isolated('host.cjs', {
    'node:fs': { existsSync: p => p === path.join(dir, 'renderer/source-entry.html') },
    './dot.cjs': { startDot() {} },
    electron: { app: {}, clipboard: { writeText: text => f.copied.push(text) } },
    './assistant-guest.cjs': isolated('assistant-guest.cjs', {
      'node:fs/promises': { readFile: async () => { throw Error('unavailable') } },
      './assistant-shortcuts.cjs': { attachShortcuts: () => () => {} },
    }),
  }, runtime)
  // Run the provider's real role/seat/revision checks. Only profile I/O and
  // the native process are replaced. No account credentials are needed.
  const { createAssistantProvider } = isolated('assistant-provider.cjs', {
    'node:fs': { lstatSync: () => { throw Error('no profile files') } },
    'node:fs/promises': { lstat: async () => ({ isDirectory: () => true }), mkdir: async () => {}, realpath: async p => p },
    './native-host.cjs': {}, './original-runtime-manifest.cjs': {}, './workbench-memory.cjs': {},
  })
  const origin = 'https://example.test'
  class TicketSession {
    async fetch(url, options) {
      if (url === origin + '/enterprise/capabilities/?ui=1') return Response.json(f.policy)
      if (url === origin + '/enterprise/workbench/assistant-scope/') {
        return Response.json({ scope: 'b'.repeat(64), revision: policy.ui_revision })
      }
      f.urls.push(url)
      f.reads.push([options?.cache, options?.credentials, options?.redirect])
      const response = f.stale ? Response.json({ error: 'stale' }, { status: 409 }) : Response.json({
        title: f.title ?? 'Sample', nodes: [{ title: 'Check', kind: 'review', description: '' }], edges: [],
      })
      // The direct Electron case uses the ordinary blank URL, default type and JSON headers.
      if (f.direct) {
        f.directReads.push([options?.method, response.url, response.type, response.redirected])
        if (f.mime) response.headers.set('content-type', f.mime)
        if (f.finalURL === undefined && !f.redirected) return response
      }
      return Object.defineProperties(response, {
        url: { value: f.finalURL ?? url },
        redirected: { value: f.redirected === true },
      })
    }
  }
  const session = new TicketSession()
  f.directReads = []
  const nativeAssistant = createAssistantProvider({ origin, session, runtime: { root: dir },
    profileBase: path.join(require('node:os').tmpdir(), 'synthetic-ticket-profile'), ownsSession: () => true,
    launchHost: async ({ signal, enterpriseRole, authorizeGuest, authorizeRequest }) => ({
      signal, stop() {},
      async resolveRoleBinding({ sceneId, panelId, roleId, expectedSessionId }) {
        f.targets.push([sceneId, panelId, roleId, enterpriseRole, expectedSessionId])
        return { sceneId, panelId, roleId, workspaceId: 'test', sessionId: 'fixture-center',
          bindingRevision: '1', ...f.rebind }
      },
      async issueSceneMemoryOriginGrant(frame) {
        f.grants.push(authorizeGuest('grant', frame))
        await f.hold?.promise
        return { token: 'fixture', expiresAt: Date.now() + 60000 }
      },
      async forward(request) {
        f.forwarded.push(authorizeRequest(request))
        const envelope = await request.json()
        const args = envelope.payload.args.request
        const reply = (value, rpcId = envelope.rpcId) => Response.json({
          type: 'server-response', rpcId, result: { ok: true, value },
        })
        if (envelope.method === 'session/page') {
          f.pages.push(args.address.sessionId)
          return reply({ records: f.events.map((event, seq) => ({ type: 'event', event: { ...event, seq } })),
            hasMore: false, cursor: f.events.length - 1 })
        }
        f.inputs.push(envelope)
        const result = await f.ack.promise
        if (result === 'fail') throw Error('no acknowledgement')
        return reply({ accepted: result !== 'reject' }, result === 'other' ? 'unrelated' : envelope.rpcId)
      },
    }),
  })
  const win = await openEnterpriseWorkbench({
    mode: 'personal', origin, BrowserWindow: Window, WebContentsView: View,
    session, nativeAssistant, nativeAccount: { ownsSession: () => true },
    sessionFromPartition: () => Object.assign(new EventEmitter(), {
      protocol: { handle() {}, unhandle() {} }, webRequest: { onBeforeRequest() {}, onBeforeSendHeaders() {} },
      setPermissionRequestHandler() {}, setPermissionCheckHandler() {}, async closeAllConnections() {},
    }),
  })
  t.after(() => win.destroy())
  const send = (name, ...args) => win.webContents.ipc.emit('enterprise-dsh:' + name, event(win.webContents), ...args)
  f.scene = id => send('active-local-scene', id)
  f.scene('agent-center')
  send('place', ['agent-center/business-main', [0, 0, 550, 400], 1])
  await turn()
  send('place', ['agent-center/native-chat', [550, 0, 900, 400], 1])
  await turn()
  const guests = [...win.views].map(v => v.webContents)
  const canvas = guests.find(g => g.getURL()?.endsWith(route))
  const chat = guests.find(g => g.getURL()?.startsWith('dsh-app:'))
  assert.ok(canvas && chat, JSON.stringify(guests.map(g => g.getURL())))
  f.canvas = canvas
  f.session = session
  f.chatId = chat.id
  const ask = (name, ...args) => chat.ipc['dsh-desktop:' + name](event(chat), ...args)
  f.descriptor = await ask('native-surface-descriptor')
  if (mounted) await ask('native-surface-mounted', f.descriptor)
  await turn()
  const element = () => ({ hidden: true, textContent: '', addEventListener(n, fn) { this[n] = fn },
    setAttribute(n, v) { this[n] = v }, closest: s => s === '.wf-ticket' ? f.bar : null })
  f.bar = { dataset: {} }
  const elements = {
    'button[data-workflow-start]': f.button = element(), '[data-node-message]': f.notice = element(),
    '[data-workflow-receipt]': f.receipt = element(), '[data-receipt-toggle]': element(),
    '[data-receipt-check]': f.check = element(),
  }
  Object.assign(f.notice, { hidden: false, textContent: '文件关联失败' })
  f.root = { querySelector: key => elements[key], isConnected: true, clientHeight: 400,
    getAttribute: name => name === 'data-revision' ? f.root.dataset.revision : f.busy ? 'true' : null,
    dataset: { canvasId: selection.id, revision: selection.revision } }
  f.invoke = (name, ...args) => canvas.ipc[name](event(canvas), ...args)
  f.loseProgress = () => { canvas.mainFrame.send = () => { throw Error('no progress') } }
  f.notify = (...args) => canvas.send(prefix + 'sending', ...args)
  f.revise = revision => {
    const oldValue = f.root.dataset.revision
    f.root.dataset.revision = revision
    f.mutate([{ attributeName: 'data-revision', oldValue }])
  }
  canvas.on(prefix + 'sending', (...args) => f.phase.push(args))
  const ipcRenderer = {
    invoke: (name, ...args) => { f.calls.push([name, ...args]); return f.invoke(name, ...args) },
    send: (name, ...args) => canvas.ipc.emit(name, event(canvas), ...args),
    on: (name, fn) => canvas.on(name, (...args) => fn({}, ...args)),
  }
  const preload = fs.readFileSync(path.join(dir, 'workflow-start-preload.cjs'), 'utf8')
  runInNewContext(preload, {
    process: { isMainFrame: true, argv: [] }, location: { pathname: route }, require: () => ({ ipcRenderer }),
    MutationObserver: class { constructor(fn) { f.mutate = fn } observe() {} },
    window: { addEventListener(name, fn) { if (name === 'DOMContentLoaded') fn() } },
    document: { querySelector: () => f.root },
  })
  f.open = async () => {
    f.done = f.button.click(trusted)
    await turn()
    const p = f.preview?.webContents
    assert.ok(p && !f.preview.closed, f.receipt.textContent)
    const controls = { '[data-send]': f.send = { ...element(), disabled: true },
      '[data-cancel]': f.cancel = element(), textarea: element(), '[data-preview-message]': element(),
      '[data-original]': element(), '[data-outline]': { append() {} }, '[data-counts]': element() }
    let ready
    const bridge = {
      invoke: name => p.ipc[name](event(p)),
      send: (name, choice) => p.ipc.emit(name, event(p), choice),
    }
    runInNewContext(preload, {
      process: { isMainFrame: true }, location: new URL(p.getURL()), require: () => ({ ipcRenderer: bridge }),
      window: { addEventListener(name, fn) { if (name === 'DOMContentLoaded') ready = fn } },
      document: { ...element(), querySelector: key => controls[key], createElement: () => ({ append() {} }) },
    })
    await ready()
    assert.equal(f.send.disabled, false)
    assert.equal(controls['[data-counts]'].textContent, '1 个节点 · 0 条连线')
    return controls.textarea.value
  }
  f.choose = async choice => {
    if (choice) f.send.click(trusted)
    else f.cancel.click(trusted)
    await turn()
  }
  return f
}

test('X966 confirmed center ticket stays pending until its own ACK and separate readback', async t => {
  const f = await fixture(t)
  assert.equal(f.button.textContent, '预览工单')
  const text = await f.open()
  assert.match(text, /Sample/)
  assert.match(fs.readFileSync(path.join(dir, 'workflow-start-preview.html'), 'utf8'), /工作流 → 中心助手/)
  f.send.click({ isTrusted: false })
  assert.ok(!f.preview.closed)
  assert.deepEqual(f.urls, ['https://example.test' + route + '?canvas=' + selection.id + '&ticket=1&revision=7'])
  assert.deepEqual(f.targets[0], ['agent-center', 'native-chat', 'center', 'center', undefined])
  assert.equal(f.descriptor.roleId, 'center')
  assert.equal(f.button.disabled, true)
  const preview = f.button.textContent
  assert.equal(preview, '处理中…')
  await f.button.click(trusted)
  assert.equal(f.calls.length, 1)
  assert.equal((await f.invoke(prefix + 'start', selection)).status, 'denied')
  assert.equal(f.inputs.length, 0)
  assert.deepEqual(f.phase, [])
  f.hold = Promise.withResolvers()
  await f.choose(true)
  const checking = f.button.textContent
  assert.equal(checking, '处理中…')
  assert.deepEqual(f.urls, [ticketURL('7'), ticketURL('7')])
  assert.deepEqual(f.reads, [['no-store', 'include', 'error'], ['no-store', 'include', 'error']])
  assert.equal(f.inputs.length, 0)
  f.send.click(trusted)
  f.hold.resolve()
  await turn()
  const sending = f.button.textContent
  const receiptBeforeAck = f.receipt.textContent
  assert.equal(f.button.disabled, true)
  assert.ok(f.receipt.hidden)
  assert.equal(f.receipt.textContent, '')
  await f.button.click(trusted)
  assert.equal(f.calls.length, 1)
  assert.ok(f.targets.length >= 3)
  for (const target of f.targets.slice(1)) {
    assert.deepEqual(target, ['agent-center', 'native-chat', 'center', 'center', 'fixture-center'])
  }
  assert.equal(f.grants.length, 1)
  assert.deepEqual(f.grants, f.forwarded)
  assert.deepEqual(f.grants[0], { scope: 'role', guestId: f.chatId, generation: f.descriptor.generation,
    sceneId: 'agent-center', panelId: 'native-chat', sessionId: 'fixture-center', bindingRevision: '1' })
  assert.equal(f.inputs.length, 1)
  const msg = f.inputs[0]
  assert.equal(msg.method, 'session/prompt')
  assert.match(msg.rpcId, /^canvas-/)
  assert.deepEqual(msg.payload.args.request, { mode: 'queue', sessionId: 'fixture-center',
    requestId: msg.rpcId, content: [{ type: 'text', text }] })
  f.ack.resolve('accept')
  await f.done
  assert.equal(f.button.disabled, false)
  assert.equal(f.button.textContent, '预览工单')
  assert.match(f.receipt.textContent, /已排队，尚未确认/)
  assert.equal(f.bar.dataset.receiptState, 'sent')
  assert.equal(f.check.hidden, false)
  assert.deepEqual(f.pages, [])
  const queued = f.receipt.textContent, reset = f.button.textContent, reads = []
  const read = async expected => {
    assert.equal(f.button.disabled, false)
    await f.check.click(trusted)
    reads.push(f.bar.dataset.receiptState)
    assert.equal(f.bar.dataset.receiptState, expected)
    assert.equal(f.pages.at(-1), 'fixture-center')
    assert.equal(f.notice.textContent, '文件关联失败')
    assert.equal(f.notice.hidden, false)
  }
  await read('unknown')
  const start = { type: 'turn/start', data: { turn: 7 } }
  const user = rpcId => ({ type: 'user/message', data: { source: { kind: 'user', rpcId } } })
  const output = { type: 'assistant/message', data: { turn: 7, step: 11,
    message: { content: [{ type: 'text', text: 'sample' }] } } }
  const end = { type: 'turn/end', data: { turn: 7, reason: { kind: 'completed' } } }
  f.events = [start, user('other'), output, end]
  await read('unknown')
  f.events = [start, user(msg.rpcId)]
  await read('unfinished')
  assert.match(f.receipt.textContent, /已收到工单/)
  f.events.push(output)
  await read('unfinished')
  f.events.push(end)
  await read('reply')
  assert.match(f.receipt.textContent, /已回复。交付文件仍需另行核对/)
  assert.equal(f.copied.length, 0)
  assert.equal(f.inputs.length, 1)
  assert.equal(f.pages.length, 5)
  t.diagnostic('X966 ' + JSON.stringify({ preview, checking, sending, receiptBeforeAck, queued, reset, reads,
    notice: f.notice.textContent, prompts: f.inputs.length, session: msg.payload.args.request.sessionId,
    seat: f.targets[0].slice(0, 3), phase: f.phase }))
  assert.equal(sending, '发送中…')
  assert.equal(f.calls[0][2], 1)
  assert.deepEqual(f.phase, [[1]])
})

// Scope the synthetic Electron main-process identity to the isolated host module.
const electronMain = { type: 'browser', versions: { electron: '45.4.1' } }
for (const outcome of ['accept', 'fail']) {
  test('direct Electron JSON with empty URLs reaches the matching queue transport: ' + outcome, async t => {
    const f = await fixture(t, true, electronMain)
    f.direct = true
    assert.equal(f.canvas.session, f.session)
    const text = await f.open()
    await f.choose(true)
    assert.equal(f.inputs.length, 1, 'a direct verified pair must not stop at confirmation')
    assert.deepEqual(f.phase, [[1]])
    assert.deepEqual(f.inputs[0].payload.args.request.content, [{ type: 'text', text }])
    assert.equal(f.receipt.textContent, '')
    assert.ok(f.check.hidden)
    f.ack.resolve(outcome)
    await f.done
    const accepted = outcome === 'accept'
    const count = accepted ? 2 : 3
    assert.deepEqual(f.urls, Array(count).fill(ticketURL('7')))
    assert.deepEqual(f.reads, Array(count).fill(['no-store', 'include', 'error']))
    assert.deepEqual(f.directReads, Array(count).fill(['GET', '', 'default', false]))
    assert.equal(f.inputs.length, 1)
    assert.equal(f.bar.dataset.receiptState, accepted ? 'sent' : 'copied')
    assert.equal(f.check.hidden, !accepted)
    assert.deepEqual(f.copied, accepted ? [] : [text])
  })
}

for (const [reason, change, expected = 'unverified', runtime = electronMain] of [
  ['other session', f => { f.canvas.session = {} }],
  ['wrapped fetch', f => { f.session.fetch = f.session.fetch.bind(f.session) }],
  ['wrong content type', f => { f.mime = 'text/plain' }],
  ['redirect', f => { f.redirected = true; f.finalURL = '' }],
  ['wrong nonempty URL', f => { f.finalURL = ticketURL('8') }],
  ['changed content', f => { f.title = 'Different' }, 'stale'],
  ['stale revision', f => { f.stale = true }, 'stale'],
  ['ordinary Node context', () => {}, 'unverified', process],
]) {
  test('empty ticket URL is no authority for ' + reason, async t => {
    const f = await fixture(t, true, runtime)
    f.direct = true
    await f.open()
    change(f)
    await f.choose(true)
    await f.done
    assert.deepEqual(f.urls, [ticketURL('7'), ticketURL('7')])
    assert.equal(f.bar.dataset.receiptState, expected)
    assert.deepEqual([f.grants, f.phase, f.forwarded, f.inputs, f.copied], [[], [], [], [], []])
    assert.ok(f.check.hidden)
    assert.equal(await f.invoke(prefix + 'receipt', selection), 'unknown')
  })
}

test('X966 workflow route has the stated fixed role only for authorized Personal owners', () => {
  const { projectWorkbench } = load('./projection.cjs')
  const id = 'agent-center/native-chat'
  const projection = projectWorkbench(policy, 'personal')
  assert.deepEqual(projection.assistantSeats.get(id), { id, sceneId: 'agent-center', panelId: 'native-chat',
    roleId: 'center', label: '中心助手', fixed: true })
  assert.equal(projection.routes.get('agent-center/business-main'), route)
  for (const [scope, mode] of [[policy, 'server'], [{ ...policy, role: 'registrar' }, 'personal'],
    [{ ...policy, authentication: { email_verified: false } }, 'personal'],
    [{ ...policy, workbench: { personal: ['records'] } }, 'personal']]) {
    assert.ok(!projectWorkbench(scope, mode)?.assistantSeats.has(id))
  }
})

test('X966 inactive and cancelled starts never forward or fabricate a receipt', async t => {
  const f = await fixture(t)
  await f.button.click({ isTrusted: false })
  f.busy = true
  await f.button.click(trusted)
  f.busy = false
  assert.equal(f.calls.length, 0)
  assert.equal((await f.invoke(prefix + 'start', { ...selection, roleId: 'other' })).status, 'denied')
  assert.equal(f.urls.length, 0)
  await f.open()
  await f.choose(false)
  await f.done
  assert.ok(f.receipt.hidden)
  assert.equal(f.button.textContent, '预览工单')
  await f.open()
  f.scene('center')
  await f.done
  assert.equal(f.preview.closed, true)
  assert.equal(f.button.disabled, false)
  assert.ok(f.receipt.hidden)
  assert.deepEqual([f.phase, f.inputs, f.copied], [[], [], []])
})

test('X966 cancellation preserves an earlier confirmed receipt and never requeues it', async t => {
  const f = await fixture(t)
  await f.open()
  await f.choose(true)
  f.ack.resolve('accept')
  await f.done
  const note = f.receipt.textContent
  await f.open()
  await f.choose(false)
  await f.done
  assert.match(note, /已排队/)
  assert.equal(f.receipt.textContent, note)
  assert.equal(f.check.hidden, false)
  assert.equal(f.inputs.length, 1)
  assert.equal(f.notice.textContent, '文件关联失败')
})

test('X966 a configured but unmounted center cannot yield a queue receipt', async t => {
  const f = await fixture(t, false)
  const text = await f.open()
  await f.choose(true)
  await f.done
  assert.deepEqual([f.phase, f.inputs, f.copied], [[], [], [text]])
  assert.match(f.receipt.textContent, /排队状态未知/)
  assert.ok(f.check.hidden)
})

test('X966 stale saved revision has no preview or dispatch', async t => {
  const f = await fixture(t)
  f.stale = true
  await f.button.click(trusted)
  assert.equal(f.preview, undefined)
  assert.equal(f.bar.dataset.receiptState, 'stale')
  assert.match(f.receipt.textContent, /已更新/)
  assert.equal(f.button.disabled, true)
  await f.button.click(trusted)
  assert.equal(f.preview, undefined)
  assert.deepEqual(f.urls, [ticketURL('7')], 'no retry on the stale revision')
  f.stale = false
  f.revise('8')
  assert.equal(f.button.disabled, false)
  assert.equal(f.receipt.textContent, '')
  await f.open()
  assert.deepEqual(f.urls, [ticketURL('7'), ticketURL('8')])
  await f.choose(false)
  await f.done
  assert.deepEqual([f.phase, f.inputs, f.copied], [[], [], []])
})

test('X966 a revision that becomes stale during preview never reaches the origin grant', async t => {
  const f = await fixture(t)
  await f.open()
  f.stale = true
  await f.choose(true)
  await f.done
  assert.deepEqual(f.urls, [ticketURL('7'), ticketURL('7')])
  assert.equal(f.bar.dataset.receiptState, 'stale')
  assert.equal(f.button.disabled, true)
  assert.ok(f.check.hidden)
  assert.deepEqual([f.grants, f.phase, f.inputs, f.copied], [[], [], [], []])
})

for (const [reason, change] of [
  ['missing final URL', { finalURL: '' }],
  ['different revision URL', { finalURL: ticketURL('8') }],
  ['redirect to the expected URL', { redirected: true }],
]) {
  test('X966 confirmation fails closed for ' + reason, async t => {
    const f = await fixture(t)
    await f.open()
    Object.assign(f, change)
    await f.choose(true)
    await f.done
    assert.deepEqual(f.urls, [ticketURL('7'), ticketURL('7')])
    assert.equal(f.bar.dataset.receiptState, 'unverified')
    assert.match(f.receipt.textContent, /本次未发送/)
    assert.deepEqual([f.grants, f.phase, f.inputs, f.copied], [[], [], [], []])
    assert.ok(f.check.hidden)
    assert.equal(await f.invoke(prefix + 'receipt', selection), 'unknown')
  })
}

test('X966 an unverifiable fallback after transport cannot copy or claim non-delivery', async t => {
  const f = await fixture(t)
  await f.open()
  await f.choose(true)
  assert.equal(f.inputs.length, 1)
  f.finalURL = ticketURL('8')
  f.ack.resolve('fail')
  await f.done
  assert.deepEqual(f.urls, Array(3).fill(ticketURL('7')))
  assert.equal(f.inputs.length, 1)
  assert.deepEqual(f.copied, [])
  assert.equal(f.bar.dataset.receiptState, 'unknown')
  assert.match(f.receipt.textContent, /排队状态未知/)
  assert.doesNotMatch(f.receipt.textContent, /本次未发送|已排队|已复制/)
  assert.ok(f.check.hidden)
  assert.equal(await f.invoke(prefix + 'receipt', selection), 'unknown')
})

for (const changed of [{ roleId: 'product' }, { workspaceId: 'other' }, { bindingRevision: '2' }, { sessionId: 'other' }]) {
  test('X966 changed ' + Object.keys(changed)[0] + ' at grant return prevents forwarding', async t => {
    const f = await fixture(t)
    const text = await f.open()
    f.hold = Promise.withResolvers()
    await f.choose(true)
    f.rebind = changed
    f.hold.resolve()
    await f.done
    assert.ok(f.targets.length >= 3)
    assert.deepEqual([f.phase, f.inputs, f.copied], [[], [], [text]])
    assert.match(f.receipt.textContent, /排队状态未知/)
    assert.ok(f.check.hidden)
    assert.equal(f.button.disabled, false)
  })
}

for (const result of ['fail', 'reject', 'other']) {
  test('X966 no positive receipt for transport outcome ' + result, async t => {
    const f = await fixture(t)
    const text = await f.open()
    await f.choose(true)
    assert.equal(f.inputs.length, 1)
    assert.equal(f.receipt.textContent, '')
    f.ack.resolve(result)
    await f.done
    assert.doesNotMatch(f.receipt.textContent, /已排队/)
    assert.equal(f.inputs.length, 1, 'never resubmit a prompt after an uncertain or negative ACK')
    if (result === 'reject') {
      assert.equal(f.bar.dataset.receiptState, 'rejected')
      assert.match(f.receipt.textContent, /未被接受/)
      assert.deepEqual(f.copied, [])
      assert.deepEqual(f.urls, [ticketURL('7'), ticketURL('7')])
    } else {
      assert.deepEqual(f.copied, [text])
      assert.equal(f.bar.dataset.receiptState, 'copied')
      assert.match(f.receipt.textContent, /排队状态未知/)
      assert.deepEqual(f.urls, Array(3).fill(ticketURL('7')), 'manual copy rechecks the same ticket')
    }
    assert.equal(f.button.disabled, false)
    assert.equal(f.button.textContent, '预览工单')
    assert.equal(f.notice.textContent, '文件关联失败')
    assert.ok(f.check.hidden)
    assert.equal(await f.invoke(prefix + 'receipt', selection), 'unknown')
  })
}

test('X966 late ACK after leaving the scene cannot report a queue result or copy', async t => {
  const f = await fixture(t)
  await f.open()
  await f.choose(true)
  assert.equal(f.inputs.length, 1)
  f.scene('center')
  f.ack.resolve('accept')
  await f.done
  assert.equal(f.bar.dataset.receiptState, 'denied')
  assert.match(f.receipt.textContent, /无法确认/)
  assert.ok(f.check.hidden)
  assert.equal(f.button.disabled, false)
  assert.equal(f.copied.length, 0)
  assert.equal(await f.invoke(prefix + 'receipt', selection), 'unknown')
})

test('X966 changing revision while the origin grant is pending stops dispatch and copy', async t => {
  const f = await fixture(t)
  await f.open()
  f.hold = Promise.withResolvers()
  await f.choose(true)
  assert.equal(f.grants.length, 1, 'the grant is in flight, before transport')
  assert.equal(f.button.textContent, '处理中…')
  f.revise('8')
  f.hold.resolve()
  await f.done
  assert.deepEqual([f.inputs, f.forwarded, f.phase, f.copied], [[], [], [], []])
  assert.deepEqual(f.urls, [ticketURL('7'), ticketURL('7')])
  assert.equal(f.receipt.textContent, '')
  assert.ok(f.check.hidden)
  assert.equal(f.button.disabled, false)
  assert.equal(await f.invoke(prefix + 'receipt', { ...selection, revision: '8' }), 'unknown')
})

test('X966 progress cannot leak across attempts, revisions or completion', async t => {
  const f = await fixture(t)
  await f.open()
  await f.choose(false)
  await f.done
  await f.open()
  f.notify(1)
  assert.equal(f.button.textContent, '处理中…')
  await f.choose(true)
  assert.equal(f.inputs.length, 1, 'transport has already taken the request and is awaiting ACK')
  assert.deepEqual(f.phase, [[1], [2]])
  assert.equal(f.button.textContent, '发送中…')
  f.revise('8')
  await turn()
  assert.equal(f.inputs.length, 1)
  assert.equal(f.button.textContent, '处理中…')
  f.ack.resolve('accept')
  await f.done
  f.notify(2)
  assert.equal(f.inputs.length, 1)
  assert.deepEqual(f.copied, [])
  assert.equal(f.button.textContent, '预览工单')
  assert.equal(f.receipt.textContent, '')
  assert.equal(f.notice.textContent, '文件关联失败')
  assert.ok(f.check.hidden)
  assert.equal(await f.invoke(prefix + 'receipt', { ...selection, revision: '8' }), 'unknown')
})

test('X966 a lost progress message cannot prevent an authorized queue or invent a receipt', async t => {
  const f = await fixture(t)
  await f.open()
  f.loseProgress()
  await f.choose(true)
  assert.equal(f.inputs.length, 1)
  assert.equal(f.receipt.textContent, '')
  f.ack.resolve('accept')
  await f.done
  assert.equal(f.bar.dataset.receiptState, 'sent')
  assert.equal(f.copied.length, 0)
})

test('X966 the sending label belongs to the displayed revision only', async t => {
  const f = await fixture(t)
  await f.open()
  await f.choose(true)
  assert.equal(f.inputs.length, 1)
  f.root.dataset.revision = '8'
  f.mutate([{ attributeName: 'data-revision', oldValue: '7' }])
  f.notify(1)
  assert.equal(f.button.textContent, '处理中…')
  f.ack.resolve('accept')
  await f.done
  assert.equal(f.receipt.textContent, '')
  assert.equal(f.button.textContent, '预览工单')
})
