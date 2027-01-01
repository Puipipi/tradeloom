// A desktop can outlive the launcher reading its diagnostic pipes.
if (process.type === 'browser') {
  for (const output of [process.stdout, process.stderr]) {
    output?.prependListener('error', error => {
      if (error?.code !== 'EPIPE' && output.listenerCount('error') === 1) throw error
    })
  }
}

const { net, app, BrowserWindow, WebContentsView, ipcMain, session, Menu, dialog, shell, protocol, safeStorage } = require('electron')
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const { createHash, randomUUID } = require('node:crypto')
const { pathToFileURL } = require('node:url')
const { COMPANY_CHECK_FALLBACK, CompanyCheckError, CompanyDiscoveryUnavailableError, CompanyMismatchError, parseCompanyAddress, checkCompany, PERSONAL_OVERVIEW_PATH, isPersonalNavigation, enterpriseUrl, isSameOriginRequest, workbenchSurfaces, availableWorkbenchSurfaces } = require('./security.cjs')
const { createLocalProviderStore } = require('./local-provider-store.cjs')
const { browserLoginUrl, signIn, signOut, verifyCode, resendCode, sessionPolicy } = require('./login.cjs')
const { startupPresentation } = require('./startup-presentation.cjs')
const presentation = startupPresentation(process.argv, () => require('electron').screen)
if (presentation) {
  app.on('browser-window-focus', () => presentation.setInteractive(true))
  app.on('browser-window-blur', () => presentation.setInteractive(false))
}

function showClientWindow(win, focus = false) {
  if (presentation) return presentation.show(win, focus)
  win.show()
  if (focus) win.focus()
}

app.setName('TradeLoom Enterprise Client')
protocol.registerSchemesAsPrivileged([{
  scheme: 'dsh-app',
  privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true, stream: true, codeCache: true },
}])
const SETTINGS_PARTITION = 'persist:tradeloom-enterprise-settings'
const PRODUCT_PARTITION = 'persist:tradeloom-enterprise-web'
const SMOKE_STANDALONE = process.argv.includes('--smoke-standalone')
const SMOKE_ENTERPRISE = process.argv.includes('--smoke-enterprise')
const LEGACY_LAYOUT_READER = process.argv.includes('--tradeloom-legacy-layout-reader')
let LEGACY_LAYOUT_WORKER_ARGS = null
if (LEGACY_LAYOUT_READER) {
  const rootArgument = process.argv.find(value => value.startsWith('--tradeloom-legacy-layout-root='))?.slice('--tradeloom-legacy-layout-root='.length)
  const tempBase = path.resolve(os.tmpdir())
  const tempRoot = typeof rootArgument === 'string' && path.isAbsolute(rootArgument) ? path.resolve(rootArgument) : ''
  const samePath = (left, right) => path.resolve(left).replace(/[\\/]+$/u, '').toLowerCase() === path.resolve(right).replace(/[\\/]+$/u, '').toLowerCase()
  const safeDirectory = value => {
    const stat = fs.lstatSync(value)
    return stat.isDirectory() && !stat.isSymbolicLink() && samePath(fs.realpathSync.native(value), value)
  }
  if (!tempRoot || !samePath(path.dirname(tempRoot), tempBase)
      || !path.basename(tempRoot).startsWith('tradeloom-layout-import-')
      || !safeDirectory(tempRoot)) throw new Error('Invalid internal layout worker root')
  const profileDir = path.join(tempRoot, 'profile')
  const userDataDir = path.join(tempRoot, 'reader-user-data')
  const localStorageDir = path.join(profileDir, 'Local Storage')
  const levelDbDir = path.join(localStorageDir, 'leveldb')
  const outputPath = path.join(tempRoot, 'result.json')
  if (JSON.stringify(fs.readdirSync(tempRoot).sort()) !== JSON.stringify(['profile', 'reader-user-data'])
      || !safeDirectory(profileDir) || !safeDirectory(userDataDir)
      || JSON.stringify(fs.readdirSync(profileDir).sort()) !== JSON.stringify(['Local Storage'])
      || !safeDirectory(localStorageDir) || JSON.stringify(fs.readdirSync(localStorageDir).sort()) !== JSON.stringify(['leveldb'])
      || !safeDirectory(levelDbDir) || fs.readdirSync(userDataDir).length !== 0
      || fs.existsSync(outputPath)) throw new Error('Invalid internal layout worker files')
  const names = fs.readdirSync(levelDbDir)
  const allowedLevelDbName = /^(?:CURRENT|LOCK|LOG(?:\.old)?|MANIFEST-\d+|OPTIONS-\d+|\d+\.(?:ldb|log))$/u
  if (names.length < 2 || names.some(name => !allowedLevelDbName.test(name)
      || !fs.lstatSync(path.join(levelDbDir, name)).isFile()
      || fs.lstatSync(path.join(levelDbDir, name)).isSymbolicLink())
      || !names.includes('CURRENT') || !names.some(name => /^MANIFEST-\d+$/u.test(name))) {
    throw new Error('Invalid internal layout snapshot')
  }
  LEGACY_LAYOUT_WORKER_ARGS = { profileDir, userDataDir, outputPath }
  app.commandLine.appendSwitch('user-data-dir', userDataDir)
  app.setPath('userData', userDataDir)
  app.setPath('sessionData', userDataDir)
}
let edition = 'generic'
if (!LEGACY_LAYOUT_READER) {
  try {
    const marker = JSON.parse(fs.readFileSync(path.join(__dirname, 'edition.json'), 'utf8'))
    if (!['owner', 'factory'].includes(marker.edition)) throw new Error('Invalid client edition')
    edition = marker.edition
  } catch (error) { if (error.code !== 'ENOENT') throw error }
}
const qaRootArgument = process.argv.find(value => value.startsWith('--enterprise-qa-root='))
const qaRoot = (SMOKE_STANDALONE || SMOKE_ENTERPRISE) && qaRootArgument ? qaRootArgument.slice('--enterprise-qa-root='.length) : null
if (qaRoot !== null && !path.isAbsolute(qaRoot)) throw new Error('QA root must be absolute')
const userDataDirArguments = process.argv.filter(value => value.startsWith('--user-data-dir='))
if (!LEGACY_LAYOUT_READER && !SMOKE_STANDALONE && !SMOKE_ENTERPRISE && edition === 'generic' && userDataDirArguments.length) {
  if (userDataDirArguments.length !== 1) throw new Error('User data directory must be a single absolute local path')
  const requestedProfile = userDataDirArguments[0].slice('--user-data-dir='.length)
  const isLocalAbsolute = process.platform === 'win32'
    ? path.win32.isAbsolute(requestedProfile) && /^[a-z]:[\\/]/iu.test(requestedProfile)
    : path.isAbsolute(requestedProfile)
  if (!isLocalAbsolute) throw new Error('User data directory must be an absolute local path')
  const profile = process.platform === 'win32' ? path.win32.resolve(requestedProfile) : path.resolve(requestedProfile)
  fs.mkdirSync(profile, { recursive: true })
  app.setPath('userData', profile)
  app.setPath('sessionData', profile)
}
if (!LEGACY_LAYOUT_READER && edition !== 'generic') {
  const base = qaRoot || ((SMOKE_STANDALONE || SMOKE_ENTERPRISE) ? path.join(app.getPath('temp'), 'TradeLoomEnterpriseSmoke', String(process.pid)) : app.getPath('appData'))
  const profile = path.join(base, 'TradeLoom', `Enterprise-${edition}`)
  fs.mkdirSync(profile, { recursive: true })
  app.setPath('userData', profile)
  app.setPath('sessionData', profile)
} else if (!LEGACY_LAYOUT_READER && (SMOKE_STANDALONE || SMOKE_ENTERPRISE)) {
  const profile = qaRoot ? path.join(qaRoot, 'TradeLoom Enterprise Client') : path.join(app.getPath('temp'), 'TradeLoomEnterpriseSmoke', String(process.pid))
  fs.mkdirSync(profile, { recursive: true })
  app.setPath('userData', profile)
  app.setPath('sessionData', profile)
}
let desktopTray
let productWindow = null
const workbenchBoundsByProduct = new WeakMap()
let connectedOrigin = ''
let connectedCompanyId = ''
let authorizationEpoch = 0
const settingsWindows = new Set()
const pendingSignIns = new WeakSet()
let settingsWindow = null
let requestSettingsPresentation
const emailChallenges = new WeakMap()
const companyChecks = new WeakMap()
const providerSettingsScopes = new WeakMap()

