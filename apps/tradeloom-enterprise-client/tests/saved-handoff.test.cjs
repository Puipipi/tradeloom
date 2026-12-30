'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { readFileSync } = require('node:fs')
const path = require('node:path')
const { runInNewContext } = require('node:vm')

const flush = () => new Promise(resolve => setImmediate(resolve))
const root = path.join(__dirname, '..')
const budget = 60000

// Exercise the saved-company app.whenReady path. Only the OS, Electron and the
// workbench are doubles. The client runs its real company and session validators.
async function startup(t, { stall, secondary, noPaint, signedOut, slowValidation, loginLoad } = {}) {
  t.mock.timers.enable({ apis: ['setTimeout', 'setInterval'] })
  const advance = async ms => { t.mock.timers.tick(ms); await flush() }
  const pending = Promise.withResolvers()
  const documentLoad = Promise.withResolvers()
  const company = Promise.withResolvers()
  const session = Promise.withResolvers()
  const serverOrigin = 'https://saved.invalid'
  const companyId = '12345678-1234-4321-9876-123456789abc'
  const saved = { serverOrigin, companyId, companyBindings: { [serverOrigin]: companyId } }
  const windows = [], files = [], phases = [], prompts = [], writes = [], clears = []
  const policy = { authentication: { email_verified: true }, role: 'owner', capabilities: {},
    configuration_conflict: false, workbench: { personal: ['records'] } }
  const ses = {
    webRequest: { onBeforeRequest() {}, onBeforeSendHeaders() {} },
    clearStorageData() { clears.push('storage') }, clearCache() { clears.push('cache') },
    async fetch(url, options) {
      assert.equal(url, serverOrigin + '/enterprise/capabilities/?ui=1')
      assert.equal(options.credentials, 'include')
      const check = options.redirect === 'error'
      phases.push(check ? 'session' : 'policy')
      if (check && slowValidation) await session.promise
      if (!check && signedOut) return { status: 401, ok: false }
      return { url, ok: true, json: async () => policy }
    },
  }
  class Window extends EventEmitter {
    constructor(options) {
      super()
      this.options = options
      this.shows = []
      this.webContents = Object.assign(new EventEmitter(), { session: options.webPreferences.session,
        setWindowOpenHandler() {}, getURL: () => this.url })
      windows.push(this)
    }
    async loadFile(file, options) {
      const startup = options?.query?.startup
      files.push(startup || 'login')
      if (windows[0] === this && loginLoad) {
        if (startup && loginLoad === 'superseded') await documentLoad.promise
        if (!startup && loginLoad === 'superseded') documentLoad.reject(new Error('ERR_ABORTED'))
        if (!startup && loginLoad === 'pending') await documentLoad.promise
        if (!startup && loginLoad === 'rejected') throw new Error('local page failed')
      }
      if (!startup || !noPaint) this.emit('ready-to-show')
    }
    async loadURL(url) {
      const phase = url.endsWith('/enterprise/') ? 'home' : 'overview'
      phases.push(phase)
      if (stall === 'both' && phase === 'home') await new Promise(resolve => setTimeout(resolve, 40000))
      if (phase === stall || (stall === 'fallback' && phase === 'overview')) await pending.promise
      this.url = url
      this.webContents.emit('did-finish-load')
    }
    getBounds() { return this.options }
    getMinimumSize() { return [this.options.minWidth, this.options.minHeight] }
    setBounds() {}
    isMinimized() { return false }
    isVisible() { return this.shows.length > 0 && !this.isDestroyed() }
    isDestroyed() { return !!this.closed }
    destroy() { if (!this.closed) { this.closed = true; this.emit('closed') } }
    close() { this.destroy() }
    show() { this.shows.push('show') }
    focus() { this.shows.push('focus') }
    showInactive() { this.shows.push('inactive') }
  }
  const host = { async openEnterpriseWorkbench({ parent, canShow, startupPresentation }) {
    phases.push('host')
    if (stall === 'fallback') return null
    const shell = new Window({ width: 1440, height: 920, minWidth: 900, minHeight: 620, webPreferences: {} })
    parent.once('closed', () => shell.destroy())
    if (stall === 'host' || stall === 'both') await pending.promise
    if (shell.isDestroyed() || (canShow && !canShow())) { shell.destroy(); return null }
    if (startupPresentation) startupPresentation.show(shell)
    else shell.show()
    return shell
  } }
  const app = Object.assign(new EventEmitter(), {
    setName() {}, getPath: () => root, whenReady: async () => {},
  })
  const electron = {
    app, BrowserWindow: Window, WebContentsView: stall === 'overview' ? undefined : class {},
    protocol: { registerSchemesAsPrivileged() {} }, ipcMain: { handle() {} },
    Menu: { buildFromTemplate: value => value, setApplicationMenu() {} },
    dialog: { showErrorBox() { prompts.push('error') }, async showMessageBox() { prompts.push('retry'); return { response: 0 } } },
    screen: { screenToDipPoint: point => point, getPrimaryDisplay: () => ({ id: 1 }),
      getDisplayNearestPoint: () => ({ id: 2, workArea: { x: -1920, y: 0, width: 1920, height: 1080 } }) },
    session: { fromPartition: name => name.endsWith('settings') ? {} : ses },
    net: { async fetch(url, options) {
      phases.push('company')
      assert.equal(options.credentials, 'omit')
      if (loginLoad && !stall) throw new Error('offline')
      if (slowValidation) await company.promise
      return { ok: true, url, json: async () => ({ product: 'tradeloom-enterprise', protocol: 1, companyName: 'Synthetic', companyId }) }
    } },
  }
  const fs = {
    existsSync: file => file.endsWith('host.cjs'),
    readFileSync(file) {
      if (file.endsWith('enterprise-client.json')) return JSON.stringify(saved)
      throw Object.assign(new Error(), { code: 'ENOENT' })
    },
    mkdirSync() {}, renameSync() {}, writeFileSync(file, value) { writes.push(JSON.parse(value)) },
  }
  const argv = secondary ? ['--tradeloom-cua-secondary-inactive=-1880,40'] : []
  runInNewContext(readFileSync(path.join(root, 'main.cjs'), 'utf8'), {
    __dirname: root, process: { argv, platform: 'win32' }, URL, AbortController, AbortSignal,
    setTimeout, clearTimeout, setInterval, clearInterval,
    require(name) {
      if (name === 'electron') return electron
      if (name === 'node:fs') return fs
      if (name === './local-provider-store.cjs') return {}
      if (name.endsWith('host.cjs')) return host
      return require(name.startsWith('.') ? path.join(root, name) : name)
    },
  })
  await flush()
  return { advance, company, session, pending, documentLoad, saved, writes, clears, phases, windows, files, prompts }
}

