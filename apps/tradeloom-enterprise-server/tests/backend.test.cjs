'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const { backendConfig, configuredConsoleOrigin, createStartupOutputParser, isReady, isStartupProgressStage, localConsoleOrigin, payloadFor, permitsConsoleRequest, publicBackupResult, publicResult } = require('../backend.cjs')
const { checkEndpoint, createClientEndpoint, verifiedCompanyLink } = require('../client-endpoint.cjs')
const { localAccountAuthority } = require('../local-account.cjs')
const { localOwnerBackend, localOwnerConsoleOrigin, localOwnerFolderFile, localOwnerOptions, localOwnerPaths, packagedEdition } = require('../local-owner-edition.cjs')

test('Local Owner uses a dedicated process-scoped data/profile identity and rejects split roots', t => {
  const os = require('node:os')
  const path = require('node:path')
  const fs = require('node:fs')
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'tl-local-owner-identity-'))
  t.after(() => fs.rmSync(root, { recursive: true, force: true }))
  const paths = localOwnerPaths(root)
  assert.equal(paths.dataRoot, path.join(root, 'TradeLoomLocalOwner', 'Data'))
  assert.equal(paths.profileRoot, path.join(root, 'TradeLoomLocalOwner', 'Profile'))
  const packageRoot = path.join(root, 'package')
  fs.mkdirSync(packageRoot)
  assert.deepEqual(localOwnerOptions({ RuntimeSource: path.join(packageRoot, 'enterprise-runtime-bundle'), Port: '28924' }, root, packageRoot), {
    RuntimeSource: path.join(packageRoot, 'enterprise-runtime-bundle'), Port: '28924',
    DataRoot: paths.dataRoot, ProfileRoot: paths.profileRoot,
  })
  assert.throws(() => localOwnerOptions({ RuntimeSource: path.join(packageRoot, 'enterprise-runtime-bundle'), DataRoot: path.join(root, 'TradeLoomEnterpriseServer') }, root, packageRoot), /Do not point it at another Server installation/)
  assert.throws(() => localOwnerOptions({ RuntimeSource: path.join(root, 'another-runtime') }, root, packageRoot), /packaged runtime/)
  assert.equal(localOwnerConsoleOrigin('http://127.0.0.1:28924/enterprise/console/'), 'http://127.0.0.1:28924')
  for (const value of ['https://public.fixture.test/enterprise/console/', 'http://localhost:28924/enterprise/console/',
    'http://127.1:28924/enterprise/console/', 'http://127.0.0.1:80/enterprise/console/']) {
    assert.equal(localOwnerConsoleOrigin(value), null, value)
  }
  fs.writeFileSync(path.join(packageRoot, 'local-owner-edition.json'), '{"format":1,"edition":"local-owner"}', 'utf8')
  assert.equal(packagedEdition(packageRoot, true), 'local-owner')
  assert.equal(packagedEdition(packageRoot, false), 'server')
})

test('Local Owner folder bindings are restricted to one installation, owner and canvas', () => {
  const profile = require('node:os').tmpdir()
  const uuid = 'df42f2af-06ed-4d13-85fd-d447e39116e1'
  const other = 'af42f2af-06ed-4d13-85fd-d447e39116e1'
  const binding = (origin = 'http://127.0.0.1:27418', company = uuid, scope = 'a'.repeat(64), canvas = uuid) =>
    localOwnerFolderFile(profile, origin, company, scope, canvas)
  assert.equal(require('node:path').dirname(binding()), require('node:path').normalize(profile))
  assert.notEqual(binding(), binding('http://127.0.0.1:27419'))
  assert.notEqual(binding(), binding(undefined, other))
  assert.notEqual(binding(), binding(undefined, undefined, 'b'.repeat(64)))
  assert.notEqual(binding(), binding(undefined, undefined, undefined, other))
  assert.equal(binding('https://example.test'), null)
  assert.equal(binding(undefined, '../folder'), null)
  assert.equal(binding(undefined, undefined, undefined, '../folder'), null)
})

test('Local Owner blocks start and publication when its isolated root has public HTTPS enabled', async t => {
  const fs = require('node:fs/promises')
  const { join } = require('node:path')
  const root = await fs.mkdtemp(join(require('node:os').tmpdir(), 'tl-local-owner-public-'))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  let called = []
  const backend = Object.assign(async action => { called.push(action); return { ok: true } }, {
    statusWithConsoleTarget: async () => ({ ok: true }),
  })
  const guarded = localOwnerBackend(backend, root)
  assert.deepEqual(await guarded('start'), { ok: true })
  await fs.writeFile(join(root, 'server-config.json'), JSON.stringify({ https_enabled: true, external_https_url: 'https://fixture.invalid' }))
  for (const action of ['start', 'manage-start', 'manage-restart', 'manage-activate-https', 'company-save']) {
    const result = await guarded(action)
    assert.equal(result.ok, false, action)
    assert.equal(result.stage, 'local-owner-policy', action)
  }
  assert.deepEqual(called, ['start'])
  assert.deepEqual(await guarded('status'), { ok: true })
  assert.deepEqual(await guarded('manage-stop'), { ok: true })
  assert.deepEqual(called, ['start', 'status', 'manage-stop'])
})

test('Local Owner asks before cold upgrade, checks the installation again and never upgrades a fresh launch', async t => {
  const fs = require('node:fs/promises')
  const { join } = require('node:path')
  const root = await fs.mkdtemp(join(require('node:os').tmpdir(), 'tl-local-owner-upgrade-'))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  const started = { origin: 'http://127.0.0.1:27417' }
  let upgrades = 0
  const backend = {
    startLocalOwner: async onProgress => { onProgress('postgresql'); return started },
    upgradeLocalOwner: async () => { upgrades++; return started },
  }
  const guarded = localOwnerBackend(backend, root)
  const steps = []
  assert.equal(await guarded.startLocalOwner(() => assert.fail('fresh startup prompted'), step => steps.push(step)), started)
  assert.deepEqual(steps, ['postgresql'])
  backend.startLocalOwner = async () => ({ upgradeRequired: true })
  assert.equal(await guarded.startLocalOwner(), null)
  assert.equal(await guarded.startLocalOwner(async () => false), null)
  assert.equal(await guarded.startLocalOwner(async () => 'yes'), null)
  assert.equal(upgrades, 0)
  assert.equal(await guarded.startLocalOwner(async () => true), started)
  assert.equal(upgrades, 1)
  await assert.rejects(guarded.startLocalOwner(async () => {
    await fs.writeFile(join(root, 'server-config.json'), JSON.stringify({ https_enabled: true }))
    return true
  }), /private HTTP/)
  assert.equal(upgrades, 1)
  assert.throws(() => payloadFor('upgradeLocalOwner', { confirmed: true }))
})

test('Local Owner progress is forwarded only through the same guarded start operation', async t => {
  const fs = require('node:fs/promises')
  const { join } = require('node:path')
  const root = await fs.mkdtemp(join(require('node:os').tmpdir(), 'tl-local-owner-progress-'))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  const calls = []
  const backend = Object.assign(async action => { calls.push(['invoke', action]); return { ok: true } }, {
    startWithProgress: async onProgress => { calls.push(['progress']); onProgress('postgresql'); return { ok: true } },
  })
  const guarded = localOwnerBackend(backend, root)
  const progress = []
  assert.deepEqual(await guarded.startWithProgress(stage => progress.push(stage)), { ok: true })
  assert.deepEqual(progress, ['postgresql'])
  assert.deepEqual(calls, [['progress']])

  await fs.writeFile(join(root, 'server-config.json'), JSON.stringify({ https_enabled: true }))
  assert.equal((await guarded.startWithProgress(stage => progress.push(stage))).stage, 'local-owner-policy')
  assert.deepEqual(calls, [['progress']], 'the LocalOwner public-HTTPS guard must run before forwarding progress')
})

test('copy phases require fresh startup and preserve the terminal result across split lines', () => {
  const stages = []
  const parser = createStartupOutputParser(stage => stages.push(stage))
  for (const code of ['runtime-packages', 'runtime-database', 'runtime-files', 'runtime-database',
    'runtime-packages', 'runtime-packages', 'application', 'runtime-files', 'runtime-database',
    'postgresql', 'application', 'business-data', 'pages-access', 'web-service']) {
    for (const chunk of ['TL_SERVER_STAGE:' + code.slice(0, 5), code.slice(5) + '\r', '\n']) {
      assert.equal(parser.push(chunk).done, false)
    }
  }
  assert.deepEqual(stages, ['runtime-files', 'runtime-packages', 'runtime-database', 'postgresql',
    'application', 'business-data', 'pages-access', 'web-service'])
  assert.deepEqual(parser.push('{"ok":true}\n'), { done: true, line: '{"ok":true}' })
  assert.equal(isStartupProgressStage('runtime-packages:private'), false)
})

