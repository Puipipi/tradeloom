'use strict'

const assert = require('node:assert/strict')
const { test } = require('node:test')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { cloudflarePublishLock } = require('../cloudflare-connector.cjs')
const { validatePublish, prepareCloudflare, resolveCloudflareTarget, PublishError } = require('../cloudflare-publish.cjs')

const account = 'a'.repeat(32)
const zone = 'b'.repeat(32)
const recordId = 'c'.repeat(32)
const tunnelId = 'd4f2f2af-06ed-4d13-85fd-d447e39116e1'
const hostname = 'workbench.example.test'
const target = 'https://' + hostname
const origin = 'http://127.0.0.1:27417'
const input = { zone: 'example.test', hostname, token: 'z'.repeat(40) }
const runtimeToken = 'a'.repeat(120)
const accountVerify = '/accounts/' + account + '/tokens/verify'
const tunnelBase = '/accounts/' + account + '/cfd_tunnel'
const tunnelPath = tunnelBase + '/' + tunnelId
const dnsBase = '/zones/' + zone + '/dns_records'

async function fixture(t) {
  const dataRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'tl-cloudflare-test-'))
  t.after(() => fs.rm(dataRoot, { recursive: true, force: true }))
  const calls = []
  const changes = []
  const state = { records: [], allowed: true }
  const result = value => Response.json({ success: true, result: value })
  const dependencies = {
    dataRoot, origin, authorize: async () => state.allowed,
    connector: async (operation, payload) => {
      calls.push(operation)
      if (operation === 'prepare') assert.deepEqual(payload, { target, tunnelId, token: runtimeToken })
      return true
    },
    fetch: async (url, options) => {
      const resource = new URL(url)
      assert.equal(resource.origin, 'https://api.cloudflare.com')
      assert.equal(options.headers.Authorization, 'Bearer ' + input.token)
      assert.equal(options.redirect, 'error')
      assert.equal(options.credentials, 'omit')
      const pathname = resource.pathname.replace('/client/v4', '')
      calls.push(options.method + ' ' + pathname)
      const body = options.body && JSON.parse(options.body)
      if (body) changes.push({ method: options.method, pathname, body })
      if (pathname === accountVerify) {
        if (!state.accountToken) return new Response(null, { status: 401 })
        return result({ status: state.accountToken })
      }
      if (pathname === '/user/tokens/verify') {
        if (state.accountToken || state.rejectUserToken) return new Response(null, { status: 401 })
        return result({ status: 'active' })
      }
      if (pathname === '/zones') {
        if (state.zoneError) throw new Error(state.zoneError)
        const name = resource.searchParams.get('name')
        if (name) assert.equal(name, input.zone)
        return result([{ id: zone, status: 'active', name: name || input.zone, account: { id: account } }])
      }
      if (pathname === dnsBase && options.method === 'GET') {
        assert.equal(resource.searchParams.get('name.exact'), hostname)
        if (state.forbidden) return new Response(null, { status: 403 })
        return result(state.records)
      }
      if (pathname === tunnelBase && options.method === 'GET') {
        assert.match(resource.searchParams.get('name'), /^tradeloom-[0-9a-f]{32}$/)
        assert.equal(resource.searchParams.get('is_deleted'), 'false')
        return result(state.tunnel ? [state.tunnel] : [])
      }
      if (pathname === tunnelBase && options.method === 'POST') {
        if (state.denyTunnel) return { ok: false, status: 403, json: () => { state.deniedBodyRead = true } }
        state.tunnel = { ...body, id: tunnelId, account_tag: account, deleted_at: null }
        if (state.interruptTunnel) throw Error('simulated transport failure after write')
        return result(state.tunnel)
      }
      if (pathname === tunnelPath + '/configurations') {
        if (options.method === 'PUT') {
          state.configuration = { ...body, source: 'cloudflare', tunnel_id: tunnelId }
          if (state.cloudflareDefaults) {
            state.configuration = { version: 1, config: {
              ...body.config,
              ingress: [body.config.ingress[0], { hostname: '', path: '', service: 'http_status:404', originRequest: {} }],
              originRequest: {}, 'warp-routing': { enabled: false },
            } }
          }
          if (state.interruptConfig) throw Error('simulated transport failure after write')
          return result(state.configuration)
        }
        return state.configuration ? result(state.configuration) : new Response(null, { status: 404 })
      }
      if (pathname === dnsBase && options.method === 'POST') {
        state.records = [{ ...body, id: recordId }]
        if (state.interruptDns) throw Error('simulated transport failure after write')
        return result(state.records[0])
      }
      if (pathname === tunnelPath + '/token') return result(runtimeToken)
      assert.fail('unexpected Cloudflare API route ' + pathname)
    },
  }
  return { dependencies, state, calls, changes, publish: () => prepareCloudflare(dependencies, input) }
}

