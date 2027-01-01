const { randomUUID } = require('node:crypto')
const { readFile } = require('node:fs/promises')
const path = require('node:path')
const { queueWorkflowTicket, queueSitemapDelivery, readWorkflowStatus } = require('./workflow-start.cjs')
const { createAccountThemeSession } = require('./panel-theme.cjs')
const { attachShortcuts } = require('./assistant-shortcuts.cjs')

const guestURL = 'dsh-app://app/'
// The pinned DSH client draws the old mark inline. Reuse this edition's staged
// vector without changing the signed runtime or other icons in the conversation.
async function loadBrandStyle(renderer) {
  try {
    const mark = await readFile(path.join(renderer, 'replica-ui', 'assets', 'tradeloom-mark.svg'))
    const selector = 'svg[role="img"][aria-label="TradeLoom"][viewBox="0 0 1024 1024"]'
    return `<style>${selector}{background:center/contain no-repeat url("data:image/svg+xml;base64,${mark.toString('base64')}")}${selector}>*{visibility:hidden}</style>`
  } catch { return '' } // Keep the original mark when the optional brand asset is absent.
}
const packagedBrandStyle = loadBrandStyle(path.join(__dirname, 'renderer'))

// MenuSurface prepends an aria-hidden material layer. Count only content
// siblings so search, loading and retry states still suppress the hint.
function modelPickerStyle(account, localProviderHint) {
  if (account || localProviderHint !== true) return ''
  const group = '[role="group"][aria-label="模型与推理等级"][aria-busy="false"]'
  const empty = 'div[role="menu"][hidden][id$="-models"]:nth-child(1 of :not([aria-hidden="true"])) + div[role="status"]'
  const status = group + ' > ' + empty
  // Only the empty Local Owner list has an extra setup instruction. In short
  // panes keep that instruction brief. The shell handles available height.
  return `<style>
${status}::after {
  content: "请到右上角「工作台工具」→「DeepSeek API Key」检查设置。更改后，彻底退出织贸再打开。";
  display: block; margin-top: 6px; color: var(--dsw-alias-label-primary, inherit);
  font-size: 13px; line-height: 1.55; white-space: normal; overflow-wrap: anywhere;
}
${status} { min-height: 0; overflow-y: auto; }
@media (max-height: 210px) {
  ${status} { padding-block: 3px; }
  ${status}::after {
    content: "在「工作台工具」检查 DeepSeek API Key，修改后彻底退出再打开。";
    margin-top: 2px; line-height: 18px;
  }
}
</style>`
}

// The embedded guest can be much shorter than a DSH window. Scroll one
// surface above its actual trigger instead of collapsing the model list
// under the search field and provider errors. Never alter account menus.
function modelMenuLayout(account) {
  if (account) return ''
  const picker = '[data-menu-material][id$="-menu"][style*="--dsh-model-anchor:"]'
  const surface = ':is([role="menu"],[role="group"])' + picker
  return `<style>
@media (max-height: 280px) {
  ${surface} {
    top: 4px; bottom: calc(anchor(top, 64px) + 4px);
    height: auto; max-height: max-content; align-self: stretch; margin-top: auto;
    /* The native material scrolls away with the list. Keep an opaque
       theme surface behind the last rows, even over a populated draft. */
    overflow-y: auto; overflow-wrap: anywhere;
    background: var(--dsw-alias-bg-layer-1, Canvas);
  }
  ${surface} > :not([aria-hidden="true"]) { flex: none; }
  ${surface} > [role="menu"][id$="-models"]:not([hidden]) { overflow: visible; }
  ${surface} [data-menu-group-heading] { position: static; }
  [role="menu"]${picker} > button[role="menuitem"] { height: 28px; }
}
</style>`
}

