'use strict'

const { app, BrowserWindow, Menu, WebContentsView, clipboard, dialog, ipcMain, protocol, safeStorage, session, shell } = require('electron')
const fs = require('node:fs')
const { completedCloudflareTunnelId } = require('./cloudflare-publish.cjs')
const { companyInfo } = require('./connection-protocol.cjs')
const { createClientEndpoint, verifiedCompanyLink } = require('./client-endpoint.cjs')
const path = require('node:path')
const { pathToFileURL } = require('node:url')
const { randomUUID } = require('node:crypto')
const { localAccountAuthority } = require('./local-account.cjs')
const { backendConfig, isReady, isStartupProgressStage, makeBackend, payloadFor, publicResult, configuredConsoleOrigin, permitsConsoleRequest } = require('./backend.cjs')
const { startupPresentation } = require('./startup-presentation.cjs')
const { packagedEdition, localOwnerOptions, localOwnerConsoleOrigin, localOwnerBackend, localOwnerFolderFile } = require('./local-owner-edition.cjs')

const presentationSwitch = '--tradeloom-cua-secondary-inactive='
let presentation = null
let desktopTray
const secondaryRequested = process.argv.some(value => value.startsWith(presentationSwitch))

function withoutPresentationSwitch(argv) {
  return argv.filter(value => !value.startsWith(presentationSwitch))
}

function presentationOptions(width, height, minWidth = 0, minHeight = 0) {
  return presentation ? presentation.options(width, height, minWidth, minHeight) : {}
}

function showWindow(win) {
  if (!presentation) { win.show(); return }
  try { presentation.show(win) }
  catch { app.exit(1) }
}

const mainPage = path.join(__dirname, 'index.html')
const pageUrl = pathToFileURL(mainPage).href

function validIncompleteSetupState(value) {
  if (!value || typeof value !== 'object' || value.ok !== true || value.installed !== true || value.running !== true) return null
  const bools = ['database_running', 'healthy', 'has_admin', 'smtp_configured', 'admin_binding_pending', 'admin_email_verified']
  const projected = { ok: true, installed: true, running: true }
  for (const field of bools) {
    if (value[field] !== undefined) {
      if (typeof value[field] !== 'boolean') return null
      projected[field] = value[field]
    }
  }
  if (typeof value.smtp_from_email === 'string' && value.smtp_from_email.length <= 254
    && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value.smtp_from_email)) {
    projected.smtp_from_email = value.smtp_from_email
  }
  const emailStates = new Set(['missing', 'inactive', 'unbound', 'pending', 'ready'])
  if (value.admin_email_state !== undefined) {
    if (!emailStates.has(value.admin_email_state)) return null
    projected.admin_email_state = value.admin_email_state
  }
  const knownIncomplete = projected.has_admin === false || projected.smtp_configured === false
    || (projected.admin_email_state !== undefined && projected.admin_email_state !== 'ready')
  return knownIncomplete ? projected : null
}

function incompleteSetupState(status) {
  const safe = validIncompleteSetupState(status)
  if (!safe || isReady(status)) return null
  return safe
}

function openServerWindow(backend, options = {}) {
  const { show = true, openWorkbench, openClientEndpoint, openConsole, setupFeedback,
    startupSignal = setupFeedback?.signal, autoStartFresh = false, initialSetupState = null, localOwner = false } = options
  const openSignIn = openConsole ?? ((origin, visible) => openLocalConsole(origin, visible, openWorkbench, openClientEndpoint))
  const win = new BrowserWindow({
    width: 940, height: 710, minWidth: 450, minHeight: 500,
    ...presentationOptions(940, 710, 450, 500), show: false, title: localOwner ? '织贸本机老板版' : '织贸企业服务器',
    autoHideMenuBar: true, webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'), sandbox: true, contextIsolation: true,
      nodeIntegration: false, webviewTag: false, devTools: false, backgroundThrottling: false,
      partition: 'tradeloom-enterprise-server-local',
    },
  })
  let busy = null
  const releaseTray = desktopTray?.watch(win, () => !startupSignal?.aborted)
  win.trayExitBusy = () => Boolean(busy && busy !== 'status')
  const pinnedSetup = Boolean(presentation && setupFeedback && !localOwner)
  let setupShown = !pinnedSetup
  const setupReady = () => !pinnedSetup || (setupShown && !startupSignal.aborted && presentation.isPlaced(win))
  let autoStartFreshHintPending = autoStartFresh === true
  let initialSetupStateHintPending = validIncompleteSetupState(initialSetupState)
  const wc = win.webContents
  function sendHint() {
    if (win.isDestroyed()) return
    const shouldStartFresh = autoStartFreshHintPending
    const setupState = initialSetupStateHintPending
    autoStartFreshHintPending = false
    initialSetupStateHintPending = null
    wc.send('tl-server:startup-hint', {
      autoStartFresh: shouldStartFresh,
      initialSetupState: shouldStartFresh ? null : setupState,
      localOwner: localOwner === true,
    })
  }
  wc.setWindowOpenHandler(() => ({ action: 'deny' }))
  wc.on('will-navigate', (event) => event.preventDefault())
  wc.on('will-redirect', (event) => event.preventDefault())
  wc.on('will-attach-webview', (event) => event.preventDefault())
  wc.session.setPermissionRequestHandler((_contents, _permission, allow) => allow(false))
  wc.session.setPermissionCheckHandler(() => false)

  ipcMain.handle('tl-server:invoke', async (event, action, input) => {
    if (win.isDestroyed() || event.sender !== wc || event.senderFrame !== wc.mainFrame || event.senderFrame.url !== pageUrl) {
      return { ok: false, message: '当前页面不能管理服务器。' }
    }
    if (!setupReady()) return { ok: false, message: '尚未确认副屏上的服务器设置窗口。' }
    try { payloadFor(action, input) }
    catch { return { ok: false, message: '操作或输入不符合服务器工作台要求。' } }
    if (busy) return { ok: false, message: '已有操作正在进行。' }
    if (action !== 'status' && desktopTray?.isQuitting()) {
      return { ok: false, message: '正在退出，暂时无法执行此操作。' }
    }
    busy = action
    try {
      if (action.startsWith('manage-') || action.startsWith('company-')) {
        return { ok: false, message: '请登录工作台后管理服务。' }
      }
      if (action === 'open') {
        let status
        try {
          status = publicResult(await backend('status'))
        } catch {
          return { ok: false, stage: 'status', message: '无法确认服务器状态。请刷新状态后重试打开登录。' }
        }
        if (!isReady(status)) {
          const healthy = status.ok && status.running && status.database_running && status.healthy
          return { ok: false, stage: 'status', message: healthy
            ? '登录设置未就绪。请刷新状态，核对 SMTP 和管理员邮箱后重试。'
            : '未能确认网页服务和数据库均可用。请刷新状态后重试打开登录。' }
        }
        let origin
        try {
          origin = configuredConsoleOrigin(await backend.consoleTarget())
        } catch {
          return { ok: false, stage: 'console-target', message: '无法读取登录地址。请刷新状态后重试打开登录。' }
        }
        if (!origin) return { ok: false, message: '无法打开本机登录，请刷新重试。' }
        try {
          await openSignIn(origin, show)
        } catch {
          return { ok: false, stage: 'login-load', message: '登录页面加载失败。请点击“打开登录”重试。' }
        }
        releaseTray?.()
        setImmediate(() => { if (!win.isDestroyed()) win.close() })
        return { ok: true, message: '已打开登录。' }
      }
      const onStartupProgress = stage => {
        if (action !== 'start' || !isStartupProgressStage(stage) || !busy
            || win.isDestroyed() || wc.isDestroyed() || event.sender !== wc
            || event.senderFrame !== wc.mainFrame || event.senderFrame.url !== pageUrl) return
        wc.send('tl-server:startup-progress', { stage })
      }
      const result = action === 'start' && typeof backend.startWithProgress === 'function'
        ? await backend.startWithProgress(onStartupProgress)
        : await backend(action, input)
      return publicResult(result)
    } catch { return { ok: false, message: '服务器操作未确认完成。请刷新状态后再试。' } }
    finally {
      busy = null
      if (startupSignal?.aborted && !win.isDestroyed()) { releaseTray?.(); win.close() }
    }
  })
  win.on('close', (event) => { if (busy && busy !== 'status') event.preventDefault() })
  const removeHandler = () => ipcMain.removeHandler('tl-server:invoke')
  win.once('closed', removeHandler)
  if (!setupFeedback) {
    wc.on('did-finish-load', sendHint)
    if (show) win.once('ready-to-show', () => {
      if (!win.isDestroyed() && !startupSignal?.aborted) showWindow(win)
    })
    win.loadFile(mainPage).catch(() => app.exit(1))
    return win
  }

  // Only the initial Server setup page needs a deadline. A hidden attempt
  // must not send the automatic Start hint until both load and paint succeed.
  let loaded = false, painted = false, failed = false
  let timer = setTimeout(failSetup, 12000)
  function detach() {
    clearTimeout(timer)
    win.removeListener('ready-to-show', onPaint)
    win.removeListener('closed', finish)
    startupSignal.removeEventListener('abort', cancel)
  }
  function finish() {
    detach()
    setupFeedback.finish()
  }
  function cancel() {
    finish()
    if (!win.isDestroyed()) win.close()
  }
  function present() {
    if (!loaded || !painted || failed || startupSignal.aborted || win.isDestroyed()) return
    // A fresh hint can start installation. Withhold it and IPC until the
    // inactive secondary window has passed both placement checks.
    if (pinnedSetup) {
      try { presentation.show(win) }
      catch { failSetup(); return }
      if (failed || startupSignal.aborted || win.isDestroyed()) return
      setupShown = true
    }
    wc.on('did-finish-load', () => { if (setupReady()) sendHint() })
    sendHint()
    if (!pinnedSetup) showWindow(win)
    finish()
  }
  function onPaint() { painted = true; present() }
  function failSetup() {
    if (failed || startupSignal.aborted || win.isDestroyed()) return
    failed = true
    clearTimeout(timer)
    setupFeedback.pause()
    win.trayExitBusy = () => true
    releaseTray?.()
    win.removeListener('closed', removeHandler)
    removeHandler()
    if (!wc.isDestroyed()) wc.stop()
    if (presentation) { finish(); app.exit(1); return }
    void offerRetry()
  }
  async function offerRetry() {
    if (win.isDestroyed() || startupSignal.aborted) return
    // A pending tray stop can still be denied. Let it settle first.
    if (desktopTray?.isQuitting()) { timer = setTimeout(offerRetry, 250); return }
    try {
      const { response } = await dialog.showMessageBox({
        type: 'error', message: '服务器设置页面未能加载。', detail: '请重试，或关闭后重新打开服务端。',
        buttons: ['重试', '关闭'], defaultId: 0, cancelId: 1,
      })
      if (win.isDestroyed() || startupSignal.aborted || desktopTray?.isQuitting()) return
      if (response === 0) {
        detach()
        setupFeedback.resume()
        // Keep one window alive while replacing the failed renderer.
        openServerWindow(backend, options)
        win.destroy()
        return
      }
    } catch { /* If recovery itself fails, close instead of prompting again. */ }
    if (!win.isDestroyed() && !startupSignal.aborted) { finish(); app.quit() }
  }
  win.once('closed', finish)
  startupSignal.addEventListener('abort', cancel, { once: true })
  win.once('ready-to-show', onPaint)
  try { win.loadFile(mainPage).then(() => { loaded = true; present() }, failSetup) }
  catch { failSetup() }
  return win
}

