const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { readFileSync } = require('node:fs')
const Module = require('node:module')
const { mkdtemp, mkdir, rm } = require('node:fs/promises')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { pathToFileURL } = require('node:url')
const { runInNewContext } = require('node:vm')
const { test } = require('node:test')
const { workflowTicketURL, workflowTicket, queueWorkflowTicket, queueSitemapDelivery, previewWorkflowTicket } =
  require('../enterprise-dsh/workflow-start.cjs')

test('workflow ticket reads use only the owned pane selection and reject session or prompt overrides', () => {
  const base = 'https://company.example.test'
  const route = '/enterprise/workbench/panes/workflow-canvas/'
  const pane = base + route
  const id = '00000000-0000-0000-0000-000000000001'
  const selected = pane + '?canvas=' + id
  const selection = { id, revision: '3' }
  assert.equal(workflowTicketURL(pane, base, route, null), pane + '?ticket=draft')
  assert.equal(workflowTicketURL(selected, base, route, selection), selected + '&ticket=1&revision=3')
  assert.equal(workflowTicketURL(pane, base, route, selection), selected + '&ticket=1&revision=3')
  for (const url of [selected + '&node=0', selected.slice(0, -1) + '2', pane + '#fragment', 'https://other.test' + route]) {
    assert.equal(workflowTicketURL(url, base, route, selection), null)
  }
  for (const extra of [{ text: 'override' }, { sessionId: 'other' }, { roleId: 'other' }]) {
    assert.equal(workflowTicketURL(pane, base, route, { ...selection, ...extra }), null)
  }
  assert.equal(workflowTicketURL(selected, base, route, null), null)
})

