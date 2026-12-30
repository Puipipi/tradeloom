import assert from 'node:assert/strict'
import { mkdtemp, realpath, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import account from '../enterprise-dsh/account-provider.cjs'
import { apply } from '../enterprise-dsh/stock-tools/index.mjs'

const home = path.resolve(fileURLToPath(new URL('../../../../', import.meta.url)))

function register(enabled = '1', profile = home) {
  const before = { DSH_HOME: process.env.DSH_HOME, TRADELOOM_ACCOUNT_STOCK_TOOLS: process.env.TRADELOOM_ACCOUNT_STOCK_TOOLS }
  const tools = {}
  try {
    process.env.DSH_HOME = profile
    process.env.TRADELOOM_ACCOUNT_STOCK_TOOLS = enabled
    apply({ tools: { register(tool) {
      assert.ok(!Object.hasOwn(tools, tool.name))
      tools[tool.name] = tool
    } } })
    return tools
  } finally {
    for (const [key, value] of Object.entries(before)) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
  }
}

test('stock registration describes a bounded page of movements with per-entry company scope', () => {
  assert.deepEqual(register('0'), {})
  assert.deepEqual(register('1', path.join(home, 'other')), {})
  const tools = register()
  assert.deepEqual(Object.keys(tools).sort(), ['tradeloom_stock_entry_detail', 'tradeloom_stock_entry_list'])
  const { description, parameters } = tools.tradeloom_stock_entry_list
  assert.match(description, /up to 20\b/i)
  assert.match(description, /ERPNext connection/i)
  assert.match(description, /company on each entry/i)
  assert.doesNotMatch(description, /signed.in company|single company|all (?:stock )?entries/i)
  assert.match(description, /movements.*not current stock balances/i)
  assert.match(description, /next_offset.*continue/i)
  assert.equal(parameters.additionalProperties, false)
  assert.deepEqual(Object.keys(parameters.properties), ['offset'])
})

// Stand in for the native Host IPC channel only. The registered tools and account reader run as shipped.
function connect(t, readStock, signal) {
  assert.equal(process.connected, undefined)
  assert.equal(process.send, undefined)
  const errors = []
  t.after(() => {
    delete process.connected
    delete process.send
    assert.deepEqual(errors, [])
  })
  process.connected = true
  process.send = (message, callback) => {
    assert.equal(message.type, 'tradeloom-stock-read')
    const reply = data => process.emit('message', {
      type: 'tradeloom-stock-result', requestId: message.requestId, data,
    })
    callback(null)
    readStock(message.query, signal).then(reply, error => { errors.push(error); reply(null) })
  }
}

test('the stock tools render one mixed-company page, continue explicitly and check detail scope', async t => {
  const root = await mkdtemp(path.join(await realpath(tmpdir()), 'tl-stock-read-'))
  t.after(async () => {
    assert.equal(await realpath(root), root)
    await rm(root, { recursive: true })
  })
  await writeFile(path.join(root, 'release-manifest.json'), '{}')
  const origin = 'https://stock.example.invalid'
  const signal = new AbortController().signal
  const rows = Array.from({ length: 21 }, (_, i) => ({
    doctype: 'Stock Entry', data: { name: 'STE-' + i, company: i % 2 ? 'B' : 'A' },
    external_ref: { name: 'STE-' + i, doctype: 'Stock Entry' },
  }))
  const calls = []
  let reader, revision = 'v1'
  const session = { async fetch(url, options) {
    const { origin: base, pathname, searchParams } = new URL(url)
    assert.equal(base, origin)
    assert.equal(options.method, 'GET')
    const args = Object.fromEntries(searchParams)
    calls.push(args)
    if (pathname === '/enterprise/business/api/erpnext/records') {
      const start = Number(args.offset)
      const records = rows.slice(start, start + Number(args.limit))
      return Response.json({ doctype: 'Stock Entry', records, next_offset: records.length === 20 ? start + 20 : null })
    }
    assert.equal(pathname, '/enterprise/business/api/erpnext/record')
    if (args.name === 'STE-2') revision = 'v2'
    return Response.json(args.name === 'STE-2' ? rows[2] : rows[1])
  } }
  const provider = account.createAccountProvider({
    mode: 'personal', origin, session, profileBase: path.join(root, 'profiles'), runtime: { root },
    ownsSession: () => true, readAccountScope: async () => ({ scope: 'stock-test', revision }),
    async launchHost(options) {
      reader = options.readStock
      return { signal, async stop() {} }
    },
  })
  assert.ok(await provider.open({ signal, policyRevision: revision, authorize: async () => true }))
  connect(t, reader, signal)
  const { tradeloom_stock_entry_list: list, tradeloom_stock_entry_detail: detail } = register()
  const exec = { agent: { session: { header: {} } }, signal }
  async function read(tool, args) {
    const result = await tool.execute(args, exec)
    assert.equal(result.ok, true)
    const [part] = tool.output.render(args, result)
    assert.equal(part.type, 'text')
    const rendered = JSON.parse(part.text)
    assert.deepEqual(rendered, result)
    return JSON.parse(rendered.data)
  }
  for (const bad of [{ offset: -1 }, { company: 'A' }, { limit: 100 }, { submit: true }]) {
    assert.equal((await list.execute(bad, exec)).error_code, 'invalid_arguments')
  }
  assert.equal(calls.length, 0)
  const first = await read(list, {})
  assert.deepEqual(calls, [{ doctype: 'Stock Entry', offset: '0', limit: '20' }])
  assert.deepEqual(first, { doctype: 'Stock Entry', records: rows.slice(0, 20), next_offset: 20 })
  const last = await read(list, { offset: first.next_offset })
  assert.deepEqual(calls[1], { doctype: 'Stock Entry', offset: '20', limit: '20' })
  assert.deepEqual(last, { doctype: 'Stock Entry', records: rows.slice(20), next_offset: null })
  assert.deepEqual(await read(detail, { name: 'STE-1' }), rows[1])
  assert.deepEqual(calls[2], { doctype: 'Stock Entry', name: 'STE-1' })
  // A mismatched name, then an exact reply after a scope change, must both be withheld.
  for (const name of ['STE-0', 'STE-2']) {
    assert.deepEqual(await detail.execute({ name }, exec), { ok: false, error_code: 'stock_read_unavailable', data: '' })
  }
  assert.equal((await list.execute({}, exec)).error_code, 'stock_read_unavailable')
  assert.equal(calls.length, 5)
})