let policyRequest = null
let installedMenuState = ''
const assistantScopeHeader = 'x-tradeloom-desktop-scope-request'

function rememberWorkbenchBounds(win, owner) {
  if (!owner) return
  const update = () => {
    if (win.isDestroyed?.() || win.isVisible?.() === false) return
    const bounds = win.getBounds?.()
    if ([bounds?.x, bounds?.y, bounds?.width, bounds?.height].every(Number.isFinite)
        && bounds.width > 0 && bounds.height > 0) {
      workbenchBoundsByProduct.set(owner, { x: bounds.x, y: bounds.y, width: bounds.width, height: bounds.height })
    }
  }
  const onBoundsChange = () => update()
  update()
  win.on?.('move', onBoundsChange)
  win.on?.('resize', onBoundsChange)
  win.on?.('show', onBoundsChange)
  win.once?.('closed', () => {
    win.removeListener?.('move', onBoundsChange)
    win.removeListener?.('resize', onBoundsChange)
    win.removeListener?.('show', onBoundsChange)
  })
}
const assistantScopeProof = randomUUID()

const signedOut = Symbol('signed-out')
const transientPolicyUnavailable = Symbol('transient-policy-unavailable')

function policyContext() {
  const win = productWindow
  if (!win || win.isDestroyed() || !connectedOrigin) return null
  const url = win.webContents.getURL()
  try { if (new URL(url).origin !== connectedOrigin) return null } catch { return null }
  return { win, url, origin: connectedOrigin, epoch: authorizationEpoch }
}

function currentContext(context) {
  return context && context.win === productWindow && !context.win.isDestroyed()
    && context.epoch === authorizationEpoch && context.origin === connectedOrigin
    && context.url === context.win.webContents.getURL()
}

async function currentPolicyResult() {
  const context = policyContext()
  if (!context) return null
  if (policyRequest) {
    const existing = policyRequest
    const sameContext = existing.context.win === context.win && existing.context.epoch === context.epoch && existing.context.url === context.url
    if (!sameContext) {
      // A replacement policy must not wait for an obsolete navigation's timeout.
      existing.controller.abort()
    }
    const result = await existing.promise
    if (!currentContext(context)) return null
    if (sameContext) return result
    return currentPolicyResult()
  }
  const controller = new AbortController()
  const request = { context, controller }
  const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(8000)])
  request.promise = (async () => {
    try {
      const url = `${context.origin}/enterprise/capabilities/?ui=1`
      const response = await context.win.webContents.session.fetch(url, { redirect: 'manual', cache: 'no-store', credentials: 'include', signal })
      if (response.status === 401 || response.type === 'opaqueredirect' || response.status === 302) {
        return currentContext(context) ? signedOut : null
      }
      if (response.redirected || (response.url && response.url !== url)) return null
      if ([502, 503, 504, 530].includes(response.status)) return currentContext(context) ? transientPolicyUnavailable : null
      if (!response.ok) return null
      const policy = await response.json()
      if (!currentContext(context)) return null
      return policy.authentication?.email_verified === true ? policy : signedOut
    } catch { return null }
    finally { if (policyRequest === request) policyRequest = null }
  })()
  policyRequest = request
  return request.promise
}

async function currentPolicy() {
  const result = await currentPolicyResult()
  return result === transientPolicyUnavailable ? null : result
}

function permits(policy, capability) {
  return policy?.authentication?.email_verified === true && policy.configuration_conflict === false && policy.capabilities?.[capability] === true
    && (capability !== 'local_workbench' || (policy.role === 'owner' && policy.capabilities?.owner_tools === true))
}

async function authorized(capability = 'local_workbench') {
  return Boolean(permits(await currentPolicy(), capability))
}

function returnToSignIn(context) {
  if (!currentContext(context)) return
  authorizationEpoch += 1
  installLocalMenu(false)
  const reload = settingsWindow && !settingsWindow.isDestroyed() && !pendingSignIns.has(settingsWindow.webContents)
  const settings = localSettingsWindow(!reload)
  context.win.destroy()
  if (reload) requestSettingsPresentation?.(settings, true)
}

