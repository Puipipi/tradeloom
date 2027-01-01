'use strict'
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { readFileSync } = require('node:fs')
const { createRequire } = require('node:module')
const { dirname } = require('node:path')
const { test } = require('node:test')
const { compileFunction } = require('node:vm')

const turn = () => new Promise(resolve => setImmediate(resolve))

function isolated(name, modules, globals = {}) {
  const file = require.resolve('../enterprise-dsh/' + name + '.cjs')
  const load = createRequire(file)
  const local = id => Object.hasOwn(modules, id) ? modules[id] : load(id)
  local.resolve = load.resolve
  local.cache = Object.fromEntries(Object.entries(modules).map(([id, exports]) => [load.resolve(id), { exports }]))
  const module = { exports: {} }
  compileFunction(readFileSync(file, 'utf8'), ['require', 'module', '__dirname', ...Object.keys(globals)])(
    local, module, dirname(file), ...Object.values(globals))
  return module.exports
}

async function fixture(t, secondChild) {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const calls = []
  const errors = []
  const child = new EventEmitter()
  child.connected = true
  child.send = message => { calls.push(message.type) }
  child.kill = signal => { calls.push(signal); return true }
  const close = () => {
    child.connected = false
    child.exitCode = 0
    child.emit('close', 0, null)
  }
  const children = [child, secondChild]
  const hosts = isolated('native-host', {
    'node:child_process': { spawn() {
      const child = children.shift()
      calls.push('spawn')
      queueMicrotask(() => child.emit('message', {
        type: 'ready', url: 'http://127.0.0.1:12345/?token=fixture', injections: [],
      }))
      return child
    } },
    './native-host-runtime.cjs': { prepareNativeHost: async () => ({
      home: 'fixture-home', temp: 'fixture-temp', project: 'fixture-project',
      releaseProfile() { calls.push('release') },
    }) },
  }, {
    process: { env: {} },
    fetch: async () => new Response(null, {
      status: 303, headers: { 'set-cookie': 'dsh-auth-test=fixture; HttpOnly', location: '/' },
    }),
  })
  const startHost = () => hosts.startNativeHost({
    runtime: { release: 'stage6.17' }, // This fixture sends the legacy ready URL.
    signal: new AbortController().signal, authorizeRequest: () => false,
  })
  const host = await startHost()
  const desktop = isolated('desktop-tray', { './native-host.cjs': hosts })
  const app = new EventEmitter()
  app.getFileIcon = async () => ({ isEmpty: () => false })
  app.quit = () => { calls.push('quit'); app.emit('before-quit'); app.emit('quit') }
  let icon
  class Tray extends EventEmitter {
    constructor() { super(); icon = this }
    setToolTip() {}
    setContextMenu(menu) { this.exit = menu.getMenuItemById('tray-exit') }
    isDestroyed() { return !!this.dead }
    destroy() { this.dead = true }
  }
  const tray = await desktop.createDesktopTray({
    app, Tray, Menu: { buildFromTemplate: items => ({ getMenuItemById: id => items.find(item => item.id === id) }) },
    dialog: { showErrorBox: (_, message) => errors.push(message) },
  }, {
    title: 'Fixture', stop: async () => {
      calls.push('service')
      return { ok: true, running: false, database_running: false }
    },
  })
  const timeout = async () => {
    const attempt = icon.exit.click()
    await turn()
    assert.equal(tray.isQuitting(), true)
    await desktop.requestDesktopQuit(app)
    for (const delay of [10000, 5000, 5000]) {
      t.mock.timers.tick(delay)
      await turn()
    }
    await attempt
    assert.deepEqual(calls, ['spawn', 'service', 'shutdown', 'SIGTERM', 'SIGKILL'])
    assert.equal(host.signal.aborted, true)
    assert.equal(tray.isQuitting(), false)
    assert.equal(icon.exit.enabled, true)
    assert.equal(icon.isDestroyed(), false)
    assert.equal(errors.length, 1)
    assert.match(errors[0], /助手尚未关闭/)
  }
  return { calls, child, close, timeout, errors, icon, tray, host, desktop, startHost }
}

test('tray retry starts a fresh shutdown for the same still-owned host after timeout', async t => {
  const f = await fixture(t)
  await f.timeout()
  const retry = f.icon.exit.click()
  await turn()
  assert.deepEqual(f.calls.slice(5), ['service', 'shutdown'])
  assert.equal(f.tray.isQuitting(), true)
  assert.equal(f.icon.exit.enabled, false)
  f.child.emit('message', { type: 'shutdown-complete' })
  await turn()
  assert.equal(f.calls.includes('quit'), false)
  f.close()
  await retry
  assert.deepEqual(f.calls.slice(5), ['service', 'shutdown', 'release', 'quit'])
  assert.equal(f.icon.isDestroyed(), true)
  assert.equal(f.errors.length, 1)
})

