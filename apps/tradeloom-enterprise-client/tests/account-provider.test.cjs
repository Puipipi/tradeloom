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

test('Owner Stock Entry reads stay in the verified account session and reject a changed scope', async t => {
  const root = realpathSync(mkdtempSync(path.join(tmpdir(), 'tl-stock-provider-')))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  writeFileSync(path.join(root, 'release-manifest.json'), '{}')
  const origin = 'https://account.example.invalid'
  const signal = new AbortController().signal
  const scope = { scope: 'a'.repeat(64), revision: 'b'.repeat(64) }
  const calls = []
  let current = scope, reader
  let reply = { doctype: 'Stock Entry', records: [], next_offset: 20 }
  const session = { async fetch(url, options) {
    calls.push({ url: new URL(url), options })
    if (calls.length === 3) current = { ...scope, scope: 'c'.repeat(64) }
    return Response.json(reply)
  } }
  for (const edition of ['server', 'local-owner', 'personal']) {
    const mode = edition === 'personal' ? 'personal' : 'server'
    const provider = createAccountProvider({
      origin, session, mode, profileBase: path.join(root, edition), runtime: { root },
      ...(edition === 'local-owner' ? { stockTools: true } : {}),
      ownsSession: () => true, readAccountScope: async () => current,
      async launchHost(options) {
        reader = options.readStock
        return { signal, async stop() {} }
      },
    })
    assert.ok(await provider.open({
      signal, policyRevision: scope.revision,
      authorize: async () => true, authorizeRequest: () => true, authorizeGuest: () => true,
    }))
    assert.equal(typeof reader, edition === 'server' ? 'undefined' : 'function')
  }
  assert.equal(await reader({ kind: 'list', offset: 0, url: 'https://example.invalid' }, signal), null)
  assert.equal(await reader({ kind: 'detail', name: '' }, signal), null)
  assert.equal(calls.length, 0)

  assert.deepEqual(JSON.parse(await reader({ kind: 'list', offset: 20 }, signal)), reply)
  assert.equal(calls[0].url.pathname, '/enterprise/business/api/erpnext/records')
  assert.deepEqual(Object.fromEntries(calls[0].url.searchParams), { doctype: 'Stock Entry', offset: '20', limit: '20' })
  reply = { doctype: 'Stock Entry', data: { name: 'STE #1' }, external_ref: { name: 'STE #1' } }
  assert.deepEqual(JSON.parse(await reader({ kind: 'detail', name: 'STE #1' }, signal)), reply)
  assert.equal(calls[1].url.pathname, '/enterprise/business/api/erpnext/record')
  assert.equal(calls[1].url.searchParams.get('name'), 'STE #1')
  for (const { url, options } of calls) {
    assert.equal(url.origin, origin)
    assert.equal(options.method, 'GET')
    assert.equal(options.credentials, 'include')
    assert.equal(options.redirect, 'error')
    assert.equal(options.headers, undefined)
    assert.equal(options.signal, signal)
  }
  assert.equal(await reader({ kind: 'detail', name: 'STE #1' }, signal), null)
  assert.equal(await reader({ kind: 'detail', name: 'STE #1' }, signal), null)
  assert.equal(calls.length, 3)
})
