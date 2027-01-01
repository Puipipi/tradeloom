const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const { EventEmitter } = require('node:events')
const root = path.resolve(__dirname, '..')
const desktopRoot = path.join(root, 'enterprise-dsh', 'original-runtime-desktop040')
const stageRoot = path.join(root, 'enterprise-dsh', 'original-runtime-stage617')
const legacyRoot = path.join(root, 'enterprise-dsh', 'original-runtime')
const installed = (...dirs) => dirs.flatMap(dir => [dir, path.join(dir, 'release-manifest.json')])
const flush = () => new Promise(resolve => setImmediate(resolve))
const flushRecovery = async () => { for (let turn = 0; turn < 4; turn++) await flush() }
async function harness(edition, argv = [], openEnterpriseWorkbench, savedConfig, { runtimeFiles = installed(desktopRoot), companyGate: initialCompanyGate } = {}) {
  const externalUrls = []
  const paths = {}; const createdDirectories = []; const commandLineSwitches = []; let legacyWorkerArgs; let ready = false
  let companyId = '12345678-1234-4321-9876-123456789abc'; let product = 'tradeloom-enterprise'; let companyGate = initialCompanyGate; let companyOffline = false; let storageClears = 0; let cacheClears = 0
  let ownerScope
  const keys = new Map()
  const mapKey = (origin, companyId, scope) => JSON.stringify([origin, companyId, scope])
  const localProviderStore = {
    available: () => true,
    describe: (origin, companyId, scope) => ({ configured: keys.has(mapKey(origin, companyId, scope)) }),
    read: (origin, companyId, scope) => keys.get(mapKey(origin, companyId, scope)),
    set: (origin, companyId, scope, value) => keys.set(mapKey(origin, companyId, scope), value),
    unset: (origin, companyId, scope) => keys.delete(mapKey(origin, companyId, scope)),
  }
  const secretsSent = []; const partitions = []; const restored = []
  let requestFence, schemes, providerOptions, accountOptions, overviewNavigationGate
  const navigationStarts = []
  let workArea = { x: 0, y: 0, width: 1920, height: 1080 }
  let failAccountInitialization = false
  let config = savedConfig && JSON.stringify(savedConfig); let confirmation = 0, signOutError, otpError, logoutGate
  const signedOutOrigins = []
  const handlers = {}; const windows = []; const fileLoads = []; const timers = []; let menu; let menuBuilds = 0; let opened = 0; let policy = null; let gate = null; let fetches = 0; let active = 0; let maxActive = 0; let companyResponses = []; let policyResponses = []; const namedGates = new Map(); const nextPolicyRequestNames = []; const policyRequestStarts = []
  const ses = { async clearStorageData() { storageClears++ }, async clearCache() { cacheClears++ }, webRequest: { onBeforeRequest() {}, onBeforeSendHeaders(_filter, listener) { requestFence = listener } }, async fetch(url, options = {}) {
    fetches++; active++; maxActive = Math.max(maxActive, active); const snapshot = policyResponses.shift() || policy; const name = nextPolicyRequestNames.shift() || `request-${fetches}`; policyRequestStarts.push(name); const pending = namedGates.has(name) ? namedGates.get(name) : gate; const signal = options.signal
    try {
      if (pending) {
        let abort
        try { await Promise.race([pending, new Promise((_, reject) => { abort = () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })); if (signal?.aborted) abort(); else signal?.addEventListener('abort', abort, { once: true }) })]) }
        finally { signal?.removeEventListener('abort', abort) }
      }
      if (snapshot instanceof Error) throw snapshot
      return { ok: !!snapshot && !snapshot.status, status: snapshot?.status, url, json: async () => snapshot }
    } finally { active-- }
  } }
  let closed = 0; let retryDelays = 0
  class Window extends EventEmitter {
    constructor(options = {}) { super(); this.options = options; this.bounds = { x: options.x ?? 0, y: options.y ?? 0, width: options.width ?? 500, height: options.height ?? 600 }; this.url = ''; this.webContents = new EventEmitter(); this.webContents.session = ses; this.webContents.getURL = () => this.url; this.webContents.mainFrame = {}; this.webContents.setWindowOpenHandler = () => {}; this.webContents.reload = () => {}; windows.push(this) }
    loadFile(file, options) { fileLoads.push({ file, options }); this.url = require('node:url').pathToFileURL(file).href + (options?.query ? '?' + new URLSearchParams(options.query) : ''); this.emit('ready-to-show'); return Promise.resolve() }
    loadURL(url) {
      this.url = url
      navigationStarts.push(url)
      const finish = () => this.webContents.emit('did-finish-load')
      if (url.endsWith('/enterprise/workbench/panes/overview/') && overviewNavigationGate) {
        return overviewNavigationGate.then(finish)
      }
      finish()
      return Promise.resolve()
    }
    isDestroyed() { return Boolean(this.destroyed) }
    isVisible() { return true }
    getBounds() { return { ...this.bounds } }
    setBounds(bounds) { this.bounds = { ...bounds }; this.emit('move'); this.emit('resize') }
    isMinimized() { return false }
    show() { this.shown = (this.shown || 0) + 1; this.emit('show') }
    focus() {}
    destroy() { if (!this.destroyed) { this.destroyed = true; closed++; this.emit('closed') } }
    close() {
      let prevented = false
      this.emit('close', { preventDefault() { prevented = true } })
      if (!prevented) this.destroy()
    }
    static fromWebContents(contents) { return windows.find(w => w.webContents === contents) }
  }
  const electron = {
    app: Object.assign(new EventEmitter(), { commandLine: { appendSwitch(name, value) { commandLineSwitches.push([name, value]) } }, setName() {}, getPath: name => paths[name] || 'C:/synthetic', setPath(name, value) { assert.equal(ready, false); paths[name] = value }, whenReady: () => { ready = true; return Promise.resolve() } }),
    safeStorage: {}, BrowserWindow: Window, WebContentsView: openEnterpriseWorkbench ? class View {} : undefined, ipcMain: { handle(name, fn) { handlers[name] = fn } }, session: { fromPartition: name => { partitions.push(name); return ses } },
    screen: { getDisplayMatching: () => ({ workArea }) },
    net: { async fetch(url, options) {
      assert.match(url, /\/api\/connection-info\/$/)
      assert.equal(options.credentials, 'omit'); assert.equal(options.redirect, 'error'); assert.equal(options.method, 'GET')
      const response = companyResponses.shift()
      if (response) return { url, status: response.status, ok: response.status >= 200 && response.status < 300,
        headers: { get: () => null }, json: async () => ({ companyId, companyName: 'Synthetic', product, protocol: 1 }) }
      const snapshot = { companyId, companyName: 'Synthetic', product, protocol: 1 }
      if (companyGate) await companyGate
      if (companyOffline) throw new Error('Synthetic offline')
      return { ok: true, url, json: async () => snapshot }
    } },
    protocol: { registerSchemesAsPrivileged(value) { assert.equal(ready, false); schemes = value } },
    Menu: { buildFromTemplate: x => x, setApplicationMenu: x => { menu = x; menuBuilds++ } }, dialog: { showErrorBox() {}, async showMessageBox() { return { response: confirmation } } },
    shell: { openPath: async () => { opened++; return '' }, openExternal: async url => { externalUrls.push(url) } },
  }
  const readerRoot = argv.find(value => value.startsWith('--tradeloom-legacy-layout-root='))?.slice('--tradeloom-legacy-layout-root='.length)
  const readerProfile = readerRoot && path.join(readerRoot, 'profile')
  const readerUserData = readerRoot && path.join(readerRoot, 'reader-user-data')
  const readerLocalStorage = readerProfile && path.join(readerProfile, 'Local Storage')
  const readerLevelDb = readerLocalStorage && path.join(readerLocalStorage, 'leveldb')
  const readerDirectories = readerRoot ? new Map([
    [path.resolve(readerRoot), ['profile', 'reader-user-data']], [path.resolve(readerProfile), ['Local Storage']],
    [path.resolve(readerUserData), []], [path.resolve(readerLocalStorage), ['leveldb']],
    [path.resolve(readerLevelDb), ['CURRENT', 'MANIFEST-000001']],
  ]) : new Map()
  const readerFiles = new Set(readerLevelDb ? ['CURRENT', 'MANIFEST-000001'].map(name => path.resolve(readerLevelDb, name)) : [])
  const fakeFs = { existsSync: file => {
    if (readerRoot && path.resolve(file) === path.resolve(readerRoot, 'result.json')) return false
    // The account probes the Desktop040 directory. Assistants and settings probe manifests.
    if (path.basename(file).startsWith('original-runtime') || path.basename(file) === 'release-manifest.json') {
      return runtimeFiles.includes(file)
    }
    return true
  }, lstatSync: file => {
    const target = path.resolve(file)
    if (readerDirectories.has(target)) return { isDirectory: () => true, isSymbolicLink: () => false, isFile: () => false }
    if (readerFiles.has(target)) return { isDirectory: () => false, isSymbolicLink: () => false, isFile: () => true }
    throw new Error('Unexpected synthetic filesystem stat')
  }, realpathSync: { native: file => path.resolve(file) }, readdirSync: file => {
    const entries = readerDirectories.get(path.resolve(file))
    if (!entries) throw new Error('Unexpected synthetic filesystem read')
    return [...entries]
  }, readFileSync: file => { if (edition && file.endsWith('edition.json')) return JSON.stringify({ edition }); if (config && file.endsWith('enterprise-client.json')) return config; throw Object.assign(Error('empty config'), { code: 'ENOENT' }) }, mkdirSync(file, options) { createdDirectories.push([file, options]) }, writeFileSync(_path, value) { config = value }, renameSync() {} }
  vm.runInNewContext(fs.readFileSync(path.join(root, 'main.cjs'), 'utf8'), {
    require: name => name === './startup-presentation.cjs' ? require('../startup-presentation.cjs')
      : name === './local-provider-store.cjs' ? { createLocalProviderStore: () => localProviderStore }
      : name.endsWith('account-provider.cjs') ? { createAccountProvider(options) {
      if (failAccountInitialization) throw new Error('Account runtime unavailable')
      accountOptions = options
      return { open() {} }
    } }
      : name.endsWith('original-runtime-manifest.cjs') ? { createOriginalRuntime(root, release = 'legacy') { return { root, release } } }
      : name.endsWith('assistant-provider.cjs') ? {
        createAssistantProvider(options) { providerOptions = options; return { open() {} } },
        async readScope(session, origin, headers) {
          assert.equal(session, ses)
          assert.ok(new URL(origin))
          assert.equal(typeof headers['x-tradeloom-desktop-scope-request'], 'string')
          return ownerScope
        },
      } : name === './enterprise-dsh/legacy-layout-reader.cjs' ? { async runLegacyLayoutReader(args) { legacyWorkerArgs = args } }
        : name.endsWith('enterprise-dsh\\host.cjs') || name.endsWith('enterprise-dsh/host.cjs') ? { openEnterpriseWorkbench } : name === 'electron' ? electron : name === 'node:fs' ? fakeFs : name === './security.cjs' ? require('../security.cjs') : name === './login.cjs' ? {
      browserLoginUrl: require('../login.cjs').browserLoginUrl,
      signIn: async () => { secretsSent.push('password'); return { step: 'email_code' } },
      async signOut(_session, origin) { if (logoutGate) await logoutGate; if (signOutError) throw signOutError; signedOutOrigins.push(origin) },
      async verifyCode() { secretsSent.push('otp'); if (otpError) throw otpError },
      resendCode: async () => true,
      sessionPolicy: async (_session, origin) => { restored.push(origin); return null },
    } : require(name),
    __dirname: root, process: { argv, platform: 'win32' }, setTimeout: (fn, delay) => {
      if (delay === 120) { retryDelays++; return setImmediate(fn) }
      return 0
    }, clearTimeout() {}, setInterval: fn => { timers.push(fn); return timers.length }, clearInterval() {}, AbortController, AbortSignal, console, URL,
  })
  await flush()
  const settings = windows[0]
  if (settings) settings.webContents.mainFrame.url = settings.url
  const settingsHistory = () => windows.filter(win => win.url?.includes('/index.html'))
  const event = settings && { sender: settings.webContents, senderFrame: settings.webContents.mainFrame }
  const item = label => menu[0].submenu.find(x => x.label === label)
  return { paths, createdDirectories: () => createdDirectories, commandLineSwitches: () => commandLineSwitches, legacyWorkerArgs: () => legacyWorkerArgs, item, schemes, providerOptions: () => providerOptions, accountOptions: () => accountOptions, retryDelays: () => retryDelays, fileLoads: () => fileLoads, settingsHistory, setWorkArea: value => { workArea = value },
    setOwnerScope(value) { ownerScope = value },
    failAccountInitialization() { failAccountInitialization = true },
    filterHeaders: details => new Promise(resolve => requestFence(details, resolve)), tick: async () => { timers.at(-1)(); await flush() }, focus: async () => { windows.at(-1).emit('focus'); await flush() }, window: () => windows.at(-1), stats: () => ({ fetches, maxActive, menuBuilds }), setGate: value => { gate = value }, opened: () => opened, setPolicy: value => {
    policy = !value || value instanceof Error || value.status ? value : {
      authentication: { email_verified: true }, configuration_conflict: false,
      workbench: { personal: [], server: value.capabilities.server_ops ? ['console'] : [],
        agents: value.capabilities.server_ops ? ['server-operations'] : [] },
      ...value,
    }
  }, closed: () => closed, settings,
    liveWindows: () => windows.filter(window => !window.isDestroyed()),
    setOverviewNavigationGate: value => { overviewNavigationGate = value },
    navigationStarts: () => [...navigationStarts],
  confirm: () => { confirmation = 1 }, failSignOut: error => { signOutError = error }, failOtp: error => { otpError = error }, signedOutOrigins,
  setPolicyResponses: value => { policyResponses = [...value] },
  setLogoutGate: value => { logoutGate = value },
  secretsSent, partitions, restored, setCompany: value => { companyId = value }, setProduct: value => { product = value },
  setCompanyGate: value => { companyGate = value }, setCompanyOffline: value => { companyOffline = value }, setCompanyResponses: value => { companyResponses = [...value] }, companyResponsesRemaining: () => companyResponses.length,
  clears: () => [storageClears, cacheClears],
  nameNextPolicyRequest: name => nextPolicyRequestNames.push(name), setNamedPolicyGate: (name, value) => namedGates.set(name, value), policyRequestStarts: () => [...policyRequestStarts],
  async check(serverOrigin) {
    const result = await handlers['enterprise:check-company'](event, serverOrigin)
    if (result?.ok === false) return { ok: false, message: result.message }
    handlers['enterprise:confirm-company'](event, serverOrigin)
    return result
  },
  async connect(serverOrigin = 'https://example.invalid') {
    const checked = await this.check(serverOrigin)
    if (checked?.ok === false) throw new Error(checked.message)
    await handlers['enterprise:sign-in'](event, { serverOrigin, username: 'synthetic', password: 'synthetic' })
    await handlers['enterprise:verify-code'](event, '123456')
    await flush()
  }, handlers, event, externalUrls }
}