test('a Personal canvas without AI mounts its scoped folder bridge only for the current saved frame', async t => {
  const originalLoad = Module._load
  let openEnterpriseWorkbench
  Module._load = function (request, parent, isMain) {
    if (request === 'electron' && parent?.filename === require.resolve('../enterprise-dsh/legacy-layout-import.cjs')) {
      return { app: {} }
    }
    return originalLoad.call(this, request, parent, isMain)
  }
  try {
    ({ openEnterpriseWorkbench } = require('../enterprise-dsh/host.cjs'))
  } finally {
    Module._load = originalLoad
  }
  const base = 'https://company.fixture.test'
  const route = '/enterprise/workbench/panes/workflow-canvas/'
  const id = '00000000-0000-0000-0000-000000000001'
  const source = base + route + '?canvas=' + id
  const scratch = await mkdtemp(path.join(tmpdir(), 'tl-folder-host-'))
  t.after(() => rm(scratch, { recursive: true, force: true }))
  const root = path.join(scratch, 'Synthetic Folder')
  await mkdir(root)
  const choice = { canceled: false, filePaths: [root] }
  let guest, modal, requested, status = 200, graph, delayTicket
  const messages = []
  const makeContents = () => Object.assign(new EventEmitter(), {
    ipc: Object.assign(new EventEmitter(), { handlers: new Map(), handle(key, fn) { this.handlers.set(key, fn) } }),
    mainFrame: {}, setWindowOpenHandler() {}, getURL() { return this.mainFrame.url },
    close() { this.closed = true }, isDestroyed() { return this.closed === true },
    send(...args) { messages.push(args) }, async loadURL(url) { this.mainFrame.url = url },
  })
  class Window extends EventEmitter {
    webContents = makeContents()
    contentView = { addChildView() {}, removeChildView() {} }
    async loadFile(file) { this.webContents.mainFrame.url = pathToFileURL(file).href }
    isMinimized() { return false }
    isFocused() { return true }
    getContentBounds() { return { width: 1200, height: 800 } }
    show() {}
    isDestroyed() { return this.closed === true }
    destroy() { this.closed = true; this.emit('closed') }
  }
  class View {
    constructor({ webPreferences }) {
      assert.ok(webPreferences.additionalArguments.includes('--tradeloom-workflow-folder-only'))
      guest = this.webContents = makeContents()
    }
    setVisible() {}
    setBounds() {}
  }
  const projection = { ui_revision: 'binding', authentication: { email_verified: true },
    configuration_conflict: false, role: 'owner', workbench: { personal: ['workflows'] } }
  const win = await openEnterpriseWorkbench({
    BrowserWindow: Window, WebContentsView: View, origin: base, mode: 'personal',
    localFilePlatform: { dialog: { async showOpenDialog() { requested?.(); return modal ?? choice } } },
    session: { async fetch(url, options) {
      if (url.endsWith('/capabilities/?ui=1')) return Response.json(projection)
      assert.equal(url, source + '&ticket=1&revision=3')
      assert.equal(options.redirect, 'error')
      assert.equal(options.credentials, 'include')
      if (delayTicket) await delayTicket.promise
      if (graph && status === 200) return Response.json(graph)
      return new Response(null, { status })
    } },
    async workflowFolderPath(canvas, revision) {
      assert.equal(canvas, id)
      assert.equal(revision, 'binding')
      return path.join(scratch, 'local-association.json')
    },
  })
  t.after(() => { if (!win.isDestroyed()) win.destroy() })
  const local = { senderFrame: win.webContents.mainFrame }
  const { ipc } = win.webContents
  ipc.emit('enterprise-dsh:active-local-scene', local, 'agent-center')
  ipc.emit('enterprise-dsh:place', local, ['agent-center/business-main', [0, 0, 900, 600]])
  await new Promise(resolve => setImmediate(resolve))
  const handler = guest.ipc.handlers.get('enterprise-dsh:workflow-project-folder')
  assert.equal(guest.ipc.handlers.has('enterprise-dsh:workflow-start'), false)
  const invoke = (operation, overrides = {}, selection = { id, revision: '3' }) =>
    handler({ sender: guest, senderFrame: guest.mainFrame, ...overrides }, operation, selection)
  assert.deepEqual(await invoke('read'), { status: 'denied' }, 'bare route cannot access an association')
  await guest.loadURL(source)
  assert.deepEqual(await invoke('read', { senderFrame: { url: source } }), { status: 'denied' })
  assert.deepEqual(await invoke('read', {}, { id, revision: '3', path: scratch }), { status: 'denied' })
  assert.deepEqual(await invoke('read'), { status: 'ready', name: null })
  assert.deepEqual(await invoke('pick'), { status: 'selected', name: 'Synthetic Folder' })
  assert.deepEqual(messages.at(-1), ['enterprise-dsh:workflow-folder-changed', 'agent-center'])
  status = 409
  assert.deepEqual(await invoke('open'), { status: 'denied' })
  status = 200
  const pending = Promise.withResolvers()
  const picking = new Promise(resolve => { requested = resolve })
  modal = pending.promise
  const stale = invoke('pick')
  await picking
  guest.emit('did-start-navigation', { isMainFrame: true })
  pending.resolve(choice)
  assert.deepEqual(await stale, { status: 'denied' })
  assert.deepEqual(await invoke('read'), { status: 'ready', name: 'Synthetic Folder' })
  assert.deepEqual(await invoke('open'), { status: 'opened', name: 'Synthetic Folder' })
  const nodeFile = guest.ipc.handlers.get('enterprise-dsh:workflow-node-file')
  const choose = (index, frame = guest.mainFrame) =>
    nodeFile({ sender: guest, senderFrame: frame }, { id, revision: '3' }, index)
  const signals = () => messages.filter(([name]) => name === 'enterprise-dsh:workflow-node-file')
  graph = { title: '交付核查', nodes: [
    { kind: 'input', title: '原料清单', description: '保留在服务端' },
    { kind: 'review', title: '复核', description: '' },
    { kind: 'output', title: '装箱表', description: '' },
  ], edges: [[0, 1], [1, 2]] }
  for (const i of [-1, 1, 3, 40, '0', null]) assert.equal(await choose(i), false)
  assert.equal(await choose(0, { url: source }), false)
  status = 409
  assert.equal(await choose(0), false)
  status = 200
  assert.equal(signals().length, 0)
  assert.equal(await choose(2), true)
  assert.deepEqual(signals(), [['enterprise-dsh:workflow-node-file', 'agent-center',
    { id, revision: '3', index: 2, title: '装箱表' }]])
  delayTicket = Promise.withResolvers()
  const late = choose(0)
  await new Promise(resolve => setImmediate(resolve))
  guest.ipc.emit('enterprise-dsh:workflow-node-clear', { sender: guest, senderFrame: guest.mainFrame })
  delayTicket.resolve()
  assert.equal(await late, false)
  assert.deepEqual(signals().at(-1), ['enterprise-dsh:workflow-node-file', 'agent-center', null])
  assert.equal(signals().length, 2)
})