function restrictedSurface(url) {
  const { pathname } = new URL(url)
  if (pathname === '/enterprise/workbench/panes/trade-shipping/') {
    return workbenchSurfaces.find(([id]) => id === 'trade-operations')
  }
  return workbenchSurfaces.find(([, , route]) => pathname.startsWith(route))
}

async function refreshLocalMenu({ navigateOverview = true } = {}) {
  const context = policyContext()
  const policy = await currentPolicy()
  if (!currentContext(context)) return
  if (policy === signedOut) {
    returnToSignIn(context)
    return
  }
  const surfaces = availableWorkbenchSurfaces(policy)
  installLocalMenu(Boolean(permits(policy, 'local_workbench')), surfaces)
  const active = restrictedSurface(context.url)
  const home = enterpriseUrl(context.origin)
  if (active && !surfaces.includes(active)) await context.win.loadURL(home).catch(() => {})
  if (navigateOverview && !SMOKE_ENTERPRISE && context.url === home && surfaces.some(([id]) => id === 'records')) {
    await context.win.loadURL(context.origin + PERSONAL_OVERVIEW_PATH).catch(() => {})
  }
}

async function openFallbackSurface(surface) {
  const context = policyContext()
  const policy = await currentPolicy()
  if (!currentContext(context)) return
  if (!availableWorkbenchSurfaces(policy).includes(surface)) {
    await refreshLocalMenu()
    return
  }
  // Keep the pathname separate so revocation covers the queue and its detail pages.
  await context.win.loadURL(context.origin + surface[2] + (surface[4] || '')).catch(() => {})
}

// These are the authenticated web fallback within the existing Personal menu.
function installLocalMenu(owner = false, surfaces = []) {
  const workbench = path.join(path.dirname(app.getPath('exe')), 'Workbench', '启动工作台.exe')
  const localWorkbench = owner && fs.existsSync(workbench)
  const state = JSON.stringify([localWorkbench, ...surfaces.map(([id]) => id)])
  if (state === installedMenuState) return
  installedMenuState = state
  Menu.setApplicationMenu(Menu.buildFromTemplate([{
    label: '个人端',
    submenu: [
      { label: '服务器与账号', click: () => localSettingsWindow() },
      { label: '打开本地完整工作台', enabled: localWorkbench, click: async () => {
        if (!await authorized()) { await refreshLocalMenu(); return }
        shell.openPath(workbench).then((error) => {
          if (error) dialog.showErrorBox('无法打开本地完整工作台', '请确认个人端目录中的 Workbench 程序完整。')
        })
      } },
      ...(surfaces.length ? [{ label: '企业场景', submenu: surfaces.map(surface => ({
        label: surface[1], click: () => openFallbackSurface(surface),
      })) }] : []),
      { type: 'separator' },
      { role: 'quit', label: '退出个人端' },
    ],
  }]))
}

function configPath() {
  return path.join(app.getPath('userData'), 'enterprise-client.json')
}

function readConfig() {
  try {
    const parsed = JSON.parse(fs.readFileSync(configPath(), 'utf8'))
    const { serverOrigin, companyId } = parseCompanyAddress(parsed.serverOrigin + (parsed.companyId ? '#company=' + parsed.companyId : ''))
    const companyBindings = new Map()
    for (const [origin, id] of Object.entries(parsed.companyBindings || {})) {
      try {
        const address = parseCompanyAddress(origin + '#company=' + id)
        companyBindings.set(address.serverOrigin, address.companyId)
      } catch { /* Ignore invalid individual entries. */ }
    }
    if (companyId) companyBindings.set(serverOrigin, companyId)
    return { serverOrigin, companyId, companyBindings }
  } catch {
    return { serverOrigin: '', companyBindings: new Map() }
  }
}

function saveConfig({ serverOrigin, companyId }) {
  const { companyBindings } = readConfig()
  companyBindings.delete(serverOrigin)
  companyBindings.set(serverOrigin, companyId)
  fs.mkdirSync(path.dirname(configPath()), { recursive: true })
  const tempPath = `${configPath()}.tmp`
  fs.writeFileSync(tempPath, JSON.stringify({ serverOrigin, companyId, companyBindings: Object.fromEntries(companyBindings) }, null, 2), { mode: 0o600 })
  fs.renameSync(tempPath, configPath())
  return serverOrigin
}