test('late close releases the profile once and removes the timed-out child before another exit', async t => {
  const f = await fixture(t)
  await f.timeout()
  f.child.emit('error', new Error('late fixture error'))
  await turn()
  assert.deepEqual(f.calls.slice(5), [])
  f.close()
  await turn()
  await f.icon.exit.click()
  assert.deepEqual(f.calls.slice(5), ['release', 'service', 'quit'])
  assert.equal(f.errors.length, 1)
})

test('direct stops share only the active attempt and keep the revoked host closed to callers', async t => {
  const f = await fixture(t)
  await f.timeout()
  const retry = f.host.stop()
  retry.catch(() => {})
  assert.equal(f.host.stop(), retry)
  await turn()
  assert.deepEqual(f.calls.slice(5), ['shutdown'])
  assert.equal(f.host.signal.aborted, true)
  f.close()
  assert.deepEqual(await retry, { graceful: false })
  assert.deepEqual(f.calls.slice(5), ['shutdown', 'release'])
})

test('a delayed acknowledgement cannot turn an escalated stop into a graceful receipt', async t => {
  const f = await fixture(t)
  await f.timeout()
  f.child.emit('message', { type: 'shutdown-complete' })
  const retry = f.host.stop()
  retry.catch(() => {})
  await turn()
  f.close()
  assert.deepEqual(await retry, { graceful: false })
  assert.deepEqual(f.calls.slice(5), ['shutdown', 'release'])
})

test('an unrecognized host without an authentication protocol never starts', async () => {
  const calls = []
  const hosts = isolated('native-host', {
    'node:child_process': { spawn() { calls.push('spawn'); throw new Error('unexpected spawn') } },
    './native-host-runtime.cjs': { prepareNativeHost: async runtime => {
      calls.push(runtime.release)
      return { releaseProfile() { calls.push('release') } }
    } },
  }, { process: { env: {} } })
  await assert.rejects(hosts.startNativeHost({
    runtime: { release: 'unknown-test-release' },
    signal: new AbortController().signal, authorizeRequest: () => false,
    readDeepSeekKey: () => { calls.push('key'); throw new Error('unexpected lookup') },
  }), /Native DSH Host launch interrupted/)
  assert.deepEqual(calls, ['unknown-test-release', 'release'])
})

// Load the actual last-window handlers without launching Electron or the service.
function lastWindow(edition, app, desktop, windows = [], tray = null, platform = 'win32', siblingHost = false) {
  const directory = dirname(require.resolve('../../tradeloom-enterprise-' + edition + '/main.cjs'))
  const source = readFileSync(directory + '/main.cjs', 'utf8')
  const offset = source.indexOf("app.on('window-all-closed'")
  assert.ok(offset > 0)
  const body = edition === 'server' ? source.slice(offset).split(/\r?\n}/)[0] : source.slice(offset)
  const path = require('node:path')
  const bundled = path.join(directory, 'enterprise-dsh')
  const sibling = path.join(directory, '..', 'tradeloom-launcher', 'enterprise-dsh')
  const active = siblingHost ? sibling : bundled
  const cache = desktop ? {
    [path.join(active, 'host.cjs')]: {},
    [path.join(active, 'desktop-tray.cjs')]: { exports: desktop },
    [path.join(siblingHost ? bundled : sibling, 'desktop-tray.cjs')]: {
      exports: { quitAfterLastWindow: () => assert.fail('wrong host registry') },
    },
  } : {}
  const load = Object.assign(() => assert.fail('must not start a new host'), {
    cache,
  })
  compileFunction(body, ['app', 'path', 'require', 'process', '__dirname', 'BrowserWindow', 'desktopTray'])(
    app, path, load, { platform }, directory, { getAllWindows: () => windows }, tray)
  return () => app.emit('window-all-closed')
}