test('a failed saved check replacing an unfinished progress page can still show login once', async t => {
  const h = await startup(t, { loginLoad: 'superseded' })
  await h.advance(12000)
  assert.deepEqual(h.prompts, [])
  assert.deepEqual(h.files, ['1', 'login'])
  assert.deepEqual(h.windows.flatMap(w => w.shows), ['show', 'focus'])
})

test('a rejected login fallback offers the normal retry without another company request', async t => {
  const h = await startup(t, { loginLoad: 'rejected' })
  assert.deepEqual(h.prompts, ['retry'])
  assert.deepEqual(h.files, ['1', 'login', 'login'])
  assert.deepEqual(h.phases, ['company'])
  assert.ok(h.windows[0].isDestroyed() && h.windows[1].isVisible())
})

test('after slow handoff the fallback gets a fresh deadline and waits for secondary focus', async t => {
  const h = await startup(t, { stall: 'home', secondary: true, loginLoad: 'pending' })
  await h.advance(budget)
  await h.advance(11999)
  assert.equal(h.windows[0].listenerCount('focus'), 0)
  await h.advance(1)
  assert.deepEqual(h.prompts, [])
  h.windows[0].emit('focus')
  await flush()
  assert.deepEqual(h.prompts, ['retry'])
  h.documentLoad.resolve()
  h.pending.resolve()
  await h.advance(budget)
  assert.deepEqual(h.files, ['1', 'login', 'login'])
  assert.deepEqual(h.windows.filter(w => !w.isDestroyed()), [h.windows.at(-1)])
  assert.deepEqual(h.windows.at(-1).shows, ['inactive'])
  assert.deepEqual(h.writes, [])
})

test('closing a pending login fallback cancels the retry and ignores late completion', async t => {
  const h = await startup(t, { loginLoad: 'pending' })
  h.windows[0].close()
  h.documentLoad.reject(new Error('closed'))
  await h.advance(budget)
  assert.deepEqual(h.files, ['1', 'login'])
  assert.deepEqual(h.prompts, [])
  assert.ok(h.windows.every(w => w.isDestroyed()))
})

for (const noPaint of [false, true]) {
  test('a delayed successful login fallback presents once with startup paint ' + !noPaint, async t => {
    const h = await startup(t, { loginLoad: 'pending', noPaint })
    await h.advance(11999)
    assert.deepEqual(h.windows[0].shows, noPaint ? [] : ['show', 'focus'])
    h.documentLoad.resolve()
    await flush()
    await h.advance(budget)
    assert.deepEqual(h.windows[0].shows, ['show', 'focus'])
    assert.deepEqual(h.files, ['1', 'login'])
    assert.deepEqual(h.prompts, [])
  })
}

