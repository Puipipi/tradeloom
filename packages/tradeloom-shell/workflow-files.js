import path from 'node:path'
import { createStateStore, getRoleBindingRevision } from './state.js'
import { ROLE_PRESETS } from './roles.js'
import { readAuthorizedCenterBinding } from './workflow-native-binding.js'

import localDirectory from './local-directory.cjs'

const { createWorkflowFiles } = localDirectory
const uuid = /^[0-9a-f-]{36}$/
const reject = () => new Error('工作流目录不可用或已变更。')

// The authenticated desktop child-process channel is the only issuer. Renderer
// and tool requests share the current Host snapshot, including its entry IDs.
export function createWorkflowFileAuthority(ctx, readState = async () => (await createStateStore()).read()) {
  const files = createWorkflowFiles()
  const directoryListeners = new Set()
  // UI folders are independent of AI role sessions. The only caller is the
  // authenticated desktop control channel; each scope token is minted by the
  // trusted launcher for one window/scene pair and is never renderer input.
  const uiScopes = new Map()
  let scope

  async function assertBinding(expected) {
    const state = await readState()
    const binding = state?.roles?.center
    const registry = ctx.workspaceRegistry
    const workspace = binding && registry.get(binding.workspaceId)
    if (!binding || binding.sessionId !== expected.sessionId || binding.agentPreset !== ROLE_PRESETS.center
      || getRoleBindingRevision(state, 'center') !== expected.bindingRevision
      || !Array.isArray(registry.archivedSessionIds) || registry.archivedSessionIds.includes(expected.sessionId)
      || workspace?.id !== binding.workspaceId || workspace.path !== binding.workspacePath
      || !Array.isArray(workspace.sessionIds) || !workspace.sessionIds.includes(expected.sessionId)) throw reject()
  }

  async function transact(expected, request, check, chosen) {
    await check()
    if (!scope || scope.sessionId !== expected.sessionId || scope.bindingRevision !== expected.bindingRevision) {
      scope = expected
    }
    const current = scope
    const result = await files(current, request, async () => {
      await check()
      if (current !== scope) throw reject()
    }, chosen)
    if (['pick', 'revoke', 'enter', 'up', 'open-root'].includes(request.operation)) {
      for (const listener of directoryListeners) listener()
    }
    return result
  }

  return Object.freeze({
    async sceneUi(input) {
      if (!input || Object.keys(input).sort().join(',') !== 'chosen,request,scope'
        || typeof input.scope !== 'string' || !uuid.test(input.scope)
        || !input.request || typeof input.request !== 'object' || Array.isArray(input.request)) throw reject()
      const { scope: token, request, chosen } = input
      const operation = request.operation
      const hasEntry = ['enter', 'preview', 'download', 'open', 'reveal'].includes(operation)
      if (!['pick', 'current', 'revoke', 'up', 'enter', 'preview', 'download', 'open', 'reveal', 'open-directory'].includes(operation)
        || Object.keys(request).sort().join(',') !== (hasEntry ? 'id,operation' : 'operation')
        || hasEntry && (typeof request.id !== 'string' || !uuid.test(request.id))
        || operation === 'pick' && (typeof chosen !== 'string' || !path.isAbsolute(chosen))
        || operation !== 'pick' && chosen !== null) throw reject()
      let owner = uiScopes.get(token)
      if (operation === 'revoke' && !owner) return null
      if (!owner) { owner = Object.freeze({}); uiScopes.set(token, owner) }
      const result = await files(owner, request, async () => {
        if (uiScopes.get(token) !== owner) throw reject()
      }, chosen ?? undefined)
      if (operation === 'revoke') uiScopes.delete(token)
      return result
    },
    onDirectoryChange(listener) {
      directoryListeners.add(listener)
      return () => directoryListeners.delete(listener)
    },
    async desktop(input) {
      const picking = input?.operation === 'pick'
      const opensRoot = input?.operation === 'open-root'
      const hasEntry = ['enter', 'preview', 'download', 'open', 'reveal'].includes(input?.operation)
      const fields = picking ? 'bindingRevision,chosen,operation,sessionId'
        : opensRoot ? 'bindingRevision,expectedPath,operation,sessionId'
        : hasEntry ? 'bindingRevision,id,operation,sessionId' : 'bindingRevision,operation,sessionId'
      if (!input || Object.keys(input).sort().join(',') !== fields
        || typeof input.sessionId !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(input.sessionId)
        || typeof input.bindingRevision !== 'string' || !/^(?:0|[1-9][0-9]{0,63})$/.test(input.bindingRevision)
        || picking && (typeof input.chosen !== 'string' || input.chosen.length > 32767)
        || opensRoot && (typeof input.expectedPath !== 'string' || input.expectedPath.length > 32767 || !path.isAbsolute(input.expectedPath))) throw reject()
      const { sessionId, bindingRevision, chosen, ...request } = input
      const expected = { sessionId, bindingRevision }
      return transact(expected, request, () => assertBinding(expected), chosen)
    },
    async tool(request, execution) {
      if (!['current', 'enter', 'up'].includes(request?.operation)) throw reject()
      execution?.signal?.throwIfAborted()
      const expected = await readAuthorizedCenterBinding(ctx, readState, execution)
      const check = async () => {
        execution?.signal?.throwIfAborted()
        await assertBinding(expected)
        if (ctx.agents.get(expected.parent.id) !== expected.parent || expected.parent.session?.id !== expected.sessionId) throw reject()
        execution?.signal?.throwIfAborted()
      }
      const result = await transact(expected, request, check)
      if (!result) return null
      const { path: _hostPath, ...directory } = result
      return directory
    },
  })
}