function localSettingsWindow(show = true, startup = false) {
  if (settingsWindow && !settingsWindow.isDestroyed()) {
    if (show) requestSettingsPresentation()
    return settingsWindow
  }
  const presentationOptions = presentation?.options(500, 600, 430, 560) ?? {}
  const savedWorkbenchBounds = productWindow && !productWindow.isDestroyed()
    ? workbenchBoundsByProduct.get(productWindow) : undefined
  const ownerBounds = savedWorkbenchBounds ?? (productWindow && !productWindow.isDestroyed() && productWindow.isVisible()
    ? productWindow.getBounds() : null)
  let savedDisplayPosition = {}
  if (!Number.isFinite(presentationOptions.x) || !Number.isFinite(presentationOptions.y)) {
    const workArea = ownerBounds && require('electron').screen?.getDisplayMatching?.(ownerBounds)?.workArea
    if (workArea) {
      const width = Math.min(presentationOptions.width ?? 500, workArea.width)
      const height = Math.min(presentationOptions.height ?? 600, workArea.height)
      const place = (value, origin, extent, size) => Math.round(Math.max(origin, Math.min(value, origin + extent - size)))
      savedDisplayPosition = {
        x: place(ownerBounds.x + (ownerBounds.width - width) / 2, workArea.x, workArea.width, width),
        y: place(ownerBounds.y + (ownerBounds.height - height) / 2, workArea.y, workArea.height, height),
        width,
        height,
        minWidth: Math.min(presentationOptions.minWidth ?? 430, width),
        minHeight: Math.min(presentationOptions.minHeight ?? 560, height),
      }
    }
  }
  const win = new BrowserWindow({
    width: 500,
    height: 600,
    show: false,
    minWidth: 430,
    minHeight: 560,
    ...savedDisplayPosition,
    ...presentationOptions,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      session: session.fromPartition(SETTINGS_PARTITION),
      // Keep the sign-in renderer responsive while this window is hidden or backgrounded.
      backgroundThrottling: false,
    },
  })
  settingsWindow = win
  // The account editor is a secondary window once connected.
  desktopTray?.watch(win, () => !productWindow || productWindow.isDestroyed())
  const contents = win.webContents
  settingsWindows.add(contents)
  win.on('close', event => { if (pendingSignIns.has(contents)) event.preventDefault() })
  let painted = false
  let loaded = false
  let requested = false
  let failed = false
  let prompting = false
  let deadline
  let currentLoad
  if (startup) win.finishStartup = () => {
    if (!startup) return
    clearTimeout(deadline)
    currentLoad = null
    requested = false
  }
  const current = () => settingsWindow === win && !win.isDestroyed()
  const surface = () => {
    if (!current() || !requested) return
    if (failed) {
      if (prompting) return
      prompting = true
      clearTimeout(deadline)
      const retry = () => {
        if (!current() || !currentLoad) return
        settingsWindow = null
        requestSettingsPresentation = undefined
        localSettingsWindow()
        win.destroy()
      }
      const close = () => { if (current() && currentLoad) win.destroy() }
      const prompt = () => { if (current() && currentLoad) void dialog.showMessageBox({
        type: 'error',
        title: '无法打开织贸登录',
        message: '登录页面未能加载。',
        detail: '请选择重试，或关闭后重新打开织贸客户端。',
        buttons: ['重试', '关闭'],
        defaultId: 0,
        cancelId: 1,
      }).then(({ response }) => { if (response === 0) retry(); else close() }, close) }
      if (presentation?.inactive) {
        win.once('focus', prompt)
        presentation.show(win)
      } else prompt()
      return
    }
    if (!loaded || !painted) return
    clearTimeout(deadline)
    showClientWindow(win, true)
  }
  const watchLoad = (loading, alreadyShown = false) => {
    // A policy recheck can replace even a previous login load.
    currentLoad = loading
    void loading.then(() => {
      if (currentLoad !== loading) return
      loaded = true
      if (alreadyShown) clearTimeout(deadline)
      else surface()
    }, () => {
      if (currentLoad !== loading) return
      failed = true
      surface()
    })
  }
  requestSettingsPresentation = (fallbackFrom, signedOut = false) => {
    if (fallbackFrom) {
      if (fallbackFrom !== win || (!startup && !signedOut) || failed || !current()) return
      const alreadyShown = loaded && painted && (!signedOut || win.isVisible())
      startup = false
      loaded = false
      clearTimeout(deadline)
      requested = false
      watchLoad(win.loadFile(path.join(__dirname, 'index.html')), alreadyShown)
    }
    if (!requested) {
      requested = true
      deadline = setTimeout(() => { failed = true; surface() }, 12000)
    }
    surface()
  }
  win.once('ready-to-show', () => { painted = true; surface() })
  win.on('closed', () => {
    clearTimeout(deadline)
    settingsWindows.delete(contents)
    emailChallenges.delete(contents)
    if (settingsWindow === win) {
      settingsWindow = null
      requestSettingsPresentation = undefined
    }
  })
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
  win.webContents.on('will-navigate', (event, target) => {
    if (target !== pathToFileURL(path.join(__dirname, 'index.html')).href) event.preventDefault()
  })
  const loading = win.loadFile(path.join(__dirname, 'index.html'), startup ? { query: { startup: '1' } } : undefined)
  if (SMOKE_STANDALONE) {
    void loading.then(() => { console.log('standalone-settings-loaded'); app.exit(0) }, () => {
      console.error('standalone-settings-load-failed')
      app.exit(1)
    })
  } else {
    watchLoad(loading)
    if (show) requestSettingsPresentation()
  }
  return win
}

function installSameOriginFence(ses, serverOrigin) {
  ses.webRequest.onBeforeRequest({ urls: ['<all_urls>'] }, (details, callback) => {
    callback({ cancel: !isSameOriginRequest(details.url, serverOrigin) })
  })
  ses.webRequest.onBeforeSendHeaders({ urls: ['<all_urls>'] }, (details, callback) => {
    const headers = details.requestHeaders
    const proofHeader = Object.keys(headers).find(name => name.toLowerCase() === assistantScopeHeader)
    const proof = proofHeader && headers[proofHeader]
    if (proofHeader) delete headers[proofHeader]
    let pathname
    try { pathname = decodeURIComponent(new URL(details.url).pathname) }
    catch { return callback({ cancel: true }) }
    if (/^\/enterprise\/workbench\/assistant-scope\/?$/u.test(pathname)
        && (details.method !== 'GET' || proof !== assistantScopeProof)) return callback({ cancel: true })
    callback({ requestHeaders: headers })
  })
}

function serverSession(serverOrigin, companyId) {
  const serverKey = createHash('sha256').update(serverOrigin + '\0' + companyId).digest('hex').slice(0, 16)
  const ses = session.fromPartition(`${PRODUCT_PARTITION}-${serverKey}`)
  installSameOriginFence(ses, serverOrigin)
  return ses
}

async function restoreSharedWorkbench(context, productSession) {
  if (!context) return
  const sameConnection = () => context.win === productWindow && !context.win.isDestroyed()
    && context.origin === connectedOrigin && context.win.webContents.session === productSession
  for (let attempt = 0; attempt < 2 && sameConnection(); attempt++) {
    const active = policyContext()
    if (!active) break
    if (await restoreWorkbenchForContext(active, productSession, attempt === 0)) return
  }
  if (sameConnection()) {
    localSettingsWindow()
    closeProductWindow(context.win)
  }
}

async function restoreWorkbenchForContext(context, productSession, allowDiscoveryRetry) {
  try {
    await checkCompany(net.fetch, context.origin, connectedCompanyId)
  } catch (error) {
    if (!currentContext(context)) return false
    if (error instanceof CompanyMismatchError) {
      const settings = localSettingsWindow()
      closeProductWindow(context.win)
      if (!settings.isDestroyed() && !pendingSignIns.has(settings.webContents)) settings.webContents.reload()
      await clearCompanySession(productSession).catch(() => {})
    } else if (error instanceof CompanyDiscoveryUnavailableError) {
      if (allowDiscoveryRetry) {
        await new Promise(resolve => setTimeout(resolve, 120))
      }
      // Let restoreSharedWorkbench make at most one retry with a fresh context.
      return false
    } else {
      localSettingsWindow()
      closeProductWindow(context.win)
    }
    return true
  }
  if (!currentContext(context)) return false
  const policy = await currentPolicyResult()
  if (!currentContext(context)) return false
  if (policy === transientPolicyUnavailable) {
    if (allowDiscoveryRetry) await new Promise(resolve => setTimeout(resolve, 120))
    return false
  }
  if (policy === signedOut) {
    returnToSignIn(context)
    return true
  }
  if (policy?.configuration_conflict === false && Array.isArray(policy.workbench?.personal)) {
    if (await openSharedWorkbench(context.win, context.origin, productSession, context)) return true
  }
  if (!currentContext(context)) return false
  await refreshLocalMenu()
  const fallback = policyContext()
  if (!currentContext(context) && !(fallback?.win === context.win && fallback.origin === context.origin
      && fallback.url === enterpriseUrl(context.origin))) return false
  showClientWindow(context.win)
  return true
}