test('copy phases pass only fixed codes through preload and stop on unsubscribe', () => {
  const ipcRenderer = new (require('node:events').EventEmitter)()
  let api
  const source = require('node:fs').readFileSync(require.resolve('../preload.cjs'), 'utf8')
  require('node:vm').compileFunction(source, ['require'])(() => ({
    ipcRenderer, contextBridge: { exposeInMainWorld: (_, value) => { api = value } },
  }))
  const received = []
  const unsubscribe = api.onStartupProgress((...args) => received.push(args))
  function send(stage) { ipcRenderer.emit('tl-server:startup-progress', {}, { stage, detail: 'private' }) }
  for (const stage of ['runtime-packages', 'runtime-database', 'runtime-database:private', 'constructor']) send(stage)
  unsubscribe()
  send('runtime-packages')
  assert.deepEqual(received, [['runtime-packages'], ['runtime-database']])
})

test('warm start reports storage and page preparation in order and drops premature stages', () => {
  const stages = []
  const parser = createStartupOutputParser(stage => stages.push(stage))
  for (const name of ['postgresql', 'pages-access', 'application', 'business-data', 'business-data',
    'web-service', 'pages-access', 'application', 'web-service']) {
    assert.equal(parser.push('TL_SERVER_STAGE:' + name + '\r\n').done, false)
  }
  assert.deepEqual(stages, ['postgresql', 'application', 'business-data', 'pages-access', 'web-service'])
  assert.equal(parser.push('{"ok":true}\n').line, '{"ok":true}')
})

test('opt-in startup output parser handles chunk boundaries, bounded result lines, and monotone known stages', () => {
  const stages = []
  const parser = createStartupOutputParser(stage => stages.push(stage))
  assert.deepEqual(parser.push('TL_SERVER_STAGE:runtime-'), { done: false, line: null })
  const parsed = parser.push([
    'files\r\nTL_SERVER_STAGE:postgresql\r\nTL_SERVER_STAGE:postgresql\n',
    'TL_SERVER_STAGE:web-service\nTL_SERVER_STAGE:application\nTL_SERVER_STAGE:application\n',
    'TL_SERVER_STAGE:web-service\n{"ok":true}\nignored\n',
  ].join(''))
  assert.deepEqual(stages, ['runtime-files', 'postgresql', 'application', 'web-service'])
  assert.deepEqual(parsed, { done: true, line: '{"ok":true}' })
  assert.equal(isStartupProgressStage('web-service'), true)
  assert.equal(isStartupProgressStage('private-error-path'), false)

  const oversizedWithNewline = createStartupOutputParser(() => {}).push('x'.repeat(16385) + '\n{"ok":true}\n')
  assert.deepEqual(oversizedWithNewline, { done: true, line: null })
  const oversizedAtEof = createStartupOutputParser(() => {})
  oversizedAtEof.push('x'.repeat(16385))
  assert.deepEqual(oversizedAtEof.close(), { done: true, line: null })
  const boundedAtEof = createStartupOutputParser(() => {})
  boundedAtEof.push('x'.repeat(16384))
  assert.equal(boundedAtEof.close().line.length, 16384)
  const unknown = createStartupOutputParser(() => stages.push('unexpected')).push('TL_SERVER_STAGE:unknown\n{"ok":true}\n')
  assert.deepEqual(unknown, { done: true, line: 'TL_SERVER_STAGE:unknown' })
  assert.deepEqual(stages, ['runtime-files', 'postgresql', 'application', 'web-service'])
})

test('startup progress IPC is limited to the same trusted window and active start call', async () => {
  const { EventEmitter } = require('node:events')
  const { readFileSync } = require('node:fs')
  const { createRequire } = require('node:module')
  const { dirname, join } = require('node:path')
  const { pathToFileURL } = require('node:url')
  const { compileFunction } = require('node:vm')
  const entry = require.resolve('../main.cjs')
  const load = createRequire(entry)
  const backendModule = load('./backend.cjs')
  const mainFrameUrl = pathToFileURL(join(dirname(entry), 'index.html')).href
  const sent = []
  let ipcHandler
  class FixtureWindow extends EventEmitter {
    constructor() {
      super()
      this.webContents = Object.assign(new EventEmitter(), {
        mainFrame: { url: mainFrameUrl },
        session: { setPermissionRequestHandler() {}, setPermissionCheckHandler() {} },
        setWindowOpenHandler() {}, send: (channel, value) => sent.push([channel, value]), isDestroyed: () => false,
      })
    }
    isDestroyed() { return false }
    loadFile() { return Promise.resolve() }
  }
  const electron = {
    app: {}, BrowserWindow: FixtureWindow, Menu: {}, WebContentsView: class {}, clipboard: {}, dialog: {},
    ipcMain: { handle: (_channel, handler) => { ipcHandler = handler }, removeHandler() {} }, session: {},
  }
  let startProgressCalls = 0
  let ordinaryCalls = 0
  const backend = Object.assign(async () => { ordinaryCalls++; return { ok: true } }, {
    startWithProgress: async onProgress => {
      startProgressCalls++
      onProgress('runtime-files')
      onProgress('runtime-packages')
      onProgress('runtime-database')
      onProgress('unexpected-path')
      onProgress('postgresql')
      return { ok: true, message: 'prepared' }
    },
  })
  const instance = { exports: {} }
  compileFunction(readFileSync(entry, 'utf8'), ['require', 'module', '__dirname'])(
    name => name === 'electron' ? electron : name === './backend.cjs' ? backendModule : load(name),
    instance, dirname(entry))
  const openedWindow = instance.exports.openServerWindow(backend, { show: false })
  const wc = openedWindow.webContents
  const result = await ipcHandler({ sender: wc, senderFrame: wc.mainFrame }, 'start')
  assert.deepEqual(result, { ok: true, message: 'prepared' })
  assert.deepEqual(sent, [
    ['tl-server:startup-progress', { stage: 'runtime-files' }],
    ['tl-server:startup-progress', { stage: 'runtime-packages' }],
    ['tl-server:startup-progress', { stage: 'runtime-database' }],
    ['tl-server:startup-progress', { stage: 'postgresql' }],
  ])
  assert.equal(startProgressCalls, 1)

  const refused = await ipcHandler({ sender: wc, senderFrame: { url: mainFrameUrl } }, 'start')
  assert.equal(refused.ok, false)
  assert.equal(startProgressCalls, 1, 'a second frame cannot call the backend or emit progress')
  const status = await ipcHandler({ sender: wc, senderFrame: wc.mainFrame }, 'status')
  assert.deepEqual(status, { ok: true })
  assert.equal(ordinaryCalls, 1, 'other actions retain the ordinary backend route')
  assert.equal(sent.length, 4, 'other actions cannot emit startup progress')
})