function openConfiguredWorkbench(options) {
  const bundled = path.join(__dirname, 'enterprise-dsh', 'host.cjs')
  const source = path.join(__dirname, '..', 'tradeloom-launcher', 'enterprise-dsh', 'host.cjs')
  const host = fs.existsSync(bundled) ? bundled : source
  if (!fs.existsSync(host)) return null
  const accountModule = path.join(path.dirname(host), 'account-provider.cjs')
  const localBusiness = options.requireOwner && options.mode === 'personal'
  const assistantModule = path.join(path.dirname(host), 'assistant-provider.cjs')
  const authority = options.nativeAccountAuthority
  let localProvider, workflowFolderPath
  if (localBusiness && authority && options.ownerCompany && fs.existsSync(assistantModule)) {
    workflowFolderPath = async (canvas, revision, signal) => {
      if (!authority.ownsSession() || signal.aborted) return null
      const identity = await require(assistantModule).readScope(options.session, options.origin, {}, signal)
      if (!identity || identity.revision !== revision || signal.aborted || !authority.ownsSession()) return null
      return localOwnerFolderFile(app.getPath('userData'), options.origin, options.ownerCompany, identity.scope, canvas)
    }
  }
  if (localBusiness && authority && options.ownerCompany && safeStorage) {
    const bundledStore = path.join(__dirname, 'local-provider-store.cjs')
    const storePath = fs.existsSync(bundledStore) ? bundledStore
      : path.join(__dirname, '..', 'tradeloom-enterprise-client', 'local-provider-store.cjs')
    let store, editorScope
    const storage = () => store ??= require(storePath).createLocalProviderStore(app.getPath('userData'), safeStorage)
    const scopeArgs = scope => [options.origin, options.ownerCompany, scope]
    localProvider = {
      hasLocalDeepSeekKey(scope) {
        try { return authority.ownsSession() && storage().describe(...scopeArgs(scope)).configured }
        catch { return false }
      },
      readLocalDeepSeekKey(scope) {
        if (authority.ownsSession()) return storage().read(...scopeArgs(scope))
      },
      async edit({ operation, value, current, revision, signal }) {
        if (!authority.ownsSession() || !current() || !storage().available()) return null
        const identity = await require(assistantModule).readScope(options.session, options.origin, {}, signal)
        if (!identity || identity.revision !== revision || !authority.ownsSession() || !current()) return null
        if (operation === 'describe') editorScope = identity.scope
        if (editorScope !== identity.scope) return null
        const args = scopeArgs(identity.scope)
        if (operation === 'set') storage().set(...args, value)
        else if (operation === 'unset') storage().unset(...args)
        else if (operation !== 'describe') return null
        return storage().describe(...args)
      },
    }
  }
  const nativeAccount = fs.existsSync(accountModule) && options.nativeAccountAuthority
    ? require(accountModule).createAccountProvider({
      origin: options.origin, session: options.session,
      profileBase: path.join(app.getPath('userData'), 'stage617-native-account'),
      ...authority, ...localProvider, localOwnerPersonal: localBusiness,
    }) : null
  const nativeAssistant = localBusiness && authority && fs.existsSync(assistantModule)
    && (fs.existsSync(path.join(path.dirname(host), 'original-runtime-desktop040', 'release-manifest.json'))
      || fs.existsSync(path.join(path.dirname(host), 'original-runtime', 'release-manifest.json')))
    ? require(assistantModule).createAssistantProvider({
      origin: options.origin, session: options.session, ownsSession: authority.ownsSession,
      profileBase: path.join(app.getPath('userData'), 'original-assistant-profiles'),
      localOwner: true, ...localProvider,
      resolveMemoryScope: params => nativeAccount?.resolveMemoryScope(params),
    }) : null
  return require(host).openEnterpriseWorkbench({
    ...options, nativeAccount, nativeAssistant, editLocalProvider: localProvider?.edit,
    localFilePlatform: localBusiness && authority ? { dialog, shell } : undefined,
    workflowFolderPath, sessionFromPartition: name => session.fromPartition(name),
  })
}