test('browser login only opens the confirmed settings window’s HTTPS workbench', async () => {
  const h = await harness()
  const { event, handlers, externalUrls } = h
  const open = handlers['enterprise:open-browser-login']
  const address = 'https://trade.example.test'
  await assert.rejects(open(event), /先确认/)
  await handlers['enterprise:check-company'](event, address)
  await assert.rejects(open(event), /先确认/)
  assert.equal(handlers['enterprise:confirm-company'](event, address).browserLoginAvailable, true)
  await assert.rejects(open({ ...event, senderFrame: { url: `${address}/enterprise/` } }))
  await open(event, 'https://untrusted.example.test')
  assert.deepEqual(externalUrls, [`${address}/accounts/login/?next=/enterprise/`])

  await handlers['enterprise:restart-login'](event)
  await assert.rejects(open(event), /先确认/)
  const loopback = 'http://127.0.0.1:41000'
  await handlers['enterprise:check-company'](event, loopback)
  assert.equal(handlers['enterprise:confirm-company'](event, loopback).browserLoginAvailable, false)
  await assert.rejects(open(event), /HTTPS/)
  assert.equal(externalUrls.length, 1)
})

test('saved profile presents a neutral startup surface before revalidation and restores ordinary login on failure', async () => {
  const serverOrigin = 'https://example.invalid'
  const h = await harness('owner', [], null, { serverOrigin, companyId: '12345678-1234-4321-9876-123456789abc' })
  assert.deepEqual(h.fileLoads().map(({ options }) => options?.query?.startup || null), ['1', null])
  assert.deepEqual(h.restored, [serverOrigin])
  assert.equal(h.window().url.endsWith('/index.html'), true)
})

