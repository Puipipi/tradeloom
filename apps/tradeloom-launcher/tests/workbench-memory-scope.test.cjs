'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const { compileFunction } = require('node:vm')
const { createRequire } = require('node:module')
const { readFile, writeFile, mkdtemp, mkdir, rm, realpath, copyFile, rename } = require('node:fs/promises')
const path = require('node:path')
const { tmpdir } = require('node:os')
const { pathToFileURL } = require('node:url')
const { createAccountProvider } = require('../enterprise-dsh/account-provider.cjs')
const { createWorkbenchMemoryStore } = require('../enterprise-dsh/workbench-memory.cjs')

const dir = path.resolve(__dirname, '../enterprise-dsh')
const tagKey = 'TRADELOOM_ACCOUNT_MEMORY_TAG'
const flag = 'TRADELOOM_ACCOUNT_MEMORY_PROMPT'
const second = 'b'.repeat(64)

async function fixture(t, mode = 'personal') {
  const root = await realpath(await mkdtemp(path.join(tmpdir(), 'tl-scope-')))
  const saved = new Map([tagKey, flag, 'DSH_HOME', 'TRADELOOM_SCENE_HANDOFF_PROMPT', 'TRADELOOM_ENTERPRISE_ROLE']
    .map(key => [key, process.env[key]]))
  t.after(async () => {
    for (const [key, value] of saved) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
    await rm(root, { recursive: true, force: true })
  })
  for (const key of saved.keys()) delete process.env[key]
  await writeFile(path.join(root, 'release-manifest.json'), '{}')
  const state = { scope: 'a'.repeat(64), revision: 'c'.repeat(64), allowed: true }
  const lifetime = new AbortController()
  const auth = { signal: lifetime.signal, authorize: () => state.allowed, authorizeRequest: () => true,
    authorizeGuest: () => true, policyRevision: state.revision }
  let options
  const provider = createAccountProvider({
    mode, origin: 'https://offline.invalid', runtime: { root, release: 'stage6.17' },
    profileBase: path.join(root, 'accounts'), ownsSession: () => true,
    session: { fetch: async () => Response.json({ scope: state.scope, revision: state.revision }) },
    launchHost: async input => {
      options = input
      return { signal: lifetime.signal, stop: async () => {} }
    },
  })
  // Exercise the real launch decision. Stop at the call boundary without creating a child.
  const source = path.join(dir, 'native-host.cjs')
  const load = compileFunction(await readFile(source, 'utf8'), ['module', 'require'])
  async function capture(input = {}, prepared = {}, during = () => {}) {
    let observed, released = false
    const mod = { exports: {} }
    load(mod, key => {
      if (key === 'node:child_process') return { spawn: (_, __, { env }) => {
        observed = { tag: env[tagKey], flag: env[flag] }
        throw new Error('End of synthetic launch')
      } }
      if (key === './native-host-runtime.cjs') return { prepareNativeHost: async () => {
        during()
        return { accountMemory: true, home: path.join(options.profileRoot, 'native-dsh-host'),
          releaseProfile: () => { released = true }, ...prepared }
      } }
      return createRequire(source)(key)
    })
    await assert.rejects(mod.exports.startNativeHost({ ...options, ...input }), /launch interrupted/)
    assert.equal(released, true)
    return observed
  }
  async function open() {
    assert.ok(await provider.open(auth))
    const scope = await provider.resolveMemoryScope(auth)
    const owner = Object.freeze({ owner: scope.identity, title: 'same' })
    const store = createWorkbenchMemoryStore(scope.profileRoot, { projectOwner: owner, authorize: scope.verify })
    return { scope, owner, store, file: path.join(scope.profileRoot, 'workbench-memory.json') }
  }
  return { state, open, capture }
}

async function reader(scope, observed) {
  const home = path.join(scope.profileRoot, 'native-dsh-host')
  const project = path.join(home, 'profiles', 'desktop')
  const runtime = path.join(dir, 'native-host-runtime.cjs')
  const load = compileFunction(await readFile(runtime, 'utf8') + '\nreturn installProfileBundle', ['module', 'require', '__dirname'])
  const install = load({ exports: {} }, createRequire(runtime), dir)
  await mkdir(path.join(project, 'node_modules', '@tradeloom'), { recursive: true })
  await writeFile(path.join(project, 'package.json'), JSON.stringify({ dsh: { profile: { bundles: [] } } }))
  await install(project, new AbortController().signal, 'account-memory-prompt')
  const index = path.join(project, 'node_modules', '@tradeloom', 'dsh-account-memory-prompt', 'index.mjs')
  const api = await import(pathToFileURL(index).href)
  process.env.DSH_HOME = home
  process.env[flag] = observed.flag
  process.env[tagKey] = observed.tag
  let assemble
  api.apply({ on(event, fn) { assert.equal(event, 'system-prompt/assemble'); assemble = fn } })
  assert.equal(typeof assemble, 'function')
  const empty = { sections: [] }
  return {
    rules: () => api.readAccountRules(scope.profileRoot),
    run: (base = empty, context = {}) => assemble(base, context, async () => base),
  }
}