test('PowerShell startup stages are opt-in and align with install, database, application, and web boundaries', () => {
  const fs = require('node:fs')
  const path = require('node:path')
  const repo = path.resolve(__dirname, '../../..')
  const serverBackend = fs.readFileSync(path.join(repo, 'scripts/ServerGuiBackend.ps1'), 'utf8')
  const install = fs.readFileSync(path.join(repo, 'scripts/Install-EnterpriseServer.ps1'), 'utf8')
  const start = fs.readFileSync(path.join(repo, 'scripts/Start-EnterpriseServer.ps1'), 'utf8')

  assert.match(serverBackend, /if \(\$EmitStartupStages -and \$Action -cne 'start'\)/)
  const runtimeFilesStage = serverBackend.indexOf("Write-ServerStartupStage 'runtime-files'")
  const installerFlag = serverBackend.indexOf('$installArgs.EmitStartupStages = $true', runtimeFilesStage)
  const installerInvoke = serverBackend.indexOf("'Install-EnterpriseServer.ps1') @installArgs", installerFlag)
  assert.ok(runtimeFilesStage >= 0 && installerFlag > runtimeFilesStage && installerInvoke > installerFlag)
  assert.match(serverBackend, /ReadLineAsync\(\)/)
  assert.match(serverBackend, /TL_SERVER_STAGE:\(runtime-files\|postgresql\|application\|business-data\|pages-access\|web-service\)/)
  assert.match(serverBackend, /540000 - \[int\]\[Math\]::Floor\(\$startupTimer\.Elapsed\.TotalMilliseconds\)/)
  assert.ok(install.includes("$EmitStartupStages -and $Stage -cin @('runtime-packages', 'runtime-database', 'postgresql', 'application')"))
  assert.ok(/Write-InstallStartupStage 'runtime-packages'\s+Copy-InstallRuntimeDirectory \$sourceRuntime\.Packages /.test(install))
  assert.ok(/Write-InstallStartupStage 'runtime-database'\s+Copy-InstallRuntimeDirectory \$sourceRuntime\.Postgres /.test(install))
  assert.match(install, /Write-InstallStartupStage 'postgresql'[\s\S]*?Invoke-Checked \(Join-Path \$pgBin 'initdb\.exe'\)/)
  assert.match(install, /Write-InstallStartupStage 'application'[\s\S]*?manage\.py', 'check'/)
  assert.match(install, /\$startArgs\.StartupProgressPrepared = \$true/)
  assert.match(start, /StartupProgressPrepared[\s\S]*?Write-StartStartupStage 'postgresql'[\s\S]*?Ensure-EnterprisePostgres/)
  assert.match(start, /Write-StartStartupStage 'application'[\s\S]*?Push-Location \$appRoot/)
  assert.match(start, /Write-StartStartupStage 'business-data'[\s\S]*?Invoke-EnterpriseIntakeAndMigration[\s\S]*?Write-StartStartupStage 'pages-access'[\s\S]*?prepare_enterprise_assets_and_groups/)
  assert.match(start, /Write-StartStartupStage 'web-service'[\s\S]*?Start-Process -FilePath \$python/)
  assert.match(start, /if \(\$EmitStartupStages -and \(\$EnableHttps -or \$DisableHttps -or \$VerifyExternalHttps -or \$RecoveryInvocation\)\)/)
})

test('GUI start reuses only a healthy owned loopback HTTP installation with child preconditions present', () => {
  const fs = require('node:fs')
  const path = require('node:path')
  const repo = path.resolve(__dirname, '../../..')
  const backend = fs.readFileSync(path.join(repo, 'scripts/ServerGuiBackend.ps1'), 'utf8')
  const guard = backend.slice(backend.indexOf('function Test-WarmLocalHttpReuse'), backend.indexOf('function Read-NativeAccountScope'))
  assert.match(guard, /\$Action -cne 'start'.*\$management/)
  assert.match(guard, /\$State\.running -and \$State\.healthy -and \$State\.database_running/)
  assert.match(backend, /web_process_kind=\$owned/)
  assert.match(guard, /\$State\.web_process_kind -cne 'waitress'/)
  assert.match(guard, /Get-EnterpriseHttpsEnabled -Configuration \$State\.config/)
  assert.match(guard, /\$webListeners\.Count -ne 1[\s\S]*?LocalAddress -ne '127\.0\.0\.1'[\s\S]*?OwningProcess/)
  assert.match(guard, /service-secrets\.json/)
  assert.match(guard, /ConvertFrom-Json/)
  assert.match(guard, /pg_ctl\.exe/)
  assert.match(guard, /Join-Path \$DataRoot 'logs'\) -PathType Container/)
  assert.match(backend, /\$warmLocalHttpReuseReady = -not \$freshInstallReady -and \(Test-WarmLocalHttpReuse \$state \$root\)/)
  assert.match(backend, /if \(-not \(\$freshInstallReady -or \$warmLocalHttpReuseReady\)\)/)
})

test('Local Owner reads PowerShell UTF-8 BOM config while keeping malformed config fail-closed', async t => {
  const fs = require('node:fs/promises')
  const { join } = require('node:path')
  const root = await fs.mkdtemp(join(require('node:os').tmpdir(), 'tl-local-owner-bom-'))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  const calls = []
  const guarded = localOwnerBackend(async action => { calls.push(action); return { ok: true } }, root)
  const writeBomConfig = value => fs.writeFile(join(root, 'server-config.json'), Buffer.concat([
    Buffer.from([0xEF, 0xBB, 0xBF]), Buffer.from(JSON.stringify({ https_enabled: value }), 'utf8'),
  ]))

  await writeBomConfig(false)
  assert.deepEqual(await guarded('start'), { ok: true }, 'BOM-prefixed local HTTP config remains startable')
  await writeBomConfig(true)
  assert.equal((await guarded('start')).stage, 'local-owner-policy', 'BOM-prefixed public HTTPS config is refused')
  await fs.writeFile(join(root, 'server-config.json'), Buffer.concat([Buffer.from([0xEF, 0xBB, 0xBF]), Buffer.from('{bad', 'utf8')]))
  assert.equal((await guarded('start')).stage, 'local-owner-policy', 'malformed config still fails closed')
  assert.deepEqual(calls, ['start'])
})

test('Local Owner opens only the same-install loopback target and keeps the session on protected mode switches', async t => {
  const { EventEmitter } = require('node:events')
  const Module = require('node:module')
  const originalLoad = Module._load
  const session = {
    cookies: { cleared: 0, async get() { return [] }, async set(cookie) { this.owner = cookie } },
    webRequest: { onBeforeRequest() {} },
    async clearStorageData() { this.cookies.cleared++ },
    setPermissionRequestHandler() {}, setPermissionCheckHandler() {},
  }
  let parent
  class WebContents extends EventEmitter {
    constructor() { super(); this.mainFrame = { url: '' }; this.session = session }
    getURL() { return this.mainFrame.url }
    isDestroyed() { return false }
    setWindowOpenHandler() {}
    async loadURL(url) { this.mainFrame.url = url }
  }
  class BrowserWindow extends EventEmitter {
    constructor() { super(); this.webContents = new WebContents(); parent = this }
    isDestroyed() { return this.closed === true }
    async loadURL(url) { await this.webContents.loadURL(url) }
    hide() {}
    setMenu() {}
    destroy() { this.closed = true; this.emit('closed') }
  }
  const electron = { app: { getPath: () => require('node:os').tmpdir() }, BrowserWindow,
    Menu: { buildFromTemplate: () => ({}) }, session: { fromPartition: () => session } }
  Module._load = function(request, parentModule, isMain) {
    if (request === 'electron') return electron
    return originalLoad.call(this, request, parentModule, isMain)
  }
  let main
  try { main = require('../main.cjs') }
  finally { Module._load = originalLoad }
  const ready = { ok: true, installed: true, running: true, healthy: true, database_running: true, has_admin: true, smtp_configured: true,
    smtp_from_email: 'owner@fixture.test', admin_email_state: 'ready', console_target: 'https://public.fixture.test',
    local_console_target: 'http://127.0.0.1:27417/enterprise/console/' }
  let opened = []
  const backend = Object.assign(async () => { throw new Error('unexpected backend action') }, {
    statusWithConsoleTarget: async () => ready,
    localConsoleTarget: async () => { throw new Error('warm Local Owner status already contains its verified loopback target') },
    consoleTarget: async () => { throw new Error('Local Owner must not read or open the public target') },
  })
  assert.equal(await main.openInstalledSignIn(backend, async origin => { opened.push(origin) }, 'unused', async () => null, { localOwner: true }), true)
  assert.deepEqual(opened, ['http://127.0.0.1:27417'])

  opened = []
  backend.localConsoleTarget = async () => undefined
  let starts = 0
  const noLoopbackTarget = { ...ready, local_console_target: undefined }
  backend.statusWithConsoleTarget = async () => noLoopbackTarget
  const refusedBackend = Object.assign(async action => { if (action === 'start') starts++; return noLoopbackTarget }, backend)
  assert.equal(await main.openInstalledSignIn(refusedBackend, async origin => { opened.push(origin) }, 'unused', async () => null, { localOwner: true }), false)
  assert.deepEqual(opened, [])
  assert.equal(starts, 0, 'a public-only or unverified target cannot reach the manual start fallback')
  await assert.rejects(main.openLocalConsole('https://public.fixture.test', true, async () => null,
    undefined, undefined, undefined, 'local-owner'), /loopback server/)

  const shells = []
  const openWorkbench = async options => {
    const shell = new EventEmitter()
    shell.options = options
    shell.destroyed = false
    shell.isDestroyed = () => shell.destroyed
    shell.destroy = () => { shell.destroyed = true; shell.emit('closed') }
    shells.push(shell)
    return shell
  }
  const portal = await main.openLocalConsole('http://127.0.0.1:27417', true, openWorkbench,
    undefined, undefined, backend, 'local-owner', 's'.repeat(32))
  parent = portal
  assert.equal(portal.webContents.mainFrame.url, 'http://127.0.0.1:27417/enterprise/')
  assert.equal(session.cookies.owner.httpOnly, true)
  assert.equal(session.cookies.owner.sameSite, 'strict')
  assert.equal(session.cookies.owner.domain, undefined)
  portal.webContents.emit('did-finish-load')
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(shells[0].options.mode, 'personal')
  assert.equal(shells[0].options.requireOwner, true)
  assert.equal(shells[0].options.origin, 'http://127.0.0.1:27417')
  assert.equal(shells[0].options.nativeAccountAuthority.stockTools, true)
  const first = shells[0]
  assert.equal(await first.options.onEditionSwitch('server'), true)
  const second = shells[1]
  assert.equal(second.options.mode, 'server')
  assert.equal(second.options.session, session)
  assert.equal(second.options.nativeAccountAuthority.stockTools, false)
  assert.equal(await second.options.onEditionSwitch('personal'), true)
  assert.equal(shells[2].options.mode, 'personal')
  assert.equal(shells[2].options.session, session)
  assert.equal(shells[2].options.nativeAccountAuthority.stockTools, true)
  first.destroy()
  second.destroy()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(session.cookies.cleared, 0, 'intentional successor switches never clear the verified login session')
  shells[2].destroy()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(session.cookies.cleared, 1)
  assert.equal(portal.isDestroyed(), true, 'closing LocalOwner exits without opening TradeLoom login')
  for (const shell of shells) if (!shell.isDestroyed()) shell.destroy()
  t.after(() => {
    for (const shell of shells) if (!shell.isDestroyed()) shell.destroy()
    if (portal && !portal.isDestroyed()) portal.destroy()
  })
})