for (const edition of ['server', 'client']) {
  test(edition + ' source fallback uses the sibling host registry and waits for close', async t => {
    const f = await fixture(t)
    const app = new EventEmitter()
    app.quit = () => f.calls.push('quit')
    lastWindow(edition, app, f.desktop, [], null, 'win32', true)()
    await turn()
    assert.deepEqual(f.calls, ['spawn', 'shutdown'])
    f.close()
    await turn()
    assert.deepEqual(f.calls, ['spawn', 'shutdown', 'release', 'quit'])
  })

  test(edition + ' last-window shutdown waits for child close and profile release exactly once', async t => {
    const f = await fixture(t)
    // The app without a tray has a distinct identity. It owns the same host registry.
    const app = new EventEmitter()
    app.quit = () => f.calls.push('quit')
    const closed = lastWindow(edition, app, f.desktop)
    const stopped = f.host.stop()
    closed()
    closed()
    await turn()
    assert.deepEqual(f.calls, ['spawn', 'shutdown'])
    f.child.emit('message', { type: 'shutdown-complete' })
    await turn()
    assert.equal(f.calls.includes('quit'), false)
    f.close()
    await stopped
    await turn()
    assert.deepEqual(f.calls, ['spawn', 'shutdown', 'release', 'quit'])
  })

  test(edition + ' during drain a newly opened window is never quit', async t => {
    const f = await fixture(t)
    const app = new EventEmitter(), windows = []
    app.quit = () => f.calls.push('quit')
    const closed = lastWindow(edition, app, f.desktop, windows)
    closed()
    windows.push({})
    app.emit('browser-window-created')
    await turn()
    f.close()
    await turn()
    assert.deepEqual(f.calls, ['spawn', 'shutdown', 'release'])
    windows.pop()
    closed()
    await turn()
    assert.deepEqual(f.calls, ['spawn', 'shutdown', 'release', 'quit'])
  })

  test(edition + ' no assistant and tray-owned closes retain existing synchronous behavior', () => {
    let count = 0
    for (const [desktop, tray] of [[null, null], [isolated('desktop-tray', {}), null], [{}, {}]]) {
      const app = new EventEmitter()
      app.quit = () => { count++ }
      lastWindow(edition, app, desktop, [], tray)()
    }
    assert.equal(count, 3)
  })
}

test('macOS Personal keeps its existing last-window behavior', () => {
  const app = new EventEmitter()
  app.quit = () => assert.fail('macOS quit')
  lastWindow('client', app, {}, [], null, 'darwin')()
})

test('no tray: bounded native stop failure preserves normal quit without calling app.exit', async t => {
  const f = await fixture(t)
  const app = new EventEmitter()
  app.quit = () => f.calls.push('quit')
  lastWindow('server', app, f.desktop)()
  await turn()
  for (const delay of [10000, 5000, 5000]) {
    t.mock.timers.tick(delay)
    await turn()
  }
  assert.deepEqual(f.calls, ['spawn', 'shutdown', 'SIGTERM', 'SIGKILL', 'quit'])
  f.close()
})
test('a replacement window and assistant have their own last-window close', async () => {
  const app = new EventEmitter(), first = Promise.withResolvers(), second = Promise.withResolvers()
  const pending = [first, second], calls = [], windows = []
  const desktop = isolated('desktop-tray', {
    './native-host.cjs': {
      stopNativeHosts() { calls.push('stop'); return pending.shift().promise },
      allowNativeHosts() { calls.push('allow') },
    },
  })
  app.quit = () => calls.push('quit')
  const closed = lastWindow('server', app, desktop, windows)
  closed()
  windows.push({})
  app.emit('browser-window-created')
  windows.pop()
  closed()
  first.resolve()
  await turn()
  assert.deepEqual(calls, ['stop', 'allow', 'stop'])
  second.resolve()
  await turn()
  assert.deepEqual(calls, ['stop', 'allow', 'stop', 'allow', 'quit'])
  assert.equal(app.listenerCount('browser-window-created'), 0)
})


test('an earlier host timeout cannot quit while a later host still holds its profile', async t => {
  const second = new EventEmitter()
  const f = await fixture(t, second)
  second.connected = true
  second.send = message => f.calls.push('second ' + message.type)
  second.kill = signal => { f.calls.push('second ' + signal); return true }
  const later = await f.startHost()
  const early = assert.rejects(f.host.stop(), /Native DSH Host did not exit/)
  await turn()
  t.mock.timers.tick(5000)
  const app = new EventEmitter()
  app.quit = () => f.calls.push('quit')
  lastWindow('server', app, f.desktop)()
  await turn()
  assert.ok(f.host.signal.aborted && later.signal.aborted)
  for (let i = 0; i < 3; i++) {
    t.mock.timers.tick(5000)
    await turn()
  }
  await early
  assert.equal(f.calls.includes('quit'), false)
  assert.equal(f.calls.filter(value => value === 'second shutdown').length, 1)
  await assert.rejects(f.startHost(), /Application closing/)
  second.connected = false
  second.exitCode = 0
  second.emit('close', 0, null)
  await turn()
  assert.deepEqual(f.calls.slice(-2), ['release', 'quit'])
  f.close()
  assert.equal(f.calls.filter(value => value === 'release').length, 2)
})
