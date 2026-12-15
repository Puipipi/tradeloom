const { existsSync, mkdtempSync, rmSync } = require('node:fs')
const { tmpdir } = require('node:os')
const { isIP } = require('node:net')
const path = require('node:path')
const { setTimeout: delay } = require('node:timers/promises')
const { pathToFileURL } = require('node:url')
const { projectWorkbench, originalPaneRoutes } = require('./projection.cjs')
const { requestDesktopQuit, isDesktopQuitting } = require('./desktop-tray.cjs')
const { attachAssistantGuest } = require('./assistant-guest.cjs')
const { createLocalFiles } = require('./local-files.cjs')
const { createProviderWindows } = require('./provider-windows.cjs')
const { desktopPanelStyle, panelThemeVariables, isThemePreference, createAccountThemeStore } = require('./panel-theme.cjs')
const { workflowTicketURL, workflowTicket, previewWorkflowTicket } = require('./workflow-start.cjs')
const { taskIdPattern, inboxPath, safeClaim, deliveryPrompt, fetchInbox, postDelivery } = require('./sitemap-delivery.cjs')
const { legacyLayoutAvailable, readLegacyLayout, resolveLegacyLayoutLocalAppData } = require('./legacy-layout-import.cjs')

const themedPanePaths = new Set(Object.values(originalPaneRoutes).filter(route => route !== originalPaneRoutes.credentials))
const themedServerPaths = new Set(['/enterprise/console/', '/enterprise/console/login-security/',
  '/enterprise/console/panes/overview/', '/enterprise/console/registrars/'])