test('canvas preload restores the folder card after one readiness race and keeps writes user-initiated', async () => {
  const source = readFileSync(path.join(__dirname, '../enterprise-dsh/workflow-start-preload.cjs'), 'utf8')
  const id = '00000000-0000-0000-0000-000000000001'
  const route = '/enterprise/workbench/panes/workflow-canvas/'
  const location = { pathname: route, search: '', hash: '', protocol: 'https:' }
  const controls = () => ({ events: {}, hidden: true, addEventListener(key, callback) { this.events[key] = callback } })
  const pick = controls(), card = { ...controls(), setAttribute(key, value) { this[key] = value } }
  const open = controls(), change = controls()
  const group = { ...controls(), querySelector: key => key === '[data-project-folder-open]' ? open : change }
  const menu = { ...controls(), querySelector: () => pick }
  const name = {}, status = {}, start = { hidden: true }
  card.querySelector = () => name
  let busy = false
  const pane = {
    ...controls(),
    dataset: { canvasId: id, revision: '3' }, isConnected: true,
    getAttribute: () => String(busy),
    querySelector: key => ({ 'button[data-workflow-start]': start, '[data-node-message]': status,
      '[data-project-folder-menu]': menu, '[data-project-folder-group]': group, '[data-project-folder-card]': card }[key]),
  }
  let ready
  const calls = []
  runInNewContext(source, {
    MutationObserver: class { observe() {} },
    process: { isMainFrame: true, argv: ['--tradeloom-workflow-project-folder', '--tradeloom-workflow-folder-only'] },
    window: { addEventListener(_event, callback) { ready = callback },
      history: { replaceState(_state, _title, value) { location.search = new URL('https://fixture.test' + value).search } } },
    document: { querySelector: () => pane },
    location, setTimeout: callback => setImmediate(callback),
    require: () => ({ ipcRenderer: { async invoke(channel, operation, selection) {
      assert.equal(channel, 'enterprise-dsh:workflow-project-folder')
      calls.push([operation, selection.id, selection.revision])
      if (calls.length === 1 || operation === 'open') return { status: 'denied' }
      return { status: 'ready', name: 'Synthetic Folder' }
    } } }),
  })
  ready()
  assert.equal(menu.hidden, false, 'a folder can be chosen before a binding exists')
  await new Promise(resolve => setImmediate(resolve))
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(calls, [['read', id, '3'], ['read', id, '3']])
  assert.equal(location.search, '?canvas=' + id)
  assert.equal(start.hidden, true)
  assert.equal(menu.hidden, true, 'a connected folder has one change action')
  assert.equal(group.hidden, false)
  assert.equal(name.textContent, 'Synthetic Folder')
  assert.equal(card['aria-label'], '打开项目文件夹 Synthetic Folder')
  pick.events.click({ isTrusted: false })
  busy = true
  pick.events.click({ isTrusted: true })
  assert.equal(calls.length, 2)
  assert.match(status.textContent, /等待画布保存/)
  busy = false
  card.events.dblclick({ isTrusted: true })
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(calls.at(-1), ['open', id, '3'])
  assert.match(status.textContent, /重新选择并授权/)
  open.events.click({ isTrusted: true })
  await new Promise(resolve => setImmediate(resolve))
  change.events.click({ isTrusted: true })
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(calls.slice(-2), [['open', id, '3'], ['pick', id, '3']])
})