test('closing the neutral startup surface during saved-company validation does not reopen login', async () => {
  let release
  const companyGate = new Promise(resolve => { release = resolve })
  const h = await harness('owner', [], null, {
    serverOrigin: 'https://example.invalid', companyId: '12345678-1234-4321-9876-123456789abc',
  }, { companyGate })
  h.window().close()
  release()
  await flushRecovery()
  assert.equal(h.closed(), 1)
  assert.equal(h.fileLoads().length, 1)
  assert.equal(h.window().isDestroyed(), true)
})

test('packaged editions select distinct profile and session paths before ready; generic unchanged', async () => {
  const owner = await harness('owner'); const factory = await harness('factory'); const generic = await harness()
  assert.notEqual(owner.paths.userData, factory.paths.userData)
  for (const h of [owner, factory]) assert.equal(h.paths.userData, h.paths.sessionData)
  assert.deepEqual(generic.paths, {})
  assert.match(owner.paths.userData, /Enterprise-owner$/)
  assert.match(factory.paths.userData, /Enterprise-factory$/)
  const ignoredEditionOverride = await harness('owner', ['--user-data-dir=C:/Users/QA/Alternate Profile'])
  assert.match(ignoredEditionOverride.paths.userData, /Enterprise-owner$/)
  await assert.rejects(harness('remote-role'), /Invalid client edition/)
  const shared = ['--smoke-enterprise', '--enterprise-qa-root=C:/same-test-base']
  const qaOwner = await harness('owner', shared); const qaFactory = await harness('factory', shared)
  assert.match(qaOwner.paths.userData, /same-test-base/)
  assert.match(qaFactory.paths.userData, /same-test-base/)
  assert.notEqual(qaOwner.paths.userData, qaFactory.paths.userData)
  const ignoredSmokeOverride = await harness(undefined, [...shared, '--user-data-dir=C:/Users/QA/Alternate Profile'])
  assert.equal(ignoredSmokeOverride.paths.userData, path.join('C:/same-test-base', 'TradeLoom Enterprise Client'))
  await assert.rejects(harness('owner', ['--smoke-enterprise', '--enterprise-qa-root=']), /QA root must be absolute/)
  await assert.rejects(harness('owner', ['--smoke-enterprise', '--enterprise-qa-root=relative']), /QA root must be absolute/)
  assert.match((await harness('owner', ['--smoke-enterprise'])).paths.userData, /TradeLoomEnterpriseSmoke/)
})

test('generic Personal applies only an explicit absolute local profile before ready', async () => {
  const profile = 'C:/Users/QA/Test Profile With Spaces'
  const generic = await harness(undefined, [`--user-data-dir=${profile}`])
  assert.equal(generic.paths.userData, path.win32.resolve(profile))
  assert.equal(generic.paths.sessionData, path.win32.resolve(profile))
  assert.equal(generic.createdDirectories()[0][0], path.win32.resolve(profile))
  assert.equal(generic.createdDirectories()[0][1].recursive, true)
  await assert.rejects(harness(undefined, ['--user-data-dir=relative/profile']), /absolute local path/)
  await assert.rejects(harness(undefined, ['--user-data-dir=\\\\server\\share\\profile']), /absolute local path/)
  await assert.rejects(harness(undefined, [`--user-data-dir=${profile}`, `--user-data-dir=${profile}`]), /single absolute local path/)

  const root = path.join(require('node:os').tmpdir(), 'tradeloom-layout-import-policy-test')
  const legacy = await harness(undefined, ['--tradeloom-legacy-layout-reader', `--tradeloom-legacy-layout-root=${root}`, `--user-data-dir=${profile}`])
  assert.equal(legacy.paths.userData, path.join(root, 'reader-user-data'))
  assert.equal(legacy.paths.sessionData, path.join(root, 'reader-user-data'))
  assert.deepEqual(legacy.commandLineSwitches(), [['user-data-dir', path.join(root, 'reader-user-data')]])
  assert.deepEqual(JSON.parse(JSON.stringify(legacy.legacyWorkerArgs())), {
    profileDir: path.join(root, 'profile'), userDataDir: path.join(root, 'reader-user-data'), outputPath: path.join(root, 'result.json'),
  })
})

test('an unavailable native account leaves the existing Personal workbench and role assistant open', async () => {
  let shellOptions
  const h = await harness('owner', [], async options => { shellOptions = options; return new EventEmitter() })
  h.setPolicy({ role: 'owner', capabilities: {} })
  h.failAccountInitialization()
  await h.connect()
  assert.equal(shellOptions.mode, 'personal')
  assert.equal(typeof shellOptions.nativeAssistant.open, 'function')
  assert.equal(shellOptions.nativeAccount, undefined)
  assert.equal(shellOptions.openPersonalConnection(), true)
})

test('Workbench denied before login, registrar, server failure and revoked owner; rechecked on click', async () => {
  const h = await harness()
  assert.equal(h.item('打开本地完整工作台').enabled, false)
  h.setPolicy({ role: 'registrar', capabilities: { local_workbench: false, server_ops: false } })
  await h.connect()
  await h.item('打开本地完整工作台').click()
  assert.equal(h.opened(), 0)
  h.setPolicy({ role: 'owner', capabilities: { local_workbench: true, owner_tools: true, server_ops: true } })
  await h.connect('https://another.invalid')
  assert.equal(h.item('打开本地完整工作台').enabled, true)
  h.setPolicy(new Error('offline'))
  await h.item('打开本地完整工作台').click()
  assert.equal(h.opened(), 0)
  assert.equal(h.item('打开本地完整工作台').enabled, false)
  h.setPolicy({ role: 'owner', capabilities: { local_workbench: true, owner_tools: true, server_ops: true } })
  await h.connect(); await h.item('打开本地完整工作台').click()
  assert.equal(h.opened(), 1)
})

test('Personal has no server menus even with operations capability and remote settings IPC fails', async () => {
  const h = await harness()
  h.setPolicy({ role: 'member', capabilities: { local_workbench: false, server_ops: true } })
  await h.connect()
  assert.equal(h.item('服务端管理'), undefined)
  assert.equal(h.item('服务端助手'), undefined)
  assert.equal(h.item('打开本地完整工作台').enabled, false)
  const blocked = [
    '/enterprise/console/',
    '/enterprise/%63onsole/panes/accounts/',
    '/enterprise/local-console/redeem/',
    '/api/enterprise/operations/',
    '/admin/',
  ]
  for (const eventName of ['will-navigate', 'will-redirect', 'will-frame-navigate']) {
    for (const path of [...blocked, '/enterprise/business/products/']) {
      let prevented = false
      const event = {
        url: 'https://example.invalid' + path,
        preventDefault: () => { prevented = true },
      }
      h.window().webContents.emit(eventName, event)
      assert.equal(prevented, blocked.includes(path), path)
    }
  }
  assert.throws(() => h.handlers['enterprise:get-config']({ ...h.event, senderFrame: { url: 'https://example.invalid/enterprise/' } }))
  const unknown = { getURL: () => h.event.sender.getURL(), mainFrame: h.event.senderFrame }
  assert.throws(() => h.handlers['enterprise:get-config']({ sender: unknown, senderFrame: unknown.mainFrame }))
  assert.throws(() => h.handlers['enterprise:get-config']({ ...h.event, senderFrame: { url: h.event.sender.getURL() } }))
})

