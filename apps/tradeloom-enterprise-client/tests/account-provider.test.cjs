const assert = require('node:assert/strict')
const { createHash, randomUUID } = require('node:crypto')
const { mkdtempSync, realpathSync, rmSync, writeFileSync } = require('node:fs')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { createAccountProvider } = require('../../tradeloom-launcher/enterprise-dsh/account-provider.cjs')

test('only the Personal native account hands the current owner key to a starting Host', async t => {
  const root = realpathSync(mkdtempSync(path.join(tmpdir(), 'tl-account-provider-')))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  writeFileSync(path.join(root, 'release-manifest.json'), '{}')
  const scope = 'a'.repeat(64)
  const revision = 'b'.repeat(64)
  const secret = randomUUID()
  for (const scenario of ['personal', 'missing', 'changed', 'server']) {
    const mode = scenario === 'server' ? 'server' : 'personal'
    const controller = new AbortController()
    const approved = { scope, revision }
    let key, scopeChecks = 0, reads = 0
    const provider = createAccountProvider({
      origin: 'https://account.example.invalid', mode, profileBase: path.join(root, scenario),
      runtime: { root, release: 'stage6.17' },
      ownsSession: () => true,
      readAccountScope: async () => {
        scopeChecks++
        return { ...approved }
      },
      hasLocalDeepSeekKey: () => scenario !== 'missing',
      async readLocalDeepSeekKey(subject, policyRevision) {
        reads++
        assert.equal(subject, scope)
        assert.equal(policyRevision, revision)
        if (scenario === 'changed') approved.scope = 'c'.repeat(64)
        return secret
      },
      async launchHost(options) {
        key = await options.readDeepSeekKey?.()
        return { signal: controller.signal, async stop() {} }
      },
    })
    const account = await provider.open({
      signal: controller.signal, policyRevision: revision,
      authorize: async () => true, authorizeRequest: () => true, authorizeGuest: () => true,
    })
    assert.equal(Boolean(account), scenario !== 'changed')
    assert.ok(scenario === 'personal' ? key === secret : key === undefined)
    assert.equal(reads, ['personal', 'changed'].includes(scenario) ? 1 : 0)
    assert.equal(scopeChecks, ['personal', 'changed'].includes(scenario) ? 5 : 3)
  }
})

test('Enterprise memory reuses account profile identity and revokes on a new session or policy', async t => {
  const root = realpathSync(mkdtempSync(path.join(tmpdir(), 'tl-memory-provider-')))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  writeFileSync(path.join(root, 'release-manifest.json'), '{}')
  const origin = 'https://account.example.invalid'
  const scope = 'a'.repeat(64)
  const revision = 'b'.repeat(64)
  for (const mode of ['personal', 'server']) {
    let current = { scope, revision }
    let owns = true
    let launches = 0
    const profileBase = path.join(root, mode)
    const controller = new AbortController()
    const provider = createAccountProvider({
      origin, mode, profileBase, runtime: { root, release: 'stage6.17' },
      ownsSession: () => owns, readAccountScope: async () => current,
      launchHost: async () => { launches++ },
    })
    const opts = { signal: controller.signal, authorize: async () => true, policyRevision: revision }
    const memory = await provider.resolveMemoryScope(opts)
    const key = mode === 'personal'
      ? createHash('sha256').update(JSON.stringify([origin, scope])).digest('hex') : scope
    assert.equal(memory.profileRoot, path.join(profileBase, key))
    assert.equal(await memory.verify(), true)
    current = { scope: 'c'.repeat(64), revision }
    assert.equal(await memory.verify(), false)
    current = { scope, revision: 'd'.repeat(64) }
    assert.equal(await provider.resolveMemoryScope(opts), null)
    current = { scope, revision }
    owns = false
    assert.equal(await memory.verify(), false)
    assert.equal(await provider.resolveMemoryScope(opts), null)
    assert.equal(launches, 0)
  }
})