class OwnerHandoffTimeout extends Error {}

async function openLocalConsole(origin, show, openWorkbench = openConfiguredWorkbench, openClientEndpoint, onActivationResult, backend, edition = 'server', ownerSession, ownerCompany, ownerStartupSignal) {
  const localOwner = edition === 'local-owner'
  if (localOwner && !localOwnerConsoleOrigin(origin + '/enterprise/console/')) throw new Error('Local Owner only opens its exact loopback server.')
  const consoleUrl = origin + '/enterprise/console/'
  const signInUrl = origin + '/accounts/login/'
  const homeUrl = origin + '/enterprise/'
  const win = new BrowserWindow({
    show: localOwner || presentation ? false : show, width: 1050, height: 760,
    ...presentationOptions(1050, 760), title: '织贸企业控制台', autoHideMenuBar: false,
    webPreferences: {
      sandbox: true, contextIsolation: true, nodeIntegration: false, webviewTag: false,
      devTools: false, partition: 'tradeloom-server-console-' + randomUUID(),
    },
  })
  const wc = win.webContents
  let openingWorkbench = false
  let shellWindow = null
  if (!localOwner) desktopTray?.watch(win, () => !shellWindow)
  let activeMode = localOwner ? 'personal' : 'server'
  let switchingMode = false
  const sessionForConsole = wc.session
  let handoffError
  const parentOwnsOrigin = () => !handoffError && !win.isDestroyed() && !wc.isDestroyed()
    && wc.getURL() === homeUrl && wc.mainFrame.url === homeUrl && wc.session === sessionForConsole
  let openMode
  const switchMode = async (current, currentMode, targetMode) => {
    const expectedTarget = currentMode === 'personal' ? 'server' : 'personal'
    if (!localOwner || targetMode !== expectedTarget || switchingMode || shellWindow !== current
        || activeMode !== currentMode || !parentOwnsOrigin()
        || !localOwnerConsoleOrigin(origin + '/enterprise/console/')) return false
    switchingMode = true
    try {
      const successor = await openMode(targetMode)
      if (!successor || successor.isDestroyed() || shellWindow !== current || activeMode !== currentMode || !parentOwnsOrigin()) {
        if (successor && !successor.isDestroyed()) successor.destroy()
        return false
      }
      shellWindow = successor
      activeMode = targetMode
      return true
    } finally { switchingMode = false }
  }
  openMode = async mode => {
    if (!parentOwnsOrigin() || (localOwner && !localOwnerConsoleOrigin(origin + '/enterprise/console/'))) return null
    const accountAuthority = localAccountAuthority(origin, win, wc, homeUrl, backend)
    const nativeAccountAuthority = accountAuthority && {
      ...accountAuthority, stockTools: localOwner && mode === 'personal',
    }
    const openEndpoint = openClientEndpoint && (options => openClientEndpoint({
      ...options, consoleSession: wc.session, onActivationResult,
      onActivationStart: () => { if (!win.isDestroyed()) win.destroy() },
    }))
    const databaseBackup = typeof backend?.databaseBackup === 'function' && (async (action, authorize) => {
      const currentTarget = localOwner
        ? localOwnerConsoleOrigin(await backend.localConsoleTarget())
        : configuredConsoleOrigin(await backend.consoleTarget())
      if (!await authorize() || currentTarget !== origin || !parentOwnsOrigin()) return { ok: false, code: 'denied' }
      const cookies = await wc.session.cookies.get({ url: homeUrl, name: 'sessionid' })
      const [cookie] = cookies
      if (cookies.length !== 1 || !cookie.hostOnly || !cookie.httpOnly || cookie.path !== '/'
          || cookie.domain !== new URL(origin).hostname || cookie.secure !== origin.startsWith('https:')
          || typeof cookie.value !== 'string' || !/^[a-z0-9]{32}$/.test(cookie.value)
          || !await authorize() || !parentOwnsOrigin()) {
        return { ok: false, code: 'denied' }
      }
      return backend.databaseBackup(action, cookie.value)
    })
    let child
    child = await openWorkbench({ BrowserWindow, WebContentsView, parent: win, origin,
      session: wc.session, mode, requireOwner: localOwner, ownerCompany,
      ...(localOwner ? { canShow: parentOwnsOrigin, ownerTray: !presentation && desktopTray } : {}),
      startupPresentation: presentation?.secondarySurface, nativeAccountAuthority,
      openClientEndpoint: localOwner ? undefined : openEndpoint, databaseBackup,
      onEditionSwitch: localOwner ? targetMode => switchMode(child, mode, targetMode) : undefined,
    })
    if (!child || child.isDestroyed() || !parentOwnsOrigin()) {
      if (child && !child.isDestroyed()) child.destroy()
      return null
    }
    desktopTray?.watch(child)
    child.once('closed', async () => {
      if (desktopTray?.isQuitting()) return
      if (shellWindow !== child) return
      shellWindow = null
      if (win.isDestroyed()) return
      let cleanupTimer
      try {
        const clearing = wc.session.clearStorageData({ origin, storages: ['cookies'] })
        const sessionEnded = child.enterpriseWorkbenchCloseReason === 'authorization-changed'
          || child.enterpriseWorkbenchCloseReason === 'signed-out'
        if (localOwner && (!desktopTray || sessionEnded)) {
          // This private partition is never reused. A revoked window cannot be restored
          // from the tray, so a stuck cookie deletion must not hold the instance lock.
          await Promise.race([clearing, new Promise(resolve => { cleanupTimer = setTimeout(resolve, 5000) })])
        } else await clearing
        if (win.isDestroyed() || (localOwner && desktopTray?.isQuitting())) return
        if (localOwner) { win.destroy(); return }
        await win.loadURL(signInUrl)
        if (show && !win.isDestroyed()) showWindow(win)
      } catch {
        if (!win.isDestroyed() && !(localOwner && desktopTray?.isQuitting())) win.destroy()
      } finally {
        if (cleanupTimer) clearTimeout(cleanupTimer)
      }
    })
    return child
  }
  wc.on('did-finish-load', async () => {
    if (localOwner || openingWorkbench || shellWindow || wc.getURL() !== homeUrl) return
    openingWorkbench = true
    try {
      const mode = localOwner ? 'personal' : 'server'
      const child = await openMode(mode)
      if (!child || child.isDestroyed()) return
      shellWindow = child
      activeMode = mode
      win.hide()
    } catch {
      // Keep the authenticated web portal if the optional shell cannot open.
    } finally {
      openingWorkbench = false
    }
  })
  win.once('closed', () => {
    if (shellWindow && !shellWindow.isDestroyed()) shellWindow.destroy()
  })
  const allowed = (event, legacyUrl) => {
    if (!permitsConsoleRequest(origin, event.url ?? legacyUrl)) event.preventDefault()
  }
  wc.on('will-navigate', allowed)
  wc.on('will-redirect', allowed)
  wc.on('will-attach-webview', (event) => event.preventDefault())
  wc.setWindowOpenHandler(() => ({ action: 'deny' }))
  wc.session.webRequest.onBeforeRequest((details, done) => done({ cancel: !permitsConsoleRequest(origin, details.url) }))
  wc.session.setPermissionRequestHandler((_contents, _permission, allow) => allow(false))
  wc.session.setPermissionCheckHandler(() => false)
  if (!localOwner && show && presentation) win.once('ready-to-show', () => { if (!win.isDestroyed()) showWindow(win) })
  win.setMenu(Menu.buildFromTemplate([{
    id: 'personal-client-address',
    label: '公网发布与个人端连接',
    submenu: [
      { label: origin, enabled: false },
      { label: origin.startsWith('https:') ? '已配置的 HTTPS 入口' : '仅供本机个人端使用', enabled: false },
      { id: 'copy-personal-client-address', label: '登录后可在设置中复制公司连接', enabled: false },
    ],
  }, {
    id: 'return-to-enterprise-console',
    label: '返回企业控制台',
    accelerator: 'Alt+Left',
    click: () => { if (!win.isDestroyed()) win.loadURL(consoleUrl).catch(() => {}) },
  }]))
  try {
    if (localOwner) {
      if (typeof ownerSession !== 'string' || !/^[a-z0-9]{32}$/.test(ownerSession)) throw new Error('Missing local session.')
      // One budget for the final UI handoff, after service preparation and upgrades.
      const { promise: interrupted, reject } = Promise.withResolvers()
      // Invalidate canShow synchronously, before the rejected race unwinds.
      const interrupt = reason => {
        handoffError ??= reason
        reject(handoffError)
      }
      const cancel = () => interrupt(new Error('Owner startup cancelled.'))
      const timer = setTimeout(() => interrupt(new OwnerHandoffTimeout()), 60_000)
      ownerStartupSignal?.addEventListener('abort', cancel, { once: true })
      win.once('closed', cancel)
      try {
        ownerStartupSignal?.throwIfAborted()
        await Promise.race([interrupted, sessionForConsole.cookies.set({ url: homeUrl, name: 'sessionid', value: ownerSession,
          path: '/', httpOnly: true, secure: false, sameSite: 'strict' })])
        if (handoffError) throw handoffError
        await Promise.race([interrupted, win.loadURL(homeUrl)])
        shellWindow = await Promise.race([interrupted, openMode('personal')])
        if (handoffError) throw handoffError
        if (!shellWindow || shellWindow.isDestroyed()) throw new Error('Local Owner workbench unavailable.')
      } finally {
        clearTimeout(timer)
        win.removeListener('closed', cancel)
        ownerStartupSignal?.removeEventListener('abort', cancel)
      }
    } else {
      await win.loadURL(signInUrl)
    }
    return win
  } catch (error) {
    if (!win.isDestroyed()) win.destroy()
    throw error
  }
}