for (const mode of ['personal', 'server']) {
  test(mode + ' verified write and account read agree, role sees only the selected handoff, wrong restore stays unreadable', async t => {
    const { open, capture, state } = await fixture(t, mode)
    const a = await open()
    await a.store.update('orders', 0, { type: 'set-rules', text: 'alpha' }, a.owner)
    await a.store.update('orders', 1, { type: 'save-project', title: 'private' }, a.owner)
    await a.store.update('orders', 2, { type: 'save-handoff', next: 'selected' }, a.owner)
    const visible = await a.store.snapshot('orders', a.owner)
    assert.equal(visible.rules, 'alpha')
    assert.equal(visible.scene.projects[0].title, 'private')
    const role = createWorkbenchMemoryStore(a.scope.profileRoot, { authorize: r => r.operation === 'read' && a.scope.verify() })
    const handoff = await role.snapshot('orders', a.owner)
    assert.equal(handoff.scene.handoff.next, 'selected')
    assert.equal(handoff.rules, '')
    assert.deepEqual(handoff.scene.projects, [])
    process.env[tagKey] = 'd'.repeat(64)
    const launch = await capture()
    assert.equal(launch.flag, '1')
    assert.match(launch.tag, /^[a-f0-9]{64}$/u)
    assert.notEqual(launch.tag, process.env[tagKey])
    assert.notEqual(launch.tag, state.scope)
    assert.equal(launch.tag, JSON.parse(await readFile(a.file, 'utf8')).accountTag)
    const account = await reader(a.scope, launch)
    assert.equal(await account.rules(), 'alpha')
    const first = await account.run()
    assert.deepEqual(first.sections.map(s => s.text), ['alpha'])
    assert.equal(first.sections[0].interpolate, false)
    await a.store.update('orders', 3, { type: 'set-rules', text: 'beta' }, a.owner)
    assert.deepEqual((await account.run(first)).sections.map(s => s.text), ['beta'])
    assert.deepEqual((await account.run(first, { signal: AbortSignal.abort() })).sections, [])
    assert.equal(await account.rules(), 'beta')
    delete process.env[tagKey]
    assert.equal(await account.rules(), '')
    assert.deepEqual((await account.run(first)).sections, [])
    process.env[tagKey] = launch.tag
    state.scope = second
    assert.equal(await a.scope.verify(), false)
    const b = await open()
    assert.notEqual(a.scope.profileRoot, b.scope.profileRoot)
    const next = await capture()
    assert.notEqual(next.tag, launch.tag)
    const other = await reader(b.scope, next)
    assert.equal(await other.rules(), '')
    await copyFile(a.file, b.file)
    await assert.rejects(b.store.snapshot('orders', b.owner), { code: 'MEMORY_FORBIDDEN' })
    assert.equal(await other.rules(), '')
    assert.deepEqual((await other.run(first)).sections, [])
    assert.deepEqual((await account.run(first)).sections, [])
    assert.deepEqual(await readFile(a.file), await readFile(b.file))
  })
}

test('role, unbound launch and unsupported host get no account data even with inherited flags', async t => {
  const { open, capture } = await fixture(t)
  await open()
  process.env[flag] = '1'
  process.env[tagKey] = 'e'.repeat(64)
  for (const [input, prepared] of [[{ account: false }, {}], [{ readAccountMemoryTag: undefined }, {}],
    [{}, { accountMemory: false }], [{}, { sceneMemory: true }], [{}, { sceneRecords: true }], [{}, { roleOriginGrants: true }]]) {
    assert.deepEqual(await capture(input, prepared), { flag: undefined, tag: undefined })
  }
})

test('loss of scope, revision or authorization during preparation stops before launch', async t => {
  const { open, state, capture } = await fixture(t)
  await open()
  const saved = { ...state }
  for (const delta of [{ scope: second }, { revision: second }, { allowed: false }]) {
    Object.assign(state, saved)
    assert.equal(await capture({}, {}, () => Object.assign(state, delta)), undefined)
  }
  Object.assign(state, saved)
  assert.equal(await capture({ readAccountMemoryTag: () => 'invalid' }), undefined)
})

test('an active bound account rejects downgrade, damaged tags and cached or replaced rules', async t => {
  const { open, capture } = await fixture(t)
  const a = await open()
  await a.store.update('orders', 0, { type: 'set-rules', text: 'first' }, a.owner)
  const api = await reader(a.scope, await capture())
  const first = await api.run()
  assert.deepEqual(first.sections.map(s => s.text), ['first'])
  const record = JSON.parse(await readFile(a.file, 'utf8'))
  for (const tag of [null, '', second, undefined]) {
    await writeFile(a.file + '.tmp', JSON.stringify({ ...record, accountTag: tag, rules: 'wrong' }))
    await rename(a.file + '.tmp', a.file)
    assert.deepEqual((await api.run(first)).sections, [])
  }
  await writeFile(a.file, JSON.stringify({ ...record, accountTag: undefined, publications: undefined,
    scenes: [{ projects: [{ review: {} }] }] }))
  assert.equal(await api.rules(), '')
  await rm(a.file)
  assert.deepEqual((await api.run(first)).sections, [])
})