test('completed Cloudflare reuse verifies the existing company and leaves publishing untouched', async t => {
  const fs = require('node:fs/promises')
  const { EventEmitter } = require('node:events')
  const { tmpdir } = require('node:os')
  const { join } = require('node:path')
  const { pathToFileURL } = require('node:url')
  const dataRoot = await fs.mkdtemp(join(tmpdir(), 'tl-completed-publish-'))
  t.after(() => fs.rm(dataRoot, { recursive: true, force: true }))
  const journalPath = join(dataRoot, 'cloudflare-publish.json')
  const origin = 'https://workbench.fixture.test'
  const company = { product: 'tradeloom-enterprise', protocol: 1, companyId: 'df42f2af-06ed-4d13-85fd-d447e39116e1', companyName: '合成公司' }
  const journal = {
    hostname: 'workbench.fixture.test', zoneId: 'a'.repeat(32), accountId: 'b'.repeat(32),
    origin: 'http://127.0.0.1:27417', name: 'tradeloom-' + 'c'.repeat(32),
    tunnelAttempted: true, tunnelId: 'df42f2af-06ed-4d13-85fd-d447e39116e1', configVerified: true,
    dnsAttempted: true, dnsId: 'd'.repeat(32),
  }
  let contents
  let invoke
  let publicCompany = company
  let unavailableUrl
  let deniedUrl
  let rejectedReads = 0
  let attemptedActivation = 0
  const denials = []
  const copies = []
  class TestWindow extends EventEmitter {
    constructor() {
      super()
      contents = Object.assign(new EventEmitter(), {
        mainFrame: {}, setWindowOpenHandler() {},
        session: { setPermissionRequestHandler() {}, setPermissionCheckHandler() {} },
        ipc: { handle: (_channel, handler) => { invoke = handler } },
      })
      this.webContents = contents
    }
    async loadFile(file) { contents.mainFrame.url = pathToFileURL(file).href }
    isDestroyed() { return false }
    removeMenu() {}
    show() {}
  }
  const reads = []
  let currentOrigin = origin
  let switchAfterPublicRead = false
  const backend = async action => {
    reads.push(action)
    const status = { ok: true, running: true, healthy: true, console_target: currentOrigin + '/enterprise/console/' }
    if (action === 'company-read') return { ...status, company }
    assert.equal(action, 'manage-status')
    return status
  }
  backend.consoleTarget = () => assert.fail('redundant installation read')
  const unexpected = () => {
    attemptedActivation++
    assert.fail('completed reuse must not prepare, lock, or activate publishing')
  }
  const open = createClientEndpoint({
    BrowserWindow: TestWindow, clipboard: { writeText: link => copies.push(link) },
    dialog: { showMessageBox: unexpected }, backend, dataRoot, configuredConsoleOrigin,
    preparePublish: unexpected, connector: unexpected, acquirePublishLock: unexpected,
    session: { fromPartition: () => ({ fetch: async url => {
      if (deniedUrl) denials.push(url)
      if (url === deniedUrl) return {
        url, status: 403, headers: new Headers({ 'content-type': 'application/json' }),
        get body() { rejectedReads++; throw new Error('rejected body') },
      }
      if (url === unavailableUrl) return {
        url, status: 530, headers: new Headers(),
        get body() { assert.fail('an HTTP 530 body must never be read') },
      }
      if (url === origin + '/api/health') return Response.json({ status: 'ok', database: 'postgresql', database_ok: true })
      assert.equal(url, origin + '/api/connection-info/')
      if (switchAfterPublicRead) currentOrigin = 'https://other.fixture.test'
      return Response.json(publicCompany)
    } }) },
  })
  assert.equal(await open({ parent: Object.assign(new EventEmitter(), { isDestroyed: () => false }), origin, authorize: async () => true, onActivationResult: unexpected }), true)
  const event = { sender: contents, senderFrame: contents.mainFrame }
  assert.deepEqual(reads, [], 'show the empty editor before starting local reads')
  assert.equal((await invoke(event, 'copy')).ok, false)
  currentOrigin = 'https://other.fixture.test'
  const denied = await invoke(event, 'read')
  assert.equal(denied.ok, false)
  assert.equal(denied.company, undefined)
  assert.equal((await invoke(event, 'copy')).ok, false)
  assert.equal(copies.length, 0)
  assert.deepEqual(reads.splice(0), ['company-read'])
  currentOrigin = origin
  assert.equal((await invoke(event, 'read')).reusePublished, false)
  assert.match((await invoke(event, 'copy')).message, /已复制公司连接/)
  assert.deepEqual(reads, ['company-read', 'company-read', 'manage-status'])
  switchAfterPublicRead = true
  assert.equal((await invoke(event, 'copy')).ok, false)
  assert.equal(copies.length, 1)
  switchAfterPublicRead = false
  currentOrigin = origin
  unavailableUrl = origin + '/api/health'
  assert.match((await invoke(event, 'probe', origin)).message, /公网健康检查收到 HTTP 530/)
  assert.match((await invoke(event, 'copy')).message, /公网健康检查收到 HTTP 530/)
  assert.equal(copies.length, 1)
  unavailableUrl = undefined
  await fs.writeFile(journalPath, JSON.stringify({ ...journal, hostname: 'other.fixture.test' }))
  assert.equal((await invoke(event, 'read')).reusePublished, false)
  await fs.writeFile(journalPath, JSON.stringify({ ...journal, configVerified: false }))
  assert.equal((await invoke(event, 'read')).reusePublished, false)
  await fs.writeFile(journalPath, JSON.stringify({ ...journal, futureMetadata: true }))
  assert.equal((await invoke(event, 'read')).reusePublished, true)
  assert.match((await invoke(event, 'copy')).message, /已验证当前 HTTPS 服务和公司身份/)
  assert.deepEqual(copies, Array(2).fill(origin + '#company=' + company.companyId))
  const savedJournal = await fs.readFile(journalPath)
  unavailableUrl = origin + '/api/connection-info/'
  const outage = await invoke(event, 'copy')
  assert.equal(outage.ok, false)
  assert.match(outage.message, /公网公司身份检查收到 HTTP 530/)
  assert.equal(copies.length, 2)
  assert.deepEqual(await fs.readFile(journalPath), savedJournal)
  unavailableUrl = undefined
  const readOffset = reads.length
  deniedUrl = origin + '/api/health'
  const probeDenied = await invoke(event, 'probe', origin)
  const healthDenied = await invoke(event, 'copy')
  deniedUrl = origin + '/api/connection-info/'
  const refused = await invoke(event, 'copy')
  assert.deepEqual([probeDenied.ok, healthDenied.ok, refused.ok], [false, false, false])
  assert.deepEqual(denials, [...Array(3).fill(origin + '/api/health'), deniedUrl])
  assert.deepEqual(reads.slice(readOffset), ['manage-status', 'company-read', 'company-read'])
  assert.equal(rejectedReads, 0)
  assert.equal(attemptedActivation, 0)
  assert.equal(copies.length, 2)
  assert.deepEqual(await fs.readFile(journalPath), savedJournal)
  const healthMessage = '公网健康检查收到 HTTP 403，请求被拒绝。请核对企业地址，并联系管理员检查访问策略。'
  assert.deepEqual([probeDenied.message, healthDenied.message, refused.message],
    [healthMessage, healthMessage, '公网公司身份检查收到 HTTP 403，请求被拒绝。请核对企业地址，并联系管理员检查访问策略。'])
  deniedUrl = undefined
  publicCompany = { ...company, companyName: '其他公司' }
  assert.equal((await invoke(event, 'copy')).ok, false)
  publicCompany = company
  await fs.unlink(journalPath)
  assert.equal((await invoke(event, 'copy')).ok, false)
  assert.equal(copies.length, 2)
})

test('Server reports a plain 403 without consuming its body or changing challenge and redirect handling', async () => {
  const origin = 'https://workbench.fixture.test'
  const url = origin + '/api/health'
  let reads = 0
  const response = {
    status: 403, url, headers: new Headers(),
    get body() { reads++; throw new Error('rejected body') },
  }
  const result = await checkEndpoint(origin, async (target, options) => {
    assert.equal(target, url)
    assert.equal(options.redirect, 'error')
    assert.equal(options.credentials, 'omit')
    assert.equal(options.cache, 'no-store')
    return response
  })
  assert.deepEqual(result, { ok: false, message: '公网健康检查收到 HTTP 403，请求被拒绝。请核对企业地址，并联系管理员检查访问策略。' })
  for (const change of [
    { redirected: true }, { url: 'https://other.fixture.test/api/health' },
    { headers: new Headers({ 'cf-mitigated': 'unknown' }) },
    { headers: new Headers({ 'cf-mitigated': 'challenge' }) },
  ]) {
    const answer = await checkEndpoint(origin, async () => Object.assign(Object.create(response), change))
    assert.equal(answer.ok, false)
    assert.doesNotMatch(answer.message, /HTTP 403/)
    assert.equal(answer.message.includes('Cloudflare 网页验证'), change.headers?.get('cf-mitigated') === 'challenge')
  }
  assert.equal(reads, 0)
})

