'use strict'
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { readFileSync } = require('node:fs')
const path = require('node:path')
const { test } = require('node:test')
const { compileFunction } = require('node:vm')

const turn = () => new Promise(resolve => setImmediate(resolve))
const busy = { ok: false, reason: 'local-owner-start-busy' }
const started = { ok: true, port: 27418, companyId: 'fixture', sessionKey: 'x'.repeat(32) }

function fixture(t, { secondary = false, consent = false } = {}) {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const children = [], errors = [], prompts = [], exits = [], activity = []
  const root = path.resolve('synthetic-owner')
  const process = { platform: 'win32', argv: ['fixture'], env: { LOCALAPPDATA: root, SystemRoot: root } }
  if (secondary) process.argv.push('--tradeloom-cua-secondary-inactive=1921,10')
  const app = Object.assign(new EventEmitter(), {
    isPackaged: true, getPath: () => path.join(root, 'fixture.exe'),
    setName() {}, setPath() {}, setAppUserModelId() {}, requestSingleInstanceLock: () => true,
    whenReady: async () => {}, exit: code => exits.push(code), quit: () => activity.push('quit'),
    relaunch: () => activity.push('relaunch'),
  })
  class Splash extends EventEmitter {
    constructor(options) {
      super()
      if (!options.webPreferences.preload) activity.push('console')
      this.webContents = { send: (_, code) => activity.push(code) }
    }
    async loadURL() {}
    showInactive() {}
    hide() {}
    isDestroyed() { return !!this.dead }
    destroy() { this.dead = true; this.emit('closed') }
  }
  const modules = {
    electron: { app, BrowserWindow: Splash, Menu: { setApplicationMenu() {} }, protocol: { registerSchemesAsPrivileged() {} },
      dialog: {
        showErrorBox: (...args) => errors.push(args),
        showMessageBox: async options => { prompts.push(options); return { response: consent ? 1 : 0 } },
      } },
    'node:fs': { ...require('./fresh-package.cjs')(), mkdirSync() {} },
    'node:child_process': { spawn(_, args, options) {
      const child = Object.assign(new EventEmitter(), {
        args, options, kill: () => activity.push('kill'),
        stdin: Object.assign(new EventEmitter(), { end() {} }),
        stdout: Object.assign(new EventEmitter(), { setEncoding() {}, destroy() {} }),
      })
      children.push(child)
      return child
    } },
    './startup-presentation.cjs': { startupPresentation: () => ({ options: () => ({}), show() {} }) },
    './cloudflare-publish.cjs': {}, './connection-protocol.cjs': { companyInfo: () => null }, './local-account.cjs': {},
    './client-endpoint.cjs': { createClientEndpoint: () => ({ isActivating: () => false }) },
    './enterprise-dsh/desktop-tray.cjs': { createDesktopTray: async () => null },
  }
  function load(file) {
    const mod = { exports: {} }
    const entry = require.resolve('../' + file)
    compileFunction(readFileSync(entry, 'utf8'), ['require', 'module', '__dirname', 'process'])(name => {
      if (Object.hasOwn(modules, name)) return modules[name]
      assert.ok(['node:path', 'node:crypto', 'node:url'].includes(name), name)
      return require(name)
    }, mod, path.dirname(entry), process)
    return mod.exports
  }
  modules['./local-owner-edition.cjs'] = { ...load('local-owner-edition.cjs'), packagedEdition: () => 'local-owner' }
  modules['./backend.cjs'] = load('backend.cjs')
  const main = load('main.cjs')
  return {
    children, errors, prompts, exits, activity, env: process.env,
    backend: () => modules['./backend.cjs'].makeBackend(root, {}),
    async launch() {
      this.running = main.start()
      await turn()
      assert.equal(children.length, 1)
      assert.ok(children[0].args.includes('-LocalOwnerSession'))
      assert.equal(children[0].options.signal, undefined)
    },
    send(payload) { children.at(-1).stdout.emit('data', JSON.stringify(payload) + '\r\n') },
    async advance(ms) { t.mock.timers.tick(ms); await turn() },
  }
}

