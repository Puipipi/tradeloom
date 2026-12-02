import { customerAnalysisAuthority, PRESET as CUSTOMER_PRESET, ROUTE as CUSTOMER_ANALYSIS } from './customer-analysis.js'
import { createHash, randomUUID } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { isIPv4 } from 'node:net'
import { createStateStore, getRoleBindingRevision, replaceRoleBinding, resolveOwnedHome, roleWorkspacePath, ROLE_IDS } from './state.js'
import { createExecutionOriginAuthority } from './execution-origin-authority.js'
import { publicRoleMetadata, ROLE_PRESETS } from './roles.js'
import { BUSINESS_ROUTE_PATHS, isComponentInstanceId, normalizeSceneWorkbench, validateSceneConfig, validateSceneWorkbench, resolveSceneConfiguration, sceneConfigurationRevision, SCENE_COMPONENT_CATALOG, validateSceneComponentCatalog } from './scene-layout.js'
import { normalizeDockLayouts, validateDockLayouts } from './dock-layout.js'
import { apply as applyBusinessProxy, businessProxyEnabled } from './proxy.js'
import { apply as applyBusinessPolicy } from './policy.js'
import { AGENT_CAPABILITIES_ROUTE, createAgentCapabilitiesHandler } from './capabilities.js'
import { WORKFLOW_ROUTE, createWorkflowHandler } from './workflow-tools.js'
import { WORKFLOW_NATIVE_UI_ROUTE, createWorkflowNativeUiHandler } from './workflow-native-ui.js'
import { createNativeWorkflowReadiness, NATIVE_WORKFLOW_READINESS } from './workflow-native-readiness.js'
import { createWorkflowNativeHostComposition } from './workflow-native-tools.js'
import { SCENE_MEMORY_ROUTE, createSceneMemoryHandler } from './scene-memory.js'
import { SESSION_AUDIO_ROUTE, createSessionAudioHandler } from './session-speech.js'
import { MCP_RUNTIME_ROUTE, createMcpRuntimeRegistry, createMcpRuntimeHandler } from './mcp-runtime.js'
import { NATIVE_ARTIFACT_COLLECTION, NATIVE_ARTIFACT_FILE, createNativeArtifactHandler } from './workflow-native-artifact-http.js'
import { AGENT_CONFIGURATION_ROUTE, createAgentConfigurationResources } from './agent-configuration.js'
import { AGENT_CONFIGURATION_SNAPSHOTS_ROUTE, createAgentConfigurationSnapshotsHandler } from './agent-configuration-snapshots.js'
import {
  SCENE_ROTATION_ABANDON_ROUTE, SCENE_ROTATION_CANCEL_ROUTE, SCENE_ROTATION_CONFIRM_ROUTE,
  SCENE_ROTATION_PREVIEW_ROUTE, SCENE_ROTATION_RESUME_ROUTE, SCENE_ROTATION_STATUS_ROUTE,
  createSceneRotationHandlers,
} from './scene-rotation.js'
import { DIAGNOSTICS_ROUTE, createDiagnosticsHandler } from './diagnostics-http.js'
import { registerListenerIdentityRoute } from './listener-identity.js'
import { registerToolSchemas } from './tool-schemas.js'
import { registerSkillsOpen } from './skills-open.js'
import { createNativeImportAuthorizer } from './native-import-authorization.js'
import { createWorkflowFileAuthority } from './workflow-files.js'

const ROUTE = '/tradeloom/session'
const NEW_SESSION_ROUTE = '/tradeloom/session/new'
const PROFILE_ROUTE = '/tradeloom/profile'
const MOBILE_LINK_ROUTE = '/tradeloom/mobile-link'
const SCENES_ROUTE = '/tradeloom/scenes'
const SCENE_LAYOUTS_ROUTE = '/tradeloom/scene-layouts'
const DOCK_LAYOUTS_ROUTE = '/tradeloom/dock-layouts'
const ASSISTANT_PRESETS_ROUTE = '/tradeloom/assistant-presets'
const ASSISTANT_PRESET_SESSION_ACCESS_ROUTE = '/tradeloom/assistant-presets/session-access'
export const name = '@tradeloom/dsh-business-shell'
export const inject = ['connection', 'webServer', 'workspaceRegistry', 'sessionController', 'sessionQuery', 'tools', 'agents', 'subagents', 'nativeTaskAuthority']
const MAX_BODY = 4096
// The complete, validated five-scene configuration exceeds the small command body.
const MAX_SCENE_CONFIGURATION_BODY = 128 * 1024
const MAX_DOCK_LAYOUT_BODY = 256 * 1024
const assistantSessionCreateFlights = new Map()

function json(res, status, value) {
  res.statusCode = status
  res.setHeader('content-type', 'application/json; charset=utf-8')
  res.setHeader('cache-control', 'no-store')
  res.end(JSON.stringify(value))
}

async function readBody(req, maxBytes = MAX_BODY) {
  const parts = []
  let size = 0
  for await (const part of req) {
    size += part.byteLength
    if (size > maxBytes) { req.resume(); return null }
    parts.push(part)
  }
  return Buffer.concat(parts).toString('utf8')
}

function deterministicSessionId(role) {
  return `tl-${createHash('sha256').update(`tradeloom:${role}`).digest('hex').slice(0, 28)}`
}

function deterministicAssistantSessionId(preset) {
  return `tl-assistant-${createHash('sha256').update(`tradeloom:assistant:${preset}`).digest('hex').slice(0, 28)}`
}

async function createOrAdoptAssistantSession(ctx, preset, workspace, workspacePath) {
  const sessionId = deterministicAssistantSessionId(preset)
  const active = assistantSessionCreateFlights.get(sessionId)
  if (active) return active
  const task = (async () => {
    const created = await ctx.sessionController.create({ workspaceId: workspace.id, agentPreset: preset, sessionId })
    if (created?.sessionId !== sessionId) throw new Error('assistant session identity mismatch')
    await ensureDurableRoleSession(ctx, sessionId, workspace, workspacePath, preset)
    return sessionId
  })()
  assistantSessionCreateFlights.set(sessionId, task)
  try { return await task }
  finally { if (assistantSessionCreateFlights.get(sessionId) === task) assistantSessionCreateFlights.delete(sessionId) }
}

function assistantPresetRoster(ctx, dependencies = {}) {
  const getRegistry = dependencies.getAgentPresets ?? (() => ctx.get?.('agentPresets'))
  const operationModePresetIds = new Set(['cordis', 'minimal', 'ptc', 'standard'])
  return async () => {
    const registry = getRegistry()
    if (!registry || typeof registry.list !== 'function') throw new Error('assistant preset registry unavailable')
    const rows = await registry.list()
    if (!Array.isArray(rows)) throw new Error('assistant preset roster unavailable')
    // Operation-mode presets are also present in the roster; selecting one as
    // an assistant tab would open a mode switch instead of another assistant.
    // Match the registry's exported isBuiltInPreset contract: a shipped ID
    // without a declared name. Named declarations own their metadata, even
    // when their ID or display title resembles an official operation mode.
    // Then omit TradeLoom's roles, already represented by configured role tabs.
    const rolePresets = new Set(Object.values(ROLE_PRESETS))
    return rows.filter(row => row && typeof row.id === 'string' && row.id.trim()
      && row.id !== CUSTOMER_PRESET
      && !(row.name === undefined && operationModePresetIds.has(row.id)) && !rolePresets.has(row.id) && row.broken === undefined)
      .map(({ id, name, description }) => ({ id,
        ...(typeof name === 'string' && name.trim() ? { name: name.trim().slice(0, 120) } : {}),
        ...(typeof description === 'string' && description.trim() ? { description: description.trim().slice(0, 240) } : {}),
      }))
  }
}