test('Server endpoint checks do not classify redirected or challenged HTTP 530 as a direct outage', async () => {
  const origin = 'https://workbench.fixture.test'
  const endpoint = origin + '/api/health'
  for (const response of [
    { status: 530, url: endpoint, redirected: true, headers: new Headers() },
    { status: 530, url: 'https://other.fixture.test/api/health', headers: new Headers() },
    { status: 530, url: endpoint, headers: new Headers({ 'cf-mitigated': 'challenge' }) },
  ]) {
    const result = await checkEndpoint(origin, async () => response)
    assert.equal(result.ok, false)
    assert.doesNotMatch(result.message, /530/)
  }
})

test('setup distinguishes login failure stages and allows a later manual open', async () => {
  const { EventEmitter } = require('node:events')
  const { readFileSync } = require('node:fs')
  const { createRequire } = require('node:module')
  const { dirname } = require('node:path')
  const { pathToFileURL } = require('node:url')
  const { compileFunction } = require('node:vm')
  const entry = require.resolve('../main.cjs')
  const load = createRequire(entry)
  let invoke
  class TestWindow extends EventEmitter {
    constructor() {
      super()
      this.webContents = Object.assign(new EventEmitter(), {
        mainFrame: {}, setWindowOpenHandler() {},
        session: { setPermissionRequestHandler() {}, setPermissionCheckHandler() {} },
      })
    }
    async loadFile(file) { this.webContents.mainFrame.url = pathToFileURL(file).href }
    isDestroyed() { return false }
    close() {}
  }
  const electron = { BrowserWindow: TestWindow, ipcMain: { handle: (_channel, handler) => { invoke = handler } } }
  const instance = { exports: {} }
  compileFunction(readFileSync(entry, 'utf8'), ['require', 'module', '__dirname'])(
    name => name === 'electron' ? electron : load(name), instance, dirname(entry))
  const { openServerWindow } = instance.exports
  const ready = { ok: true, running: true, healthy: true, database_running: true, has_admin: true, smtp_configured: true,
    smtp_from_email: 'sender@fixture.test', admin_email_state: 'ready' }
  const target = 'http://127.0.0.1:27417'
  for (const stage of ['status', 'console-target', 'login-load']) {
    let failing = true
    const calls = []
    function check(step) {
      calls.push(step)
      if (failing && step === stage) throw new Error('synthetic exception must stay private')
    }
    const backend = async action => { check(action); return ready }
    backend.consoleTarget = () => { check('console-target'); return target + '/enterprise/console/' }
    const win = openServerWindow(backend, { show: false, openConsole: async (origin, visible) => {
      assert.equal(origin, target)
      assert.equal(visible, false)
      check('login-load')
    } })
    const sender = win.webContents
    const event = { sender, senderFrame: sender.mainFrame }
    const result = await invoke(event, 'create', {
      username: 'fixture', email: 'owner@fixture.test', password: 'fixture-only', code: '12345678',
    })
    assert.equal(result.admin_email_state, 'ready')
    const failed = await invoke(event, 'open')
    assert.equal(failed.ok, false)
    assert.equal(failed.stage, stage)
    assert.match(failed.message, /重新|重试/)
    assert.doesNotMatch(JSON.stringify(failed), /synthetic exception/)
    assert.equal(calls.at(-1), stage)
    failing = false
    assert.equal((await invoke(event, 'open')).ok, true)
    assert.deepEqual(calls.slice(-3), ['status', 'console-target', 'login-load'])
  }
})

test('automatic fresh-install hint is limited to the exact uninstalled status result', async () => {
  const { readFileSync } = require('node:fs')
  const { createRequire } = require('node:module')
  const { dirname } = require('node:path')
  const { compileFunction } = require('node:vm')
  const entry = require.resolve('../main.cjs')
  const load = createRequire(entry)
  const instance = { exports: {} }
  const electron = { app: {}, BrowserWindow: class {}, Menu: {}, WebContentsView: class {}, clipboard: {},
    dialog: {}, ipcMain: {}, protocol: {}, session: {} }
  compileFunction(readFileSync(entry, 'utf8'), ['require', 'module', '__dirname'])(
    name => name === 'electron' ? electron : load(name), instance, dirname(entry))
  const { openInstalledSignIn } = instance.exports
  let hints = 0
  const backend = Object.assign(async action => { assert.fail(`unexpected backend action ${action}`) }, {
    statusWithConsoleTarget: async () => ({ ok: true, installed: false, running: false }),
  })
  assert.equal(await openInstalledSignIn(backend, async () => {}, undefined, undefined, {
    onFreshUninstalled: () => { hints++ },
  }), false)
  assert.equal(hints, 1)

  for (const status of [
    { ok: false, installed: false, running: false },
    { ok: true, installed: false, running: true },
    { ok: true, installed: true, running: false },
    { ok: true, installed: true, running: true },
  ]) {
    backend.statusWithConsoleTarget = async () => status
    assert.equal(await openInstalledSignIn(backend, async () => {}, undefined, undefined, {
      onFreshUninstalled: () => { hints++ },
    }), false)
  }
  assert.equal(hints, 1)
})

test('preload startup hint returns no Electron event and exposes only startup decisions', () => {
  const { readFileSync } = require('node:fs')
  const { compileFunction } = require('node:vm')
  let api
  let listener
  const ipcRenderer = { once: (_channel, callback) => { listener = callback; return { privateEvent: true } } }
  compileFunction(readFileSync(require.resolve('../preload.cjs'), 'utf8'), ['require'])(
    name => name === 'electron' ? {
      ipcRenderer,
      contextBridge: { exposeInMainWorld: (_name, value) => { api = value } },
    } : require(name))
  let received
  assert.equal(api.onStartupHint(value => { received = value }), undefined)
  const initialSetupState = { ok: true, installed: true, running: true, has_admin: false }
  listener({ sender: 'private-event' }, { autoStartFresh: false, initialSetupState })
  assert.deepEqual(received, { autoStartFresh: false, initialSetupState, localOwner: false })
})

test('incomplete installed startup status is checked once and projected without console or message fields', async () => {
  const { readFileSync } = require('node:fs')
  const { createRequire } = require('node:module')
  const { dirname } = require('node:path')
  const { compileFunction } = require('node:vm')
  const entry = require.resolve('../main.cjs')
  const load = createRequire(entry)
  const instance = { exports: {} }
  const electron = { app: {}, BrowserWindow: class {}, Menu: {}, WebContentsView: class {}, clipboard: {},
    dialog: {}, ipcMain: {}, protocol: {}, session: {} }
  compileFunction(readFileSync(entry, 'utf8'), ['require', 'module', '__dirname'])(
    name => name === 'electron' ? electron : load(name), instance, dirname(entry))
  let reads = 0
  let hint
  const backend = Object.assign(async action => { assert.fail(`unexpected backend action ${action}`) }, {
    statusWithConsoleTarget: async () => {
      reads++
      return {
        ok: true, installed: true, running: true, database_running: true, healthy: true,
        has_admin: false, smtp_configured: true, smtp_from_email: 'sender@example.test', admin_email_state: 'missing',
        console_target: 'https://private.example.test/console', message: 'private backend detail',
      }
    },
  })
  assert.equal(await instance.exports.openInstalledSignIn(backend, async () => {}, undefined, undefined, {
    onIncompleteSetup: value => { hint = value },
  }), false)
  assert.equal(reads, 1)
  assert.deepEqual(hint, {
    ok: true, installed: true, running: true, database_running: true, healthy: true,
    has_admin: false, smtp_configured: true, smtp_from_email: 'sender@example.test', admin_email_state: 'missing',
  })
  assert.equal(Object.hasOwn(hint, 'console_target'), false)
  assert.equal(Object.hasOwn(hint, 'message'), false)
})

