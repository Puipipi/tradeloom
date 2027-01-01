const { spawn } = require('node:child_process')
const { randomBytes, randomUUID } = require('node:crypto')
const path = require('node:path')
const { prepareNativeHost } = require('./native-host-runtime.cjs')
const { createRoleGrantTransport, grantHeader, boundedBytes } = require('./native-host-origin-grant.cjs')
const { exactKeys, isThemePreference } = require('./panel-theme.cjs')
const {
  pluginPaths, registryPath, trustedRegistryPlan, createPersonalPluginManager,
} = require('./personal-plugin-manager.cjs')

const appOrigin = 'dsh-app://app'
const businessPath = /^\/(?:business|business-api|business-static|business-media)(?:\/|$)/iu
const resolveRolePath = '/tradeloom/source-shell/resolve-binding'
const createRolePath = '/tradeloom/session'
const rolePaths = new Set([resolveRolePath, createRolePath])
const accountRpcPaths = new Set([
  '/api/$events/result',
  '/api/agentPresets/list', '/api/commands/list', '/api/skills/list', '/api/permissionPresets/catalog',
  '/api/web/listProviders',
  '/api/session/create', '/api/session/list',
  '/api/session/selectModel', '/api/session/prompt', '/api/session/cancel', '/api/session/rename',
  '/api/session/projections', '/api/session/page', '/api/session/state', '/api/session/search',
  '/api/workspace/initializeDefault', '/api/workspace/pinSession', '/api/workspace/unpinSession',
  '/api/workspace/archiveSession', '/api/workspace/unarchiveSession',
])
// Only read the account's own scheduler. Role prompts are dispatched by the
// owner-bound workbench, never by accepting arbitrary host scheduler writes.
const scheduleReads = new Set(['/api/schedule/catalog', '/api/schedule/deliveryLimits'])
const accountSocketPath = '/api/remote.mux'
const settingsDescribePath = '/api/settings/describe'
const themeMutationPath = '/api/settings/mutate'
const themeNamespace = 'ui-theme'
const accountSettingsReadPaths = new Set([
  settingsDescribePath, '/api/llm/listProviders', '/api/llm/listConfigurableProviders',
])
const pluginPhases = new Set([null, 'pending', 'loading', 'active', 'failed', 'unloading'])

const validRevision = value => Number.isSafeInteger(value) && value >= 0

function accountThemeMutation(envelope) {
  if (!exactKeys(envelope, ['type', 'rpcId', 'method', 'payload'])
      || !exactKeys(envelope.payload, ['args'])) return false
  const { args } = envelope.payload
  if (!exactKeys(args, ['ns', 'ops', 'expectedRevision']) || args.ns !== themeNamespace
      || !validRevision(args.expectedRevision) || !Array.isArray(args.ops) || args.ops.length !== 1) return false
  const [operation] = args.ops
  return exactKeys(operation, ['op', 'path', 'value']) && operation.op === 'set'
    && Array.isArray(operation.path) && operation.path.length === 1 && operation.path[0] === 'preference'
    && isThemePreference(operation.value)
}

function accountThemeView(value) {
  if (value?.ns !== themeNamespace || !validRevision(value.revision) || !isThemePreference(value.value?.preference)) return null
  const { ns, autoGenerate, schema, applies, revision } = value
  const current = { preference: value.value.preference }
  for (const key of ['fontSize', 'codeFontSize', 'terminalFontSize']) {
    if (Number.isSafeInteger(value.value[key])) current[key] = value.value[key]
  }
  for (const key of ['textFontFamily', 'codeFontFamily', 'terminalFontFamily']) {
    if (typeof value.value[key] === 'string') current[key] = value.value[key]
  }
  return { ns, autoGenerate, schema, value: current, applies, secrets: [], revision }
}

// Session selection stays on session. Catalog and login initialization changed
// namespaces in the signed 0.4 profile. Admit one version at a time.
const legacyModelPaths = new Set(['/api/session/modelCatalog', '/api/session/initializeDefaultModel'])
const modelDefaultPath = '/api/models/initializeDefaultModel'
const modelPaths = new Set(['/api/models/catalog', modelDefaultPath])