test('visible poll/focus revocation and network recovery update native menus without rebuilds when stable', async () => {
  const h = await harness()
  const owner = { role: 'owner', capabilities: { local_workbench: true, owner_tools: true, server_ops: true } }
  h.setPolicy(owner); await h.connect()
  const builds = h.stats().menuBuilds
  await h.tick(); assert.equal(h.stats().menuBuilds, builds)
  h.setPolicy({role:'registrar',capabilities:{}});await h.tick()
  assert.equal(h.item('打开本地完整工作台').enabled, false)
  assert.equal(h.item('服务端助手'), undefined)
  h.setPolicy(owner);await h.focus();assert.equal(h.item('打开本地完整工作台').enabled,true)
  h.setPolicy(new Error('unavailable'));await h.tick();assert.equal(h.item('打开本地完整工作台').enabled,false)
  h.setPolicy(owner);await h.tick();assert.equal(h.item('打开本地完整工作台').enabled,true)
})

test('slow policy checks cancel an obsolete request before starting current navigation and cannot re-enable old privileges', async () => {
  const h = await harness()
  const owner = { role:'owner',capabilities:{local_workbench:true,owner_tools:true,server_ops:true} }
  h.setPolicy(owner);await h.connect()
  let release;const staleGate = new Promise(r=>release=r);h.setNamedPolicyGate('old-navigation', staleGate);h.nameNextPolicyRequest('old-navigation')
  const before=h.stats().fetches;await h.tick();await h.tick();await h.focus()
  assert.equal(h.stats().fetches,before+1)
  assert.deepEqual(h.policyRequestStarts().at(-1),'old-navigation')
  const win=h.window()
  win.webContents.emit('did-start-navigation',{},'https://example.invalid/enterprise/console/',false,true)
  win.url='https://example.invalid/enterprise/console/'
  h.setPolicy({role:'registrar',capabilities:{}})
  h.nameNextPolicyRequest('current-navigation')
  win.webContents.emit('did-finish-load');await flush();await flush()
  assert.ok(h.policyRequestStarts().includes('current-navigation'), 'current policy fetch should start before the stale gate is released')
  assert.equal(h.stats().maxActive,1)
  assert.equal(h.item('打开本地完整工作台').enabled,false)
  release();await flush();await flush()
  assert.equal(h.item('打开本地完整工作台').enabled,false)
})

test('fixed personal scenes are checked on selection and active views close on revoke', async () => {
  const h = await harness()
  h.setPolicy({ role: 'owner', capabilities: { server_ops: true },
    workbench: { personal: ['products', 'https://unexpected.invalid/'], server: ['console'], agents: ['server-operations'] } })
  await h.connect()
  const menu = h.item('企业场景').submenu
  assert.equal(menu.length, 1)
  const product = menu[0]
  await product.click()
  await flush()
  assert.equal(h.window().url, 'https://example.invalid/enterprise/business/products/')
  h.setPolicy({ role: 'registrar', capabilities: {},
    workbench: { personal: ['records', 'products'], server: ['console'], agents: ['server-operations'] } })
  await h.tick()
  const overview = 'https://example.invalid/enterprise/workbench/panes/overview/'
  assert.equal(h.window().url, overview)
  assert.equal(h.item('企业场景').submenu[0].label, '业务记录')
  await product.click()
  assert.equal(h.window().url, overview)
  h.setPolicy({ role: 'registrar', configuration_conflict: true, capabilities: {},
    workbench: { personal: ['records'], server: [], agents: [] } })
  await h.tick()
  assert.equal(h.item('企业场景'), undefined)
})

test('401 returns the window to login and clears protected scene menus', async () => {
  const h = await harness()
  h.setPolicy({ role: 'owner', capabilities: { server_ops: true } })
  await h.connect()
  assert.equal(h.item('服务端助手'), undefined)
  h.setPolicy({ status: 401 })
  await h.tick()
  assert.equal(h.closed(), 1)
  assert.equal(h.item('服务端助手'), undefined)
})

test('changing server commits only after OTP and logout targets the current connection', async () => {
  const h = await harness()
  h.setPolicy({ role: 'member', capabilities: {} })
  const invoke = (name, value) => h.handlers['enterprise:' + name](h.event, value)
  await h.connect()
  const firstWindow = h.window()
  const credentials = { serverOrigin: 'https://example.invalid', username: 'different', password: 'synthetic' }
  await assert.rejects(invoke('sign-in', credentials), /切换账号/)
  await h.check('https://another.invalid')
  await invoke('sign-in', { ...credentials, serverOrigin: 'https://another.invalid' })
  h.failOtp(new Error('bad code'))
  await assert.rejects(invoke('verify-code', '000000'), /bad code/)
  assert.equal(invoke('get-config').serverOrigin, credentials.serverOrigin)
  assert.equal(firstWindow.isDestroyed(), false)
  await invoke('restart-login')
  await assert.rejects(invoke('verify-code', '123456'), /先验证账号密码/)
  h.failOtp(null)
  await h.connect('https://another.invalid')
  assert.equal(invoke('get-config').serverOrigin, 'https://another.invalid')
  assert.equal(firstWindow.isDestroyed(), true)

  const nextWindow = h.window()
  assert.equal(await invoke('sign-out', 'switch'), false)
  assert.equal(nextWindow.isDestroyed(), false)
  assert.deepEqual(h.signedOutOrigins, [])
  h.confirm()
  h.failSignOut(new Error('offline'))
  await assert.rejects(invoke('sign-out', 'logout'), /offline/)
  assert.equal(invoke('get-config').connected, true)
  assert.equal(nextWindow.isDestroyed(), false)
  h.failSignOut(null)
  await assert.rejects(h.handlers['enterprise:sign-out']({ sender: nextWindow.webContents }, 'logout'), /仅本地连接设置/)
  let release
  h.setLogoutGate(new Promise(resolve => { release = resolve }))
  const switching = invoke('sign-out', 'switch')
  await flush()
  assert.equal(nextWindow.isDestroyed(), false)
  h.settings.close()
  assert.equal(h.settings.isDestroyed(), false)
  await assert.rejects(invoke('sign-in', credentials), /正在登录/)
  release()
  assert.equal(await switching, true)
  assert.deepEqual(h.signedOutOrigins, ['https://another.invalid'])
  assert.equal(nextWindow.isDestroyed(), true)
  assert.equal(invoke('get-config').connected, false)
  assert.equal(invoke('get-config').serverOrigin, 'https://another.invalid')
  await h.connect('https://another.invalid')
  assert.equal(invoke('get-config').connected, true)
})

test('OTP opens the packaged shared shell with the verified origin and Electron session',
  () => checkShell(legacyRoot, 'legacy', 'original-account-profiles'))
test('Desktop040 OTP keeps the verified session and the separate native account profile',
  () => checkShell(desktopRoot, 'desktop040', 'stage617-native-account'))