test('managed HTTPS relaunch distinguishes recovery-task enable from ordinary connector failure', async t => {
  const fs = require('node:fs/promises')
  const { readFileSync } = require('node:fs')
  const { createRequire } = require('node:module')
  const { dirname, join, resolve } = require('node:path')
  const { tmpdir } = require('node:os')
  const { compileFunction } = require('node:vm')
  const dataRoot = await fs.mkdtemp(join(tmpdir(), 'tl-recovery-retry-'))
  t.after(() => fs.rm(dataRoot, { recursive: true, force: true }))
  const entry = require.resolve('../main.cjs')
  const load = createRequire(entry)
  const electron = { app: {}, BrowserWindow: class {}, Menu: {}, WebContentsView: class {}, clipboard: {},
    dialog: {}, ipcMain: {}, protocol: {}, session: {} }
  const instance = { exports: {} }
  compileFunction(readFileSync(entry, 'utf8'), ['require', 'module', '__dirname'])(
    name => name === 'electron' ? electron : load(name), instance, dirname(entry))
  const { openInstalledSignIn } = instance.exports
  const origin = 'https://workbench.fixture.test'
  const readyWithAdmin = { ok: true, installed: true, running: true, healthy: true, database_running: true, has_admin: true, smtp_configured: true,
    smtp_from_email: 'sender@fixture.test', admin_email_state: 'ready' }
  const tunnelId = 'df42f2af-06ed-4d13-85fd-d447e39116e1'
  await fs.mkdir(join(dataRoot, 'cloudflare-private'))
  await fs.writeFile(join(dataRoot, 'cloudflare-publish.json'), JSON.stringify({
    hostname: 'workbench.fixture.test', zoneId: 'a'.repeat(32), accountId: 'b'.repeat(32),
    origin: 'http://127.0.0.1:27417', name: 'tradeloom-' + 'c'.repeat(32),
    tunnelAttempted: true, tunnelId, configVerified: true, dnsAttempted: true, dnsId: 'd'.repeat(32),
  }))
  await fs.writeFile(join(dataRoot, 'cloudflare-private', 'binding.json'), JSON.stringify({ target: origin, tunnelId }))
  let started
  let opened = 0
  const backend = async action => {
    if (action === 'status') return readyWithAdmin
    assert.equal(action, 'start')
    return started
  }
  const open = async () => { opened++; return true }
  const noProbe = async () => { throw new Error('Unexpected public probe') }
  let consoleTargetReads = 0
  backend.statusWithConsoleTarget = async () => ({ ...readyWithAdmin, console_target: origin + '/enterprise/console/' })
  backend.consoleTarget = () => { consoleTargetReads++; return origin + '/enterprise/console/' }

  started = { ok: false, reason: 'windows-login-recovery-enable-failed',
    message: '公网连接已配置，但 Windows 登录时自动恢复任务未能启用。请在此重试。' }
  await assert.rejects(openInstalledSignIn(backend, open, dataRoot, noProbe),
    /公网连接已配置，但 Windows 登录时自动恢复任务未能启用。请在此重试。/)
  assert.equal(opened, 0)

  started = { ok: false, message: '本机服务启动失败。请检查本机日志后重试。' }
  await assert.rejects(openInstalledSignIn(backend, open, dataRoot, noProbe),
    /无法恢复本安装的 HTTPS 连接器。请检查本安装的连接器配置和网络后重试。/)
  assert.equal(opened, 0)

  started = { ...readyWithAdmin, reason: 'windows-login-recovery-enable-failed' }
  assert.equal(await openInstalledSignIn(backend, open, dataRoot, noProbe), true)
  assert.equal(opened, 1)
  assert.equal(consoleTargetReads, 0, 'status returns the target from the same owned configuration snapshot')

  assert.deepEqual(publicResult({ ...readyWithAdmin, reason: 'windows-login-recovery-enable-failed' }),
    { ...readyWithAdmin, reason: 'windows-login-recovery-enable-failed' })
  assert.equal(Object.hasOwn(publicResult({ ok: false, reason: 'connector-start-failed' }), 'reason'), false)

  const repoRoot = resolve(dirname(entry), '..', '..')
  const supervisor = readFileSync(resolve(repoRoot, 'scripts', 'ServerGuiBackend.ps1'), 'utf8')
  const startScript = readFileSync(resolve(repoRoot, 'scripts', 'Start-EnterpriseServer.ps1'), 'utf8')
  assert.match(supervisor, /\$arguments \+= '-ManagedGuiRetryDiagnostic'/)
  assert.match(supervisor, /\$childExitCode -eq 79 -and -not \$RecoverDatabaseOnly/)
  assert.match(supervisor, /return 'windows-login-recovery-enable-failed'/)
  assert.match(supervisor, /本机服务启动失败（启动进程退出代码 \$childExitCode）/)
  assert.match(startScript, /\[switch\]\$ManagedGuiRetryDiagnostic/)
  assert.match(startScript, /exit \$script:ManagedGuiRetryDiagnosticExitCode/)
})

test('packaged startup reports invalid arguments separately from other startup failures', async () => {
  const { EventEmitter } = require('node:events')
  const path = require('node:path')
  const { readFileSync } = require('node:fs')
  const { createRequire } = require('node:module')
  const { compileFunction } = require('node:vm')
  const entry = require.resolve('../main.cjs')
  const load = createRequire(entry)
  const evaluate = compileFunction(readFileSync(entry, 'utf8'), ['require', 'module', '__dirname', 'process'])
  const root = 'D:/fixture/server'
  const exe = path.join(root, 'server-workbench', 'TradeLoom Enterprise Server.exe')
  const valid = ['-DataRoot', 'D:/isolated', '-Port', '27824', '-PostgresPort', '56824']
  const invalid = ['--inspect=0', '--remote-debugging-port=0', ...valid]

  async function start(args, failReady = false) {
    const events = []
    const windows = []
    const electron = {
      app: {
        isPackaged: true, getPath: () => exe, setName() {}, setPath() {}, on() {},
        whenReady: async () => {
          events.push('ready')
          if (failReady) throw new Error('private runtime detail')
        },
        exit: code => events.push(['exit', code]),
      },
      protocol: { registerSchemesAsPrivileged() {} },
      Menu: { setApplicationMenu() {} },
      BrowserWindow: class extends EventEmitter {
        constructor(options) {
          super()
          this.isVisible = options.show
          assert.equal(options.show, false)
          windows.push(this)
        }
        webContents = Object.assign(new EventEmitter(), {
          setWindowOpenHandler() {},
          send: (channel, payload) => events.push([channel, payload]),
          session: { setPermissionRequestHandler() {}, setPermissionCheckHandler() {} },
        })
        isDestroyed() { return false }
        show() { this.isVisible = true; events.push('show') }
        async loadFile() {
          assert.equal(this.isVisible, false)
          events.push('setup')
          setImmediate(() => {
            this.webContents.emit('did-finish-load')
            this.emit('ready-to-show')
          })
        }
      },
      ipcMain: { handle() {} },
      dialog: { showErrorBox: (title, message) => events.push([title, message]) },
    }
    const backend = { ...load('./backend.cjs'), makeBackend: (_root, options) => {
      events.push(['backend', options.DataRoot, options.Port, options.PostgresPort])
      const call = async () => ({ ok: true, installed: false, running: false })
      call.statusWithConsoleTarget = call
      return call
    } }
    const instance = { exports: {} }
    const freshPackage = require('./fresh-package.cjs')()
    evaluate(name => name === 'electron' ? electron : name === './backend.cjs' ? backend : name === 'node:fs' ? freshPackage : load(name),
      instance, path.dirname(entry), { argv: [exe, ...args] })
    await instance.exports.start()
    await new Promise(resolve => setImmediate(resolve))
    if (windows[0]) windows[0].webContents.emit('did-finish-load')
    return events
  }

  assert.deepEqual(await start(invalid), [
    ['无法打开织贸企业服务器', '启动参数无效。请先完整解压服务器包，再双击包内的 Start-ServerGui.vbs。如果使用自定义快捷方式，请检查启动参数。'],
    ['exit', 64],
  ])
  assert.deepEqual(await start(valid), [
    'ready', ['backend', 'D:/isolated', '27824', '56824'], 'setup',
    ['tl-server:startup-hint', { autoStartFresh: true, initialSetupState: null, localOwner: false }], 'show',
    ['tl-server:startup-hint', { autoStartFresh: false, initialSetupState: null, localOwner: false }],
  ])
  assert.deepEqual(await start(valid, true), [
    'ready', ['无法打开织贸企业服务器', '请确认启动参数和服务器包完整，或使用 WinForms 恢复入口。'], ['exit', 1],
  ])
})

