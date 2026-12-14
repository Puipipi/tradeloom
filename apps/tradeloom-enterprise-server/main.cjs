'use strict'

const { app, BrowserWindow, Menu, WebContentsView, clipboard, dialog, ipcMain, protocol, session } = require('electron')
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
const { packagedEdition, localOwnerOptions, localOwnerConsoleOrigin, localOwnerBackend } = require('./local-owner-edition.cjs')

const presentationSwitch = '--tradeloom-cua-secondary-inactive='
let presentation = null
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
  let busy = false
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
    busy = true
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
      busy = false
      if (startupSignal?.aborted && !win.isDestroyed()) win.close()
    }
  })
  win.on('close', (event) => { if (busy) event.preventDefault() })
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
  const nativeAccount = fs.existsSync(accountModule) && options.nativeAccountAuthority
    ? require(accountModule).createAccountProvider({
      origin: options.origin, session: options.session,
      profileBase: path.join(app.getPath('userData'), 'stage617-native-account'),
      ...options.nativeAccountAuthority,
    }) : null
  return require(host).openEnterpriseWorkbench({
    ...options, nativeAccount, sessionFromPartition: name => session.fromPartition(name),
  })
}

async function openLocalConsole(origin, show, openWorkbench = openConfiguredWorkbench, openClientEndpoint, onActivationResult, backend, edition = 'server') {
  const localOwner = edition === 'local-owner'
  if (localOwner && !localOwnerConsoleOrigin(origin + '/enterprise/console/')) throw new Error('Local Owner only opens its exact loopback server.')
  const consoleUrl = origin + '/enterprise/console/'
  const signInUrl = origin + '/accounts/login/'
  const homeUrl = origin + '/enterprise/'
  const win = new BrowserWindow({
    show: presentation ? false : show, width: 1050, height: 760,
    ...presentationOptions(1050, 760), title: '织贸企业控制台', autoHideMenuBar: false,
    webPreferences: {
      sandbox: true, contextIsolation: true, nodeIntegration: false, webviewTag: false,
      devTools: false, partition: 'tradeloom-server-console-' + randomUUID(),
    },
  })
  const wc = win.webContents
  let openingWorkbench = false
  let shellWindow = null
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
      session: wc.session, mode, requireOwner: localOwner,
      startupPresentation: presentation?.secondarySurface, nativeAccountAuthority,
      openClientEndpoint: localOwner ? undefined : openEndpoint, databaseBackup,
      onEditionSwitch: localOwner ? targetMode => switchMode(child, mode, targetMode) : undefined,
    })
    if (!child || child.isDestroyed() || !parentOwnsOrigin()) {
      if (child && !child.isDestroyed()) child.destroy()
      return null
    }
    child.once('closed', async () => {
      if (shellWindow !== child) return
      shellWindow = null
      if (win.isDestroyed()) return
      try {
        await wc.session.clearStorageData({ origin, storages: ['cookies'] })
        await win.loadURL(signInUrl)
        if (show && !win.isDestroyed()) showWindow(win)
      } catch {
        if (!win.isDestroyed()) win.destroy()
      }
    })
    return child
  }
  wc.on('did-finish-load', async () => {
    if (openingWorkbench || shellWindow || wc.getURL() !== homeUrl) return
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
  if (show && presentation) win.once('ready-to-show', () => { if (!win.isDestroyed()) showWindow(win) })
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
    await win.loadURL(signInUrl)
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
        const page = `<!doctype html><meta charset="utf-8">
      <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
      <style>body{margin:26px;color:#17283b;background:#f8fafc;font:15px "Microsoft YaHei UI",sans-serif}
      h1{font-size:21px}progress{width:100%;height:6px}</style>
      <h1>正在准备服务器</h1><p>正在检查本机服务和连接配置，请稍候。</p><progress></progress>`
        await win.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(page))
      }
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
  return { signal: controller.signal, pause, resume, finish }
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
    const openWorkbench = params => openConfiguredWorkbench({
      ...params, themePreferencePath: path.join(dataRoot, 'workbench-theme.json'),
    })
    const open = (origin, show) => openLocalConsole(origin, show, openWorkbench, openClientEndpoint, resumeSignIn, backend, edition)
    async function resumeSignIn() {
      const feedback = startupFeedback(localOwner)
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
  } catch {
    if (presentation) { app.exit(1); return }
    dialog.showErrorBox('无法打开织贸企业服务器', '请确认启动参数和服务器包完整，或使用 WinForms 恢复入口。')
    app.exit(1)
  }
  app.on('window-all-closed', () => app.quit())
}

module.exports = { openInstalledSignIn, openLocalConsole, openServerWindow, start }