export function customerAnalysisHandler(ctx, authority) {
  return async (req, res) => {
    const denied = ctx.connection.requestRejection(req)
    if (denied !== undefined) return json(res, denied, { error: 'request_forbidden' })
    if (req.method === 'GET') {
      const params = new URL(req.url, 'http://localhost').searchParams
      const status = authority.status(params.get('session_id'), params.get('customer_id'), params.get('source_id'))
      return json(res, status ? 200 : 404, status ?? { error: 'assignment_unavailable' })
    }
    if (req.method !== 'POST') return json(res, 405, { error: 'method_not_allowed' })
    if (req.headers?.['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json') {
      return json(res, 415, { error: 'json_required' })
    }
    let input
    try { input = JSON.parse(await readBody(req)) } catch { return json(res, 400, { error: 'invalid_request' }) }
    if (!input || !['customer_id,source_id', 'customer_id,inquiry,source_id'].includes(Object.keys(input).sort().join(','))) {
      return json(res, 422, { error: 'invalid_request' })
    }
    try { return json(res, 200, await authority.launch(input.customer_id, input.source_id, input.inquiry)) }
    catch (error) {
      const code = /^[a-z_]{1,64}$/.test(error?.message) ? error.message : 'analysis_unavailable'
      return json(res, code === 'invalid_reference' ? 422 : 503, { error: code })
    }
  }
}

export function createAssistantPresetsHandler(ctx, dependencies = {}) {
  const getRoster = assistantPresetRoster(ctx, dependencies)
  const getHome = dependencies.resolveOwnedHome ?? resolveOwnedHome
  const getWorkspacePath = dependencies.roleWorkspacePath ?? roleWorkspacePath
  return async (req, res) => {
    const rejection = ctx.connection.requestRejection(req)
    if (rejection !== undefined) { res.statusCode = rejection; res.end(); return }
    if (req.method === 'GET') {
      try { return json(res, 200, { presets: await getRoster() }) }
      catch { return json(res, 503, { error: 'assistant-preset-roster-unavailable' }) }
    }
    if (req.method !== 'POST') { res.statusCode = 405; res.setHeader('allow', 'GET, POST'); res.end(); return }
    const text = await readBody(req)
    if (text === null) return json(res, 413, { error: 'request-too-large' })
    let input
    try { input = JSON.parse(text) } catch { return json(res, 400, { error: 'invalid-json' }) }
    if (!input || typeof input !== 'object' || Array.isArray(input)
      || Object.keys(input).length !== 1 || typeof input.presetId !== 'string' || !input.presetId.trim()) {
      return json(res, 400, { error: 'invalid-assistant-preset' })
    }
    try {
      const preset = input.presetId
      if (!(await getRoster()).some(row => row.id === preset)) return json(res, 404, { error: 'assistant-preset-unavailable' })
      await getHome()
      const workspacePath = await getWorkspacePath('center')
      let workspace = ctx.workspaceRegistry.list().find(item => item.path === workspacePath)
      if (!workspace) workspace = await ctx.workspaceRegistry.create(workspacePath, 'TradeLoom 助手会话')
      const sessionId = await createOrAdoptAssistantSession(ctx, preset, workspace, workspacePath)
      return json(res, 200, { sessionId, bindingRevision: '0' })
    } catch {
      ctx.logger?.error?.('tradeloom-shell: assistant session route failed')
      return json(res, 503, { error: 'assistant-session-unavailable' })
    }
  }
}

export function createAssistantPresetSessionAccessHandler(ctx, dependencies = {}) {
  const getRoster = assistantPresetRoster(ctx, dependencies)
  const getHome = dependencies.resolveOwnedHome ?? resolveOwnedHome
  const getWorkspacePath = dependencies.roleWorkspacePath ?? roleWorkspacePath
  return async (req, res) => {
    const rejection = ctx.connection.requestRejection(req)
    if (rejection !== undefined) { res.statusCode = rejection; res.end(); return }
    if (req.method !== 'POST') { res.statusCode = 405; res.setHeader('allow', 'POST'); res.end(); return }
    const text = await readBody(req)
    if (text === null) return json(res, 413, { error: 'request-too-large' })
    let input
    try { input = JSON.parse(text) } catch { return json(res, 400, { error: 'invalid-json' }) }
    const keys = input && typeof input === 'object' && !Array.isArray(input) ? Object.keys(input).sort().join(',') : ''
    if (!input || typeof input !== 'object' || Array.isArray(input)
      || !['sessionId', 'presetId,sessionId'].includes(keys)
      || typeof input.sessionId !== 'string' || !input.sessionId.trim()
      || keys === 'presetId,sessionId' && (typeof input.presetId !== 'string' || !input.presetId.trim())) {
      return json(res, 400, { error: 'invalid-assistant-session-request' })
    }
    try {
      const roster = await getRoster()
      const preset = keys === 'presetId,sessionId'
        ? roster.find(row => row.id === input.presetId)
        : roster.find(row => deterministicAssistantSessionId(row.id) === input.sessionId)
      if (!preset || input.sessionId !== deterministicAssistantSessionId(preset.id)) return json(res, 403, { authorized: false })
      await getHome()
      const workspacePath = await getWorkspacePath('center')
      const workspace = ctx.workspaceRegistry.list().find(item => item.path === workspacePath)
      if (!workspace || ctx.workspaceRegistry.archivedSessionIds?.includes(input.sessionId)) return json(res, 403, { authorized: false })
      const stillCurrent = await ensureDurableRoleSession(ctx, input.sessionId, workspace, workspacePath, preset.id, false)
      if (!stillCurrent() || ctx.workspaceRegistry.archivedSessionIds?.includes(input.sessionId)
        || !(await getRoster()).some(row => row.id === preset.id)) return json(res, 403, { authorized: false })
      const persistence = ctx.get?.('sessionPersistence')
      const snapshot = await persistence?.stat?.(input.sessionId)
      const header = snapshot?.header
      if (header?.id !== input.sessionId || header.cwd !== workspacePath || header.agentPreset !== preset.id || !stillCurrent()) {
        return json(res, 403, { authorized: false })
      }
      const agent = ctx.agents?.get?.(input.sessionId)
      const summary = {
        sessionId: input.sessionId,
        updatedAt: Number.isSafeInteger(header.createdAt) ? header.createdAt : 0,
        agentAvailable: agent !== undefined,
        running: agent?.status === 'running',
        blank: false,
      }
      return json(res, 200, { authorized: true, summary })
    } catch {
      return json(res, 503, { error: 'assistant-session-unavailable' })
    }
  }
}

function roleBindingMetadata(role, binding, registry, bindingRevision) {
  const archives = registry?.archivedSessionIds
  return {
    scope: 'role', roleId: role, sessionId: binding.sessionId,
    workspaceId: binding.workspaceId ?? null,
    bindingRevision,
    archiveState: Array.isArray(archives)
      ? archives.includes(binding.sessionId) ? 'archived' : 'unarchived'
      : 'unknown',
  }
}

function completedOperationBindingMetadata(operation, registry, state) {
  if (!operation || typeof operation.role !== 'string' || typeof operation.sessionId !== 'string') return undefined
  const bindingRevision = typeof operation.bindingRevision === 'string'
    ? operation.bindingRevision
    : state?.roles?.[operation.role]?.sessionId === operation.sessionId
      ? getRoleBindingRevision(state, operation.role)
      : null
  if (typeof bindingRevision !== 'string') return undefined
  return roleBindingMetadata(operation.role, {
    sessionId: operation.sessionId,
    workspaceId: operation.workspaceId ?? null,
  }, registry, bindingRevision)
}

async function ensureDurableRoleSession(ctx, sessionId, workspace, workspacePath, preset, requireLive = true) {
  try {
    const id = sessionId
    const agent = typeof id === 'string' && id ? ctx.agents?.get(id) : undefined
    const persistence = ctx.get?.('sessionPersistence')
    const identity = persistence?.identity
    const current = () => {
      const attached = ctx.workspaceRegistry.get(workspace.id)
      return (agent ? agent.id === id && agent.session?.id === id && ctx.agents.get(id) === agent : !requireLive && ctx.agents?.get(id) === undefined)
        && identity !== undefined && identity !== null
        && ctx.get?.('sessionPersistence')?.identity === identity
        && (!agent || agent.ctx?.get?.('sessionPersistence')?.identity === identity)
        && attached?.id === workspace.id && attached.path === workspacePath
        && Array.isArray(attached.sessionIds) && attached.sessionIds.includes(id)
    }
    if (!current() || typeof persistence.flush !== 'function' || typeof persistence.stat !== 'function') throw new Error()
    // Public service-wide durability barrier, including empty write handles.
    await persistence.flush()
    if (!current()) throw new Error()
    const snapshot = await persistence.stat(id)
    if (!current() || snapshot?.header?.id !== id || snapshot.header.cwd !== workspacePath
      || snapshot.header.agentPreset !== preset) throw new Error()
    return current
  } catch { throw Object.assign(new Error('role_session_not_durable'), { code: 'role_session_not_durable' }) }
}

export function createSessionHandler(ctx, dependencies = {}) {
  const storeFactory = dependencies.createStateStore ?? createStateStore
  const getHome = dependencies.resolveOwnedHome ?? resolveOwnedHome
  const getWorkspacePath = dependencies.roleWorkspacePath ?? roleWorkspacePath
  return async (req, res) => {
    const rejection = ctx.connection.requestRejection(req)
    if (rejection !== undefined) { res.statusCode = rejection; res.end(); return }
    if (req.method !== 'POST') { res.statusCode = 405; res.setHeader('allow', 'POST'); res.end(); return }
    const text = await readBody(req)
    if (text === null) { json(res, 413, { error: 'request-too-large' }); return }
    let input
    try { input = JSON.parse(text) } catch { json(res, 400, { error: 'invalid-json' }); return }
    if (!ROLE_IDS.includes(input?.role)) { json(res, 400, { error: 'unknown-role' }); return }

    try {
      await getHome()
      const store = await storeFactory()
      const binding = await store.transact(async state => {
        const existing = state.roles[input.role]
        if (existing?.sessionId) return {
          sessionId: existing.sessionId,
          workspaceId: existing.workspaceId ?? null,
          bindingRevision: getRoleBindingRevision(state, input.role),
        }
        const workspacePath = await getWorkspacePath(input.role)
        let workspace = ctx.workspaceRegistry.list().find(item => item.path === workspacePath)
        if (workspace === undefined) workspace = await ctx.workspaceRegistry.create(workspacePath, `TradeLoom ${input.role}`)
        const preset = ROLE_PRESETS[input.role]
        const created = await ctx.sessionController.create({
          workspaceId: workspace.id,
          agentPreset: preset,
          sessionId: deterministicSessionId(input.role),
        })
        await ensureDurableRoleSession(ctx, created?.sessionId, workspace, workspacePath, preset)
        const bindingRevision = replaceRoleBinding(state, input.role, {
          workspaceId: workspace.id, workspacePath, sessionId: created.sessionId, agentPreset: preset,
        })
        return { sessionId: created.sessionId, workspaceId: workspace.id, bindingRevision }
      })
      const sessionId = binding?.sessionId
      if (!sessionId) { json(res, 500, { error: 'session-not-created' }); return }
      json(res, 200, {
        role: input.role, sessionId,
        binding: roleBindingMetadata(input.role, binding, ctx.workspaceRegistry, binding.bindingRevision),
      })
    } catch (error) {
      ctx.logger?.error?.(`tradeloom-shell: session route failed: ${String(error)}`)
      json(res, 503, { error: 'tradeloom-home-unavailable', ...(error?.code === 'role_session_not_durable' ? { error_code: 'role_session_not_durable' } : {}) })
    }
  }
}

const CREATE_OPERATION_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i
const sessionCreateFlights = new Map()

function validNewSessionInput(input) {
  if (input === null || typeof input !== 'object' || Array.isArray(input)
    || Object.keys(input).length !== 3
    || !Object.hasOwn(input, 'role') || !Object.hasOwn(input, 'expectedSessionId') || !Object.hasOwn(input, 'operationId')
    || !ROLE_IDS.includes(input.role) || typeof input.operationId !== 'string' || !CREATE_OPERATION_ID.test(input.operationId)) return false
  return input.expectedSessionId === null
    || (typeof input.expectedSessionId === 'string' && /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(input.expectedSessionId))
}

function sessionCreateFailure(res, status, error, operationId) {
  json(res, status, { error, operationId })
}

async function observePendingSession(ctx, sessionId) {
  try {
    const observation = await ctx.sessionQuery.observeSession(sessionId)
    try {
      return { found: true, observation: {
        header: { id: observation?.header?.id, cwd: observation?.header?.cwd },
        cursor: observation?.cursor,
        projections: { values: {
          agentPreset: observation?.projections?.values?.agentPreset,
          turnBoundary: observation?.projections?.values?.turnBoundary,
        } },
        events: (observation?.events ?? []).map(event => ({ type: event.type })),
      } }
    }
    finally { observation?.[Symbol.dispose]?.() }
  } catch (error) {
    if (error?.code === 'SESSION_QUERY_SESSION_NOT_FOUND') return { found: false }
    throw error
  }
}

function isReusablePendingObservation(observation, operation, workspace, archivedSessionIds, { requireAttached = true } = {}) {
  const boundary = observation?.projections?.values?.turnBoundary
  const blank = boundary === undefined
    || (boundary !== null && typeof boundary === 'object'
      && boundary.openTurnStartSeq === null && boundary.lastTurn === 0)
  return observation?.header?.id === operation.sessionId
    && observation.header.cwd === operation.workspacePath
    && observation.projections?.values?.agentPreset === operation.agentPreset
    && blank
    && workspace?.id === operation.workspaceId
    && Array.isArray(workspace.sessionIds)
    && (!requireAttached || workspace.sessionIds.includes(operation.sessionId))
    && Array.isArray(archivedSessionIds)
    && !archivedSessionIds.includes(operation.sessionId)
}

export function createRotationSessionReconciler(ctx) {
  return async (operation, assertStillActive) => {
    if (!ROLE_IDS.includes(operation?.roleId) || operation.status !== 'creating' || operation.createStarted !== true
      || typeof operation.newSessionId !== 'string' || typeof operation.workspaceId !== 'string'
      || typeof operation.workspacePath !== 'string' || typeof assertStillActive !== 'function') return false
    let workspace = ctx.workspaceRegistry.get(operation.workspaceId)
    if (!workspace || workspace.path !== operation.workspacePath) return false
    const observed = await observePendingSession(ctx, operation.newSessionId)
    await assertStillActive()
    const expected = {
      sessionId: operation.newSessionId, workspaceId: operation.workspaceId,
      workspacePath: operation.workspacePath, agentPreset: ROLE_PRESETS[operation.roleId],
    }
    if (!observed.found || !isReusablePendingObservation(observed.observation, expected, workspace,
      ctx.workspaceRegistry.archivedSessionIds, { requireAttached: false })) return false
    workspace = ctx.workspaceRegistry.get(operation.workspaceId)
    if (!workspace || workspace.path !== operation.workspacePath
      || !Array.isArray(workspace.sessionIds) || ctx.workspaceRegistry.archivedSessionIds.includes(operation.newSessionId)) return false
    if (!workspace.sessionIds.includes(operation.newSessionId)) {
      if (typeof workspace.attachSession !== 'function') return false
      try { await workspace.attachSession(operation.newSessionId) }
      catch { return false }
    }
    const attached = ctx.workspaceRegistry.get(operation.workspaceId)
    return isReusablePendingObservation(observed.observation, expected, attached, ctx.workspaceRegistry.archivedSessionIds)
  }
}

/** Create a new blank conversation without changing or deleting the previous session. */
export function createNewSessionHandler(ctx, dependencies = {}) {
  const storeFactory = dependencies.createStateStore ?? createStateStore
  const getHome = dependencies.resolveOwnedHome ?? resolveOwnedHome
  const getWorkspacePath = dependencies.roleWorkspacePath ?? roleWorkspacePath
  return async (req, res) => {
    const rejection = ctx.connection.requestRejection(req)
    if (rejection !== undefined) { res.statusCode = rejection; res.end(); return }
    if (req.method !== 'POST') { res.statusCode = 405; res.setHeader('allow', 'POST'); res.end(); return }
    let ownedHome
    try { ownedHome = await getHome() }
    catch { json(res, 503, { error: 'session-create-unavailable' }); return }
    let text
    try { text = await readBody(req) }
    catch { json(res, 400, { error: 'request-body-unavailable' }); return }
    if (text === null) { json(res, 413, { error: 'request-too-large' }); return }
    let input
    try { input = JSON.parse(text) } catch { json(res, 400, { error: 'invalid-json' }); return }
    if (!validNewSessionInput(input)) { json(res, 400, { error: 'invalid-new-session-request' }); return }
    const operationId = input.operationId.toLowerCase()
    const normalized = { ...input, operationId }
    const fingerprint = JSON.stringify([normalized.role, normalized.expectedSessionId])
    const flightKey = JSON.stringify([ownedHome, operationId])
    const active = sessionCreateFlights.get(flightKey)
    if (active) {
      if (active.fingerprint !== fingerprint) { sessionCreateFailure(res, 409, 'operation-id-conflict', operationId); return }
      const outcome = await active.promise
      json(res, outcome.status, outcome.body)
      return
    }

    const promise = (async () => {
      try {
        const store = await storeFactory()
        const role = normalized.role
        const preset = ROLE_PRESETS[role]
        const workspacePath = await getWorkspacePath(role)
        const sessionId = `session-${operationId}`
        const reserved = await store.transact(state => {
          state.sessionCreateOperations ??= {}
          state.pendingSessionCreateByRole ??= {}
          const currentOperation = state.sessionCreateOperations[operationId]
          if (currentOperation) {
            if (currentOperation.fingerprint !== fingerprint) return { error: 'operation-id-conflict', status: 409 }
            if (currentOperation.status === 'completed') return {
              completed: true,
              sessionId: currentOperation.sessionId,
              bindingRevision: currentOperation.bindingRevision
                ?? (state.roles[role]?.sessionId === currentOperation.sessionId ? getRoleBindingRevision(state, role) : null),
              binding: completedOperationBindingMetadata(currentOperation, ctx.workspaceRegistry, state),
            }
            return { operation: currentOperation }
          }
          if (state.pendingSessionCreateByRole[role] || state.pendingSceneRotationByRole?.[role]) {
            return { error: 'session-create-in-progress', status: 409 }
          }
          const currentSessionId = state.roles[role]?.sessionId ?? null
          if (currentSessionId !== normalized.expectedSessionId) return { error: 'stale-session-binding', status: 409 }
          const operation = {
            operationId, fingerprint, role, expectedSessionId: normalized.expectedSessionId,
            sessionId, workspacePath, workspaceId: null, agentPreset: preset, status: 'prepared',
          }
          state.sessionCreateOperations[operationId] = operation
          state.pendingSessionCreateByRole[role] = operationId
          return { operation }
        })
        if (reserved.error) return { status: reserved.status, body: { error: reserved.error, operationId } }
        if (reserved.completed) return { status: 200, body: {
          role, sessionId: reserved.sessionId, operationId, replayed: true,
          ...(typeof reserved.bindingRevision === 'string' ? { bindingRevision: reserved.bindingRevision } : {}),
          ...(reserved.binding ? { binding: reserved.binding } : {}),
        } }
        let operation = reserved.operation
        if (operation.status === 'outcome_unknown' || operation.status === 'created_unbound') {
          return { status: 409, body: { error: 'session-create-outcome-unknown', operationId } }
        }

        let workspace = ctx.workspaceRegistry.list().find(item => item.path === operation.workspacePath)
        if (workspace === undefined) workspace = await ctx.workspaceRegistry.create(operation.workspacePath, `TradeLoom ${role}`)
        workspace = ctx.workspaceRegistry.get(workspace.id)
        if (!workspace || workspace.path !== operation.workspacePath) {
          await store.transact(state => { const current = state.sessionCreateOperations[operationId]; if (current) current.status = 'outcome_unknown' })
          return { status: 409, body: { error: 'session-create-outcome-unknown', operationId } }
        }
        if (operation.workspaceId && operation.workspaceId !== workspace.id) {
          await store.transact(state => { const current = state.sessionCreateOperations[operationId]; if (current) current.status = 'outcome_unknown' })
          return { status: 409, body: { error: 'session-create-outcome-unknown', operationId } }
        }
        if (!operation.workspaceId) {
          await store.transact(state => {
            const current = state.sessionCreateOperations[operationId]
            if (current?.status === 'prepared' && current.workspaceId === null) current.workspaceId = workspace.id
          })
          operation = { ...operation, workspaceId: workspace.id }
        }

        let freshlyCreated = false
        let observed = await observePendingSession(ctx, operation.sessionId)
        if (observed.found) {
          if (!isReusablePendingObservation(observed.observation, operation, workspace, ctx.workspaceRegistry.archivedSessionIds)) {
            await store.transact(state => {
              const current = state.sessionCreateOperations[operationId]
              if (current) current.status = 'outcome_unknown'
            })
            return { status: 409, body: { error: 'session-create-outcome-unknown', operationId } }
          }
          if (operation.status !== 'attempted') {
            await store.transact(state => {
              const current = state.sessionCreateOperations[operationId]
              if (current) current.status = 'outcome_unknown'
            })
            return { status: 409, body: { error: 'session-create-outcome-unknown', operationId } }
          }
        } else {
          if (operation.status !== 'prepared') {
            return { status: 409, body: { error: 'session-create-outcome-unknown', operationId } }
          }
          const claimed = await store.transact(state => {
            const current = state.sessionCreateOperations[operationId]
            if (!current || current.status !== 'prepared'
              || state.pendingSessionCreateByRole[role] !== operationId
              || (state.roles[role]?.sessionId ?? null) !== normalized.expectedSessionId) return false
            current.status = 'attempted'
            return true
          })
          if (!claimed) return { status: 409, body: { error: 'session-create-outcome-unknown', operationId } }
          let created
          try {
            created = await ctx.sessionController.create({ workspaceId: workspace.id, agentPreset: preset, sessionId: operation.sessionId })
          } catch {
            return { status: 503, body: { error: 'session-create-outcome-unknown', operationId } }
          }
          if (created?.sessionId !== operation.sessionId || created?.agentPreset !== preset) {
            await store.transact(state => {
              const current = state.sessionCreateOperations[operationId]
              if (current) { current.status = 'outcome_unknown'; current.returnedSessionId = created?.sessionId ?? null }
            })
            return { status: 409, body: { error: 'session-create-outcome-unknown', operationId } }
          }
          freshlyCreated = true
          workspace = ctx.workspaceRegistry.get(operation.workspaceId)
          if (!workspace) {
            await store.transact(state => {
              const current = state.sessionCreateOperations[operationId]
              if (current) current.status = 'outcome_unknown'
            })
            return { status: 409, body: { error: 'session-create-outcome-unknown', operationId } }
          }
          observed = await observePendingSession(ctx, operation.sessionId)
          if (!observed.found || !isReusablePendingObservation(observed.observation, operation, workspace, ctx.workspaceRegistry.archivedSessionIds)) {
            await store.transact(state => {
              const current = state.sessionCreateOperations[operationId]
              if (current) current.status = 'outcome_unknown'
            })
            return { status: 409, body: { error: 'session-create-outcome-unknown', operationId } }
          }
        }

        let durabilityError, durabilityCheck
        try { durabilityCheck = await ensureDurableRoleSession(ctx, operation.sessionId, workspace, operation.workspacePath, preset, freshlyCreated) }
        catch (error) { durabilityError = error }
        // Preserve known business conflicts ahead of a checkpoint error, even
        // when a flush rejected while the previous role binding changed.
        const conflict = await store.transact(state => {
          const current = state.sessionCreateOperations[operationId]
          if (current?.status === 'completed') return {
            completed: true,
            sessionId: current.sessionId,
            binding: completedOperationBindingMetadata(current, ctx.workspaceRegistry, state),
            bindingRevision: current.bindingRevision
              ?? (state.roles[role]?.sessionId === current.sessionId ? getRoleBindingRevision(state, role) : null),
          }
          if (!current) return { error: 'session-create-outcome-unknown' }
          if (state.pendingSessionCreateByRole[role] !== operationId
            || (state.roles[role]?.sessionId ?? null) !== normalized.expectedSessionId) {
            current.status = 'created_unbound'
            delete state.pendingSessionCreateByRole[role]
            return { error: 'stale-session-binding' }
          }
          return null
        })
        if (conflict?.completed) return { status: 200, body: { role, sessionId: conflict.sessionId, operationId, replayed: true,
          ...(typeof conflict.bindingRevision === 'string' ? { bindingRevision: conflict.bindingRevision } : {}),
          ...(conflict.binding ? { binding: conflict.binding } : {}),
        } }
        if (conflict) return { status: 409, body: { error: conflict.error, operationId } }
        workspace = ctx.workspaceRegistry.get(operation.workspaceId)
        observed = await observePendingSession(ctx, operation.sessionId)
        if (!observed.found || !isReusablePendingObservation(observed.observation, operation, workspace, ctx.workspaceRegistry.archivedSessionIds)) {
          await store.transact(state => { const current = state.sessionCreateOperations[operationId]; if (current) current.status = 'outcome_unknown' })
          return { status: 409, body: { error: 'session-create-outcome-unknown', operationId } }
        }
        if (durabilityError) throw durabilityError

        const result = await store.transact(state => {
          const current = state.sessionCreateOperations[operationId]
          if (!current || current.status === 'completed') {
            if (current?.status !== 'completed') return { ok: false, error: 'session-create-outcome-unknown' }
            return {
              ok: true, replayed: true, sessionId: current.sessionId,
              bindingRevision: current.bindingRevision
                ?? (state.roles[role]?.sessionId === current.sessionId ? getRoleBindingRevision(state, role) : null),
              binding: completedOperationBindingMetadata(current, ctx.workspaceRegistry, state),
            }
          }
          if (state.pendingSessionCreateByRole[role] !== operationId
            || (state.roles[role]?.sessionId ?? null) !== normalized.expectedSessionId) {
            current.status = 'created_unbound'
            delete state.pendingSessionCreateByRole[role]
            return { ok: false, error: 'stale-session-binding' }
          }
          if (!isReusablePendingObservation(observed.observation, operation, ctx.workspaceRegistry.get(operation.workspaceId), ctx.workspaceRegistry.archivedSessionIds)) {
            current.status = 'outcome_unknown'
            return { ok: false, error: 'session-create-outcome-unknown' }
          }
          const live = ctx.agents?.get(operation.sessionId)
          if (live && (!Number.isSafeInteger(observed.observation.cursor) || observed.observation.cursor < -1
            || live.session?.seq !== observed.observation.cursor + 1)) {
            current.status = 'outcome_unknown'
            return { ok: false, error: 'session-create-outcome-unknown' }
          }
          if (!durabilityCheck()) throw Object.assign(new Error('role_session_not_durable'), { code: 'role_session_not_durable' })
          const bindingRevision = replaceRoleBinding(state, role, {
            workspaceId: workspace.id, workspacePath, sessionId: operation.sessionId, agentPreset: preset,
          })
          current.bindingRevision = bindingRevision
          current.status = 'completed'
          delete state.pendingSessionCreateByRole[role]
          return {
            ok: true, replayed: false, sessionId: operation.sessionId, bindingRevision,
            binding: roleBindingMetadata(role, state.roles[role], ctx.workspaceRegistry, bindingRevision),
          }
        })
        return result.ok
          ? { status: result.replayed ? 200 : 201, body: {
            role, sessionId: result.sessionId, operationId,
            ...(typeof result.bindingRevision === 'string' ? { bindingRevision: result.bindingRevision } : {}),
            ...(result.binding ? { binding: result.binding } : {}),
            ...(result.replayed ? { replayed: true } : {}),
          } }
          : { status: 409, body: { error: result.error, operationId } }
      } catch (error) {
        ctx.logger?.error?.('tradeloom-shell: new session route failed (session-create-unavailable)')
        return { status: 503, body: { error: 'session-create-unavailable', operationId,
          ...(error?.code === 'role_session_not_durable' ? { error_code: 'role_session_not_durable' } : {}) } }
      }
    })()
    sessionCreateFlights.set(flightKey, { fingerprint, promise })
    try {
      const outcome = await promise
      json(res, outcome.status, outcome.body)
    } finally {
      if (sessionCreateFlights.get(flightKey)?.promise === promise) sessionCreateFlights.delete(flightKey)
    }
  }
}

export function createProfileHandler(ctx, dependencies = {}) {
  const storeFactory = dependencies.createStateStore ?? createStateStore
  const getHome = dependencies.resolveOwnedHome ?? resolveOwnedHome
  return async (req, res) => {
    const rejection = ctx.connection.requestRejection(req)
    if (rejection !== undefined) { res.statusCode = rejection; res.end(); return }
    if (req.method === 'GET') {
      try {
        await getHome()
        const store = await storeFactory()
        const state = await store.read()
        json(res, 200, state.userProfile)
      } catch (error) {
        ctx.logger?.error?.(`tradeloom-shell: profile read failed: ${String(error)}`)
        json(res, 503, { error: 'tradeloom-home-unavailable' })
      }
      return
    }
    if (req.method !== 'POST') { res.statusCode = 405; res.setHeader('allow', 'GET, POST'); res.end(); return }
    const text = await readBody(req)
    if (text === null) { json(res, 413, { error: 'request-too-large' }); return }
    let input
    try { input = JSON.parse(text) } catch { json(res, 400, { error: 'invalid-json' }); return }
    if (typeof input?.displayName !== 'string' || typeof input?.notes !== 'string'
      || input.displayName.length > 120 || input.notes.length > 2000) {
      json(res, 400, { error: 'invalid-profile' })
      return
    }
    try {
      await getHome()
      const store = await storeFactory()
      const userProfile = await store.transact(state => {
        state.userProfile = { displayName: input.displayName, notes: input.notes }
        return state.userProfile
      })
      json(res, 200, userProfile)
    } catch (error) {
      ctx.logger?.error?.(`tradeloom-shell: profile update failed: ${String(error)}`)
      json(res, 503, { error: 'tradeloom-home-unavailable' })
    }
  }
}

export function createSourceShellBindingHandler(ctx, dependencies = {}) {
  const readScenes = dependencies.readScenes ?? (() => readFile(new URL('./scenes.json', import.meta.url), 'utf8'))
  const storeFactory = dependencies.createStateStore ?? createStateStore
  const workspacePathForRole = dependencies.roleWorkspacePath ?? roleWorkspacePath
  return async (req, res) => {
    const rejection = ctx.connection.requestRejection(req)
    if (rejection !== undefined) { res.statusCode = rejection; res.end(); return }
    if (req.method !== 'POST') { res.statusCode = 405; res.setHeader('allow', 'POST'); res.end(); return }
    try {
      const text = await readBody(req)
      if (text === null) return json(res, 413, { error: 'request-too-large' })
      let input
      try { input = JSON.parse(text) } catch { return json(res, 400, { error: 'invalid-request' }) }
      if (!input || typeof input !== 'object' || Array.isArray(input)
        || Object.keys(input).some(key => !['sceneId', 'panelId', 'expectedSessionId'].includes(key))
        || typeof input.sceneId !== 'string' || !input.sceneId
        || typeof input.panelId !== 'string' || !input.panelId
        || ('expectedSessionId' in input && (typeof input.expectedSessionId !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(input.expectedSessionId)))) {
        return json(res, 400, { error: 'invalid-request' })
      }
      const store = await storeFactory()
      const state = await store.read()
      const config = resolveSceneConfiguration(JSON.parse(await readScenes()), state)
      const scene = config.scenes.find(item => item.id === input.sceneId)
      const panel = scene?.panels.find(item => item.id === input.panelId)
      if (!scene || !panel) return json(res, 404, { error: 'not-found' })
      if (!['native-chat', 'native-workspace'].includes(panel.type)) return json(res, 400, { error: 'unsupported-panel' })
      const role = panel.roleId ?? scene.roleId
      if (!ROLE_IDS.includes(role)) return json(res, 503, { error: 'binding-unavailable' })
      const sourceBinding = state.roles?.[role]
      const binding = sourceBinding && { sessionId: sourceBinding.sessionId, workspaceId: sourceBinding.workspaceId, workspacePath: sourceBinding.workspacePath, agentPreset: sourceBinding.agentPreset }
      if (!binding) {
        if ('expectedSessionId' in input) return json(res, 409, { error: 'stale-binding' })
        return json(res, 200, { sceneId: scene.id, panelId: panel.id, roleId: role, bindingStatus: 'unbound' })
      }
      if (typeof binding.sessionId !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(binding.sessionId) || typeof binding.workspaceId !== 'string' || !binding.workspaceId
        || typeof binding.workspacePath !== 'string' || !binding.workspacePath || binding.agentPreset !== ROLE_PRESETS[role]) {
        return json(res, 503, { error: 'binding-unavailable' })
      }
      if ('expectedSessionId' in input && input.expectedSessionId !== binding.sessionId) return json(res, 409, { error: 'stale-binding' })
      const revision = getRoleBindingRevision(state, role)
      const workspace = ctx.workspaceRegistry.get(binding.workspaceId)
      const archives = ctx.workspaceRegistry.archivedSessionIds
      if (!Array.isArray(archives) || archives.includes(binding.sessionId)
        || binding.workspacePath !== await workspacePathForRole(role)) return json(res, 503, { error: 'binding-unavailable' })
      const current = await ensureDurableRoleSession(ctx, binding.sessionId, workspace, binding.workspacePath, binding.agentPreset, false)
      const latest = await store.read()
      const updated = latest.roles?.[role]
      if (!updated || ['sessionId', 'workspaceId', 'workspacePath', 'agentPreset'].some(key => updated[key] !== binding[key])
        || getRoleBindingRevision(latest, role) !== revision) return json(res, 409, { error: 'stale-binding' })
      if (!current() || !Array.isArray(ctx.workspaceRegistry.archivedSessionIds) || ctx.workspaceRegistry.archivedSessionIds.includes(binding.sessionId)) return json(res, 503, { error: 'binding-unavailable' })
      return json(res, 200, { sceneId: scene.id, panelId: panel.id, roleId: role, bindingStatus: 'bound', sessionId: binding.sessionId, workspaceId: binding.workspaceId, bindingRevision: revision })
    } catch { return json(res, 503, { error: 'binding-unavailable' }) }
  }
}

export function createScenesHandler(ctx, dependencies = {}) {
  const readScenes = dependencies.readScenes ?? (() => readFile(new URL('./scenes.json', import.meta.url), 'utf8'))
  const storeFactory = dependencies.createStateStore ?? createStateStore
  return async (req, res) => {
    const rejection = ctx.connection.requestRejection(req)
    if (rejection !== undefined) { res.statusCode = rejection; res.end(); return }
    if (!['GET', 'PUT'].includes(req.method)) { res.statusCode = 405; res.setHeader('allow', 'GET, PUT'); res.end(); return }
    try {
      const [sceneText, store] = await Promise.all([readScenes(), storeFactory()])
      const defaults = validateSceneConfig(JSON.parse(sceneText))
      const componentCatalog = validateSceneComponentCatalog(SCENE_COMPONENT_CATALOG, defaults)
      let persisted
      if (req.method === 'PUT') {
        const text = await readBody(req, MAX_SCENE_CONFIGURATION_BODY)
        if (text === null) return json(res, 413, { error: 'request-too-large' })
        let input, next
        try {
          input = JSON.parse(text)
          if (!input || Object.keys(input).sort().join(',') !== 'configuration,expectedRevision'
            || !/^[a-f0-9]{64}$/.test(input.expectedRevision)) throw new Error('invalid configuration request')
          next = validateSceneConfig(input.configuration)
        } catch { return json(res, 400, { error: 'invalid-scene-configuration' }) }
        const saved = await store.transact(state => {
          const current = resolveSceneConfiguration(defaults, state)
          if (sceneConfigurationRevision(current) !== input.expectedRevision) return 'conflict'
          const builtinIds = new Set(defaults.scenes.map(scene => scene.id))
          const standalone = scene => scene?.panels.filter(panel => isComponentInstanceId(panel.id)) ?? []
          const before = new Map(current.scenes.map(scene => [scene.id, scene]))
          const after = new Map(next.scenes.map(scene => [scene.id, scene]))
          if (next.scenes.some(scene => standalone(scene).length
            && (builtinIds.has(scene.id) || !builtinIds.has(scene.templateSceneId)))) return 'invalid'
          const compositionChanged = [...new Set([...before.keys(), ...after.keys()])].some(id =>
            JSON.stringify(standalone(before.get(id))) !== JSON.stringify(standalone(after.get(id))))
          if (compositionChanged && (
            next.scenes.some(scene => standalone(scene).length && before.get(scene.id)?.templateSceneId !== undefined
              && before.get(scene.id).templateSceneId !== scene.templateSceneId)
            || BUSINESS_ROUTE_PATHS.some(path => current.businessRoutes[path].sceneId !== next.businessRoutes[path].sceneId
              || current.businessRoutes[path].panelId !== next.businessRoutes[path].panelId)
            || [...builtinIds].some(id => JSON.stringify(before.get(id)) !== JSON.stringify(after.get(id))))) return 'invalid'
          const workbench = state.sceneWorkbench
          if (compositionChanged && workbench) {
            for (const [id, scene] of before) {
              if (!standalone(scene).length) continue
              const remaining = new Set(after.get(id)?.panels.map(panel => panel.id) ?? [])
              const layout = workbench.layouts?.[id]
              if (layout) for (const panel of standalone(scene)) if (!remaining.has(panel.id)) {
                if (layout.panels) delete layout.panels[panel.id]
                if (layout.expandedPanel === panel.id) layout.expandedPanel = ''
              }
              if (!after.has(id)) {
                if (workbench.layouts) delete workbench.layouts[id]
                if (workbench.roleByScene) delete workbench.roleByScene[id]
                if (workbench.activeSceneId === id) {
                  workbench.activeSceneId = next.scenes[0].id
                  workbench.businessPath = next.scenes[0].defaultBusinessPath ?? next.scenes[0].defaultBusinessRoute
                }
              }
            }
          }
          state.sceneConfiguration = { value: structuredClone(next), previous: current }
          return 'saved'
        }, { compareBeforeRename: true })
        if (saved === 'conflict') return json(res, 409, { error: 'scene-configuration-conflict' })
        if (saved !== 'saved') return json(res, 400, { error: 'invalid-scene-configuration' })
        persisted = next
      }
      const state = await store.read()
      const scenes = persisted ?? resolveSceneConfiguration(defaults, state)
      const sessionBindings = Object.fromEntries(ROLE_IDS.flatMap(role => {
        const sessionId = state?.roles?.[role]?.sessionId
        return typeof sessionId === 'string' && /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(sessionId)
          ? [[role, sessionId]] : []
      }))
      const sessionBindingMetadata = Object.fromEntries(Object.keys(sessionBindings).map(role => [
        role, roleBindingMetadata(role, state.roles[role], ctx.workspaceRegistry, getRoleBindingRevision(state, role)),
      ]))
      const businessOrigin = ctx.webServer.getOrigin()
      json(res, 200, { ...scenes, configurationRevision: sceneConfigurationRevision(scenes), businessOrigin, roles: publicRoleMetadata(), sessionBindings, sessionBindingMetadata, componentCatalog })
    }
    catch (error) {
      ctx.logger?.error?.(`tradeloom-shell: scene config read failed: ${String(error)}`)
      json(res, 503, { error: 'scene-config-unavailable' })
    }
  }
}

export function createSceneLayoutsHandler(ctx, dependencies = {}) {
  const storeFactory = dependencies.createStateStore ?? createStateStore
  const readScenes = dependencies.readScenes ?? (() => readFile(new URL('./scenes.json', import.meta.url), 'utf8'))
  return async (req, res) => {
    const rejection = ctx.connection.requestRejection(req)
    if (rejection !== undefined) { res.statusCode = rejection; res.end(); return }
    if (req.method !== 'GET' && req.method !== 'PUT') { res.statusCode = 405; res.setHeader('allow', 'GET, PUT'); res.end(); return }
    try {
      const store = await storeFactory()
      const defaults = JSON.parse(await readScenes())
      if (req.method === 'GET') {
        const state = await store.read()
        const config = resolveSceneConfiguration(defaults, state)
        const workbench = normalizeSceneWorkbench(config, state.sceneWorkbench)
        json(res, 200, workbench)
        return
      }
      const text = await readBody(req)
      if (text === null) { json(res, 413, { error: 'request-too-large' }); return }
      let input
      try { input = JSON.parse(text) } catch { json(res, 400, { error: 'invalid-json' }); return }
      const workbench = await store.transact(state => {
        try { state.sceneWorkbench = validateSceneWorkbench(resolveSceneConfiguration(defaults, state), input) }
        catch { return null }
        return state.sceneWorkbench
      })
      if (!workbench) { json(res, 400, { error: 'invalid-scene-layout' }); return }
      json(res, 200, workbench)
    } catch (error) {
      ctx.logger?.error?.(`tradeloom-shell: scene layout route failed: ${String(error)}`)
      json(res, 503, { error: 'scene-layout-unavailable' })
    }
  }
}

export function createDockLayoutsHandler(ctx, dependencies = {}) {
  const storeFactory = dependencies.createStateStore ?? createStateStore
  const readScenes = dependencies.readScenes ?? (() => readFile(new URL('./scenes.json', import.meta.url), 'utf8'))
  const rememberDockLayouts = (state, layouts) => {
    const scenes = Object.fromEntries(Object.entries(layouts.scenes).map(([id, record]) => {
      const previousPreset = state.dockLayouts?.scenes?.[id]?.preset
      // Keep an incompatible preset in storage until that scene can use it again or saves another.
      return [id, previousPreset && record.preset === undefined ? { ...record, preset: previousPreset } : record]
    }))
    state.dockLayouts = { ...layouts, scenes }
  }
  return async (req, res) => {
    const rejection = ctx.connection.requestRejection(req)
    if (rejection !== undefined) { res.statusCode = rejection; res.end(); return }
    if (req.method !== 'GET' && req.method !== 'PUT') { res.statusCode = 405; res.setHeader('allow', 'GET, PUT'); res.end(); return }
    try {
      const store = await storeFactory()
      const defaults = JSON.parse(await readScenes())
      if (req.method === 'GET') {
        const dockLayouts = await store.transact(state => {
          const config = resolveSceneConfiguration(defaults, state)
          const normalized = normalizeDockLayouts(config, state.dockLayouts, state.sceneWorkbench?.layouts)
          rememberDockLayouts(state, normalized)
          return normalized
        })
        json(res, 200, dockLayouts)
        return
      }
      const text = await readBody(req, MAX_DOCK_LAYOUT_BODY)
      if (text === null) { json(res, 413, { error: 'request-too-large' }); return }
      let input
      try { input = JSON.parse(text) } catch { json(res, 400, { error: 'invalid-json' }); return }
      const dockLayouts = await store.transact(state => {
        let normalized
        try {
          normalized = validateDockLayouts(resolveSceneConfiguration(defaults, state), input, {
            existingDockLayouts: state.dockLayouts,
            legacySceneLayouts: state.sceneWorkbench?.layouts,
          })
        } catch { return null }
        rememberDockLayouts(state, normalized)
        return normalized
      })
      if (!dockLayouts) { json(res, 400, { error: 'invalid-dock-layout' }); return }
      json(res, 200, dockLayouts)
    } catch (error) {
      ctx.logger?.error?.(`tradeloom-shell: dock layout route failed: ${String(error)}`)
      json(res, 503, { error: 'dock-layout-unavailable' })
    }
  }
}

function privateIpv4(address) {
  if (typeof address !== 'string' || !isIPv4(address)) return false
  const octets = address.split('.').map(Number)
  return octets[0] === 10
    || (octets[0] === 172 && octets[1] >= 16 && octets[1] <= 31)
    || (octets[0] === 192 && octets[1] === 168)
}

export function createMobileLinkHandler(ctx) {
  return async (req, res) => {
    const rejection = ctx.connection.requestRejection(req)
    if (rejection !== undefined) { res.statusCode = rejection; res.end(); return }
    if (req.method !== 'GET') { res.statusCode = 405; res.setHeader('allow', 'GET'); res.end(); return }

    try {
      const { protocol, host, port } = ctx.webServer
      const configuredPort = process.env.TRADELOOM_DSH_BIND_PORT ?? '3088'
      if (!/^[1-9][0-9]*$/.test(configuredPort) || Number(configuredPort) > 65535 || (protocol !== 'http:' && protocol !== 'https:') || !privateIpv4(host) || Number(port) !== Number(configuredPort)) {
        json(res, 503, { error: 'mobile-link-unavailable' })
        return
      }
      const origin = new URL(`${protocol}//${host}:${String(port)}`).origin
      const url = ctx.connection.authenticatedUrl(origin)
      if (typeof url !== 'string') throw new Error('invalid authenticated URL')
      json(res, 200, { url })
    } catch {
      json(res, 503, { error: 'mobile-link-unavailable' })
    }
  }
}

export function createHostOriginAccessors(getAuthority, getResolvedAuthority) {
  const notReady = () => Object.assign(new Error('origin authority is not ready'), { code: 'origin_authority_not_ready' })
  return Object.freeze({
    verifyRequest: async input => (await getAuthority()).verifyRequest(input),
    claimRequestReplay(origin) {
      const authority = getResolvedAuthority()
      if (!authority || typeof authority.claimRequestReplay !== 'function') throw notReady()
      return authority.claimRequestReplay(origin)
    },
    completeRequestReplay(origin, response) {
      const authority = getResolvedAuthority()
      if (!authority || typeof authority.completeRequestReplay !== 'function') throw notReady()
      return authority.completeRequestReplay(origin, response)
    },
    captureAtEnqueue(origin) {
      const authority = getResolvedAuthority()
      if (!authority) {
        if (origin === undefined || origin === null) return undefined
        throw notReady()
      }
      return authority.captureAtEnqueue(origin)
    },
    retainOriginWork(origin, options) {
      const authority = getResolvedAuthority()
      if (!authority) throw notReady()
      if (typeof authority.retainOriginWork !== 'function') throw notReady()
      return authority.retainOriginWork(origin, options)
    },
    captureQueuedOrigin(origin, workId, owner) {
      const authority = getResolvedAuthority()
      if (!authority) throw notReady()
      if (typeof authority.captureQueuedOrigin !== 'function') throw notReady()
      return authority.captureQueuedOrigin(origin, workId, owner)
    },
    releaseOriginWork(origin, workId, reason, owner) {
      const authority = getResolvedAuthority()
      if (!authority) throw notReady()
      if (typeof authority.releaseOriginWork !== 'function') throw notReady()
      return authority.releaseOriginWork(origin, workId, reason, owner)
    },
    cancelOrigin(origin, workIds, owner, reason) {
      const authority = getResolvedAuthority()
      if (!authority) throw notReady()
      if (typeof authority.cancelOrigin !== 'function') throw notReady()
      return authority.cancelOrigin(origin, workIds, owner, reason)
    },
    withVerifiedRequestOrigin(origin, callback) {
      const authority = getResolvedAuthority()
      if (!authority) throw notReady()
      return authority.withVerifiedRequestOrigin(origin, callback)
    },
    withProoflessRequestOrigin(callback) {
      const authority = getResolvedAuthority()
      return authority ? authority.withProoflessRequestOrigin(callback) : callback()
    },
    isProoflessExternalRequest() { return getResolvedAuthority()?.isProoflessExternalRequest() === true },
    runDetachedDriver(callback) {
      const authority = getResolvedAuthority()
      return authority ? authority.runDetachedDriver(callback) : callback()
    },
    currentRequestOrigin() { return getResolvedAuthority()?.currentRequestOrigin() },
    currentToolExecution() { return getResolvedAuthority()?.currentToolExecution() },
    runToolExecution(exec, callback) {
      const authority = getResolvedAuthority()
      if (!authority) {
        if (exec?.operationOrigin === undefined) return callback(exec)
        throw notReady()
      }
      return authority.runToolExecution(exec, callback)
    },
    inheritFromParentExecution(exec) {
      const authority = getResolvedAuthority()
      if (!authority) throw notReady()
      return authority.inheritFromParentExecution(exec)
    },
    transactSceneMemory: (origin, action, sceneId, value) => getAuthority().then(authority => authority.transactSceneMemory(origin, action, sceneId, value)),
    updateSceneMemory: (origin, sceneId, expectedRevision, transform) => getAuthority().then(authority => authority.updateSceneMemory(origin, sceneId, expectedRevision, transform)),
    sourceForOrigin(origin) {
      const authority = getResolvedAuthority()
      if (!authority) throw notReady()
      return authority.sourceForOrigin(origin)
    },
    revoke: origin => getAuthority().then(authority => authority.revoke(origin)),
  })
}

export function apply(ctx, config = {}) {
  const enabled = businessProxyEnabled(config)
  const nativeWorkflowReadiness = createNativeWorkflowReadiness()
  ctx.provide(NATIVE_WORKFLOW_READINESS, nativeWorkflowReadiness)
  const nativeWorkflowRuntime = createWorkflowNativeHostComposition(ctx, config)
  ctx.provide('nativeWorkflowRuntime', nativeWorkflowRuntime)
  ctx.effect(() => async () => { try { await nativeWorkflowRuntime.dispose() } finally { nativeWorkflowReadiness.close() } })
  const mcpRuntime = createMcpRuntimeRegistry(ctx)
  ctx.provide('mcpRuntime', mcpRuntime)
  ctx.effect(() => () => mcpRuntime.close())
  const sceneRotationHostEpoch = randomUUID()
  let originAuthorityPromise
  let resolvedOriginAuthority
  const getOriginAuthority = () => originAuthorityPromise ??= (async () => {
    const store = await createStateStore()
    resolvedOriginAuthority = createExecutionOriginAuthority({
      stateStore: store,
      isSessionLive: origin => {
        try {
          const archived = ctx.workspaceRegistry?.archivedSessionIds
          if (!Array.isArray(archived) || archived.includes(origin.sessionId)) return false
          const workspace = ctx.workspaceRegistry.get(origin.workspaceId)
          return Boolean(workspace && workspace.path === origin.workspacePath)
        } catch { return false }
      },
      isSessionDurable: async origin => {
        try {
          if (!Array.isArray(ctx.workspaceRegistry?.archivedSessionIds)
            || ctx.workspaceRegistry.archivedSessionIds.includes(origin.sessionId)) return false
          const workspace = ctx.workspaceRegistry.get(origin.workspaceId)
          if (!workspace || workspace.path !== origin.workspacePath) return false
          const stillCurrent = await ensureDurableRoleSession(ctx, origin.sessionId, workspace, origin.workspacePath, origin.agentPreset, false)
          return stillCurrent() && Array.isArray(ctx.workspaceRegistry.archivedSessionIds)
            && !ctx.workspaceRegistry.archivedSessionIds.includes(origin.sessionId)
        } catch { return false }
      },
    })
    return resolvedOriginAuthority
  })()
  const originAccessors = createHostOriginAccessors(getOriginAuthority, () => resolvedOriginAuthority)
  const sceneMemoryOriginAuthority = Object.freeze({
    registerGrant: input => getOriginAuthority().then(async authority => {
      if (['tradeloom/webai-task', 'tradeloom/webai-directory-control'].includes(input?.endpoint) || input?.nativeDirectory !== undefined) throw Object.assign(Error('automatic website tasks removed'), { code: 'unsupported_capability' })
      const source = input?.source
      if (!source || source.scope !== 'role' || !Number.isSafeInteger(source.guestId)
        || !Number.isSafeInteger(source.generation) || typeof source.sceneId !== 'string'
        || typeof source.panelId !== 'string' || typeof source.sessionId !== 'string'
        || typeof source.bindingRevision !== 'string') throw Object.assign(new Error('unowned role guest'), { code: 'unowned_guest' })
      const store = await createStateStore()
      const state = await store.read()
      const scenes = resolveSceneConfiguration(JSON.parse(await readFile(new URL('./scenes.json', import.meta.url), 'utf8')), state)
      const scene = scenes.scenes.find(item => item.id === source.sceneId)
      const panel = scene?.panels.find(item => item.id === source.panelId)
      const role = panel?.roleId ?? scene?.roleId
      if (!panel || !['native-chat', 'native-workspace'].includes(panel.type) || !ROLE_IDS.includes(role)) {
        throw Object.assign(new Error('role panel unavailable'), { code: 'unowned_guest' })
      }
      const binding = state.roles?.[role]
      if (!binding || binding.agentPreset !== ROLE_PRESETS[role]) {
        throw Object.assign(new Error('role binding unavailable'), { code: 'stale_role_binding' })
      }
      if (binding.sessionId !== source.sessionId || getRoleBindingRevision(state, role) !== source.bindingRevision) {
        throw Object.assign(new Error('role guest belongs to a stale binding'), { code: 'stale_role_binding' })
      }
      const workspacePath = await roleWorkspacePath(role)
      if (binding.workspacePath !== workspacePath) throw Object.assign(new Error('role workspace changed'), { code: 'stale_role_binding' })
      const grantInput = input
      const grant = await authority.registerGrant({
        ...grantInput,
        source: void 0,
        issuer: {
          scope: 'role', guestId: source.guestId, generation: source.generation,
          sceneId: scene.id, panelId: panel.id, roleId: role,
          sessionId: binding.sessionId, workspaceId: binding.workspaceId,
          workspacePath: binding.workspacePath, agentPreset: binding.agentPreset,
          bindingRevision: source.bindingRevision,
        },
      })
      return grant
    }),
    ...originAccessors,
    dispose: async () => {
      if (resolvedOriginAuthority) resolvedOriginAuthority.dispose()
    },
  })
  const customerAnalysis = customerAnalysisAuthority(ctx)
  ctx.provide('sceneMemoryOriginAuthority', sceneMemoryOriginAuthority)
  ctx.provide('workflowFileAuthority', createWorkflowFileAuthority(ctx))
  // Public lazy lookup does not make legacy Host/read routes depend on task
  // admission. Missing authority never authorizes a native mutation.
  const taskAuthority = () => ctx.get?.('nativeTaskAuthority')
  applyBusinessPolicy(ctx, { taskAttribution: {
    attributionFor: exec => taskAuthority()?.adapter.attributionFor(exec) ?? null,
    scopesForChild: (parent, childId) => taskAuthority()?.adapter.scopesForChild(parent, childId),
  } })
  applyBusinessProxy(ctx, { businessProxyEnabled: enabled })
  ctx.effect(() => {
    const stopAnalysis = ctx.webServer.register({ kind: 'exact', path: CUSTOMER_ANALYSIS, handler: customerAnalysisHandler(ctx, customerAnalysis) })
    const disposeSceneMemory = ctx.webServer.register({ kind: 'exact', path: SCENE_MEMORY_ROUTE, handler: createSceneMemoryHandler(ctx, sceneMemoryOriginAuthority) })
    const sessionAudio = createSessionAudioHandler(ctx, sceneMemoryOriginAuthority)
    const disposeSessionAudio = ctx.webServer.register({ kind: 'exact', path: SESSION_AUDIO_ROUTE, handler: sessionAudio.handle })
    const disposeMcpRuntime = ctx.webServer.register({ kind: 'exact', path: MCP_RUNTIME_ROUTE, handler: createMcpRuntimeHandler(ctx, sceneMemoryOriginAuthority, mcpRuntime) })
    const artifact = createNativeArtifactHandler(ctx, { authorizeImport: createNativeImportAuthorizer(ctx) })
    const disposeArtifacts = ctx.webServer.register({ kind: 'exact', path: NATIVE_ARTIFACT_COLLECTION, handler: artifact.handle })
    const disposeArtifactFile = ctx.webServer.register({ kind: 'exact', path: NATIVE_ARTIFACT_FILE, handler: artifact.handle })
    const disposeNativeWorkflow = ctx.webServer.register({ kind: 'exact', path: WORKFLOW_NATIVE_UI_ROUTE, handler: createWorkflowNativeUiHandler(ctx, { getTaskAuthority: taskAuthority }) })
    const disposeWorkflow = ctx.webServer.register({ kind: 'exact', path: WORKFLOW_ROUTE, handler: createWorkflowHandler(ctx) })
    const disposeSession = ctx.webServer.register({ kind: 'exact', path: ROUTE, handler: createSessionHandler(ctx) })
    const disposeNewSession = ctx.webServer.register({ kind: 'exact', path: NEW_SESSION_ROUTE, handler: createNewSessionHandler(ctx) })
    const disposeProfile = ctx.webServer.register({ kind: 'exact', path: PROFILE_ROUTE, handler: createProfileHandler(ctx) })
    const disposeMobileLink = ctx.webServer.register({ kind: 'exact', path: MOBILE_LINK_ROUTE, handler: createMobileLinkHandler(ctx) })
    const disposeSourceShellBinding = ctx.webServer.register({ kind: 'exact', path: '/tradeloom/source-shell/resolve-binding', handler: createSourceShellBindingHandler(ctx) })
    const disposeAssistantPresets = ctx.webServer.register({ kind: 'exact', path: ASSISTANT_PRESETS_ROUTE, handler: createAssistantPresetsHandler(ctx) })
    const disposeAssistantPresetSessionAccess = ctx.webServer.register({ kind: 'exact', path: ASSISTANT_PRESET_SESSION_ACCESS_ROUTE, handler: createAssistantPresetSessionAccessHandler(ctx) })
    const disposeScenes = ctx.webServer.register({ kind: 'exact', path: SCENES_ROUTE, handler: createScenesHandler(ctx) })
    const disposeSceneLayouts = ctx.webServer.register({ kind: 'exact', path: SCENE_LAYOUTS_ROUTE, handler: createSceneLayoutsHandler(ctx) })
    const disposeDockLayouts = ctx.webServer.register({ kind: 'exact', path: DOCK_LAYOUTS_ROUTE, handler: createDockLayoutsHandler(ctx) })
    const disposeToolSchemas = registerToolSchemas(ctx)
    const disposeSkillsOpen = registerSkillsOpen(ctx)
    const disposeAgentCapabilities = ctx.webServer.register({ kind: 'exact', path: AGENT_CAPABILITIES_ROUTE, handler: createAgentCapabilitiesHandler(ctx) })
    const agentConfiguration = createAgentConfigurationResources(ctx)
    const disposeAgentConfiguration = ctx.webServer.register({ kind: 'exact', path: AGENT_CONFIGURATION_ROUTE, handler: agentConfiguration.configurationHandler })
    const snapshotsHandler = createAgentConfigurationSnapshotsHandler(ctx, { snapshotOperations: agentConfiguration.snapshotOperations })
    const disposeAgentConfigurationSnapshots = ctx.webServer.register({ kind: 'exact', path: AGENT_CONFIGURATION_SNAPSHOTS_ROUTE, handler: snapshotsHandler })
    const sceneRotation = createSceneRotationHandlers(ctx, {
      readManagedConfigurationIdentityUnderLock: agentConfiguration.readManagedConfigurationIdentityUnderLock,
      withManagedConfigurationLock: agentConfiguration.withManagedConfigurationLock,
      getHostEpoch: () => sceneRotationHostEpoch,
      ensureDurableRoleSession: (...args) => ensureDurableRoleSession(...args),
      reconcileCreatedSession: createRotationSessionReconciler(ctx),
    })
    const disposeSceneRotationPreview = ctx.webServer.register({ kind: 'exact', path: SCENE_ROTATION_PREVIEW_ROUTE, handler: sceneRotation.preview })
    const disposeSceneRotationConfirm = ctx.webServer.register({ kind: 'exact', path: SCENE_ROTATION_CONFIRM_ROUTE, handler: sceneRotation.confirm })
    const disposeSceneRotationStatus = ctx.webServer.register({ kind: 'exact', path: SCENE_ROTATION_STATUS_ROUTE, handler: sceneRotation.status })
    const disposeSceneRotationResume = ctx.webServer.register({ kind: 'exact', path: SCENE_ROTATION_RESUME_ROUTE, handler: sceneRotation.resume })
    const disposeSceneRotationCancel = ctx.webServer.register({ kind: 'exact', path: SCENE_ROTATION_CANCEL_ROUTE, handler: sceneRotation.cancel })
    const disposeSceneRotationAbandon = ctx.webServer.register({ kind: 'exact', path: SCENE_ROTATION_ABANDON_ROUTE, handler: sceneRotation.abandon })
    const diagnostics = createDiagnosticsHandler(ctx)
    const disposeDiagnostics = ctx.webServer.register({ kind: 'exact', path: DIAGNOSTICS_ROUTE, handler: diagnostics.handle })
    const listenerIdentityRoute = registerListenerIdentityRoute(ctx)
    return async () => {
      let listenerDisposalError
      try { await listenerIdentityRoute.dispose() } catch (error) { listenerDisposalError = error }
      try {
        stopAnalysis()
        disposeSceneMemory()
        disposeMcpRuntime()
        disposeSessionAudio()
        await sessionAudio.dispose()
        await sceneMemoryOriginAuthority.dispose()
        await sceneRotation.dispose()
        artifact.dispose()
        diagnostics.dispose()
        disposeDiagnostics()
        disposeSceneRotationAbandon()
        disposeSceneRotationCancel()
        disposeSceneRotationResume()
        disposeSceneRotationStatus()
        disposeSceneRotationConfirm()
        disposeSceneRotationPreview()
        disposeArtifacts()
        disposeArtifactFile()
        disposeNativeWorkflow()
        disposeWorkflow()
        disposeSession()
        disposeNewSession()
        disposeProfile()
        disposeMobileLink()
        disposeSourceShellBinding()
        disposeAssistantPresetSessionAccess()
        disposeAssistantPresets()
        disposeScenes()
        disposeSceneLayouts()
        disposeDockLayouts()
        disposeAgentCapabilities()
        disposeAgentConfigurationSnapshots()
        disposeAgentConfiguration()
        disposeToolSchemas()
        disposeSkillsOpen()
      } finally {
        if (listenerDisposalError) throw listenerDisposalError
      }
    }
  }, 'tradeloom-shell: protected session and profile routes')
}