test('Local Owner setup uses its edition title and one-shot hint while Server remains unchanged', () => {
  const { EventEmitter } = require('node:events')
  const { readFileSync } = require('node:fs')
  const { createRequire } = require('node:module')
  const { dirname } = require('node:path')
  const { compileFunction } = require('node:vm')
  const entry = require.resolve('../main.cjs')
  const load = createRequire(entry)
  for (const [localOwner, expectedTitle] of [[false, '织贸企业服务器'], [true, '织贸本机老板版']]) {
    let options
    const hints = []
    class FixtureWindow extends EventEmitter {
      constructor(value) {
        super()
        options = value
        this.webContents = Object.assign(new EventEmitter(), {
          session: { setPermissionRequestHandler() {}, setPermissionCheckHandler() {} },
          setWindowOpenHandler() {},
          send: (channel, hint) => hints.push([channel, hint]),
        })
      }
      isDestroyed() { return false }
      loadFile() { this.webContents.emit('did-finish-load'); return Promise.resolve() }
    }
    const electron = {
      app: { exit() {} }, BrowserWindow: FixtureWindow, Menu: {}, WebContentsView: class {}, clipboard: {},
      dialog: {}, ipcMain: { handle() {}, removeHandler() {} }, protocol: {}, session: {},
    }
    const instance = { exports: {} }
    compileFunction(readFileSync(entry, 'utf8'), ['require', 'module', '__dirname'])(
      name => name === 'electron' ? electron : load(name), instance, dirname(entry))
    instance.exports.openServerWindow(async () => {}, { show: false, localOwner })
    assert.equal(options.title, expectedTitle)
    assert.deepEqual(hints, [['tl-server:startup-hint', {
      autoStartFresh: false, initialSetupState: null, localOwner,
    }]])
  }
})

test('only exact local action schemas cross IPC', () => {
  assert.equal(payloadFor('status-console-target'), null)
  assert.deepEqual(payloadFor('manage-stop'), { confirmed: true })
  const activation = { origin: 'https://server.fixture.test', current: 'http://127.0.0.1:27417' }
  assert.deepEqual(payloadFor('manage-activate-https', activation), activation)
  const publish = { ...activation, cloudflare: true }
  assert.deepEqual(payloadFor('manage-activate-https', publish), publish)
  assert.throws(() => payloadFor('manage-activate-https', { ...publish, cloudflare: false }))
  assert.throws(() => payloadFor('manage-activate-https', { ...publish, cloudflare: 'true' }))
  assert.throws(() => payloadFor('manage-activate-https', { ...publish, companyId: 'untrusted' }))
  assert.throws(() => payloadFor('manage-activate-https', { ...activation, origin: 'https://someone@server.fixture.test' }))
  assert.throws(() => payloadFor('manage-activate-https', { ...activation, current: 'http://foreign.fixture.test' }))
  assert.throws(() => payloadFor('manage-activate-https', { ...activation, current: 'https://foreign.fixture.test' }))
  assert.throws(() => payloadFor('manage-activate-https', { ...activation, dataRoot: 'D:\\outside' }))
  const identity = { username: 'synthetic', email: 'owner@fixture.test' }
  assert.deepEqual(payloadFor('create', identity), identity)
  const verification = { ...identity, password: 'fixture-only', code: '12345678' }
  assert.deepEqual(payloadFor('create', verification), verification)
  assert.throws(() => payloadFor('create', { ...identity, password: 'fixture-only' }))
  const binding = { operation: 'bind-email-verify', username: 'synthetic', code: '12345678' }
  assert.deepEqual(payloadFor('mail', binding), binding)
  assert.throws(() => payloadFor('mail', { ...binding, code: '123456' }))
  assert.throws(() => payloadFor('mail', { ...binding, key: 'extra' }))
  assert.throws(() => payloadFor('shell', { command: 'example' }))
  assert.throws(() => payloadFor('native-account-scope', { origin: activation.origin, sessionKey: 'a'.repeat(32) }))
  assert.throws(() => payloadFor('status', { dataRoot: 'D:\\outside' }))
  assert.throws(() => backendConfig(['-port', '15'], 'D:\\package'))
  assert.throws(() => backendConfig(['-dataroot', '\\\\network\\remote'], 'D:\\package'))
  assert.throws(() => backendConfig(['-dataroot', 'D:\\data"name'], 'D:\\package'))
})

test('HTTPS native account reads only the current console cookie and locally validated scope', async () => {
  const origin = 'https://server.fixture.test:3443'
  const page = origin + '/enterprise/'
  const signal = new AbortController().signal
  const appWindow = { isDestroyed: () => false }
  const cookie = { domain: 'server.fixture.test', hostOnly: true, path: '/', secure: true, httpOnly: true, value: 'a'.repeat(32) }
  let cookies = [cookie]
  const contents = {
    getURL: () => page, mainFrame: { url: page }, isDestroyed: () => false,
    session: {
      fetch: async () => { throw new Error('Remote scope must never be consulted') },
      cookies: { get: async filter => {
        assert.deepEqual(filter, { url: origin + '/enterprise/workbench/assistant-scope/', name: 'sessionid' })
        return cookies
      } },
    },
  }
  let localProof = null
  const anchors = []
  const backend = { readNativeAccountScope: async (requestedOrigin, sessionKey, requestSignal, anchor) => {
    anchors.push(anchor)
    assert.equal(requestedOrigin, origin)
    assert.equal(sessionKey, cookie.value)
    assert.equal(requestSignal, signal)
    return localProof
  } }
  assert.equal(localAccountAuthority(origin, appWindow, contents, page), undefined)
  const authority = localAccountAuthority(origin, appWindow, contents, page, backend)
  assert.equal(await authority.readAccountScope(signal), null)
  const scope = { scope: '1'.repeat(64), revision: '2'.repeat(64) }
  localProof = { ...scope, identity: '29671:1234:456' }
  assert.deepEqual(await authority.readAccountScope(signal), scope)
  localProof.identity = '29671:1234:789'
  assert.equal(await authority.readAccountScope(signal), null)
  for (const invalid of [[], [cookie, cookie], [{ ...cookie, secure: false }], [{ ...cookie, httpOnly: false }],
    [{ ...cookie, hostOnly: false }], [{ ...cookie, path: '/enterprise' }]]) {
    cookies = invalid
    assert.equal(await authority.readAccountScope(signal), null)
  }
  cookies = [cookie]
  contents.mainFrame.url = origin + '/accounts/login/'
  assert.equal(await authority.readAccountScope(signal), null)
  assert.deepEqual(anchors, [undefined, undefined, '29671:1234:456'])
})

test('state fails closed and strips undeclared data', () => {
  const status = publicResult({
    ok: true, running: true, healthy: true, database_running: true, has_admin: true, smtp_configured: true, smtp_from_email: 'sender@fixture.test', admin_email_state: 'ready',
    smtp_password: 'synthetic omitted', database_url: 'also omitted',
  })
  assert.ok(isReady(status))
  for (const field of ['healthy', 'database_running']) {
    assert.equal(isReady({ ...status, [field]: false }), false)
    assert.equal(isReady({ ...status, [field]: undefined }), false)
  }
  assert.equal(status.smtp_password, undefined)
  assert.equal(status.database_url, undefined)
  assert.equal(isReady({ ...status, admin_email_state: 'pending' }), false)
  assert.equal(isReady({ ...status, smtp_from_email: '' }), false)
})

test('status-console-target is validated as the exact configured console URL', () => {
  const target = 'https://server.fixture.test/enterprise/console/'
  assert.equal(publicResult({ ok: true, console_target: target }).console_target, target)
  for (const console_target of [
    'https://user@server.fixture.test/enterprise/console/',
    'https://server.fixture.test/enterprise/console/?next=/admin/',
    'http://localhost:27417/enterprise/console/',
  ]) assert.throws(() => publicResult({ ok: true, console_target }))
  assert.equal(publicResult({ ok: true, local_console_target: 'http://127.0.0.1:27417/enterprise/console/' }).local_console_target,
    'http://127.0.0.1:27417/enterprise/console/')
  for (const local_console_target of ['https://server.example/enterprise/console/', 'http://localhost:27417/enterprise/console/']) {
    assert.throws(() => publicResult({ ok: true, local_console_target }))
  }
})