function enterpriseModule(filename) {
  return [
    path.join(__dirname, 'enterprise-dsh', filename),
    path.join(__dirname, '..', 'tradeloom-launcher', 'enterprise-dsh', filename),
  ].find(file => fs.existsSync(file))
}

let localProviderStore
function getLocalProviderStore() {
  if (safeStorage) localProviderStore ??= createLocalProviderStore(app.getPath('userData'), safeStorage)
  return localProviderStore
}

async function openSharedWorkbench(parent, origin, productSession, restoreContext) {
  if (SMOKE_ENTERPRISE || !WebContentsView) return false
  const host = enterpriseModule('host.cjs')
  if (!host) return false
  try {
    const { openEnterpriseWorkbench } = require(host)
    const context = policyContext()
    let nativeAssistant, nativeAccount, themePreferencePath, workflowFolderPath
    const runtimeBase = path.dirname(host)
    if (edition !== 'factory' && context?.win === parent) {
      const companyId = connectedCompanyId
      const ownsSession = () => currentContext(context) && connectedCompanyId === companyId
        && parent.webContents.session === productSession
      const companyVerified = companyId && context.origin === origin && ownsSession()
      if (companyVerified) {
        const companyKey = createHash('sha256').update(JSON.stringify([origin, companyId])).digest('hex')
        themePreferencePath = path.join(app.getPath('userData'), `workbench-theme-${companyKey}.json`)
      }
      const scopeHeaders = { [assistantScopeHeader]: assistantScopeProof }
      const assistantScopeModule = path.join(runtimeBase, 'assistant-provider.cjs')
      if (companyVerified && fs.existsSync(assistantScopeModule)) {
        const { readScope } = require(assistantScopeModule)
        workflowFolderPath = async (canvas, revision, signal) => {
          if (!ownsSession()) return null
          const scope = await readScope(productSession, origin, scopeHeaders, signal)
          if (!ownsSession() || scope?.revision !== revision) return null
          const key = createHash('sha256').update(JSON.stringify([origin, companyId, scope.scope, canvas])).digest('hex')
          return path.join(app.getPath('userData'), `workflow-folder-${key}.json`)
        }
      }
      function hasLocalDeepSeekKey(scope) {
        try { return getLocalProviderStore()?.describe(origin, companyId, scope).configured === true }
        catch { return false }
      }
      async function readTenantDeepSeekKey(scope) {
        try {
          if (!companyId || !ownsSession() || !await checkCompany(net.fetch, origin, companyId)
              || !ownsSession()) return undefined
          return getLocalProviderStore()?.read(origin, companyId, scope)
        } catch { return undefined }
      }
      const desktopRoot = path.join(runtimeBase, 'original-runtime-desktop040')
      const desktopAvailable = fs.existsSync(desktopRoot)
      const legacyRoot = path.join(runtimeBase, 'original-runtime')
      const legacyAvailable = fs.existsSync(path.join(legacyRoot, 'release-manifest.json'))
      const provider = path.join(runtimeBase, 'assistant-provider.cjs')
      if ((fs.existsSync(path.join(desktopRoot, 'release-manifest.json')) || legacyAvailable) && fs.existsSync(provider)) {
        const { createAssistantProvider } = require(provider)
        nativeAssistant = createAssistantProvider({ origin, session: productSession,
          profileBase: path.join(app.getPath('userData'), 'original-assistant-profiles'),
          scopeHeaders, ownsSession,
          hasLocalDeepSeekKey, readLocalDeepSeekKey: readTenantDeepSeekKey,
          resolveMemoryScope: options => nativeAccount?.resolveMemoryScope(options),
        })
      }
      const stageRoot = path.join(runtimeBase, 'original-runtime-stage617')
      const stageAvailable = fs.existsSync(path.join(stageRoot, 'release-manifest.json'))
      const accountProvider = path.join(runtimeBase, 'account-provider.cjs')
      if ((desktopAvailable || stageAvailable || legacyAvailable) && fs.existsSync(accountProvider)) {
        try {
          const { createAccountProvider } = require(accountProvider)
          const { createOriginalRuntime } = require(path.join(runtimeBase, 'original-runtime-manifest.cjs'))
          nativeAccount = createAccountProvider({ origin, session: productSession, ownsSession, scopeHeaders,
            mode: 'personal', hasLocalDeepSeekKey,
            async readLocalDeepSeekKey(scope, revision) {
              const policy = await currentPolicy()
              if (!ownsSession() || !permits(policy, 'local_workbench') || policy.ui_revision !== revision) return undefined
              return readTenantDeepSeekKey(scope)
            },
            profileBase: path.join(app.getPath('userData'), desktopAvailable || stageAvailable ? 'stage617-native-account' : 'original-account-profiles'),
            runtime: desktopAvailable ? createOriginalRuntime(desktopRoot, 'desktop040')
              : stageAvailable ? createOriginalRuntime(stageRoot, 'stage6.17') : createOriginalRuntime(legacyRoot),
          })
        } catch { /* Keep the established workbench and role assistants available. */ }
      }
    }
    const shellWindow = await openEnterpriseWorkbench({ BrowserWindow, WebContentsView, parent, origin,
      startupPresentation: presentation?.secondarySurface || presentation,
      canShow: restoreContext ? () => currentContext(restoreContext) : undefined,
      localFilePlatform: { dialog, shell },
      session: productSession, mode: 'personal', nativeAssistant, nativeAccount,
      themePreferencePath, workflowFolderPath,
      openPersonalConnection: () => {
        if (parent !== productWindow || parent.isDestroyed() || connectedOrigin !== origin) return false
        localSettingsWindow()
        return true
      },
      sessionFromPartition: name => session.fromPartition(name),
    })
    if (!shellWindow) return false
    if (parent !== productWindow || parent.isDestroyed() || (restoreContext && !currentContext(restoreContext))) {
      shellWindow.close()
      return false
    }
    desktopTray?.watch(shellWindow)
    rememberWorkbenchBounds(shellWindow, parent)
    shellWindow.once('closed', async () => {
      if (desktopTray?.isQuitting()) return
      if (parent !== productWindow || parent.isDestroyed()) return
      const context = policyContext()
      const closeReason = shellWindow.enterpriseWorkbenchCloseReason
      if (closeReason === 'signed-out') {
        returnToSignIn(context)
      } else if (closeReason === 'authorization-changed') {
        await restoreSharedWorkbench(context, productSession)
      } else {
        parent.close()
      }
    })
    return true
  } catch {
    if (restoreContext && !currentContext(restoreContext)) return false
    const report = () => dialog.showErrorBox('无法打开织贸工作台', '当前连接可继续使用企业门户。请检查工作台程序是否完整。')
    if (presentation?.inactive) parent.once('focus', report)
    else report()
    return false
  }
}

