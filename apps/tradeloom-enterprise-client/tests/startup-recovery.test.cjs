'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { readFileSync } = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const { setImmediate: settle } = require('node:timers/promises')
const security = require('../security.cjs')
const { sessionPolicy } = require('../login.cjs')

// Exercise the shipped saved-start callback, connection and local page handlers.
// Keep Electron, clock, network and profile writes outside the test.
const source = readFileSync(path.join(__dirname, '../main.cjs'), 'utf8')
function section(start, end) {
  const a = source.indexOf(start), b = source.indexOf(end, a + start.length)
  assert.ok(a >= 0 && b > a, start)
  return source.slice(a, b)
}
const code = [
  section('function showClientWindow(', 'app.setName('),
  section('let desktopTray', 'function rememberWorkbenchBounds('),
  section('const signedOut =', 'async function openFallbackSurface('),
  section('function localSettingsWindow(', 'function installSameOriginFence('),
  section('async function connect(', 'function requireSettingsSender('),
  section('app.whenReady().then(', "app.on('window-all-closed'"),
].join('\n')

function startup({ statuses = [200, 401], mismatch = false, saved = true } = {}) {
  const windows = [], loads = [], prompts = [], requests = [], timers = new Map()
  const origin = 'https://fixture.invalid'
  const companyId = '00000000-0000-0000-0000-000000000001'
  const policy = { authentication: { email_verified: true }, role: 'staff', capabilities: {},
    configuration_conflict: false, workbench: { personal: [] } }
  const response = (status, json) => ({ status, ok: status === 200, json: async () => json })
  const ses = { fetch: async (url, options) => {
    requests.push([url, options.redirect, options.cache, options.credentials])
    return response(await statuses.shift(), policy)
  } }
  class Window extends EventEmitter {
    constructor(options) {
      super()
      this.webContents = Object.assign(new EventEmitter(), { setWindowOpenHandler() {},
        getURL: () => this.url, session: options.webPreferences.session })
      this.visible = false
      this.focuses = 0
      windows.push(this)
    }
    loadFile(file, options) {
      const pending = Promise.withResolvers()
      loads.push({ ...pending, window: this, progress: options?.query?.startup === '1' })
      return pending.promise
    }
    async loadURL(url) { this.url = url }
    isDestroyed() { return Boolean(this.closed) }
    getBounds() { return null }
    isVisible() { return this.visible }
    show() { this.visible = true }
    focus() { this.focuses++ }
    close() { this.destroy() }
    destroy() { if (!this.closed) { this.closed = true; this.emit('closed') } }
  }
  const context = vm.createContext({
    ...security, sessionPolicy, path, __dirname: path.dirname(__dirname), URL, AbortSignal, AbortController,
    BrowserWindow: Window, WebContentsView: null, presentation: null, SETTINGS_PARTITION: 'test',
    SMOKE_ENTERPRISE: false, SMOKE_STANDALONE: false, LEGACY_LAYOUT_READER: false,
    process: { platform: 'win32' }, app: { whenReady: () => Promise.resolve(), isPackaged: false },
    installLocalMenu() {}, saveConfig() {}, readConfig: () => saved ? { serverOrigin: origin, companyId } : {},
    session: { fromPartition: () => ({}) }, serverSession: () => ses,
    net: { fetch: async (url, options) => {
      requests.push([url, options.redirect, options.cache, options.credentials])
      return response(200, { protocol: 1, product: 'tradeloom-enterprise', companyName: 'Fixture',
        companyId: mismatch ? companyId.replace(/1$/, '2') : companyId })
    } },
    dialog: { showMessageBox(options) {
      const answer = Promise.withResolvers()
      prompts.push({ ...answer, options })
      return answer.promise
    } },
    setInterval() {}, clearInterval() {},
    setTimeout(fn, ms) { timers.set(fn, ms); return fn },
    clearTimeout(fn) { timers.delete(fn) },
  })
  const done = vm.runInContext(code, context)
  return { done, loads, prompts, requests, windows, context, fire(ms) {
    for (const [fn, delay] of timers) if (delay === ms) { timers.delete(fn); fn() }
  } }
}

test('saved session revoked during handoff offers one retry if the return to login fails', async () => {
  const s = startup()
  await s.done
  assert.deepEqual(s.requests.map(r => r.slice(1)), [
    ['error', 'no-store', 'omit'], ['error', 'no-store', 'include'], ['manual', 'no-store', 'include'],
  ])
  assert.equal(s.windows[1].isDestroyed(), true)
  assert.deepEqual(s.loads.map(l => l.progress), [true, false])
  s.loads[1].reject(new Error('login page unavailable'))
  await settle()
  assert.equal(s.prompts.length, 1)
  assert.deepEqual([...s.prompts[0].options.buttons], ['重试', '关闭'])
  s.prompts[0].resolve({ response: 0 })
  await settle()
  s.loads[0].reject(new Error('obsolete progress'))
  s.windows[0].emit('ready-to-show')
  assert.equal(s.windows[0].isDestroyed(), true)
  assert.deepEqual(s.loads.map(l => l.progress), [true, false, false])
  const current = s.loads[2].window
  current.emit('ready-to-show')
  assert.equal(current.focuses, 0)
  s.loads[2].resolve()
  await settle()
  s.fire(12000)
  assert.equal(current.focuses, 1)
  assert.equal(s.prompts.length, 1)
  assert.equal(s.requests.length, 3)
})