test('Local Owner packaging has one edition launcher and keeps split Server behavior as default', () => {
  const fs = require('node:fs')
  const path = require('node:path')
  const root = path.resolve(__dirname, '../../..')
  const packageScript = fs.readFileSync(path.join(root, 'scripts/package-enterprise-server.ps1'), 'utf8')
  const launcher = fs.readFileSync(path.join(root, 'Start-ServerGui.vbs'), 'utf8')
  assert.match(packageScript, /\[ValidateSet\('Server','LocalOwner'\)\]/)
  assert.match(packageScript, /TradeLoom-LocalOwner/)
  assert.match(packageScript, /Start-LocalOwner\.vbs/)
  assert.match(packageScript, /README-Windows-LocalOwner\.txt/)
  assert.match(packageScript, /local-owner-edition\.json/)
  assert.match(packageScript, /local-owner-edition\.cjs/)
  assert.match(packageScript, /\$Edition = 'Server'/)
  assert.match(launcher, /local-owner-edition\.json/)
  assert.match(launcher, /TradeLoom Local Owner\.exe/)
  assert.match(launcher, /If Not fso\.FileExists\(workbench\) Then[\s\S]*?WScript\.Quit 1/)
  assert.match(packageScript, /if \(\$Edition -eq 'Server'\) \{\s*\$download/)
  assert.match(packageScript, /README-Windows-LocalOwner\.txt/)
  const localOwnerEntries = /if \(\$Edition -eq 'LocalOwner'\) \{\s*foreach \(\$entry in @\(([^)]*)\)\)/.exec(packageScript)?.[1]
  assert.ok(localOwnerEntries)
  assert.doesNotMatch(localOwnerEntries, /Install-EnterpriseServer|Start-EnterpriseServer|Start-Server\.ps1|Manage-SshAccess/)
  const serverBackend = fs.readFileSync(path.join(root, 'scripts/ServerGuiBackend.ps1'), 'utf8')
  assert.match(serverBackend, /Get-EnterpriseHttpsEnabled -Configuration \$config/)
  assert.match(serverBackend, /\$stopped\.local_console_target = \$localConsoleTarget/)
  assert.match(serverBackend, /\$state\.local_console_target = \$localConsoleTarget/)
  assert.match(serverBackend, /\$response\.local_console_target = \$state\.local_console_target/)
})

test('profile root is a separate optional local absolute path', () => {
  const root = 'D:/package'
  assert.equal(backendConfig([], root).ProfileRoot, undefined)
  assert.equal(backendConfig(['-ProfileRoot', 'D:/isolated profile'], root).ProfileRoot, 'D:/isolated profile')
  assert.throws(() => backendConfig(['-ProfileRoot', 'relative'], root))
  assert.throws(() => backendConfig(['-ProfileRoot', '//server/share'], root))
  assert.throws(() => backendConfig(['-ProfileRoot', 'D:/first', '-profileroot', 'D:/second'], root))
})

test('only the existing exact loopback console origin is embedded', () => {
  const origin = 'http://127.0.0.1:27417'
  assert.equal(localConsoleOrigin(origin + '/enterprise/console/'), origin)
  for (const url of [
    'https://official.example/enterprise/console/', 'http://localhost:27417/enterprise/console/',
    'http://127.1:27417/enterprise/console/', origin + '/enterprise/console/?token=x',
  ]) assert.equal(localConsoleOrigin(url), null)
  for (const pathname of ['/accounts/login/?next=/enterprise/console/', '/admin/auth/user/', '/admin/auth/group/',
    '/enterprise/console/login-security/', '/enterprise/console/?group=1', '/enterprise/capabilities/?ui=1', '/static/admin/css/base.css']) {
    assert.ok(permitsConsoleRequest(origin, origin + pathname))
  }
  assert.equal(permitsConsoleRequest(origin, 'http://127.0.0.1:33333/enterprise/console/'), false)
  assert.ok(permitsConsoleRequest(origin, origin + '/enterprise/business/products/'))
  assert.equal(permitsConsoleRequest(origin, origin + '/enterprise/local-console/'), false)
  assert.equal(configuredConsoleOrigin('https://approved.example/enterprise/console/'), 'https://approved.example')
  assert.equal(permitsConsoleRequest(origin, origin + '/enterprise/capabilities/'), false)
  assert.equal(permitsConsoleRequest(origin, origin + '/enterprise/capabilities/?ui=1&other=1'), false)
  assert.equal(permitsConsoleRequest(origin, 'file:///desktop'), false)
})

test('company link requires matching verified HTTPS installation identity', async () => {
  const origin = 'https://trade.fixture.test:8443'
  const company = {
    product: 'tradeloom-enterprise', protocol: 1,
    companyId: 'df42f2af-06ed-4d13-85fd-d447e39116e1', companyName: '合成公司',
  }
  const payload = { companyName: company.companyName, sessionKey: 'a'.repeat(32) }
  assert.deepEqual(payloadFor('company-save', payload), payload)
  assert.throws(() => payloadFor('company-save', { companyName: company.companyName }))
  assert.deepEqual(publicResult({ ok: true, company }), { ok: true, company })
  const fetchFor = identity => async (url, options) => {
    assert.equal(options.credentials, 'omit')
    assert.equal(options.redirect, 'error')
    assert.equal(options.cache, 'no-store')
    assert.ok(url.startsWith(origin + '/api/'))
    const body = url.endsWith('/api/health')
      ? { status: 'ok', database: 'postgresql', database_ok: true } : identity
    return Response.json(body)
  }
  assert.equal(await verifiedCompanyLink(origin, company, fetchFor(company)), origin + '#company=' + company.companyId)
  assert.equal(await verifiedCompanyLink(origin, company, fetchFor({ ...company, companyId: 'cf42f2af-06ed-4d13-85fd-d447e39116e1' })), null)
  assert.equal(await verifiedCompanyLink(origin, company, fetchFor({ ...company, unexpected: true })), null)
  assert.equal(await verifiedCompanyLink('http://127.0.0.1:28542', company, fetchFor(company)), null)
})

test('database backup is separate from startup IPC and returns only fixed archive metadata', () => {
  assert.throws(() => payloadFor('backup-status'))
  assert.throws(() => payloadFor('backup-start', { sessionKey: 'a'.repeat(32) }))
  assert.throws(() => payloadFor('backup-verify', { sessionKey: 'a'.repeat(32) }))
  const directory = require('node:path').resolve('backup-fixture', 'backups', 'database')
  const archive = { name: 'tradeloom-20261127T100000000000Z-' + 'a'.repeat(32) + '.dump',
    createdAt: '2026-11-27T10:00:00+00:00', bytes: 123 }
  assert.deepEqual(publicBackupResult({
    ok: true, directory, latest: { ...archive, diagnostic: 'private' }, password: 'private',
  }, directory, 'status'), { ok: true, directory, latest: { ...archive, verifiable: false } })
  const latest = { ...archive, verifiable: true }
  assert.deepEqual(publicBackupResult({
    ok: true, directory, latest: { ...latest, diagnostic: 'private' }, verified: true, companyId: 'private',
  }, directory, 'verify'), { ok: true, directory, latest, verified: true })
  assert.deepEqual(publicBackupResult({ ok: true, directory, latest }, directory, 'verify'),
    { ok: false, code: 'failed' })
  assert.deepEqual(publicBackupResult({ ok: true, directory, latest, verified: true }, directory, 'status'),
    { ok: true, directory, latest })
  assert.deepEqual(publicBackupResult({ ok: false, code: 'unverified', diagnostic: 'private' }, directory, 'verify'),
    { ok: false, code: 'unverified' })
  assert.deepEqual(publicBackupResult({ ok: false, code: 'cleanup', diagnostic: 'private' }, directory, 'verify'),
    { ok: false, code: 'cleanup' })
  assert.deepEqual(publicBackupResult({ ok: false, code: 'busy', error: 'private' }, directory), { ok: false, code: 'busy' })
  assert.deepEqual(publicBackupResult({ ok: false, code: 'private' }, directory), { ok: false, code: 'failed' })
  assert.deepEqual(publicBackupResult({ ok: true, directory: 'outside', latest: archive }, directory), { ok: false, code: 'failed' })
  assert.deepEqual(publicBackupResult({ ok: true, directory, latest: { ...archive, name: '../bad.dump' } }, directory),
    { ok: false, code: 'failed' })
})

test('database backup binds proof to the requested job, copy and successful trial only', () => {
  const directory = require('node:path').resolve('backup-fixture', 'backups', 'database')
  const jobId = 'a'.repeat(32)
  const pin = { jobId, copy: 'offline' }
  const latest = { jobId, name: 'tradeloom-20261127T100000000000Z-' + jobId + '.dump',
    createdAt: '2026-11-27T10:00:00+00:00', bytes: 123, verifiable: true, creationRecorded: true,
    hasSample: true, offlineCheckedAt: 1799999999, offlineAt: 1800000000 }
  const valid = { ok: true, directory, latest, verified: true, checkedCopy: 'offline' }
  const project = result => publicBackupResult(result, directory, 'verify', pin)
  const partial = { ok: false, code: 'copy-only', jobId, checkedAt: 1799999999 }
  assert.deepEqual(project({ ...partial, diagnostic: 'private' }), partial)
  assert.deepEqual(project({ ...partial, jobId: 'f'.repeat(32) }), { ok: false, code: 'failed' })
  assert.deepEqual(project({ ...valid, remote: true, latest: { ...latest, sample: 'private', account: 'private' } }), valid)
  assert.deepEqual(publicBackupResult(valid, directory, 'status'), { ok: true, directory, latest })
  for (const patch of [{ checkedCopy: 'local' }, { verified: false }, { latest: { ...latest, offlineAt: null } },
    { latest: { ...latest, offlineCheckedAt: null } },
    { latest: { ...latest, jobId: 'b'.repeat(32) } }, { latest: { ...latest, offlineAt: '1800000000' } },
    { latest: { ...latest, jobId: 'b'.repeat(32), name: latest.name.replace(jobId, 'b'.repeat(32)) } }]) {
    assert.deepEqual(project({ ...valid, ...patch }), { ok: false, code: 'failed' })
  }
  for (const code of ['changed', 'missing-copy', 'bad-copy']) {
    assert.deepEqual(project({ ok: false, code, directory }), { ok: false, code })
    assert.deepEqual(publicBackupResult({ ok: false, code }, directory, 'start'), { ok: false, code: 'failed' })
  }
})