async function connect(company, settingsWindow, { savedStartup = false } = {}) {
  const { serverOrigin, companyId } = company
  const ses = serverSession(serverOrigin, companyId)
  const previous = productWindow
  const candidate = new BrowserWindow({
    width: 1280,
    height: 850,
    minWidth: 900,
    minHeight: 600,
    ...presentation?.options(1280, 850, 900, 600),
    show: false,
    webPreferences: {
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      session: ses,
    },
  })
  candidate.webContents.on('did-start-navigation', (_event, _url, _inPlace, isMainFrame) => {
    if (isMainFrame && candidate === productWindow) { authorizationEpoch += 1; installLocalMenu(false) }
  })
  candidate.webContents.on('did-finish-load', async () => {
    if (candidate !== productWindow) return
    const url = new URL(candidate.webContents.getURL())
    if (url.pathname === '/accounts/login/') {
      returnToSignIn(policyContext())
      return
    }
    await refreshLocalMenu()
  })
  const poll = setInterval(() => {
    if (candidate === productWindow && !candidate.isDestroyed() && candidate.isVisible() && !candidate.isMinimized()) refreshLocalMenu()
  }, 5000)
  candidate.on('focus', () => refreshLocalMenu())
  candidate.on('show', () => refreshLocalMenu())
  candidate.on('closed', () => {
    clearInterval(poll)
    if (candidate === productWindow) { productWindow = null; authorizationEpoch += 1; installLocalMenu(false) }
  })
  const targetUrl = enterpriseUrl(serverOrigin)
  candidate.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
  for (const name of ['will-navigate', 'will-redirect', 'will-frame-navigate']) candidate.webContents.on(name, (event, target) => {
    if (!isPersonalNavigation(typeof target === 'string' ? target : event.url, serverOrigin)) event.preventDefault()
  })
  // One budget for the saved-session handoff AFTER company and session checks.
  // The host also closes its hidden shell when this candidate is destroyed.
  let deadline, cancel
  const cancelled = savedStartup && new Promise((_, reject) => {
    cancel = () => {
      reject(new Error('已取消打开工作台。'))
      if (candidate === productWindow) closeProductWindow(candidate)
      else if (!candidate.isDestroyed()) candidate.destroy()
    }
    settingsWindow.once('closed', cancel)
    deadline = setTimeout(cancel, 60000)
  })
  const wait = operation => cancelled ? Promise.race([operation, cancelled]) : operation
  try {
    await wait(candidate.loadURL(targetUrl))
    if (candidate.webContents.getURL() !== targetUrl) throw new Error('登录会话已失效，请重新登录。')
    if (settingsWindow?.isDestroyed()) throw new Error('登录窗口已关闭。')
    saveConfig(company)
    authorizationEpoch += 1
    connectedOrigin = serverOrigin
    connectedCompanyId = companyId
    productWindow = candidate
    desktopTray?.watch(candidate, () => candidate === productWindow && candidate.isVisible())
    candidate.recheckBeforeRestore = async () => {
      const context = policyContext()
      const policy = await currentPolicyResult()
      if (!currentContext(context) || candidate !== productWindow) return false
      if (policy === signedOut) { returnToSignIn(context); return false }
      return Boolean(policy?.authentication?.email_verified && !policy.configuration_conflict)
    }
    if (previous && !previous.isDestroyed()) previous.destroy()
    const nativeWorkbenchAvailable = !SMOKE_ENTERPRISE && Boolean(WebContentsView) && Boolean(enterpriseModule('host.cjs'))
    await wait(refreshLocalMenu({ navigateOverview: !nativeWorkbenchAvailable }))
    if (!SMOKE_ENTERPRISE && !candidate.isDestroyed()) {
      const opened = nativeWorkbenchAvailable && await wait(openSharedWorkbench(candidate, serverOrigin, ses,
        savedStartup ? policyContext() : undefined))
      if (!opened && candidate === productWindow && !candidate.isDestroyed()) {
        if (nativeWorkbenchAvailable) await wait(refreshLocalMenu())
        if (candidate === productWindow && !candidate.isDestroyed()) showClientWindow(candidate)
      }
    }
    if (savedStartup && candidate === productWindow && !candidate.isDestroyed()) settingsWindow?.finishStartup?.()
    if (settingsWindow && !settingsWindow.isDestroyed()) setTimeout(() => {
      if (candidate === productWindow && !settingsWindow.isDestroyed()) settingsWindow.close()
    }, 250)
    return { serverOrigin, targetUrl }
  } catch {
    if (!candidate.isDestroyed()) candidate.destroy()
    throw new Error('无法打开已验证的企业会话，请重新登录。')
  } finally {
    if (savedStartup) {
      clearTimeout(deadline)
      settingsWindow.removeListener('closed', cancel)
    }
  }
}

function requireSettingsSender(event) {
  const expected = pathToFileURL(path.join(__dirname, 'index.html')).href
  if (!settingsWindows.has(event.sender) || event.sender.isDestroyed?.() || event.senderFrame !== event.sender.mainFrame || event.senderFrame?.url !== expected || event.sender.getURL() !== expected) throw new Error('仅本地连接设置可调用此操作。')
}