class ManagedHttpsStartError extends Error {
  constructor(message = '无法恢复本安装的 HTTPS 连接器。请检查本安装的连接器配置和网络后重试。') {
    super(message)
  }
}

function managedRecoveryRetryError(status) {
  return status?.ok === false && status.reason === 'windows-login-recovery-enable-failed'
    ? new ManagedHttpsStartError('公网连接已配置，但 Windows 登录时自动恢复任务未能启用。请在此重试。')
    : null
}

async function privateBindingMatches(dataRoot, origin, tunnelId) {
  try {
    const binding = JSON.parse(await fs.promises.readFile(path.join(dataRoot, 'cloudflare-private', 'binding.json'), 'utf8'))
    return binding.target === origin && binding.tunnelId === tunnelId
  } catch { return false }
}

async function openInstalledSignIn(backend, open = openLocalConsole, dataRoot, probeFetch = (url, options) =>
  session.fromPartition('tradeloom-client-endpoint-probe').fetch(url, options), { localOwner = false, onFreshUninstalled, onIncompleteSetup } = {}) {
  try {
    let status = await (backend.statusWithConsoleTarget ? backend.statusWithConsoleTarget() : backend('status'))
    const stopped = status.ok && status.installed === true && status.running === false
    if (!stopped && !isReady(status)) {
      if (status.ok === true && status.installed === false && status.running === false) onFreshUninstalled?.()
      const initialSetupState = incompleteSetupState(status)
      if (initialSetupState) onIncompleteSetup?.(initialSetupState)
      return false
    }
    // A stopped installation can require startup before consoleTarget is available.
    let started = false
    const readOrigin = async (current = status) => localOwner
      ? localOwnerConsoleOrigin(current.local_console_target || await backend.localConsoleTarget())
      : configuredConsoleOrigin(await backend.consoleTarget())
    let origin = localOwner
      ? await readOrigin().catch(() => null)
      : configuredConsoleOrigin(status.console_target) || await readOrigin().catch(() => null)
    if (!origin && localOwner) return false
    if (!origin && stopped) {
      status = await backend('start')
      const retryError = managedRecoveryRetryError(status)
      if (retryError) throw retryError
      if (!isReady(status)) return false
      started = true
      origin = await readOrigin()
    }
    if (!origin) return false
    const tunnelId = !localOwner && dataRoot && await completedCloudflareTunnelId(dataRoot, origin)
    if (tunnelId && !await privateBindingMatches(dataRoot, origin, tunnelId)) {
      // A separately managed connector may still serve this installation.
      try {
        if (!isReady(status)) throw new ManagedHttpsStartError()
        const local = await backend('company-read')
        if (!await verifiedCompanyLink(origin, companyInfo(local.ok && local.company), probeFetch)) throw new ManagedHttpsStartError()
      } catch { throw new ManagedHttpsStartError() }
    } else if (!started && (stopped || tunnelId)) {
      try {
        status = await backend('start')
        const retryError = managedRecoveryRetryError(status)
        if (retryError) throw retryError
        if (tunnelId && (!status.ok || !status.running)) throw new ManagedHttpsStartError()
      } catch (error) {
        if (error instanceof ManagedHttpsStartError) throw error
        if (tunnelId) throw new ManagedHttpsStartError()
        throw error
      }
    }
    if (!isReady(status)) {
      const initialSetupState = incompleteSetupState(status)
      if (initialSetupState) onIncompleteSetup?.(initialSetupState)
      return false
    }
    await open(origin, true)
    return true
  } catch (error) {
    if (error instanceof ManagedHttpsStartError) throw error
    return false
  }
}