test('PowerShell uses the profile cache even when its working directory is the package', async t => {
  const f = fixture(t)
  f.env.LOCALAPPDATA = path.resolve('test-profile', 'Local')
  await f.launch()
  const child = f.children[0].options
  assert.equal(child.env?.PSModuleAnalysisCachePath,
    path.join(f.env.LOCALAPPDATA, 'Microsoft', 'Windows', 'PowerShell', 'ModuleAnalysisCache'))
  assert.equal(child.env.SystemRoot, f.env.SystemRoot)
  assert.equal(f.env.PSModuleAnalysisCachePath, undefined)
  f.send(busy)
  await f.running
})

test('a configured PowerShell cache location is left alone', async t => {
  const f = fixture(t)
  f.env.PSModuleAnalysisCachePath = path.resolve('test-profile', 'custom-cache')
  await f.launch()
  assert.equal((f.children[0].options.env ?? f.env).PSModuleAnalysisCachePath, f.env.PSModuleAnalysisCachePath)
  f.send(busy)
  await f.running
})

test('An explicit owner startup lock refusal gives one wait notice and no second start', async t => {
  const f = fixture(t)
  await f.launch()
  f.send(busy)
  await f.running
  await f.advance(600000)
  assert.equal(f.errors.length, 1)
  assert.match(f.errors[0].join(' '), /其他操作.*请等待/)
  assert.deepEqual(f.exits, [64])
  assert.deepEqual(f.prompts, [])
  assert.deepEqual(f.activity, [])
  assert.equal(f.children.length, 1)
})

test('A nonempty LocalOwner folder without installation settings gets one safe recovery notice', async t => {
  const f = fixture(t)
  await f.launch()
  f.send({ ok: false, reason: 'local-owner-incomplete-data' })
  await f.running
  assert.equal(f.errors.length, 1)
  const [title, detail] = f.errors[0]
  assert.match(title, /缺少安装配置/)
  assert.match(detail, /已有文件.*保留/)
  assert.ok(detail.endsWith(path.join(f.env.LOCALAPPDATA, 'TradeLoomLocalOwner', 'Data')))
  assert.match(detail, /备份.*不要删除/)
  assert.doesNotMatch(detail, /端口|老板身份|local-owner-/)
  assert.deepEqual(f.exits, [64])
  assert.deepEqual(f.prompts, [])
  assert.equal(f.children.length, 1)
})

test('An inactive owner never displays a missing configuration message over another screen', async t => {
  const f = fixture(t, { secondary: true })
  await f.launch()
  f.send({ ok: false, reason: 'local-owner-incomplete-data' })
  await f.running
  assert.deepEqual(f.errors, [])
  assert.deepEqual(f.exits, [1])
})

test('An incomplete owner result at ten minutes leaves background work alone and ignores late data', async t => {
  const f = fixture(t)
  await f.launch()
  const child = f.children[0]
  await f.advance(250)
  child.stdout.emit('data', 'TL_SERVER_STAGE:runtime-files\r\n{"private":"hidden')
  await f.advance(599749)
  assert.deepEqual(f.errors, [])
  assert.deepEqual(f.exits, [])
  await f.advance(1)
  await f.running
  assert.equal(f.errors.length, 1)
  assert.match(f.errors[0].join(' '), /10 分钟.*可能.*请勿重复启动/)
  assert.doesNotMatch(f.errors[0].join(' '), /private|hidden|重试/)
  child.stdout.emit('data', '"}\r\n')
  f.send(started)
  child.emit('close', 0)
  await turn()
  assert.deepEqual(f.activity, ['checking', 'runtime-files'])
  assert.deepEqual(f.exits, [64])
  assert.deepEqual(f.prompts, [])
  assert.equal(f.children.length, 1)
})