function compactQueueLayout(account) {
  return account ? '' : `<style>
/* Give the draft and actions their intrinsic height. Only the native list
   shrinks and scrolls. DSH may wrap its outlets in display:contents. */
@media (max-height: 480px) {
  [data-source-native-root][data-conversation-density="compact"] [data-composer-seat]:has([data-queue-dock]) {
    max-height: 100%;
    box-sizing: border-box;
    padding-block: 0 2px;
    --dsh-composer-dock-inset: 2px;

    [class$="_composerStack"] { min-height: 0; }
    [data-queue-dock], [data-queue-dock] > div {
      display: flex;
      flex-direction: column;
      min-height: 0;
      flex-shrink: 1;
    }
    [data-queue-dock] { max-width: 100%; min-height: 38px; }
    [data-queue-dock]:has(button[aria-expanded="true"]) { min-height: 76px; }
    [data-queue-dock] > div > button { flex: none; }
    /* Fit whole rows below the header. Reserve space for the two-line
       composer and the optional usage meter. Let flex handle extra content. */
    --tl-queue-step: 36px;
    --tl-queue-reserved: 121px;
    @media (max-height: 280px) { --tl-queue-reserved: 145px; }
    --tl-queue-meter: 0px;
    &:has([data-composer-dock] > :not([data-slot]), [data-composer-dock] [data-slot] > *) {
      --tl-queue-meter: 26px;
    }
    [data-queue-dock] ul {
      overscroll-behavior-y: contain;
      scroll-snap-type: y proximity;
    }
    [data-queue-dock] button[aria-expanded="true"] + ul {
      max-height: clamp(var(--tl-queue-step), round(down, 100vh - var(--tl-queue-reserved) - var(--tl-queue-meter), var(--tl-queue-step)), 5 * var(--tl-queue-step));
    }
    [data-queue-dock] li { scroll-snap-align: start; }
    [data-composer-dock]:not(:has(> :not([data-slot]), [data-slot] > *)) {
      min-height: 0;
      padding-block: 0;
    }
  }
}
@media (max-height: 210px) {
  [data-source-native-root][data-conversation-density="compact"] [data-composer-seat]:has([data-queue-dock]) {
    --tl-queue-step: 32px;
    --tl-queue-reserved: 113px;
    [data-queue-dock]:has(button[aria-expanded="true"]) { min-height: 64px; }
    [data-composer-card] { padding-block: 3px; }
    [data-composer-card] > [class$="_row"] { margin-top: 4px; }
    [data-queue-dock] > div > button { height: 28px; padding-block: 2px; }
    [data-queue-dock] li { min-height: 32px; gap: 4px; padding: 2px 4px; }
  }
}
/* Leave a scrollable line for the draft when the usage meter needs the
   last row in a very short pane. Restore two lines on collapse. */
@media (max-height: 184px) {
  [data-source-native-root][data-conversation-density="compact"] [data-composer-seat]:has([data-queue-dock] button[aria-expanded="true"]):has([data-composer-dock] > :not([data-slot]), [data-composer-dock] [data-slot] > *) {
    padding-block: 0;
    [data-composer-dock] { min-height: 20px; padding-block: 0; }
    [data-composer-card] { padding-block: 2px; }
    [data-input-scroll] { max-height: 1lh; }
    [data-composer-input] { min-height: 1lh; }
  }
}
</style>`
}