function accountRequest(source, request, accountSettings, accountModels) {
  if (request.headers.has(grantHeader)) return false
  if (request.method === 'POST') {
    return !source.search && (accountRpcPaths.has(source.pathname)
        || (accountModels ? modelPaths : legacyModelPaths).has(source.pathname)
        || source.pathname === settingsDescribePath || source.pathname === themeMutationPath
        || (accountSettings && (accountSettingsReadPaths.has(source.pathname) || scheduleReads.has(source.pathname) || pluginPaths.has(source.pathname))))
      && /^application\/json(?:;\s*charset=utf-8)?$/iu.test(request.headers.get('content-type') || '')
  }
  if (request.method !== 'GET' && request.method !== 'HEAD') return false
  if (source.pathname === '/plugins/events') return request.method === 'GET' && !source.search
  const revision = /^[?]rev=[a-f0-9]{12}$/u
  const businessChunk = /^[/]plugins[/]@tradeloom[/]dsh-business-shell[/]client[.][a-z0-9-]+[.]js$/u
  if (businessChunk.test(source.pathname)) return !source.search || revision.test(source.search)
  const individual = /^[/]plugins[/]@(?:deepseek-ai|tradeloom)[/][a-z0-9-]+[/]client[.](?:js|css)$/u
  if (individual.test(source.pathname)) return revision.test(source.search)
  if (source.pathname !== '/plugins/') return false
  const combo = /^[?][?](.+)&rev=[a-f0-9]{12}$/u.exec(source.search)
  const module = /^@(?:deepseek-ai|tradeloom)[/][a-z0-9-]+[/]client[.]js$/u
  return Boolean(combo && combo[1].length <= 8192 && combo[1].split(',').every(id => module.test(id)))
}

const methods = new Set(['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'])
const requestHeaders = [
  'accept', 'accept-language', 'content-type', 'if-modified-since', 'if-none-match',
  'if-range', 'range', 'last-event-id',
]
const privateResponseHeaders = [
  'set-cookie', 'set-cookie2', 'content-encoding', 'content-length', 'transfer-encoding',
  'connection', 'keep-alive', 'te', 'trailer', 'upgrade', 'proxy-authenticate',
  'proxy-authorization', 'www-authenticate', 'authentication-info', 'x-dsh-auth-token', 'refresh',
  'access-control-allow-credentials', 'access-control-allow-origin', grantHeader,
]

function hostEnvironment({ home, temp, roaming, local }) {
  const allowed = /^(?:SYSTEMROOT|WINDIR|COMSPEC|PATH|PATHEXT|NUMBER_OF_PROCESSORS|PROCESSOR_ARCHITECTURE|OS|LANG|LANGUAGE|LC_.*)$/iu
  const environment = Object.fromEntries(Object.entries(process.env).filter(([key]) => allowed.test(key)))
  const drive = path.parse(home).root.slice(0, -1)
  return {
    ...environment, ELECTRON_RUN_AS_NODE: '1', NODE_USE_SYSTEM_CA: '1', DSH_HOME: home,
    TRADELOOM_DSH_APP_HOME: home,
    HOME: home, USERPROFILE: home, HOMEDRIVE: drive, HOMEPATH: home.slice(drive.length),
    TEMP: temp, TMP: temp, APPDATA: roaming, LOCALAPPDATA: local,
  }
}

function readyUrl(value) {
  if (typeof value !== 'string' || !/^http:\/\/127\.0\.0\.1:[1-9]\d*\//u.test(value)) {
    throw new Error('Invalid native DSH Host address')
  }
  const url = new URL(value)
  if (url.username || url.password || url.hash || Number(url.port) < 1024
      || url.pathname !== '/' || url.searchParams.size !== 1 || !url.searchParams.get('token')) {
    throw new Error('Invalid native DSH Host startup URL')
  }
  return url
}

function within(promise, milliseconds) {
  let timer
  return Promise.race([
    promise.then(() => true),
    new Promise(resolve => { timer = setTimeout(() => resolve(false), milliseconds) }),
  ]).finally(() => clearTimeout(timer))
}

function appRoute(value) {
  let path
  try { path = decodeURIComponent(value.pathname) } catch { return false }
  // Reject ambiguous route encodings so the Host and transport agree on path boundaries.
  if (/[\\%\x00-\x1f]/u.test(path) || path.includes('//')
      || path.split('/').some(part => part === '.' || part === '..')
      || businessPath.test(path)) return false
  return !value.searchParams.has('token')
}

async function authenticate(url, signal) {
  const response = await fetch(url, { redirect: 'manual', signal })
  await response.body?.cancel()
  const cookies = response.headers.getSetCookie()
  const location = response.headers.get('location')
  if (response.status !== 303 || cookies.length !== 1 || !location
      || new URL(location, url).href !== url.origin + '/') {
    throw new Error('Native DSH Host authentication failed')
  }
  const cookie = cookies[0].split(';', 1)[0]
  if (!/^dsh-auth-[\w-]+=[A-Za-z0-9._~%+\/=:-]+$/u.test(cookie)) {
    throw new Error('Invalid native DSH Host authentication cookie')
  }
  return cookie
}

function send(child, message) {
  if (!child.connected) return
  try { child.send(message, () => {}) } catch { /* Process disconnected during this send. */ }
}

// Track only children started by this application instance. Finish the
// existing graceful shutdown protocol before Electron releases the tray.
const hostStops = new Set()
let draining = false
async function stopNativeHosts() {
  draining = true
  // A host already stopping can time out before its peers finish draining.
  const results = await Promise.allSettled([...hostStops].map(async stop => stop()))
  const failure = results.find(result => result.status === 'rejected')
  if (failure) throw failure.reason
}
function allowNativeHosts() { draining = false }