test('limits publishing to an exact first-level subdomain in the selected active zone', () => {
  assert.deepEqual(validatePublish({ ...input, hostname: hostname.toUpperCase() }), input)
  for (const invalid of ['example.test', 'outside.test', 'workbench.dev.example.test',
    'workbench.example.test:8443', 'https://workbench.example.test', '*.example.test', 'workbench.example.test/path']) {
    assert.throws(() => validatePublish({ ...input, hostname: invalid }))
  }
})

test('resolves a bare hostname or exact HTTPS origin against its one authorized active zone', async t => {
  const { dependencies, state } = await fixture(t)
  const resolved = await resolveCloudflareTarget(dependencies, { hostname, token: input.token })
  assert.deepEqual(resolved, { hostname, zone: input.zone, target })
  const httpsResolved = await resolveCloudflareTarget(dependencies, { hostname: target + '/', token: input.token })
  assert.deepEqual(httpsResolved, resolved)
  for (const invalid of [target + '/path', target + ':443', 'https://user@' + hostname,
    target + '?next=other', target + '#section', 'https://' + hostname + ':8443']) {
    await assert.rejects(resolveCloudflareTarget(dependencies, { hostname: invalid, token: input.token }), PublishError)
  }
  const defaulted = await resolveCloudflareTarget(dependencies, { hostname: '', token: input.token })
  assert.deepEqual(defaulted, { hostname: 'workbench.' + input.zone, zone: input.zone, target: 'https://workbench.' + input.zone })
  state.zoneError = 'synthetic provider outage'
  await assert.rejects(resolveCloudflareTarget(dependencies, { hostname: '', token: input.token }), PublishError)
})

test('rejects an occupied exact DNS name during read-only target resolution', async t => {
  const { dependencies, state, calls, changes } = await fixture(t)
  state.records = [{ type: 'CNAME', content: tunnelId + '.cfargotunnel.com', proxied: true, name: hostname, id: recordId }]
  await assert.rejects(resolveCloudflareTarget(dependencies, { hostname, token: input.token }), error => {
    assert.ok(error instanceof PublishError)
    assert.match(error.message, /此域名已有 DNS 记录.*新公司请选择尚未使用的域名/u)
    return true
  })
  assert.deepEqual(calls, ['GET /zones', 'GET ' + accountVerify, 'GET /user/tokens/verify', 'GET ' + dnsBase])
  assert.equal(changes.length, 0)
  await assert.rejects(fs.readFile(path.join(dependencies.dataRoot, 'cloudflare-publish.json'), 'utf8'), { code: 'ENOENT' })
})

test('pins account to the live zone and reads back owned tunnel, config and DNS before staging', async t => {
  const { publish, calls, changes, dependencies } = await fixture(t)
  assert.equal(await publish(), target)
  assert.deepEqual(calls, ['check', 'GET /zones', 'GET ' + accountVerify, 'GET /user/tokens/verify', 'GET ' + dnsBase,
    'GET ' + tunnelBase, 'POST ' + tunnelBase, 'GET ' + tunnelBase,
    'GET ' + tunnelPath + '/configurations', 'PUT ' + tunnelPath + '/configurations', 'GET ' + tunnelPath + '/configurations',
    'GET ' + dnsBase, 'POST ' + dnsBase, 'GET ' + dnsBase, 'GET ' + tunnelPath + '/token', 'prepare'])
  const [tunnel, config, dns] = changes
  assert.deepEqual(tunnel.body, { name: tunnel.body.name, config_src: 'cloudflare' })
  assert.deepEqual(config.body, { config: { ingress: [
    { hostname, service: origin, originRequest: { httpHostHeader: hostname } }, { service: 'http_status:404' },
  ] } })
  assert.deepEqual(dns.body, {
    name: hostname, content: tunnelId + '.cfargotunnel.com', type: 'CNAME', proxied: true, ttl: 1, comment: tunnel.body.name,
  })
  const journal = await fs.readFile(path.join(dependencies.dataRoot, 'cloudflare-publish.json'), 'utf8')
  assert.doesNotMatch(journal, new RegExp(input.token + '|' + runtimeToken))
  assert.equal(await publish(), target)
  assert.equal(changes.length, 3)
})

for (const stage of ['Tunnel', 'Config', 'Dns']) {
  test('recovers the same resources after an ambiguous ' + stage + ' write', async t => {
    const { publish, state, changes } = await fixture(t)
    state['interrupt' + stage] = true
    await assert.rejects(publish)
    state['interrupt' + stage] = false
    assert.equal(await publish(), target)
    assert.equal(changes.length, 3)
  })
}