test('ticket retains the selected graph and instructions while omitting connection settings and paths', () => {
  const graph = {
    title: '采购复核',
    nodes: [
      { kind: 'input', title: '核对', description: '按 reports/samples.csv 核对。\npassword: do not send' },
      { kind: 'review', title: '确认', description: '查看 https://example.test/private?key=do-not-send 。\n查看 C:\\Users\\Sensitive\\file.csv\n目录 /Users/Sensitive/file.csv',
        options: { model: 'server-settings', localPath: 'secret-connector' } },
    ],
    edges: [[0, 1]],
  }
  const text = workflowTicket(graph)
  for (const expected of ['采购复核', 'reports/samples.csv', '核对 → 2. 确认', '位置已省略', '凭据']) {
    assert.ok(text.includes(expected), expected)
  }
  assert.doesNotMatch(text, /do not send|do-not-send|Sensitive|example.test|server-settings|secret-connector/)
  assert.equal(workflowTicket({ ...graph, edges: [[0, 4]] }), null)
})

test('dispatch queues exact reviewed text to the trusted bound session with an exact origin grant', async () => {
  const appSignal = new AbortController()
  const frameEvent = {}
  const text = '工作流工单'
  let recorded
  let current = true
  let forwardCount = 0
  let ack = {}
  const transport = {
    async issueSceneMemoryOriginGrant(event, request) {
      assert.equal(event, frameEvent)
      assert.equal(request.endpoint, 'session/prompt')
      assert.equal(request.httpMethod, 'POST')
      recorded = request.bodyBytes
      return { token: 'one-use' }
    },
    async forward(request) {
      forwardCount++
      assert.equal(request.url, 'dsh-app://app/api/session/prompt')
      assert.equal(request.headers.get('x-tradeloom-origin-grant'), 'one-use')
      const body = Buffer.from(await request.arrayBuffer())
      assert.deepEqual(body, recorded)
      const envelope = JSON.parse(body)
      assert.deepEqual(envelope, {
        type: 'client-request', rpcId: envelope.rpcId, method: 'session/prompt',
        payload: { args: { request: {
          requestId: envelope.rpcId, sessionId: 'bound-session', mode: 'queue', content: [{ type: 'text', text }],
        } } },
      })
      return Response.json({ type: 'server-response', rpcId: envelope.rpcId,
        result: { ok: true, value: { accepted: true } }, ...ack })
    },
  }
  const args = { text, sessionId: 'bound-session', transport, frameEvent,
    isCurrent: () => current, signal: appSignal.signal }
  assert.equal(await queueWorkflowTicket(args), true)
  ack = { result: { ok: true, value: { accepted: false } } }
  assert.equal(await queueWorkflowTicket(args), false)
  ack = { rpcId: 'mismatched' }
  assert.equal(await queueWorkflowTicket(args), false)
  assert.equal(forwardCount, 3)
  current = false
  assert.equal(await queueWorkflowTicket(args), false)
  assert.equal(forwardCount, 3)
  current = true
  await queueWorkflowTicket({ ...args, transport: {
    ...transport, async issueSceneMemoryOriginGrant() { current = false; return { token: 'revoked' } },
  } })
  assert.equal(forwardCount, 3)
})