function startupFeedback(localOwner = false) {
  let win
  let started = null
  let accumulated = 0
  function elapsedMs() {
    return Math.floor(accumulated + (started === null ? 0 : performance.now() - started))
  }
  const controller = new AbortController()
  let timer
  let mayShow = false
  let upgrading = false
  let stage = 'checking'
  function progress(next) {
    if (next !== 'checking' && next !== 'workbench' && !isStartupProgressStage(next)) return
    stage = next
    if (win && !win.isDestroyed()) win.webContents.send('tl-server:splash-phase', upgrading ? 'upgrade' : stage)
  }
  async function present() {
    mayShow = true
    try {
      if (!win) {
        win = new BrowserWindow({
          show: false, width: 480, height: 190, ...presentationOptions(480, 190), resizable: false, maximizable: false,
          title: localOwner ? '织贸本机老板版 · 正在启动' : '织贸企业服务器 · 正在启动', autoHideMenuBar: true, backgroundColor: '#f8fafc',
          webPreferences: {
            sandbox: true, contextIsolation: true, nodeIntegration: false, devTools: false,
            backgroundThrottling: false, preload: path.join(__dirname, 'startup-feedback.cjs'),
          },
        })
        win.once('closed', cancel)
        win.on('close', event => { if (upgrading) event.preventDefault() })
      }
      const page = `<!doctype html><meta charset="utf-8">
      <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
      <style>
      /* Let the margins give way before the stage, counters or motion control. */
      body{--room:calc(100vh - 9em);margin:clamp(4px,var(--room),18px) clamp(4px,100vw - 30.5em,26px);color:#17283b;background:#f8fafc;font:14px "Microsoft YaHei UI",sans-serif}
      header,footer{display:flex;align-items:center;justify-content:space-between;gap:clamp(3px,100vw - 31em,8px)}
      footer{margin-top:clamp(2px,100vh - 11em,10px);font-size:12px}
      [role=timer],button{white-space:nowrap}
      h1,p{text-wrap:balance}
      #startup-step-time{margin-left:auto;font-variant-numeric:tabular-nums}
      #startup-static{display:none}
      #startup-elapsed,footer{color:#516175;font-variant-numeric:tabular-nums}
      button{font:inherit;color:var(--accent);background:none;border:0;padding:2px;cursor:pointer}
      @media(prefers-color-scheme:dark){
        body{background:#12141c;color:#eef3ff}
        #startup-elapsed,footer{color:#afbdd1}
        body{--border:#303746;--accent:#91b4ff}
      }
      :root{--border:#d7dde7;--accent:#2563eb}
      h1{font-size:20px;margin:0}
      p{margin:clamp(2px,var(--room),9px) 0 clamp(3px,var(--room),13px);line-height:1.5}
      .startup-track { height:5px; border-radius:5px; overflow:hidden; background:var(--border); }
      .startup-track::after {
        content:""; display:block; width:25%; height:100%; border-radius:inherit;
        background:var(--accent); will-change:transform;
      }
      @media (prefers-reduced-motion:no-preference) {
        .startup-track::after { animation:startup-sweep 1.4s linear infinite alternate; }
      }
      @media (prefers-reduced-motion:reduce) {
        :root:not(.startup-animate) #startup-static{display:inline-block}
        .startup-track::after { transform:translateX(var(--step,0%)); }
        [data-phase="runtime-files"] { --step:60%; }
        [data-phase="runtime-packages"] { --step:80%; }
        [data-phase="runtime-database"] { --step:100%; }
        [data-phase="postgresql"] { --step:120%; }
        [data-phase="application"] { --step:180%; }
        [data-phase="business-data"] { --step:200%; }
        [data-phase="pages-access"] { --step:220%; }
        [data-phase="web-service"] { --step:240%; }
        [data-phase="workbench"] { --step:300%; }
        .startup-animate .startup-track::after { animation:startup-sweep 1.4s linear infinite alternate; }
      }
      @keyframes startup-sweep {
        from { transform:translateX(0); }
        to { transform:translateX(300%); }
      }
      @media (forced-colors:active) {
        .startup-track::after { background:Highlight; forced-color-adjust:none; }
      }
      </style>
      <header><h1>${upgrading ? (localOwner ? '正在升级本机老板版' : '正在升级企业服务端') : localOwner ? '正在打开老板工作台' : '正在准备服务器'}</h1><span id="startup-elapsed" role="timer" data-offset-ms="${elapsedMs()}">已等待 ${Math.floor(elapsedMs() / 1000)} 秒</span></header>
      <p id="startup-stage" role="status">${upgrading ? '正在保留恢复副本并更新本机服务，请勿关机。' : localOwner ? '正在准备本机数据库和服务，首次启动可能需要几分钟。' : '正在检查本机服务和连接配置，请稍候。'}</p>
      <div class="startup-track" role="progressbar" aria-label="${upgrading ? '正在升级本机服务' : '正在准备本机服务'}"></div>
      <footer><span>${upgrading ? '升级期间请勿关机。' : '首次启动可能需要几分钟。'}<span id="startup-static">${upgrading ? '进度条保持静止。' : '进度条随步骤更新。'}</span></span>
      <span id="startup-step-time" role="timer"></span>
      <button id="startup-toggle" type="button" hidden aria-pressed="false">开启动画</button></footer>`
      await win.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(page))
      if (mayShow && win && !win.isDestroyed()) {
        progress(stage)
        if (presentation) presentation.show(win)
        else win.showInactive()
      }
    } catch {
      // The optional indicator must not interrupt the real startup path.
    }
  }
  function pause() {
    accumulated = elapsedMs()
    started = null
    clearTimeout(timer)
    mayShow = false
    if (win && !win.isDestroyed()) win.hide()
  }
  function resume() {
    started ??= performance.now()
    clearTimeout(timer)
    stage = 'checking'
    timer = setTimeout(present, 250)
  }
  resume()
  function cancel() {
    controller.abort()
    app.quit()
  }
  function finish() {
    clearTimeout(timer)
    mayShow = false
    if (win && !win.isDestroyed()) {
      win.removeListener('closed', cancel)
      win.destroy()
    }
    win = null
  }
  function beginUpgrade() {
    started ??= performance.now()
    clearTimeout(timer)
    upgrading = true
    void present()
  }
  function endUpgrade() {
    if (!upgrading) return
    upgrading = false
    void present()
  }
  return { signal: controller.signal, progress, pause, resume, beginUpgrade, endUpgrade, isUpgrading: () => upgrading, finish }
}

// A prepared journal can survive a crash between the two directory moves.
// This is a location for manual inspection only. Never choose the newest copy.
function preparedUpgradeFolder(root) {
  const directory = name => fs.lstatSync(name).isDirectory()
  const regular = (name, limit = Infinity) => {
    const info = fs.lstatSync(name)
    if (!info.isFile() || info.nlink !== 1 || !info.size || info.size > limit) throw new Error('Unexpected upgrade file')
    return info
  }
  if (!directory(root) || fs.realpathSync.native(root).toLowerCase() !== root.toLowerCase()) return
  const names = fs.readdirSync(root).filter(name => /^upgrade-/i.test(name))
  if (names.length !== 1 || !/^upgrade-\d{8}T\d{9}-[0-9a-f]{8}$/.test(names[0])) return
  const copy = path.join(root, names[0])
  if (!directory(copy)) return
  const journal = path.join(copy, 'state.txt')
  const prepared = regular(journal, 512)
  if (fs.readFileSync(journal, 'utf8').trim() !==
      'prepared: old app and cold database must be recovered together; never restore code alone after migration.') return
  for (const app of ['app', 'staged-app']) {
    if (!directory(path.join(copy, app))) return
    regular(path.join(copy, app, 'manage.py'))
  }
  const config = base => {
    const file = path.join(base, 'server-config.json')
    if (regular(file, 65536).mtimeMs > prepared.mtimeMs) throw new Error('Configuration changed since staging')
    return fs.readFileSync(file)
  }
  const current = config(root)
  if (!current.equals(config(copy))) return
  const settings = JSON.parse(current.toString('utf8').replace(/^\uFEFF/, ''))
  for (const [key, suffix] of [['install_root', ''], ['app_root', 'app'], ['runtime_root', 'runtime'], ['postgres_data', 'postgres-data']]) {
    if (!path.isAbsolute(settings[key]) || path.resolve(settings[key]).toLowerCase() !== path.join(root, suffix).toLowerCase()) return
  }
  // An ordinary restart can make an old prepared copy stale. Compare metadata only.
  const controls = []
  for (const base of [root, copy]) {
    const pg = path.join(base, 'postgres-data')
    if (!directory(pg) || !directory(path.join(pg, 'global')) || fs.lstatSync(path.join(pg, 'postmaster.pid'), { throwIfNoEntry: false })) return
    regular(path.join(pg, 'PG_VERSION'))
    controls.push(regular(path.join(pg, 'global', 'pg_control')))
  }
  const [live, saved] = controls
  if (live.size !== saved.size || live.mtimeMs !== saved.mtimeMs || live.mtimeMs > prepared.mtimeMs) return
  return copy
}

function missingAppNotice(dataRoot) {
  const root = path.resolve(dataRoot)
  const absent = () => !fs.lstatSync(path.join(root, 'app'), { throwIfNoEntry: false })
  try {
    if (!absent() || !fs.lstatSync(path.join(root, 'server-config.json'), { throwIfNoEntry: false })?.isFile()) return
  } catch { return }
  if (presentation) return '未找到本机服务程序目录。请从开始菜单正常打开，查看升级恢复提示。'
  let copy
  try { copy = preparedUpgradeFolder(root) } catch { /* Never expose raw file errors or guess a location. */ }
  try { if (!absent()) return } catch { return }
  return '数据目录：' + root + '\n' +
    (copy ? '待核对的升级副本（尚未验证能否恢复）：' + copy : '未能确认对应的升级副本，请勿自行选择。') +
    '\n\n如果正在升级，请等待完成后再打开。若升级已中断，请保留整个数据目录和所有升级副本，联系管理员核对同一次升级的程序、数据库和配置。请勿覆盖、删除或单独还原。'
}