test('revoked handoff ignores obsolete progress failure and late paint until login loads', async () => {
  const s = startup()
  await s.done
  s.loads[0].reject(new Error('superseded'))
  s.windows[0].emit('ready-to-show')
  await settle()
  assert.equal(s.prompts.length, 0)
  assert.equal(s.windows[0].focuses, 0)
  s.loads[1].resolve()
  await settle()
  s.fire(12000)
  assert.equal(s.windows[0].focuses, 1)
  assert.equal(s.prompts.length, 0)
})

test('revoked handoff times out once, even when progress was already painted', async () => {
  const policy = Promise.withResolvers()
  const s = startup({ statuses: [200, policy.promise] })
  await settle()
  s.loads[0].resolve()
  s.windows[0].emit('ready-to-show')
  await settle()
  assert.equal(s.windows[0].focuses, 1)
  policy.resolve(401)
  await s.done
  s.fire(12000)
  assert.equal(s.prompts.length, 1)
  assert.equal(s.windows[0].focuses, 1)
  s.loads[1].resolve()
  s.prompts[0].resolve({ response: 1 })
  await settle()
  assert.equal(s.windows[0].isDestroyed(), true)
  assert.equal(s.windows.length, 2)
  assert.equal(s.prompts.length, 1)
})

for (const [name, options, count] of [['different company', { mismatch: true }, 1], ['initial denial', { statuses: [401] }, 2]]) {
  test(name + ' cannot reach a product window, closed prompt cannot resurrect login', async () => {
    const s = startup(options)
    await s.done
    assert.equal(s.requests.length, count)
    assert.deepEqual(s.loads.map(l => l.progress), [true, false])
    s.loads[1].reject()
    await settle()
    assert.equal(s.prompts.length, 1)
    s.windows[0].destroy()
    s.prompts[0].resolve({ response: 0 })
    await settle()
    assert.equal(s.windows.length, 1)
  })
}

test('fresh client waits for both local load and paint, no company request', async () => {
  const s = startup({ saved: false })
  await s.done
  s.loads[0].resolve()
  await settle()
  assert.equal(s.windows[0].focuses, 0)
  s.windows[0].emit('ready-to-show')
  assert.equal(s.windows[0].focuses, 1)
  assert.equal(s.requests.length, 0)
})

test('verified saved startup closes progress and shows only the accepted product', async () => {
  const s = startup({ statuses: [200, 200] })
  await s.done
  assert.equal(s.windows[1].isVisible(), true)
  s.fire(250)
  s.loads[0].reject()
  await settle()
  assert.equal(s.windows[0].isDestroyed(), true)
  assert.equal(s.prompts.length, 0)
  assert.equal(s.loads.length, 1)
})

test('successful product handoff retires progress failure before delayed close', async () => {
  const s = startup({ statuses: [200, 200] })
  await s.done
  assert.equal(s.windows[1].isVisible(), true)
  s.fire(12000) // The 12 s budget may expire inside the final 250 ms.
  s.loads[0].reject()
  await settle()
  assert.equal(s.prompts.length, 0)
  s.fire(250)
  assert.equal(s.windows[0].isDestroyed(), true)
})

test('a pending manual sign-in is preserved when authorization changes', async () => {
  const s = startup({ statuses: [200, 200] })
  await s.done
  s.fire(250)
  vm.runInContext('localSettingsWindow(); pendingSignIns.add(settingsWindow.webContents)', s.context)
  const form = s.loads.at(-1)
  form.resolve()
  form.window.emit('ready-to-show')
  await settle()
  vm.runInContext('returnToSignIn(policyContext())', s.context)
  assert.equal(s.windows[1].isDestroyed(), true)
  assert.equal(form.window.isDestroyed(), false)
  assert.equal(s.loads.at(-1), form)
  assert.equal(s.prompts.length, 0)
})

test('late progress rejection during grace period cannot show a login error', async () => {
  const s = startup({ statuses: [200, 200] })
  await s.done
  s.loads[0].reject()
  await settle()
  assert.equal(s.prompts.length, 0)
  assert.equal(s.windows[1].isVisible(), true)
  s.fire(250)
})

test('ordinary reauthentication tracks only the latest login page load', async () => {
  const s = startup({ statuses: [200, 200] })
  await s.done
  s.fire(250)
  vm.runInContext('localSettingsWindow(); returnToSignIn(policyContext())', s.context)
  assert.deepEqual(s.loads.map(l => l.progress), [true, false, false])
  s.loads[1].reject()
  s.loads[2].window.emit('ready-to-show')
  await settle()
  assert.equal(s.prompts.length, 0)
  s.loads[2].resolve()
  await settle()
  assert.equal(s.loads[2].window.focuses, 1)
})