test('A silent owner start is still pending until its own deadline and never relaunches', async t => {
  const f = fixture(t)
  await f.launch()
  await f.advance(599999)
  assert.deepEqual(f.errors, [])
  await f.advance(1)
  await f.running
  f.send(started)
  await turn()
  assert.equal(f.errors.length, 1)
  assert.match(f.errors[0].join(' '), /10 分钟.*请勿重复启动/)
  assert.deepEqual(f.activity, ['checking'])
  assert.deepEqual(f.prompts, [])
  assert.deepEqual(f.exits, [64])
  assert.equal(f.children.length, 1)
})

test('A complete owner result immediately before the deadline settles normally', async t => {
  const f = fixture(t)
  const progress = []
  const ready = f.backend().startLocalOwner(stage => progress.push(stage))
  await f.advance(599999)
  f.send(started)
  assert.equal((await ready).origin, 'http://127.0.0.1:27418')
  await f.advance(1)
  f.children[0].stdout.emit('data', 'TL_SERVER_STAGE:runtime-files\n')
  assert.deepEqual(progress, [])
  assert.equal(f.children.length, 1)
})

for (const [kind, output] of [
  ['unexpected path', { ok: false, reason: 'local-owner-incomplete-data', path: 'sensitive' }],
  ['wrong status for folder', { ok: true, reason: 'local-owner-incomplete-data' }],
  ['explicit failure', { ok: false, reason: 'local-owner-start-failed' }],
  ['untrusted text', { ok: false, message: 'sensitive local-owner-start-busy' }],
  ['unknown reason', { ok: false, reason: 'local-owner-start-timeout' }],
  ['extra fields', { ...busy, message: 'sensitive' }],
  ['wrong status', { ok: true, reason: busy.reason }],
  ['empty stdout', null],
]) {
  test('Generic LocalOwner failure remains sanitized on ' + kind, async t => {
    const f = fixture(t)
    await f.launch()
    if (output) f.send(output)
    else f.children[0].emit('close', 1)
    await f.running
    assert.equal(f.errors.length, 1)
    assert.equal(f.errors[0][0], '无法打开织贸本机老板版')
    assert.doesNotMatch(f.errors[0].join(' '), /sensitive|local-owner|10 分钟|其他操作/)
    assert.deepEqual(f.exits, [1])
    assert.deepEqual(f.prompts, [])
    assert.equal(f.children.length, 1)
  })
}

test('Inactive owner presentation never raises a busy dialog', async t => {
  const f = fixture(t, { secondary: true })
  await f.launch()
  f.send(busy)
  await f.running
  assert.deepEqual(f.errors, [])
  assert.deepEqual(f.prompts, [])
  assert.deepEqual(f.exits, [1])
})

test('A confirmed upgrade retains its recovery guidance even on a startup-shaped failure', async t => {
  const f = fixture(t, { consent: true })
  await f.launch()
  f.send({ ok: false, reason: 'local-owner-upgrade-required' })
  await turn()
  assert.equal(f.children.length, 2)
  assert.ok(f.children[1].args.includes('-UpgradeLocalOwner'))
  f.send(busy)
  await f.running
  assert.equal(f.prompts.length, 1)
  assert.equal(f.errors[0][0], '未能确认老板版升级完成')
  assert.deepEqual(f.exits, [1])
  assert.ok(!f.activity.includes('relaunch'))
})

test('Owner success, upgrade negotiation and split Server results keep their own contracts', async t => {
  const f = fixture(t)
  const backend = f.backend()
  const ready = backend.startLocalOwner(() => {})
  f.send(started)
  assert.deepEqual(await ready, { origin: 'http://127.0.0.1:27418', companyId: started.companyId, sessionKey: started.sessionKey })
  const upgrade = backend.startLocalOwner()
  f.send({ ok: false, reason: 'local-owner-upgrade-required' })
  assert.deepEqual(await upgrade, { upgradeRequired: true })
  const status = backend('start')
  f.send(busy)
  assert.deepEqual(await status, { ok: false })
  const ordinary = backend('start')
  const rejected = assert.rejects(ordinary, error => error.code === undefined && /未取得有效结果/.test(error.message))
  await f.advance(600000)
  await rejected
})
