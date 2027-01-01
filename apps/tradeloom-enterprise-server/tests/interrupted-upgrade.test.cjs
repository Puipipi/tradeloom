'use strict'
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const fs = require('node:fs')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { compileFunction } = require('node:vm')
const { localOwnerOptions } = require('../local-owner-edition.cjs')

const entry = require.resolve('../main.cjs')
const main = fs.readFileSync(entry, 'utf8')
const pkg = path.resolve(__dirname, '../../..')
const prepared = 'prepared: old app and cold database must be recovered together; never restore code alone after migration.'
const copyName = 'upgrade-20261218T121314000-aabbccdd'
function fixture(t, owner = false) {
  const area = fs.mkdtempSync(path.join(fs.realpathSync.native(tmpdir()), 'tl-recovery-'))
  t.after(() => fs.rmSync(area, { recursive: true, force: true }))
  const root = owner ? path.join(area, 'TradeLoomLocalOwner', 'Data') : path.join(area, '自选服务目录')
  const copy = path.join(root, copyName)
  const settings = {
    install_root: root, app_root: path.join(root, 'app'), runtime_root: path.join(root, 'runtime'),
    postgres_data: path.join(root, 'postgres-data'), external_https_url: 'https://private.invalid',
  }
  const config = '\uFEFF' + JSON.stringify(settings)
  function write(base, file, value) {
    const name = path.join(base, file)
    fs.mkdirSync(path.dirname(name), { recursive: true })
    fs.writeFileSync(name, value)
    return name
  }
  function prepare(folder = copy) {
    write(folder, 'server-config.json', config)
    write(folder, 'app/manage.py', 'old')
    write(folder, 'staged-app/manage.py', 'new')
    for (const base of [root, folder]) {
      write(base, 'postgres-data/PG_VERSION', '16')
      const control = write(base, 'postgres-data/global/pg_control', 'fixture')
      fs.utimesSync(control, 1700000000, 1700000000)
    }
    write(folder, 'state.txt', prepared + '\r\n')
  }
  async function start({ secondary = false, linked, invalidPackage = false } = {}) {
    const notices = [], prompts = [], calls = [], exits = [], logs = [], reads = []
    const mockFS = {
      existsSync: fs.existsSync, readdirSync: fs.readdirSync, realpathSync: fs.realpathSync,
      mkdirSync() {}, // No profile setup.
      lstatSync(file, opts) {
        if (file === linked) return { isDirectory: () => false, isFile: () => false, isSymbolicLink: () => true }
        return fs.lstatSync(file, opts)
      },
      statSync(file, opts) {
        if (invalidPackage && file.startsWith(pkg + path.sep)) return undefined
        return fs.statSync(file, opts)
      },
      readFileSync(file, ...args) {
        if (file.startsWith(root + path.sep)) reads.push(path.relative(root, file))
        return fs.readFileSync(file, ...args)
      },
    }
    const app = Object.assign(new EventEmitter(), {
      isPackaged: true, getPath: name => name === 'exe' ? path.join(pkg, 'bin', 'fixture.exe') : area,
      setName() {}, setPath() {}, setAppUserModelId() {}, requestSingleInstanceLock: () => true,
      whenReady: async () => {}, quit: () => calls.push('quit'), exit: code => exits.push(code),
    })
    const modules = {
      'node:fs': mockFS,
      electron: { app, protocol: { registerSchemesAsPrivileged() {} }, Menu: { setApplicationMenu() {} },
        dialog: {
          showErrorBox: (...args) => notices.push(args),
          showMessageBox: async options => { prompts.push(options.message); return { response: 0 } },
        } },
      './backend.cjs': {
        backendConfig: () => owner ? {} : { DataRoot: root },
        makeBackend() {
          calls.push('backend')
          return { async startLocalOwner() { calls.push('owner'); throw new Error('mock unsupported installation') } }
        },
      },
      './local-owner-edition.cjs': { packagedEdition: () => owner ? 'local-owner' : 'server',
        localOwnerOptions, localOwnerBackend: backend => backend },
      './client-endpoint.cjs': { createClientEndpoint: () => ({ isActivating: () => false }) },
      './startup-presentation.cjs': { startupPresentation: () => ({}) },
      './enterprise-dsh/desktop-tray.cjs': { createDesktopTray: async () => null },
      './local-account.cjs': {}, './connection-protocol.cjs': {}, './cloudflare-publish.cjs': {},
    }
    const argv = ['fixture']
    if (secondary) argv.push('--tradeloom-cua-secondary-inactive=10,10')
    const mod = { exports: {} }
    compileFunction(main, ['require', 'module', '__dirname', 'process', 'console'])(name => {
      if (Object.hasOwn(modules, name)) return modules[name]
      assert.ok(['node:path', 'node:url', 'node:crypto'].includes(name))
      return require(name)
    }, mod, path.dirname(entry), { argv, platform: 'win32', env: { LOCALAPPDATA: area } },
    { error: text => logs.push(text) })
    await mod.exports.start()
    return { notices, prompts, calls, exits, logs, reads }
  }
  return { root, copy, write, prepare, start, configure: () => write(root, 'server-config.json', config) }
}