test('owner sitemap queue uses an attempt-derived RPC id and distinguishes no-send from uncertain dispatch', async () => {
  const attemptId = 'a'.repeat(32)
  const text = '请草拟人工复核建议。'
  let current = true, forwards = 0, grantCalls = 0, ack = 'accepted', forwardThrows = false
  const transport = {
    async issueSceneMemoryOriginGrant(event, request) {
      grantCalls++
      assert.equal(event.sender, 'product-assistant')
      assert.equal(request.endpoint, 'session/prompt')
      assert.equal(request.httpMethod, 'POST')
      assert.ok(request.bodyBytes instanceof Uint8Array)
      return { token: 'one-use' }
    },
    async forward(request) {
      forwards++
      const envelope = JSON.parse(Buffer.from(await request.arrayBuffer()).toString('utf8'))
      assert.equal(request.url, 'dsh-app://app/api/session/prompt')
      assert.equal(request.headers.get('x-tradeloom-origin-grant'), 'one-use')
      assert.equal(envelope.rpcId, 'sitemap-' + attemptId)
      assert.equal(envelope.payload.args.request.requestId, envelope.rpcId)
      assert.equal(envelope.payload.args.request.sessionId, 'owner-product-session')
      assert.deepEqual(envelope.payload.args.request.content, [{ type: 'text', text }])
      if (forwardThrows) throw new Error('transport disconnected after call')
      return Response.json({ type: 'server-response', rpcId: envelope.rpcId,
        result: { ok: true, value: { accepted: ack === 'accepted' } } })
    },
  }
  const args = { text, attemptId, sessionId: 'owner-product-session', transport,
    frameEvent: { sender: 'product-assistant' }, isCurrent: () => current, signal: new AbortController().signal }
  assert.equal(await queueSitemapDelivery({ ...args, transport: {
    ...transport, async issueSceneMemoryOriginGrant() { throw new Error('grant rejected before transport') },
  } }), 'not_sent')
  assert.equal(forwards, 0)
  assert.equal(await queueSitemapDelivery({ ...args, attemptId: [attemptId] }), 'not_sent')
  assert.equal(await queueSitemapDelivery(args), 'queued')
  ack = 'rejected'
  assert.equal(await queueSitemapDelivery(args), 'unconfirmed')
  forwardThrows = true
  assert.equal(await queueSitemapDelivery(args), 'unconfirmed')
  current = false
  assert.equal(await queueSitemapDelivery(args), 'not_sent')
  assert.equal(grantCalls, 3)
  assert.equal(forwards, 3)
})

test('local scrollable preview gates the full ticket and confirmation to its exact trusted main frame', async () => {
  let preview
  class Preview extends EventEmitter {
    constructor(options) {
      super()
      preview = this
      assert.equal(options.modal, true)
      assert.equal(options.webPreferences.sandbox, true)
      this.webContents = new EventEmitter()
      this.webContents.ipc = new EventEmitter()
      this.webContents.ipc.handle = (_channel, handler) => { this.read = handler }
      this.webContents.loadURL = async url => { this.webContents.mainFrame = { url } }
      this.webContents.setWindowOpenHandler = () => {}
    }
    isDestroyed() { return this.destroyed === true }
    destroy() { this.destroyed = true; this.emit('closed') }
  }
  const signal = new AbortController()
  const text = '工单正文\n'.repeat(4000) + '完整尾行'
  const options = { BrowserWindow: Preview, owner: { isDestroyed: () => false }, text, signal: signal.signal }
  const result = previewWorkflowTicket(options)
  const sender = preview.webContents
  assert.equal(preview.read({ sender, senderFrame: { url: sender.mainFrame.url } }), null)
  assert.equal(preview.read({ sender, senderFrame: sender.mainFrame }), text)
  sender.ipc.emit('enterprise-dsh:workflow-preview-choice', { sender, senderFrame: {} }, true)
  assert.equal(preview.isDestroyed(), false)
  sender.ipc.emit('enterprise-dsh:workflow-preview-choice', { sender, senderFrame: sender.mainFrame }, true)
  assert.equal(await result, true)
  const aborted = previewWorkflowTicket(options)
  signal.abort()
  assert.equal(await aborted, false)
  assert.equal(preview.isDestroyed(), true)
})
test('workflow preview centers on the visible owner and stays within the work area in DIP', async () => {
  const cases = [
    [[2050, 20, 1200, 800], [1920, 0, 1440, 860], [2330, 180, 640, 480]],
    [[-1510, -270, 1260, 780], [-1600, -300, 1600, 900], [-1200, -120, 640, 480]],
    [[-90, -300, 1100, 810], [0, 28, 1400, 850], [185, 29, 640, 480]],
    [[2000, 640, 130, 100], [900, 0, 1200, 750], [1460, 270, 640, 480]],
    [[11, 40, 500, 420], [0, 40, 560, 400], [0, 40, 560, 400]],
    [[0, 0, 860, 600], [2200, 10, 960, 700], [2360, 120, 640, 480]],
    [[0, 0, 860, 600], [0, 0, 0, 0], [undefined, undefined, 640, 480]],
  ]
  const rect = ([x, y, width, height]) => ({ x, y, width, height })
  for (const [pane, area, expected] of cases) {
    const bounds = rect(pane)
    const owner = { isDestroyed: () => false, getBounds: () => bounds }
    let seen, options
    const screen = { getDisplayMatching(r) { seen = r; return { workArea: rect(area), scaleFactor: 1.5 } } }
    class Dialog extends EventEmitter {
      constructor(value) {
        super()
        options = value
        this.webContents = Object.assign(new EventEmitter(), {
          ipc: Object.assign(new EventEmitter(), { handle() {} }),
          setWindowOpenHandler() {},
          loadURL: async () => {},
        })
      }
      isDestroyed() { return false }
      destroy() { this.emit('closed') }
    }
    const controller = new AbortController()
    const result = previewWorkflowTicket({ BrowserWindow: Dialog, owner, screen, text: 'test', signal: controller.signal })
    controller.abort()
    assert.equal(await result, false)
    assert.equal(options.parent, owner)
    assert.equal(options.modal, true)
    assert.deepEqual([options.x, options.y, options.width, options.height], expected)
    assert.deepEqual(seen, bounds)
  }
})