function compactComposerLayout(account) {
  return account ? '' : `<style>
/* Use the validated role snapshot for the native fade and input surface.
   Keep this local to compact chat. Account and popovers keep their own theme. */
html[data-tl-native-theme] [data-source-owned-role] [data-source-native-root][data-conversation-density="compact"] [data-composer-seat] {
  --dsw-alias-bg-base: var(--tl-native-panel);
}
@supports (color: light-dark(white, black)) {
  html[data-tl-native-theme] [data-source-owned-role] [data-source-native-root][data-conversation-density="compact"] [data-composer-card] {
    --dsw-specific-input-major: light-dark(#f2f5fb, #101931);
    --dsw-alias-label-primary: light-dark(#18233a, #e9efff);
    --dsw-alias-label-secondary: light-dark(#394b67, #c4d0ed);
    --dsw-alias-label-caption: light-dark(#4d5e7b, #9aa7c8);
    --dsw-alias-label-tertiary: light-dark(#536585, #9aa7c8);
    --dsw-alias-border-l2: light-dark(#b8c6de, #3a4c70);
  }
  /* The attachment glyph inherits the dark card's pale label on a light button. */
  html[data-tl-native-theme] body[data-ds-dark-theme] [data-source-owned-role]
    [data-source-native-root][data-conversation-density="compact"] [data-composer-card]
    :is(button[class$="_add"], button[class*="_add "]) {
    color: var(--dsw-alias-label-primary);
    background-color: var(--dsw-alias-border-l2);
    &:enabled:hover { background-color: color-mix(in srgb, var(--dsw-alias-border-l2) 85%, currentColor); }
  }
}
/* In a short role pane the upstream 26px cap clips line two when
   shrinking the workflow. Let the scroll box fit two lines when needed. */
@media (min-height: 144px) and (max-height: 280px) {
  [data-source-native-root][data-conversation-density="compact"] [data-composer-card] [data-input-scroll] {
    max-height: max(2lh, var(--dsh-composer-text-max-height));
  }
}
/* Keep the compact role controls on one line when the permission and
   model triggers are both present. Preserve native control hit areas. */
@media (max-width: 260px) and (max-height: 260px) {
  [data-source-native-root][data-conversation-density="compact"] [data-composer-seat] {
    --dsh-composer-side-clearance: 0px;
    padding-inline: 4px;
  }
  [data-source-native-root][data-conversation-density="compact"] [data-composer-card] {
    max-width: 100%;
    padding: 5px 6px;
  }
}
@media (max-width: 260px) and (max-height: 160px) {
  [data-source-native-root][data-conversation-density="compact"] [data-composer-seat] {
    --dsh-native-composer-padding-bottom: 2px;
  }
}
</style>`
}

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
  registerShortcutReset, registerRoleScopeCheck, roleShortcutEligible = () => false,
  brandStyle = packagedBrandStyle, localProviderHint = false,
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
  // The native grant can arrive after a logout or role rebind. Recheck
  // the enterprise session and native binding before either queue forwards.
  function promptTransport(isCurrent, signal, onSending) {
    const { transport } = resolved
    if (typeof transport.issueSceneMemoryOriginGrant !== 'function') return transport
    return {
      async issueSceneMemoryOriginGrant(event, request) {
        const grant = await transport.issueSceneMemoryOriginGrant(event, request)
        if (!grant?.token || !isCurrent() || !await resolved.verifyWorkflowBinding(isCurrent, signal)
            || !isCurrent() || grant.expiresAt <= Date.now()) return null
        return grant
      },
      forward(request) {
        onSending?.()
        return transport.forward(request)
      },
    }
  }
  // Hold only the request identity and guest lifetime. Do not capture the
  // submitted prompt or reuse the dispatch signal, which closes after ACK.
  function workflowInspector(requestId, frameEvent, version) {
    return async (sourceCurrent, signal) => {
      const isCurrent = () => !signal.aborted && version === exposure && sourceCurrent() && authorizeFrame(frameEvent)
      if (!isCurrent() || !await resolved.verifyWorkflowBinding(isCurrent, signal) || !isCurrent()) return 'unknown'
      const status = await readWorkflowStatus({ requestId, sessionId: resolved.sessionId,
        transport: promptTransport(isCurrent, signal), frameEvent, isCurrent, signal })
      return isCurrent() && await resolved.verifyWorkflowBinding(isCurrent, signal) && isCurrent() ? status : 'unknown'
    }
  }
  async function startWorkflow(text, sourceCurrent, signal, remember, onSending, onConflict, onRejected) {
    const frameEvent = { sender: guest, senderFrame: guest.mainFrame }
    const isCurrent = () => !signal.aborted && sourceCurrent() && authorizeFrame(frameEvent)
    if (!isCurrent() || typeof resolved.verifyWorkflowBinding !== 'function'
        || !await resolved.verifyWorkflowBinding(isCurrent)) return false
    const version = exposure
    return queueWorkflowTicket({ text, sessionId: resolved.sessionId,
      transport: promptTransport(isCurrent, signal, onSending), frameEvent, isCurrent, signal, onConflict, onRejected,
      onAccepted: requestId => {
        if (version === exposure && isCurrent()) remember?.(workflowInspector(requestId, frameEvent, version))
      } })
  }
  async function startSitemapDelivery(text, attemptId, sourceCurrent, signal) {
    const frameEvent = { sender: guest, senderFrame: guest.mainFrame }
    const isCurrent = () => !signal.aborted && sourceCurrent() && authorizeFrame(frameEvent)
    if (!isCurrent() || typeof resolved.verifyWorkflowBinding !== 'function') return 'not_sent'
    try {
      if (!await resolved.verifyWorkflowBinding(isCurrent) || !isCurrent()) return 'not_sent'
      return await queueSitemapDelivery({ text, attemptId, sessionId: resolved.sessionId,
        transport: promptTransport(isCurrent, signal), frameEvent, isCurrent, signal })
    } catch { return 'not_sent' }
  }
  signal.addEventListener('abort', close, { once: true })
  try {
    resolved = await nativeAssistant.open({
      ...binding, signal: guestSignal, authorizeRequest, authorizeGuest,
      recallEpoch: () => exposure,
      isRecallCurrent: purpose => active() && recallAllowed(purpose) && exactFrame(guest?.mainFrame),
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
          '<head><script>globalThis.__DSH_BOOT_READY__ = Promise.withResolvers()</script>' + await brandStyle
          + modelPickerStyle(account, localProviderHint) + modelMenuLayout(account) + compactComposerLayout(account) + compactQueueLayout(account)) : contents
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
    // TradeLoom owns application updates. The embedded preload interprets
    // undefined as no standalone updater overlay, not an update verdict.
    handle('mandatory-status', () => undefined)
    let pendingRoleCheck
    const clearShortcutKeys = attachShortcuts({
      guest, signal: guestSignal, handle, epoch: () => exposure,
      current: () => !pendingRoleCheck && active() && exactFrame(guest.mainFrame),
      // A modal can hide a still-focused role while its binding remains valid.
      visible: () => account ? accountOverlay().eligible
        : roleShortcutEligible() && (view.getVisible?.() ?? Boolean(bounds())),
      profileRoot: resolved.shortcutProfile, preloadPath: resolved.preloadPath,
    })
    registerShortcutReset?.(clearShortcutKeys)
    registerRoleScopeCheck?.(async () => {
      if (!active()) return
      const version = exposure
      const current = () => pendingRoleCheck === current && version === exposure
        && active() && exactFrame(guest.mainFrame)
      pendingRoleCheck = current
      clearShortcutKeys()
      let valid = false
      try {
        valid = await resolved.verifyWorkflowBinding(current, AbortSignal.any([
          guestSignal, AbortSignal.timeout(8000),
        ]))
      } catch { /* Unknown authority cannot resume input. */ }
      if (pendingRoleCheck !== current) return
      if (valid !== true || !current()) return expire()
      pendingRoleCheck = undefined
    })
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
    handle('native-surface-mounted', async (event, value) => {
      if (!value || Object.keys(value).length !== Object.keys(descriptor).length
          || !Object.entries(descriptor).every(([key, expected]) => value[key] === expected)) {
        throw new Error('Invalid assistant mount acknowledgement')
      }
      // The role may have changed while the renderer retained its session.
      // Confirm the original binding before exposing it, just as on resume.
      if (!account) {
        const version = exposure
        const valid = () => version === exposure && authorizeFrame(event)
        const check = AbortSignal.any([guestSignal, AbortSignal.timeout(8000)])
        let verified = false
        try {
          verified = typeof resolved.verifyWorkflowBinding === 'function'
            && await resolved.verifyWorkflowBinding(valid, check)
            && valid() && !check.aborted && await authorized()
        } catch { /* A failed lookup cannot confirm this role. */ }
        if (!verified || !valid() || check.aborted) {
          if (valid()) expire()
          throw new Error('Assistant mount binding unavailable')
        }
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
          pendingRoleCheck = undefined
          clearShortcutKeys()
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
    }, accountTheme ? { setPreference: setAccountTheme, needsReattach: accountTheme.needsReattach, verify: authorized } : undefined)
    await guest.loadURL(guestURL)
    if (!alive() || (!suspended && !await authorized() && !suspended)) throw new Error('Assistant guest authority expired')
  } catch {
    try { if (!guestSignal.aborted) failed() } finally { close() }
  }
}

module.exports = { attachAssistantGuest, loadBrandStyle }
