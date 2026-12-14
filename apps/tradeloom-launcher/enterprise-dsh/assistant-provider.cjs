const { createHash } = require('node:crypto')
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
    policyRevision, generation, signal, authorizeRequest, authorizeGuest, isRecallCurrent }) {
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
    async function resolveLocalDeepSeekKey() {
      if (!hasOwnerTools(policy) || !hasLocalDeepSeekKey?.(first.scope)) return undefined
      try {
        if (!hasOwnerTools((await readRolePolicy())?.policy) || !await verifyScope()) return undefined
        const key = await readLocalDeepSeekKey(first.scope)
        return await verifyScope() ? key : undefined
      } catch { return undefined }
    }
    async function resolveRoleHandoff(sessionId, recallSignal) {
      const eligible = () => !recallSignal.aborted && current() && isRecallCurrent() === true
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
      const { scene: snapshot } = await store.snapshot(sceneId, identity)
      if (!Object.values(snapshot.handoff).some(value => typeof value === 'string' && value.trim())) return null
      const start = snapshot.markdown.indexOf('\n## §〇 当前交接\n')
      if (start < 0) return null
      const handoff = snapshot.markdown.slice(start + 1)
      if (Buffer.byteLength(handoff) > 4096) return null
      const checks = await Promise.all([scope.verify(), verifyWorkflowBinding(eligible, recallSignal)])
      return eligible() && checks.every(value => value === true) ? handoff : null
    }
    try {
      if (!await verifyScope()) return null
      try { await provisionProfile(profileBase, profileRoot) } catch { return null }
      if (!current()) return null
      transport = await launchHost({ runtime, profileRoot, signal,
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
        frontendRoot, preloadPath, verifyWorkflowBinding, isCurrent: () => current() && !transport.signal.aborted })
    } finally {
      if (!accepted) await release()
    }
  }

  return Object.freeze({ open })
}

module.exports = { createAssistantProvider, provisionProfile, readScope }