const peopleFormPath = /^\/enterprise\/console\/people\/(?:accounts|groups)\/(?:new|[1-9][0-9]{0,18})\/$/
const themedPersonalPaths = new Set([
  '/enterprise/business/products/', '/enterprise/business/customers/',
  '/enterprise/business/prospecting/', '/enterprise/business/quotation-sourcing/',
  '/enterprise/business/quotations/', '/enterprise/business/quotation-drafts/', '/enterprise/business/orders/',
  '/enterprise/deliveries/', '/enterprise/workbooks/', '/enterprise/workflows/',
  '/enterprise/workflow-runs/', '/enterprise/workflow-handoff/', '/enterprise/portable-canvas/',
  '/enterprise/workbench/panes/customers/',
  '/enterprise/workbench/panes/customers/candidates/',
])
const marketQuotePath = /^\/enterprise\/business\/(?:quotation-drafts\/from-trial\/[a-f0-9]{32}|market-trials\/[a-f0-9]{32}\/prospecting)\/$/
const ownerSourcingPath = /^\/enterprise\/business\/quotation-sourcing\/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\/$/
const ownerMarketTrialEventsPath = /^\/enterprise\/business\/market-trials\/[a-f0-9]{32}\/customer-events\/$/
const personalUuidDetailPath = /^\/enterprise\/(?:workbooks|portable-canvas)\/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\/$/
const workflowDetailPath = /^\/enterprise\/workflows\/[A-Za-z0-9_-]{1,64}\/$/
const batchDetailPath = /^\/enterprise\/business\/batches\/[A-Za-z0-9_-]{1,32}\/$/
const productDetailPath = /^\/enterprise\/workbench\/panes\/products\/[A-Za-z0-9_-]{1,32}\/$/
const customerDetailPath = /^\/enterprise\/workbench\/panes\/customers\/[a-f0-9]{32}\/$/
const customerOperationPath = /^\/enterprise\/workbench\/panes\/customers\/(?:candidates\/[a-f0-9]{32}\/(?:record|alias)|[a-f0-9]{32}\/followup\/[a-f0-9]{32})\/$/
const sourcePaneDetailPath = /^\/enterprise\/workbench\/panes\/sources\/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\/$/
const referencePaneDetailPath = /^\/enterprise\/workbench\/panes\/run-reference\/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\/$/
const sourceDownloadPath = /^\/enterprise\/workbooks\/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\/download\/$/
const workflowScene = 'agent-center'
const workflowPanel = workflowScene + '/business-main'
const workflowAssistant = workflowScene + '/native-chat'
const productScene = 'products'
const productPanel = productScene + '/business-main'
const productAssistant = productScene + '/native-chat'
const canvasQuery = /^\?canvas=[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/
const nodeEditorQuery = /^(\?canvas=[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})&node=(?:[0-9]|[1-3][0-9])&revision=[0-9]{1,16}$/
const erpNextStatusPath = originalPaneRoutes.erpnext
const orderScene = 'order-production'
const orderPanel = orderScene + '/business-main'

function currentOrderKey(source, base, route) {
  try {
    const key = new URL(source).searchParams.get('order_key')
    if (!key || key.length > 140 || key !== key.trim()) return null
    return source === new URL(base + route + '?order_key=' + encodeURIComponent(key)).href ? key : null
  } catch { return null }
}

function projectedSalesOrderURL(projection, key, selected) {
  const order = projection?.order
  const erp = order?.erpnext
  if (projection?.ok !== true || order?.schema_version !== 'order-followup.v1' || order.order_key !== key
      || erp?.status !== 'matched' || !Array.isArray(erp.records) || erp.records.length !== 1) return null
  const [record] = erp.records
  const reference = record?.external_ref
  if (record?.doctype !== 'Sales Order' || record.name !== key || reference?.system !== 'erpnext'
      || reference.doctype !== record.doctype || reference.name !== key
      || typeof reference.instance_id !== 'string' || !reference.instance_id.trim() || reference.instance_id.length > 128
      || !(reference.modified === null || typeof reference.modified === 'string')) return null
  try {
    const raw = record.url
    if (typeof raw !== 'string' || /[\\\u0000-\u0020\u007f]/.test(raw)) return null
    const authority = /^https?:\/\/([^@/?#]+)\/[^?#]+$/.exec(raw)?.[1]
    if (!authority) return null
    const url = new URL(raw)
    if (url.username || url.password || url.href !== selected) return null
    if (url.protocol === 'http:') {
      const host = (authority.startsWith('[') ? authority.slice(1, authority.indexOf(']')) : authority.split(':')[0]).toLowerCase()
      const loopback = host === 'localhost' || (isIP(host) === 4 && host.startsWith('127.'))
        || (isIP(host) === 6 && url.hostname === '[::1]')
      if (!loopback) return null
    }
    // Match Python's quote(..., safe='') for the last path segment.
    const encoded = encodeURIComponent(key).replace(/[!'()*]/g, char => '%' + char.charCodeAt(0).toString(16).toUpperCase())
    return url.pathname.endsWith('/app/sales-order/' + encoded) ? url.href : null
  } catch { return null }
}

function normalizeOrigin(origin) {
  const url = new URL(origin)
  if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password
      || url.pathname !== '/' || url.search || url.hash) throw new TypeError('Invalid enterprise origin')
  return url.origin
}

class PolicyUnavailable extends Error {}

function isPolicyTransportFailure(error) {
  return /(?:^|\s)net::ERR_(?:EMPTY_RESPONSE|CONNECTION_REFUSED|CONNECTION_RESET|CONNECTION_CLOSED|CONNECTION_TIMED_OUT|TIMED_OUT|INTERNET_DISCONNECTED|NETWORK_CHANGED|NAME_NOT_RESOLVED|ADDRESS_UNREACHABLE|INCOMPLETE_CHUNKED_ENCODING|CONTENT_LENGTH_MISMATCH)(?:\s|$)/
    .test(String(error?.message ?? ''))
}

async function readPolicy(session, origin, mode, signal, localOwner, mainWindow) {
  const url = origin + '/enterprise/capabilities/?ui=1'
  const deadline = AbortSignal.timeout(8000)
  const requestSignal = AbortSignal.any([signal, deadline])
  const unavailable = () => {
    if (!signal.aborted && mode === 'server') throw new PolicyUnavailable()
    return null
  }
  for (let attempt = 0; attempt < 2; attempt++) {
    if (requestSignal.aborted) return unavailable()
    let response
    try {
      response = await session.fetch(url, {
        redirect: 'error',
        cache: 'no-store',
        credentials: 'include',
        signal: requestSignal,
      })
    } catch (error) {
      // Redirect errors may mean sign-out. Only known transport failures are temporary.
      if (deadline.aborted) return unavailable()
      if (!isPolicyTransportFailure(error)) return null
      if (attempt !== 0 || requestSignal.aborted) return unavailable()
      try { await delay(120, undefined, { signal: requestSignal }) } catch { return unavailable() }
      continue
    }
    if (response.type === 'opaqueredirect' || (response.status >= 300 && response.status < 400)
        || response.redirected || (response.url && response.url !== url)) return null
    if ([502, 503, 504, 530].includes(response.status) && attempt === 0 && !requestSignal.aborted) {
      try { await delay(120, undefined, { signal: requestSignal }) } catch { return unavailable() }
      continue
    }
    if (response.status >= 500 && response.status < 600) return unavailable()
    if (!response.ok) return null
    let policy
    try { policy = await response.json() }
    catch (error) {
      // A body stream can disconnect after a successful HTTP status.
      if (deadline.aborted || isPolicyTransportFailure(error)) return unavailable()
      throw error
    }
    if (requestSignal.aborted) return unavailable()
    return projectWorkbench(policy, mode, localOwner, mainWindow)
  }
  return null
}

function panelBounds(rect, win) {
  const area = win.getContentBounds()
  if (!rect || !Array.isArray(rect) || rect.length !== 4 || !rect.every(Number.isFinite)) return null
  const [left, top, right, bottom] = rect
  const x = Math.ceil(Math.max(0, Math.min(area.width, left)))
  const y = Math.ceil(Math.max(0, Math.min(area.height, top)))
  const width = Math.floor(Math.min(area.width, right)) - x
  const height = Math.floor(Math.min(area.height, bottom)) - y
  return width > 0 && height > 0 ? { x, y, width, height } : null
}

async function openEnterpriseWorkbench({
  BrowserWindow, WebContentsView, parent, origin, session, mode, sceneId, canShow = () => true, startupPresentation,
  nativeAssistant, nativeAccount, sessionFromPartition, providerWindows, openPersonalConnection, localFilePlatform, openClientEndpoint, databaseBackup,
  requireOwner = false, onEditionSwitch, editLocalProvider,
  themePreferencePath, workflowFolderPath,
  panelThemeState = { colorScheme: 'dark', variables: {}, listeners: new Set() },
}) {
  const base = normalizeOrigin(origin)
  const lifecycle = new AbortController()
  let projection
  if (requireOwner && !/^http:\/\/127\.0\.0\.1:[1-9]\d{3,4}$/.test(base)) return null
  try { projection = await readPolicy(session, base, mode, lifecycle.signal, requireOwner, sceneId === undefined) }
  catch { return null }
  if (!projection || parent?.isDestroyed()) return null
  if (requireOwner && !projection.owner) return null
  if (sceneId !== undefined && !projection.scenes.some(scene => scene.id === sceneId)) return null

  let temporary
  let page = path.join(__dirname, 'renderer', 'source-entry.html')
  if (!existsSync(page)) {
    temporary = mkdtempSync(path.join(tmpdir(), 'tradeloom-dsh-'))
    try {
      require('./stage-renderer.cjs').stageRenderer(temporary)
      page = path.join(temporary, 'source-entry.html')
    } catch (error) {
      rmSync(temporary, { recursive: true, force: true })
      throw error
    }
  }
  const query = sceneId === undefined ? undefined : { scene: sceneId, solo: '1' }
  const localPage = pathToFileURL(page)
  if (query) localPage.search = new URLSearchParams(query).toString()
  const win = new BrowserWindow({
    title: '织贸工作台',
    width: 1440, height: 920,
    minWidth: 900, minHeight: 620,
    ...startupPresentation?.options(1440, 920, 900, 620),
    frame: false, show: false, autoHideMenuBar: true,
    webPreferences: {
      partition: `persist:tradeloom-enterprise-dsh-${mode}`,
      // Keep the compositor exchanging frames while this top-level surface is
      // visible. Windows may mark the app occluded during native dialogs.
      backgroundThrottling: false,
      preload: path.join(__dirname, 'preload.cjs'),
      sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true,
    },
  })
  const contents = win.webContents
  providerWindows ??= createProviderWindows(BrowserWindow, win, mode, base, projection.revision)
  contents.setWindowOpenHandler(() => ({ action: 'deny' }))
  contents.on('will-navigate', event => event.preventDefault())
  contents.on('will-frame-navigate', event => event.preventDefault())
  const closeWithParent = () => { if (!win.isDestroyed()) win.destroy() }
  parent?.once('closed', closeWithParent)

  const panels = new Map()
  const canDetachWorkflow = mode === 'personal' && (sceneId === undefined || sceneId === workflowScene)
    && projection.scenes.some(scene => scene.id === workflowScene
      && scene.panels.some(panel => panel.id === 'business-main'))
    && projection.routes.get(workflowPanel) === originalPaneRoutes.workflowCanvas
  let workflowWindow
  let startingWorkflow
  let erpNextWindow
  let openingErpNext
  const canOpenErpNext = sceneId === undefined && projection.erpnextStatus
  const assistants = new Map()
  let activeScene = sceneId
  let editGuest
  let editRevision = 0
  function resetNativeEditTarget() {
    editGuest = undefined
    editRevision++
  }
  win.on('blur', resetNativeEditTarget)
  let orderVisibility = 0
  let assistantGeneration = 0
  if (mode === 'personal' && typeof nativeAssistant?.open === 'function'
      && typeof sessionFromPartition === 'function') {
    for (const [id, seat] of projection.assistantSeats) {
      if (sceneId === undefined || seat.sceneId === sceneId) assistants.set(id, seat)
    }
  }
  const accountAvailable = () => sceneId === undefined
    && typeof nativeAccount?.open === 'function' && typeof sessionFromPartition === 'function'
    && nativeAccount.ownsSession() && (mode === 'server'
      ? projection.routes.has('login-security') : projection.owner)
  const accountPluginNavigation = () => mode === 'personal' && nativeAccount?.pluginNavigation === true && accountAvailable()
  if (sceneId === undefined) panelThemeState.accountManaged = accountAvailable()
  const themeStore = createAccountThemeStore(sceneId === undefined && panelThemeState.accountManaged && themePreferencePath)
  let themePreference = themeStore.read()
  const initialPreference = themePreference.pending ?? themePreference.preference
  if (initialPreference) panelThemeState.accountDisplay = { preference: initialPreference }
  const clientEndpointAvailable = mode === 'server' && sceneId === undefined
    && typeof openClientEndpoint === 'function' && projection.routes.has('login-security')
  const databaseBackupAvailable = mode === 'server' && sceneId === undefined && projection.owner
    && projection.routes.get('database') === originalPaneRoutes.database && typeof databaseBackup === 'function'
  let account
  let accountVisible = false
  const memoryAvailable = () => projection.owner
    && typeof nativeAccount?.resolveMemoryScope === 'function' && nativeAccount.ownsSession()
  const memory = memoryAvailable() ? require('./workbench-memory-window.cjs').createMemoryWindow({
    BrowserWindow, parent: win,
    resolveScope: signal => nativeAccount.resolveMemoryScope({
      signal, authorize, policyRevision: projection.revision,
    }),
    currentScene: () => stillCurrent() && memoryAvailable() && !accountVisible
      ? projection.scenes.find(scene => scene.id === activeScene) : undefined,
    colorScheme: () => panelThemeState.colorScheme,
  }) : undefined
  let accountGeneration = 0
  let accountTitleHeight = 36
  let accountOverlayRequest = 0
  let policyCheck = null
  const stillCurrent = () => !lifecycle.signal.aborted && !win.isDestroyed()
  const closeFor = reason => {
    if (!stillCurrent()) return
    win.enterpriseWorkbenchCloseReason = reason
    win.destroy()
  }
  function panelScene(id) {
    return projection.scenes.find(scene => scene.panels.some(panel => panel.id === id || `${scene.id}/${panel.id}` === id))
  }
  // A warm view never leaves this window/session. Park only a canonical
  // business root or a fixed role that can suspend all of its authorities.
  const warm = new Map()
  const sharedProduct = assistants.has(productAssistant)
    && assistants.get('customers/native-chat')?.nativeTarget?.sceneId === productScene
  function activeSeat(id) {
    return assistants.get(id)?.sceneId === activeScene
      || (id === productAssistant && sharedProduct && activeScene === 'customers')
  }
  function activePanel(id) {
    return assistants.has(id) ? activeSeat(id) : panelScene(id)?.id === activeScene
  }
  function forgetWarm(id) {
    const entry = warm.get(id)
    if (!entry) return
    clearTimeout(entry.timer)
    warm.delete(id)
  }
  function park(id, panel) {
    const guest = panel.view?.webContents
    const seat = assistants.get(id)
    if (!stillCurrent() || !guest || guest.isDestroyed() || guest.isLoadingMainFrame?.()
        || panel.nodeEditor || panel.assistantWindow || panel.accessLoading
        || id === workflowPanel || id === orderPanel || id.endsWith('/preview')
        || !panel.ready || panel.loading || panel.parked) return false
    const route = projection.routes.get(id)
    const href = guest.getURL()
    if (seat) {
      if (!seat.fixed || !panel.suspension || href !== 'dsh-app://app/') return false
    } else {
      if (projection.registrar || ['erpnext', 'trade-operations', 'trade-shipping', 'trade-tasks', 'quotations'].includes(panelScene(id)?.id)) return false
      if (mode === 'server' && !['console', 'accounts', 'permissions', 'members', 'groups', 'server-operations'].includes(id)) return false
      if (!route || !panelScene(id) || href.split('#')[0] !== new URL(route, base).href) return false
    }
    const entry = { href, frame: guest.mainFrame, scene: panelScene(id)?.id, seat }
    panel.ready = false
    panel.parked = entry
    panel.bounds = null
    panel.readyGenerationNotified = undefined
    panel.view.setVisible(false)
    win.contentView.removeChildView(panel.view)
    panel.onSitemapDeliveryVisibility?.(false)
    if (!seat && mode === 'personal') {
      void guest.executeJavaScript("window.dispatchEvent(new Event('tradeloom:suspend'))").catch(() => {})
    }
    if (seat) {
      try { entry.disconnected = Promise.resolve(panel.suspension.suspend()).then(() => true, () => false) }
      catch { return false }
    }
    warm.set(id, entry)
    entry.timer = setTimeout(() => {
      if (warm.get(id) === entry) removeView(id)
    }, seat ? 300000 : 120000)
    entry.timer.unref?.()
    const sameKind = [...warm.entries()].filter(([, e]) => Boolean(e.seat) === Boolean(seat))
    if (sameKind.length > (seat ? 3 : 6)) removeView(sameKind[0][0])
    return true
  }

  async function resume(id, panel) {
    const entry = panel.parked
    const guest = panel.view.webContents
    const generation = panel.surfaceGeneration
    const current = () => stillCurrent() && panels.get(id) === panel && panel.parked === entry
      && panel.surfaceGeneration === generation && activePanel(id)
    const sameDocument = () => current() && !guest.isDestroyed() && !guest.isLoadingMainFrame?.()
      && guest.mainFrame === entry.frame && guest.getURL() === entry.href && !entry.navigated
    panel.loading = true
    // Share the in-flight policy read with sibling panels, never reuse the
    // result from before hiding. Both must finish before exposing any pixels.
    try {
      const [allowed, valid] = await Promise.all([authorize(), entry.seat
        ? entry.disconnected.then(ok => ok && sameDocument() && panel.suspension.verify(sameDocument))
        : true])
      if (!current()) return
      if (!allowed || !valid) throw new Error('Suspended scope unavailable')
      if (!sameDocument() || (entry.seat && !panel.suspension.resume())) throw new Error('Document changed')
      panel.parked = null
      panel.loading = false
      panel.ready = true
      win.contentView.addChildView(panel.view)
      placeView(panel)
      if (entry.seat) {
        panel.notifyLayout?.()
        notifyAssistantPlacement(id, panel)
      } else {
        applyPanelTheme(id, guest)
        void loadAccess(id, panel)
        notifyPanelReady(id, panel)
        // Revalidate only opted-in, read-only fragments. Never replace edits.
        if (mode === 'personal') void guest.executeJavaScript(
          "window.dispatchEvent(new Event('tradeloom:resume'))").catch(() => {})
      }
    } catch {
      if (!current()) return
      removeView(id)
      if (entry.seat) notifyAssistantPlacement(id)
      else contents.send('enterprise-dsh:panel-unavailable', id, generation)
    }
  }
  function removeView(id, { reason } = {}) {
    const panel = panels.get(id)
    if (!panel) return
    if (reason === 'scene-change') {
      // A shared assistant can be an inactive tab in the next scene. Its
      // second removal must not destroy the original suspended guest. Keep
      // the original expiry and run the full checks when it becomes visible.
      if (panel.parked?.seat && !panel.bounds && !panel.loading && warm.get(id) === panel.parked) return
      if (park(id, panel)) return
    }
    forgetWarm(id)
    panels.delete(id)
    closeNodeEditor(panel)
    const assistantWindow = panel.assistantWindow
    panel.assistantWindow = undefined
    if (assistantWindow && !assistantWindow.isDestroyed()) {
      assistantWindow.contentView.removeChildView(panel.view)
      assistantWindow.destroy()
    }
    panel.lifetime?.abort()
    const view = panel.view
    if (!view) return
    if (id === workflowPanel && workflowWindow) {
      const child = workflowWindow
      workflowWindow = undefined
      if (!child.isDestroyed()) child.destroy()
      if (stillCurrent()) notifyWorkflowPlacement()
    } else if (!win.isDestroyed()) win.contentView.removeChildView(view)
    if (!view.webContents.isDestroyed()) view.webContents.close({ waitForBeforeUnload: false })
  }
  async function authorize() {
    if (!stillCurrent()) return false
    if (!policyCheck) {
      policyCheck = readPolicy(session, base, mode, lifecycle.signal, requireOwner, sceneId === undefined)
        .then(next => next?.revision === projection.revision
          && next.owner === projection.owner
          && next.registrar === projection.registrar
          && next.erpnextStatus === projection.erpnextStatus
          && JSON.stringify([...next.routes]) === JSON.stringify([...projection.routes])
          && JSON.stringify(next.scenes) === JSON.stringify(projection.scenes)
          && JSON.stringify([...next.assistantSeats]) === JSON.stringify([...projection.assistantSeats]),
          error => error instanceof PolicyUnavailable ? null : false)
        .finally(() => { policyCheck = null })
    }
    const valid = await policyCheck
    // Never authorize from stale policy. Keep the shell for a retry only on
    // confirmed temporary outages, including the periodic background check.
    if (valid === null) return false
    if (!valid) closeFor('authorization-changed')
    return valid && stillCurrent()
  }
  // A tray restore is a new exposure of business data, not a new login.
  win.recheckBeforeRestore = authorize
  const recheck = setInterval(() => { void authorize() }, 15000)
  recheck.unref()
  win.once('closed', () => {
    clearDragPreview()
    lifecycle.abort()
    clearInterval(recheck)
    panelThemeState.listeners.delete(refreshPanelThemes)
    panelThemeState.accountListeners?.delete(sendAccountTheme)
    if (erpNextWindow && !erpNextWindow.isDestroyed()) erpNextWindow.destroy()
    closeAccount()
    memory?.close()
    parent?.removeListener('closed', closeWithParent)
    for (const id of panels.keys()) removeView(id)
    if (temporary) {
      try { rmSync(temporary, { recursive: true, force: true }) } catch { /* Chromium may still be closing file handles. */ }
    }
  })

  // Electron paints native panes above the HTML shell. A window-local image
  // can follow the pointer over both, without moving or hiding live content.
  // Only an isolated, disposable preview receives pixels. No shell or business page does.
  let dragPreview
  function clearDragPreview() {
    const state = dragPreview
    dragPreview = undefined
    if (!state) return
    clearTimeout(state.timer)
    if (!win.isDestroyed() && state.attached) win.contentView.removeChildView(state.box)
    const preview = state.box?.webContents
    if (preview && !preview.isDestroyed()) preview.close()
  }
  function positionDragPreview(state) {
    const { width, height } = win.getContentBounds()
    const near = (n, size, limit) => Math.max(0, Math.min(limit - size,
      Math.round(n + 16 + size > limit ? n - size - 16 : n + 16)))
    state.box.setBounds({ x: near(state.x, state.width, width), y: near(state.y, state.height, height),
      width: state.width, height: state.height })
  }
  async function buildDragPreview(state, header, body) {
    const { WebContentsView } = require('electron')
    if (!WebContentsView || !contents.capturePage) return
    const current = () => dragPreview === state && stillCurrent() && !accountVisible &&
      activeScene === state.scene && win.isFocused()
    const clip = (rect, width, height) => ({ ...rect, width: Math.min(rect.width, width), height: Math.min(rect.height, height) })
    // Limit the header to the title. Don't copy the private controls at its right.
    const title = await contents.capturePage(clip(header, 260, 32))
    if (!current() || title.isEmpty()) return
    const box = new WebContentsView({ webPreferences: {
      sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true,
      partition: 'tradeloom-drag-preview', devTools: false, backgroundThrottling: false,
    } })
    state.box = box
    const preview = box.webContents
    preview.setWindowOpenHandler(() => ({ action: 'deny' }))
    preview.on('will-navigate', event => event.preventDefault())
    const border = panelThemeState.variables['--wb-theme-accent'] || '#4967d1'
    box.setBackgroundColor(border)
    box.setBorderRadius?.(8)
    const w = Math.min(header.width, 260)
    const h = Math.min(header.height, 32)
    state.width = w + 4
    state.height = h + 4
    positionDragPreview(state)
    const html = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; style-src \'unsafe-inline\'">' +
      '<style>body{margin:2px;overflow:hidden;background:' + border + '}img{display:block;width:100%}</style><body>'
    await preview.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(html))
    if (!current()) return
    const add = (image, height) => preview.executeJavaScript(`
      (async () => {
        const img = new Image()
        img.src = ${JSON.stringify(image.toDataURL())}
        img.height = ${height}
        document.body.append(img)
        await img.decode()
      })()
    `)
    win.contentView.addChildView(box)
    state.attached = true
    await add(title, h)
    if (!current()) return
    if (!body || body.width < 48 || body.height < 28 || mode !== 'personal') return
    const entry = [...panels].find(([, p]) => p.bounds &&
      Math.abs(p.bounds.x - body.x) <= 3 && Math.abs(p.bounds.y - body.y) <= 3 &&
      Math.abs(p.bounds.width - body.width) <= 4 && Math.abs(p.bounds.height - body.height) <= 4)
    const [id, owner] = entry || []
    const guest = owner?.view?.webContents
    const allowed = () => current() && panels.get(id) === owner && owner?.bounds && owner.ready &&
      !owner.tabbed && !owner.parked && !owner.assistantWindow && owner.view.getVisible() &&
      activePanel(id) && guest && !guest.isDestroyed() && !guest.isLoadingMainFrame() &&
      projection.routes.has(id) && guest.getURL() === base + projection.routes.get(id)
    if (owner && !allowed()) return
    if (!owner && !state.local) return
    const src = owner ? { ...owner.bounds, x: 0, y: 0 } : body
    const crop = clip(src, Math.min(640, w * 2), Math.min(256, Math.round(src.width * .5)))
    const snapshot = await (guest || contents).capturePage(crop).catch(() => null)
    if (!current() || (owner && !allowed()) || !snapshot || snapshot.isEmpty()) return
    const height = Math.max(1, Math.min(128, Math.round(w * crop.height / crop.width)))
    await add(snapshot, height)
    if (!current() || (owner && !allowed())) return
    state.height += height
    positionDragPreview(state)
  }
  win.on('blur', clearDragPreview)
  win.on('hide', clearDragPreview)
  contents.on('render-process-gone', clearDragPreview)
  contents.ipc.on('enterprise-dsh:drag-preview', (event, point, header, body, local) => {
    if (!localSender(event)) return
    if (point === null) return clearDragPreview()
    if (!Array.isArray(point) || point.length !== 2 || !point.every(Number.isFinite)
        || accountVisible || !win.isFocused()) return clearDragPreview()
    const [x, y] = point
    if (header) {
      clearDragPreview()
      const title = panelBounds(header, win)
      if (!title || title.height > 120 || title.width < 16) return
      const state = dragPreview = { x, y, scene: activeScene, local: local === true }
      state.timer = setTimeout(clearDragPreview, 30000)
      void buildDragPreview(state, title, panelBounds(body, win)).catch(() => {
        if (dragPreview === state) clearDragPreview()
      })
    } else if (dragPreview) {
      Object.assign(dragPreview, { x, y })
      if (dragPreview.box) positionDragPreview(dragPreview)
    }
  })



  function localSender(event) {
    return stillCurrent() && event.senderFrame === contents.mainFrame && event.senderFrame?.url === localPage.href
  }
  contents.ipc.handle('enterprise-dsh:workbench-memory', event =>
    localSender(event) && memoryAvailable() && memory ? memory.open() : false)
  const legacyLayoutRequestAllowed = event => mode === 'personal' && sceneId === undefined
    && !accountVisible && localSender(event)
  contents.ipc.handle('enterprise-dsh:legacy-layout-import-eligible', async event => {
    if (!legacyLayoutRequestAllowed(event) || !await authorize() || !legacyLayoutRequestAllowed(event)) return false
    return true
  })
  contents.ipc.handle('enterprise-dsh:legacy-layout-available', async event => {
    if (!legacyLayoutRequestAllowed(event) || !await authorize() || !legacyLayoutRequestAllowed(event)) return false
    return legacyLayoutAvailable()
  })
  let readingLegacyLayout = false
  contents.ipc.handle('enterprise-dsh:read-legacy-layout', async event => {
    if (!legacyLayoutRequestAllowed(event) || readingLegacyLayout) return { ok: false, reason: 'forbidden' }
    readingLegacyLayout = true
    try {
      if (!await authorize() || !legacyLayoutRequestAllowed(event)) return { ok: false, reason: 'forbidden' }
      const result = await readLegacyLayout()
      if (!legacyLayoutRequestAllowed(event) || !await authorize() || !legacyLayoutRequestAllowed(event)) {
        return { ok: false, reason: 'forbidden' }
      }
      return result
    } catch { return { ok: false, reason: 'reader_failed' } }
    finally { readingLegacyLayout = false }
  })
  contents.ipc.handle('enterprise-dsh:read-legacy-layout-from-launcher', async event => {
    if (!legacyLayoutRequestAllowed(event) || readingLegacyLayout) return { ok: false, reason: 'forbidden' }
    readingLegacyLayout = true
    try {
      if (!await authorize() || !legacyLayoutRequestAllowed(event)) return { ok: false, reason: 'forbidden' }
      const chooser = localFilePlatform?.dialog?.showOpenDialog
      if (typeof chooser !== 'function') return { ok: false, reason: 'unavailable' }
      const choice = await chooser.call(localFilePlatform.dialog, win, {
        title: '选择旧版 Stage 6.17 launcher.json',
        buttonLabel: '选择配置',
        properties: ['openFile'],
        filters: [{ name: 'launcher.json', extensions: ['json'] }],
      })
      if (!legacyLayoutRequestAllowed(event) || !await authorize() || !legacyLayoutRequestAllowed(event)) {
        return { ok: false, reason: 'forbidden' }
      }
      if (choice?.canceled === true) return { ok: false, reason: 'cancelled' }
      if (!Array.isArray(choice?.filePaths) || choice.filePaths.length !== 1) return { ok: false, reason: 'invalid_source' }
      const localAppData = resolveLegacyLayoutLocalAppData(choice.filePaths[0])
      if (!localAppData) return { ok: false, reason: 'invalid_source' }
      const result = await readLegacyLayout(undefined, localAppData)
      if (!legacyLayoutRequestAllowed(event) || !await authorize() || !legacyLayoutRequestAllowed(event)) {
        return { ok: false, reason: 'forbidden' }
      }
      return result
    } catch { return { ok: false, reason: 'reader_failed' } }
    finally { readingLegacyLayout = false }
  })
  const localFiles = mode === 'personal' && !projection.registrar && localFilePlatform
    ? createLocalFiles({
      platform: localFilePlatform, win, authorize, localSender,
      scenes: projection.scenes.filter(scene => (!sceneId || scene.id === sceneId)
        && scene.panels.some(panel => panel.id === 'files') && scene.panels.some(panel => panel.id === 'preview')),
    })
    : undefined
  contents.ipc.on('enterprise-dsh:active-local-scene', (event, id) => {
    if (!localSender(event) || !projection.scenes.some(scene => scene.id === id)
        || (sceneId !== undefined && id !== sceneId)) return
    if (activeScene === orderScene && id !== orderScene) orderVisibility++
    if (activeScene !== id) {
      resetNativeEditTarget()
      memory?.close()
    }
    if (activeScene !== id) clearDragPreview()
    activeScene = id
    if (id !== workflowScene) startingWorkflow?.abort()
    if (id !== workflowScene) closeNodeEditor(panels.get(workflowPanel))
    localFiles?.activate(id)
  })
  if (localFiles) {
    contents.ipc.handle('enterprise-dsh:local-files', localFiles.request)
  }
  contents.ipc.handle('enterprise-dsh:open-provider', async (event, provider) => {
    if (!localSender(event) || !providerWindows.has(provider)
        || !await authorize() || !localSender(event)) return false
    return providerWindows.open(provider)
  })
  contents.ipc.handle('enterprise-dsh:open-erpnext-status', async event => {
    if (!canOpenErpNext || !localSender(event) || !await authorize() || !localSender(event)) return false
    if (openingErpNext) return openingErpNext
    if (erpNextWindow && !erpNextWindow.isDestroyed()) {
      if (erpNextWindow.isMinimized()) erpNextWindow.restore()
      erpNextWindow.focus()
      return true
    }
    const url = base + erpNextStatusPath
    const ownerBounds = win.getContentBounds()
    const workArea = require('electron').screen?.getDisplayMatching?.(ownerBounds)?.workArea || ownerBounds
    const width = Math.max(1, Math.min(680, workArea.width))
    const height = Math.max(1, Math.min(440, workArea.height))
    const x = Math.round(Math.max(workArea.x,
      Math.min(ownerBounds.x + (ownerBounds.width - width) / 2, workArea.x + workArea.width - width)))
    const y = Math.round(Math.max(workArea.y,
      Math.min(ownerBounds.y + (ownerBounds.height - height) / 2, workArea.y + workArea.height - height)))
    const child = new BrowserWindow({
      title: 'ERPNext 服务 · 织贸工作台', x, y, width, height,
      minWidth: Math.min(420, width), minHeight: Math.min(280, height),
      show: false, autoHideMenuBar: true,
      webPreferences: { session, sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true },
    })
    erpNextWindow = child
    child.once('closed', () => { if (erpNextWindow === child) erpNextWindow = undefined })
    child.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
    for (const name of ['will-navigate', 'will-frame-navigate']) {
      child.webContents.on(name, (event, destination) => {
        if ((typeof destination === 'string' ? destination : event.url) !== url
            || event.isMainFrame === false) event.preventDefault()
      })
    }
    child.webContents.on('will-redirect', event => event.preventDefault())
    openingErpNext = (async () => {
      try {
        await child.loadURL(url)
        if (!child.isDestroyed() && await authorize() && !child.isDestroyed()) {
          child.show()
          child.focus()
          return true
        }
      } catch { /* The fixed status page is unavailable. */ }
      if (!child.isDestroyed()) child.destroy()
      return false
    })().finally(() => { openingErpNext = undefined })
    return openingErpNext
  })
  contents.ipc.handle('enterprise-dsh:database-backup', async (event, action) => {
    const isCurrent = () => activeScene === 'database' && localSender(event) && parent && !parent.isDestroyed()
        && parent.webContents.getURL() === base + '/enterprise/'
        && parent.webContents.mainFrame.url === base + '/enterprise/'
    const authorizeBackup = async () => isCurrent() && await authorize() && isCurrent()
    if (!databaseBackupAvailable || !['status', 'start', 'verify'].includes(action) || !isCurrent()) {
      return { ok: false, code: 'denied' }
    }
    try {
      const result = await databaseBackup(action, authorizeBackup)
      return isCurrent() ? result : { ok: false, code: 'denied' }
    } catch {
      return { ok: false, code: 'failed' }
    }
  })
  contents.ipc.handle('enterprise-dsh:scenes', event => localSender(event) ? {
    mode, scenes: projection.scenes, routes: [...projection.routes.keys()], assistantSeats: [...assistants.values()].map(seat =>
      sharedProduct && seat.id === 'customers/native-chat' ? { ...seat, sharedSurfaceId: productAssistant } : seat),
    registrar: projection.registrar, owner: projection.owner,
    nativeAccount: accountAvailable(),
    workbenchMemory: Boolean(memory && memoryAvailable()),
    pluginNavigation: accountPluginNavigation(),
    applicationMenus: mode === 'personal',
    localOwnerEdition: typeof onEditionSwitch === 'function' && projection.owner,
    accountTheme: panelThemeState.accountManaged === true,
    accountThemeOwner: accountAvailable(),
    initialAccountTheme: panelThemeState.accountDisplay,
    workflowPopout: canDetachWorkflow,
    erpnextStatus: canOpenErpNext,
    serverConnection: clientEndpointAvailable,
    databaseBackup: databaseBackupAvailable,
    personalConnection: mode === 'personal' && typeof openPersonalConnection === 'function',
    localFileScenes: localFiles ? localFiles.sceneIds : [],
    businessFilePanels: [...projection.routes].filter(([, route]) => route === originalPaneRoutes.files).map(([id]) => id),
  } : null)
  contents.ipc.handle('enterprise-dsh:personal-connection', event => {
    if (!localSender(event) || mode !== 'personal' || typeof openPersonalConnection !== 'function') return false
    return openPersonalConnection()
  })
  if (requireOwner && projection.owner && mode === 'personal' && sceneId === undefined
      && typeof editLocalProvider === 'function') {
    contents.ipc.handle('enterprise-dsh:local-owner-provider', async (event, operation, value) => {
      const current = () => localSender(event) && event.sender === contents && !accountVisible
      if (!current() || !['describe', 'set', 'unset'].includes(operation)
          || (operation === 'set' ? typeof value !== 'string' || !/^[\x21-\x7e]{1,1024}$/.test(value) : value !== undefined)) return null
      try {
        if (!await authorize() || !current()) return null
        const result = await editLocalProvider({ operation, value, current, revision: projection.revision, signal: lifecycle.signal })
        return current() && typeof result?.configured === 'boolean' ? { configured: result.configured } : null
      } catch { return null }
    })
  }
  contents.ipc.handle('enterprise-dsh:local-owner-switch', async (event, targetMode) => {
    const expected = mode === 'personal' ? 'server' : 'personal'
    if (!localSender(event) || typeof onEditionSwitch !== 'function' || !projection.owner
        || targetMode !== expected || !stillCurrent() || !await authorize() || !stillCurrent()) return false
    let opened = false
    try { opened = await onEditionSwitch(targetMode) } catch { opened = false }
    if (!opened || !stillCurrent()) return false
    win.enterpriseWorkbenchCloseReason = 'edition-switch'
    win.destroy()
    return true
  })
  let openingEndpoint = false
  contents.ipc.handle('enterprise-dsh:server-connection', async event => {
    if (!localSender(event) || !clientEndpointAvailable || openingEndpoint) return false
    openingEndpoint = true
    try {
      const ownsSession = () => stillCurrent() && parent && !parent.isDestroyed()
        && parent.webContents.getURL() === base + '/enterprise/'
        && parent.webContents.mainFrame.url === base + '/enterprise/'
      const authorizeEndpoint = async () => ownsSession() && await authorize() && ownsSession()
      if (!await authorizeEndpoint() || !localSender(event)) return false
      return await openClientEndpoint({ parent: win, origin: base, authorize: authorizeEndpoint })
    } catch { return false }
    finally { openingEndpoint = false }
  })
  const detached = new Map()
  contents.ipc.handle('enterprise-dsh:detach', async (event, id) => {
    if (!localSender(event) || sceneId !== undefined || id === 'erpnext' || !projection.scenes.some(scene => scene.id === id)) return false
    let pending = detached.get(id)
    if (!pending) {
      pending = openEnterpriseWorkbench({
        BrowserWindow, WebContentsView, parent: win, origin: base, session, mode, sceneId: id, requireOwner,
        nativeAssistant, sessionFromPartition, providerWindows, openPersonalConnection, localFilePlatform, panelThemeState, workflowFolderPath,
      })
        .then(child => {
          if (!child || child.isDestroyed()) return null
          child.once('closed', () => {
            detached.delete(id)
            if (child.enterpriseWorkbenchCloseReason) closeFor(child.enterpriseWorkbenchCloseReason)
          })
          return child
        })
      detached.set(id, pending)
    }
    try {
      const child = await pending
      if (!child || child.isDestroyed()) {
        detached.delete(id)
        return false
      }
      child.focus()
      return true
    } catch {
      detached.delete(id)
      return false
    }
  })
  contents.ipc.handle('enterprise-dsh:window', (event, action) => {
    if (!localSender(event)) return
    if (action === 'minimize') win.minimize()
    if (action === 'isMaximized') return win.isMaximized()
    if (action === 'toggleMaximize') {
      if (win.isMaximized()) win.unmaximize()
      else win.maximize()
    }
    if (action === 'close') win.close()
  })
  function currentEditGuest(target) {
    return target && target.scene === activeScene && target.id.startsWith(activeScene + '/')
      && panels.get(target.id) === target.panel && target.panel.ready && !accountVisible
      && !target.panel.assistantWindow && !(target.id === workflowPanel && workflowWindow)
      && target.panel.view?.webContents === target.guest && !target.guest.isDestroyed()
      && target.guest.mainFrame === target.frame && target.frame?.url === target.url
  }

  function trackEditGuest(id, panel, view) {
    if (mode !== 'personal') return
    const guest = view.webContents
    guest.on('focus', () => {
      const target = { id, panel, guest, frame: guest.mainFrame, url: guest.mainFrame?.url, scene: activeScene }
      if (!currentEditGuest(target) || !panel.bounds) return
      if (editGuest?.guest !== guest || !currentEditGuest(editGuest)) {
        resetNativeEditTarget()
        editGuest = target
      }
      contents.send('enterprise-dsh:native-edit-focus')
    })
    const resetOnNavigation = (details, _url, _sameDocument, isMainFrame) => {
      if (editGuest?.guest === guest && (details?.isMainFrame || isMainFrame)) resetNativeEditTarget()
    }
    guest.on('did-start-navigation', resetOnNavigation)
    guest.on('did-navigate-in-page', resetOnNavigation)
    guest.once('destroyed', () => {
      if (editGuest?.guest === guest) resetNativeEditTarget()
    })
  }

  contents.ipc.on('enterprise-dsh:reset-native-edit-target', event => {
    if (mode === 'personal' && localSender(event)) resetNativeEditTarget()
  })
  contents.ipc.handle('enterprise-dsh:application-menu', async (event, name, x, y, sourceEditor) => {
    if (!localSender(event) || mode !== 'personal' || !['application', 'edit'].includes(name)
        || typeof sourceEditor !== 'boolean' || ![x, y].every(value => Number.isFinite(value) && value >= 0)) return false
    const area = win.getContentBounds()
    if (x >= area.width || y >= area.height || accountVisible) return false
    const scene = activeScene
    const revision = editRevision
    const target = !sourceEditor && currentEditGuest(editGuest) ? editGuest : undefined
    const current = () => localSender(event) && scene === activeScene && !accountVisible && win.isFocused()
    const authorizedAction = async () => current() && await authorize() && current()
    if (!await authorizedAction()) return false
    const { Menu, dialog, app } = require('electron')
    const about = { label: '关于织贸', async click() {
      if (await authorizedAction()) await dialog.showMessageBox(win, {
        type: 'info', title: '关于织贸', message: '织贸企业客户端', detail: '版本 ' + app.getVersion(),
      }).catch(() => {})
    } }
    const items = name === 'application' ? [about, { type: 'separator' }, { label: '退出织贸', accelerator: 'Alt+F4', async click() {
      if (await authorizedAction()) await requestDesktopQuit(app)
    } }] : [
      ['撤销', 'undo', 'CmdOrCtrl+Z'], ['重做', 'redo', 'CmdOrCtrl+Y'], [],
      ['剪切', 'cut', 'CmdOrCtrl+X'], ['复制', 'copy', 'CmdOrCtrl+C'], ['粘贴', 'paste', 'CmdOrCtrl+V'],
      ['删除', 'delete'], ['全选', 'selectAll', 'CmdOrCtrl+A'],
    ].map(([label, command, accelerator]) => command ? { label, accelerator, async click() {
      if (!await authorizedAction() || revision !== editRevision) return
      if (target && (editGuest !== target || !currentEditGuest(target) || !target.panel.bounds)) return
      const editingContents = target?.guest || contents
      editingContents[command]?.()
    } } : { type: 'separator' })
    Menu.buildFromTemplate(items).popup({ window: win, x: Math.floor(x), y: Math.floor(y) })
    return true
  })

  function syncWorkbenchFrames() {
    if (!stillCurrent() || contents.isDestroyed()) return
    const hidden = win.isVisible?.() === false || win.isMinimized?.() === true
    if (contents.backgroundThrottling !== hidden) contents.backgroundThrottling = hidden
    if (hidden) return
    contents.invalidate?.()
    if (accountVisible) {
      const current = account?.view?.webContents
      if (current && !current.isDestroyed()) current.invalidate?.()
      return
    }
    for (const [id, panel] of panels) {
      if (!panel.ready || !panel.bounds || panel.parked || panel.assistantWindow || !panel.view
          || !activePanel(id) || panel.view.webContents.isDestroyed()
          || (workflowWindow && id === workflowPanel)) continue
      placeView(panel)
      panel.view.webContents.invalidate?.()
    }
  }
  for (const event of ['show', 'focus', 'restore', 'hide', 'minimize']) {
    win.on(event, syncWorkbenchFrames)
  }

  function placeView(panel) {
    if (!panel.view) return
    const detachedCanvas = workflowWindow && panels.get(workflowPanel) === panel
    panel.syncNodeEditorVisibility?.(accountVisible || (!panel.bounds && !detachedCanvas))
    if (panel.assistantWindow || (workflowWindow && panels.get(workflowPanel) === panel)) return
    if (panel.bounds) panel.view.setBounds(panel.bounds)
    const visible = !panel.parked && !accountVisible && Boolean(panel.bounds) && panel.ready
    const reveal = visible && panel.view.getVisible?.() === false
    panel.view.setVisible(visible)
    if (reveal) panel.view.webContents.invalidate?.()
    panel.onSitemapDeliveryVisibility?.(visible)
  }

  function notifyPanelReady(id, panel) {
    const generation = panel.surfaceGeneration
    const visible = !accountVisible && Boolean(panel.bounds) && panel.ready
      && !panel.assistantWindow && !(workflowWindow && panels.get(workflowPanel) === panel)
    if (!projection.routes.has(id) || id === workflowPanel || id.endsWith('/preview')
        || !Number.isSafeInteger(generation) || generation < 1 || panel.readyGenerationNotified === generation || !visible || !panel.view
        || panel.view.webContents.isDestroyed() || !stillCurrent() || panels.get(id) !== panel) return
    panel.readyGenerationNotified = generation
    contents.send('enterprise-dsh:panel-ready', id, generation)
  }

  function notifyAssistantPlacement(id, panel) {
    if (stillCurrent()) contents.send('enterprise-dsh:assistant-placement', id, assistantPlacement(panel))
  }

  function assistantPlacement(panel) {
    if (panel?.assistantWindow) return 'popped-out'
    if (panel?.ready) return 'docked'
    if (panel?.blockedBy?.assistantWindow) return 'owned-elsewhere'
    return 'unavailable'
  }

  function focusAssistantWindow(child, panel) {
    if (child.isMinimized()) child.restore()
    child.show()
    child.focus()
    panel.view.webContents.focus()
  }

  function returnAssistant(id, panel, child) {
    if (!stillCurrent() || panels.get(id) !== panel || panel.assistantWindow !== child) return
    try {
      if (!child.isDestroyed()) child.contentView.removeChildView(panel.view)
      win.contentView.addChildView(panel.view)
      panel.assistantWindow = undefined
      placeView(panel)
      if (!child.isDestroyed()) child.destroy()
      panel.notifyLayout()
      notifyAssistantPlacement(id, panel)
      if (panel.bounds && !accountVisible) setImmediate(() => {
        if (!stillCurrent() || panels.get(id) !== panel || panel.assistantWindow
            || !activeSeat(id)
            || !panel.bounds || accountVisible || panel.view.webContents.isDestroyed()) return
        if (win.isMinimized()) win.restore()
        win.show()
        win.focus()
        panel.view.webContents.focus()
      })
      retryAssistantSeats(panel)
    } catch {
      removeView(id)
      if (!child.isDestroyed()) child.destroy()
      notifyAssistantPlacement(id)
      contents.send('enterprise-dsh:panel-unavailable', id, panel.surfaceGeneration)
    }
  }

  contents.ipc.handle('enterprise-dsh:assistant-placement', async (event, id, action) => {
    if (!localSender(event) || !assistants.has(id)) return null
    if (action === 'status') return assistantPlacement(panels.get(id))
    if (!['open', 'return', 'refresh'].includes(action) || !await authorize() || !localSender(event)) return null
    const panel = panels.get(id)
    const active = activeSeat(id)
    if (action === 'refresh') {
      if (!active || accountVisible) return null
      if (panel?.ready && !panel.view.webContents.isDestroyed()) {
        placeView(panel)
        panel.notifyLayout?.()
      }
      return assistantPlacement(panel)
    }
    if (action === 'open' && !active) return null
    if (action === 'open' && panel?.blockedBy?.assistantWindow && panel.bounds && !accountVisible) {
      focusAssistantWindow(panel.blockedBy.assistantWindow, panel.blockedBy)
      return 'owned-elsewhere'
    }
    if (!panel?.ready || panel.view.webContents.isDestroyed()) return null
    if (panel.assistantWindow) {
      if (action === 'return') returnAssistant(id, panel, panel.assistantWindow)
      else focusAssistantWindow(panel.assistantWindow, panel)
      return assistantPlacement(panels.get(id))
    }
    if (action !== 'open' || !panel.bounds || accountVisible || panel.view.webContents.getURL() !== 'dsh-app://app/') return null
    const child = new BrowserWindow({
      title: '织贸助手 · ' + assistants.get(id).label,
      width: 1040, height: 760, minWidth: 600, minHeight: 420,
      center: true, show: false, autoHideMenuBar: true,
      webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true },
    })
    child.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
    for (const name of ['will-navigate', 'will-frame-navigate', 'will-redirect']) {
      child.webContents.on(name, event => event.preventDefault())
    }
    const fill = () => {
      if (panel.assistantWindow !== child || child.isDestroyed() || child.isMinimized()) return
      const { width, height } = child.getContentBounds()
      panel.view.setBounds({ x: 0, y: 0, width, height })
    }
    for (const name of ['resize', 'maximize', 'unmaximize', 'restore']) child.on(name, fill)
    child.on('focus', () => {
      if (panel.assistantWindow === child && !panel.view.webContents.isDestroyed()) panel.view.webContents.focus()
    })
    child.on('close', event => {
      if (panel.assistantWindow !== child || isDesktopQuitting(require('electron').app)) return
      event.preventDefault()
      void authorize().then(allowed => { if (allowed) returnAssistant(id, panel, child) })
    })
    child.once('closed', () => returnAssistant(id, panel, child))
    panel.assistantWindow = child
    try {
      win.contentView.removeChildView(panel.view)
      child.contentView.addChildView(panel.view)
      fill()
      panel.view.setVisible(true)
      focusAssistantWindow(child, panel)
      panel.notifyLayout()
      notifyAssistantPlacement(id, panel)
      return 'popped-out'
    } catch {
      returnAssistant(id, panel, child)
      return null
    }
  })

  function notifyWorkflowPlacement() {
    if (stillCurrent()) contents.send('enterprise-dsh:workflow-placement', Boolean(workflowWindow))
  }

  function returnWorkflowToDock(panel, child, closeWindow = true) {
    if (!stillCurrent() || workflowWindow !== child || panels.get(workflowPanel) !== panel) return
    if (!child.isDestroyed()) child.contentView.removeChildView(panel.view)
    win.contentView.addChildView(panel.view)
    workflowWindow = undefined
    placeView(panel)
    if (closeWindow && !child.isDestroyed()) child.destroy()
    notifyWorkflowPlacement()
    if (panel.bounds && !accountVisible) {
      if (win.isMinimized()) win.restore()
      win.focus()
      panel.view.webContents.focus()
    }
  }

  contents.ipc.handle('enterprise-dsh:workflow-placement', async (event, action) => {
    if (!canDetachWorkflow || !localSender(event)) return null
    if (action === 'status') return Boolean(workflowWindow)
    if (!['open', 'return'].includes(action) || !await authorize() || !localSender(event)) return null
    const panel = panels.get(workflowPanel)
    if (!panel?.ready || panel.view.webContents.isDestroyed()) return null
    if (workflowWindow) {
      const child = workflowWindow
      if (action === 'return') {
        returnWorkflowToDock(panel, child)
        return false
      }
      if (child.isMinimized()) child.restore()
      child.show()
      child.focus()
      return true
    }
    if (action !== 'open' || !panel.bounds || accountVisible) return null
    const canvas = new URL(panel.view.webContents.getURL())
    if (canvas.origin !== base || canvas.pathname !== originalPaneRoutes.workflowCanvas) return null
    const title = '织贸工作台 · 工作流画布'
    const child = new BrowserWindow({
      title, width: 1040, height: 760, minWidth: 600, minHeight: 420, center: true,
      show: false, autoHideMenuBar: true,
      webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true },
    })
    child.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
    child.webContents.on('will-navigate', event => event.preventDefault())
    child.on('page-title-updated', event => event.preventDefault())
    const fill = () => {
      if (workflowWindow !== child || child.isDestroyed() || child.isMinimized()) return
      const { width, height } = child.getContentBounds()
      panel.view.setBounds({ x: 0, y: 0, width, height })
    }
    for (const name of ['resize', 'maximize', 'unmaximize', 'restore']) child.on(name, fill)
    child.on('focus', () => {
      if (workflowWindow === child && !panel.view.webContents.isDestroyed()) panel.view.webContents.focus()
    })
    child.on('close', event => {
      if (workflowWindow !== child || isDesktopQuitting(require('electron').app)) return
      event.preventDefault()
      void authorize().then(allowed => {
        if (allowed) returnWorkflowToDock(panel, child)
      })
    })
    child.once('closed', () => returnWorkflowToDock(panel, child, false))
    workflowWindow = child
    try {
      // Move the authenticated guest, preserving the current DOM and canvas state.
      win.contentView.removeChildView(panel.view)
      child.contentView.addChildView(panel.view)
      fill()
      panel.view.setVisible(true)
      child.show()
      child.focus()
      notifyWorkflowPlacement()
      return true
    } catch {
      returnWorkflowToDock(panel, child)
      return null
    }
  })

  function accountBounds() {
    const area = win.getContentBounds()
    return {
      x: 0, y: accountTitleHeight, width: area.width, height: Math.max(0, area.height - accountTitleHeight),
    }
  }

  function showAccount(visible) {
    if (visible) {
      startingWorkflow?.abort()
      memory?.close()
    }
    if (visible && !accountVisible) orderVisibility++
    if (visible) clearDragPreview()
    accountVisible = visible
    for (const panel of panels.values()) placeView(panel)
    if (account?.view && !win.isDestroyed()) {
      if (visible) {
        win.contentView.addChildView(account.view)
        account.view.setBounds(accountBounds())
      }
      account.view.setVisible(visible)
      accountOverlayRequest++
      if (!account.view.webContents.isDestroyed()) {
        account.view.webContents.send('source-shell:account-overlay-state', accountOverlayState())
      }
      if (visible) account.view.webContents.focus()
      else contents.focus()
    }
    if (stillCurrent()) contents.send('enterprise-dsh:account-state', visible)
  }

  function accountOverlayState() {
    return { generation: accountGeneration, requestId: accountOverlayRequest, eligible: accountVisible }
  }

  function closeAccount() {
    if (!account) return
    const closed = account
    if (accountVisible && stillCurrent()) showAccount(false)
    account = undefined
    closed.signal.abort()
    closed.finish(false)
    if (closed.view && !win.isDestroyed()) win.contentView.removeChildView(closed.view)
  }

  win.on('resize', () => {
    if (accountVisible && account?.view) account.view.setBounds(accountBounds())
  })

  contents.ipc.on('enterprise-dsh:account-title-height', (event, height) => {
    if (!localSender(event) || !accountAvailable() || !Number.isFinite(height) || height < 20 || height > 80) return
    accountTitleHeight = Math.ceil(height)
    if (account?.view) account.view.setBounds(accountBounds())
  })

  async function selectAccount(event, action) {
    if (!localSender(event) || !accountAvailable()) return false
    if (accountVisible && !action) {
      showAccount(false)
      return true
    }
    if (!account || account.theme?.needsReattach()) {
      if (!await authorize() || !localSender(event) || !accountAvailable()) return false
      if (account?.theme?.needsReattach()) closeAccount()
    }
    if (!account) {
      const pending = Promise.withResolvers()
      const candidate = { signal: new AbortController(), finish: pending.resolve, ready: pending.promise }
      account = candidate
      const current = () => stillCurrent() && account === candidate && accountAvailable()
      void attachAssistantGuest({
        WebContentsView, sessionFromPartition, nativeAssistant: nativeAccount, account: true, accountSettings: mode === 'personal',
        accountPluginNavigation: accountPluginNavigation(),
        signal: candidate.signal.signal, current, authorize, bounds: accountBounds,
        binding: { generation: ++accountGeneration, policyRevision: projection.revision, authorize },
        accountOverlay: accountOverlayState,
        publishAccountTheme(snapshot, acknowledged) {
          if (!current()) return
          const first = !candidate.hasTheme
          candidate.hasTheme = true
          const queued = first ? themePreference.pending : null
          if (queued && queued !== snapshot.preference) {
            candidate.initialTheme = candidate.theme.setPreference(queued).catch(() => false).then(ok => {
              candidate.initialTheme = null
              if (!ok && current()) confirmAccountTheme(snapshot)
            })
          } else {
            confirmAccountTheme(snapshot, acknowledged ?? queued)
          }
        },
        closeOverlay(request) {
          if (!current() || !accountVisible || request?.action !== 'collapse-workbench-pair'
              || Object.keys(request).length !== 3 || request.requestId !== accountOverlayRequest
              || request.generation !== accountGeneration) return false
          showAccount(false)
          return true
        },
        failed: () => { if (account === candidate) closeAccount() },
        mounted(openSettings, _startWorkflow, openPluginManager) {
          candidate.openSettings = openSettings
          candidate.openPluginManager = openPluginManager
          candidate.finish(true)
        },
        addView(view, _notify, theme) {
          candidate.view = view
          candidate.theme = theme
          win.contentView.addChildView(view)
          view.setBounds(accountBounds())
        },
      }).catch(() => { if (account === candidate) closeAccount() })
    }
    const activeAccount = account
    if (!await activeAccount.ready) return false
    if (activeAccount.initialTheme) await activeAccount.initialTheme
    if (!await authorize() || !localSender(event)
        || !accountAvailable() || account !== activeAccount) return false
    const switched = !accountVisible
    if (switched) showAccount(true)
    if (!action) return true
    const overlayRequest = accountOverlayRequest
    const opened = await activeAccount[action]?.() === true
    if (!opened && switched && account === activeAccount && accountVisible
        && overlayRequest === accountOverlayRequest) showAccount(false)
    return opened
  }
  contents.ipc.handle('enterprise-dsh:account', event => selectAccount(event))
  contents.ipc.handle('enterprise-dsh:account-settings', event => mode === 'personal' && selectAccount(event, 'openSettings'))
  contents.ipc.handle('enterprise-dsh:account-plugins', (event, ...args) => args.length === 0
    && accountPluginNavigation() && selectAccount(event, 'openPluginManager'))

  function sendAccountTheme() {
    if (stillCurrent() && !contents.isDestroyed() && contents.mainFrame?.url === localPage.href) {
      contents.send('enterprise-dsh:account-theme-state', panelThemeState.accountDisplay)
    }
  }
  function broadcastAccountTheme() {
    for (const send of panelThemeState.accountListeners) send()
    const snapshot = panelThemeState.accountDisplay
    if (snapshot?.palette) updatePanelTheme(snapshot.colorScheme, snapshot.palette, panelThemeState.scale || 1, snapshot.preference)
  }
  function saveAccountPreference(preference, pending) {
    if (preference === themePreference.preference && pending === themePreference.pending) return true
    const next = { preference, pending }
    try { themeStore.write(next) } catch { return false }
    themePreference = next
    return true
  }
  function confirmAccountTheme(snapshot, acknowledged) {
    const pending = themePreference.pending
    saveAccountPreference(snapshot.preference, acknowledged === pending && acknowledged === snapshot.preference ? null : pending)
    panelThemeState.accountSnapshot = snapshot
    const { preference, colorScheme, palette } = snapshot
    panelThemeState.accountDisplay = { preference, colorScheme, palette }
    broadcastAccountTheme()
  }
  if (panelThemeState.accountManaged) {
    panelThemeState.accountListeners ??= new Set()
    panelThemeState.accountListeners.add(sendAccountTheme)
  }
  contents.ipc.handle('enterprise-dsh:get-account-theme', event =>
    localSender(event) && panelThemeState.accountManaged ? panelThemeState.accountDisplay ?? null : null)
  contents.ipc.handle('enterprise-dsh:set-account-theme', async (event, preference) => {
    if (!localSender(event) || !accountAvailable() || !isThemePreference(preference)
        || !await authorize() || !localSender(event) || !accountAvailable()) return false
    if (account?.initialTheme) return false
    const matchesAccount = account?.hasTheme && panelThemeState.accountSnapshot?.preference === preference
    if (!saveAccountPreference(themePreference.preference, matchesAccount ? null : preference)) return false
    if (matchesAccount) return true
    const needsReattach = account?.theme?.needsReattach()
    const reopen = needsReattach && accountVisible
    if (needsReattach) closeAccount()
    if (account?.hasTheme) {
      return account.theme.setPreference(preference)
    }
    panelThemeState.accountDisplay = { preference }
    broadcastAccountTheme()
    if (reopen && !await selectAccount(event)) return false
    return 'queued'
  })

  function previewTarget(value) {
    try {
      const url = new URL(value)
      if (url.origin === base && !url.username && !url.password && !url.search && !url.hash
          && /^\/enterprise\/deliveries\/[A-Za-z0-9_-]{1,32}\/[A-Za-z0-9_-]{1,32}\/preview$/.test(url.pathname)) return url.href
    } catch {}
    return null
  }

  // Keep the directory mounted when a user inspects permissions. Only the
  // authorized sibling can receive these two server-side, read-only routes.
  function showAccess(id, panel, url, followTab = false) {
    if (mode !== 'server' || !stillCurrent() || accountVisible || url.origin !== base
        || url.username || url.password || panels.get(id) !== panel || !panel.bounds) return false
    const group = id === 'members' && activeScene === 'groups'
    if (!group && !(id === 'accounts' && activeScene === 'accounts')) return false
    const key = group ? 'groups' : 'permissions'
    const sibling = panels.get(key)
    if ((!sibling?.bounds && !(followTab && sibling?.tabbed)) || projection.routes.get(key) !== originalPaneRoutes[key]) return false
    const access = url.pathname === originalPaneRoutes.permissions && projection.routes.has('permissions')
    if (!access && !(group && url.pathname === originalPaneRoutes.groups)) return false
    const param = access ? 'user' : 'group'
    const value = url.searchParams.get(param)
    if (value !== null && !/^[1-9][0-9]{0,18}$/.test(value)) return false
    const target = new URL(url.pathname, base)
    if (value) target.searchParams.set(param, value)
    sibling.nextPermission = target.href
    if (sibling.bounds) void loadAccess(key, sibling)
    else contents.send('enterprise-dsh:access-tab', key, sibling.surfaceGeneration)
    return true
  }

  async function loadAccess(key, panel) {
    const target = panel.nextPermission
    if (!target || !panel.ready || panel.loading || !panel.bounds) return
    const wc = panel.view?.webContents
    const current = () => stillCurrent() && !accountVisible && panels.get(key) === panel
      && panelScene(key)?.id === activeScene && panel.bounds && wc && !wc.isDestroyed()
    if (!current()) return
    panel.nextPermission = null
    const seq = panel.accessRevision = (panel.accessRevision || 0) + 1
    panel.accessLoading = true
    try {
      if (!await authorize() || !current() || seq !== panel.accessRevision) throw new Error('Permission scope changed')
      await wc.loadURL(target)
      if (!current() || seq !== panel.accessRevision) return
      if (wc.getURL() !== target) throw new Error('Unexpected permission route')
    } catch {
      if (!current() || seq !== panel.accessRevision) return
      removeView(key)
      contents.send('enterprise-dsh:panel-unavailable', key, panel.surfaceGeneration)
    } finally { if (seq === panel.accessRevision) panel.accessLoading = false }
  }

  function applyPanelTheme(id, guest, exactURL) {
    const route = projection.routes.get(id)
    if (typeof route !== 'string' || route === originalPaneRoutes.credentials || guest.isDestroyed()) return
    const current = new URL(guest.getURL() || 'about:blank')
    const pathname = current.pathname
    const marketTrialEventsPage = mode === 'personal' && ownerMarketTrialEventsPath.test(pathname)
      && !current.hash && (!current.search || /^\?page=(?:[1-9][0-9]{0,3}|10000)$/.test(current.search))
    const knownPage = themedPanePaths.has(pathname) || (mode === 'server'
      ? themedServerPaths.has(pathname) || peopleFormPath.test(pathname)
      : themedPersonalPaths.has(pathname) || ownerSourcingPath.test(pathname) || marketQuotePath.test(pathname) || marketTrialEventsPage || personalUuidDetailPath.test(pathname)
        || workflowDetailPath.test(pathname) || (!current.search && batchDetailPath.test(pathname))
        || productDetailPath.test(pathname) || customerDetailPath.test(pathname) || customerOperationPath.test(pathname)
        || sourcePaneDetailPath.test(pathname) || referencePaneDetailPath.test(pathname))
    if (!knownPage || current.origin !== base || current.username || current.password) return
    // The origin and path are checked again inside the document in case it navigates
    // before this code runs. The guest gets no access to the local preload or IPC.
    // The destination comes only from this panel's authorized projection.
    // Never follow referrers, browser history or a return URL in the query.
    const start = mode === 'server' ? projection.routes.get('console')
      : route === originalPaneRoutes.sources ? route : projection.routes.get('center/business-main')
    const returnPath = pathname !== route && !exactURL && route.startsWith('/enterprise/') ? route : ''
    const label = route === originalPaneRoutes.overview ? '返回工作总览'
      : route === '/enterprise/console/panes/overview/' ? '返回服务总览' : '返回本面板首页'
    return guest.executeJavaScript(`
      if (location.origin === ${JSON.stringify(base)}
          && location.pathname === ${JSON.stringify(pathname)}
          && (${JSON.stringify(exactURL || '')} === '' || location.href === ${JSON.stringify(exactURL || '')})
          && document.contentType === 'text/html') {
        document.documentElement.dataset.tradeloomDesktop = '1'
        const start = ${JSON.stringify(start || '')}
        if (document.querySelectorAll) {
          for (const a of document.querySelectorAll('a[href="/enterprise/"]')) {
            if (${JSON.stringify(mode === 'server')} || !start || start === location.pathname) {
              if (a.classList?.contains('brand')) a.removeAttribute('href')
              else a.remove()
            }
            else {
              a.setAttribute('href', start)
              a.textContent = ${JSON.stringify(mode === 'server' ? '返回服务总览' : start === originalPaneRoutes.overview ? '返回工作总览' : '返回本面板首页')}
            }
          }
        }
        const home = ${JSON.stringify(returnPath)}
        if (home && document.body && document.querySelectorAll && !document.querySelector('[data-tl-panel-home]')) {
          const existing = Array.from(document.querySelectorAll('a[href]')).find(a =>
            a.getAttribute('href') === home && a.getClientRects().length && !a.closest('details:not([open])'))
          if (!existing) {
            const link = document.createElement('a')
            link.dataset.tlPanelHome = '1'
            link.href = location.origin + home
            link.textContent = '← ' + ${JSON.stringify(label)}
            const bar = document.querySelector('.portal-header, main.trade > header, .panel-heading')
            if (bar) bar.append(link)
            else document.body.prepend(link)
          }
        }
        if (typeof CSSStyleSheet === 'function' && document.adoptedStyleSheets && !document.documentElement.dataset.tradeloomTypeset) {
          const sheet = new CSSStyleSheet()
          sheet.replaceSync(${JSON.stringify(desktopPanelStyle)})
          document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet]
          document.documentElement.dataset.tradeloomTypeset = '1'
        }
        document.documentElement.dataset.colorScheme = ${JSON.stringify(panelThemeState.colorScheme)}
        for (const [key, value] of Object.entries(${JSON.stringify(panelThemeState.variables)})) {
          document.documentElement.style.setProperty(key, value)
        }
      }
    `).catch(() => {})
  }

  function refreshPanelThemes() {
    for (const [id, panel] of panels) {
      if (panel.view) applyPanelTheme(id, panel.view.webContents)
      if (panel.nodeEditor) applyPanelTheme(id, panel.nodeEditor.webContents, panel.nodeEditorURL)
    }
  }
  panelThemeState.listeners.add(refreshPanelThemes)
  function updatePanelTheme(colorScheme, palette, scale, preference) {
    const variables = panelThemeVariables({ colorScheme, palette, scale })
    if (!variables) return
    panelThemeState.colorScheme = colorScheme
    panelThemeState.variables = variables
    panelThemeState.assistantTheme = {
      colorScheme, palette, preference,
    }
    for (const refresh of panelThemeState.listeners) refresh()
  }
  contents.ipc.on('enterprise-dsh:theme', (event, theme) => {
    if (!localSender(event) || (panelThemeState.accountManaged && sceneId !== undefined)) return
    const { preference, ...presentation } = theme ?? {}
    if (!panelThemeVariables(presentation)
        || (preference !== undefined && preference !== 'system' && preference !== presentation.colorScheme)) return
    const { colorScheme, palette, scale } = presentation
    panelThemeState.scale = scale
    const snapshot = panelThemeState.accountDisplay
    if (snapshot?.palette) updatePanelTheme(snapshot.colorScheme, snapshot.palette, scale, snapshot.preference)
    else updatePanelTheme(colorScheme, palette, scale, preference ?? colorScheme)
  })

  function closeNodeEditor(panel) {
    panel?.cancelNodeEditor?.()
  }

  function nodeEditorPlacement(panel) {
    const owner = workflowWindow || win
    const ownerBounds = owner.getContentBounds()
    const workArea = require('electron').screen?.getDisplayMatching(ownerBounds).workArea || ownerBounds
    const width = Math.min(370, workArea.width)
    const height = Math.min(270, workArea.height)
    const edge = workflowWindow ? ownerBounds.x + ownerBounds.width : ownerBounds.x + panel.bounds.x + panel.bounds.width
    const left = edge + width <= workArea.x + workArea.width ? edge : edge - width - 12
    return {
      width, height,
      x: Math.max(workArea.x, Math.min(left, workArea.x + workArea.width - width)),
      y: Math.max(workArea.y, Math.min(ownerBounds.y + (panel.bounds?.y || 0) + 42, workArea.y + workArea.height - height)),
    }
  }

  async function mountPanel(id, panel, route) {
    panel.loading = true
    const authorized = await authorize()
    if (!stillCurrent() || panels.get(id) !== panel) return
    if (!authorized) {
      removeView(id)
      contents.send('enterprise-dsh:panel-unavailable', id, panel.surfaceGeneration)
      return
    }
    const canStartWorkflow = mode === 'personal' && projection.owner && id === workflowPanel
      && route === originalPaneRoutes.workflowCanvas && assistants.get(workflowAssistant)?.fixed === true
    const canBindFolder = mode === 'personal' && projection.owner && id === workflowPanel
      && route === originalPaneRoutes.workflowCanvas && localFiles?.sceneIds.includes(workflowScene)
      && typeof workflowFolderPath === 'function'
    const productAssistantSeat = assistants.get(productAssistant)
    const canDeliverSitemap = mode === 'personal' && projection.owner && id === productPanel
      && route === originalPaneRoutes.products && productAssistantSeat?.fixed === true
      && productAssistantSeat.sceneId === productScene
      && productAssistantSeat.panelId === 'native-chat'
      && productAssistantSeat.roleId === 'product'
    const view = new WebContentsView({ webPreferences: {
      session, sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true,
      ...(canStartWorkflow || canBindFolder || canDeliverSitemap ? {
        preload: path.join(__dirname, canDeliverSitemap ? 'sitemap-delivery-preload.cjs' : 'workflow-start-preload.cjs'),
        additionalArguments: [
          ...(canBindFolder ? ['--tradeloom-workflow-project-folder'] : []),
          ...(canDeliverSitemap ? ['--tradeloom-sitemap-delivery'] : []),
          ...(!canStartWorkflow && canBindFolder ? ['--tradeloom-workflow-folder-only'] : []),
        ],
      } : {}),
    } })
    panel.view = view
    trackEditGuest(id, panel, view)
    const guest = view.webContents
    const canEditNode = () => id === workflowPanel && route === originalPaneRoutes.workflowCanvas
      && projection.routes.get(id) === route && panels.get(id) === panel && panel.ready
      && activeScene === workflowScene && !accountVisible && Boolean(panel.bounds || workflowWindow)
    let navigation = 0
    const mainNavigation = (details, _url, _sameDocument, mainFrame) =>
      details?.isMainFrame === true || mainFrame === true
    if (canStartWorkflow || canBindFolder) {
      guest.on('did-start-navigation', (...args) => { if (mainNavigation(...args)) navigation++ })
    }
    if (canBindFolder) {
      guest.on('did-navigate-in-page', (...args) => { if (mainNavigation(...args)) navigation++ })
      guest.ipc.handle('enterprise-dsh:workflow-project-folder', async (event, operation, selection) => {
        if (!['read', 'pick', 'open'].includes(operation)) return { status: 'denied' }
        const frame = event.senderFrame
        const source = frame?.url
        const generation = navigation
        const owner = workflowWindow || win
        const current = () => stillCurrent() && !guest.isDestroyed() && event.sender === guest
          && guest.mainFrame === frame && frame.url === source && navigation === generation
          && projection.routes.get(id) === route && panels.get(id) === panel
          && activeScene === workflowScene && !accountVisible && Boolean(panel.bounds || workflowWindow)
          && (panel.ready || (operation === 'read' && panel.loading)) && (workflowWindow || win) === owner
          && !owner.isDestroyed() && (operation === 'read' || (!owner.isMinimized() && owner.isVisible?.() !== false))
        const ticket = workflowTicketURL(source, base, route, selection)
        if (!ticket || source !== base + route + '?canvas=' + selection?.id || !current()) return { status: 'denied' }
        const verifiedPath = async () => {
          if (!current() || !await authorize() || !current()) return null
          const response = await session.fetch(ticket, {
            cache: 'no-store', credentials: 'include', redirect: 'error',
            signal: AbortSignal.any([lifecycle.signal, AbortSignal.timeout(8000)]),
          })
          if (!response.ok || response.redirected || (response.url && response.url !== ticket) || !current()) return null
          void response.body?.cancel().catch(() => {})
          const filename = await workflowFolderPath(selection.id, projection.revision, lifecycle.signal)
          return current() && typeof filename === 'string' && path.isAbsolute(filename) ? filename : null
        }
        try {
          const filename = await verifiedPath()
          if (!filename) return { status: 'denied' }
          // Picker confirmation can outlive the document or its server scope.
          const confirm = () => verifiedPath().then(next => next === filename)
          const result = await localFiles.projectFolder(workflowScene, operation, filename, current, owner, confirm)
          if (!current()) return { status: 'denied' }
          if (result.status === 'selected' || result.status === 'opened') {
            contents.send('enterprise-dsh:workflow-folder-changed', workflowScene)
          }
          return result
        } catch { return { status: 'denied' } }
      })
    }
    if (canDeliverSitemap) {
      let generation = 0
      let deliveryPending = false
      let documentNonce
      let signalledNonce
      const requests = new Set()
      const readyIpc = guest.ipc
      const deliveryDocumentCurrent = nonce => {
        let url
        try { url = new URL(guest.getURL()) } catch { return false }
        return typeof nonce === 'string' && /^[a-z0-9-]{12,80}$/.test(nonce)
          && nonce === documentNonce && signalledNonce !== nonce
          && !guest.isDestroyed() && panels.get(id) === panel && panel.view === view
          && panel.view.webContents === guest && panel.ready && Boolean(panel.bounds)
          && !accountVisible && activeScene === productScene && projection.owner
          && projection.routes.get(id) === originalPaneRoutes.products
          && url.origin === base && url.pathname === originalPaneRoutes.products && !url.username && !url.password
          && guest.mainFrame?.url === guest.getURL() && win.isVisible?.() !== false && !win.isMinimized()
      }
      const signalDeliveryDocumentReady = () => {
        if (!documentNonce || !deliveryDocumentCurrent(documentNonce)) return
        signalledNonce = documentNonce
        guest.send('enterprise-dsh:sitemap-delivery-host-ready', documentNonce)
      }
      panel.onSitemapDeliveryVisibility = visible => { if (visible) signalDeliveryDocumentReady() }
      const onDeliveryDocumentReady = (event, nonce) => {
        const frame = event?.senderFrame
        let url
        try { url = new URL(frame?.url) } catch { return }
        if (event.sender !== guest || frame !== guest.mainFrame || url.origin !== base
            || url.pathname !== originalPaneRoutes.products || url.username || url.password
            || typeof nonce !== 'string' || !/^[a-z0-9-]{12,80}$/.test(nonce)) return
        documentNonce = nonce
        signalledNonce = undefined
        signalDeliveryDocumentReady()
      }
      readyIpc.on('enterprise-dsh:sitemap-delivery-preload-ready', onDeliveryDocumentReady)
      guest.on('did-start-navigation', (...args) => {
        if (mainNavigation(...args)) {
          documentNonce = undefined
          signalledNonce = undefined
        }
      })
      const onWindowShow = () => signalDeliveryDocumentReady()
      win.on('show', onWindowShow)
      guest.once('destroyed', () => {
        win.removeListener('show', onWindowShow)
        readyIpc.removeListener('enterprise-dsh:sitemap-delivery-preload-ready', onDeliveryDocumentReady)
        panel.onSitemapDeliveryVisibility = undefined
      })
      const invalidate = () => {
        generation++
        for (const request of requests) request.abort()
      }
      guest.on('did-start-navigation', (_event, details) => {
        if (details?.isMainFrame === true) invalidate()
      })
      guest.on('did-navigate-in-page', (_event, _url, _isInPlace, isMainFrame) => {
        if (isMainFrame === true) invalidate()
      })
      guest.once('destroyed', invalidate)
      const snapshot = event => {
        const frame = event?.senderFrame
        const source = frame?.url
        const capturedGeneration = generation
        let url
        try { url = new URL(source) } catch { return null }
        if (event.sender !== guest || frame !== guest.mainFrame || url.origin !== base
            || url.pathname !== originalPaneRoutes.products || url.username || url.password) return null
        const request = new AbortController()
        requests.add(request)
        const current = () => !request.signal.aborted && !lifecycle.signal.aborted && stillCurrent()
          && !guest.isDestroyed() && event.sender === guest && guest.mainFrame === frame
          && frame.url === source && guest.getURL() === source && generation === capturedGeneration
          && projection.owner && mode === 'personal' && projection.routes.get(id) === route
          && id === productPanel && activeScene === productScene && !accountVisible
          && panels.get(id) === panel && panel.view?.webContents === guest && panel.ready
          && Boolean(panel.bounds) && win.isVisible?.() !== false && !win.isMinimized()
        return { frame, source, current, signal: AbortSignal.any([request.signal, lifecycle.signal]),
          release() { requests.delete(request); request.abort() } }
      }
      guest.ipc.handle('enterprise-dsh:sitemap-deliveries-list', async event => {
        const state = snapshot(event)
        if (!state?.current()) { state?.release(); return { status: 'denied', items: [] } }
        try {
          const inbox = await fetchInbox({ session, base, source: state.source, signal: state.signal })
          if (!inbox || !state.current()) return { status: 'unavailable', items: [] }
          return { status: 'ok', items: inbox.items }
        } catch { return { status: 'unavailable', items: [] } }
        finally { state.release() }
      })
      guest.ipc.handle('enterprise-dsh:sitemap-delivery-send', async (event, taskId) => {
        if (typeof taskId !== 'string' || !taskIdPattern.test(taskId) || deliveryPending) return { status: 'denied' }
        deliveryPending = true
        const state = snapshot(event)
        if (!state) { deliveryPending = false; return { status: 'denied' } }
        let attempt
        let claimStarted = false
        let deliveryStatus = 'not_sent'
        let receiptSaved = true
        try {
          if (!state.current() || !await authorize() || !state.current()) return { status: 'denied' }
          const firstInbox = await fetchInbox({ session, base, source: state.source, signal: state.signal })
          const selected = firstInbox?.items.find(item => item.task_id === taskId)
          if (!selected || !['ready', 'not_sent'].includes(selected.delivery_status)
              || !state.current()) return { status: 'denied' }
          const counts = selected.counts
          const { response = -1 } = await require('electron').dialog.showMessageBox(win, {
            type: 'question', title: '交付站点地图复核任务',
            message: '将以下已核准的变更数量交给商品资料助手，为现有任务草拟人工复核建议：',
            detail: `新增 ${counts.added}，移除 ${counts.removed}，修改 ${counts.modified}，合计 ${counts.total}，站点地图 ${counts.sitemaps}。\n\n加入队列不代表复核完成。`,
            buttons: ['取消', '确认交给商品助手'], defaultId: 0, cancelId: 0, noLink: true, signal: state.signal,
          })
          if (response !== 1 || !state.current() || !await authorize() || !state.current()) {
            return { status: 'cancelled' }
          }
          const refreshed = await fetchInbox({ session, base, source: state.source, signal: state.signal })
          const currentItem = refreshed?.items.find(item => item.task_id === taskId)
          if (!currentItem || !['ready', 'not_sent'].includes(currentItem.delivery_status)
              || currentItem.event_revision !== selected.event_revision
              || Object.keys(counts).some(key => counts[key] !== currentItem.counts[key])
              || !state.current()) return { status: 'denied' }
          const assistant = panels.get(productAssistant)
          const seat = assistants.get(productAssistant)
          const assistantCurrent = () => state.current() && panels.get(productAssistant) === assistant
            && assistant?.ready === true && assistant.view && !assistant.view.webContents.isDestroyed()
            && assistant.assistantSeat === seat && seat?.fixed === true
            && seat.sceneId === productScene && seat.panelId === 'native-chat'
            && seat.roleId === 'product' && activeScene === productScene
          if (!assistantCurrent() || typeof assistant.startSitemapDelivery !== 'function') {
            return { status: 'assistant_unavailable' }
          }
          const claimUrl = base + inboxPath + taskId + '/claim/'
          claimStarted = true
          const claimPayload = await postDelivery({ session, base, source: state.source, url: claimUrl,
            csrfToken: refreshed.csrfToken, body: {}, signal: state.signal })
          attempt = safeClaim(claimPayload, taskId, currentItem)
          if (!attempt) return { status: 'unconfirmed', receiptSaved: false }
          const text = deliveryPrompt(attempt)
          if (!state.current() || !assistantCurrent()) deliveryStatus = 'not_sent'
          else {
            try {
              const result = await assistant.startSitemapDelivery?.(text, attempt.attempt_id,
                () => state.current() && assistantCurrent(), state.signal)
              deliveryStatus = ['queued', 'unconfirmed', 'not_sent'].includes(result) ? result : 'unconfirmed'
            } catch { deliveryStatus = 'unconfirmed' }
          }
          const receiptUrl = base + inboxPath + taskId + '/receipt/'
          try {
            if (!stillCurrent() || lifecycle.signal.aborted) throw new Error('session unavailable')
            const receiptSignal = AbortSignal.any([lifecycle.signal, AbortSignal.timeout(5000)])
            const stored = await postDelivery({ session, base, source: state.source, url: receiptUrl,
              csrfToken: refreshed.csrfToken, body: { attempt_id: attempt.attempt_id, status: deliveryStatus },
              signal: receiptSignal })
            receiptSaved = stored?.task_id === taskId && stored?.delivery_status === deliveryStatus
              && Object.keys(stored).sort().join(',') === 'delivery_status,task_id'
          } catch { receiptSaved = false }
          return { status: deliveryStatus, receiptSaved }
        } catch {
          return claimStarted ? { status: 'unconfirmed', receiptSaved: false } : { status: 'not_sent' }
        }
        finally {
          state.release()
          deliveryPending = false
        }
      })
    }
    if (canStartWorkflow) {
      guest.ipc.handle('enterprise-dsh:workflow-start', async (event, selection) => {
        const frame = event.senderFrame
        const source = frame?.url
        const generation = navigation
        const owner = workflowWindow || win
        const request = new AbortController()
        const signal = AbortSignal.any([request.signal, lifecycle.signal])
        const current = () => !signal.aborted && stillCurrent() && !guest.isDestroyed()
          && event.sender === guest && guest.mainFrame === frame && frame.url === source && navigation === generation
          && canEditNode() && (workflowWindow || win) === owner && !owner.isDestroyed()
        const url = workflowTicketURL(source, base, route, selection)
        if (startingWorkflow || !url || !current()) return { status: 'denied' }
        startingWorkflow = request
        const abort = () => request.abort()
        const onNavigation = (...args) => { if (mainNavigation(...args)) abort() }
        guest.on('did-start-navigation', onNavigation)
        guest.once('destroyed', abort)
        owner.once('closed', abort)
        try {
          if (!await authorize() || !current()) return { status: 'denied' }
          const response = await session.fetch(url, {
            cache: 'no-store', credentials: 'include', redirect: 'error',
            signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]),
          })
          if (!response.ok || response.redirected || (response.url && response.url !== url) || !current()) {
            return { status: response.status === 409 ? 'stale' : 'denied' }
          }
          const text = workflowTicket(await response.json())
          if (!text || !current()) return { status: 'denied' }
          if (!await previewWorkflowTicket({ BrowserWindow, owner, text, signal })) return { status: 'cancelled' }
          if (!current() || !await authorize() || !current()) return { status: 'denied' }
          const assistant = panels.get(workflowAssistant)
          const ownsAssistant = () => current() && panels.get(workflowAssistant) === assistant
            && assistant?.ready === true
          try {
            if (ownsAssistant() && await assistant.startWorkflow?.(text, ownsAssistant, signal)) return { status: 'sent' }
          } catch { /* A transport failure may leave the prompt acknowledgement unknown. */ }
          if (!current()) return { status: 'denied' }
          try {
            require('electron').clipboard.writeText(text)
            return { status: 'copied' }
          } catch {
            return { status: 'manual', text }
          }
        } catch {
          return { status: 'denied' }
        } finally {
          guest.removeListener('did-start-navigation', onNavigation)
          guest.removeListener('destroyed', abort)
          owner.removeListener('closed', abort)
          if (startingWorkflow === request) startingWorkflow = undefined
          abort()
        }
      })
    }
    let pendingNodeEditor
    const orderPane = mode === 'personal' && id === orderPanel && route === originalPaneRoutes.orders
      && typeof localFilePlatform?.shell?.openExternal === 'function'
    let orderNavigation = 0
    let openingOrder = false
    if (orderPane) {
      const nextNavigation = () => { orderNavigation++ }
      guest.on('did-start-navigation', nextNavigation)
      guest.on('did-navigate-in-page', nextNavigation)
    }
    async function openSalesOrder({ url, frameName, postBody, referrer }, source) {
      const frame = guest.mainFrame
      const navigation = orderNavigation
      const visibility = orderVisibility
      const key = currentOrderKey(source, base, route)
      const current = () => stillCurrent() && !guest.isDestroyed() && !accountVisible && activeScene === orderScene
        && panels.get(id) === panel && panel.ready && Boolean(panel.bounds)
        && win.isVisible?.() !== false && !win.isMinimized()
        && guest.mainFrame === frame && frame?.url === source && frame.frames?.length === 0
        && guest.getURL() === source && orderNavigation === navigation && orderVisibility === visibility
      if (openingOrder || !key || !['', '_blank'].includes(frameName) || postBody
          || (referrer?.url && referrer.url !== source) || !current()) return
      openingOrder = true
      try {
        if (!await authorize() || !current()) return
        const endpoint = new URL(base + '/enterprise/business/api/orders?order_key=' + encodeURIComponent(key)).href
        const response = await session.fetch(endpoint, {
          headers: { Accept: 'application/json' }, cache: 'no-store', credentials: 'include', redirect: 'error',
          signal: AbortSignal.any([lifecycle.signal, AbortSignal.timeout(15000)]),
        })
        if (!response.ok || response.redirected || (response.url && response.url !== endpoint) || !current()) return
        const target = projectedSalesOrderURL(await response.json(), key, url)
        if (target && current() && await authorize() && current()) await localFilePlatform.shell.openExternal(target)
      } catch { /* Leave the order pane open if verification or browser handoff fails. */ }
      finally { openingOrder = false }
    }
    guest.setWindowOpenHandler(({ url, frameName, postBody, referrer }) => {
      const source = guest.getURL()
      if (orderPane) {
        void openSalesOrder({ url, frameName, postBody, referrer }, source)
        return { action: 'deny' }
      }
      if (canEditNode() && !panel.nodeEditor && !pendingNodeEditor && ['', '_blank'].includes(frameName)
          && !postBody && referrer?.url === source) {
        const target = new URL(url)
        const from = new URL(source)
        const match = nodeEditorQuery.exec(target.search)
        if (match && target.href === base + route + target.search
            && from.href === base + route + from.search
            && (!from.search || (canvasQuery.test(from.search) && from.search === match[1]))) {
          pendingNodeEditor = { url, source, canvas: match[1] }
          return { action: 'allow', overrideBrowserWindowOptions: {
            ...nodeEditorPlacement(panel),
            parent: workflowWindow || win, modal: false, show: false, autoHideMenuBar: true,
            minWidth: 280, minHeight: 220,
            webPreferences: { session, sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true },
          } }
        }
      }
      const overviewDelivery = id === 'center/business-main' && route === originalPaneRoutes.overview
        && projection.routes.get('center/files') === originalPaneRoutes.files
        && (source === base + originalPaneRoutes.files || source === base + originalPaneRoutes.deliverables)
      const sourceCanPreview = overviewDelivery
        || ([originalPaneRoutes.files, originalPaneRoutes.deliverables].includes(route) && source === base + route)
      const target = sourceCanPreview ? previewTarget(url) : null
      if (target) {
        const previewId = id.slice(0, id.indexOf('/') + 1) + 'preview'
        const preview = panels.get(previewId)
        if (preview && projection.routes.has(previewId)) {
          if (localFiles) contents.send('enterprise-dsh:delivery-preview', previewId)
          if (preview.view && preview.ready) {
            void authorize().then(allowed => {
              if (allowed && panels.get(previewId) === preview) return preview.view.webContents.loadURL(target)
            }).catch(() => {})
          } else if (!preview.loading) void mountPanel(previewId, preview, target)
        }
      }
      return { action: 'deny' }
    })
    if (id === workflowPanel) {
      panel.cancelNodeEditor = () => {
        pendingNodeEditor = undefined
        const child = panel.nodeEditor
        panel.nodeEditor = panel.nodeEditorURL = panel.syncNodeEditorVisibility = undefined
        if (child && !child.isDestroyed()) child.destroy()
      }
      guest.on('did-start-navigation', details => {
        if (details.isMainFrame) closeNodeEditor(panel)
      })
      guest.on('did-navigate-in-page', details => {
        if (details.isMainFrame) closeNodeEditor(panel)
      })
      guest.once('destroyed', () => closeNodeEditor(panel))
      guest.on('did-create-window', (child, { url }) => {
        const request = pendingNodeEditor
        pendingNodeEditor = undefined
        if (!request || request.url !== url || panel.nodeEditor || !canEditNode()) return child.destroy()
        panel.nodeEditor = child
        panel.nodeEditorURL = url
        const childContents = child.webContents
        const dismiss = () => {
          if (panel.nodeEditor === child) closeNodeEditor(panel)
        }
        const loadDeadline = setTimeout(dismiss, 15000)
        loadDeadline.unref()
        child.once('closed', () => {
          clearTimeout(loadDeadline)
          if (panel.nodeEditor === child) {
            panel.nodeEditor = panel.nodeEditorURL = panel.syncNodeEditorVisibility = undefined
          }
        })
        childContents.setWindowOpenHandler(() => ({ action: 'deny' }))
        childContents.on('will-redirect', event => {
          event.preventDefault()
          dismiss()
        })
        let initialNavigation = true
        childContents.on('will-frame-navigate', event => {
          if (!initialNavigation || !event.isMainFrame || event.url !== url) event.preventDefault()
          else initialNavigation = false
        })
        childContents.on('did-navigate-in-page', dismiss)
        childContents.once('did-fail-load', dismiss)
        childContents.once('did-finish-load', () => {
          void (async () => {
            if (!await authorize() || !canEditNode() || child.isDestroyed() || guest.getURL() !== request.source
                || childContents.getURL() !== url) return dismiss()
            // With no explicit canvas query, Django selected the most recent canvas.
            // Verify that it is still the document displayed in the opener.
            const valid = await guest.executeJavaScript(`
              location.href === ${JSON.stringify(request.source)}
                && document.querySelector('.workbench-workflow .tl-wf')?.dataset.editUrl
                  === ${JSON.stringify(route + request.canvas)}
            `)
            if (!valid || !canEditNode() || child.isDestroyed() || guest.getURL() !== request.source
                || !await childContents.executeJavaScript("Boolean(window.opener && document.querySelector('.workflow-node-window .workbench-node-editor'))")) {
              return dismiss()
            }
            await applyPanelTheme(id, childContents, url)
            if (!canEditNode() || child.isDestroyed()) return dismiss()
            clearTimeout(loadDeadline)
            let hiddenByHost = false
            panel.syncNodeEditorVisibility = occluded => {
              if (panel.nodeEditor !== child || child.isDestroyed()) return
              if (occluded && !hiddenByHost && child.isVisible()) {
                hiddenByHost = true
                child.hide()
              } else if (!occluded && hiddenByHost) {
                hiddenByHost = false
                child.showInactive()
              }
            }
            child.show()
          })().catch(dismiss)
        })
      })
    }
    function guardNavigation(event, target) {
      const requested = typeof target === 'string' ? target : event.url
      if (panel.parked) { panel.parked.navigated = true; event.preventDefault(); return }
      let url, pathname
      try {
        url = new URL(requested)
        pathname = decodeURIComponent(url.pathname)
      } catch { event.preventDefault(); return }
      if (url.href === base + '/enterprise/') {
        // A policy change clears the guest before requesting this web-only page.
        event.preventDefault()
        void authorize()
        return
      }
      if (showAccess(id, panel, url, true)) { event.preventDefault(); return }
      const logout = url.origin === base && pathname.startsWith('/accounts/')
      const management = /^\/enterprise\/(?:console|local-console)(?:\/|$)/.test(pathname)
      const panePath = projection.routes.get(id)
      let allowedPath
      if (panePath === null) {
        allowedPath = Boolean(previewTarget(url.href))
      } else if (mode === 'server') {
        // A console session may also belong to an owner. Keep business navigation in Personal.
        const people = peopleFormPath.test(pathname) &&
          projection.routes.has(pathname.startsWith('/enterprise/console/people/accounts/') ? 'accounts' : 'groups')
        const monitor = projection.owner && projection.routes.has('operations') &&
          /^\/enterprise\/workbench\/assistant\/(?:dns-monitors|sitemap-monitors|sitemap-events|sitemap-review-tasks|sitemap-deliveries|mailbox-monitor)\//.test(pathname)
        allowedPath = [...projection.routes.values()].includes(pathname) || people || monitor
          || (projection.routes.has('console') && pathname === '/enterprise/console/')
          || (projection.routes.has('accounts') && pathname === '/enterprise/console/registrars/')
      } else if (projection.registrar) {
        allowedPath = pathname === originalPaneRoutes.overview
      } else if (panePath === originalPaneRoutes.tasks || pathname === originalPaneRoutes.tasks) {
        allowedPath = panePath === originalPaneRoutes.tasks && pathname === panePath
      } else if (pathname === erpNextStatusPath) {
        allowedPath = canOpenErpNext && panePath !== originalPaneRoutes.sources && url.href === base + erpNextStatusPath
      } else if ((panePath === originalPaneRoutes.production || panePath === originalPaneRoutes.shipping)
          && pathname === originalPaneRoutes.drafts) {
        allowedPath = mode === 'personal' && projection.owner && projection.routes.get('quotations/drafts') === pathname
      } else if (pathname === originalPaneRoutes.production || pathname === originalPaneRoutes.shipping) {
        allowedPath = mode === 'personal' && projection.owner && projection.routes.has('trade-operations/business-main')
          && panePath !== originalPaneRoutes.sources
      } else if (panePath === originalPaneRoutes.sources) {
        allowedPath = pathname === panePath || sourcePaneDetailPath.test(pathname) || sourceDownloadPath.test(pathname)
      } else {
        allowedPath = pathname.startsWith('/enterprise/') && !management
          && pathname !== '/enterprise/' && !pathname.startsWith('/enterprise/workbench/assistant/')
      }
      if (url.origin !== base || !allowedPath || url.username || url.password) event.preventDefault()
      if (logout) closeFor('signed-out')
    }
    if (mode === 'server' && (id === 'members' || id === 'accounts')) {
      guest.on('did-finish-load', () => {
        if (guest.isDestroyed()) return
        const url = new URL(guest.getURL() || 'about:blank')
        if (url.origin !== base || url.pathname !== route) return
        // The initial pair uses the same defaults. Follow selections and
        // redirects after editing without replacing either panel's identity.
        if (panel.directoryLoaded || url.search) {
          url.pathname = id === 'members' ? originalPaneRoutes.groups : originalPaneRoutes.permissions
          showAccess(id, panel, url)
        }
        panel.directoryLoaded = true
      })
    }
    guest.on('did-start-navigation', details => {
      if (panel.parked && details.isMainFrame !== false) panel.parked.navigated = true
    })
    if (mode === 'personal' && [originalPaneRoutes.production, originalPaneRoutes.shipping, originalPaneRoutes.tasks].includes(route)) {
      // A form redirect replaces the guest document without changing the shell
      // rectangle. The renderer deduplicates that rectangle, so reapply it at
      // commit. Never reload a POST or restore an old/covered surface.
      const currentTradePanel = () => stillCurrent() && panels.get(id) === panel && panel.view === view
        && activePanel(id) && !panel.parked && panel.ready && !guest.isDestroyed()
      guest.on('did-finish-load', () => {
        if (!currentTradePanel() || !panel.bounds || accountVisible) return
        const url = new URL(guest.getURL() || 'about:blank')
        if (url.origin !== base || url.username || url.password || !url.pathname.startsWith('/enterprise/')) return
        placeView(panel)
        guest.invalidate?.()
      })
      guest.on('did-fail-load', (_event, code, _description, _url, mainFrame) => {
        // ERR_ABORTED is expected when a newer navigation supersedes this one.
        if (!mainFrame || code === -3 || !currentTradePanel()) return
        removeView(id)
        contents.send('enterprise-dsh:panel-unavailable', id, panel.surfaceGeneration)
      })
    }
    // A crashed process can leave an apparently ready but empty panel.
    // Give control back to the user. Never replay a form submission.
    guest.on('render-process-gone', () => {
      if (!stillCurrent() || panels.get(id) !== panel || panel.view !== view) return
      const parked = panel.parked
      removeView(id)
      if (!parked) contents.send('enterprise-dsh:panel-unavailable', id, panel.surfaceGeneration)
    })
    guest.on('dom-ready', () => applyPanelTheme(id, guest))
    guest.on('will-navigate', guardNavigation)
    guest.on('will-redirect', guardNavigation)
    guest.on('will-frame-navigate', guardNavigation)
    view.setVisible(false)
    win.contentView.addChildView(view)
    try {
      // Let fit-to-view pages measure the real viewport before first paint.
      if (panel.bounds) view.setBounds(panel.bounds)
      await guest.loadURL(new URL(route, base).href)
      if (panels.get(id) !== panel || !stillCurrent()) return
      panel.ready = true
      panel.loading = false
      void loadAccess(id, panel)
      placeView(panel)
      notifyPanelReady(id, panel)
    } catch {
      if (panels.get(id) === panel && stillCurrent()) {
        removeView(id)
        contents.send('enterprise-dsh:panel-unavailable', id, panel.surfaceGeneration)
      }
    }
  }

  function retryAssistantSeats(previous) {
    for (const [id, panel] of panels) {
      if (panel.blockedBy !== previous) continue
      panel.blockedBy = undefined
      if (panel.bounds && activeSeat(id)) mountAssistant(id, panel)
    }
  }

  function mountAssistant(id, panel) {
    const seat = assistants.get(id)
    panel.assistantSeat = seat
    for (const [otherId, other] of panels) {
      if (other === panel || assistants.get(otherId)?.roleId !== seat.roleId) continue
      if (other.assistantWindow) {
        if (panel.blockedBy !== other) {
          panel.blockedBy = other
          void authorize().then(allowed => {
            if (allowed && panels.get(id) === panel && activeScene === seat.sceneId
                && panel.bounds && !accountVisible && other.assistantWindow) {
              focusAssistantWindow(other.assistantWindow, other)
            }
          })
        }
        notifyAssistantPlacement(id, panel)
        return
      }
      if (other.view || other.loading) {
        if (!other.bounds) removeView(otherId)
        else {
          panel.blockedBy = other
          notifyAssistantPlacement(id, panel)
          return
        }
      }
    }
    panel.loading = true
    panel.lifetime = new AbortController()
    const current = () => stillCurrent() && panels.get(id) === panel
    const failed = () => {
      if (!current()) return
      removeView(id)
      notifyAssistantPlacement(id)
      contents.send('enterprise-dsh:panel-unavailable', id, panel.surfaceGeneration)
      retryAssistantSeats(panel)
    }
    void authorize().then(allowed => {
      if (!current()) return
      if (!allowed) return failed()
      return attachAssistantGuest({
        WebContentsView, sessionFromPartition, nativeAssistant, current, authorize, failed,
        signal: panel.lifetime.signal,
        registerSuspension(controller) { panel.suspension = controller },
        recallAllowed: () => Boolean(panel.assistantWindow || (panel.bounds && activeScene === seat.sceneId)),
        binding: {
          sceneId: seat.sceneId, panelId: seat.panelId,
          roleId: seat.roleId, origin: base, session, mode, policyRevision: projection.revision,
          generation: ++assistantGeneration,
        },
        addView(view, notifyLayout) {
          panel.view = view
          trackEditGuest(id, panel, view)
          panel.notifyLayout = notifyLayout
          win.contentView.addChildView(view)
        },
        bounds: () => panel.assistantWindow?.getContentBounds() ?? panel.bounds,
        embedded: () => !panel.assistantWindow,
        assistantTheme: {
          getSnapshot: () => panelThemeState.assistantTheme,
          subscribe(listener) {
            panelThemeState.listeners.add(listener)
            return () => panelThemeState.listeners.delete(listener)
          },
        },
        mounted(_settings, startWorkflow, _openPluginNavigation, startSitemapDelivery) {
          if (id === workflowAssistant) panel.startWorkflow = startWorkflow
          if (id === productAssistant) panel.startSitemapDelivery = startSitemapDelivery
          panel.ready = true
          panel.loading = false
          placeView(panel)
          notifyAssistantPlacement(id, panel)
        },
      })
    }).catch(failed)
  }

  contents.ipc.handle('enterprise-dsh:workflow-refresh', async event => {
    const panel = panels.get(workflowPanel)
    const guest = panel?.view?.webContents
    const route = originalPaneRoutes.workflowCanvas
    const current = () => localSender(event) && activeScene === workflowScene && !accountVisible
      && projection.routes.get(workflowPanel) === route && panels.get(workflowPanel) === panel
      && panel?.ready && !panel.nodeEditor && !workflowWindow && guest && !guest.isDestroyed()
    if (!current() || !await authorize() || !current()) return false
    try {
      const source = guest.getURL()
      const url = new URL(source)
      if (url.origin !== base || url.pathname !== route || url.username || url.password || url.hash) return false
      return await guest.executeJavaScript(`(() => {
        if (location.href !== ${JSON.stringify(source)}) return false
        const canvas = document.querySelector('.workbench-workflow .tl-wf')
        const button = canvas?.querySelector('button[data-reload]')
        if (!button || button.disabled || canvas.getAttribute('aria-busy') === 'true') return false
        button.click()
        return true
      })()`)
    } catch { return false }
  })

  contents.ipc.on('enterprise-dsh:place', (event, placement) => {
    if (!Array.isArray(placement)) return
    const [id, rect, generation, tabbed] = placement
    if (!localSender(event) || (!projection.routes.has(id)
        && (!assistants.has(id) || !activeSeat(id)))) return
    const route = projection.routes.get(id)
    let panel = panels.get(id)
    if (Number.isSafeInteger(generation) && generation < panel?.surfaceGeneration) return
    if (panel?.parked && (!activePanel(id) || (panel.surfaceGeneration && !generation))) return
    if (!panel) {
      panel = {}
      panels.set(id, panel)
    }
    const nextGeneration = Number.isSafeInteger(generation) && generation > 0 ? generation : undefined
    if (panel.surfaceGeneration !== nextGeneration) {
      panel.readyGenerationNotified = undefined
      // A newer renderer generation must start its own validation. Any
      // completion belonging to the replaced generation is ignored.
      if (panel.parked) panel.loading = false
    }
    panel.surfaceGeneration = nextGeneration
    const bounds = panelBounds(rect, win)
    if (id === orderPanel && panel.bounds && !bounds) orderVisibility++
    panel.bounds = bounds
    panel.tabbed = tabbed === true && rect === null
    if (panel.bounds && panel.nextPermission && !panel.parked) void loadAccess(id, panel)
    if (id === workflowPanel && !panel.bounds && !workflowWindow) startingWorkflow?.abort()
    placeView(panel)
    notifyPanelReady(id, panel)
    if (panel.parked) {
      if (panel.loading || !panel.bounds) return
      forgetWarm(id)
      void resume(id, panel)
      return
    }
    if (panel.loading || panel.view) return
    // The quotation and workflow tabs should not read another document until selected.
    if (!bounds && panel.tabbed && (id.startsWith('quotations/') || id === 'agent-center/business-plan'
        || id === 'agent-center/workflow-runs')) return
    if (route) void mountPanel(id, panel, route)
    else if (panel.bounds && assistants.has(id)) mountAssistant(id, panel)
  })

  contents.ipc.on('enterprise-dsh:remove', (event, id, reason, generation) => {
    if (!localSender(event) || (reason !== undefined && !['scene-change', 'discard'].includes(reason))) return
    const panel = panels.get(id)
    if (Number.isSafeInteger(generation) && generation > 0 && panel?.surfaceGeneration !== generation) return
    if ((id === workflowPanel && workflowWindow) || panel?.assistantWindow) {
      if (panel) {
        panel.bounds = null
        closeNodeEditor(panel)
      }
      return
    }
    removeView(id, { reason })
    if (panel) retryAssistantSeats(panel)
  })
  contents.ipc.on('enterprise-dsh:close-assistant-tab', (event, id) => {
    const seat = assistants.get(id)
    if (!localSender(event) || seat?.fixed !== false || seat.sceneId !== activeScene) return
    const panel = panels.get(id)
    removeView(id)
    if (panel) retryAssistantSeats(panel)
  })
  try {
    await win.loadFile(page, { query })
    if (!stillCurrent()) return null
    if (!canShow()) {
      win.destroy()
      return null
    }
    if (startupPresentation) startupPresentation.show(win)
    else win.show()
    return win
  } catch (error) {
    if (stillCurrent()) win.destroy()
    throw error
  }
}

module.exports = { openEnterpriseWorkbench }