test('leaves a foreign or edited exact DNS record untouched', async t => {
  const { publish, state, changes, calls } = await fixture(t)
  const foreign = { type: 'CNAME', content: tunnelId + '.cfargotunnel.com', proxied: true, name: hostname, id: recordId }
  state.records = [foreign]
  await assert.rejects(publish, /DNS/u)
  assert.equal(changes.length, 0)
  assert.ok(!calls.includes('GET ' + tunnelBase))
  state.records = []
  await publish()
  state.records[0].comment = 'edited'
  await assert.rejects(publish, /DNS/u)
  assert.equal(changes.length, 3)
})

test('stops on forbidden capability, lost authorization and configuration drift', async t => {
  const { publish, state, changes } = await fixture(t)
  state.forbidden = true
  await assert.rejects(publish, /Cloudflare/u)
  state.forbidden = false
  state.allowed = false
  await assert.rejects(publish)
  assert.equal(changes.length, 0)
  state.allowed = true
  await publish()
  state.configuration.config.ingress.unshift({ hostname: 'other.example.test', service: origin })
  await assert.rejects(publish)
  assert.equal(changes.length, 3)
})

test('accepts inert Cloudflare defaults and guards verified configuration from later resets', async t => {
  const { publish, state, changes } = await fixture(t)
  state.cloudflareDefaults = true
  const defaults = { version: 0, config: { ingress: [{ hostname: '', path: '', service: 'http_status:404', originRequest: {} }] } }
  state.configuration = defaults
  assert.equal(await publish(), target)
  assert.equal(await publish(), target)
  assert.equal(changes.length, 3)
  state.configuration = defaults
  await assert.rejects(publish)
  assert.equal(changes.length, 3)
})

test('Windows holds the cross-process publish lock until its client releases it', { skip: process.platform !== 'win32' }, async t => {
  const { dependencies: { dataRoot } } = await fixture(t)
  const first = await cloudflarePublishLock(dataRoot)
  assert.ok(first?.held())
  try {
    assert.equal(await cloudflarePublishLock(dataRoot + path.sep), null)
  } finally { first.release() }
  const next = await cloudflarePublishLock(dataRoot)
  try { assert.ok(next?.held()) } finally { next?.release() }
})
test('verifies an account bearer only against the account returned by the selected zone', async t => {
  const { publish, calls, changes, state } = await fixture(t)
  state.rejectUserToken = true
  await assert.rejects(publish, /Cloudflare/u)
  assert.equal(changes.length, 0)
  state.accountToken = 'disabled'
  await assert.rejects(publish)
  assert.equal(changes.length, 0)
  calls.length = 0
  state.accountToken = 'active'
  assert.equal(await publish(), target)
  assert.deepEqual(calls.slice(0, 4), ['check', 'GET /zones', 'GET ' + accountVerify, 'GET ' + dnsBase])
  assert.ok(!calls.includes('GET /user/tokens/verify'))
})
test('locates a denied tunnel creation and retries against the same journal without other writes', async t => {
  const { publish, state, calls, changes, dependencies } = await fixture(t)
  state.denyTunnel = true
  const journalPath = path.join(dependencies.dataRoot, 'cloudflare-publish.json')
  let firstJournal
  for (let attempt = 0; attempt < 2; attempt += 1) {
    await assert.rejects(publish, error => {
      assert.ok(error instanceof PublishError)
      assert.equal(error.status, 403)
      assert.match(error.message, /创建专用隧道.*请核对.*Cloudflare Tunnel Write.*同一域名重试/u)
      for (const value of [input.token, runtimeToken, account, zone]) assert.ok(!error.message.includes(value))
      return true
    })
    assert.deepEqual(calls.splice(0), ['check', 'GET /zones', 'GET ' + accountVerify,
      'GET /user/tokens/verify', 'GET ' + dnsBase, 'GET ' + tunnelBase, 'POST ' + tunnelBase])
    assert.equal(state.deniedBodyRead, undefined)
    const journal = await fs.readFile(journalPath, 'utf8')
    if (attempt === 0) firstJournal = journal
    assert.equal(journal, firstJournal)
    const saved = JSON.parse(journal)
    assert.equal(saved.tunnelAttempted, true)
    assert.equal(saved.name, changes[attempt].body.name)
    for (const key of ['tunnelId', 'configVerified', 'dnsAttempted', 'dnsId']) assert.ok(!Object.hasOwn(saved, key))
  }
})

test('locates a zone transport error without exposing its underlying details', async t => {
  const { publish, state, changes } = await fixture(t)
  state.zoneError = 'synthetic-provider-error'
  await assert.rejects(publish, error => {
    assert.match(error.message, /读取站点区域.*同一域名重试/u)
    assert.ok(!error.message.includes(state.zoneError))
    return true
  })
  assert.equal(changes.length, 0)
})