async function checkShell(runtimeRoot, release, profile) {
  let shellOptions
  const shell = new EventEmitter()
  const h = await harness('owner', [], async options => { shellOptions = options; return shell },
    undefined, { runtimeFiles: installed(runtimeRoot) })
  h.setPolicy({ role: 'owner', capabilities: { server_ops: true } })
  assert.equal(shellOptions, undefined)
  await h.connect()
  assert.equal(shellOptions.mode, 'personal')
  assert.equal(shellOptions.origin, 'https://example.invalid')
  assert.equal(shellOptions.parent, h.window())
  assert.equal(shellOptions.session, h.window().webContents.session)
  assert.equal(shellOptions.openPersonalConnection(), true)
  assert.equal(shellOptions.sessionFromPartition('fixture'), shellOptions.session)
  assert.equal(typeof shellOptions.nativeAssistant.open, 'function')
  assert.equal(typeof shellOptions.nativeAccount.open, 'function')
  assert.equal(h.schemes[0].scheme, 'dsh-app')
  assert.equal(h.providerOptions().ownsSession(), true)
  const account = h.accountOptions()
  assert.equal(account.mode, 'personal')
  assert.equal(account.session, shellOptions.session)
  assert.equal(account.ownsSession, h.providerOptions().ownsSession)
  assert.equal(account.scopeHeaders, h.providerOptions().scopeHeaders)
  assert.equal(account.runtime.release, release)
  assert.equal(account.runtime.root, runtimeRoot)
  assert.equal(account.profileBase, path.join(h.paths.userData, profile))
  assert.equal(h.providerOptions().profileBase, path.join(h.paths.userData, 'original-assistant-profiles'))
  assert.notEqual(account.profileBase, h.providerOptions().profileBase)
  const url = 'https://example.invalid/enterprise/workbench/assistant-scope/'
  assert.equal((await h.filterHeaders({ url, method: 'GET', requestHeaders: {} })).cancel, true)
  const requestHeaders = { ...h.providerOptions().scopeHeaders, Accept: 'application/json' }
  const forwarded = await h.filterHeaders({ url, method: 'GET', requestHeaders })
  assert.deepEqual(forwarded.requestHeaders, { Accept: 'application/json' })
  shell.enterpriseWorkbenchCloseReason = 'signed-out'
  shell.emit('closed')
  await flush()
  assert.equal(h.closed(), 1)
  assert.equal(h.providerOptions().ownsSession(), false)
  assert.equal(account.ownsSession(), false)
  assert.equal(shellOptions.openPersonalConnection(), false)
}

test('native Personal shell entry does not wait for the hidden overview navigation', async () => {
  let nativeEntryCount = 0
  let shellOptions
  const shell = new EventEmitter()
  const h = await harness('owner', [], async options => { nativeEntryCount++; shellOptions = options; return shell })
  h.setPolicy({ role: 'owner', capabilities: {}, workbench: { personal: ['records'] } })
  let releaseOverview
  h.setOverviewNavigationGate(new Promise(resolve => { releaseOverview = resolve }))
  const connecting = h.connect()
  await flushRecovery()
  const entriesBeforeOverviewRelease = nativeEntryCount
  releaseOverview()
  await connecting
  assert.equal(entriesBeforeOverviewRelease, 1)
  assert.equal(h.navigationStarts().some(url => url.endsWith('/enterprise/workbench/panes/overview/')), false)
  assert.equal(shellOptions.origin, 'https://example.invalid')
  assert.equal(shellOptions.session, h.window().webContents.session)
})

test('failed native shell entry preserves the delayed authenticated portal overview fallback', async () => {
  let nativeEntryCount = 0
  const h = await harness('owner', [], async () => { nativeEntryCount++; return null })
  h.setPolicy({ role: 'owner', capabilities: {}, workbench: { personal: ['records'] } })
  let releaseOverview
  h.setOverviewNavigationGate(new Promise(resolve => { releaseOverview = resolve }))
  const connecting = h.connect()
  await flushRecovery()
  assert.equal(nativeEntryCount, 1)
  assert.equal(h.navigationStarts().some(url => url.endsWith('/enterprise/workbench/panes/overview/')), true)
  assert.equal(h.window().shown, undefined)
  releaseOverview()
  await connecting
  assert.equal(h.window().shown, 1)
})

test('Personal portal overview remains the normal entry when the DSH host is unavailable', async () => {
  const h = await harness('owner')
  h.setPolicy({ role: 'owner', capabilities: {}, workbench: { personal: ['records'] } })
  await h.connect()
  assert.equal(h.navigationStarts().some(url => url.endsWith('/enterprise/workbench/panes/overview/')), true)
  assert.equal(h.window().shown, 1)
})

test('chooses the separate Stage 6.17 account profile and keeps the legacy assistant independent', async () => {
  for (const [edition, legacy] of [['owner', true], ['owner', false], ['factory', true]]) {
    let shellOptions
    const h = await harness(edition, [], async options => { shellOptions = options; return new EventEmitter() },
      undefined, { runtimeFiles: legacy ? installed(stageRoot, legacyRoot) : installed(stageRoot) })
    h.setPolicy({ role: edition === 'factory' ? 'registrar' : 'owner', capabilities: {} })
    await h.connect()
    if (edition === 'factory') {
      assert.equal(shellOptions.nativeAccount, undefined)
      assert.equal(shellOptions.nativeAssistant, undefined)
      continue
    }
    assert.equal(h.accountOptions().runtime.release, 'stage6.17')
    assert.equal(h.accountOptions().runtime.root, stageRoot)
    assert.equal(h.accountOptions().profileBase, path.join(h.paths.userData, 'stage617-native-account'))
    if (legacy) {
      assert.equal(h.providerOptions().profileBase, path.join(h.paths.userData, 'original-assistant-profiles'))
    } else {
      assert.equal(shellOptions.nativeAssistant, undefined)
    }
  }
})

test('Desktop040 takes priority over both installed fallbacks and remains unavailable to factory', async () => {
  for (const edition of ['owner', 'factory']) {
    let shell
    const h = await harness(edition, [], async options => { shell = options; return new EventEmitter() },
      undefined, { runtimeFiles: installed(desktopRoot, stageRoot, legacyRoot) })
    h.setPolicy({ role: edition === 'factory' ? 'registrar' : 'owner', capabilities: {} })
    await h.connect()
    if (edition === 'factory') {
      assert.equal(shell.nativeAccount, undefined)
      assert.equal(shell.nativeAssistant, undefined)
      continue
    }
    assert.equal(h.accountOptions().runtime.release, 'desktop040')
    assert.equal(h.accountOptions().runtime.root, desktopRoot)
    assert.equal(h.accountOptions().profileBase, path.join(h.paths.userData, 'stage617-native-account'))
    assert.equal(typeof shell.nativeAccount.open, 'function')
    assert.equal(typeof shell.nativeAssistant.open, 'function')
  }
})

test('a directory alone is not a manifest for the assistant, settings or older account runtimes', async () => {
  for (const runtimeFiles of [[], [stageRoot, legacyRoot], [desktopRoot]]) {
    let shell
    const h = await harness('owner', [], async options => { shell = options; return new EventEmitter() },
      undefined, { runtimeFiles })
    const revision = 'a'.repeat(64)
    h.setPolicy({ ui_revision: revision, role: 'owner', capabilities: { local_workbench: true, owner_tools: true } })
    h.setOwnerScope({ revision, scope: 'b'.repeat(64) })
    await h.connect()
    assert.equal(shell.nativeAssistant, undefined)
    assert.equal(await h.handlers['enterprise:describe-deepseek-key'](h.event), null)
    if (runtimeFiles.includes(desktopRoot)) {
      // Only the selector is exercised here. The stub does not verify packaged assets.
      assert.equal(h.accountOptions().runtime.root, desktopRoot)
      assert.equal(h.accountOptions().runtime.release, 'desktop040')
    } else {
      assert.equal(shell.nativeAccount, undefined)
    }
  }
})

