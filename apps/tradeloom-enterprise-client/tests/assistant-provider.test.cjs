const assert = require('node:assert/strict')
const path = require('node:path')
const { existsSync, mkdtempSync, realpathSync, rmSync, symlinkSync, writeFileSync } = require('node:fs')
const { tmpdir } = require('node:os')
const { after, test } = require('node:test')
const { createAssistantProvider } = require('../../tradeloom-launcher/enterprise-dsh/assistant-provider.cjs')

const origin = 'https://enterprise.example.invalid'
const policyRevision = 'a'.repeat(64)
const scopePath = '/enterprise/workbench/assistant-scope/'
const runtime = { root: path.resolve('pinned-runtime') }
const userData = realpathSync(mkdtempSync(path.join(tmpdir(), 'tl-enterprise-assistant-')))
after(() => rmSync(userData, { recursive: true, force: true }))
const profileBase = path.join(userData, 'enterprise-profiles')
const scopeHeaders = { 'x-tradeloom-desktop-scope-request': 'synthetic-marker' }
const binding = { sceneId: 'products', panelId: 'native-chat', roleId: 'product' }

function fixture({ tenant = origin, subject = '1'.repeat(64), role = 'owner', base = profileBase,
  personal = ['products', 'records'], hasLocalDeepSeekKey, readLocalDeepSeekKey, resolveMemoryScope } = {}) {
  const controller = new AbortController()
  const hostLifetime = new AbortController()
  const calls = []
  const control = { owns: true, ownerTools: true, subject, revision: policyRevision, workspace: 'workspace-a', bindingRevision: '2' }
  const session = {
    async fetch(url, options) {
      assert.equal(options.credentials, 'include')
      assert.equal(options.redirect, 'error')
      assert.equal(new URL(url).origin, tenant)
      const scopeRequest = url === tenant + scopePath
      assert.deepEqual(options.headers, scopeRequest ? scopeHeaders : undefined)
      calls.push(scopeRequest ? 'scope' : 'policy')
      const policy = { ui_revision: control.revision, configuration_conflict: false, role,
        authentication: { email_verified: true }, capabilities: { local_workbench: true, owner_tools: control.ownerTools }, workbench: { personal } }
      return { ok: true, url: scopeRequest ? url : control.policyResponseUrl ?? url, json: async () => scopeRequest
        ? { scope: control.subject, revision: control.revision } : policy }
    },
  }
  const transport = {
    signal: hostLifetime.signal,
    async resolveRoleBinding(request) {
      assert.equal(request.isCurrent(), true)
      calls.push('bind')
      return { sceneId: request.sceneId, panelId: request.panelId, roleId: request.roleId,
        sessionId: 'fixture-session', workspaceId: control.workspace, bindingRevision: control.bindingRevision }
    },
    async stop() { calls.push('stop'); hostLifetime.abort() },
  }
  const provider = createAssistantProvider({ origin: tenant, session, profileBase: base, scopeHeaders, runtime,
    ownsSession: () => control.owns, hasLocalDeepSeekKey, readLocalDeepSeekKey, resolveMemoryScope,
    async launchHost(options) {
      calls.push({ profile: options.profileRoot, options })
      assert.equal(realpathSync(options.profileRoot), options.profileRoot)
      control.afterLaunch?.()
      await options.readDeepSeekKey?.().then(value => { control.keyReceived = value })
      return transport
    },
  })
  const options = { mode: 'personal', origin: tenant, session, ...binding, policyRevision, generation: 1,
    signal: controller.signal, authorizeRequest: () => ({ scope: 'role' }), authorizeGuest: () => true }
  return { provider, options, controller, transport, calls, control }
}