const { readWorkflowStatus } = require('../enterprise-dsh/workflow-start.cjs')

const ticketId = 'canvas-12345678-1234-4123-abcd-123456789012'
const completed = [
  { type: 'turn/start', data: { turn: 7 } },
  { type: 'user/message', data: { source: { kind: 'user', rpcId: ticketId } } },
  { type: 'assistant/message', data: { turn: 7, step: 11, message: { content: [{ type: 'text', text: 'synthetic answer' }] } } },
  { type: 'turn/end', data: { turn: 7, reason: { kind: 'completed' } } },
]
function replay(events, modify = () => {}, maxPage = 50) {
  let valid = true
  const calls = [], grants = []
  const args = {
    requestId: ticketId, sessionId: 'bound-session', frameEvent: {}, isCurrent: () => valid,
    signal: new AbortController().signal,
    transport: {
      async issueSceneMemoryOriginGrant(event, { endpoint, httpMethod, bodyBytes }) {
        grants.push({ endpoint, httpMethod, bodyBytes })
        return { token: 'synthetic-' + grants.length }
      },
      async forward(request) {
        const body = await request.text()
        const { rpcId, method, payload } = JSON.parse(body)
        const query = payload.args.request
        calls.push({ rpcId, method, query, bytes: body === grants.at(-1).bodyBytes.toString(),
          header: request.headers.get('x-tradeloom-origin-grant') })
        const limit = query.beforeSeq ?? events.length
        const records = events.map((event, seq) => ({ type: 'event', event: { ...event, seq } }))
          .slice(Math.max(0, limit - maxPage), limit)
        const page = { records, hasMore: limit > maxPage, cursor: events.length - 1 }
        const envelope = { type: 'server-response', rpcId, result: { ok: true, value: page } }
        modify(envelope, page, calls.length, () => { valid = false })
        return Response.json(envelope)
      },
    },
  }
  return { check: () => readWorkflowStatus(args), calls, grants, args }
}
test('history checks use one exact request across fixed-cut pages with fresh read grants', async () => {
  const fixture = replay(completed, undefined, 2)
  assert.equal(await fixture.check(), 'reply')
  assert.equal(fixture.calls.length, 2)
  assert.notEqual(fixture.calls[0].rpcId, fixture.calls[1].rpcId)
  for (const [i, call] of fixture.calls.entries()) {
    assert.equal(call.method, 'session/page')
    assert.equal(call.header, 'synthetic-' + (i + 1))
    assert.equal(call.bytes, true)
    assert.equal(fixture.grants[i].endpoint, 'session/page')
    assert.equal(fixture.grants[i].httpMethod, 'POST')
    assert.deepEqual(call.query, { address: { kind: 'session', sessionId: 'bound-session' },
      maxMessages: 24, ...(i ? { throughSeq: 3, beforeSeq: 2 } : {}) })
  }
})
const [start, input, answer, end] = completed
const other = { type: 'user/message', data: { source: { kind: 'user', rpcId: 'another' } } }
const tools = { type: 'assistant/message', data: { turn: 7, message: { content: [
  { type: 'text', text: 'pending tool' }, { type: 'tool-call' },
] } } }
const context = { type: 'user/message', data: { source: { kind: 'runtime-context' } } }
for (const [label, events, expected] of [
  ['inbox admission alone', [{ type: 'agent/inbox/spliced', data: { inserted: [input.data] } }], 'unknown'],
  ['unrelated reply', [start,other,answer,end], 'unknown'],
  ['duplicate input', [start,input,input,answer,end], 'unknown'],
  ['combined turn', [start,other,input,answer,end], 'mixed'],
  ['context and tool activity before a final text', [start,input,context,tools,answer,end], 'reply'],
  ['missing start', [input,answer,end], 'unknown'],
  ['missing end', [start,input,answer], 'unfinished'],
  ['tool-only final step', [start,input,tools,end], 'unknown'],
  ['interrupted reply', [start,input,answer,{type:'turn/end',data:{turn:7,reason:{kind:'aborted'}}}], 'stopped'],
  ['different turn', [start,input,answer,{type:'turn/end',data:{turn:8,reason:{kind:'completed'}}}], 'unknown'],
  ['unrelated turn after this one', [...completed,{type:'turn/start',data:{turn:8}},other], 'reply'],
]) test('ticket receipt: ' + label, async () => {
  assert.equal(await replay(events).check(), expected)
})
for (const [label, change] of [
  ['wrong response', reply => { reply.rpcId = 'different' }],
  ['changed cut', (_, page, count) => { if (count === 2) page.cursor++ }],
  ['sequence gap', (_, page) => { page.records[0].event.seq++ }],
  ['response after revocation', (_reply, _page, _count, revoke) => revoke()],
  ['oversize', reply => { reply.padding = 'x'.repeat(1024*1024) }],
]) test('ambiguous read cannot confirm a reply: ' + label, async () => {
  assert.equal(await replay(completed, change, 2).check(), 'unknown')
})
test('conflicting ends of one ticket turn are ambiguous in either order, including across pages', async () => {
  const cancelled = { type: 'turn/end', data: { turn: 7, reason: { kind: 'cancelled' } } }
  for (const pair of [[end, cancelled], [cancelled, end]]) {
    assert.equal(await replay([start, input, answer, ...pair], undefined, 2).check(), 'unknown')
  }
})
test('an identical end or a later turn ending independently preserves a completed reply', async () => {
  assert.equal(await replay([...completed, end]).check(), 'reply')
  const later = [{ type: 'turn/start', data: { turn: 8 } }, other,
    { type: 'turn/end', data: { turn: 8, reason: { kind: 'cancelled' } } }]
  assert.equal(await replay([...completed, ...later]).check(), 'reply')
})
test('a model-only compaction checkpoint is not a second workflow input', async () => {
  const previous = [{ type: 'turn/start', data: { turn: 6 } }, other,
    { type: 'turn/end', data: { turn: 6, reason: { kind: 'completed' } } }]
  const checkpoint = { type: 'user/message', data: { source: { kind: 'compact-checkpoint', compactionId: 'c1' } },
    surfaceOp: { op: 'replace', startSeq: 1, endSeq: 1 }, sourceEventSeqs: [1] }
  const check = (...events) => replay([...previous, start, ...events]).check()
  assert.equal(await check(checkpoint, input, answer, end), 'reply')
  assert.equal(await check(input, checkpoint, answer, end), 'reply')
  assert.equal(await check(checkpoint, input), 'unfinished')
  assert.equal(await check(checkpoint, input, other, answer, end), 'mixed')
  assert.equal(await check({ ...checkpoint, surfaceOp: 'append' }, input, answer, end), 'mixed')
  assert.equal(await check({ ...checkpoint, data: other.data }, input, answer, end), 'mixed')
})
test('a read never scans unbounded history', async () => {
  const f = replay([...completed,...Array(8).fill(other)], undefined, 2)
  assert.equal(await f.check(), 'unknown')
  assert.equal(f.calls.length, 3)
})