test('company confirmation fences credentials, OTP and persisted company identity', async () => {
  const h = await harness()
  const invoke = (name, value) => h.handlers['enterprise:' + name](h.event, value)
  const serverOrigin = 'https://example.invalid'
  const other = '12345678-1234-4321-9876-123456789abd'
  const credentials = { serverOrigin, username: 'fixture', password: 'fixture' }
  await assert.rejects(invoke('sign-in', credentials), /先检查/)
  assert.deepEqual(await h.check(serverOrigin + '/#company=' + other), {
    ok: false, message: '服务器的公司标识与已确认的信息不一致。',
  })
  await assert.rejects(invoke('sign-in', credentials), /先检查并确认/)
  h.setProduct('unrelated')
  assert.deepEqual(await h.check(serverOrigin), {
    ok: false, message: '已连接到该地址，但未找到织贸企业服务。请联系公司管理员核对端口和服务分流。',
  })
  await assert.rejects(invoke('sign-in', credentials), /先检查并确认/)
  assert.deepEqual(h.secretsSent, [])
  h.setProduct('tradeloom-enterprise')
  let release
  h.setCompanyGate(new Promise(resolve => { release = resolve }))
  const oldCheck = invoke('check-company', serverOrigin)
  h.setCompanyGate(null)
  await h.check('https://another.invalid')
  release()
  const staleResult = await oldCheck
  assert.equal(staleResult.ok, false)
  assert.equal(staleResult.message, '连接地址已更改，请重新检查。')
  await assert.rejects(invoke('sign-in', credentials), /先检查/)
  assert.deepEqual(h.secretsSent, [])
  await h.check(serverOrigin)
  await invoke('sign-in', credentials)
  h.setCompany(other)
  await assert.rejects(invoke('verify-code', '123456'), /不一致/)
  assert.deepEqual(h.secretsSent, ['password'])
  h.setCompany('12345678-1234-4321-9876-123456789abc')
  await invoke('verify-code', '123456')
  h.setCompany(other)
  assert.deepEqual(await h.check(serverOrigin), {
    ok: false, message: '服务器的公司标识与已确认的信息不一致。',
  })
})

test('legacy origin and mismatched saved company cannot restore a session', async () => {
  const serverOrigin = 'http://127.0.0.1:27931'
  for (const companyId of [undefined, '12345678-1234-4321-9876-123456789abd']) {
    const h = await harness(undefined, [], undefined, { serverOrigin, companyId })
    assert.deepEqual(h.restored, [])
    assert.deepEqual(h.secretsSent, [])
    const addr = h.handlers['enterprise:get-config'](h.event)
    assert.equal(addr.serverOrigin, serverOrigin)
  }
  const companyId = '12345678-1234-4321-9876-123456789abc'
  const h = await harness(undefined, [], undefined, { serverOrigin, companyId })
  assert.deepEqual(h.restored, [serverOrigin])
  const prior = h.partitions.at(-1)
  h.setCompany('12345678-1234-4321-9876-123456789abd')
  await h.connect('https://another.invalid')
  assert.notEqual(h.partitions.at(-1), prior)
})

test('explicit logout clears only the local session when company identity cannot be checked', async () => {
  for (const problem of ['mismatch', 'offline']) {
    const h = await harness()
    await h.connect()
    const win = h.window()
    h.confirm()
    if (problem === 'mismatch') h.setCompany('12345678-1234-4321-9876-123456789abd')
    else h.setCompanyOffline(true)
    assert.equal(await h.handlers['enterprise:sign-out'](h.event, problem === 'offline' ? 'logout' : 'switch'), true)
    assert.deepEqual(h.signedOutOrigins, [])
    assert.deepEqual(h.clears(), [1, 1])
    assert.equal(win.isDestroyed(), true)
    assert.equal(h.handlers['enterprise:get-config'](h.event).connected, false)
  }
})

test('A and B keep separate stored company identities when returning to the first server', async () => {
  const appearanceFiles = []
  const workflowFolders = []
  const h = await harness('owner', [], async input => {
    appearanceFiles.push(input.themePreferencePath)
    workflowFolders.push(input.workflowFolderPath)
    return new EventEmitter()
  })
  const revision = 'a'.repeat(64)
  const scope = { scope: '1'.repeat(64), revision }
  const canvas = '00000000-0000-0000-0000-000000000001'
  const folder = (index, value = canvas, current = revision) => workflowFolders[index](value, current, new AbortController().signal)
  h.setOwnerScope(scope)
  const a = 'https://example.invalid'
  const b = 'https://another.invalid'
  await h.connect(a)
  const sessionA = h.partitions.at(-1)
  assert.match(appearanceFiles[0], /workbench-theme-[a-f0-9]{64}\.json$/)
  const folderA = await folder(0)
  assert.match(folderA, /workflow-folder-[a-f0-9]{64}\.json$/)
  assert.notEqual(await folder(0, '00000000-0000-0000-0000-000000000002'), folderA)
  h.setOwnerScope({ ...scope, scope: '2'.repeat(64) })
  assert.notEqual(await folder(0), folderA)
  h.setOwnerScope(scope)
  const companyB = '12345678-1234-4321-9876-123456789abd'
  h.setCompany(companyB)
  await h.connect(b)
  assert.notEqual(h.partitions.at(-1), sessionA)
  assert.notEqual(appearanceFiles[1], appearanceFiles[0])
  assert.equal(await folder(0), null)
  assert.notEqual(await folder(1), folderA)
  assert.deepEqual(await h.check(a), { ok: false, message: '服务器的公司标识与已确认的信息不一致。' })
  assert.deepEqual(h.secretsSent, ['password', 'otp', 'password', 'otp'])
  const config = h.handlers['enterprise:get-config'](h.event)
  assert.deepEqual(Array.from(config.recentOrigins), [b, a])
  h.setCompany('12345678-1234-4321-9876-123456789abc')
  await h.connect(a)
  assert.equal(h.partitions.at(-1), sessionA)
  assert.equal(appearanceFiles[2], appearanceFiles[0])
  const updated = 'b'.repeat(64)
  h.setOwnerScope({ ...scope, revision: updated })
  assert.equal(await folder(2), null)
  assert.equal(await folder(2, canvas, updated), folderA)
})

test('active company mismatch closes only that workbench and clears its session without auth', async () => {
  const h = await harness()
  const origin = 'https://example.invalid'
  const mismatch = '12345678-1234-4321-9876-123456789abd'
  await h.connect(origin)
  const win = h.window()
  const secretsBeforeChecks = [...h.secretsSent]
  h.setCompanyOffline(true)
  assert.deepEqual(await h.check(origin), {
    ok: false, message: '无法确认织贸企业服务，请检查地址、网络和 HTTPS 证书。',
  })
  h.setCompanyOffline(false)
  assert.deepEqual(await h.check('https://another.invalid/#company=' + mismatch), {
    ok: false, message: '服务器的公司标识与已确认的信息不一致。',
  })
  assert.deepEqual(await h.check(origin + '/#company=' + mismatch), {
    ok: false, message: '地址中的公司标识与已确认的信息不一致。',
  })
  assert.equal(win.isDestroyed(), false)
  assert.deepEqual(h.clears(), [0, 0])
  assert.deepEqual(h.secretsSent, secretsBeforeChecks)
  h.setCompany(mismatch)
  assert.deepEqual(await h.check(origin), {
    ok: false, message: '服务器的公司标识与已确认的信息不一致。',
  })
  assert.equal(win.isDestroyed(), true)
  assert.equal(h.handlers['enterprise:get-config'](h.event).connected, false)
  assert.equal(h.settings.isDestroyed(), false)
  assert.deepEqual(h.clears(), [1, 1])
  assert.deepEqual(h.signedOutOrigins, [])
  assert.deepEqual(h.secretsSent, ['password', 'otp'])
})

function workbenchRecoveryFixture() {
  const opens = []
  const fixture = {
    gate: null, opens, async open({ BrowserWindow, parent, session, origin, canShow }) {
      const shell = new BrowserWindow()
      const opening = { shell, parent, session }
      opens.push(opening)
      const response = await session.fetch(origin + '/enterprise/capabilities/?ui=1')
      opening.policy = await response.json()
      if (fixture.gate) await fixture.gate
      if (canShow && !canShow()) {
        shell.destroy()
        return null
      }
      shell.show()
      return shell
    },
    close(index = 0) {
      const { shell } = opens[index]
      shell.enterpriseWorkbenchCloseReason = 'authorization-changed'
      shell.destroy()
      return shell
    },
  }
  return fixture
}