async function providerSettingsContext(event) {
  requireSettingsSender(event)
  const context = policyContext()
  const companyId = connectedCompanyId
  if (edition === 'factory' || !context || !companyId || pendingSignIns.has(event.sender)) return null
  const provider = enterpriseModule('assistant-provider.cjs')
  if (!provider || !['original-runtime', 'original-runtime-stage617', 'original-runtime-desktop040'].some(runtime =>
    fs.existsSync(path.join(path.dirname(provider), runtime, 'release-manifest.json')))) return null
  const store = getLocalProviderStore()
  if (!store?.available()) return null
  const policy = await currentPolicy()
  if (!currentContext(context) || connectedCompanyId !== companyId || !permits(policy, 'local_workbench')) return null
  const company = await checkCompany(net.fetch, context.origin, companyId).catch(() => null)
  if (!company || !currentContext(context) || connectedCompanyId !== companyId) return null
  const { readScope } = require(provider)
  const scope = await readScope(context.win.webContents.session, context.origin,
    { [assistantScopeHeader]: assistantScopeProof }, AbortSignal.timeout(8000)).catch(() => null)
  requireSettingsSender(event)
  if (!scope || scope.revision !== policy.ui_revision || !currentContext(context)
      || connectedCompanyId !== companyId || pendingSignIns.has(event.sender)) return null
  return { store, origin: context.origin, companyId, scope: scope.scope, revision: scope.revision, epoch: context.epoch }
}

ipcMain.handle('enterprise:describe-deepseek-key', async event => {
  const context = await providerSettingsContext(event)
  if (!context) return null
  // Bind the editor to the verified account, including across account switches.
  const { store, origin, companyId, scope, revision, epoch } = context
  const token = randomUUID()
  const metadata = store.describe(origin, companyId, scope)
  providerSettingsScopes.set(event.sender, { token, origin, companyId, scope, revision, epoch })
  return { ...metadata, token }
})

ipcMain.handle('enterprise:write-deepseek-key', async (event, token, operation, value) => {
  requireSettingsSender(event)
  if ((operation !== 'set' && operation !== 'unset') || (operation === 'unset' && value !== undefined)
      || (operation === 'set' && (typeof value !== 'string' || !/^[\x21-\x7e]{1,1024}$/u.test(value)))) {
    throw new Error('无效的 DeepSeek API Key 操作。')
  }
  const shown = providerSettingsScopes.get(event.sender)
  if (!shown || token !== shown.token) throw new Error('请重新打开服务器与账号设置。')
  const context = await providerSettingsContext(event)
  if (!context || shown !== providerSettingsScopes.get(event.sender)
      || context.origin !== shown.origin || context.companyId !== shown.companyId || context.scope !== shown.scope
      || context.epoch !== shown.epoch || context.revision !== shown.revision) {
    throw new Error('企业账号或权限已改变，请重新打开服务器与账号设置。')
  }
  const { store, origin, companyId, scope } = context
  try {
    if (operation === 'set') store.set(origin, companyId, scope, value)
    else store.unset(origin, companyId, scope)
    return store.describe(origin, companyId, scope)
  } catch { throw new Error('无法保存本机 DeepSeek API Key。') }
})

ipcMain.handle('enterprise:get-config', event => {
  requireSettingsSender(event)
  const { serverOrigin, companyBindings } = readConfig()
  return { serverOrigin, recentOrigins: [...companyBindings.keys()].reverse().slice(0, 8), edition, connected: Boolean(productWindow && !productWindow.isDestroyed()) }
})
function closeProductWindow(win) {
  productWindow = null
  connectedOrigin = ''
  connectedCompanyId = ''
  authorizationEpoch += 1
  installLocalMenu(false)
  win.destroy()
}

async function clearCompanySession(ses) {
  await Promise.all([ses.clearStorageData(), ses.clearCache()])
}

ipcMain.handle('enterprise:sign-out', async (event, reason) => {
  requireSettingsSender(event)
  if (reason !== 'switch' && reason !== 'logout') throw new Error('无法识别账号操作。')
  if (pendingSignIns.has(event.sender)) throw new Error('正在处理，请稍候。')
  const win = productWindow
  const origin = connectedOrigin
  const companyId = connectedCompanyId
  if (!win || win.isDestroyed() || !origin) return true
  pendingSignIns.add(event.sender)
  try {
    const { response } = await dialog.showMessageBox(BrowserWindow.fromWebContents(event.sender), {
      type: 'question',
      title: reason === 'switch' ? '切换账号' : '退出登录',
      message: '退出当前账号并关闭已打开的企业工作台窗口？',
      detail: reason === 'switch' ? '退出后可在当前服务器登录另一个账号。' : '下次使用时需要重新登录。',
      buttons: ['取消', reason === 'switch' ? '退出并切换账号' : '退出登录'],
      defaultId: 0,
      cancelId: 0,
    })
    if (response !== 1) return false
    requireSettingsSender(event)
    if (win !== productWindow || win.isDestroyed()) return !productWindow
    const ses = win.webContents.session
    const verified = companyId && await checkCompany(net.fetch, origin, companyId).catch(() => null)
    if (win !== productWindow || win.isDestroyed()) return !productWindow
    if (verified) await signOut(ses, origin)
    if (win !== productWindow || win.isDestroyed()) return !productWindow
    closeProductWindow(win)
    if (!verified) await clearCompanySession(ses)
    return true
  } finally { pendingSignIns.delete(event.sender) }
})
ipcMain.handle('enterprise:check-company', async (event, raw) => {
  requireSettingsSender(event)
  if (pendingSignIns.has(event.sender)) return { ok: false, message: '正在登录，请稍候。' }
  emailChallenges.delete(event.sender)
  const state = {}
  companyChecks.set(event.sender, state)
  let activeWindow
  let activeCompany
  try {
    const { serverOrigin, companyId } = parseCompanyAddress(raw)
    const pinned = readConfig().companyBindings.get(serverOrigin)
    if (pinned && companyId && pinned !== companyId) return { ok: false, message: '地址中的公司标识与已确认的信息不一致。' }
    activeWindow = serverOrigin === connectedOrigin ? productWindow : null
    activeCompany = activeWindow ? connectedCompanyId : ''
    const company = await checkCompany(net.fetch, serverOrigin, activeCompany || pinned || companyId)
    if (companyChecks.get(event.sender) !== state) return { ok: false, message: '连接地址已更改，请重新检查。' }
    state.company = company
    return company
  } catch (error) {
    if (error instanceof CompanyMismatchError && activeCompany && activeWindow === productWindow
        && connectedCompanyId === activeCompany && !activeWindow.isDestroyed()) {
      const ses = activeWindow.webContents.session
      closeProductWindow(activeWindow)
      await clearCompanySession(ses)
    }
    return { ok: false, message: error instanceof CompanyCheckError ? error.message : COMPANY_CHECK_FALLBACK }
  }
})