test('opens the exact role and isolates profiles by enterprise, subject and role', async () => {
  const original = fixture()
  const mounted = await original.provider.open(original.options)
  assert.equal(mounted.sessionId, 'fixture-session')
  assert.equal(mounted.isCurrent(), true)
  const firstLaunch = original.calls.find(call => call.profile)
  assert.ok(existsSync(firstLaunch.profile))
  assert.deepEqual(firstLaunch.options.authorizeRequest({}), { scope: 'role' })
  const variants = [fixture({ tenant: 'https://other.example.invalid' }), fixture({ subject: '2'.repeat(64) }), fixture()]
  Object.assign(variants[2].options, { sceneId: 'center', roleId: 'center' })
  const roots = [firstLaunch.profile]
  for (const variant of variants) {
    assert.ok(await variant.provider.open(variant.options))
    roots.push(variant.calls.find(call => call.profile).profile)
  }
  assert.equal(new Set(roots).size, roots.length)
  assert.equal(await original.provider.open(original.options), null)
  original.controller.abort()
  const same = fixture()
  assert.ok(await same.provider.open(same.options))
  assert.equal(same.calls.find(call => call.profile).profile, firstLaunch.profile)
  assert.equal(mounted.isCurrent(), false)
  assert.equal(firstLaunch.options.authorizeGuest('boot'), false)
  same.controller.abort()
  for (const variant of variants) variant.controller.abort()
})

test('fails closed for an unowned session, stale policy, unapproved seat or a non-owner', async () => {
  const candidate = fixture()
  assert.equal(await candidate.provider.open({ ...candidate.options, session: {} }), null)
  assert.deepEqual(candidate.calls, [])
  assert.equal(await candidate.provider.open({ ...candidate.options, policyRevision: 'b'.repeat(64) }), null)
  assert.equal(await candidate.provider.open({ ...candidate.options, roleId: 'center' }), null)
  assert.equal(await candidate.provider.open({ ...candidate.options, panelId: 'assistant-center' }), null)
  assert.equal(await candidate.provider.open({ ...candidate.options, panelId: 'assistant-delivery', roleId: 'delivery' }), null)
  assert.ok(candidate.calls.every(call => typeof call === 'string'))
  const registrar = fixture({ role: 'registrar' })
  assert.equal(await registrar.provider.open(registrar.options), null)
  assert.deepEqual(registrar.calls, ['scope', 'policy'])
})

test('accepts an empty Electron response URL and rejects a reported cross-origin policy URL', async () => {
  const accepted = fixture()
  accepted.control.policyResponseUrl = ''
  assert.ok(await accepted.provider.open(accepted.options))
  accepted.controller.abort()
  const rejected = fixture()
  rejected.control.policyResponseUrl = 'https://other.example.invalid/enterprise/capabilities/?ui=1'
  assert.equal(await rejected.provider.open(rejected.options), null)
  assert.deepEqual(rejected.calls, ['scope', 'policy'])
})

test('opens a granted optional seat and reuses its role profile and bound session after close', async () => {
  const first = fixture({ subject: '3'.repeat(64) })
  const second = fixture({ subject: '3'.repeat(64) })
  const optional = { sceneId: 'products', panelId: 'assistant-center', roleId: 'center' }
  for (const candidate of [first, second]) {
    const resolve = candidate.transport.resolveRoleBinding
    candidate.transport.resolveRoleBinding = request => {
      const { sceneId, panelId, roleId } = request
      assert.deepEqual({ sceneId, panelId, roleId }, optional)
      return resolve(request)
    }
  }
  const opened = await first.provider.open({ ...first.options, ...optional })
  assert.equal(opened.sessionId, 'fixture-session')
  first.controller.abort()
  const reopened = await second.provider.open({ ...second.options, ...optional })
  assert.equal(reopened.sessionId, opened.sessionId)
  assert.equal(first.calls.find(call => call.profile).profile, second.calls.find(call => call.profile).profile)
  second.controller.abort()
})

