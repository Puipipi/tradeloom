const { existsSync, mkdtempSync, rmSync } = require('node:fs')
const { tmpdir } = require('node:os')
const { isIP } = require('node:net')
const path = require('node:path')
const { setTimeout: delay } = require('node:timers/promises')
const { pathToFileURL } = require('node:url')
const { projectWorkbench, originalPaneRoutes } = require('./projection.cjs')
const { requestDesktopQuit, isDesktopQuitting, systemNotificationsEnabled } = require('./desktop-tray.cjs')
const { attachAssistantGuest, loadBrandStyle } = require('./assistant-guest.cjs')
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
  '/enterprise/business/automation/', '/enterprise/business/deadlines/',
  '/enterprise/workbench/panes/products/catalog/images/',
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
const workflowDetailPath = /^\/enterprise\/workflows\/[A-Za-z0-9_-]{1,64}\/(?:handoff\/)?$/
const batchDetailPath = /^\/enterprise\/business\/batches\/[A-Za-z0-9_-]{1,32}\/(?:create-workflow\/)?$/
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
const sourcePanel = 'user-profile/business-main'

// Match only the read-only workbook locator accepted by workbook_detail.
// Never replay field mappings, exports, downloads or arbitrary query data.
function sourcePreview(href, base) {
  let url
  try { url = new URL(href) } catch { return null }
  if (url.origin !== base || url.username || url.password || !sourcePaneDetailPath.test(url.pathname)) return null
  const limits = new Map([['sheet', 99], ['row_start', 1048576], ['col_start', 16384]])
  for (const [name, value] of url.searchParams) {
    if (!limits.has(name) || !/^[1-9][0-9]{0,6}$/.test(value) || Number(value) > limits.get(name)) return null
    limits.delete(name)
  }
  return url.pathname + url.search
}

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
    if (!signal.aborted) throw new PolicyUnavailable()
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
  requireOwner = false, onEditionSwitch, editLocalProvider, ownerTray,
  themePreferencePath, workflowFolderPath, assistantWindows = new Map(),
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
      require('./stage-renderer.cjs').stageRenderer(temporary, mode === 'server' ? 'server' : 'workbench')
      page = path.join(temporary, 'source-entry.html')
    } catch (error) {
      rmSync(temporary, { recursive: true, force: true })
      throw error
    }
  }
  const brandStyle = temporary ? loadBrandStyle(temporary) : undefined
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
  let pendingWorkflowReturn
  let workflowWindow
  function syncPlanReturn() {
    panels.get(workflowScene + '/business-plan')?.syncPlanReturn?.()
  }
  let startingWorkflow
  // One authorized shell can replace the canvas guest or reload its document.
  // Keep unresolved keys here, never the ticket, an inspector or a queue receipt.
  const pendingWorkflowReviews = new Set()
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
    BrowserWindow, parent: win, startupPresentation,
    async resolveScope(signal) {
      const scope = await nativeAccount.resolveMemoryScope({ signal, authorize, policyRevision: projection.revision })
      if (!scope) return scope
      async function verify() {
        let valid = false
        try {
          valid = await scope.verify()
          return valid
        } finally {
          // A rejected editor scope can precede a shell policy change. Let
          // each live role prove its own binding, including detached roles.
          if (!valid && !signal.aborted && stillCurrent() && !policyPaused) {
            for (const panel of panels.values()) void panel.recheckRoleScope?.()
          }
        }
      }
      return Object.freeze({ ...scope, verify })
    },
    currentScene: () => stillCurrent() && memoryAvailable() && !accountVisible
      ? projection.scenes.find(scene => scene.id === activeScene) : undefined,
    colorScheme: () => panelThemeState.colorScheme,
  }) : undefined
  let accountGeneration = 0
  let accountTitleHeight = 36
  let accountOverlayRequest = 0
  let policyCheck = null
  let policyPaused = false
  let retryPolicy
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
  // Per window, single use. Keep no workbook data, only its short-lived location.
  let lastSource
  function clearSource() {
    clearTimeout(lastSource?.timer)
    lastSource = undefined
  }
  win.once('closed', clearSource)
  // Only an explicit tab choice can start the window's two-minute return period.
  // Each return consumes its own target and must authorize a new document.
  // Retain no content, editor, ticket or viewport from its old revision.
  let lastWorkflow
  function clearWorkflowChoice() {
    clearTimeout(lastWorkflow?.timer)
    lastWorkflow = undefined
  }
  win.once('closed', clearWorkflowChoice)
  function canRecallWorkflow() {
    return stillCurrent() && sceneId === undefined && mode === 'personal' && projection.owner
      && !projection.registrar && projection.revision && nativeAccount?.ownsSession?.() === true
      && projection.routes.get(workflowPanel) === originalPaneRoutes.workflowCanvas
      && !accountVisible && !policyPaused && !workflowWindow && !startingWorkflow
  }
  function rememberWorkflowChoice(panel, reason) {
    clearWorkflowChoice()
    const choice = panel?.workflowChoice
    const guest = panel?.view?.webContents
    if (reason !== 'scene-change' || !choice || !canRecallWorkflow() || !panel.ready
        || panel.parked || panel.loading || panel.nodeEditor || panel.edited || panel.discardInlineOnLeave
        || !guest || guest.isDestroyed() || guest.isLoadingMainFrame() || guest.getURL() !== choice.href) return
    const now = Date.now()
    const until = choice.until ?? now + 120000
    if (until <= now) return
    lastWorkflow = { href: choice.href, until, revision: projection.revision, timer: setTimeout(clearWorkflowChoice, until - now) }
    lastWorkflow.timer.unref?.()
  }
  const sharedProduct = assistants.has(productAssistant)
    && assistants.get('customers/native-chat')?.nativeTarget?.sceneId === productScene
  const erpnextCenter = canOpenErpNext && projection.erpnextCenter === true && assistants.has('center/native-chat')
  function activeSeat(id, scene = activeScene) {
    return assistants.get(id)?.sceneId === scene
      || (id === productAssistant && sharedProduct && scene === 'customers')
      || (id === 'center/native-chat' && erpnextCenter && scene === 'erpnext')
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
  function tracksEdits(id) {
    return mode === 'personal' && !projection.registrar && id !== workflowPanel &&
      Boolean(projection.routes.get(id)) && Boolean(panelScene(id)) && !id.endsWith('/preview')
  }
  function park(id, panel) {
    const guest = panel.view?.webContents
    const seat = assistants.get(id)
    if (!stillCurrent() || !guest || guest.isDestroyed() || guest.isLoadingMainFrame?.()
        || panel.nodeEditor || panel.assistantWindow || panel.accessLoading
        || (id === orderPanel && !panel.edited) || id.endsWith('/preview')
        || !panel.ready || panel.loading || panel.parked) return false
    const route = projection.routes.get(id)
    const href = guest.getURL()
    // Only the canonical owner canvas can take the same short-lived warm
    // path as business roots. Never retain a detached window, editor or run.
    if (id === workflowPanel && (mode !== 'personal' || !projection.owner
        || route !== originalPaneRoutes.workflowCanvas || href !== new URL(route, base).href
        || workflowWindow || startingWorkflow || panel.edited || panel.discardInlineOnLeave)) return false
    const draft = !seat && panel.edited && tracksEdits(id)
    if (draft) {
      // Keep the actual document, including native inputs and file selection,
      // only inside this authorized window. Never serialize forms to disk.
      let url
      try { url = new URL(href) } catch { return false }
      if (url.origin !== base || url.username || url.password ||
          !/^\/enterprise\/(?:workbench\/panes|business)\//u.test(url.pathname)) return false
    } else if (seat) {
      if (!seat.fixed || !panel.suspension || href !== 'dsh-app://app/') return false
    } else {
      if (projection.registrar || ['erpnext', 'trade-operations', 'trade-shipping', 'trade-tasks', 'quotations'].includes(panelScene(id)?.id)) return false
      if (mode === 'server' && !['console', 'accounts', 'permissions', 'members', 'groups', 'server-operations'].includes(id)) return false
      if (mode === 'personal' && id === sourcePanel && route === originalPaneRoutes.sources) {
        clearSource()
        const location = sourcePreview(href, base)
        if (location) {
          lastSource = { location, timer: setTimeout(clearSource, 120000) }
          lastSource.timer.unref?.()
          return false // close this document and recheck record ownership on the next GET
        }
      }
      if (!route || !panelScene(id) || href.split('#')[0] !== new URL(route, base).href) return false
    }
    const entry = { href, frame: guest.mainFrame, scene: panelScene(id)?.id, seat, draft }
    panel.ready = false
    panel.parked = entry
    panel.bounds = null
    panel.readyGenerationNotified = undefined
    panel.view.setVisible(false)
    syncPanelFrames(panel, false)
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
    if (draft) return true // bounded by the finite set of projected business panels
    entry.timer = setTimeout(() => {
      if (warm.get(id) === entry) removeView(id)
    }, seat ? 300000 : 120000)
    entry.timer.unref?.()
    const sameKind = [...warm.entries()].filter(([, e]) => !e.draft && Boolean(e.seat) === Boolean(seat))
    if (sameKind.length > (seat ? 5 : 6)) removeView(sameKind[0][0])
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
      if (!allowed && (entry.draft || policyPaused) && stillCurrent() && sameDocument()) {
        panel.loading = false
        if (!policyPaused) contents.send('enterprise-dsh:panel-unavailable', id, generation)
        return
      }
      if (!allowed || !valid) throw new Error('Suspended scope unavailable')
      if (!sameDocument() || (entry.seat && !panel.suspension.resume())) throw new Error('Document changed')
      forgetWarm(id)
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
        if (mode === 'personal') void guest.executeJavaScript(entry.draft
          ? "window.dispatchEvent(new CustomEvent('tradeloom:resume',{detail:{preserveEdits:true}}))"
          : "window.dispatchEvent(new Event('tradeloom:resume'))").catch(() => {})
      }
    } catch {
      if (!current()) return
      removeView(id)
      if (entry.seat) notifyAssistantPlacement(id)
      // Placement disables pop-out. The generation-specific failure also
      // lets Refresh place a fresh guest instead of polling a removed one.
      contents.send('enterprise-dsh:panel-unavailable', id, generation)
    }
  }
  function removeView(id, { reason } = {}) {
    if (id === sourcePanel && reason !== 'scene-change') clearSource()
    const panel = panels.get(id)
    if (id === workflowPanel) rememberWorkflowChoice(panel, reason)
    if (!panel) return
    if (reason === 'scene-change') {
      if (panel.dotActive) {
        panel.bounds = null
        placeView(panel)
        return
      }
      // A shared assistant can be an inactive tab in the next scene. Its
      // second removal must not destroy the original suspended guest. Keep
      // the original expiry and run the full checks when it becomes visible.
      if (panel.parked && warm.get(id) === panel.parked) {
        panel.bounds = null
        panel.loading = false
        panel.assistantClaim?.offerIfParked()
        return
      }
      if (park(id, panel)) {
        panel.assistantClaim?.offerIfParked()
        return
      }
    }
    forgetWarm(id)
    panels.delete(id)
    if (id === workflowPanel) syncPlanReturn()
    panel.delivery = undefined
    panel.stopWaiting?.()
    closeNodeEditor(panel)
    const assistantWindow = panel.assistantWindow
    panel.assistantWindow = undefined
    if (assistantWindow && !assistantWindow.isDestroyed()) {
      assistantWindow.contentView.removeChildView(panel.view)
      assistantWindow.destroy()
    }
    // Reclaim the seat's single grace timer here so repeated deliveries
    // never retain per-delivery callbacks on its long-lived abort signal.
    clearTimeout(panel.dotTimer)
    clearTimeout(panel.initialLoadDeadline)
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
  function pauseForPolicy(paused) {
    if (policyPaused === paused || !stillCurrent()) return
    policyPaused = paused
    clearTimeout(retryPolicy)
    if (paused) {
      clearWorkflowChoice()
      const workflow = panels.get(workflowPanel)
      if (workflow) workflow.pendingWorkflowTab = workflow.workflowChoice = undefined
      pendingWorkflowReturn?.cancel()
      // Keep unsaved documents in this process only. Native child views paint
      // above the renderer, so a warning in the shell alone is not a lock.
      clearDragPreview()
      memory?.close()
      closeAccount()
      resetNativeEditTarget()
    }
    for (const [id, panel] of panels) {
      if (!panel.view || panel.view.webContents.isDestroyed()) continue
      if (paused) {
        panel.view.setVisible(false)
        syncPanelFrames(panel, false)
        panel.syncNodeEditorVisibility?.(true)
        panel.onSitemapDeliveryVisibility?.(false)
      } else if (panel.assistantWindow || (workflowWindow && id === workflowPanel)) {
        panel.view.setVisible(Boolean(panel.ready && !panel.parked))
      } else if (panel.parked && panel.bounds && !panel.loading && activePanel(id)) {
        void resume(id, panel)
      } else {
        placeView(panel)
        notifyPanelReady(id, panel)
      }
    }
    contents.send('enterprise-dsh:connection-paused', paused)
    if (paused) {
      const retry = async () => {
        if (!stillCurrent() || !policyPaused) return
        await authorize()
        if (stillCurrent() && policyPaused) retryPolicy = setTimeout(retry, 5000)
      }
      retryPolicy = setTimeout(retry, 3000)
    }
  }

  async function authorize() {
    if (!stillCurrent()) return false
    if (!policyCheck) {
      policyCheck = readPolicy(session, base, mode, lifecycle.signal, requireOwner, sceneId === undefined)
        .then(next => next?.revision === projection.revision
          && next.owner === projection.owner
          && next.registrar === projection.registrar
          && next.erpnextStatus === projection.erpnextStatus
          && next.erpnextCenter === projection.erpnextCenter
          && JSON.stringify([...next.routes]) === JSON.stringify([...projection.routes])
          && JSON.stringify(next.scenes) === JSON.stringify(projection.scenes)
          && JSON.stringify([...next.assistantSeats]) === JSON.stringify([...projection.assistantSeats]),
          error => error instanceof PolicyUnavailable ? null : false)
        .finally(() => { policyCheck = null })
    }
    const valid = await policyCheck
    // Never authorize from stale policy. Keep the shell for a retry only on
    // confirmed temporary outages, including the periodic background check.
    if (valid === null) {
      pauseForPolicy(true)
      return false
    }
    if (!valid) closeFor('authorization-changed')
    else pauseForPolicy(false)
    return valid && stillCurrent()
  }
  // A tray restore is a new exposure of business data, not a new login.
  win.recheckBeforeRestore = authorize
  const recheck = setInterval(() => { void authorize() }, 15000)
  recheck.unref()
  win.once('closed', () => {
    clearDragPreview()
    lifecycle.abort()
    pendingWorkflowReviews.clear()
    clearInterval(recheck)
    clearTimeout(retryPolicy)
    panelThemeState.listeners.delete(refreshPanelThemes)
    panelThemeState.appearanceListeners?.delete(syncDetachedAppearance)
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
    if (activeScene !== id) pendingWorkflowReturn?.cancel()
    if (activeScene !== id) clearDragPreview()
    // The shell announces a scene change before disposing the old panels.
    // A cold GET or role mount finishing before removal must not reveal stale bounds.
    if (activeScene && activeScene !== id) {
      for (const [key, panel] of panels) {
        const readyRole = panel.ready && assistants.has(key)
        if ((!panel.loading && !readyRole) || panel.parked || panel.assistantWindow || panel.dotActive
            || (key === workflowPanel && workflowWindow) || !activePanel(key)
            || (assistants.has(key) && activeSeat(key, id))) continue
        // Suspend the old role before it can handle late keyboard input.
        // The renderer's subsequent removal already tolerates a parked guest.
        if (readyRole) {
          removeView(key, { reason: 'scene-change' })
          continue
        }
        panel.bounds = null
        placeView(panel)
      }
    }
    activeScene = id
    syncPlanReturn()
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
      if (!startupPresentation) {
        if (erpNextWindow.isMinimized()) erpNextWindow.restore()
        erpNextWindow.focus()
      }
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
          showPanelWindow(child)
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
    const pinned = action && typeof action === 'object' && !Array.isArray(action)
      && Object.keys(action).length === 2 && Object.hasOwn(action, 'jobId') && Object.hasOwn(action, 'copy')
      && typeof action.jobId === 'string'
      && /^[a-f0-9]{32}$/.test(action.jobId) && ['local', 'offline'].includes(action.copy)
    if (!databaseBackupAvailable || !(pinned || ['status', 'start', 'verify'].includes(action)) || !isCurrent()) {
      return { ok: false, code: 'denied' }
    }
    try {
      const result = await databaseBackup(action, authorizeBackup)
      return await authorizeBackup() ? result : { ok: false, code: 'denied' }
    } catch {
      return { ok: false, code: 'failed' }
    }
  })
  // Only the primary Local Owner tray owns the local service stop sequence.
  const ownerQuit = Boolean(ownerTray && requireOwner && projection.owner && typeof onEditionSwitch === 'function'
    && mode === 'personal' && sceneId === undefined && !startupPresentation)
  let confirmingQuit = false
  contents.ipc.handle('enterprise-dsh:scenes', event => localSender(event) ? {
    mode, scenes: projection.scenes, routes: [...projection.routes.keys()], assistantSeats: [...assistants.values()].map(seat =>
      sharedProduct && seat.id === 'customers/native-chat' ? { ...seat, sharedSurfaceId: productAssistant } : seat),
    registrar: projection.registrar, owner: projection.owner,
    nativeAccount: accountAvailable(),
    workbenchMemory: Boolean(memory && memoryAvailable()),
    pluginNavigation: accountPluginNavigation(),
    applicationMenus: mode === 'personal', ownerQuit,
    localOwnerEdition: typeof onEditionSwitch === 'function' && projection.owner,
    accountTheme: panelThemeState.accountManaged === true,
    accountThemeOwner: accountAvailable(),
    initialAccountTheme: panelThemeState.accountDisplay,
    workflowPopout: canDetachWorkflow,
    erpnextStatus: canOpenErpNext,
    erpnextCenter,
    serverConnection: clientEndpointAvailable,
    databaseBackup: databaseBackupAvailable,
    personalConnection: mode === 'personal' && typeof openPersonalConnection === 'function',
    localFileScenes: localFiles ? localFiles.sceneIds : [],
    untouchedLocalFileScenes: localFiles?.untouchedSceneIds ?? [],
    businessFilePanels: [...projection.routes].filter(([, route]) => route === originalPaneRoutes.files).map(([id]) => id),
  } : null)
  contents.ipc.handle('enterprise-dsh:personal-connection', event => {
    if (!localSender(event) || mode !== 'personal' || typeof openPersonalConnection !== 'function') return false
    return openPersonalConnection()
  })
  const canEditLocalProvider = requireOwner && projection.owner && mode === 'personal' && sceneId === undefined
    && typeof editLocalProvider === 'function'
  if (canEditLocalProvider) {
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
        BrowserWindow, WebContentsView, parent: win, origin: base, session, mode, sceneId: id, requireOwner, startupPresentation,
        nativeAssistant, sessionFromPartition, providerWindows, openPersonalConnection, localFilePlatform, panelThemeState, workflowFolderPath, assistantWindows,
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
      if (!startupPresentation) child.focus()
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
    if (!localSender(event) || mode !== 'personal' || !['application', 'edit', 'quit'].includes(name)
        || typeof sourceEditor !== 'boolean' || ![x, y].every(value => Number.isFinite(value) && value >= 0)) return false
    if (name === 'quit' && (!ownerQuit || sourceEditor || confirmingQuit || ownerTray.isQuitting())) return false
    const area = win.getContentBounds()
    if (x >= area.width || y >= area.height || accountVisible) return false
    const scene = activeScene
    const revision = editRevision
    const target = !sourceEditor && currentEditGuest(editGuest) ? editGuest : undefined
    const current = () => localSender(event) && scene === activeScene && !accountVisible && win.isFocused()
    const authorizedAction = async () => current() && await authorize() && current()
    if (!await authorizedAction()) return false
    const { Menu, dialog, app } = require('electron')
    const confirmOwnerExit = async () => {
      if (!ownerQuit || confirmingQuit || ownerTray.isQuitting()) return false
      confirmingQuit = true
      try {
        const { response } = await dialog.showMessageBox(win, {
          type: 'question', title: '退出织贸', message: '确认退出织贸？',
          detail: '退出将同时停止本机服务。请先保存正在编辑的内容。',
          buttons: ['取消', '确认退出'], defaultId: 0, cancelId: 0, noLink: true, signal: lifecycle.signal,
        })
        if (response !== 1) return true
        if (!await authorizedAction() || ownerTray.isQuitting()) return false
        await requestDesktopQuit(app)
        return true
      } catch { return false }
      finally { confirmingQuit = false }
    }
    if (name === 'quit') return confirmOwnerExit()
    const about = { label: '关于织贸', async click() {
      if (await authorizedAction()) await dialog.showMessageBox(win, {
        type: 'info', title: '关于织贸', message: '织贸企业客户端', detail: '版本 ' + app.getVersion(),
      }).catch(() => {})
    } }
    const items = name === 'application' ? [about, { type: 'separator' }, { label: ownerQuit ? '退出织贸…' : '退出织贸', async click() {
      if (!await authorizedAction()) return
      if (ownerQuit) return confirmOwnerExit()
      await requestDesktopQuit(app)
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

  // A visible shell does not guarantee that its native child documents are
  // producing frames. Apply this after reveal, also on a retained tab's return.
  function syncPanelFrames(panel, visible, resume = false) {
    const guest = panel.view?.webContents
    if (!guest || guest.isDestroyed()) return
    const throttle = !visible || win.isVisible?.() === false || win.isMinimized?.() === true
    // A hidden guest may receive neither blur nor the release of a held key.
    // Parking already resets the keys as part of suspension.
    if (throttle && !panel.parked) panel.resetShortcutKeys?.()
    // Electron 45 keeps the JS flag across navigation but the new render
    // widget can stop producing frames until the setter runs on that widget.
    if (resume || guest.backgroundThrottling !== throttle) guest.backgroundThrottling = throttle
  }

  function syncWorkbenchFrames() {
    if (!stillCurrent() || contents.isDestroyed()) return
    const hidden = win.isVisible?.() === false || win.isMinimized?.() === true
    if (contents.backgroundThrottling !== hidden) contents.backgroundThrottling = hidden
    if (hidden && account?.idlePreparation && !account.requested) closeAccount()
    const overlay = account?.view?.webContents
    if (overlay && !overlay.isDestroyed()) overlay.backgroundThrottling = hidden || !accountVisible
    if (hidden) {
      for (const [id, panel] of panels) {
        if (!panel.assistantWindow && !(workflowWindow && id === workflowPanel)) syncPanelFrames(panel, false)
      }
      return
    }
    contents.invalidate?.()
    if (accountVisible) {
      const current = account?.view?.webContents
      if (current && !current.isDestroyed()) current.invalidate?.()
      return
    }
    for (const [id, panel] of panels) {
      if ((!panel.ready && !panel.preparingCanvas) || !panel.bounds || panel.parked || panel.assistantWindow || !panel.view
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
    if (policyPaused) {
      panel.view.setVisible(false)
      panel.syncNodeEditorVisibility?.(true)
      return
    }
    const detachedCanvas = workflowWindow && panels.get(workflowPanel) === panel
    panel.syncNodeEditorVisibility?.(accountVisible || (!panel.bounds && !detachedCanvas))
    if (panel.assistantWindow || (workflowWindow && panels.get(workflowPanel) === panel)) return
    if (panel.bounds) panel.view.setBounds(panel.bounds)
    const visible = !panel.parked && !accountVisible && Boolean(panel.bounds) && Boolean(panel.ready)
    const reveal = visible && panel.view.getVisible?.() === false
    panel.view.setVisible(visible)
    // The shell still owns the loading message. Prepare the new widget while
    // hidden, never its visibility or its ready signal, until loadURL succeeds.
    const preparing = panel.preparingCanvas && panel.bounds && !accountVisible
      && !panel.parked && activePanel(workflowPanel)
    syncPanelFrames(panel, visible || preparing, reveal && panels.get(workflowPanel) === panel)
    if (reveal) panel.view.webContents.invalidate?.()
    panel.onSitemapDeliveryVisibility?.(visible)
  }

  function notifyPanelReady(id, panel) {
    if (policyPaused) return
    const generation = panel.surfaceGeneration
    const visible = !accountVisible && Boolean(panel.bounds) && panel.ready
      && !panel.assistantWindow && !(workflowWindow && panels.get(workflowPanel) === panel)
    if (id === workflowPanel && visible) pendingWorkflowReturn?.deliver?.()
    if (!projection.routes.has(id) || id.endsWith('/preview')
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
    if (panel?.waitingFor) return panel.waitingFor
    if (panel?.blockedBy?.assistantWindow) return 'owned-elsewhere'
    if (panel?.blockedBy?.dotActive && !panel.blockedBy.bounds) return 'scheduled-wait'
    if (panel?.reconnecting && panel.loading) return 'reconnecting'
    return 'unavailable'
  }

  function createPanelWindow(title) {
    const width = 1040, height = 760, minWidth = 600, minHeight = 420
    let placement = { center: true }
    if (startupPresentation) {
      // If the assigned screen disappeared, leave the live view in the dock.
      try { placement = startupPresentation.options(width, height, minWidth, minHeight) }
      catch { return null }
    }
    return new BrowserWindow({
      title, width, height, minWidth, minHeight, ...placement,
      show: false, autoHideMenuBar: true,
      webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true },
    })
  }

  function showPanelWindow(child, assistant) {
    if (startupPresentation) {
      if (!child.isMinimized()) startupPresentation.show(child)
      return
    }
    if (child.isMinimized()) child.restore()
    child.show()
    child.focus()
    assistant?.view.webContents.focus()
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
      if (!startupPresentation && panel.bounds && !accountVisible) setImmediate(() => {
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
      showPanelWindow(panel.blockedBy.assistantWindow, panel.blockedBy)
      return 'owned-elsewhere'
    }
    if (!panel?.ready || panel.view.webContents.isDestroyed()) return null
    if (panel.assistantWindow) {
      if (action === 'return') returnAssistant(id, panel, panel.assistantWindow)
      else showPanelWindow(panel.assistantWindow, panel)
      return assistantPlacement(panels.get(id))
    }
    if (action !== 'open' || !panel.bounds || accountVisible || panel.view.webContents.getURL() !== 'dsh-app://app/') return null
    const child = createPanelWindow('织贸助手 · ' + assistants.get(id).label)
    if (!child) return null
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
    for (const name of ['hide', 'minimize']) child.on(name, () => {
      if (panel.assistantWindow === child) panel.resetShortcutKeys?.()
    })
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
      syncPanelFrames(panel, false) // The detached window now owns visibility.
      showPanelWindow(child, panel)
      panel.notifyLayout()
      notifyAssistantPlacement(id, panel)
      return 'popped-out'
    } catch {
      returnAssistant(id, panel, child)
      return null
    }
  })

  function notifyWorkflowPlacement() {
    syncPlanReturn()
    if (stillCurrent()) contents.send('enterprise-dsh:workflow-placement', Boolean(workflowWindow))
  }

  function returnWorkflowToDock(panel, child, closeWindow = true) {
    if (!stillCurrent() || workflowWindow !== child || panels.get(workflowPanel) !== panel) return
    if (!child.isDestroyed()) child.contentView.removeChildView(panel.view)
    win.contentView.addChildView(panel.view)
    workflowWindow = undefined
    panel.workflowMoved?.(child, win)
    placeView(panel)
    notifyPanelReady(workflowPanel, panel)
    if (closeWindow && !child.isDestroyed()) child.destroy()
    notifyWorkflowPlacement()
    if (!startupPresentation && panel.bounds && !accountVisible) {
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
      showPanelWindow(child)
      return true
    }
    if (action !== 'open' || !panel.bounds || accountVisible) return null
    const canvas = new URL(panel.view.webContents.getURL())
    if (canvas.origin !== base || canvas.pathname !== originalPaneRoutes.workflowCanvas) return null
    const child = createPanelWindow('织贸工作台 · 工作流画布')
    if (!child) return null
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
      panel.workflowMoved?.(win, child)
      fill()
      panel.view.setVisible(true)
      syncPanelFrames(panel, false)
      showPanelWindow(child)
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
    if (visible) pendingWorkflowReturn?.cancel()
    if (visible) clearDragPreview()
    accountVisible = visible
    for (const panel of panels.values()) placeView(panel)
    if (account?.view && !win.isDestroyed()) {
      if (visible) {
        win.contentView.addChildView(account.view)
        account.view.setBounds(accountBounds())
      }
      const present = visible && !policyPaused
      account.view.setVisible(present)
      // The initial hidden load may have replaced the render widget without
      // changing its JS throttle flag. Wake the mounted page on presentation.
      syncPanelFrames(account, present, present)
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
    clearTimeout(closed.expireUnused)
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

  function canPrepareIdleAccount() {
    return requireOwner && mode === 'personal' && stillCurrent() && !policyPaused && accountAvailable()
      && win.isVisible() && !win.isMinimized() && require('node:os').freemem() >= 3 * 1024 ** 3
      && !assistantWindows.size && ![...panels.values()].some(panel => panel.assistantSeat)
  }

  function expirePreparation(candidate) {
    // Idle preparation is expensive. Reuse it while the owner can benefit, without
    // a sliding deadline or an automatic restart. Hover keeps its original lifetime.
    const idle = candidate.idlePreparation
    const deadline = performance.now() + (idle ? 300000 : 90000)
    function check() {
      if (account !== candidate || candidate.requested) return
      const remaining = deadline - performance.now()
      if (remaining <= 0 || (idle && !canPrepareIdleAccount())) return closeAccount()
      candidate.expireUnused = setTimeout(check, idle ? Math.min(remaining, 30000) : remaining)
      candidate.expireUnused.unref?.()
    }
    check()
  }

  async function selectAccount(event, action, preparation) {
    const prepareOnly = Boolean(preparation)
    const idlePreparation = preparation === 'idle'
    if (idlePreparation && !canPrepareIdleAccount()) return false
    if (prepareOnly && (account || accountVisible || !projection.owner)) return false
    if (!localSender(event) || !accountAvailable()) return false
    if (accountVisible && !action && !prepareOnly) {
      showAccount(false)
      return true
    }
    let openingCheck
    if (!account || account.theme?.needsReattach()) {
      const cold = !account && !policyCheck && !policyPaused
      const check = authorize()
      if (!await check || !localSender(event) || !accountAvailable()) return false
      if (cold) openingCheck = check
      if (prepareOnly && (account || (idlePreparation && !canPrepareIdleAccount()))) return false
      if (account?.theme?.needsReattach()) closeAccount()
    }
    if (!account) {
      const pending = Promise.withResolvers()
      const candidate = { signal: new AbortController(), finish: pending.resolve, ready: pending.promise, idlePreparation }
      account = candidate
      const current = () => stillCurrent() && account === candidate && accountAvailable()
      // Account.open asks for policy synchronously before its first scope read.
      // Share only this action's fresh admission, never a joined or resumed check.
      const authorizeScope = () => {
        const check = openingCheck
        openingCheck = undefined
        return check && !policyCheck && !policyPaused && current() ? check : authorize()
      }
      void attachAssistantGuest({
        brandStyle,
        WebContentsView, sessionFromPartition, nativeAssistant: nativeAccount, account: true, accountSettings: mode === 'personal',
        accountPluginNavigation: accountPluginNavigation(),
        signal: candidate.signal.signal, current, authorize, bounds: accountBounds,
        binding: { generation: ++accountGeneration, policyRevision: projection.revision, authorize: authorizeScope },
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
          // A hide or minimize may have preceded attachment. Keep foreground startup unchanged.
          syncPanelFrames(candidate, !policyPaused)
          win.contentView.addChildView(view)
          view.setBounds(accountBounds())
        },
      }).catch(() => { if (account === candidate) closeAccount() })
      openingCheck = undefined // Even a one-microtask deferral must recheck.
    }
    const activeAccount = account
    if (!prepareOnly) {
      activeAccount.requested = true
      clearTimeout(activeAccount.expireUnused)
    }
    if (!await activeAccount.ready) return false
    if (prepareOnly) {
      if (account === activeAccount && !activeAccount.requested) {
        const wc = activeAccount.view?.webContents
        if (wc && !wc.isDestroyed()) wc.backgroundThrottling = true
        expirePreparation(activeAccount)
      }
      return true
    }
    if (activeAccount.initialTheme) await activeAccount.initialTheme
    if (!await (activeAccount.theme?.verify ? activeAccount.theme.verify() : authorize()) || !localSender(event)
        || policyPaused || !accountAvailable() || account !== activeAccount) return false
    const switched = !accountVisible
    if (switched) showAccount(true)
    if (!action) return true
    const overlayRequest = accountOverlayRequest
    const opened = await activeAccount[action]?.() === true
    if (!opened && switched && account === activeAccount && accountVisible
        && overlayRequest === accountOverlayRequest) showAccount(false)
    return opened
  }
  contents.ipc.on('enterprise-dsh:prepare-account', (event, idle) => {
    if (policyPaused) return
    void selectAccount(event, null, idle ? 'idle' : 'hover').catch(() => {})
  })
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

  // One viewer per recipient. Only the latest selection can reveal a completed load.
  async function loadDeliveryPreview(id, panel, authorized) {
    const viewer = panel.view.webContents
    const current = () => stillCurrent() && panels.get(id) === panel
      && panel.view.webContents === viewer && !viewer.isDestroyed()
    panel.loading = true
    panel.ready = false
    placeView(panel)
    try {
      while (current()) {
        const request = panel.delivery
        if (request !== authorized && !await authorize()) return
        if (!current() || policyPaused) return
        if (request !== panel.delivery) continue
        if (!request.current()) return
        try {
          await viewer.loadURL(request.target)
        } catch (error) {
          if (request !== panel.delivery) continue
          if (authorized && current() && request.current()) throw error
          // On reuse, keep the selection prompt visible. A new click retries in this guest.
          return
        }
        if (request !== panel.delivery) continue
        if (current() && request.current()) {
          panel.ready = true
          placeView(panel)
        }
        return
      }
    } finally {
      panel.delivery = undefined
      panel.loading = false
    }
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

  // Credentials are never scripted. Send only the validated palette as CSS,
  // restricted to this server pane, without reading or modifying its fields.
  const credentialStyles = new WeakMap()
  async function paintCredentials(guest) {
    const colors = panelThemeState.variables
    const scheme = panelThemeState.colorScheme === 'dark' ? 'dark' : 'light'
    const vars = { bg: 'canvas', panel: 'panel', hover: 'header', border: 'border',
      text: 'text', dim: 'muted', accent: 'accent', soft: 'accentSoft' }
    const css = Object.entries(vars).map(([key, name]) => {
      const value = colors['--wb-theme-' + name]
      return /^#[0-9a-f]{6}$/i.test(value) ? '--' + key + ':' + value : ''
    }).join(';')
    const previous = credentialStyles.get(guest)
    const state = { key: previous?.key }
    credentialStyles.set(guest, state)
    try {
      const key = await guest.insertCSS('html:root{color-scheme:' + scheme + ';' + css + '}')
      if (guest.isDestroyed()) return
      if (credentialStyles.get(guest) !== state) return await guest.removeInsertedCSS(key)
      state.key = key
      if (previous?.key && previous.key !== key) await guest.removeInsertedCSS(previous.key)
    } catch { /* A navigation may have already discarded the stylesheet. */ }
  }

  function applyPanelTheme(id, guest, exactURL) {
    const route = projection.routes.get(id)
    if (typeof route !== 'string' || guest.isDestroyed()) return
    const current = new URL(guest.getURL() || 'about:blank')
    if (route === originalPaneRoutes.credentials) {
      if (mode === 'server' && id === 'credentials' && current.href === base + route
          && typeof guest.insertCSS === 'function') return paintCredentials(guest)
      return
    }
    const pathname = current.pathname
    const marketTrialEventsPage = mode === 'personal' && ownerMarketTrialEventsPath.test(pathname)
      && !current.hash && (!current.search || /^\?page=(?:[1-9][0-9]{0,3}|10000)$/.test(current.search))
    // These two business pages already provide their own order and ERP return links.
    const erpBridge = mode === 'personal' && (pathname === '/enterprise/workbench/panes/erp/'
      || pathname === '/enterprise/workbench/panes/erp/inbound/')
    const knownPage = erpBridge || themedPanePaths.has(pathname) || (mode === 'server'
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
    const returnPath = !erpBridge && pathname !== route && !exactURL && route.startsWith('/enterprise/') ? route : ''
    const label = route === originalPaneRoutes.overview ? '返回工作总览'
      : route === '/enterprise/console/panes/overview/' ? '返回服务总览' : '返回本面板首页'
    return guest.executeJavaScript(`
      if (location.origin === ${JSON.stringify(base)}
          && location.pathname === ${JSON.stringify(pathname)}
          && (${JSON.stringify(exactURL || '')} === '' || location.href === ${JSON.stringify(exactURL || '')})
          && document.contentType === 'text/html') {
        document.documentElement.dataset.tradeloomDesktop = '1'
        document.documentElement.dataset.colorScheme = ${JSON.stringify(panelThemeState.colorScheme)}
        for (const [key, value] of Object.entries(${JSON.stringify(panelThemeState.variables)})) {
          document.documentElement.style.setProperty(key, value)
        }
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
          try {
            const sheet = new CSSStyleSheet()
            sheet.replaceSync(${JSON.stringify(desktopPanelStyle)})
            document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet]
            document.documentElement.dataset.tradeloomTypeset = '1'
          } catch { /* Keep page colors and retry typography on the next refresh. */ }
        }
      }
    `).catch(() => {})
  }

  // The shell around each business view has its own title bar, tabs and
  // animation state. Send only the preferences that changed, and replay
  // both when a detached scene finishes loading or reloads.
  panelThemeState.appearanceListeners ??= new Set()
  let sentScale, sentMotion
  function syncDetachedAppearance() {
    if (!stillCurrent() || contents.isDestroyed() || contents.mainFrame?.url !== localPage.href) return
    const { scale, motion } = panelThemeState
    const delta = {}
    if (scale !== sentScale && [0.9, 1, 1.1].includes(scale)) delta.scale = scale
    if (motion !== sentMotion && typeof motion === 'boolean') delta.motion = motion
    if (!Object.keys(delta).length) return
    contents.send('enterprise-dsh:panel-appearance', delta)
    sentScale = scale
    sentMotion = motion
  }
  if (sceneId !== undefined) {
    contents.ipc.on('enterprise-dsh:watch-panel-appearance', event => {
      if (!localSender(event)) return
      panelThemeState.appearanceListeners.add(syncDetachedAppearance)
      sentScale = sentMotion = undefined
      syncDetachedAppearance()
    })
  } else {
    contents.ipc.on('enterprise-dsh:motion', (event, enabled) => {
      if (!localSender(event) || typeof enabled !== 'boolean' || enabled === panelThemeState.motion) return
      panelThemeState.motion = enabled
      for (const sync of panelThemeState.appearanceListeners) sync()
    })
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
    const { colorScheme, palette } = presentation
    // Only the main Workbench offers size controls. An independent scene
    // may load an older local value while publishing its appearance.
    const scale = sceneId === undefined ? presentation.scale : panelThemeState.scale ?? presentation.scale
    const snapshot = panelThemeState.accountDisplay
    // Account owns the light/dark choice. The Workbench supplies its own
    // matching colors for business panes, even when Account is preloaded.
    if (snapshot?.colorScheme && snapshot.colorScheme !== colorScheme) return
    if (panelThemeState.scale !== scale) {
      panelThemeState.scale = scale
      for (const sync of panelThemeState.appearanceListeners) sync()
    }
    updatePanelTheme(colorScheme, palette, scale, snapshot?.preference ?? preference ?? colorScheme)
  })

  function closeNodeEditor(panel) {
    panel?.cancelNodeEditor?.()
  }

  function nodeEditorPlacement(panel) {
    const owner = workflowWindow || win
    const valid = r => r && [r.x, r.y, r.width, r.height].every(Number.isSafeInteger)
      && r.width > 0 && r.height > 0
    const intersect = (a, b) => {
      const x = Math.max(a.x, b.x), y = Math.max(a.y, b.y)
      return { x, y, width: Math.min(a.x + a.width, b.x + b.width) - x,
        height: Math.min(a.y + a.height, b.y + b.height) - y }
    }
    try {
      if (owner.isDestroyed?.() || owner.isMinimized?.() || owner.isVisible?.() === false
          || !panel.view || panel.view.getVisible?.() === false) return null
      // A detached canvas belongs to its own window. Native view coordinates
      // are relative to the content area; all rectangles here are in DIP.
      const client = owner.getContentBounds()
      if (!valid(client)) return null
      const relative = panel.view.getBounds ? panel.view.getBounds()
        : workflowWindow ? { ...client, x: 0, y: 0 } : panel.bounds
      if (!valid(relative)) return null
      const pane = intersect(client, { ...relative, x: client.x + relative.x, y: client.y + relative.y })
      if (!valid(pane)) return null
      const work = require('electron').screen.getDisplayMatching(pane).workArea
      if (!valid(work) || work.width < 280 || work.height < 220) return null
      const visible = intersect(pane, work)
      if (!valid(visible)) return null
      const room = intersect(client, work)
      const width = Math.max(280, Math.min(370, visible.width))
      const height = Math.max(220, Math.min(270, visible.height))
      // If the pane is smaller than the editor minimum, stay inside the
      // visible owner where possible and otherwise clamp to the work area.
      const center = (pos, size, length) => {
        const limit = room[size] >= length ? room : work
        const start = visible[pos] + Math.floor((visible[size] - length) / 2)
        return Math.max(limit[pos], Math.min(start, limit[pos] + limit[size] - length))
      }
      return { width, height, x: center('x', 'width', width), y: center('y', 'height', height) }
    } catch { return null }
  }

  async function mountPanel(id, panel, route) {
    const initialDelivery = panel.delivery
    const openingBounds = id === workflowPanel ? panel.bounds : null
    panel.loading = true
    // Only showAccess can set this, after checking the sender, target and
    // numeric ID. Capture before authorization so a later request cannot
    // inherit this check.
    const requestedAccess = mode === 'server' && (id === 'groups' || id === 'permissions')
      ? panel.nextPermission : undefined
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
      } : tracksEdits(id) ? { preload: path.join(__dirname, 'draft-preload.cjs') } : {}),
    } })
    panel.view = view
    trackEditGuest(id, panel, view)
    const guest = view.webContents
    // Initial placement is handled below. Follow later main-frame commits
    // without navigating again, replaying a form or revealing a parked view.
    const currentSurface = () => stillCurrent() && panels.get(id) === panel && panel.view === view
      && panel.ready && panel.bounds && !panel.parked && !policyPaused && !accountVisible
      && activePanel(id) && !(workflowWindow && id === workflowPanel) && !guest.isDestroyed()
    guest.on('did-navigate', () => {
      if (currentSurface()) syncPanelFrames(panel, true, true)
    })
    // An anchor such as #funds can open a disclosure and scroll without a
    // document commit. Resume this surface in place, keeping unsaved inputs.
    if (route && id !== workflowPanel) {
      guest.on('did-navigate-in-page', (_event, url, isMainFrame) => {
        if (isMainFrame !== true || !currentSurface() || win.isVisible?.() === false
            || win.isMinimized?.() === true || view.getVisible?.() === false
            || typeof url !== 'string' || !url.startsWith(base + '/enterprise/')
            || !url.includes('#') || guest.getURL() !== url) return
        syncPanelFrames(panel, true, true)
        guest.invalidate?.()
      })
    }
    if (tracksEdits(id)) {
      guest.ipc?.on('tradeloom:document-edited', event => {
        if (event.senderFrame === guest.mainFrame && panels.get(id) === panel && !panel.parked) panel.edited = true
      })
      guest.on('did-navigate', () => { panel.edited = false })
    }
    const canEditNode = () => id === workflowPanel && route === originalPaneRoutes.workflowCanvas
      && projection.routes.get(id) === route && panels.get(id) === panel && panel.ready
      && activeScene === workflowScene && !accountVisible && Boolean(panel.bounds || workflowWindow)
    let navigation = 0
    const mainNavigation = (details, _url, _sameDocument, mainFrame) =>
      details?.isMainFrame === true || mainFrame === true
    if (canStartWorkflow || canBindFolder) {
      guest.on('did-start-navigation', (...args) => { if (mainNavigation(...args)) navigation++ })
      // A URL alone is not intent. Bind the isolated preload signal to the
      // very next successful main-frame navigation, never a plan or redirect.
      guest.ipc?.on?.('enterprise-dsh:workflow-tab-choice', (event, query) => {
        panel.pendingWorkflowTab = undefined
        if (!canRecallWorkflow() || !currentSurface() || !canEditNode() || event.sender !== guest
            || event.senderFrame !== guest.mainFrame || typeof query !== 'string' || !canvasQuery.test(query)) return
        const root = base + route
        const source = guest.getURL()
        if (source !== event.senderFrame?.url || source === root + query || !(source === root
            || (source.startsWith(root) && canvasQuery.test(source.slice(root.length))))) return
        panel.pendingWorkflowTab = { href: root + query, generation: navigation + 1, until: Date.now() + 10000 }
      })
      guest.on('did-navigate', (_event, url, status) => {
        const tab = panel.pendingWorkflowTab
        panel.pendingWorkflowTab = panel.workflowChoice = undefined
        if (!tab || tab.generation !== navigation || tab.until <= Date.now() || status !== 200
            || url !== tab.href || guest.getURL() !== url || !canRecallWorkflow()) return
        if (tab.restoring) {
          // The initial GET commits while the guest is still hidden. This choice
          // cannot be used on departure until the panel finishes loading.
          if (!panel.ready && panel.loading && panels.get(id) === panel && panel.view === view
              && panel.bounds && !panel.parked && activePanel(id)) {
            panel.workflowChoice = { href: url, until: tab.until }
          }
        } else if (currentSurface()) panel.workflowChoice = { href: url }
      })
      const forgetTab = () => { panel.pendingWorkflowTab = panel.workflowChoice = undefined }
      guest.on('did-navigate-in-page', (_event, _url, main) => { if (main) forgetTab() })
      guest.on('did-fail-load', (_event, _code, _description, _url, main) => { if (main) forgetTab() })
      guest.on('will-redirect', forgetTab)
    }
    if (canBindFolder) {
      guest.on('did-navigate-in-page', (...args) => { if (mainNavigation(...args)) navigation++ })
      // One-way handoff from the saved diagram to the trusted local shell.
      // Never relay local file names, paths, bytes or association state back.
      let fileRequest = 0
      let shown = false
      const forgetNode = () => {
        ++fileRequest
        if (shown && stillCurrent() && !contents.isDestroyed()) {
          contents.send('enterprise-dsh:workflow-node-file', workflowScene, null)
        }
        shown = false
      }
      guest.on('did-start-navigation', (...args) => { if (mainNavigation(...args)) forgetNode() })
      guest.once('destroyed', forgetNode)
      guest.ipc.on('enterprise-dsh:workflow-node-clear', event => {
        if (event.sender === guest && event.senderFrame === guest.mainFrame) forgetNode()
      })
      guest.ipc.handle('enterprise-dsh:workflow-node-file', async (event, selection, index) => {
        const source = event.senderFrame?.url
        const ticket = workflowTicketURL(source, base, route, selection)
        if (!ticket || !selection || source !== base + route + '?canvas=' + selection.id
            || !Number.isInteger(index) || index < 0 || index >= 40) return false
        const frame = event.senderFrame, generation = navigation, owner = workflowWindow || win
        const current = () => stillCurrent() && !policyPaused && !guest.isDestroyed()
          && event.sender === guest && guest.mainFrame === frame && frame.url === source && navigation === generation
          && canEditNode() && (workflowWindow || win) === owner && !owner.isDestroyed()
          && !owner.isMinimized() && owner.isVisible?.() !== false
        if (!current()) return false
        const request = ++fileRequest
        try {
          if (!await authorize() || !current() || request !== fileRequest) return false
          const response = await session.fetch(ticket, {
            cache: 'no-store', credentials: 'include', redirect: 'error',
            signal: AbortSignal.any([lifecycle.signal, AbortSignal.timeout(8000)]),
          })
          if (!response.ok || response.redirected || (response.url && response.url !== ticket)) return false
          const graph = await response.json()
          const node = graph?.nodes?.[index]
          if (!['input', 'output'].includes(node?.kind) || !workflowTicket(graph)
              || !current() || request !== fileRequest || !await authorize()
              || !current() || request !== fileRequest) return false
          shown = true
          contents.send('enterprise-dsh:workflow-node-file', workflowScene,
            { id: selection.id, revision: selection.revision, index, title: node.title })
          return true
        } catch { return false }
      })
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
      // One acknowledgement belongs to this exact document, graph revision
      // and center guest. A saved canvas or title on its own proves nothing.
      let receipt, checking
      // The same canvas view moves between windows. Only an acknowledged
      // receipt follows it. A round trip must not revive an in-flight check.
      panel.workflowMoved = (from, to) => {
        checking?.abort()
        startingWorkflow?.abort()
        receipt = receipt?.owner === from && panel.view === view && !guest.isDestroyed()
          && guest.mainFrame === receipt.frame && navigation === receipt.generation
          ? { ...receipt, owner: to } : undefined
      }
      function forgetReceipt() {
        receipt = undefined
        checking?.abort()
      }
      guest.on('did-start-navigation', (...args) => { if (mainNavigation(...args)) forgetReceipt() })
      guest.once('destroyed', forgetReceipt)
      guest.ipc.on('enterprise-dsh:workflow-receipt-clear', event => {
        if (event.sender === guest && event.senderFrame === guest.mainFrame) forgetReceipt()
      })
      guest.ipc.handle('enterprise-dsh:workflow-receipt', async (event, selection) => {
        const last = receipt
        if (!last || !selection || startingWorkflow || checking
            || selection.id !== last.id || selection.revision !== last.revision
            || !workflowTicketURL(event.senderFrame?.url, base, route, selection)) return 'unknown'
        const request = new AbortController()
        const signal = AbortSignal.any([request.signal, lifecycle.signal, AbortSignal.timeout(8000)])
        const current = () => !signal.aborted && !startingWorkflow && receipt === last && stillCurrent()
          && !guest.isDestroyed() && !policyPaused && (!nativeAccount || nativeAccount.ownsSession())
          && event.sender === guest && event.senderFrame === last.frame && guest.mainFrame === last.frame
          && last.frame.url === last.source && last.generation === navigation && canEditNode()
          && (workflowWindow || win) === last.owner && !last.owner.isDestroyed()
          && panels.get(workflowAssistant) === last.assistant && last.assistant.ready === true
        const inspect = async () => {
          if (!current() || !await authorize() || !current()) return 'unknown'
          const state = await last.inspect(current, signal)
          if (!current() || !await authorize() || !current()) return 'unknown'
          return ['reply', 'unfinished', 'mixed', 'stopped'].includes(state) ? state : 'unknown'
        }
        checking = request
        try {
          // The transport may ignore abort while waiting for the native child.
          // Release the UI even then. A late read cannot publish or clear a newer check.
          const aborted = new Promise(resolve => {
            if (signal.aborted) resolve('unknown')
            else signal.addEventListener('abort', () => resolve('unknown'), { once: true })
          })
          const state = await Promise.race([inspect(), aborted])
          return current() ? state : 'unknown'
        } catch {
          return 'unknown'
        } finally {
          checking = undefined
          request.abort()
        }
      })
      guest.ipc.handle('enterprise-dsh:workflow-start', async (event, selection, attempt) => {
        const frame = event.senderFrame
        const source = frame?.url
        const generation = navigation
        const owner = workflowWindow || win
        const request = new AbortController()
        const signal = AbortSignal.any([request.signal, lifecycle.signal])
        const current = () => !signal.aborted && stillCurrent() && !guest.isDestroyed()
          && !policyPaused && (!nativeAccount || nativeAccount.ownsSession())
          && event.sender === guest && guest.mainFrame === frame && frame.url === source && navigation === generation
          && canEditNode() && (workflowWindow || win) === owner && !owner.isDestroyed()
        const url = workflowTicketURL(source, base, route, selection)
        if (startingWorkflow || !url || !current()) return { status: 'denied' }
        checking?.abort()
        startingWorkflow = request
        const abort = () => request.abort()
        const onNavigation = (...args) => { if (mainNavigation(...args)) abort() }
        const readTicket = () => session.fetch(url, {
          method: 'GET', cache: 'no-store', credentials: 'include', redirect: 'error',
          signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]),
        })
        let handingOff = false, superseded = false
        const onChange = (change, id) => {
          if (change.sender !== guest || change.senderFrame !== frame
              || !Number.isSafeInteger(id) || id !== attempt) return
          // A save cannot recall a submitted prompt. It can still prevent a stale local copy.
          if (handingOff) superseded = true
          else abort()
        }
        const clear = 'enterprise-dsh:workflow-receipt-clear'
        guest.ipc.on(clear, onChange)
        guest.on('did-start-navigation', onNavigation)
        guest.once('destroyed', abort)
        owner.once('closed', abort)
        try {
          if (!await authorize() || !current()) return { status: 'denied' }
          const response = await readTicket()
          if (!response.ok || response.redirected || (response.url && response.url !== url) || !current()) {
            return { status: response.status === 409 ? 'stale' : 'denied' }
          }
          const text = workflowTicket(await response.json())
          if (!text || !current()) return { status: 'denied' }
          const assistant = panels.get(workflowAssistant)
          const handoff = assistant?.startWorkflow
          const reviewKey = selection && selection.id + ':' + selection.revision
          const repeat = !!reviewKey && pendingWorkflowReviews.has(reviewKey)
          if (!await previewWorkflowTicket({ BrowserWindow, owner, text, signal, repeat })) return { status: 'cancelled' }
          forgetReceipt()
          if (!current() || !await authorize() || !current()) return { status: 'denied' }
          // Electron session.fetch can omit the final URL even for direct GETs. Both reads must
          // come from the canvas session, reject redirects and return direct JSON for the same URL.
          const directJSON = reply => reply instanceof Response && reply.url === ''
            && reply.type === 'default' && reply.redirected === false
            && /^application\/json(?:\s*;|$)/i.test(reply.headers.get('content-type') || '')
          const verifiedDirectPair = check => process.type === 'browser' && !!process.versions.electron
            && guest.session === session && session.fetch === Object.getPrototypeOf(session).fetch
            && response.status === 200 && directJSON(response) && directJSON(check)
          // Re-read the reviewed revision, never the latest canvas or a replacement ticket.
          const verifyReviewed = async () => {
            try {
              const check = await readTicket()
              if (!current()) return { status: 'denied' }
              if (check.redirected || (check.url !== url && !verifiedDirectPair(check))) return { status: 'unverified' }
              if (check.status === 403) return { status: 'denied' }
              if (check.status !== 200 && check.status !== 409) return { status: 'unverified' }
              const data = await check.json()
              if (!current() || workflowTicketURL(frame.url, base, route, selection) !== url) return { status: 'denied' }
              if (check.status === 409) return { status: data?.error === 'stale' ? 'stale' : 'unverified' }
              const reviewed = check.ok && workflowTicket(data)
              if (!reviewed) return { status: 'unverified' }
              if (reviewed !== text) return { status: 'stale' }
            } catch {
              return { status: current() ? 'unverified' : 'denied' }
            }
          }
          if (selection) {
            const blocked = await verifyReviewed()
            if (blocked) return blocked
            if (!current()) return { status: 'denied' }
          }
          if (panels.get(workflowAssistant) !== assistant || assistant?.startWorkflow !== handoff) return { status: 'denied' }
          const ownsAssistant = () => !superseded && current() && panels.get(workflowAssistant) === assistant
            && assistant?.ready === true
          let refusal
          const onConflict = () => { refusal = 'conflict' }
          const onRejected = reason => { refusal = reason === 'denied' ? 'denied' : 'rejected' }
          try {
            let inspect
            const remember = reader => { inspect = reader }
            const sending = () => {
              // Navigation can abort our wait even after the receiver has the request.
              if (reviewKey) pendingWorkflowReviews.add(reviewKey)
              if (!Number.isSafeInteger(attempt) || attempt < 1 || !ownsAssistant()) return
              // Progress is advisory. Only the matching queue ACK can create a receipt.
              try { frame.send('enterprise-dsh:workflow-sending', attempt) } catch {}
            }
            handingOff = ownsAssistant()
            const accepted = handingOff && await assistant.startWorkflow?.(
              text, ownsAssistant, signal, remember, sending, onConflict, onRejected)
            if (accepted === true && !refusal) {
              if (!current()) return { status: 'denied' }
              if (reviewKey) pendingWorkflowReviews.delete(reviewKey)
              if (selection && typeof inspect === 'function' && ownsAssistant()) {
                receipt = { id: selection.id, revision: selection.revision, frame, source,
                  generation, owner, assistant, inspect }
                return { status: 'sent', checkable: true }
              }
              return { status: 'sent' }
            }
          } catch { /* A transport failure may leave the prompt acknowledgement unknown. */ }
          if (!current()) return { status: 'denied' }
          if (refusal && refusal !== 'denied') {
            // Declining a new copy does not resolve an earlier unknown submission.
            if (reviewKey && !repeat) pendingWorkflowReviews.delete(reviewKey)
            return { status: refusal }
          }
          if (superseded) return { status: 'denied' }
          // A manual handoff also needs review, even if no transport was ready.
          if (reviewKey) pendingWorkflowReviews.add(reviewKey)
          if (refusal) return { status: refusal }
          // Another page may have saved during handoff. Never retry the prompt.
          if (selection && handingOff) {
            const blocked = await verifyReviewed()
            if (!current() || superseded) return { status: 'denied' }
            // After dispatch an unreadable version cannot establish that nothing was sent.
            if (blocked) return blocked.status === 'unverified' ? { status: 'unknown' } : blocked
          }
          let copied = false
          try {
            await require('electron').clipboard.writeText(text)
            copied = true
          } catch { /* Offer manual copy only to the same active owner. */ }
          if (!current() || superseded) return { status: 'denied' }
          return copied ? { status: 'copied' } : { status: 'manual', text }
        } catch {
          return { status: 'denied' }
        } finally {
          guest.ipc.removeListener(clear, onChange)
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
    // Keep the workbench bridge on its own authenticated guest. Only the
    // plan's canonical GET links may ask to reveal that sibling.
    const planGuest = canDetachWorkflow && projection.owner && id === workflowScene + '/business-plan'
      && route === originalPaneRoutes.workflowPlan
    const canvasRoot = base + originalPaneRoutes.workflowCanvas
    // Never load the canvas into a plan guest without its dedicated preload.
    // Only change the canonical single-link row. Restore it when a sibling returns.
    function guidePlanReturn(source, guide, auxiliary = false) {
      void guest.executeJavaScript(`(() => {
        if (location.href.split('#')[0] !== ${JSON.stringify(source.split('#')[0])}) return
        const link = document.querySelector('.agent-center-page > nav.workflow-page-navigation > a:only-child')
        if (!link) return
        const url = ${JSON.stringify(canvasRoot)}
        if (${guide}) {
          if (link.href !== url || link.textContent !== '返回工作流画布') return
          if (!${auxiliary}) link.parentElement.style.display = ''
          link.dataset.canvasReturnClass = link.className
          link.removeAttribute('href')
          link.removeAttribute('target')
          link.className = 'muted-text'
          link.textContent = ${JSON.stringify(auxiliary
            ? '请切换到「工作流」场景，打开「工作流画布」。'
            : '请在「工作流」的「本场景面板」菜单中恢复「工作流画布」。')}
        } else if (!link.href && link.dataset.canvasReturnClass !== undefined) {
          link.className = link.dataset.canvasReturnClass
          delete link.dataset.canvasReturnClass
          link.textContent = '返回工作流画布'
          link.target = 'tradeloom-workflow-canvas'
          link.href = url
        }
      })()`).catch(() => {})
    }
    if (sceneId === undefined && canDetachWorkflow && projection.owner && id === 'runs/auxiliary'
        && route === originalPaneRoutes.workflowPlan) guest.on('dom-ready', () => {
      const source = guest.getURL()
      const page = source.split('#')[0]
      if (page === base + route || (page.startsWith(base + route) && /^\?batches=[1-9]\d*$/.test(page.slice((base + route).length)))) {
        guidePlanReturn(source, true, true)
      }
    })
    function workflowTarget(source) {
      if (!planGuest) return
      const page = source.split('#')[0]
      const list = base + '/enterprise/portable-canvas/'
      if (page === base + route || (page.startsWith(base + route) && /^\?batches=[1-9]\d*$/.test(page.slice((base + route).length)))
          || page === list || (page.startsWith(list) && /^\?page=[1-9]\d*$/.test(page.slice(list.length)))) return canvasRoot
      if (!page.startsWith(list) || !page.endsWith('/')) return
      const query = '?canvas=' + page.slice(list.length, -1)
      if (canvasQuery.test(query)) return canvasRoot + query
    }
    if (planGuest) guest.on('dom-ready', () => {
      panel.syncPlanReturn = undefined
      const source = guest.getURL()
      const target = workflowTarget(source)
      if (!target) return
      // Only an explicitly registered, inactive canvas tab replaces the sole
      // return link. Keep detached windows and portable pages independent.
      if (sceneId === undefined && source.startsWith(base + route) && target === canvasRoot) {
        let hidden = false, guided = false
        panel.syncPlanReturn = () => {
          if (!stillCurrent() || guest.isDestroyed() || panel.view !== view) return
          const canvas = panels.get(workflowPanel)
          const hide = Boolean(activeScene === workflowScene && !workflowWindow && panel.bounds
            && panel.surfaceGeneration && canvas?.surfaceGeneration && canvas.tabbed)
          const guide = Boolean(activeScene === workflowScene && panel.bounds && panel.surfaceGeneration
            && !workflowWindow && (!canvas?.surfaceGeneration || (!canvas.bounds && !canvas.tabbed)))
          if (guided !== guide) {
            guided = guide
            guidePlanReturn(source, guide)
          }
          if (hidden === hide) return
          hidden = hide
          void guest.executeJavaScript(`(() => {
            if (location.href.split('#')[0] !== ${JSON.stringify(source.split('#')[0])}) return
            const row = document.querySelector('.agent-center-page > nav.workflow-page-navigation[aria-label="业务计划导航"]')
            if (row?.querySelector(':scope > a:only-child')?.href === ${JSON.stringify(canvasRoot)}) {
              row.style.display = ${hide ? '"none"' : '""'}
            }
          })()`).catch(() => {})
        }
        syncPlanReturn()
      }
      // will-navigate carries no method. A named target lets the existing
      // popup guard verify the referrer and reject POST without replay.
      void guest.executeJavaScript(`(() => {
        if (location.href !== ${JSON.stringify(source)}) return
        for (const link of document.querySelectorAll('.workflow-page-navigation a[href], .portable-canvas-page .portal-header a[href]')) {
          if (link.href === ${JSON.stringify(target)}) link.target = 'tradeloom-workflow-canvas'
        }
      })()`).catch(() => {})
    })
    async function revealWorkflow(source, target) {
      const sibling = panels.get(workflowPanel)
      const generation = sibling?.surfaceGeneration
      const senderGeneration = panel.surfaceGeneration
      if (!currentSurface() || !generation || !senderGeneration || guest.isLoadingMainFrame?.()
          || (!sibling.bounds && !sibling.tabbed && !workflowWindow)) return
      const initial = sibling.view?.webContents
      const detached = workflowWindow
      const frame = guest.mainFrame
      const pages = [guest, initial].filter(Boolean)
      pendingWorkflowReturn?.cancel()
      const cancel = () => {
        if (pendingWorkflowReturn !== request) return
        pendingWorkflowReturn = undefined
        clearTimeout(timer)
        for (const wc of pages) wc.removeListener('did-start-navigation', cancel)
      }
      const request = pendingWorkflowReturn = { cancel }
      const timer = setTimeout(cancel, 3000)
      timer.unref?.()
      for (const wc of pages) wc.on('did-start-navigation', cancel)
      const current = () => pendingWorkflowReturn === request && stillCurrent() && !policyPaused
        && !accountVisible && activeScene === workflowScene && workflowWindow === detached
        && panels.get(id) === panel && panel.surfaceGeneration === senderGeneration && !panel.parked
        && !guest.isDestroyed() && guest.mainFrame === frame && guest.getURL() === source
        && panels.get(workflowPanel) === sibling && sibling.surfaceGeneration === generation
        && (!initial || initial === sibling.view?.webContents)
      try {
        if (!await authorize() || !current() || !currentSurface()) return cancel()
        if (detached) {
          cancel()
          if (!detached.isDestroyed()) showPanelWindow(detached)
          return
        }
        const deliver = async deferred => {
          request.deliver = undefined
          try {
            if (!current() || (deferred && !await authorize()) || !current()) return
            const wc = sibling.view?.webContents
            if (!sibling.bounds || !sibling.ready || sibling.parked || sibling.nodeEditor || startingWorkflow
                || !wc || wc.isDestroyed() || wc.isLoadingMainFrame?.() || (!initial && target === canvasRoot)) return
            const href = wc.getURL()
            if (href !== canvasRoot && !(href.startsWith(canvasRoot) && canvasQuery.test(href.slice(canvasRoot.length)))) return
            // A bare return may refresh an empty page, never a selected
            // document. Even an explicit UUID must leave local edits alone.
            await wc.executeJavaScript(`(() => {
              if (location.href !== ${JSON.stringify(href)}) return
              const root = document.querySelector('.workbench-workflow .tl-wf')
              if (!root || (root.dataset.canvasId && ${target === canvasRoot}) || root.getAttribute('aria-busy') === 'true'
                  || root.querySelector('textarea[readonly], dialog[open], [data-tab-rename]:not([hidden]), [data-workflow-start]:disabled, :active')) return
              location.assign(${JSON.stringify(target)})
            })()`)
          } finally { cancel() }
        }
        if (sibling.bounds && sibling.ready) await deliver(false)
        else if (sibling.tabbed) {
          // Activation can be declined. Only actual visible placement counts.
          request.deliver = () => { void deliver(true).catch(cancel) }
          contents.send('enterprise-dsh:access-tab', workflowPanel, generation)
        } else cancel()
      } catch { cancel() }
    }
    guest.setWindowOpenHandler(({ url, frameName, postBody, referrer }) => {
      const source = guest.getURL()
      if (planGuest && frameName === 'tradeloom-workflow-canvas' && !postBody && referrer?.url === source.split('#')[0]
          && typeof url === 'string' && url === workflowTarget(source)) {
        void revealWorkflow(source, url)
        return { action: 'deny' }
      }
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
          const placement = nodeEditorPlacement(panel)
          if (!placement) return { action: 'deny' }
          pendingNodeEditor = { url, source, canvas: match[1], owner: workflowWindow || win }
          return { action: 'allow', overrideBrowserWindowOptions: {
            ...placement,
            parent: workflowWindow || win, modal: false, show: false, autoHideMenuBar: true,
            minWidth: 280, minHeight: 220,
            webPreferences: { session, sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true },
          } }
        }
      }
      // Match only the suffix emitted by the delivery paginator, including its link back to page 1.
      const listingSource = source?.replace(/\?versions_page=[1-9][0-9]*$/, '')
      const overviewDelivery = id === 'center/business-main' && route === originalPaneRoutes.overview
        && projection.routes.get('center/files') === originalPaneRoutes.files
        && (listingSource === base + originalPaneRoutes.files || listingSource === base + originalPaneRoutes.deliverables)
      const sourceCanPreview = overviewDelivery
        || ([originalPaneRoutes.files, originalPaneRoutes.deliverables].includes(route) && listingSource === base + route)
      const target = sourceCanPreview ? previewTarget(url) : null
      if (target) {
        const previewId = id.slice(0, id.indexOf('/') + 1) + 'preview'
        const preview = panels.get(previewId)
        if (preview && projection.routes.has(previewId)) {
          if (localFiles) contents.send('enterprise-dsh:delivery-preview', previewId)
          const frame = guest.mainFrame
          const generation = preview.surfaceGeneration
          const senderGeneration = panel.surfaceGeneration
          preview.delivery = { target, current: () => preview.surfaceGeneration === generation
            && panel.surfaceGeneration === senderGeneration
            && panels.get(id) === panel && panel.view === view && !panel.parked
            && !guest.isDestroyed() && guest.mainFrame === frame && guest.getURL() === source }
          if (preview.loading) {
            const viewer = preview.view?.webContents
            if (viewer && !viewer.isDestroyed() && viewer.isLoadingMainFrame?.()) viewer.stop()
          } else if (preview.view) void loadDeliveryPreview(previewId, preview).catch(() => {})
          else void mountPanel(previewId, preview, target)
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
            const placement = nodeEditorPlacement(panel)
            if (!placement || request.owner !== (workflowWindow || win)) return dismiss()
            clearTimeout(loadDeadline)
            let hiddenByHost = false
            panel.syncNodeEditorVisibility = occluded => {
              if (panel.nodeEditor !== child || child.isDestroyed()) return
              if (occluded && !hiddenByHost && child.isVisible()) {
                hiddenByHost = true
                child.hide()
              } else if (!occluded && hiddenByHost) {
                hiddenByHost = false
                if (startupPresentation) {
                  try {
                    if (startupPresentation.showWithin) startupPresentation.showWithin(child, child.getBounds())
                    else startupPresentation.show(child)
                  } catch { dismiss() }
                } else child.showInactive()
              }
            }
            if (startupPresentation?.showWithin) startupPresentation.showWithin(child, placement)
            else if (startupPresentation) startupPresentation.show(child)
            else {
              child.setBounds(placement)
              child.show()
            }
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
      if (panel.bounds || openingBounds) view.setBounds(panel.bounds || openingBounds)
      if (initialDelivery) return await loadDeliveryPreview(id, panel, initialDelivery)
      const initialAccess = requestedAccess && panel.nextPermission === requestedAccess
        && panel.bounds && !accountVisible && panelScene(id)?.id === activeScene
        ? requestedAccess : null
      if (initialAccess) panel.nextPermission = null
      const restore = id === sourcePanel && route === originalPaneRoutes.sources && activePanel(id)
        && mode === 'personal' && !projection.registrar && lastSource?.location
      if (id === sourcePanel) clearSource()
      // Consume only after mount authorization. Re-open by GET so Django
      // checks current ownership and availability before exposing any data.
      const chosen = !initialAccess && id === workflowPanel && route === originalPaneRoutes.workflowCanvas
        && lastWorkflow && lastWorkflow.revision === projection.revision && activePanel(id)
        && canRecallWorkflow() && lastWorkflow.until > Date.now() && lastWorkflow
      if (id === workflowPanel) clearWorkflowChoice()
      // Only the first GET in the ERP scene selects the queue. Keep the
      // canonical route for navigation, draft protection and form redirects.
      const erpQueue = id === 'erpnext/business-main' && canOpenErpNext
        && route === originalPaneRoutes.production && projection.routes.has('trade-operations/business-main')
      const home = erpQueue ? route + '?workspace=erp' : route
      const target = initialAccess ?? (chosen ? chosen.href : new URL(restore || home, base).href)
      if (chosen) panel.pendingWorkflowTab = { href: target, generation: navigation + 1, until: chosen.until, restoring: true }
      // An HTTP error page can finish loading. Observe only this initial
      // overview, ERP queue or workflow canvas, never later form submissions.
      const guardInitial = mode === 'personal' && (
        (id === 'center/business-main' && route === originalPaneRoutes.overview)
        || erpQueue || (id === workflowPanel && route === originalPaneRoutes.workflowCanvas)
      )
      const wrongDestination = url => typeof url !== 'string'
        || (chosen || erpQueue ? url !== target : url.split(/[?#]/, 1)[0] !== target)
      let failedInitial = false
      const onInitialCommit = (_event, url, status) => {
        failedInitial = (chosen || erpQueue ? status !== 200 : status >= 400 && status < 600) || wrongDestination(url)
        if (id === workflowPanel && status === 200 && !failedInitial && stillCurrent()
            && panels.get(id) === panel && !guest.isDestroyed()) {
          panel.preparingCanvas = true
          placeView(panel)
        }
      }
      let missingSource = false
      const onSourceCommit = (_event, url, status) => {
        missingSource = url === target && [403, 404, 410].includes(status)
      }
      if (guardInitial) guest.once('did-navigate', onInitialCommit)
      if (restore) guest.once('did-navigate', onSourceCommit)
      try {
        // The shell has its own handoff deadline. Only bound the hidden
        // initial GET. Never retry it or time out later form loads.
        if (guardInitial) {
          const timeout = new Promise((_, reject) => {
            panel.initialLoadDeadline = setTimeout(() => reject(new Error('Initial panel load timed out')), 60_000)
            panel.initialLoadDeadline.unref()
          })
          await Promise.race([guest.loadURL(target), timeout])
        } else await guest.loadURL(target)
      } finally {
        if (guardInitial) {
          clearTimeout(panel.initialLoadDeadline)
          panel.initialLoadDeadline = undefined
          guest.removeListener('did-navigate', onInitialCommit)
          if (id === workflowPanel) panel.preparingCanvas = false
        }
        if (restore) guest.removeListener('did-navigate', onSourceCommit)
      }
      if (missingSource && panels.get(id) === panel && stillCurrent() && !guest.isDestroyed()) {
        await guest.loadURL(new URL(route, base).href)
      }
      if (panels.get(id) !== panel || !stillCurrent()) return
      if (initialAccess && guest.getURL() !== initialAccess) throw new Error('Unexpected permission route')
      if (guardInitial && (failedInitial || wrongDestination(guest.getURL()))) throw new Error('Unexpected initial document')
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

  // Only the related workbench windows share this queue. Never share the
  // guest, its credentials or its binding. Each turn still goes through open().
  function reserveAssistantWindow(id, panel, roleId) {
    const owner = assistantWindows.get(roleId)
    if (panel.waitingFor) {
      // The waiting tab may have been hidden when the other scene left.
      owner?.offerIfParked()
      return false
    }
    if (owner && owner.window !== win) {
      panel.waitingFor = owner.detached ? 'in-scene-window' : 'in-main-window'
      const eligible = () => stillCurrent() && panels.get(id) === panel && panel.bounds
        && activeSeat(id) && !panel.loading && !panel.view
      const retry = () => {
        panel.stopWaiting()
        // The old owner is gone. A hidden tab may claim the seat later.
        panel.reconnecting = true
        if (eligible()) mountAssistant(id, panel)
      }
      owner.waiters.set(retry, eligible)
      panel.stopWaiting = () => {
        owner.waiters.delete(retry)
        panel.waitingFor = panel.stopWaiting = undefined
      }
      notifyAssistantPlacement(id, panel)
      owner.offerIfParked()
      return false
    }
    const claim = {
      window: win, detached: sceneId !== undefined, waiters: new Map(),
      offerIfParked() {
        // Preserve the warm view on ordinary switches. Only a visible sibling
        // can request a fresh, independently authorized guest before expiry.
        if (!panel.parked || panel.bounds || panel.loading || panel.dotActive || panel.assistantWindow
            || panels.get(id) !== panel || assistantWindows.get(roleId) !== claim) return
        if ([...claim.waiters.values()].some(eligible => eligible())) removeView(id)
      },
    }
    panel.assistantClaim = claim
    assistantWindows.set(roleId, claim)
    panel.lifetime = new AbortController()
    panel.lifetime.signal.addEventListener('abort', () => {
      if (assistantWindows.get(roleId) !== claim) return
      assistantWindows.delete(roleId)
      // Let the old guest's abort handlers release its native profile first.
      queueMicrotask(() => {
        for (const retry of claim.waiters.keys()) retry()
      })
    }, { once: true })
    return true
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
              showPanelWindow(other.assistantWindow, other)
            }
          })
        }
        notifyAssistantPlacement(id, panel)
        return
      }
      if (other.view || other.loading) {
        if (!other.bounds && !other.dotActive) removeView(otherId)
        else {
          panel.blockedBy = other
          notifyAssistantPlacement(id, panel)
          return
        }
      }
    }
    if (!reserveAssistantWindow(id, panel, seat.roleId)) return
    panel.loading = true
    if (panel.reconnecting) notifyAssistantPlacement(id, panel)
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
        brandStyle,
        localProviderHint: canEditLocalProvider,
        WebContentsView, sessionFromPartition, nativeAssistant, current, authorize, failed,
        signal: panel.lifetime.signal,
        registerSuspension(controller) { panel.suspension = controller },
        registerShortcutReset(reset) { panel.resetShortcutKeys = reset },
        registerRoleScopeCheck(check) { panel.recheckRoleScope = check },
        // Scheduled work can retain a guest after its scene stops taking input.
        roleShortcutEligible() {
          const owner = panel.assistantWindow ?? win
          return panel.ready && !policyPaused && !owner.isDestroyed()
            && !owner.isMinimized?.() && owner.isVisible?.() !== false
            && Boolean(panel.assistantWindow || (!accountVisible && panel.bounds && activeSeat(id)))
        },
        // Customers displays the authorized Product seat. Only record queries
        // follow that shared surface. Handoff notes stay in their own scene.
        recallAllowed: purpose => Boolean(panel.dotActive || panel.assistantWindow
          || (panel.bounds && (purpose === 'records' ? activeSeat(id) : activeScene === seat.sceneId))),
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
          if (panel.bounds) view.setBounds(panel.bounds)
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
          panel.sendScheduled = startSitemapDelivery
          if (id === productAssistant) panel.startSitemapDelivery = startSitemapDelivery
          panel.ready = true
          panel.loading = false
          panel.reconnecting = false
          placeView(panel)
          notifyAssistantPlacement(id, panel)
        },
      })
    }).catch(failed)
  }

  async function dispatchDaily(job) {
    const seats = [...assistants].filter(([, seat]) => seat.roleId === job.role)
    const selected = seats.find(([id]) => panels.get(id)?.view && !panels.get(id).parked)
      ?? seats.find(([id]) => panels.get(id)?.parked)
      ?? seats.find(([, seat]) => seat.fixed && !seat.nativeTarget)
    if (!selected || !stillCurrent()) return 'not_sent'
    const [id] = selected
    const panel = panels.get(id) ?? {}
    if (panel.blockedBy || panel.waitingFor) return 'not_sent'
    const previousJob = panel.dotActive
    clearTimeout(panel.dotTimer)
    panels.set(id, panel)
    const current = () => stillCurrent() && panels.get(id) === panel && panel.dotActive
    panel.dotActive = true
    let outcome = 'not_sent'
    try {
      if (panel.parked && !panel.loading) {
        const entry = panel.parked
        const guest = panel.view.webContents
        const valid = () => current() && panel.parked === entry && !entry.navigated && !guest.isDestroyed()
          && guest.getURL() === entry.href && guest.mainFrame === entry.frame && !panel.loading
        if (!await entry.disconnected || !valid() || !await panel.suspension.verify(valid)
            || !valid() || !await authorize() || !valid() || !panel.suspension.resume()) return outcome
        forgetWarm(id)
        panel.parked = null
        panel.ready = true
        win.contentView.addChildView(panel.view)
        placeView(panel)
      }
      if (!panel.view && !panel.loading) mountAssistant(id, panel)
      const deadline = Date.now() + 35000
      while (current() && panel.loading && Date.now() < deadline) {
        await delay(100, undefined, { signal: lifecycle.signal })
      }
      if (!current() || !panel.ready || !panel.sendScheduled || !await authorize() || !current()) return outcome
      outcome = 'unconfirmed'
      outcome = await panel.sendScheduled(job.text, job.id, current, lifecycle.signal)
      return outcome
    } finally {
      const release = () => {
        if (!current()) return
        panel.dotTimer = undefined
        panel.dotActive = false
        panel.assistantClaim?.offerIfParked()
        retryAssistantSeats(panel)
        if (!panel.bounds && !panel.assistantWindow && !panel.parked && !activeSeat(id))
          removeView(id, { reason: 'scene-change' })
      }
      if ((outcome === 'queued' || previousJob) && current()) {
        // Leave a hidden receiver alive while a queued model turn starts.
        panel.dotTimer = setTimeout(release, 120000)
        panel.dotTimer.unref?.()
      } else release()
    }
  }
  if (sceneId === undefined && mode === 'personal' && projection.owner && assistants.size) {
    require('./dot.cjs').startDot({
      session, base, revision: projection.revision, signal: lifecycle.signal, authorize, dispatch: dispatchDaily,
      onMail(id, text) {
        const center = assistants.get('center/native-chat')
        if (!stillCurrent() || policyPaused || !center?.fixed || center.roleId !== 'center'
            || contents.isDestroyed() || contents.mainFrame?.url !== localPage.href
            || contents.getURL() !== localPage.href) return
        // Only the signed-in owner's local shell. Never the native guest.
        contents.send('enterprise-dsh:dot-mail', id, text)
      },
      notify(text) {
        try {
          if (!systemNotificationsEnabled() || !stillCurrent()) return false
          const { Notification } = require('electron')
          if (!Notification?.isSupported()) return false
          const toast = new Notification({ title: '织贸 · 关注的来信', body: text, silent: true,
            icon: path.join(__dirname, 'notification.png') })
          return require('./dot.cjs').showMailNotification(toast, lifecycle.signal)
        } catch { return false }
      },
    })
  }

  // Voluntary scene changes only. Forced account and policy teardown must not wait.
  contents.ipc.handle('enterprise-dsh:prepare-workflow-leave', async event => {
    const allowed = () => localSender(event) && stillCurrent() && activeScene === workflowScene
      && !policyPaused && !accountVisible && projection.routes.get(workflowPanel) === originalPaneRoutes.workflowCanvas
    if (!allowed()) return 'cancel'
    const panel = panels.get(workflowPanel)
    if (!panel || panel.parked || !panel.ready) return 'ok'
    panel.discardInlineOnLeave = false
    const child = panel.nodeEditor
    if (!child && workflowWindow) return 'ok'
    const guest = child ? child.webContents : panel.view.webContents
    const frame = guest.mainFrame
    const generation = panel.surfaceGeneration
    const root = base + originalPaneRoutes.workflowCanvas
    const url = guest.getURL()
    if (child) {
      if (url !== panel.nodeEditorURL || !url.startsWith(root) || !nodeEditorQuery.test(url.slice(root.length))) return 'cancel'
    } else if (url !== root && !(url.startsWith(root) && canvasQuery.test(url.slice(root.length)))) {
      // Other documents such as the import page have no canvas node editor.
      return 'ok'
    }
    const current = () => allowed() && panels.get(workflowPanel) === panel && panel.ready && !panel.parked
      && panel.surfaceGeneration === generation && panel.nodeEditor === child && !child?.isDestroyed()
      && (child || panel.view.webContents === guest) && !guest.isDestroyed() && guest.mainFrame === frame && guest.getURL() === url
    // Only a state or edit counter crosses the guest boundary, never a field value.
    const inspect = async (afterPrompt = false) => {
      let timer
      try {
        // Read only the local queue's freshness bit. A stale request cannot
        // prompt or approve another destination. Share the existing deadline.
        const timeout = new Promise(resolve => { timer = setTimeout(() => resolve('unavailable'), 2000) })
        const checkRequest = async () => {
          const latest = await Promise.race([contents.executeJavaScript('workflowLeaveVersion === sceneRequestVersion'), timeout])
          return latest === true ? null : latest === false ? 'superseded' : 'unavailable'
        }
        // Keep the editor read last after confirmation, so later input wins.
        if (afterPrompt) {
          const stop = await checkRequest()
          if (stop || !current()) return stop || 'cancel'
        }
        const value = await Promise.race([guest.executeJavaScript(`(() => {
          if (location.href !== ${JSON.stringify(url)}) return 'cancel'
          const popup = ${Boolean(child)}
          const canvas = popup ? null : document.querySelector('.workbench-workflow .tl-wf')
          const editor = popup ? document.querySelector('.workflow-node-window .workbench-node-editor')
            : canvas?.querySelector('.workbench-node-editor')
          if (!popup && !editor?.open) return 'clean'
          const form = editor?.querySelector('form')
          if (!form) return 'unavailable'
          const { node_title, description } = form.elements
          if (canvas?.getAttribute('aria-busy') === 'true'
              || (!node_title.disabled && form.querySelector('[type=submit]').disabled)) return 'pending'
          if (node_title.value === node_title.defaultValue && description.value === description.defaultValue) return 'clean'
          if (form.workflowEditVersion === undefined) {
            if (${afterPrompt}) return 'cancel'
            form.workflowEditVersion = 0
            form.addEventListener('input', () => { form.workflowEditVersion++ })
          }
          return form.workflowEditVersion
        })()`), timeout])
        if (value === 'clean' || value === 'pending' || value === 'cancel') return value
        if (!Number.isSafeInteger(value)) return 'unavailable'
        if (!afterPrompt && current()) return (await checkRequest()) || value
        return value
      } finally { clearTimeout(timer) }
    }
    try {
      const version = await inspect()
      if (!current()) return 'cancel'
      if (version === 'clean') return 'ok'
      if (!Number.isSafeInteger(version)) return version
      const answer = await require('electron').dialog.showMessageBox(win, {
        type: 'warning', title: '节点修改尚未保存', message: '切换场景会丢失未保存的节点修改。',
        buttons: ['继续编辑', '放弃修改并切换'], defaultId: 0, cancelId: 0, noLink: true, signal: lifecycle.signal,
      })
      if (answer.response !== 1 || !current()) return 'cancel'
      const confirmed = await inspect(true)
      if (!current()) return 'cancel'
      if (confirmed === 'unavailable' || confirmed === 'pending' || confirmed === 'superseded') return confirmed
      if (confirmed !== version) return 'cancel'
      // A confirmed inline discard must not reopen the same draft from a warm guest.
      if (!child) panel.discardInlineOnLeave = true
      return 'ok'
    } catch { return current() ? 'unavailable' : 'cancel' }
  })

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
    if (id === workflowPanel || id === workflowScene + '/business-plan') syncPlanReturn()
    if (panel.bounds && panel.nextPermission && !panel.parked) void loadAccess(id, panel)
    if (id === workflowPanel && !panel.bounds && !workflowWindow) startingWorkflow?.abort()
    placeView(panel)
    notifyPanelReady(id, panel)
    if (panel.parked) {
      if (panel.loading || !panel.bounds) return
      void resume(id, panel)
      return
    }
    if (panel.loading || panel.view) return
    // Register inactive tabs for cross-panel navigation, but do not start a
    // renderer or fetch a document until its first visible placement.
    if (panel.tabbed) return
    // An overlay or a not-yet-sized grid can yield a null first placement.
    // Keep the tab registered, but never start its canvas in a zero-size view.
    if (id === workflowPanel && !panel.bounds) return
    // Local companions register both surfaces immediately. Fetch the remote
    // listing only when the user first switches to it.
    if (!panel.bounds && (id === 'center/files' || id === 'agent-center/files')
        && route === originalPaneRoutes.files && localFiles?.sceneIds.includes(panelScene(id)?.id)) return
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
