const { randomUUID } = require('node:crypto')
const { readFile } = require('node:fs/promises')
const path = require('node:path')
const { queueWorkflowTicket, queueSitemapDelivery } = require('./workflow-start.cjs')
const { createAccountThemeSession } = require('./panel-theme.cjs')

const guestURL = 'dsh-app://app/'
const assetTypes = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.json': 'application/json',
  '.webmanifest': 'application/manifest+json', '.wasm': 'application/wasm',
  '.png': 'image/png', '.webp': 'image/webp', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
  '.gif': 'image/gif', '.ico': 'image/x-icon', '.woff': 'font/woff', '.woff2': 'font/woff2',
}

function staticFile(pathname) {
  if (pathname === '/') return 'index.html'
  if (['/index.html', '/favicon.svg', '/favicon-dark.svg', '/manifest.webmanifest', '/apple-touch-icon.png',
    '/icon-192.png', '/icon-512.png', '/icon-maskable-512.png'].includes(pathname)) return pathname.slice(1)
  if (/^\/assets\/(?:[\w@-]+\/)*[\w@.-]+$/u.test(pathname)
      && Object.hasOwn(assetTypes, path.extname(pathname))) return pathname.slice(1)
  return null
}

async function attachAssistantGuest({
  WebContentsView, sessionFromPartition, nativeAssistant, binding, current, authorize, addView,
  bounds, embedded = () => true, mounted, failed, signal, account = false, accountOverlay, closeOverlay,
  registerSuspension, recallAllowed = () => true,
  accountSettings = false, accountPluginNavigation = false, publishAccountTheme, assistantTheme,
}) {
  const lifetime = new AbortController()
  const guestSignal = AbortSignal.any([signal, lifetime.signal])
  let guest, partition, resolved, seat, checkOwner, checkScope, mountDeadline
  let protocolInstalled = false, unsubscribeTheme
  let settingsSequence = 0, settingsPending, settingsOpen = false
  let pluginPending
  function finishPluginNavigation(opened) {
    if (!pluginPending) return
    const { resolve, timer } = pluginPending
    pluginPending = undefined
    clearTimeout(timer)
    resolve(opened)
  }
  async function requestPluginNavigation() {
    const overlay = accountOverlay()
    const frame = guest?.mainFrame
    const current = () => active() && exactFrame(frame) && accountOverlay().eligible
      && accountOverlay().requestId === overlay.requestId
    if (!current() || !await authorized() || !current() || pluginPending) return false
    const request = { requestId: ++settingsSequence, generation: binding.generation, action: 'openList' }
    const { promise, resolve } = Promise.withResolvers()
    pluginPending = { request, frame, current, resolve, timer: setTimeout(() => finishPluginNavigation(false), 5000) }
    try { guest.send('dsh-desktop:plugin-navigation-request', request) }
    catch { finishPluginNavigation(false) }
    return promise
  }
  function finishSettings(opened) {
    if (!settingsPending) return
    const { finish, timer } = settingsPending
    settingsPending = undefined
    clearTimeout(timer)
    finish(opened)
  }
  function requestSettings() {
    if (!active() || !accountOverlay().eligible || settingsPending) return false
    const request = { requestId: ++settingsSequence, generation: binding.generation }
    const { promise, resolve } = Promise.withResolvers()
    settingsPending = { request, overlayId: accountOverlay().requestId, finish: resolve,
      timer: setTimeout(() => finishSettings(false), 5000) }
    try { guest.send('dsh-desktop:settings-open-request', request) }
    catch { finishSettings(false) }
    return promise
  }
  const ownsPartition = () => current() && !guestSignal.aborted && !!guest && !guest.isDestroyed()
  let suspended = false, exposure = 0
  const alive = () => {
    try { return ownsPartition() && resolved?.isCurrent() === true && !resolved.transport.signal.aborted }
    catch { return false }
  }
  const active = () => !suspended && alive()
  const exactFrame = frame => typeof frame?.url === 'string' && frame === guest?.mainFrame
    && (account ? frame.url.split('#')[0] : frame.url) === guestURL
  const authorizeFrame = event => active() && event?.sender === guest && exactFrame(event.senderFrame)
  const accountTheme = account && typeof publishAccountTheme === 'function' ? createAccountThemeSession({
    generation: binding.generation,
    send: (preference, request) => guest.send('source-shell:theme-preference-event', preference, request),
    publish: publishAccountTheme,
  }) : null
  async function setAccountTheme(preference) {
    const event = { sender: guest, senderFrame: guest.mainFrame }
    return authorizeFrame(event) && await authorized() && authorizeFrame(event)
      && accountTheme.setPreference(preference)
  }
  function authorizeGuest(operation, event) {
    if (operation === 'websocket') {
      return active() && event?.webContentsId === guest.id && exactFrame(event.frame)
    }
    if (!authorizeFrame(event)) return false
    if (operation === 'grant') return account ? false : seat
    return operation === 'boot'
  }
  function authorizeRequest(request) {
    if (!active()) return false
    if (account) return exactFrame(guest.mainFrame)
    if (request?.method !== 'POST' || !new URL(request.url).pathname.startsWith('/api/')) return true
    return exactFrame(guest.mainFrame) ? seat : false
  }
  const expire = () => { if (!guestSignal.aborted) failed() }
  let scopeCheck
  function verifyAccount() {
    scopeCheck ??= resolved.verify().catch(() => false).finally(() => { scopeCheck = null })
    return scopeCheck
  }
  async function authorized() {
    const version = exposure
    if (!active()) return false
    // The account provider calls the same authorize() before reading scope.
    // Start both gates in this turn to share only the in-flight policy read.
    // Never use a previous scope result that finished while awaiting policy.
    const policy = authorize()
    const fresh = account && !scopeCheck ? verifyAccount() : null
    if (!await policy || version !== exposure || !active()) return false
    if (!account) return true
    const valid = await (fresh || verifyAccount())
    if (!valid) expire()
    return valid === true && version === exposure && active()
  }
  function close() {
    if (lifetime.signal.aborted) return
    lifetime.abort()
    unsubscribeTheme?.()
    accountTheme?.close()
    finishSettings(false)
    finishPluginNavigation(false)
    clearInterval(checkOwner)
    clearInterval(checkScope)
    clearTimeout(mountDeadline)
    signal.removeEventListener('abort', close)
    if (guest && !guest.isDestroyed()) guest.close({ waitForBeforeUnload: false })
    if (protocolInstalled) {
      partition.protocol.unhandle('dsh-app')
      partition.webRequest.onBeforeRequest(null)
      partition.webRequest.onBeforeSendHeaders(null)
    }
  }
  async function startWorkflow(text, sourceCurrent, signal) {
    const frameEvent = { sender: guest, senderFrame: guest.mainFrame }
    const isCurrent = () => !signal.aborted && sourceCurrent() && authorizeFrame(frameEvent)
    if (!isCurrent() || typeof resolved.verifyWorkflowBinding !== 'function'
        || !await resolved.verifyWorkflowBinding(isCurrent)) return false
    return queueWorkflowTicket({ text, sessionId: resolved.sessionId, transport: resolved.transport,
      frameEvent, isCurrent, signal })
  }
  async function startSitemapDelivery(text, attemptId, sourceCurrent, signal) {
    const frameEvent = { sender: guest, senderFrame: guest.mainFrame }
    const isCurrent = () => !signal.aborted && sourceCurrent() && authorizeFrame(frameEvent)
    if (!isCurrent() || typeof resolved.verifyWorkflowBinding !== 'function') return 'not_sent'
    try {
      if (!await resolved.verifyWorkflowBinding(isCurrent) || !isCurrent()) return 'not_sent'
      return await queueSitemapDelivery({ text, attemptId, sessionId: resolved.sessionId,
        transport: resolved.transport, frameEvent, isCurrent, signal })
    } catch { return 'not_sent' }
  }
  signal.addEventListener('abort', close, { once: true })
  try {
    resolved = await nativeAssistant.open({
      ...binding, signal: guestSignal, authorizeRequest, authorizeGuest,
      isRecallCurrent: () => active() && recallAllowed() && exactFrame(guest?.mainFrame),
    })
    if (!resolved || (account && typeof resolved.verify !== 'function') || !current() || guestSignal.aborted || resolved.isCurrent() !== true
        || resolved.transport.signal.aborted || !path.isAbsolute(resolved.frontendRoot)
        || !path.isAbsolute(resolved.preloadPath)
        || (!account && (typeof resolved.sessionId !== 'string' || !resolved.sessionId
        || typeof resolved.bindingRevision !== 'string' || !/^(0|[1-9][0-9]{0,63})$/u.test(resolved.bindingRevision)))) {
      throw new Error('Assistant binding unavailable')
    }
    const descriptor = account
      ? Object.freeze({ kind: 'account', generation: binding.generation, businessNavigation: 'shell' })
      : Object.freeze({
      kind: 'role', sceneId: binding.sceneId, panelId: binding.panelId, roleId: binding.roleId,
      sessionId: resolved.sessionId, bindingRevision: resolved.bindingRevision,
      surface: 'chat', generation: binding.generation,
    })
    partition = sessionFromPartition((account ? 'tradeloom-enterprise-account-' : 'tradeloom-enterprise-assistant-') + randomUUID())
    partition.setPermissionRequestHandler((_contents, _permission, callback) => callback(false))
    partition.setPermissionCheckHandler(() => false)
    partition.on('will-download', event => event.preventDefault())
    partition.protocol.handle('dsh-app', async request => {
      const url = new URL(request.url)
      if (url.protocol !== 'dsh-app:' || url.host !== 'app' || url.username || url.password
          || !active()) return new Response(null, { status: 403 })
      const filename = staticFile(url.pathname)
      if (!filename) return await authorized() && active()
        ? resolved.transport.forward(request) : new Response(null, { status: 403 })
      if (request.method !== 'GET' && request.method !== 'HEAD') return new Response(null, { status: 405 })
      try {
        const contents = await readFile(path.join(resolved.frontendRoot, filename))
        if (!active()) return new Response(null, { status: 403 })
        // The original desktop protocol inserts this readiness promise before the frontend module.
        const body = filename === 'index.html' ? contents.toString('utf8').replace('<head>',
          '<head><script>globalThis.__DSH_BOOT_READY__ = Promise.withResolvers()</script>') : contents
        return new Response(request.method === 'HEAD' ? null : body, {
          headers: { 'content-type': assetTypes[path.extname(filename)], 'x-content-type-options': 'nosniff' },
        })
      } catch { return new Response(null, { status: 404 }) }
    })
    protocolInstalled = true
    partition.webRequest.onBeforeRequest((details, callback) => {
      const application = details.url.startsWith(guestURL)
      const websocket = details.resourceType === 'webSocket' && details.url.startsWith('ws://127.0.0.1:')
      callback({ cancel: !active() || details.webContentsId !== guest.id
        || (!application && !websocket)
        || (details.resourceType === 'mainFrame' && (account ? details.url.split('#')[0] : details.url) !== guestURL)
        || details.resourceType === 'subFrame' })
    })
    partition.webRequest.onBeforeSendHeaders({ urls: ['ws://*/*', 'wss://*/*'] }, (details, callback) => {
      void authorized().then(allowed => {
        callback(allowed && authorizeGuest('websocket', details)
          ? resolved.transport.webSocketHeaders(details) : { cancel: true })
      }, () => callback({ cancel: true }))
    })
    const view = new WebContentsView({ webPreferences: {
      session: partition, preload: resolved.preloadPath, sandbox: true, contextIsolation: true,
      nodeIntegration: false, webSecurity: true, ...(account ? { backgroundThrottling: false,
        additionalArguments: ['--tradeloom-account-parent-caption'] } : {}),
    } })
    guest = view.webContents
    seat = Object.freeze({
      scope: 'role', guestId: guest.id, generation: descriptor.generation,
      sceneId: descriptor.sceneId, panelId: descriptor.panelId,
      sessionId: descriptor.sessionId, bindingRevision: descriptor.bindingRevision,
    })
    const revokeOnNavigation = event => { event.preventDefault(); expire() }
    guest.setWindowOpenHandler(() => ({ action: 'deny' }))
    guest.on('will-navigate', revokeOnNavigation)
    guest.on('will-frame-navigate', revokeOnNavigation)
    guest.on('will-redirect', revokeOnNavigation)
    guest.on('did-start-navigation', details => {
      if (details.isMainFrame && details.url !== guestURL
          && !(account && details.isSameDocument && details.url.split('#')[0] === guestURL)) expire()
    })
    guest.once('render-process-gone', expire)
    guest.once('destroyed', expire)
    resolved.transport.signal.addEventListener('abort', expire, { once: true, signal: guestSignal })
    checkOwner = setInterval(() => { if (!alive()) expire() }, 1000)
    checkOwner.unref()
    if (account) {
      checkScope = setInterval(() => { if (active()) void authorized().catch(expire) }, 5000)
      checkScope.unref()
    }
    mountDeadline = setTimeout(expire, 30000)
    mountDeadline.unref()
    function handleGuest(channel, handler) {
      guest.ipc.handle(channel, async (event, ...args) => {
        if (!authorizeFrame(event) || !await authorized() || !authorizeFrame(event)) {
          throw new Error('Assistant guest authority expired')
        }
        return handler(event, ...args)
      })
    }
    const handle = (channel, handler) => handleGuest('dsh-desktop:' + channel, handler)
    if (accountTheme) {
      handleGuest('source-shell:themePublish', (_event, value) => accountTheme.snapshot(value))
      handleGuest('source-shell:themePreferenceResult', (_event, request, ok) => accountTheme.complete(request, ok))
    }
    if (!account && assistantTheme) {
      handleGuest('source-shell:themeSnapshot', () => assistantTheme.getSnapshot())
      unsubscribeTheme = assistantTheme.subscribe(() => {
        const frame = guest.mainFrame
        if (!active() || !exactFrame(frame)) return
        try { frame.send('source-shell:theme-event', assistantTheme.getSnapshot()) }
        catch { /* The next document reads the current snapshot on startup. */ }
      })
    }
    handle('boot', event => resolved.transport.boot(event))
    handle('boot-failed', expire)
    handle('scene-memory-origin-grant', async (event, request) => {
      if (!request || typeof request.endpoint !== 'string'
          || !/^[A-Za-z0-9_$.-]+(?:\/[A-Za-z0-9_$.-]+)*$/u.test(request.endpoint)
          || request.endpoint.split('/').some(segment => segment === '.' || segment === '..')
          || request.httpMethod !== 'POST' || !(request.bodyBytes instanceof Uint8Array)
          || request.bodyBytes.byteLength === 0 || request.bodyBytes.byteLength > 2 * 1024 * 1024
          || (!account && typeof resolved.transport.issueSceneMemoryOriginGrant !== 'function')) {
        throw new Error('Invalid assistant origin grant request')
      }
      if (account) return null
      const grant = await resolved.transport.issueSceneMemoryOriginGrant(event, {
        endpoint: request.endpoint, httpMethod: request.httpMethod, bodyBytes: request.bodyBytes,
      })
      if (!authorizeFrame(event)) throw new Error('Assistant guest authority expired')
      return grant
    })
    handle('locale-bootstrap', () => ({ languages: ['zh-CN'], preference: 'zh-CN' }))
    handle('native-surface-descriptor', (_event, request) => {
      if (request === undefined) return descriptor
      if (account && request === 'account-overlay-state') return accountOverlay()
      if (request !== 'layout') throw new Error('Invalid assistant layout request')
      const area = bounds()
      return { embedded: embedded(), boundsReady: Boolean(area), width: area?.width ?? 0, height: area?.height ?? 0 }
    })
    if (account) handle('account-sidebar-command', (_event, request) => closeOverlay(request))
    if (accountSettings) {
      function matchSettings(request) {
        const pending = settingsPending
        const overlay = accountOverlay()
        if (!overlay.eligible || !pending || overlay.requestId !== pending.overlayId
            || !request || Object.keys(request).length !== 2
            || request.requestId !== pending.request.requestId || request.generation !== binding.generation) {
          throw new Error('Native settings request expired')
        }
        return pending
      }
      handle('settings-open-state-changed', (_event, value) => {
        if (!value || Object.keys(value).length !== 2 || value.generation !== binding.generation
            || typeof value.open !== 'boolean') throw new Error('Invalid native settings state')
        settingsOpen = value.open
        return value.open && accountOverlay().eligible
      })
      handle('settings-open-claim', (_event, request) => { matchSettings(request).claimed = true })
      handle('settings-open-result', (_event, request, result) => {
        const pending = matchSettings(request)
        finishSettings(pending.claimed === true && settingsOpen && result?.opened === true && Object.keys(result).length === 1)
      })
    }
    if (accountPluginNavigation) {
      handle('plugin-navigation-result', (event, request, result) => {
        const pending = pluginPending
        if (!pending || event.senderFrame !== pending.frame || !pending.current()
            || !request || Object.keys(request).sort().join(',') !== 'action,generation,requestId'
            || request.requestId !== pending.request.requestId || request.generation !== binding.generation
            || request.action !== 'openList') throw new Error('Native plugin navigation request expired')
        const keys = result && Object.keys(result).join(',')
        if (keys === 'opened' && result.opened === true) finishPluginNavigation(true)
        else if (keys === 'error' && result.error === 'unavailable') finishPluginNavigation(false)
        else throw new Error('Invalid native plugin navigation result')
      })
    }
    handle('native-surface-mounted', (_event, value) => {
      if (!value || Object.keys(value).length !== Object.keys(descriptor).length
          || !Object.entries(descriptor).every(([key, expected]) => value[key] === expected)) {
        throw new Error('Invalid assistant mount acknowledgement')
      }
      clearTimeout(mountDeadline)
      mounted(accountSettings ? requestSettings : undefined, account ? undefined : startWorkflow,
        accountPluginNavigation ? requestPluginNavigation : undefined,
        account ? undefined : startSitemapDelivery)
    })
    // A retained role guest owns a private partition. Disconnect its sockets
    // and invalidate outstanding grants before allowing the scene to sleep.
    if (!account && registerSuspension && typeof partition.closeAllConnections === 'function'
        && typeof resolved.transport.invalidateGrants === 'function'
        && typeof resolved.verifyWorkflowBinding === 'function') {
      registerSuspension({
        suspend() {
          suspended = true
          ++exposure
          resolved.transport.invalidateGrants()
          return partition.closeAllConnections()
        },
        async verify(eligible) {
          const version = exposure
          const valid = () => suspended && exposure === version && eligible()
            && alive() && exactFrame(guest.mainFrame)
          return valid() && await resolved.verifyWorkflowBinding(valid, AbortSignal.any([
            guestSignal, AbortSignal.timeout(8000),
          ])) && valid()
        },
        resume() {
          if (!suspended || !alive() || !exactFrame(guest.mainFrame)) return false
          ++exposure
          suspended = false
          return true
        },
      })
    }
    view.setVisible(false)
    addView(view, () => {
      if (active()) guest.send('dsh-desktop:native-surface-changed', descriptor)
    }, accountTheme ? { setPreference: setAccountTheme, needsReattach: accountTheme.needsReattach } : undefined)
    await guest.loadURL(guestURL)
    if (!alive() || (!suspended && !await authorized() && !suspended)) throw new Error('Assistant guest authority expired')
  } catch {
    try { if (!guestSignal.aborted) failed() } finally { close() }
  }
}

module.exports = { attachAssistantGuest }
