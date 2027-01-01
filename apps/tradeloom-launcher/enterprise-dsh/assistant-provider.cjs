const { createHash } = require('node:crypto')
const { lstatSync } = require('node:fs')
const { lstat, mkdir, realpath } = require('node:fs/promises')
const path = require('node:path')
const { projectWorkbench } = require('./projection.cjs')
const { createOriginalRuntime } = require('./original-runtime-manifest.cjs')
const { startNativeHost } = require('./native-host.cjs')
const { createWorkbenchMemoryStore } = require('./workbench-memory.cjs')

const assistantScopePath = '/enterprise/workbench/assistant-scope/'
const digestPattern = /^[a-f0-9]{64}$/u
const sessionPattern = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/u
const bindingRevisionPattern = /^(0|[1-9][0-9]{0,63})$/u
const profileOwners = new Map()

async function verifyDirectory(directory) {
  if (!path.isAbsolute(directory) || !(await lstat(directory)).isDirectory()
      || await realpath(directory) !== directory) throw new Error('Invalid enterprise assistant profile directory')
}

async function provisionProfile(profileBase, profileRoot) {
  await verifyDirectory(path.dirname(profileBase))
  for (const directory of [profileBase, profileRoot]) {
    try { await mkdir(directory) } catch (error) { if (error.code !== 'EEXIST') throw error }
    await verifyDirectory(directory)
  }
}

async function readScope(session, origin, headers, signal) {
  const url = origin + assistantScopePath
  const response = await session.fetch(url, {
    redirect: 'error', cache: 'no-store', credentials: 'include', headers,
    signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]),
  })
  if (!response.ok || response.redirected || (response.url && response.url !== url)) return null
  const payload = await response.json()
  if (typeof payload?.scope !== 'string' || !digestPattern.test(payload.scope)
      || typeof payload.revision !== 'string' || !digestPattern.test(payload.revision)) return null
  return payload
}