test('synthetic optional seats keep their logical identity and authorize only the exact legacy role binding', async t => {
  const candidate = fixture({ personal: ['records', 'orders', 'workflows'] })
  t.after(() => candidate.controller.abort())
  const logical = { sceneId: 'runs', panelId: 'assistant-order-production' }
  const native = { sceneId: 'order-production', panelId: 'native-chat', roleId: 'order-production' }
  const proof = { scope: 'role', guestId: 7, generation: 1, ...logical,
    sessionId: 'fixture-session', bindingRevision: '2' }
  const attempts = []
  const resolve = candidate.transport.resolveRoleBinding
  let falsifyTuple = false
  candidate.transport.resolveRoleBinding = async request => {
    const { sceneId, panelId, roleId, expectedSessionId } = request
    assert.deepEqual({ sceneId, panelId, roleId }, native)
    attempts.push(expectedSessionId)
    const result = await resolve(request)
    return falsifyTuple ? { ...result, ...logical } : result
  }
  const mounted = await candidate.provider.open({ ...candidate.options,
    ...logical, roleId: native.roleId, authorizeRequest: () => proof,
    authorizeGuest: (_operation, value) => value ?? true })
  assert.equal(mounted.sessionId, proof.sessionId)
  const { options } = candidate.calls.find(call => call.profile)
  const nativeProof = { ...proof, sceneId: native.sceneId, panelId: native.panelId }
  assert.deepEqual(options.authorizeRequest({}), nativeProof)
  assert.deepEqual(options.authorizeGuest('grant', proof), nativeProof)
  assert.equal(options.authorizeGuest('grant', { ...proof, sessionId: 'wrong-session' }), false)
  assert.equal(options.authorizeGuest('grant', { ...proof, ...native }), false)
  assert.equal(options.authorizeGuest('boot'), true)
  assert.equal(await mounted.verifyWorkflowBinding(() => true), true)
  falsifyTuple = true
  assert.equal(await mounted.verifyWorkflowBinding(() => true), false)
  assert.deepEqual(attempts, [undefined, proof.sessionId, proof.sessionId])
})

test('rejects a junction or symbolic link at the enterprise profile base', async () => {
  const alias = path.join(userData, 'aliased-profiles')
  symlinkSync(profileBase, alias, 'junction')
  const candidate = fixture({ base: alias })
  assert.equal(await candidate.provider.open(candidate.options), null)
  assert.ok(candidate.calls.every(call => typeof call === 'string'))
})

test('stops a host before mounting when the verified identity changes during startup or binding', async () => {
  const duringStartup = fixture()
  duringStartup.control.afterLaunch = () => { duringStartup.control.subject = '2'.repeat(64) }
  assert.equal(await duringStartup.provider.open(duringStartup.options), null)
  assert.equal(duringStartup.calls.includes('bind'), false)
  assert.equal(duringStartup.calls.at(-1), 'stop')

  const duringBinding = fixture()
  const resolveBinding = duringBinding.transport.resolveRoleBinding
  duringBinding.transport.resolveRoleBinding = async request => {
    const resolved = await resolveBinding(request)
    duringBinding.control.revision = 'b'.repeat(64)
    return resolved
  }
  assert.equal(await duringBinding.provider.open(duringBinding.options), null)
  assert.equal(duringBinding.calls.at(-1), 'stop')
})

test('workflow authorization requires the original login scope, workspace and binding revision at send time', async () => {
  const candidate = fixture({ subject: '4'.repeat(64) })
  try {
    const mounted = await candidate.provider.open(candidate.options)
    const resolveRoleBinding = candidate.transport.resolveRoleBinding
    candidate.transport.resolveRoleBinding = request => {
      assert.equal(request.expectedSessionId, 'fixture-session')
      assert.equal(request.sceneId, binding.sceneId)
      assert.equal(request.panelId, binding.panelId)
      return resolveRoleBinding(request)
    }
    assert.equal(await mounted.verifyWorkflowBinding(() => true), true)
    candidate.control.workspace = 'workspace-b'
    assert.equal(await mounted.verifyWorkflowBinding(() => true), false)
    candidate.control.workspace = 'workspace-a'
    candidate.control.bindingRevision = '3'
    assert.equal(await mounted.verifyWorkflowBinding(() => true), false)
    candidate.control.bindingRevision = '2'
    candidate.control.subject = '5'.repeat(64)
    assert.equal(await mounted.verifyWorkflowBinding(() => true), false)
    assert.equal(await mounted.verifyWorkflowBinding(() => false), false)
  } finally {
    candidate.controller.abort()
  }
})


