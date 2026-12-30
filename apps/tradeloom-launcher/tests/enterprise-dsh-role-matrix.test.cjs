const assert = require('node:assert/strict')
const { test } = require('node:test')
const { mkdtempSync, realpathSync, rmSync } = require('node:fs')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { projectWorkbench } = require('../enterprise-dsh/projection.cjs')
const { createAssistantProvider } = require('../enterprise-dsh/assistant-provider.cjs')
const { scenes } = require('../../../packages/tradeloom-shell/scenes.json')

const kinds = {
  center: ['overview', 'source', 'customer', 'sku', 'order', 'delivery', 'inbox'],
  'user-profile': ['source'], product: ['sku', 'customer'],
  'order-production': ['order'], delivery: ['delivery', 'inbox'],
}
const origin = 'https://enterprise.fixture.test'
const revision = 'a'.repeat(64)
const full = {
  role: 'owner', ui_revision: revision, configuration_conflict: false,
  capabilities: { local_workbench: true, owner_tools: true, business_data: true, order_followup: true, customer_insights: true },
  workbench: { personal: ['records', 'customers', 'products', 'orders', 'deliveries', 'workflows'] },
}

for (const localOwner of [false, true]) {
  test((localOwner ? 'Local Owner' : 'Personal') + ' checks every native seat and its read scope', async t => {
    const { ROLE_DEFINITIONS } = await import('../../../packages/tradeloom-shell/roles.js')
    const base = realpathSync.native(mkdtempSync(path.join(tmpdir(), 'role-matrix-')))
    t.after(() => rmSync(base, { recursive: true, force: true }))
    const policy = { ...full, authentication: localOwner ? { windows_local_owner: true } : { email_verified: true } }
    const { assistantSeats } = projectWorkbench(policy, 'personal', localOwner)
    assert.equal(assistantSeats.size, 40)
    const session = { async fetch(url, init) {
      assert.equal(new URL(url).origin, origin)
      if (url.endsWith('/assistant-scope/')) return Response.json({ revision, scope: 'b'.repeat(64) })
      if (url.endsWith('/capabilities/?ui=1')) return Response.json(policy)
      assert.equal(new URL(url).pathname, '/enterprise/workbench/assistant/records/')
      assert.equal(init.headers.get('X-TradeLoom-Revision'), revision)
      return Response.json({ ok: true, kind: new URL(url).searchParams.get('kind') })
    } }
    const profiles = new Map()
    for (const seat of assistantSeats.values()) {
      const abort = new AbortController()
      const { roleId, panelId, sceneId } = seat
      const role = ROLE_DEFINITIONS.find(r => r.id === roleId)
      assert.equal(seat.label, role.assistantLabel)
      let read
      const provider = createAssistantProvider({
        origin, session, localOwner, ownsSession: () => true, profileBase: path.join(base, 'profiles'),
        runtime: { root: base }, launchHost: async options => {
          assert.equal(options.enterpriseRole, roleId)
          if (profiles.has(roleId)) assert.equal(profiles.get(roleId), options.profileRoot)
          profiles.set(roleId, options.profileRoot)
          read = options.readRecords
          const host = new AbortController()
          return { signal: host.signal, stop() { host.abort() }, async resolveRoleBinding(target) {
            const scene = scenes.find(s => s.id === target.sceneId)
            const panel = scene.panels.find(p => p.id === target.panelId)
            assert.equal(panel.type, 'native-chat')
            const actualRole = panel.roleId ?? scene.roleId
            assert.equal(actualRole, roleId, seat.id)
            return { ...target, roleId: actualRole, workspaceId: 'workspace', bindingRevision: '1', sessionId: actualRole }
          } }
        },
      })
      const args = { origin, session, mode: 'personal', roleId, panelId, sceneId,
        generation: 1, policyRevision: revision, signal: abort.signal,
        authorizeGuest: () => true, authorizeRequest: () => true, isRecallCurrent: () => true }
      assert.equal(await provider.open({ ...args, roleId: roleId === 'center' ? 'product' : 'center' }), null)
      try {
        const opened = await provider.open(args)
        assert.equal(opened?.sessionId, roleId, seat.id)
        for (const kind of kinds.center) {
          const result = await read(opened.sessionId, { kind }, abort.signal)
          assert.equal(Boolean(result), kinds[roleId].includes(kind), seat.id + ' ' + kind)
        }
        assert.equal(await read('another-session', { kind: kinds[roleId][0] }, abort.signal), null)
      } finally { abort.abort() }
    }
    assert.equal(new Set(profiles.values()).size, 5)
  })
}

test('member and registrar cannot use owner assistant seats', () => {
  for (const role of ['member', 'registrar']) {
    const result = projectWorkbench({ ...full, role, authentication: { email_verified: true } }, 'personal')
    assert.equal(result.assistantSeats.size, 0)
  }
})

test('owner assistant seats survive a denied reader grant and reject revoked record results', async t => {
  const base = realpathSync.native(mkdtempSync(path.join(tmpdir(), 'role-reader-policy-')))
  t.after(() => rmSync(base, { recursive: true, force: true }))
  const grants = full.capabilities
  let records = 0
  async function check(capabilities, exercise) {
    const policy = { ...full, capabilities, authentication: { email_verified: true } }
    const abort = new AbortController()
    let currentRevision = revision, read, revokeDuringRead = false
    const revoke = () => { currentRevision = 'c'.repeat(64) }
    const session = { async fetch(url) {
      if (url.endsWith('/capabilities/?ui=1')) return Response.json(policy)
      if (url.endsWith('/assistant-scope/')) return Response.json({ revision: currentRevision, scope: 'b'.repeat(64) })
      assert.equal(new URL(url).pathname, '/enterprise/workbench/assistant/records/')
      records++
      if (revokeDuringRead) revoke()
      return Response.json({ ok: true, kind: new URL(url).searchParams.get('kind') })
    } }
    const provider = createAssistantProvider({
      origin, session, ownsSession: () => true, profileBase: path.join(base, 'profiles'), runtime: { root: base },
      async launchHost(options) {
        read = options.readRecords
        const host = new AbortController()
        return { signal: host.signal, stop() { host.abort() }, async resolveRoleBinding(target) {
          return { ...target, workspaceId: 'workspace', sessionId: 'bound', bindingRevision: '1' }
        } }
      },
    })
    try {
      const opened = await provider.open({
        origin, session, mode: 'personal', sceneId: 'center', panelId: 'native-chat', roleId: 'center',
        generation: 1, policyRevision: revision, signal: abort.signal, authorizeGuest: () => true,
        authorizeRequest: () => true, isRecallCurrent: () => true,
      })
      assert.equal(opened?.sessionId, 'bound')
      await exercise(read && (kind => read('bound', { kind }, abort.signal)), () => { revokeDuringRead = true })
    } finally { abort.abort() }
  }
  for (const key of ['local_workbench', 'owner_tools', 'business_data', 'order_followup']) {
    for (const value of [false, undefined]) {
      await check({ ...grants, [key]: value }, read => assert.equal(read, undefined, key))
    }
  }
  await check({ ...grants, customer_insights: false }, async (read, revokeDuringRead) => {
    assert.equal(await read('customer'), null)
    assert.equal(records, 0, 'do not issue a customer query without insights access')
    assert.ok(await read('source'))
    revokeDuringRead()
    assert.equal(await read('source'), null, 'permission revision changed before delivery')
    assert.equal(await read('source'), null, 'stale requests cannot start another data read')
    assert.equal(records, 2)
  })
})