for (const stall of ['home', 'host', 'overview', 'fallback']) {
  test('saved startup recovers from stalled ' + stall + ' once and ignores late completion', async t => {
    const h = await startup(t, { stall, secondary: true, slowValidation: stall === 'home' })
    if (stall === 'home') {
      await h.advance(14000)
      h.company.resolve()
      await flush()
      assert.deepEqual(h.phases, ['company', 'session'])
      await h.advance(14000)
      h.session.resolve()
      await flush()
    }
    assert.deepEqual(h.phases.slice(0, 3), ['company', 'session', 'home'])
    assert.equal(h.phases.at(-1), stall === 'fallback' ? 'overview' : stall)
    if (stall === 'fallback') assert.ok(h.phases.includes('host'))
    await h.advance(budget - 1)
    assert.deepEqual(h.files, ['1'])
    assert.equal(h.windows[1].isDestroyed(), false)
    await h.advance(1)
    assert.deepEqual(h.files, ['1', 'login'])
    assert.ok(h.windows.slice(1).every(w => w.isDestroyed()))
    const count = h.windows.length
    h.pending.resolve()
    await h.advance(budget)
    assert.equal(h.windows.length, count)
    assert.deepEqual(h.windows.filter(w => !w.isDestroyed()), [h.windows[0]])
    assert.deepEqual(h.windows.flatMap(w => w.shows), ['inactive'])
    assert.deepEqual(h.files, ['1', 'login'])
    assert.deepEqual(h.prompts, [])
    assert.deepEqual(h.clears, [])
    assert.deepEqual(h.writes, stall === 'home' ? [] : [h.saved])
  })
}

test('home and shell share a single deadline and late host rejection cannot open a dialog', async t => {
  const h = await startup(t, { stall: 'both' })
  assert.equal(h.phases.at(-1), 'home')
  await h.advance(40000)
  assert.equal(h.phases.at(-1), 'host')
  await h.advance(budget - 40000)
  assert.deepEqual(h.files, ['1', 'login'])
  h.pending.reject(new Error('synthetic late failure'))
  await h.advance(budget)
  assert.deepEqual(h.windows.filter(w => !w.isDestroyed()), [h.windows[0]])
  assert.deepEqual(h.windows.flatMap(w => w.shows), ['show', 'focus'])
  assert.deepEqual(h.prompts, [])
})

test('closing startup while the hidden shell loads cancels it without a late dialog or login', async t => {
  const h = await startup(t, { stall: 'host' })
  assert.equal(h.phases.at(-1), 'host')
  h.windows[0].close()
  await flush()
  assert.ok(h.windows.every(w => w.isDestroyed()))
  h.pending.reject(new Error('synthetic late failure'))
  await h.advance(budget)
  assert.deepEqual(h.files, ['1'])
  assert.deepEqual(h.prompts, [])
  assert.deepEqual(h.windows.flatMap(w => w.shows), ['show', 'focus'])
})

test('missing first paint still waits for secondary focus and retry supersedes a pending shell', async t => {
  const h = await startup(t, { stall: 'host', secondary: true, noPaint: true })
  await h.advance(12000)
  assert.deepEqual(h.prompts, [])
  h.windows[0].emit('focus')
  await flush()
  assert.deepEqual(h.prompts, ['retry'])
  h.pending.resolve()
  await h.advance(budget)
  assert.deepEqual(h.files, ['1', 'login'])
  assert.equal(h.windows.length, 4)
  assert.deepEqual(h.windows.filter(w => !w.isDestroyed()), [h.windows[3]])
  assert.deepEqual(h.windows.slice(1, -1).flatMap(w => w.shows), [])
})

test('successful handoff near the deadline stays open and closes startup at 250 ms', async t => {
  const h = await startup(t, { stall: 'host', secondary: true })
  await h.advance(budget - 1)
  h.pending.resolve()
  await flush()
  assert.deepEqual(h.windows[2].shows, ['inactive'])
  await h.advance(249)
  assert.equal(h.windows[0].isDestroyed(), false)
  await h.advance(1)
  assert.equal(h.windows[0].isDestroyed(), true)
  await h.advance(budget)
  assert.deepEqual(h.files, ['1'])
  assert.equal(h.windows[1].isDestroyed(), false)
  assert.equal(h.windows[2].isDestroyed(), false)
})

test('lost authorization during menu refresh prevents workbench entry and does not double reload', async t => {
  const h = await startup(t, { signedOut: true })
  await h.advance(budget)
  assert.deepEqual(h.phases, ['company', 'session', 'home', 'policy'])
  assert.deepEqual(h.files, ['1', 'login'])
  assert.equal(h.windows[1].isDestroyed(), true)
  assert.deepEqual(h.clears, [])
})