function matchesCompanyAddress(company, address) {
  return company?.serverOrigin === address.serverOrigin
    && (!address.companyId || address.companyId === company.companyId)
}

ipcMain.handle('enterprise:confirm-company', (event, raw) => {
  requireSettingsSender(event)
  const state = companyChecks.get(event.sender)
  const address = parseCompanyAddress(raw)
  if (!matchesCompanyAddress(state?.company, address)) throw new Error('请先检查当前连接地址。')
  state.confirmed = true
  state.browserLoginUrl = browserLoginUrl(state.company.serverOrigin)
  return { browserLoginAvailable: Boolean(state.browserLoginUrl) }
})

ipcMain.handle('enterprise:open-browser-login', async event => {
  requireSettingsSender(event)
  const state = companyChecks.get(event.sender)
  if (!state?.confirmed || !state.browserLoginUrl) throw new Error('请先确认企业的 HTTPS 连接。')
  try {
    await shell.openExternal(state.browserLoginUrl)
  } catch {
    throw new Error('无法打开默认浏览器。')
  }
})

ipcMain.handle('enterprise:sign-in' , async (event, credentials) => {
  requireSettingsSender(event)
  if (pendingSignIns.has(event.sender)) throw new Error('正在登录，请稍候。')
  pendingSignIns.add(event.sender)
  try {
    const { serverOrigin, username, password } = credentials || {}
    const state = companyChecks.get(event.sender)
    const address = parseCompanyAddress(serverOrigin)
    if (!state?.confirmed || !matchesCompanyAddress(state.company, address)) throw new Error('请先检查并确认企业连接。')
    const { serverOrigin: origin, companyId } = state.company
    emailChallenges.delete(event.sender)
    if (productWindow && !productWindow.isDestroyed() && origin === connectedOrigin) {
      throw new Error('要在当前服务器登录其他账号，请先点“切换账号”。')
    }
    await checkCompany(net.fetch, origin, companyId)
    requireSettingsSender(event)
    const result = await signIn(serverSession(origin, companyId), origin, username, password)
    emailChallenges.set(event.sender, state.company)
    return result
  } finally { pendingSignIns.delete(event.sender) }
})

for (const [channel, operation] of [['enterprise:verify-code', verifyCode], ['enterprise:resend-code', resendCode]]) {
  ipcMain.handle(channel, async (event, code) => {
    requireSettingsSender(event)
    const company = emailChallenges.get(event.sender)
    if (!company) throw new Error('请先验证账号密码。')
    if (pendingSignIns.has(event.sender)) throw new Error('正在登录，请稍候。')
    pendingSignIns.add(event.sender)
    try {
      const { serverOrigin: origin, companyId } = company
      await checkCompany(net.fetch, origin, companyId)
      requireSettingsSender(event)
      const result = await operation(serverSession(origin, companyId), origin, code)
      if (channel === 'enterprise:resend-code') return result
      const connected = await connect(company, BrowserWindow.fromWebContents(event.sender))
      emailChallenges.delete(event.sender)
      return connected
    } finally { pendingSignIns.delete(event.sender) }
  })
}

ipcMain.handle('enterprise:restart-login', event => {
  requireSettingsSender(event)
  if (pendingSignIns.has(event.sender)) throw new Error('正在登录，请稍候。')
  emailChallenges.delete(event.sender)
  companyChecks.delete(event.sender)
})

app.whenReady().then(async () => {
  if (LEGACY_LAYOUT_READER) {
    await require('./enterprise-dsh/legacy-layout-reader.cjs').runLegacyLayoutReader(LEGACY_LAYOUT_WORKER_ARGS)
    return
  }
  if (process.platform === 'win32' && app.isPackaged && !presentation && !SMOKE_STANDALONE && !SMOKE_ENTERPRISE) {
    if (!app.requestSingleInstanceLock()) { app.quit(); return }
    app.setAppUserModelId('TradeLoom.Personal')
    desktopTray = await require('./enterprise-dsh/desktop-tray.cjs').createDesktopTray(require('electron'), {
      title: '织贸工作台 · 个人端',
      busy: () => Boolean(settingsWindow && !settingsWindow.isDestroyed() && pendingSignIns.has(settingsWindow.webContents)),
    })
  }
  installLocalMenu()
  const { serverOrigin, companyId } = readConfig()
  const startupWindow = companyId && serverOrigin && !SMOKE_STANDALONE && !SMOKE_ENTERPRISE
    ? localSettingsWindow(true, true)
    : null
  if (companyId && serverOrigin && !SMOKE_STANDALONE) {
    try {
      const company = await checkCompany(net.fetch, serverOrigin, companyId)
      if (await sessionPolicy(serverSession(serverOrigin, companyId), serverOrigin)) {
        if (startupWindow?.isDestroyed()) return
        await connect(company, startupWindow, { savedStartup: Boolean(startupWindow) })
        return
      }
    } catch { /* A connection that cannot be revalidated requires sign-in. */ }
  }
  if (startupWindow?.isDestroyed()) return
  if (startupWindow && !startupWindow.isDestroyed()) {
    requestSettingsPresentation(startupWindow)
  } else {
    localSettingsWindow(!SMOKE_STANDALONE && !SMOKE_ENTERPRISE)
  }
})

app.on('window-all-closed', () => {
  if (process.platform === 'darwin') return
  // Do not load assistant code just to close a login or setup window.
  const bundled = path.join(__dirname, 'enterprise-dsh')
  const source = path.join(__dirname, '..', 'tradeloom-launcher', 'enterprise-dsh')
  // Follow the loaded host, even if tray setup cached a different module.
  const directory = !require.cache?.[path.join(bundled, 'host.cjs')] && require.cache?.[path.join(source, 'host.cjs')]
    ? source : bundled
  const desktop = !desktopTray && require.cache?.[path.join(directory, 'desktop-tray.cjs')]?.exports
  if (desktop) return desktop.quitAfterLastWindow(app, BrowserWindow)
  app.quit()
})
