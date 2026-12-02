const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const root = path.resolve(__dirname, '..', '..', '..')
const read = (relative) => fs.readFileSync(path.join(root, relative), 'utf8')

test('enterprise launcher starts Electron only and does not start local Django or PostgreSQL', () => {
  const main = read('apps/tradeloom-enterprise-client/main.cjs')
  const launcher = read('scripts/launch-enterprise-client.ps1')
  assert.match(launcher, /electron\.exe/)
  assert.match(launcher, /Start-Process/)
  assert.doesNotMatch(launcher, /manage\.py|runserver|TRADELOOM_DB|dsh\.exe/i)
  assert.doesNotMatch(main, /child_process|spawn\(|manage\.py|runserver|postgres|TRADELOOM_DB/i)
})

test('remote window has no preload or Node and enables browser isolation', () => {
  const main = read('apps/tradeloom-enterprise-client/main.cjs')
  const remote = main.slice(main.indexOf('candidate = new BrowserWindow'), main.indexOf('const targetUrl = enterpriseUrl'))
  assert.match(remote, /contextIsolation:\s*true/)
  assert.match(remote, /sandbox:\s*true/)
  assert.match(remote, /nodeIntegration:\s*false/)
  assert.doesNotMatch(remote, /preload:/)
})

function loginWindowHarness() {
  const { EventEmitter } = require('node:events')
  const { runInNewContext } = require('node:vm')
  const main = read('apps/tradeloom-enterprise-client/main.cjs')
  const block = main.slice(main.indexOf('function localSettingsWindow('), main.indexOf('function installSameOriginFence('))
  const windows = [], timers = new Set(), prompts = []
  class Window extends EventEmitter {
    constructor(options) {
      super()
      this.options = options
      this.webContents = new EventEmitter()
      this.webContents.setWindowOpenHandler = () => {}
      this.shows = 0
      this.focuses = 0
      windows.push(this)
    }
    isDestroyed() { return Boolean(this.closed) }
    show() { this.shows++ }
    focus() { this.focuses++ }
    destroy() { this.closed = true; this.emit('closed') }
    loadFile() { return new Promise((resolve, reject) => { this.resolveLoad = resolve; this.rejectLoad = reject }) }
  }
  const begin = runInNewContext('let settingsWindow = null, requestSettingsPresentation;\n' + block + '\nlocalSettingsWindow', {
    BrowserWindow: Window, path, __dirname, session: { fromPartition: () => ({}) }, SETTINGS_PARTITION: 'isolated',
    settingsWindows: new Set(), pendingSignIns: new Set(), emailChallenges: new Map(), SMOKE_STANDALONE: false,
    setTimeout: callback => { timers.add(callback); return callback },
    clearTimeout: callback => timers.delete(callback),
    dialog: { showMessageBox: options => new Promise(resolve => prompts.push({ options, resolve })) },
  })
  return { begin, windows, timers, prompts }
}

test('a visible login request waits for both load and first paint and reuses a ready window', async () => {
  const { begin, windows, timers } = loginWindowHarness()
  const win = begin(false)
  assert.equal(win.options.show, false)
  assert.equal(timers.size, 0)
  assert.equal(begin(), win)
  assert.equal(timers.size, 1)
  win.emit('ready-to-show')
  assert.equal(win.shows, 0)
  win.resolveLoad()
  await Promise.resolve()
  assert.equal(win.shows, 1)
  assert.equal(win.focuses, 1)
  assert.equal(timers.size, 0)
  assert.equal(begin(), win)
  assert.equal(windows.length, 1)
  win.destroy()
  assert.notEqual(begin(), win)
})

test('login load failure or missing first paint offers retry without revealing a white window', async () => {
  for (const loadFails of [true, false]) {
    const { begin, windows, timers, prompts } = loginWindowHarness()
    const win = begin(false)
    if (loadFails) {
      win.rejectLoad(new Error('private-path-must-not-appear'))
      await Promise.resolve()
      assert.equal(prompts.length, 0)
    } else {
      win.resolveLoad()
      await Promise.resolve()
    }
    begin()
    if (!loadFails) for (const run of [...timers]) run()
    assert.equal(win.shows, 0)
    assert.equal(prompts.length, 1)
    assert.doesNotMatch(JSON.stringify(prompts[0].options), /private-path/)
    prompts[0].resolve({ response: 0 })
    await Promise.resolve()
    assert.equal(win.isDestroyed(), true)
    assert.equal(windows.length, 2)
    const retry = windows[1]
    retry.resolveLoad()
    await Promise.resolve()
    assert.equal(retry.shows, 0)
    retry.emit('ready-to-show')
    assert.equal(retry.shows, 1)
  }
})