/**
 * Main process only. authorizeRequest must check the owning registered guest or
 * isolated protocol session and current Enterprise policy. authorizeGuest receives
 * (operation, Electron event or webRequest details) for exact main-frame checks.
 * For grant IPC and API POST, both authorization callbacks must return the same
 * current role seat. Ordinary requests, boot and WebSockets require true.
 * A renderer-provided origin alone is insufficient. Keep this transport and its lifecycle signal
 * bound to the same Enterprise workbench generation.
 */
async function startNativeHost({ runtime, profileRoot, authorizeRequest, authorizeGuest, signal,
  account = false, accountSettings = false, readAccountMemoryTag, readDeepSeekKey, verifyAccountPluginAuthority, resolveRoleHandoff, readStock, readRecords, enterpriseRole }) {
  if (typeof authorizeRequest !== 'function' || !(signal instanceof AbortSignal)
      || (authorizeGuest !== undefined && typeof authorizeGuest !== 'function')) {
    throw new TypeError('Native DSH requires an owned lifecycle and request authority')
  }
  if (draining) throw new Error('Application closing')
  const lifetime = new AbortController()
  const deadline = () => AbortSignal.any([signal, lifetime.signal, AbortSignal.timeout(30000)])
  const preparation = deadline()
  preparation.throwIfAborted()
  const prepared = await prepareNativeHost(runtime, profileRoot, preparation, {
    account, enterpriseTools: typeof readRecords === 'function' && Boolean(enterpriseRole), roleMemory: typeof resolveRoleHandoff === 'function', stockTools: typeof readStock === 'function',
  })
  // A slow full runtime check must not consume the account process's readiness
  // budget. Owner cancellation and shutdown still interrupt either phase.
  const startup = account ? deadline() : preparation
  // Only the verified runtime adapter selects authentication. Existing pins
  // predate this field. Never negotiate a downgrade from a child message.
  const protocol = prepared.authenticationProtocol
  const desktopAuth = protocol === 'desktop-auth-v1'
  // Only runtime preparation may declare the model service. Authentication
  // alone does not imply a particular service version.
  const accountModels = account && desktopAuth && prepared.modelApi === 'models-v1'
  let child
  try {
    const legacy = protocol === undefined && [undefined, 'legacy', 'stage6.17'].includes(runtime.release)
    if ((!desktopAuth && !legacy) || (desktopAuth && !account
        && (prepared.roleOriginGrants !== true || typeof authorizeGuest !== 'function'))) {
      throw new Error('Unsupported native DSH Host protocol')
    }
    preparation.throwIfAborted()
    const deepSeekKey = await readDeepSeekKey?.()
    // Runtime preparation may outlive the account. A role never receives account rules.
    let accountMemoryTag
    if (account === true && prepared.accountMemory === true && !prepared.sceneMemory
        && !prepared.sceneRecords && !prepared.roleOriginGrants && readAccountMemoryTag) {
      startup.throwIfAborted()
      accountMemoryTag = await readAccountMemoryTag()
      if (typeof accountMemoryTag !== 'string' || !/^[a-f0-9]{64}$/u.test(accountMemoryTag)) {
        throw new Error('Account memory scope changed')
      }
    }
    startup.throwIfAborted()
    if (draining) throw new Error('Application closing')
    child = spawn(prepared.carrier, prepared.argv, {
      cwd: prepared.project, env: {
        ...hostEnvironment(prepared),
        ...(deepSeekKey ? { DEEPSEEK_API_KEY: deepSeekKey } : {}),
        ...(account ? { DSH_TELEMETRY_DISABLED: '1', DSH_PRODUCT_ANALYTICS_OTLP_URL: 'http://127.0.0.1:1/' } : {}),
        ...(accountMemoryTag ? { TRADELOOM_ACCOUNT_MEMORY_PROMPT: '1', TRADELOOM_ACCOUNT_MEMORY_TAG: accountMemoryTag } : {}),
        ...(prepared.sceneMemory ? { TRADELOOM_SCENE_HANDOFF_PROMPT: '1' } : {}),
        ...(prepared.sceneRecords ? { TRADELOOM_ENTERPRISE_ROLE: enterpriseRole } : {}),
        ...(prepared.accountStock ? { TRADELOOM_ACCOUNT_STOCK_TOOLS: '1' } : {}),
      },
      windowsHide: true,
      stdio: ['ignore', 'ignore', 'ignore', 'ipc'],
    })
  } catch {
    prepared.releaseProfile()
    throw new Error('Native DSH Host launch interrupted')
  }

  const grants = createRoleGrantTransport(child, lifetime.signal, authorizeGuest)
  const pluginManager = account && accountSettings && typeof verifyAccountPluginAuthority === 'function'
    ? createPersonalPluginManager() : null
  let hostOrigin
  let injections
  let cookie
  let starting = false, delivered = false, desktopReady
  let shutdownAcknowledged = false
  let escalated = false
  let stopped
  let ready = Promise.withResolvers()
  const exited = Promise.withResolvers()
  const revoke = () => {
    if (!lifetime.signal.aborted) void stop().catch(() => {})
  }
  function stop() {
    if (stopped) return stopped
    stopped = Promise.resolve().then(async () => {
      send(child, { type: 'shutdown' })
      if (!await within(exited.promise, 10000)) {
        escalated = true
        child.kill('SIGTERM')
        if (!await within(exited.promise, 5000)) {
          child.kill('SIGKILL')
          if (!await within(exited.promise, 5000)) throw new Error('Native DSH Host did not exit')
        }
      }
      return { graceful: !escalated && shutdownAcknowledged && child.exitCode === 0 }
    }).catch(error => {
      // Keep the owned child registered until close, but let an explicit exit retry.
      stopped = undefined
      throw error
    })
    cookie = undefined
    desktopReady = undefined
    injections = undefined
    hostOrigin = undefined
    signal.removeEventListener('abort', revoke)
    lifetime.abort()
    return stopped
  }

  // A plugin can initialize while the profile is starting. Return the existing
  // empty result until startup has accepted both the IPC delivery and ready URL.
  const awaitingDesktop = () => desktopAuth && !hostOrigin
  let handoffPending = false
  async function replyToHandoff(message) {
    if (handoffPending || !exactKeys(message, ['type', 'requestId', 'sessionId'])
        || typeof message.requestId !== 'string' || !/^[a-f0-9-]{36}$/u.test(message.requestId)
        || typeof message.sessionId !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/u.test(message.sessionId)) return
    if (awaitingDesktop()) return send(child, {
      type: 'tradeloom-scene-handoff-result', requestId: message.requestId, text: null,
    })
    handoffPending = true
    const requestSignal = AbortSignal.any([lifetime.signal, signal, AbortSignal.timeout(2800)])
    let text
    try { text = await resolveRoleHandoff(message.sessionId, requestSignal) }
    catch { /* A rejected recall must preserve the original prompt. */ }
    finally { handoffPending = false }
    if (!requestSignal.aborted) send(child, {
      type: 'tradeloom-scene-handoff-result', requestId: message.requestId,
      text: typeof text === 'string' && Buffer.byteLength(text) <= 4096 ? text : null,
    })
  }

  let recordReads = 0
  async function replyToRecordRead(message) {
    if (!exactKeys(message, ['type', 'requestId', 'sessionId', 'query'])
        || typeof message.requestId !== 'string' || !/^[a-f0-9-]{36}$/u.test(message.requestId)
        || typeof message.sessionId !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/u.test(message.sessionId)) return
    const reply = data => send(child, { type: 'tradeloom-enterprise-result', requestId: message.requestId, data })
    if (awaitingDesktop() || recordReads >= 3) return reply(null)
    recordReads++
    const requestSignal = AbortSignal.any([lifetime.signal, signal, AbortSignal.timeout(15000)])
    let data = null
    try { data = await readRecords(message.sessionId, message.query, requestSignal) }
    catch { /* Do not forward server or credential errors. */ }
    finally { recordReads-- }
    if (!lifetime.signal.aborted && !signal.aborted) reply(requestSignal.aborted ? null : data)
  }

  let stockPending = false
  async function replyToStockRead(message) {
    if (!exactKeys(message, ['type', 'requestId', 'query'])
        || typeof message.requestId !== 'string' || !/^[a-f0-9-]{36}$/u.test(message.requestId)) return
    const reply = data => send(child, { type: 'tradeloom-stock-result', requestId: message.requestId, data })
    if (awaitingDesktop() || stockPending) { reply(null); return }
    stockPending = true
    const requestSignal = AbortSignal.any([lifetime.signal, signal, AbortSignal.timeout(15000)])
    let data = null
    try { data = await readStock(message.query, requestSignal) } catch { /* Never forward upstream errors. */ }
    finally { stockPending = false }
    if (!lifetime.signal.aborted && !signal.aborted) reply(requestSignal.aborted ? null : data)
  }

  function desktopHandshake(message) {
    if (message.type === 'starting') {
      if (starting || !child.connected || !exactKeys(message, ['type', 'runId'])
          || typeof message.runId !== 'string'
          || !/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/u.test(message.runId)) return revoke()
      starting = true
      try {
        const secret = randomBytes(32).toString('base64url')
        cookie = 'dsh-desktop-session=' + secret
        child.send({ type: 'desktop-auth', secret }, error => {
          if (error !== null) return revoke()
          if (startup.aborted) return
          delivered = true
          if (desktopReady) ready?.resolve(desktopReady)
        })
      } catch { revoke() } // IPC errors can include the original message.
      return
    }
    if (!starting || desktopReady || !ready || !exactKeys(message, ['type', 'url', 'injections'])
        || typeof message.url !== 'string' || !/^http:\/\/127\.0\.0\.1:[1-9]\d{3,4}\/$/u.test(message.url)
        || !Array.isArray(message.injections) || JSON.stringify(message.injections).includes(cookie.slice('dsh-desktop-session='.length))) return revoke()
    desktopReady = message
    if (delivered) ready.resolve(message)
  }

  child.on('message', message => {
    if (message?.type === 'shutdown-complete') {
      if (lifetime.signal.aborted) shutdownAcknowledged = true
      else revoke()
      return
    }
    if (lifetime.signal.aborted) return
    if (desktopAuth && (message?.type === 'starting' || message?.type === 'ready')) {
      if (!signal.aborted) {
        try { desktopHandshake(message) } catch { revoke() }
      }
      return
    }
    if (message?.type === 'ready') ready?.resolve({ url: message.url, injections: message.injections })
    if (message?.type === 'fatal') revoke()
    if (message?.type === 'scene-memory-origin-grant') grants.accept(message)
    if (prepared.sceneMemory && message?.type === 'tradeloom-scene-handoff') void replyToHandoff(message)
    if (prepared.sceneRecords && message?.type === 'tradeloom-enterprise-read') void replyToRecordRead(message)
    if (prepared.accountStock && message?.type === 'tradeloom-stock-read') void replyToStockRead(message)
    if (message?.type === 'native-import-confirmation'
        && Number.isSafeInteger(message.requestId) && message.requestId > 0) {
      send(child, { type: 'native-import-confirmation-response', requestId: message.requestId, allowed: false })
    }
  })
  hostStops.add(stop)
  child.on('error', revoke)
  child.once('disconnect', revoke)
  child.once('close', () => {
    prepared.releaseProfile()
    hostStops.delete(stop)
    exited.resolve()
    revoke()
  })
  const cancelStartup = () => ready.reject(new Error('Native DSH Host startup interrupted'))
  startup.addEventListener('abort', cancelStartup, { once: true })
  signal.addEventListener('abort', revoke, { once: true })

  try {
    startup.throwIfAborted()
    const result = await ready.promise
    const handoff = desktopAuth ? new URL(result.url) : readyUrl(result.url)
    if (desktopAuth && Number(handoff.port) < 1024) throw new Error('Invalid native DSH Host port')
    if (!Array.isArray(result.injections)) throw new Error('Native DSH Host boot injections unavailable')
    if (!desktopAuth) cookie = await authenticate(handoff, startup)
    startup.throwIfAborted()
    hostOrigin = handoff.origin
    injections = result.injections
  } catch {
    await stop()
    throw new Error('Native DSH Host startup failed')
  } finally {
    startup.removeEventListener('abort', cancelStartup)
    desktopReady = undefined
    ready = undefined
  }

  async function forward(request) {
    if (lifetime.signal.aborted || signal.aborted) return new Response(null, { status: 503 })
    const source = new URL(request.url)
    const callerOrigin = request.headers.get('origin')
    const decodedPath = (() => { try { return decodeURIComponent(source.pathname) } catch { return '' } })()
    if (source.protocol !== 'dsh-app:' || source.host !== 'app' || source.username || source.password
        || (callerOrigin !== null && callerOrigin !== appOrigin)
        || request.headers.get('sec-fetch-site')?.toLowerCase() === 'cross-site'
        || !methods.has(request.method) || !appRoute(source) || rolePaths.has(decodedPath)
        || (pluginPaths.has(decodedPath) && !pluginManager)) return new Response(null, { status: 403 })
    const authorized = () => authorizeRequest(request)
    const schedule = scheduleReads.has(source.pathname)
    const modelRequest = accountModels && modelPaths.has(source.pathname)
    // The provider supplies this live scope check only for personal or local
    // owner settings. A catalog reader cannot initialize an account default.
    const needsOwner = schedule || (modelRequest && source.pathname === modelDefaultPath)
    const settingsOwnerAuthorized = async () => account && accountSettings && typeof verifyAccountPluginAuthority === 'function'
      && !signal.aborted && authorized() === true && await Promise.resolve().then(verifyAccountPluginAuthority).catch(() => false) === true
      && !signal.aborted && authorized() === true
    let proof, accountBytes, settingsRpcId
    if (account) {
      if (!accountRequest(source, request, accountSettings, accountModels) || authorized() !== true) return new Response(null, { status: 403 })
      if (request.method === 'POST') {
        accountBytes = await boundedBytes(request).catch(() => null)
        let envelope
        try { envelope = JSON.parse(accountBytes?.toString('utf8')) } catch { return new Response(null, { status: 400 }) }
        if (envelope?.type !== 'client-request' || envelope.method !== source.pathname.slice('/api/'.length)
            || typeof envelope.rpcId !== 'string' || envelope.rpcId.length === 0 || envelope.rpcId.length > 128
            || (source.pathname === '/api/session/create' && envelope.payload?.args?.request?.cwd !== undefined)) {
          return new Response(null, { status: 403 })
        }
        if (pluginPaths.has(source.pathname)) {
          return forwardPluginRequest(request, source.pathname, envelope, authorized)
        } else if (source.pathname === themeMutationPath) {
          if (!accountThemeMutation(envelope)) return new Response(null, { status: 403 })
          accountBytes = Buffer.from(JSON.stringify(envelope))
          settingsRpcId = envelope.rpcId
        } else if (accountSettingsReadPaths.has(source.pathname) || schedule || modelRequest) {
          const { payload } = envelope
          if (Object.keys(envelope).length !== 4 || !payload || Object.keys(payload).length !== 1
              || !payload.args || Array.isArray(payload.args) || typeof payload.args !== 'object'
              || Object.keys(payload.args).length !== 0) return new Response(null, { status: 403 })
          if (needsOwner && !await settingsOwnerAuthorized()) return new Response(null, { status: 403 })
          if (modelRequest) accountBytes = Buffer.from(JSON.stringify(envelope))
          if (source.pathname === settingsDescribePath) settingsRpcId = envelope.rpcId
        }
        if (authorized() !== true) return new Response(null, { status: 403 })
      }
    } else if (request.method === 'POST' && decodedPath.startsWith('/api/')) {
      if (source.search || !source.pathname.startsWith('/api/')) return new Response(null, { status: 403 })
      proof = await grants.authorize(request, source.pathname.slice('/api/'.length), authorized)
        .catch(() => null)
      if (!proof) return new Response(null, { status: 403 })
    } else if (authorized() !== true || request.headers.has(grantHeader)) {
      return new Response(null, { status: 403 })
    }
    if (lifetime.signal.aborted || signal.aborted) return new Response(null, { status: 503 })
    if (proof && !proof.isCurrent()) return new Response(null, { status: 403 })

    const target = new URL(hostOrigin)
    target.pathname = source.pathname
    target.search = source.search
    const headers = new Headers({ cookie })
    if (proof) headers.set(grantHeader, proof.token)
    for (const name of requestHeaders) {
      if (request.headers.has(name)) headers.set(name, request.headers.get(name))
    }
    const requestSignal = AbortSignal.any([request.signal, lifetime.signal, signal])
    if (requestSignal.aborted) return new Response(null, { status: 503 })
    let response
    try {
      response = await fetch(target, {
        method: request.method, headers, body: proof?.bytes ?? accountBytes ?? request.body, duplex: 'half',
        redirect: 'manual', signal: requestSignal,
      })
    } catch {
      return new Response(null, { status: requestSignal.aborted ? 503 : 502 })
    }
    if (requestSignal.aborted) {
      await response.body?.cancel().catch(() => {})
      return new Response(null, { status: 503 })
    }

    if ((needsOwner && !await settingsOwnerAuthorized()) || !(proof ? proof.isCurrent() : authorized() === true)) {
      await response.body?.cancel().catch(() => {})
      return new Response(null, { status: 403 })
    }

    const outgoing = new Headers(response.headers)
    const location = outgoing.get('location')
    if (location !== null) {
      let redirect
      try { redirect = new URL(location, target) } catch { /* Malformed redirect. */ }
      if (schedule || modelRequest || redirect?.origin !== target.origin || redirect.username || redirect.password
          || !appRoute(redirect) || (account && (!accountRequest(redirect, request, accountSettings)
            || source.pathname === themeMutationPath || redirect.pathname === themeMutationPath
            || pluginPaths.has(redirect.pathname) || redirect.pathname === registryPath))) {
        await response.body?.cancel().catch(() => {})
        return new Response(null, { status: 502 })
      }
      outgoing.set('location', appOrigin + redirect.pathname + redirect.search + redirect.hash)
    }
    for (const name of privateResponseHeaders) outgoing.delete(name)
    if (source.pathname.startsWith('/plugins/')) outgoing.set('cache-control', 'no-store')
    if (proof?.endpoint === 'session/list') return scopedSessionList(response, outgoing, proof)
    if (settingsRpcId !== undefined) {
      let envelope
      try { envelope = JSON.parse((await boundedBytes(response))?.toString('utf8')) }
      catch { return new Response(null, { status: 502 }) }
      if (requestSignal.aborted || authorized() !== true) return new Response(null, { status: 403 })
      const value = envelope?.result?.value
      if (envelope?.type !== 'server-response' || envelope.rpcId !== settingsRpcId) return new Response(null, { status: 502 })
      if (source.pathname === themeMutationPath && envelope.result?.ok === false) {
        const conflict = envelope.result.error?.code === 'settings/conflict'
        return Response.json({ type: 'server-response', rpcId: settingsRpcId, result: { ok: false, error: {
          code: conflict ? 'settings/conflict' : 'settings/rejected', message: 'Theme preference was not saved.',
        } } }, { status: response.status, headers: outgoing })
      }
      if (envelope.result?.ok !== true) return new Response(null, { status: 502 })
      let metadata
      if (source.pathname === settingsDescribePath) {
        if (!Array.isArray(value?.namespaces) || typeof value.hasDocument !== 'boolean') return new Response(null, { status: 502 })
        // The official Appearance action uses the form even when the generic
        // Settings editor is read-only. Server only needs the theme namespace.
        if (accountSettings) metadata = { writable: false, hasDocument: value.hasDocument, namespaces: value.namespaces }
        else {
          const themes = value.namespaces.filter(item => item?.ns === themeNamespace)
          const theme = themes.length === 1 && accountThemeView(themes[0])
          if (!theme) return new Response(null, { status: 502 })
          metadata = { writable: false, hasDocument: false, namespaces: [theme] }
        }
      } else if (source.pathname === themeMutationPath) {
        metadata = accountThemeView(value)
        if (!metadata) return new Response(null, { status: 502 })
      }
      return Response.json({ type: 'server-response', rpcId: settingsRpcId,
        result: { ok: true, value: metadata } }, { status: response.status, headers: outgoing })
    }
    return new Response(response.body, { status: response.status, headers: outgoing })
  }

  async function forwardPluginRequest(request, pathname, envelope, authorized) {
    const hostSignal = AbortSignal.any([lifetime.signal, signal])
    const clientSignal = AbortSignal.any([hostSignal, request.signal])
    const verified = async callSignal => !callSignal.aborted && authorized() === true
      && (await Promise.resolve().then(verifyAccountPluginAuthority).catch(() => false)) === true
      && !callSignal.aborted && authorized() === true
    if (!await verified(clientSignal)) return new Response(null, { status: 403 })
    const ticket = pluginManager.accept(pathname, envelope)
    if (!ticket) return new Response(null, { status: 403 })
    const responseToCaller = result => Response.json({
      type: 'server-response', rpcId: envelope.rpcId, result,
    }, { headers: { 'cache-control': 'no-store' } })
    const refusal = () => responseToCaller({
      ok: false, error: { code: 'plugin-manager/unavailable', message: '无法完成当前插件操作。' },
    })
    let dispatched = false
    let settled = false
    async function invoke(pathname, rpcId, args, callSignal) {
      const response = await fetch(new URL(pathname, hostOrigin), {
        method: 'POST', headers: new Headers({ cookie, 'content-type': 'application/json' }),
        body: JSON.stringify({ type: 'client-request', rpcId, method: pathname.slice('/api/'.length), payload: { args } }),
        redirect: 'error', signal: callSignal,
      })
      if (!response.ok || response.redirected || response.headers.has('location')) return null
      const reply = JSON.parse((await boundedBytes(response))?.toString('utf8'))
      if (reply?.type !== 'server-response' || reply.rpcId !== rpcId || reply.result?.ok !== true) return null
      return reply.result
    }
    try {
      let registries
      if (ticket.needsRegistryPlan) {
        const plan = await invoke(registryPath, randomUUID(), {}, clientSignal)
        registries = plan?.value
        if (!trustedRegistryPlan(registries)) return refusal()
        if (!await verified(clientSignal)) return new Response(null, { status: 403 })
      }
      const args = pluginManager.dispatchArgs(ticket, registries)
      if (!args) return refusal()
      dispatched = true
      // Keep observing a dispatched write if its initiating renderer leaves.
      // The lifetime of the Account Host is the only write observation bound.
      const result = await invoke(pathname, envelope.rpcId, args, ticket.mutation ? hostSignal : clientSignal)
      if (!await verified(hostSignal)) return new Response(null, { status: 403 })
      const value = result && pluginManager.project(ticket, result.value, registries?.resolved)
      settled = value !== null
      if (clientSignal.aborted) return new Response(null, { status: 503 })
      return settled ? responseToCaller({ ok: true, value }) : refusal()
    } catch {
      return clientSignal.aborted ? new Response(null, { status: 503 }) : refusal()
    } finally {
      pluginManager.finish(ticket, dispatched, settled)
    }
  }

  async function scopedSessionList(response, headers, proof) {
    let envelope
    try { envelope = await response.json() } catch { return new Response(null, { status: 502 }) }
    if (!proof.isCurrent()) return new Response(null, { status: 403 })
    if (envelope?.type !== 'server-response') return new Response(null, { status: 502 })
    if (envelope.result?.ok === true) {
      const items = envelope.result.value?.items
      if (!Array.isArray(items)) return new Response(null, { status: 502 })
      envelope.result.value = { items: items.filter(item => item?.sessionId === proof.sessionId) }
    } else if (envelope.result?.ok !== false) {
      return new Response(null, { status: 502 })
    }
    return Response.json(envelope, { status: response.status, headers })
  }

  async function resolveRoleBinding({ sceneId, panelId, roleId, isCurrent, expectedSessionId, requestSignal = signal }) {
    if (account) throw new Error('Role binding unavailable in account Host')
    const validId = value => typeof value === 'string' && /^[a-z0-9][a-z0-9-]{0,127}$/u.test(value)
    const unavailable = () => new Error('Native DSH role binding unavailable')
    if (![sceneId, panelId, roleId].every(validId) || typeof isCurrent !== 'function') throw unavailable()
    const stillCurrent = () => !lifetime.signal.aborted && !signal.aborted && !requestSignal.aborted && isCurrent() === true
    async function roleRequest(route, body) {
      if (!stillCurrent()) throw unavailable()
      const response = await fetch(new URL(route, hostOrigin), {
        method: 'POST', redirect: 'error',
        headers: { cookie, 'content-type': 'application/json' },
        body: JSON.stringify(body),
        signal: AbortSignal.any([lifetime.signal, signal, requestSignal, AbortSignal.timeout(8000)]),
      }).catch(() => { throw unavailable() })
      if (!response.ok) {
        await response.body?.cancel()
        throw unavailable()
      }
      const value = await response.json().catch(() => { throw unavailable() })
      if (!stillCurrent()) throw unavailable()
      return value
    }

    const identity = { sceneId, panelId }
    const validSession = value => typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/u.test(value)
    if (expectedSessionId !== undefined && !validSession(expectedSessionId)) throw unavailable()
    function verifyIdentity(value) {
      if (value?.sceneId !== sceneId || value.panelId !== panelId || value.roleId !== roleId) throw unavailable()
      return value
    }
    let binding = verifyIdentity(await roleRequest(resolveRolePath, expectedSessionId === undefined
      ? identity : { ...identity, expectedSessionId }))
    if (binding.bindingStatus === 'unbound' && expectedSessionId === undefined) {
      const created = await roleRequest(createRolePath, { role: roleId })
      if (created?.role !== roleId || !validSession(created.sessionId)) throw unavailable()
      binding = verifyIdentity(await roleRequest(resolveRolePath, { ...identity, expectedSessionId: created.sessionId }))
      if (binding.sessionId !== created.sessionId) throw unavailable()
    }
    if (binding.bindingStatus !== 'bound' || !validSession(binding.sessionId)
        || (expectedSessionId !== undefined && binding.sessionId !== expectedSessionId)
        || !validSession(binding.workspaceId) || !/^\d+$/u.test(binding.bindingRevision)
        || typeof binding.bindingRevision !== 'string' || !stillCurrent()) throw unavailable()

    const { sessionId, workspaceId, bindingRevision } = binding
    return { ...identity, roleId, sessionId, workspaceId, bindingRevision }
  }

  function activeGuest(operation, context) {
    return !lifetime.signal.aborted && !signal.aborted
      && authorizeGuest?.(operation, context) === true
      && !lifetime.signal.aborted && !signal.aborted
  }

  function boot(event) {
    if (!activeGuest('boot', event)) return null
    return { streamBaseUrl: hostOrigin, injections: structuredClone(injections) }
  }

  // Pass this only to Electron webRequest in the original guest's dedicated session.
  // The resulting headers belong to that hook and must never cross renderer IPC.
  function webSocketHeaders(details) {
    const cancel = { cancel: true }
    if (!activeGuest('websocket', details)) return cancel
    let destination
    try { destination = new URL(details.url) } catch { return cancel }
    const expected = new URL(hostOrigin)
    if (destination.protocol !== 'ws:' || destination.host !== expected.host
        || destination.username || destination.password || !appRoute(destination)
        || (account && (destination.pathname !== accountSocketPath || destination.search))) return cancel
    const headers = Object.fromEntries(Object.entries(details.requestHeaders ?? {})
      .map(([name, value]) => [name.toLowerCase(), value]))
    if (headers.origin !== appOrigin || headers['sec-fetch-site']?.toLowerCase() === 'cross-site') return cancel
    for (const name of ['authorization', 'proxy-authorization', 'x-dsh-auth-token', 'x-csrftoken', 'host', grantHeader]) {
      delete headers[name]
    }
    headers.origin = hostOrigin
    headers.cookie = cookie
    headers['sec-fetch-site'] = 'same-origin'
    return { requestHeaders: headers }
  }

  return Object.freeze({
    invalidateGrants: grants.invalidate,
    forward, boot, webSocketHeaders, resolveRoleBinding, issueSceneMemoryOriginGrant: account ? undefined : grants.issue, stop, signal: lifetime.signal,
  })
}

module.exports = { startNativeHost, stopNativeHosts, allowNativeHosts }