function createAssistantProvider({ origin, session, profileBase, scopeHeaders, ownsSession, localOwner = false,
  runtime = createOriginalRuntime(path.join(__dirname, 'original-runtime')),
  launchHost = startNativeHost, hasLocalDeepSeekKey, readLocalDeepSeekKey, resolveMemoryScope,
}) {
  const asar = path.join(runtime.root, 'resources', 'app.asar')
  const frontendRoot = path.join(asar, 'dsh', 'node_modules', '@deepseek-ai', 'dsh-web-frontend', 'dist')
  const preloadPath = path.join(asar, 'lib', 'preload-app.cjs')

  async function open({ mode, origin: candidateOrigin, session: candidateSession, sceneId, panelId, roleId,
    policyRevision, generation, signal, authorizeRequest, authorizeGuest, isRecallCurrent, recallEpoch }) {
    if (mode !== 'personal' || candidateOrigin !== origin || candidateSession !== session
        || typeof sceneId !== 'string' || typeof panelId !== 'string' || typeof roleId !== 'string'
        || typeof policyRevision !== 'string' || !digestPattern.test(policyRevision)
        || !Number.isSafeInteger(generation) || generation < 1 || !(signal instanceof AbortSignal)
        || typeof authorizeRequest !== 'function' || typeof authorizeGuest !== 'function') return null

    const current = () => !signal.aborted && ownsSession()
    if (!current()) return null

    const policyUrl = origin + '/enterprise/capabilities/?ui=1'
    async function readRolePolicy(requestSignal = signal) {
      const response = await session.fetch(policyUrl, {
        redirect: 'error', cache: 'no-store', credentials: 'include',
        signal: AbortSignal.any([requestSignal, AbortSignal.timeout(8000)]),
      })
      if (!response.ok || response.redirected || (response.url && response.url !== policyUrl)) return null
      const policy = await response.json()
      const projection = projectWorkbench(policy, mode, localOwner)
      const seat = projection?.assistantSeats.get(sceneId + '/' + panelId)
      return current() && projection?.revision === policyRevision && seat?.sceneId === sceneId
        && seat.panelId === panelId && seat.roleId === roleId
        ? { policy, seat, scene: projection.scenes.find(scene => scene.id === sceneId) } : null
    }
    const hasOwnerTools = policy => policy?.role === 'owner' && policy.capabilities?.local_workbench === true
      && policy.capabilities.owner_tools === true
    // Personal can request both independent snapshots in one network round trip.
    // Never reuse them across launches or skip subsequent scope/binding checks.
    const scopeRequest = readScope(session, origin, scopeHeaders, signal)
    const roleRequest = localOwner
      ? scopeRequest.then(scope => current() && scope?.revision === policyRevision ? readRolePolicy() : null)
      : readRolePolicy()
    const [first, verifiedRole] = await Promise.all([scopeRequest, roleRequest])
    if (!current() || first?.revision !== policyRevision || !verifiedRole) return null
    const { policy, seat, scene } = verifiedRole
    // The records endpoint requires both grants even for overview and inbox.
    // A diagnostic owner can keep the assistant seat without a record reader.
    const canReadRecords = hasOwnerTools(policy) && policy.capabilities.business_data === true
      && policy.capabilities.order_followup === true
    const nativeTarget = { sceneId: seat.nativeTarget?.sceneId ?? sceneId,
      panelId: seat.nativeTarget?.panelId ?? panelId, roleId }
    const matchesNativeTarget = value => value?.sceneId === nativeTarget.sceneId
      && value.panelId === nativeTarget.panelId && value.roleId === nativeTarget.roleId

    const profileKey = createHash('sha256').update(JSON.stringify([origin, first.scope, roleId])).digest('hex')
    const profileRoot = path.join(profileBase, profileKey)
    while (profileOwners.has(profileRoot)) {
      const owner = profileOwners.get(profileRoot)
      if (!current() || !owner.signal.aborted) return null
      await owner.finished
    }
    if (!current()) return null
    const lease = Promise.withResolvers()
    profileOwners.set(profileRoot, { signal, finished: lease.promise })
    let transport, stopping, verifyWorkflowBinding, binding
    let accepted = false
    function nativeAuthority(authority) {
      if (!seat.nativeTarget || typeof authority !== 'object' || authority === null) return authority
      if (!accepted || authority.scope !== 'role' || authority.generation !== generation
          || authority.sceneId !== sceneId || authority.panelId !== panelId
          || authority.sessionId !== binding.sessionId || authority.bindingRevision !== binding.bindingRevision) return false
      // The original Host validates the grant against its own fixed seat catalog.
      return { ...authority, sceneId: nativeTarget.sceneId, panelId: nativeTarget.panelId }
    }
    const release = () => {
      stopping ??= Promise.resolve().then(() => transport?.stop()).finally(() => {
        profileOwners.delete(profileRoot)
        lease.resolve()
      })
      return stopping
    }
    const verifyScope = async (requestSignal = signal) => {
      if (!current() || requestSignal.aborted) return false
      const latest = await readScope(session, origin, scopeHeaders, requestSignal)
      return current() && latest?.revision === policyRevision && latest.scope === first.scope
    }
    // Suspending and resuming the same guest restores its identity, but must
    // never restore permission to return a result from a previous exposure.
    function recallGuard(purpose, requestSignal) {
      const epoch = recallEpoch?.()
      return () => current() && !requestSignal.aborted && epoch === recallEpoch?.() && isRecallCurrent(purpose) === true
    }
    async function readRecords(sessionId, query, requestSignal) {
      const allowed = {
        center: ['overview', 'customer', 'sku', 'source', 'order', 'delivery', 'inbox'],
        product: ['sku', 'customer'], delivery: ['delivery', 'inbox'],
        'order-production': ['order'], 'user-profile': ['source'],
      }
      const active = recallGuard('records', requestSignal)
      const eligible = () => accepted && active() && binding.sessionId === sessionId && !transport.signal.aborted
      if (!eligible() || !query || typeof query !== 'object' || Array.isArray(query)
          || !allowed[roleId]?.includes(query.kind)
          || (query.kind === 'customer' && policy.capabilities.customer_insights !== true)
          || Object.keys(query).some(k => !['kind', 'key', 'sheet', 'row', 'column', 'channel_trial'].includes(k))
          || (query.key !== undefined && (typeof query.key !== 'string' || query.key.length > 255))
          || ['sheet', 'row', 'column'].some(k => query[k] !== undefined
            && (query.kind !== 'source' || !Number.isSafeInteger(query[k]) || query[k] < 1))) return null
      const trial = Object.hasOwn(query, 'channel_trial')
      let params, amounts
      if (trial) {
        const input = query.channel_trial
        if (roleId !== 'center' || query.kind !== 'overview' || policy.capabilities.customer_insights !== true
            || Object.keys(query).length !== 2 || !input || typeof input !== 'object' || Array.isArray(input)
            || Object.keys(input).some(k => !['channel', 'start', 'end', 'spend', 'contribution'].includes(k))
            || typeof input.channel !== 'string' || !input.channel || input.channel.length > 12
            || ['start', 'end'].some(k => typeof input[k] !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(input[k]))
            || ['spend', 'contribution'].some(k => Object.hasOwn(input, k) &&
              (typeof input[k] !== 'string' || !/^-?\d{1,9}(\.\d{1,6})?$/.test(input[k])))) return null
        params = new URLSearchParams({ kind: 'overview', role: roleId, report: 'channels',
          channel: input.channel, start: input.start, end: input.end })
        // Keep the user's optional monetary assumptions out of request URLs.
        amounts = [input.spend, input.contribution].join('|')
      } else {
        params = new URLSearchParams(query)
      }
      if (!await verifyWorkflowBinding(eligible, requestSignal) || !eligible()) return null
      if (query.kind === 'inbox') params.set('role', roleId)
      const url = origin + '/enterprise/workbench/assistant/records/?' + params
      const headers = new Headers(scopeHeaders)
      headers.set('X-TradeLoom-Revision', policyRevision)
      if (trial) headers.set('X-TradeLoom-Channel-Amounts', amounts)
      const response = await session.fetch(url, {
        headers, credentials: 'include', redirect: 'error', cache: 'no-store', signal: requestSignal,
      })
      if (!response.ok || response.redirected || (response.url && response.url !== url) || !eligible()) return null
      const data = await response.text()
      if (data.length > 65536 || !eligible()) return null
      const parsed = JSON.parse(data)
      if (trial) {
        const s = parsed?.summary
        const counts = ['inquiries', 'converted', 'acquired', 'linked', 'labels', 'pending']
        const decimals = ['rate', 'cac', 'net', 'return_per_100']
        const [spend, contribution] = amounts.split('|').map(x => x ? x.replace(/^(-?)0+(?=\d)/, '$1') : null)
        if (parsed?.report !== 'channels' || typeof parsed.answer !== 'string' || typeof parsed.scope !== 'string'
            || Object.keys(parsed).some(k => !['ok', 'kind', 'report', 'summary', 'answer', 'scope'].includes(k))
            || s?.channel !== params.get('channel') || s.start !== params.get('start') || s.end !== params.get('end')
            || s.spend !== spend || s.contribution !== contribution
            || Object.keys(s).length !== counts.length + decimals.length + 5
            || counts.some(k => !Number.isSafeInteger(s[k]) || s[k] < 0)
            || decimals.some(k => s[k] !== null && (typeof s[k] !== 'string' || !/^-?\d+(\.\d+)?$/.test(s[k])))) return null
      }
      if (parsed?.ok !== true || parsed.kind !== query.kind || !await verifyWorkflowBinding(eligible, requestSignal) || !eligible()) return null
      return data
    }
    async function resolveLocalDeepSeekKey() {
      if (!hasOwnerTools(policy) || !hasLocalDeepSeekKey?.(first.scope)) return undefined
      try {
        if (!hasOwnerTools((await readRolePolicy())?.policy) || !await verifyScope()) return undefined
        const key = await readLocalDeepSeekKey(first.scope)
        return await verifyScope() ? key : undefined
      } catch { return undefined }
    }
    async function resolveRoleHandoff(sessionId, recallSignal) {
      // Match replyToHandoff's 2800 ms timeout even when synchronous work
      // has delayed delivery of the abort event.
      const deadline = performance.now() + 2800
      const currentRecall = recallGuard('handoff', recallSignal)
      const eligible = () => performance.now() < deadline && currentRecall()
      if (!eligible() || !verifyWorkflowBinding || binding.sessionId !== sessionId) return null
      const authorize = async () => eligible() && hasOwnerTools((await readRolePolicy(recallSignal))?.policy) && eligible()
      const [scope, verified] = await Promise.all([
        resolveMemoryScope({ signal: recallSignal, authorize, policyRevision }),
        verifyWorkflowBinding(eligible, recallSignal),
      ])
      if (!eligible() || !verified || scope?.identity !== first.scope) return null
      const identity = Object.freeze({ owner: scope.identity, title: scene.name ?? scene.label ?? sceneId })
      const store = createWorkbenchMemoryStore(scope.profileRoot, {
        authorize: request => request.operation === 'read' && request.sceneId === sceneId
          && request.identity === identity && eligible(),
      })
      const { revision, scene: snapshot } = await store.snapshot(sceneId, identity)
      if (!Object.values(snapshot.handoff).some(value => typeof value === 'string' && value.trim())) return null
      const start = snapshot.markdown.indexOf('\n## §〇 当前交接\n')
      if (start < 0) return null
      const handoff = snapshot.markdown.slice(start + 1)
      if (Buffer.byteLength(handoff) > 4096) return null
      const checks = await Promise.all([scope.verify(), verifyWorkflowBinding(eligible, recallSignal)])
      if (!eligible() || !checks.every(value => value === true)) return null
      // A writer can commit while scope and role verification are pending.
      // Omit the optional section on drift. Never send newer text under the old checks.
      // The store commits by rename. Even the last snapshot can finish from
      // a superseded file, so check the path on both sides of that read.
      const file = path.join(scope.profileRoot, 'workbench-memory.json')
      const before = await lstat(file, { bigint: true }).catch(() => null)
      if (!eligible() || !before?.isFile() || before.nlink !== 1n) return null
      const latest = await store.snapshot(sceneId, identity)
      if (!eligible() || latest.revision !== revision || latest.scene.markdown !== snapshot.markdown) return null
      // Do not yield between the final metadata lookup and the decision.
      let after
      try { after = lstatSync(file, { bigint: true }) } catch { return null }
      return eligible() && after.isFile() && after.nlink === 1n
        && before.dev === after.dev && before.ino === after.ino && before.size === after.size
        && before.mtimeNs === after.mtimeNs && before.ctimeNs === after.ctimeNs
        ? handoff : null
    }
    try {
      if (!await verifyScope()) return null
      try { await provisionProfile(profileBase, profileRoot) } catch { return null }
      if (!current()) return null
      transport = await launchHost({ runtime, profileRoot, signal,
        enterpriseRole: roleId,
        readRecords: canReadRecords && typeof isRecallCurrent === 'function' ? readRecords : undefined,
        readDeepSeekKey: readLocalDeepSeekKey && resolveLocalDeepSeekKey,
        resolveRoleHandoff: hasOwnerTools(policy) && scene && typeof resolveMemoryScope === 'function'
          && typeof isRecallCurrent === 'function' ? resolveRoleHandoff : undefined,
        authorizeRequest: (...args) => current() && nativeAuthority(authorizeRequest(...args)),
        authorizeGuest: (...args) => current() && nativeAuthority(authorizeGuest(...args)),
      })
      if (!await verifyScope()) return null
      binding = await transport.resolveRoleBinding({ ...nativeTarget, isCurrent: current })
      if (!matchesNativeTarget(binding)
          || typeof binding.sessionId !== 'string'
          || !sessionPattern.test(binding.sessionId) || typeof binding.bindingRevision !== 'string'
          || !bindingRevisionPattern.test(binding.bindingRevision) || !await verifyScope()
          || transport.signal.aborted) return null
      accepted = true
      const stop = () => { void release().catch(() => {}) }
      signal.addEventListener('abort', stop, { once: true, signal: transport.signal })
      transport.signal.addEventListener('abort', stop, { once: true })
      verifyWorkflowBinding = async (isCurrent, requestSignal = signal) => {
        const eligible = () => current() && !transport.signal.aborted && isCurrent()
        if (!eligible() || !await verifyScope(requestSignal) || !eligible()) return false
        const latest = await transport.resolveRoleBinding({
          ...nativeTarget, expectedSessionId: binding.sessionId, isCurrent: eligible, requestSignal,
        })
        return eligible() && matchesNativeTarget(latest) && latest.sessionId === binding.sessionId && latest.workspaceId === binding.workspaceId
          && latest.bindingRevision === binding.bindingRevision && await verifyScope(requestSignal) && eligible()
      }
      return Object.freeze({ sessionId: binding.sessionId, bindingRevision: binding.bindingRevision, transport,
        frontendRoot, preloadPath, shortcutProfile: profileRoot,
        verifyWorkflowBinding, isCurrent: () => current() && !transport.signal.aborted })
    } finally {
      if (!accepted) await release()
    }
  }

  return Object.freeze({ open })
}

module.exports = { createAssistantProvider, provisionProfile, readScope }