test('a changed authorized Personal projection opens one new workbench in the same session', async () => {
  const f = workbenchRecoveryFixture()
  const h = await harness(undefined, [], f.open)
  h.setPolicy({ role: 'owner', capabilities: {}, workbench: { personal: ['records', 'products'] } })
  await h.connect()
  const [previous] = f.opens
  h.setPolicy({ role: 'registrar', capabilities: {}, workbench: { personal: ['records'] } })
  const oldShell = f.close()
  oldShell.emit('closed')
  await flush()
  assert.equal(f.opens.length, 2)
  assert.equal(f.opens[1].parent, previous.parent)
  assert.equal(f.opens[1].session, previous.session)
  assert.deepEqual(previous.policy.workbench.personal, ['records', 'products'])
  assert.deepEqual(f.opens[1].policy.workbench.personal, ['records'])
  assert.equal(previous.shell.isDestroyed(), true)
  assert.notEqual(f.opens[1].shell, previous.shell)
  assert.equal(f.opens[1].shell.shown, 1)
  assert.equal(previous.parent.shown, undefined)
})

test('transient company discovery failure during authorization recovery retries before showing local settings', async () => {
  const f = workbenchRecoveryFixture()
  const h = await harness(undefined, [], f.open)
  h.setPolicy({ role: 'owner', capabilities: {}, workbench: { personal: ['records'] } })
  await h.connect()
  const [previous] = f.opens
  const initialSettingsShows = h.settings.shown || 0
  h.setCompanyResponses([{ status: 503 }, { status: 200 }])
  f.close()
  await flushRecovery()
  assert.equal(previous.shell.isDestroyed(), true)
  assert.equal(f.opens.length, 2)
  assert.equal(previous.parent.shown, undefined)
  assert.equal(h.settings.shown || 0, initialSettingsShows)
  assert.equal(f.opens[1].shell.shown, 1)
  assert.equal(h.retryDelays(), 1)
})

test('transient capability gateway failure during authorization recovery retries with a fresh policy before restoring the workbench', async () => {
  for (const status of [502, 530]) {
    const f = workbenchRecoveryFixture()
    const h = await harness(undefined, [], f.open)
    h.setPolicy({ role: 'owner', capabilities: {}, workbench: { personal: ['records'] } })
    await h.connect()
    const [previous] = f.opens
    const initialSettingsShows = h.settings.shown || 0
    h.setPolicyResponses([{ status }, { authentication: { email_verified: true }, configuration_conflict: false, role: 'owner', capabilities: {}, workbench: { personal: ['records'] } }])
    f.close()
    await flushRecovery()
    assert.equal(f.opens.length, 2, `HTTP ${status}`)
    assert.equal(previous.shell.isDestroyed(), true)
    assert.equal(previous.parent.shown, undefined)
    assert.equal(h.settings.shown || 0, initialSettingsShows)
    assert.equal(f.opens[1].shell.shown, 1)
    assert.equal(h.retryDelays(), 1)
  }
})
test('persistent Cloudflare 530 fails closed after one bounded authorization retry', async () => {
  const f = workbenchRecoveryFixture()
  const h = await harness(undefined, [], f.open)
  h.setPolicy({ role: 'owner', capabilities: {}, workbench: { personal: ['records'] } })
  await h.connect()
  const [previous] = f.opens
  const initialSettingsShows = h.settings.shown || 0
  h.setPolicyResponses([{ status: 530 }, { status: 530 }, { authentication: { email_verified: true }, configuration_conflict: false, role: 'owner', capabilities: {}, workbench: { personal: ['records'] } }])
  f.close()
  await flushRecovery()
  assert.equal(f.opens.length, 1)
  assert.equal(previous.shell.isDestroyed(), true)
  assert.equal(previous.parent.isDestroyed(), true)
  assert.equal(previous.parent.shown, undefined)
  assert.equal(h.settings.isDestroyed(), false)
  assert.equal(h.settings.shown, initialSettingsShows + 1)
  const config = h.handlers['enterprise:get-config'](h.event)
  assert.equal(config.connected, false)
  assert.equal(config.serverOrigin, 'https://example.invalid')
  assert.deepEqual(h.clears(), [0, 0])
  assert.equal(h.retryDelays(), 1)
})
test('persistent company discovery failure exhausts one retry and exposes only local connection settings', async () => {
  const f = workbenchRecoveryFixture()
  const h = await harness(undefined, [], f.open)
  h.setPolicy({ role: 'owner', capabilities: {}, workbench: { personal: ['records'] } })
  await h.connect()
  const [previous] = f.opens
  h.settings.destroy()
  h.setWorkArea({ x: -1600, y: -100, width: 380, height: 240 })
  previous.shell.setBounds({ x: -1900, y: -50, width: 900, height: 600 })
  h.setCompanyResponses([{ status: 502 }, { status: 504 }, { status: 200 }])
  f.close()
  await flushRecovery()
  assert.equal(previous.shell.isDestroyed(), true)
  assert.equal(f.opens.length, 1)
  assert.equal(previous.parent.isDestroyed(), true)
  assert.equal(previous.parent.shown, undefined)
  const replacementSettings = h.settingsHistory().at(-1)
  assert.ok(replacementSettings)
  assert.notEqual(replacementSettings, h.settings)
  assert.equal(replacementSettings.isDestroyed(), false)
  assert.equal(replacementSettings.shown, 1)
  assert.deepEqual(
    (({ x, y, width, height, minWidth, minHeight }) => ({ x, y, width, height, minWidth, minHeight }))(replacementSettings.options),
    { x: -1600, y: -100, width: 380, height: 240, minWidth: 380, minHeight: 240 },
  )
  assert.deepEqual(h.clears(), [0, 0])
  assert.equal(h.companyResponsesRemaining(), 1)
  assert.equal(h.retryDelays(), 1)
  replacementSettings.close()
  assert.deepEqual(h.liveWindows(), [])
})

test('denied, redirected, and signed-out policy do not rebuild a closed personal shell', async () => {
  for (const policy of [{ status: 403 }, new Error('offline policy'), { status: 401 }, { status: 302 }]) {
    const f = workbenchRecoveryFixture()
    const h = await harness(undefined, [], f.open)
    h.setPolicy({ role: 'owner', capabilities: {} })
    await h.connect()
    const [previous] = f.opens
    h.settings.destroy()
    h.setWorkArea({ x: 2560, y: -40, width: 1920, height: 1080 })
    previous.shell.setBounds({ x: 2615, y: 50, width: 1440, height: 920 })
    h.setPolicy(policy)
    f.close()
    await flush()
    assert.equal(f.opens.length, 1)
    assert.equal(h.retryDelays(), 0)
    const signedOut = policy.status === 401 || policy.status === 302
    assert.equal(f.opens[0].parent.isDestroyed(), signedOut)
    assert.equal(f.opens[0].parent.shown, signedOut ? undefined : 1)
    if (signedOut) {
      const replacementSettings = h.settingsHistory().at(-1)
      assert.ok(replacementSettings)
      assert.notEqual(replacementSettings, h.settings)
      assert.deepEqual(
        (({ x, y, width, height, minWidth, minHeight }) => ({ x, y, width, height, minWidth, minHeight }))(replacementSettings.options),
        { x: 3085, y: 210, width: 500, height: 600, minWidth: 430, minHeight: 560 },
      )
    }
  }
})

test('one navigation discards the pending replacement and rebuilds using a fresh context', async () => {
  const f = workbenchRecoveryFixture()
  const h = await harness(undefined, [], f.open)
  h.setPolicy({ role: 'owner', capabilities: {} })
  await h.connect()
  let ready
  f.gate = new Promise(resolve => { ready = resolve })
  f.close()
  await flush()
  const [, replacement] = f.opens
  replacement.parent.webContents.emit('did-start-navigation', {}, null, false, true)
  ready()
  await flush()
  assert.equal(replacement.shell.shown, undefined)
  assert.equal(replacement.shell.isDestroyed(), true)
  assert.equal(replacement.parent.shown, undefined)
  assert.equal(f.opens.length, 3)
  assert.equal(f.opens[2].shell.shown, 1)
})