function packagedServiceState(packageRoot, dataRoot) {
  // Read the list from the package only. Two RCs can have the same marketing version.
  const assets = path.join('enterprise_portal', 'desktop-assets-v14.json')
  const read = (root, file, limit = 4 * 1024 * 1024, allowEmpty = false) => {
    const name = path.join(root, file)
    const info = fs.statSync(name, { throwIfNoEntry: false })
    if (!info?.isFile() || (!allowEmpty && info.size < 1) || info.size > limit) throw new Error('Invalid application file')
    return fs.readFileSync(name)
  }
  let expected
  try {
    const marker = read(packageRoot, assets, 16384)
    const { desktop, required, updateFiles, businessIndex } = JSON.parse(marker.toString('utf8'))
    const minimum = [
      'enterprise_portal/templates/enterprise_portal/service_home.html',
      'enterprise_portal/portable_canvas.py',
      'enterprise_portal/templates/enterprise_portal/workbench_workflow_canvas.html',
      'enterprise_portal/static/enterprise_portal/workbench-workflow-canvas.css',
      'enterprise_portal/static/enterprise_portal/dsh-workflow.css',
      'enterprise_portal/static/enterprise_portal/workbench-workflow-canvas.js',
      'enterprise_portal/static/enterprise_portal/workbench-workflow-node-editor.js',
      'enterprise_portal/static/enterprise_portal/dsh-workflow-geometry.js',
      'enterprise_portal/management/commands/prepare_enterprise_startup.py',
      'enterprise_portal/workbooks.py',
      'workbench/intake/api.py',
      'workbench/intake/parser.py',
      'enterprise_portal/policy.py',
      'enterprise_portal/middleware.py',
      'enterprise_portal/customer_breaks.py',
      'enterprise_portal/templates/enterprise_portal/overview_display.html',
      'enterprise_portal/templates/enterprise_portal/trade_recall.html',
      'enterprise_portal/templates/enterprise_portal/trade.html',
      'enterprise_portal/templates/enterprise_portal/portal_access_denied.html',
      'enterprise_portal/static/enterprise_portal/overview_display.css',
      'workbench/templates/workbench/customer_snapshot.html',
      'enterprise_portal/migrations/0065_entry_submission.py',
      'enterprise_portal/models.py',
      'enterprise_portal/static/enterprise_portal/reply-duration.js',
      'enterprise_portal/static/enterprise_portal/registration-tabs.js',
      'enterprise_portal/static/enterprise_portal/trade-section-links.js',
      'enterprise_portal/static/enterprise_portal/catalog-images.js',
      'workbench/static/workbench/products-tabs.js',
      'enterprise_portal/templates/enterprise_portal/catalog_images.html',
      'workbench/templates/workbench/products.html',
      'workbench/templates/workbench/home.html',
      'enterprise_portal/trade_cash.py',
      'workbench/static/workbench/styles.css',
      'workbench/templates/workbench/intake_sources.html',
      'workbench/templates/workbench/enterprise_source_field_preview.html',
      'workbench/intake/mapping.py',
      'workbench/static/workbench/enterprise-source-fields.js',
      'enterprise_portal/trade_attributes.py',
      'enterprise_portal/trade_units.py',
      'enterprise_portal/trade_scorecard.py',
      'workbench/static/workbench/sku-ledger.js',
      'enterprise_portal/templates/enterprise_portal/directory.html',
      'enterprise_portal/market_trials.py',
      'workbench/templates/workbench/owner_market_trials.html',
      'enterprise_portal/delivery_versions.py',
      'workbench/templates/workbench/deliverable_versions.html',
      'enterprise_portal/business_workflows.py',
      'enterprise_portal/retail_pages.py',
      'enterprise_portal/trade_logic.py',
      'enterprise_portal/assistant_records.py',
      'enterprise_portal/templates/enterprise_portal/trade_parcel_report.html',
      'enterprise_portal/trade_buyer.py',
      'enterprise_portal/trade_visit.py',
      'enterprise_portal/trade_samples.py',
      'enterprise_portal/static/enterprise_portal/trade-row.js',
      'enterprise_portal/trade_style_report.py',
      'enterprise_portal/workbook_review.py',
      'enterprise_portal/trade_payment_check.py',
      'enterprise_portal/owner_sku_catalog.py',
      'enterprise_portal/owner_sku_transfer.py',
      'enterprise_portal/workbook_pictures.py',
      'enterprise_portal/templates/enterprise_portal/workbook_print.html',
      'enterprise_portal/trade_artwork.py',
      'enterprise_portal/trade_payables.py',
      'enterprise_portal/trade_recall.py',
      'enterprise_portal/trade_evidence.py',
      'enterprise_portal/trade_price_trial.py',
      'enterprise_portal/trade_wages.py',
      'enterprise_portal/trade_forms.py',
      'enterprise_portal/trade_bom.py',
      'enterprise_portal/company_profile.py',
      'enterprise_portal/purchase_draft.py',
      'enterprise_portal/trade_market_sample.py',
      'workbench/prospecting/routes.py',
      'enterprise_portal/static/enterprise_portal/console.js',
      'enterprise_portal/trade_contacts.py',
      'enterprise_portal/save_confirmation.py',
      'workbench/static/workbench/inquiry-transcript.js',
    ]
    const extraAssets = [
      'enterprise_portal/static/enterprise_portal/deadlines.js',
      'enterprise_portal/static/enterprise_portal/journey-return.js',
      'enterprise_portal/static/enterprise_portal/material-preview.js',
      'enterprise_portal/static/enterprise_portal/material-surface.js',
      'enterprise_portal/static/enterprise_portal/panel-snapshot.js',
      'enterprise_portal/static/enterprise_portal/stock-entry-readonly.js',
      'enterprise_portal/static/enterprise_portal/swatch-search.js',
      'enterprise_portal/static/enterprise_portal/trade-demand.js',
      'enterprise_portal/static/enterprise_portal/workflow-record-target.js',
      'workbench/static/workbench/artifact-browser.js',
      'workbench/static/workbench/delivery-return.js',
      'workbench/static/workbench/enterprise-customer.js',
      'workbench/static/workbench/intake.js',
      'workbench/static/workbench/owner-customer-followup.js',
      'workbench/static/workbench/inquiry-transcript.js',
      'enterprise_portal/static/enterprise_portal/workbench-workflow-canvas.js',
      'enterprise_portal/static/enterprise_portal/workbench-workflow-node-editor.js',
      'enterprise_portal/static/enterprise_portal/dsh-workflow-geometry.js',
      'workbench/static/workbench/sku-ledger.js',
      'workbench/static/workbench/enterprise-source-fields.js',
      'enterprise_portal/static/enterprise_portal/console.js',
      'enterprise_portal/static/enterprise_portal/reply-duration.js',
      'enterprise_portal/static/enterprise_portal/registration-tabs.js',
      'enterprise_portal/static/enterprise_portal/live-permissions.js',
      'enterprise_portal/static/enterprise_portal/trade-section-links.js',
      'enterprise_portal/static/enterprise_portal/catalog-images.js',
      'workbench/static/workbench/products-tabs.js',
      'enterprise_portal/static/enterprise_portal/trade-row.js',
      'config/enterprise_settings.py',
      'enterprise_portal/static/enterprise_portal/receipt-ocr/v1/tesseract-core-lstm.wasm.js',
      'enterprise_portal/static/enterprise_portal/receipt-ocr/v1/chi_sim.traineddata',
      'enterprise_portal/static/enterprise_portal/receipt-ocr/v1/LICENSE-core.txt',
      'enterprise_portal/static/enterprise_portal/receipt-ocr/v1/LICENSE-data.txt',
      'enterprise_portal/static/enterprise_portal/receipt-ocr/v1/reader.js',
      'enterprise_portal/static/enterprise_portal/receipt-ocr/v1/worker.js',
      'enterprise_portal/static/enterprise_portal/receipt-ocr/v1/NOTICE.txt',
    ]
    if (desktop !== '6.18.0-rc.61' || !Array.isArray(required) || required.length > 192 ||
        !minimum.every(file => required.includes(file)) ||
        !Array.isArray(updateFiles) || updateFiles.length !== 84 ||
        !updateFiles.includes('enterprise_portal/static/enterprise_portal/stock-entry-readonly.js')) return 'incomplete'
    // The RC61 additions are mandatory. Keep the original list's independent 192-file bound.
    const files = [...required, ...updateFiles]
    if (files.some(file => typeof file !== 'string' ||
          !extraAssets.includes(file) &&
          !/^(?:enterprise_portal|workbench)\/(?:[a-z0-9_-]+\/)*[a-z0-9_-]+\.(?:html|css|py)$/.test(file)) ||
        new Set(files).size !== files.length) return 'incomplete'
    // New launchers need the complete business inventory. Never let a missing
    // list silently fall back to the older, partial v14 minimum.
    const inventory = 'enterprise_portal/desktop-business-v1.txt'
    const index = read(packageRoot, inventory, 65536)
    const body = index.toString('utf8').replace(/\r\n/g, '\n')
    if (!body.endsWith('\n')) return 'incomplete'
    const names = body.slice(0, -1).split('\n')
    const allowed = /^(?:manage\.py|config\/(?:[a-z0-9_-]+\/)*[a-z0-9_-]+\.py|(?:enterprise_portal|workbench)\/(?:[a-z0-9_-]+\/)*[a-z0-9_-]+\.(?:html|css|py)|(?:enterprise_portal|workbench)\/static\/(?:[a-z0-9_-]+\/)*[a-z0-9_-]+\.(?:js|svg)|workbench\/(?:native_artifact_validator\.mjs|workflow_definition_validator\.mjs|intent\/(?:prompt\.md|rules\.json)))$/
    const seen = new Set(files)
    if (names.length > 1024 || names.some((name, i) => name.length > 240 || !allowed.test(name) ||
        seen.has(name) || (i > 0 && name <= names[i - 1]))) return 'incomplete'
    const payload = [...required, '', ...updateFiles, ''].join('\n') + '\n' + body
    if (require('node:crypto').createHash('sha256').update(payload).digest('hex') !== businessIndex) return 'incomplete'
    expected = new Map([[assets, marker], [inventory, index]])
    for (const file of files) expected.set(file, read(packageRoot, file))
    for (const file of names) expected.set(file, read(packageRoot, file, undefined, file.endsWith('/__init__.py')))
  } catch { return 'incomplete' }
  // Initial launch checks the package only. The branch opening a service
  // checks its private copy immediately before requesting upgrade consent.
  if (dataRoot === undefined) return 'ready'
  if (!fs.existsSync(path.join(dataRoot, 'server-config.json'))) return 'fresh'
  const installed = path.join(dataRoot, 'app')
  try {
    for (const [name, data] of expected) {
      if (!data.equals(read(installed, name, data.length, data.length === 0))) return 'upgrade'
    }
  } catch { return 'upgrade' }
  return 'current'
}