function inspect(result, root) {
  assert.deepEqual(result.calls, [])
  assert.deepEqual(result.prompts, [])
  assert.deepEqual(result.exits, [64])
  assert.equal(result.notices.length, 1)
  const [title, body] = result.notices[0]
  assert.match(title, /未找到本机服务程序目录/)
  assert.ok(body.includes(root))
  assert.match(body, /同一次升级的程序、数据库和配置/)
  assert.doesNotMatch(body, /private\.invalid|Error:|ENOENT/)
  assert.deepEqual(result.logs, [])
  assert.ok(result.reads.every(file => ['server-config.json', 'state.txt'].includes(path.basename(file))))
  return body
}

for (const owner of [false, true]) {
  test((owner ? 'LocalOwner' : 'Server') + ' missing app shows one inspect-only prepared location before any service action', async t => {
    const f = fixture(t, owner)
    f.configure()
    f.prepare()
    const body = inspect(await f.start(), f.root)
    assert.ok(body.includes(f.copy))
    assert.match(body, /尚未验证能否恢复/)
    assert.ok(!fs.existsSync(path.join(f.root, 'app')))
    assert.equal(fs.readFileSync(path.join(f.copy, 'app/manage.py'), 'utf8'), 'old')
    assert.equal(fs.readFileSync(path.join(f.copy, 'staged-app/manage.py'), 'utf8'), 'new')
  })
}

test('Missing, multiple, stale, linked or incomplete recovery folders never get a suggested path', async t => {
  for (const variant of ['none', 'multiple', 'completed', 'started', 'settings', 'foreign', 'newer', 'control',
    'linked', 'linked-journal', 'missing-stage', 'running']) {
    const f = fixture(t)
    f.configure()
    if (variant !== 'none') f.prepare()
    if (variant === 'multiple') f.prepare(path.join(f.root, 'upgrade-20261219T131415000-00112233'))
    if (variant === 'completed') f.write(f.copy, 'state.txt', 'completed: new application started')
    if (variant === 'started') f.write(f.copy, 'state.txt', 'migration-starting: retain new app')
    if (variant === 'settings') f.write(f.copy, 'server-config.json', '{"install_root":"other"}')
    if (variant === 'foreign') {
      for (const base of [f.root, f.copy]) f.write(base, 'server-config.json', '{"install_root":"other"}')
      f.write(f.copy, 'state.txt', prepared)
    }
    if (variant === 'newer') fs.utimesSync(path.join(f.copy, 'state.txt'), 1700000010, 1700000010)
    if (variant === 'control') fs.utimesSync(path.join(f.root, 'postgres-data/global/pg_control'), 1700001234, 1700001234)
    if (variant === 'missing-stage') fs.unlinkSync(path.join(f.copy, 'staged-app/manage.py'))
    if (variant === 'running') f.write(f.root, 'postgres-data/postmaster.pid', 'mock')
    const linked = variant === 'linked' ? f.copy : variant === 'linked-journal' ? path.join(f.copy, 'state.txt') : undefined
    const result = await f.start({ linked })
    const body = inspect(result, f.root)
    assert.match(body, /未能确认对应的升级副本/, variant)
    // The required data-root line may itself contain a folder named upgrade-123.
    assert.doesNotMatch(body.replaceAll(f.root, '<data-root>'), /upgrade-\d/, variant)
    if (linked) assert.deepEqual(result.reads, [])
  }
})

test('Secondary mode stays noninteractive and does not print any private path', async t => {
  const f = fixture(t, true)
  f.configure()
  f.prepare()
  const result = await f.start({ secondary: true })
  assert.deepEqual(result.calls, [])
  assert.deepEqual(result.notices, [])
  assert.deepEqual(result.prompts, [])
  assert.deepEqual(result.exits, [64])
  assert.deepEqual(result.reads, [])
  assert.equal(result.logs.length, 1)
  assert.ok(!result.logs[0].includes(f.root) && !result.logs[0].includes(copyName))
})

test('A first launch with no configuration still reaches the owner backend', async t => {
  const f = fixture(t, true)
  const result = await f.start()
  assert.deepEqual(result.calls, ['backend', 'owner'])
  assert.match(result.notices[0][0], /无法打开织贸本机老板版/) // Expected fixture backend error.
})

test('An existing older app retains the consent prompt and incomplete packages still fail first', async t => {
  const f = fixture(t)
  f.configure()
  f.prepare()
  const invalid = await f.start({ invalidPackage: true })
  assert.match(invalid.notices[0][0], /安装文件不完整/)
  assert.deepEqual(invalid.calls, [])
  f.write(f.root, 'app/manage.py', 'existing')
  const normal = await f.start()
  assert.deepEqual(normal.prompts, ['需要更新这台电脑上的企业服务端'])
  assert.deepEqual(normal.notices, [])
  assert.deepEqual(normal.calls, ['backend', 'quit'])
})