test('repeated navigation suppresses stale workbenches and exposes local connection settings', async () => {
  const f = workbenchRecoveryFixture()
  const h = await harness(undefined, [], f.open)
  h.setPolicy({ role: 'owner', capabilities: {} })
  await h.connect()
  const initialSettingsShows = h.settings.shown || 0
  let first, second
  f.gate = new Promise(resolve => { first = resolve })
  f.close()
  await flush()
  f.opens[1].parent.webContents.emit('did-start-navigation', {}, null, false, true)
  f.gate = new Promise(resolve => { second = resolve })
  first()
  await flush()
  f.opens[2].parent.webContents.emit('did-start-navigation', {}, null, false, true)
  second()
  await flush()
  assert.equal(f.opens.length, 3)
  for (const { shell } of f.opens.slice(1)) {
    assert.equal(shell.shown, undefined)
    assert.equal(shell.isDestroyed(), true)
  }
  assert.equal(h.settings.shown, initialSettingsShows + 1)
})

test('finishing a stale replacement after switching servers does not disturb the new workbench', async () => {
  const f = workbenchRecoveryFixture()
  const h = await harness(undefined, [], f.open)
  h.setPolicy({ role: 'owner', capabilities: {} })
  await h.connect()
  const initialSettingsShows = h.settings.shown || 0
  let release
  f.gate = new Promise(resolve => { release = resolve })
  f.close()
  await flush()
  f.gate = null
  await h.connect('https://another.invalid')
  release()
  await flush()
  assert.equal(f.opens.length, 3)
  assert.equal(f.opens[1].shell.shown, undefined)
  assert.equal(f.opens[1].shell.isDestroyed(), true)
  assert.equal(f.opens[2].shell.shown, 1)
  assert.equal(h.settings.shown || 0, initialSettingsShows)
})

test('rebuild does not make an authenticated request to a mismatched company', async () => {
  const f = workbenchRecoveryFixture()
  const h = await harness(undefined, [], f.open)
  h.setPolicy({ role: 'owner', capabilities: {} })
  await h.connect()
  const before = h.stats().fetches
  h.setCompany('12345678-1234-4321-9876-123456789abd')
  f.close()
  await flush()
  assert.equal(h.stats().fetches, before)
  assert.equal(f.opens.length, 1)
  assert.equal(f.opens[0].parent.isDestroyed(), true)
  assert.deepEqual(h.clears(), [1, 1])
})


test('DeepSeek editor binds fixed operations to the open verified owner company and account', async () => {
  const h = await harness('owner')
  const describe = h.handlers['enterprise:describe-deepseek-key']
  const write = h.handlers['enterprise:write-deepseek-key']
  const revision = 'a'.repeat(64)
  const first = { scope: 'b'.repeat(64), revision }
  const second = { scope: 'c'.repeat(64), revision }
  const owner = { ui_revision: revision, role: 'owner', capabilities: { local_workbench: true, owner_tools: true } }
  const value = require('node:crypto').randomUUID()
  assert.equal(await describe(h.event), null)
  h.setPolicy(owner)
  h.setOwnerScope(first)
  await h.connect()
  const shown = await describe(h.event)
  assert.equal(shown.configured, false)
  assert.deepEqual(Object.keys(shown).sort(), ['configured', 'token'])
  await assert.rejects(write(h.event, shown.token, 'OTHER_API_KEY', value))
  await assert.rejects(write(h.event, shown.token, 'set', ''))
  await assert.rejects(write({ ...h.event, senderFrame: {} }, shown.token, 'set', value))
  assert.deepEqual(await write(h.event, shown.token, 'set', value), { configured: true })
  assert.deepEqual(await write(h.event, shown.token, 'set', require('node:crypto').randomUUID()), { configured: true })
  h.setOwnerScope(second)
  await assert.rejects(write(h.event, shown.token, 'unset'))
  const other = await describe(h.event)
  assert.equal(other.configured, false)
  h.setOwnerScope(first)
  const again = await describe(h.event)
  assert.equal(again.configured, true)
  await assert.rejects(write(h.event, other.token, 'unset'))
  h.setPolicy({ ...owner, capabilities: { ...owner.capabilities, owner_tools: false } })
  assert.equal(await describe(h.event), null)
  await assert.rejects(write(h.event, again.token, 'unset'))
  h.setPolicy(owner)
  h.setOwnerScope({ ...first, revision: 'd'.repeat(64) })
  await assert.rejects(write(h.event, again.token, 'unset'))
  h.setOwnerScope(first)
  h.setCompany('12345678-1234-4321-9876-123456789def')
  assert.equal(await describe(h.event), null)
  await assert.rejects(write(h.event, again.token, 'unset'))
  h.setCompany('12345678-1234-4321-9876-123456789abc')
  await h.connect('https://another.invalid')
  await assert.rejects(write(h.event, again.token, 'unset'))
  const another = await describe(h.event)
  assert.equal(another.configured, false)
  await h.connect()
  const previous = await describe(h.event)
  assert.equal(previous.configured, true)
  assert.deepEqual(await write(h.event, previous.token, 'unset'), { configured: false })
  h.window().destroy()
  await assert.rejects(write(h.event, previous.token, 'set', value))
  h.settings.destroy()
  await assert.rejects(describe(h.event))

  const factory = await harness('factory')
  factory.setOwnerScope(first)
  factory.setPolicy(owner)
  await factory.connect()
  assert.equal(await factory.handlers['enterprise:describe-deepseek-key'](factory.event), null)
})

test('DeepSeek write rechecks that the settings frame is open when live policy responds', async () => {
  const h = await harness('owner')
  const revision = 'a'.repeat(64)
  h.setOwnerScope({ scope: 'b'.repeat(64), revision })
  h.setPolicy({ ui_revision: revision, role: 'owner', capabilities: { local_workbench: true, owner_tools: true } })
  await h.connect()
  const describe = h.handlers['enterprise:describe-deepseek-key']
  const write = h.handlers['enterprise:write-deepseek-key']
  const shown = await describe(h.event)
  const response = Promise.withResolvers()
  h.setGate(response.promise)
  const writing = write(h.event, shown.token, 'set', require('node:crypto').randomUUID())
  h.settings.destroy()
  response.resolve()
  await assert.rejects(writing)
})


test('Personal Stage6.17 native account shares local owner key through trusted scope only',
  () => checkNativeScope(stageRoot, 'stage6.17'))
test('Personal Desktop040 native account shares local owner key through trusted scope only',
  () => checkNativeScope(desktopRoot, 'desktop040'))

async function checkNativeScope(runtimeRoot, release) {
  const h = await harness('owner', [], async () => new EventEmitter(), undefined, { runtimeFiles: installed(runtimeRoot) })
  const revision = 'a'.repeat(64)
  const scope = 'b'.repeat(64)
  const value = require('node:crypto').randomUUID()
  const policy = { ui_revision: revision, role: 'owner', capabilities: { local_workbench: true, owner_tools: true } }
  h.setPolicy(policy)
  h.setOwnerScope({ revision, scope })
  await h.connect()
  const shown = await h.handlers['enterprise:describe-deepseek-key'](h.event)
  assert.ok(shown)
  await h.handlers['enterprise:write-deepseek-key'](h.event, shown.token, 'set', value)
  const native = h.accountOptions()
  assert.equal(native.runtime.release, release)
  assert.equal(native.runtime.root, runtimeRoot)
  assert.equal(native.profileBase, path.join(h.paths.userData, 'stage617-native-account'))
  assert.equal(native.hasLocalDeepSeekKey(scope), true)
  assert.ok(await native.readLocalDeepSeekKey(scope, revision) === value)
  assert.equal(await native.readLocalDeepSeekKey('c'.repeat(64), revision), undefined)
  assert.equal(await native.readLocalDeepSeekKey(scope, 'd'.repeat(64)), undefined)
  h.setPolicy({ ...policy, capabilities: { ...policy.capabilities, owner_tools: false } })
  assert.equal(await native.readLocalDeepSeekKey(scope, revision), undefined)
}
