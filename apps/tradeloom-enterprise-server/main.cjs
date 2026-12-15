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

function openServerWindow(backend, { show = true, openWorkbench, openClientEndpoint, openConsole, startupSignal, autoStartFresh = false, initialSetupState = null, localOwner = false } = {}) {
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
  let autoStartFreshHintPending = autoStartFresh === true
  let initialSetupStateHintPending = validIncompleteSetupState(initialSetupState)
  const wc = win.webContents
  wc.on('did-finish-load', () => {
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
  })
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
    try { payloadFor(action, input) }
    catch { return { ok: false, message: '操作或输入不符合服务器工作台要求。' } }
    if (busy) return { ok: false, message: '已有操作正在进行。' }
    busy = action
    try {
      if (action.startsWith('manage-') || action.startsWith('company-')) {
        return { ok: false, message: '请登录工作台后管理服务。' }
      }
      if (action === 'open') {
        let ready
        try {
          ready = isReady(publicResult(await backend('status')))
        } catch {
          return { ok: false, stage: 'status', message: '无法确认服务器状态。请刷新状态后重试打开登录。' }
        }
        if (!ready) {
          return { ok: false, message: '请先完成 SMTP 和首管理员邮箱验证。' }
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
  win.on('closed', () => {
    ipcMain.removeHandler('tl-server:invoke')
  })
  if (show) win.once('ready-to-show', () => {
    if (!win.isDestroyed() && !startupSignal?.aborted) showWindow(win)
  })
  win.loadFile(mainPage).catch(() => app.exit(1))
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
    && fs.existsSync(path.join(path.dirname(host), 'original-runtime', 'release-manifest.json'))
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

async function openLocalConsole(origin, show, openWorkbench = openConfiguredWorkbench, openClientEndpoint, onActivationResult, backend, edition = 'server', ownerSession, ownerCompany) {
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
  const parentOwnsOrigin = () => !win.isDestroyed() && !wc.isDestroyed()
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
      try {
        await wc.session.clearStorageData({ origin, storages: ['cookies'] })
        if (localOwner) { win.destroy(); return }
        await win.loadURL(signInUrl)
        if (show && !win.isDestroyed()) showWindow(win)
      } catch {
        if (!win.isDestroyed()) win.destroy()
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
      await sessionForConsole.cookies.set({ url: homeUrl, name: 'sessionid', value: ownerSession,
        path: '/', httpOnly: true, secure: false, sameSite: 'strict' })
      await win.loadURL(homeUrl)
      shellWindow = await openMode('personal')
      if (!shellWindow || shellWindow.isDestroyed()) throw new Error('Local Owner workbench unavailable.')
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
  const controller = new AbortController()
  let timer
  let mayShow = false
  let upgrading = false
  async function present() {
    mayShow = true
    try {
      if (!win) {
        win = new BrowserWindow({
          show: false, width: 480, height: 190, ...presentationOptions(480, 190), resizable: false, maximizable: false,
          title: localOwner ? '织贸本机老板版 · 正在启动' : '织贸企业服务器 · 正在启动', autoHideMenuBar: true, backgroundColor: '#f8fafc',
          webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false, devTools: false },
        })
        win.once('closed', cancel)
        win.on('close', event => { if (upgrading) event.preventDefault() })
      }
      const page = `<!doctype html><meta charset="utf-8">
      <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
      <style>body{margin:26px;color:#17283b;background:#f8fafc;font:15px "Microsoft YaHei UI",sans-serif}
      :root{--border:#d7dde7;--accent:#2563eb}
      h1{font-size:21px;margin:0 0 10px}
      p{margin:0 0 16px;line-height:1.5}
      .startup-track { height:5px; border-radius:5px; overflow:hidden; background:var(--border); }
      .startup-track::after {
        content:""; display:block; width:25%; height:100%; border-radius:inherit;
        background:var(--accent); transform:translateX(150%);
      }
      @media (prefers-reduced-motion:no-preference) {
        .startup-track::after { animation:startup-sweep 1.15s ease-in-out infinite alternate; }
      }
      @keyframes startup-sweep {
        from { transform:translateX(0); }
        to { transform:translateX(300%); }
      }
      @media (forced-colors:active) {
        .startup-track::after { background:Highlight; forced-color-adjust:none; }
      }
      </style>
      <h1>${upgrading ? (localOwner ? '正在升级本机老板版' : '正在升级企业服务端') : localOwner ? '正在打开老板工作台' : '正在准备服务器'}</h1>
      <p>${upgrading ? '正在保留恢复副本并更新本机服务，请勿关机。' : localOwner ? '正在准备本机数据库和服务，首次启动可能需要几分钟。' : '正在检查本机服务和连接配置，请稍候。'}</p>
      <div class="startup-track" role="progressbar" aria-label="${upgrading ? '正在升级本机服务' : '正在准备本机服务'}"></div>`
      await win.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(page))
      if (mayShow && win && !win.isDestroyed()) {
        if (presentation) presentation.show(win)
        else win.showInactive()
      }
    } catch {
      // The optional indicator must not interrupt the real startup path.
    }
  }
  function pause() {
    clearTimeout(timer)
    mayShow = false
    if (win && !win.isDestroyed()) win.hide()
  }
  function resume() {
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
    upgrading = true
    void present()
  }
  function endUpgrade() {
    if (!upgrading) return
    upgrading = false
    void present()
  }
  return { signal: controller.signal, pause, resume, beginUpgrade, endUpgrade, isUpgrading: () => upgrading, finish }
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
    try { presentation = startupPresentation(process.argv, () => require('electron').screen) }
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
    const rawBackend = makeBackend(packageRoot, options)
    const backend = localOwner ? localOwnerBackend(rawBackend, dataRoot) : rawBackend
    const openClientEndpoint = createClientEndpoint({
      BrowserWindow, clipboard, dialog, session, backend, configuredConsoleOrigin,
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
          })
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
          await openLocalConsole(owner.origin, false, openWorkbench, undefined, undefined, backend, edition, owner.sessionKey, owner.companyId)
        } catch {
          if (feedback.signal.aborted) return
          feedback.finish()
          if (!presentation) {
            if (feedback.isUpgrading()) dialog.showErrorBox('未能确认老板版升级完成',
              '请保留本机数据目录和其中的 upgrade- 恢复副本。请勿单独还原程序或数据库。请先检查磁盘空间和服务日志，再从原 Windows 账号重开。')
            else dialog.showErrorBox('无法打开织贸本机老板版',
              '未能确认本机服务或老板身份。请使用原 Windows 账号，检查服务端口、安装版本和管理员状态。')
          }
          app.exit(1)
        } finally { feedback.finish() }
        return
      }
      // Setup replaces the shell and payload, while an existing installation
      // runs its private copy of Django. Ask before any service interruption.
      const serviceHome = path.join('enterprise_portal', 'templates', 'enterprise_portal', 'service_home.html')
      // The shell and Data/app are updated separately. An RC.42 console
      // already has service_home.html but still serves the previous assets.
      const assets = path.join('enterprise_portal', 'desktop-assets-v11.json')
      if (app.isPackaged && !presentation && fs.existsSync(path.join(packageRoot, serviceHome))
          && fs.existsSync(path.join(packageRoot, assets))
          && fs.existsSync(path.join(dataRoot, 'server-config.json'))
          && (!fs.existsSync(path.join(dataRoot, 'app', serviceHome))
            || !fs.existsSync(path.join(dataRoot, 'app', assets)))) {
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
          if (!result.ok) throw new Error()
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
      const checked = (...args) => { feedback.signal.throwIfAborted(); return backend(...args) }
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
              setupWindow = openServerWindow(backend, { openConsole: open, startupSignal: feedback.signal, autoStartFresh, initialSetupState, localOwner })
              const finishSetup = () => {
                feedback.signal.removeEventListener('abort', cancelSetup)
                feedback.finish()
              }
              const cancelSetup = () => {
                if (!setupWindow.isDestroyed()) setupWindow.close()
                finishSetup()
              }
              setupWindow.once('ready-to-show', finishSetup)
              setupWindow.once('closed', finishSetup)
              feedback.signal.addEventListener('abort', cancelSetup, { once: true })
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
  app.on('window-all-closed', () => app.quit())
}

module.exports = { openInstalledSignIn, openLocalConsole, openServerWindow, start }