test('reopening allowed role Hosts resolves only the current local owner key', async () => {
  const { randomUUID } = require('node:crypto')
  let key = randomUUID()
  let reads = 0
  const subject = '1'.repeat(64)
  const readLocalDeepSeekKey = async scope => {
    reads++
    return scope === subject ? key : undefined
  }
  const hasLocalDeepSeekKey = scope => scope === subject && key !== undefined
  const first = fixture({ hasLocalDeepSeekKey, readLocalDeepSeekKey })
  assert.ok(await first.provider.open(first.options))
  assert.ok(first.control.keyReceived === key)
  first.controller.abort()
  key = randomUUID()
  const reopened = fixture({ hasLocalDeepSeekKey, readLocalDeepSeekKey })
  assert.ok(await reopened.provider.open(reopened.options))
  assert.ok(reopened.control.keyReceived === key)
  reopened.controller.abort()

  const another = fixture({ hasLocalDeepSeekKey, readLocalDeepSeekKey })
  Object.assign(another.options, { sceneId: 'center', roleId: 'center' })
  assert.ok(await another.provider.open(another.options))
  assert.ok(another.control.keyReceived === key)
  another.controller.abort()

  const downgraded = fixture({ hasLocalDeepSeekKey, readLocalDeepSeekKey })
  downgraded.control.afterLaunch = () => { downgraded.control.ownerTools = false }
  const before = reads
  assert.ok(await downgraded.provider.open(downgraded.options))
  assert.equal(reads, before)
  assert.ok(downgraded.control.keyReceived === undefined)
  downgraded.controller.abort()

  key = undefined
  const deleted = fixture({ hasLocalDeepSeekKey, readLocalDeepSeekKey })
  assert.ok(await deleted.provider.open(deleted.options))
  assert.ok(deleted.control.keyReceived === undefined)
  assert.equal(deleted.calls.filter(call => call === 'policy').length, 1)
  deleted.controller.abort()
})

test('role recall reads only the exact bound scene after owner and durable binding verification', async t => {
  const root = realpathSync(mkdtempSync(path.join(userData, 'recall-')))
  const file = path.join(root, 'workbench-memory.json')
  const handoff = { previous: 'only products {{literal}}', activeProjects: '', changes: '', next: '', blockers: '' }
  const makeScene = (id, previous) => ({ id, handoff: { ...handoff, previous }, projects: [], archive: [] })
  const save = previous => writeFileSync(file, JSON.stringify({
    version: 1, revision: 1, rules: 'unrelated rules',
    scenes: [makeScene('products', previous), makeScene('records', 'unrelated scene')],
    shared: { notices: ['unrelated shared'], tasks: [], index: [] },
  }))
  save(handoff.previous)
  let reads = 0
  let verifies = true
  let owner = '1'.repeat(64)
  let active = true
  const candidate = fixture({ async resolveMemoryScope({ signal, authorize, policyRevision: revision }) {
    reads++
    assert.equal(revision, policyRevision)
    if (signal.aborted || !await authorize()) return null
    return { profileRoot: root, identity: owner, verify: async () => verifies && await authorize() }
  } })
  candidate.options.isRecallCurrent = () => active
  t.after(() => candidate.controller.abort())
  assert.ok(await candidate.provider.open(candidate.options))
  const { resolveRoleHandoff } = candidate.calls.find(call => call.profile).options
  const signal = candidate.options.signal
  assert.equal(await resolveRoleHandoff('unrelated-session', signal), null)
  assert.equal(reads, 0)
  const recall = () => resolveRoleHandoff('fixture-session', signal)
  const markdown = await recall()
  assert.match(markdown, /^## §〇 当前交接\n/u)
  assert.match(markdown, /only products \{\{literal\}\}/u)
  assert.doesNotMatch(markdown, /unrelated/u)
  save('')
  assert.equal(await recall(), null)
  save(handoff.previous)
  verifies = false
  assert.equal(await recall(), null)
  verifies = true
  owner = '2'.repeat(64)
  assert.equal(await recall(), null)
  owner = '1'.repeat(64)
  candidate.control.ownerTools = false
  assert.equal(await recall(), null)
  candidate.control.ownerTools = true
  candidate.control.bindingRevision = '3'
  assert.equal(await recall(), null)
  candidate.control.bindingRevision = '2'
  active = false
  assert.equal(await recall(), null)
})