async function start() {
  const packageRoot = app.isPackaged ? path.resolve(path.dirname(app.getPath('exe')), '..') : path.resolve(__dirname, '..', '..')
  let edition
  try { edition = packagedEdition(packageRoot, app.isPackaged) }
  catch {
    dialog.showErrorBox('无法打开织贸工作台', '本机版本标记无效，请使用完整的同一版本安装包。')
    app.exit(64)
    return
  }
  const localOwner = edition === 'local-owner'
  app.setName(localOwner ? 'TradeLoom Local Owner' : 'TradeLoom Enterprise Server Workbench')
  if (secondaryRequested) {
    try { presentation = startupPresentation(process.argv, () => require('electron').screen, { pinServer: !localOwner }) }
    catch { app.exit(64); return }
    app.on('browser-window-focus', () => presentation.setInteractive(true))
    app.on('browser-window-blur', () => presentation.setInteractive(false))
  }
  try {
    let options
    try {
      options = backendConfig(withoutPresentationSwitch(process.argv.slice(app.isPackaged ? 1 : 2)), packageRoot)
      if (localOwner) options = localOwnerOptions(options, process.env.LOCALAPPDATA, packageRoot)
    } catch {
      if (presentation) { app.exit(64); return }
      dialog.showErrorBox(localOwner ? '无法打开织贸工作台' : '无法打开织贸企业服务器', localOwner
        ? '启动参数或本机数据目录无效。请从 Start-LocalOwner.vbs 启动，不要指定其他 Server 安装的数据目录。'
        : '启动参数无效。请先完整解压服务器包，再双击包内的 Start-ServerGui.vbs。如果使用自定义快捷方式，请检查启动参数。')
      // Start-ServerGui.vbs recognizes this already-reported argument error.
      app.exit(64)
      return
    }
    if (options.ProfileRoot) {
      fs.mkdirSync(options.ProfileRoot, { recursive: true })
      app.setPath('userData', options.ProfileRoot)
      app.setPath('sessionData', options.ProfileRoot)
    } else {
      app.setPath('userData', localOwner
        ? path.join(process.env.LOCALAPPDATA, 'TradeLoomLocalOwner', 'Profile')
        : path.join(app.getPath('appData'), 'TradeLoom Enterprise Server Workbench'))
    }
    protocol.registerSchemesAsPrivileged([{
      scheme: 'dsh-app',
      privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true, stream: true, codeCache: true },
    }])
    const useTray = process.platform === 'win32' && app.isPackaged && !presentation
    if (useTray && !app.requestSingleInstanceLock()) { app.quit(); return }
    await app.whenReady()
    Menu.setApplicationMenu(null)
    const dataRoot = options.DataRoot ?? path.join(process.env.LOCALAPPDATA, 'TradeLoomEnterpriseServer')
    if (app.isPackaged && packagedServiceState(packageRoot) === 'incomplete') {
      if (!presentation) dialog.showErrorBox('织贸安装文件不完整',
        '请用同一版本的完整安装包修复程序，然后重新打开工作台。本机业务数据已保留。')
      app.exit(1)
      return
    }
    const notice = app.isPackaged && missingAppNotice(dataRoot)
    if (notice) {
      if (presentation) console.error(notice)
      else dialog.showErrorBox('未找到本机服务程序目录（app）', notice)
      app.exit(64) // Already reported. Suppress a second generic message from the VBS launcher.
      return
    }
    const rawBackend = makeBackend(packageRoot, options)
    const backend = localOwner ? localOwnerBackend(rawBackend, dataRoot) : rawBackend
    const openClientEndpoint = createClientEndpoint({
      BrowserWindow, clipboard, dialog, session, backend, configuredConsoleOrigin,
      isClosing: () => desktopTray?.isQuitting(),
      startupPresentation: presentation?.secondarySurface,
      dataRoot,
    })
    let starting = true
    if (useTray) {
      app.setAppUserModelId(localOwner ? 'TradeLoom.LocalOwner' : 'TradeLoom.Server')
      desktopTray = await require('./enterprise-dsh/desktop-tray.cjs').createDesktopTray(require('electron'), {
        title: localOwner ? '织贸工作台 · 老板合并版' : '织贸工作台 · 服务端',
        busy: () => starting || openClientEndpoint.isActivating() ||
          BrowserWindow.getAllWindows().some(win => win.trayExitBusy?.()),
        stop: () => backend('manage-stop'),
      })
    }
    const openWorkbench = params => openConfiguredWorkbench({
      ...params, themePreferencePath: path.join(dataRoot, 'workbench-theme.json'),
    })
    const open = (origin, show) => openLocalConsole(origin, show, openWorkbench, openClientEndpoint, resumeSignIn, backend, edition)
    async function resumeSignIn() {
      // Bind the secondary before the status request, even if the splash never appears.
      if (presentation && !localOwner) presentation.options(940, 710, 450, 500)
      const feedback = startupFeedback(localOwner)
      if (localOwner) {
        try {
          const owner = await backend.startLocalOwner(async () => {
            if (feedback.signal.aborted || presentation) return false
            feedback.pause()
            const { response } = await dialog.showMessageBox({
              type: 'question', buttons: ['暂不升级', '保留数据并升级'], defaultId: 0, cancelId: 0,
              message: '需要更新这台电脑上的老板版服务',
              detail: '请先保存工作并关闭其他老板版窗口。升级会短暂停止本机服务，保留原程序、数据库和配置的恢复副本。升级成功后，工作台会自动重新打开。取消会保留当前服务和数据。',
            })
            if (response !== 1 || feedback.signal.aborted) return false
            feedback.beginUpgrade()
            return true
          }, feedback.progress)
          if (feedback.signal.aborted) return
          if (!owner) { feedback.finish(); app.quit(); return }
          if (feedback.isUpgrading()) {
            // Start the workbench with a fresh window tree after the Windows
            // upgrade dialog. Never relay a session or retry an upgrade.
            if (owner.upgraded !== true) throw new Error()
            app.relaunch()
            feedback.finish()
            app.exit(0)
            return
          }
          feedback.progress('workbench')
          await openLocalConsole(owner.origin, false, openWorkbench, undefined, undefined, backend, edition, owner.sessionKey, owner.companyId, feedback.signal)
        } catch (error) {
          if (feedback.signal.aborted) return
          feedback.finish()
          if (!presentation) {
            if (feedback.isUpgrading()) dialog.showErrorBox('未能确认老板版升级完成',
              '请保留本机数据目录和其中的 upgrade- 恢复副本。请勿单独还原程序或数据库。请先检查磁盘空间和服务日志，再从原 Windows 账号重开。')
            else if (error instanceof OwnerHandoffTimeout) dialog.showErrorBox('打开老板工作台超时',
              '本机服务已启动，但工作台未能及时打开。请从开始菜单重新打开老板版。若仍无法打开，请检查本机服务日志。')
            else if (error?.code === 'TL_OWNER_START_BUSY' || error?.code === 'TL_OWNER_START_TIMEOUT'
                || error?.code === 'TL_OWNER_INCOMPLETE_DATA') {
              if (error.code === 'TL_OWNER_INCOMPLETE_DATA') dialog.showErrorBox('老板版缺少安装配置',
                '数据文件夹里已有文件，但找不到安装配置。原文件已保留。\n\n'
                + '请先备份整个文件夹，再请管理员检查安装是否完整。不要删除或覆盖原文件。\n\n'
                + '数据文件夹\n' + dataRoot)
              else if (error.code === 'TL_OWNER_START_BUSY') dialog.showErrorBox('本机服务正忙',
                '其他操作正在使用此数据目录。请等待操作完成，勿重复启动。')
              else dialog.showErrorBox('尚未确认老板版启动结果',
                '等待 10 分钟仍未收到结果。后台可能仍在运行，请勿重复启动。请联系管理员核对服务状态。')
              app.exit(64) // The VBS launcher must not add a second generic failure dialog.
              return
            } else dialog.showErrorBox('无法打开织贸本机老板版',
              '未能确认本机服务或老板身份。请使用原 Windows 账号，检查服务端口、安装版本和管理员状态。')
          }
          app.exit(1)
        } finally { feedback.finish() }
        return
      }
      // Setup replaces the shell and payload, while an existing installation
      // runs its private copy of Django. Ask before any service interruption.
      const state = app.isPackaged ? packagedServiceState(packageRoot, dataRoot) : 'development'
      if (state === 'incomplete' || (state === 'upgrade' && presentation)) {
        feedback.finish()
        if (presentation) console.error('请先从开始菜单正常打开服务端，检查安装文件并确认升级。')
        else dialog.showErrorBox('织贸安装文件不完整', '请使用完整的同一版本安装包修复服务端。')
        app.exit(1)
        return
      }
      if (state === 'upgrade') {
        feedback.pause()
        const { response } = await dialog.showMessageBox({
          type: 'question', buttons: ['暂不升级', '保留数据并升级'], defaultId: 0, cancelId: 0,
          message: '需要更新这台电脑上的企业服务端',
          detail: '请先让使用中的同事保存工作。升级将短暂停止服务和个人端连接，保留原程序、数据库和配置的恢复副本，然后启动新版。暂不升级会退出本次启动，原服务保持不变。',
        })
        if (response !== 1 || feedback.signal.aborted) { feedback.finish(); app.quit(); return }
        feedback.beginUpgrade()
        try {
          const result = await rawBackend.upgradeServer()
          if (!result.ok || packagedServiceState(packageRoot, dataRoot) !== 'current') throw new Error()
          feedback.endUpgrade()
        } catch {
          feedback.finish()
          dialog.showErrorBox('未能确认服务端升级完成',
            '请保留数据目录和其中的 upgrade- 恢复副本，勿单独还原程序或数据库。请检查磁盘空间、服务日志和安装路径，并使用原 Windows 账号。')
          app.exit(1)
          return
        }
      }
      let setupWindow = null
      let autoStartFresh = false
      let initialSetupState = null
      // Let an in-flight service operation settle. Closing feedback cancels all subsequent steps.
      const checked = (...args) => {
        feedback.signal.throwIfAborted()
        if (args.length === 1 && args[0] === 'start' && backend.startWithProgress) return backend.startWithProgress(feedback.progress)
        return backend(...args)
      }
      checked.consoleTarget = () => { feedback.signal.throwIfAborted(); return backend.consoleTarget() }
      checked.localConsoleTarget = () => { feedback.signal.throwIfAborted(); return backend.localConsoleTarget() }
      checked.statusWithConsoleTarget = () => { feedback.signal.throwIfAborted(); return backend.statusWithConsoleTarget() }
      const openLogin = (...args) => {
        feedback.signal.throwIfAborted()
        const loading = open(...args)
        feedback.finish()
        return loading
      }
      try {
        for (;;) {
          try {
            const opened = await openInstalledSignIn(checked, openLogin, dataRoot, (url, options) => {
              feedback.signal.throwIfAborted()
              return session.fromPartition('tradeloom-client-endpoint-probe').fetch(url, options)
            }, {
              localOwner,
              onFreshUninstalled: () => { autoStartFresh = true },
              onIncompleteSetup: value => { initialSetupState = value },
            })
            if (!opened && !feedback.signal.aborted) {
              setupWindow = openServerWindow(backend, { openConsole: open, setupFeedback: feedback, autoStartFresh, initialSetupState })
            }
            return
          } catch (error) {
            if (feedback.signal.aborted) return
            if (!(error instanceof ManagedHttpsStartError)) throw error
            feedback.pause()
            if (presentation) { feedback.finish(); app.exit(1); return }
            const { response } = await dialog.showMessageBox({ type: 'error', message: error.message,
              buttons: ['重试', '关闭'], defaultId: 0, cancelId: 1 })
            if (feedback.signal.aborted) return
            if (response !== 0) { feedback.finish(); app.quit(); return }
            feedback.resume()
          }
        }
      } finally {
        if (!setupWindow) feedback.finish()
      }
    }
    await resumeSignIn()
    starting = false
  } catch {
    if (presentation) { app.exit(1); return }
    dialog.showErrorBox('无法打开织贸企业服务器', '请确认启动参数和服务器包完整，或使用 WinForms 恢复入口。')
    app.exit(1)
  }
  app.on('window-all-closed', () => {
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
}

module.exports = { openInstalledSignIn, openLocalConsole, openServerWindow, start }
