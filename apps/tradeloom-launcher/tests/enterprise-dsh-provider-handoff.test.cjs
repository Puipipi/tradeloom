'use strict'
const { test } = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const fs = require('node:fs/promises')
const { tmpdir } = require('node:os')
const { createAssistantProvider } = require('../enterprise-dsh/assistant-provider.cjs')
const { createAccountProvider } = require('../enterprise-dsh/account-provider.cjs')
const { projectWorkbench } = require('../enterprise-dsh/projection.cjs')
const { createWorkbenchMemoryStore } = require('../enterprise-dsh/workbench-memory.cjs')

async function fixture(t) {
  const root = await fs.mkdtemp(path.join(tmpdir(), 'provider-handoff-'))
  const lifetime = new AbortController()
  t.after(async () => {
    lifetime.abort()
    await new Promise(resolve => setImmediate(resolve))
    await fs.rm(root, { recursive: true, force: true })
  })
  const origin = 'https://offline.invalid'
  const account = 'a'.repeat(64), revision = 'c'.repeat(64)
  const state = { account, epoch: 0, owns: true, allowed: true, ownerTools: true, binding: {} }
  const calls = { scope: 0, policy: 0, binding: 0 }
  const policy = { role: 'owner', ui_revision: revision, authentication: { email_verified: true },
    configuration_conflict: false, capabilities: { local_workbench: true, owner_tools: true },
    workbench: { personal: ['customers', 'products', 'records'] } }
  const seat = projectWorkbench(policy, 'personal').assistantSeats.get('customers/assistant-center')
  assert.equal(seat.fixed, false)
  const session = { async fetch(url) {
    if (url === origin + '/enterprise/workbench/assistant-scope/') {
      calls.scope++
      return Response.json({ scope: state.account, revision })
    }
    assert.equal(url, origin + '/enterprise/capabilities/?ui=1')
    calls.policy++
    return Response.json({ ...policy, capabilities: { ...policy.capabilities, owner_tools: state.ownerTools } })
  } }
  // Only memory scope resolution is used. No runtime or native process is opened.
  await fs.writeFile(path.join(root, 'release-manifest.json'), '{}')
  const config = { origin, session, mode: 'personal', runtime: { root }, ownsSession: () => state.owns }
  const accounts = createAccountProvider({ ...config, profileBase: path.join(root, 'accounts') })
  const scope = await accounts.resolveMemoryScope({ policyRevision: revision, signal: lifetime.signal, authorize: () => true })
  const identity = { owner: scope.identity, title: 'Same title' }
  const store = () => createWorkbenchMemoryStore(scope.profileRoot, { authorize: r => r.identity === identity })
  const snapshot = () => store().snapshot('customers', identity)
  async function save(next, version, scene = 'customers') {
    return store().update(scene, version, { type: 'save-handoff', next, approval: 'approval pending' }, identity)
  }
  await save('other scene', 0, 'products')
  await save('prior text', 1)
  let recall
  const provider = createAssistantProvider({ ...config, profileBase: path.join(root, 'roles'),
    async resolveMemoryScope(args) {
      const memory = await accounts.resolveMemoryScope(args)
      return memory && { ...memory, async verify() {
        await state.onVerify?.()
        return memory.verify()
      } }
    },
    async launchHost(options) {
      recall = options.resolveRoleHandoff
      return { signal: new AbortController().signal, async stop() {},
        async resolveRoleBinding({ sceneId, panelId, roleId, expectedSessionId }) {
          calls.binding++
          if (expectedSessionId) await state.onBinding?.()
          return { sceneId, panelId, roleId, sessionId: 'fixture-session', workspaceId: 'bound',
            bindingRevision: '1', ...state.binding }
        } }
    },
  })
  const opened = await provider.open({ ...seat, ...config, policyRevision: revision, generation: 1,
    signal: lifetime.signal, authorizeRequest: () => false, authorizeGuest: () => false,
    recallEpoch: () => state.epoch, isRecallCurrent: purpose => state.allowed && purpose === 'handoff' })
  assert.ok(opened)
  const reset = () => { calls.binding = calls.policy = calls.scope = 0 }
  reset()
  return { save, snapshot, state, calls, reset, file: path.join(scope.profileRoot, 'workbench-memory.json'),
    read: (id = 'fixture-session', signal = lifetime.signal) => recall(id, signal) }
}

test('a second memory editor commits while the original role is being rechecked', async t => {
  for (const phase of ['scope', 'binding']) await t.test(phase, async t => {
    const f = await fixture(t)
    const write = () => f.save('replacement', 2)
    if (phase === 'scope') f.state.onVerify = write
    else f.state.onBinding = () => f.calls.binding === 2 ? write() : undefined
    const result = await f.read()
    const disk = await f.snapshot()
    assert.equal(disk.revision, 3)
    assert.equal(disk.scene.handoff.next, 'replacement')
    assert.equal(disk.scene.archive.length, 1)
    assert.equal(result, null, 'the superseded handoff must be omitted')
    assert.deepEqual(f.calls, { scope: 7, policy: 3, binding: 2 })
    f.state.onVerify = f.state.onBinding = undefined
    f.reset()
    const current = await f.read()
    assert.match(current, /replacement/)
    assert.match(current, /approval pending/)
    assert.doesNotMatch(current, /prior text|other scene/)
    assert.ok(!current.includes(f.state.account))
    assert.deepEqual(f.calls, { scope: 7, policy: 3, binding: 2 })
  })
})

test('a revision change with identical handoff text also suppresses the optional section', async t => {
  const f = await fixture(t)
  const before = await f.snapshot()
  f.state.onVerify = () => f.save('unrelated update', 2, 'products')
  const result = await f.read()
  const after = await f.snapshot()
  assert.equal(after.revision, before.revision + 1)
  assert.equal(after.scene.markdown, before.scene.markdown)
  assert.equal(result, null)
})

test('recheck keeps role, session, workspace, account and grant restrictions', async t => {
  const f = await fixture(t)
  const stable = await fs.readFile(f.file)
  assert.equal(await f.read('other-session'), null)
  f.state.allowed = false
  assert.equal(await f.read(), null)
  assert.deepEqual(f.calls, { scope: 0, policy: 0, binding: 0 })
  f.state.allowed = true
  for (const change of [{ sessionId: 'new-session' }, { roleId: 'other-role' }, { workspaceId: 'new-workspace' },
    { bindingRevision: '2' }, { sceneId: 'other-scene' }, { panelId: 'other-panel' }]) {
    f.reset()
    f.state.onBinding = () => { if (f.calls.binding === 2) f.state.binding = change }
    assert.equal(await f.read(), null)
    f.state.binding = {}
  }
  f.state.onBinding = undefined
  for (const change of [{ ownerTools: false }, { account: 'b'.repeat(64) }, { epoch: 2 }, { allowed: false }, { owns: false }]) {
    const original = { ...f.state }
    f.state.onVerify = () => Object.assign(f.state, change)
    assert.equal(await f.read(), null)
    Object.assign(f.state, original)
  }
  const request = new AbortController()
  f.state.onVerify = () => request.abort()
  assert.equal(await f.read(undefined, request.signal), null)
  assert.deepEqual(await fs.readFile(f.file), stable)
})

test('an expired exposure during the final local read cannot return the previous text', async t => {
  const f = await fixture(t)
  const original = fs.readFile
  let reads = 0
  t.mock.method(fs, 'readFile', async (file, ...args) => {
    const bytes = await original(file, ...args)
    if (file === f.file && ++reads === 2) f.state.epoch++
    return bytes
  })
  const outcome = await f.read().catch(error => {
    assert.equal(error.code, 'MEMORY_FORBIDDEN')
    return null
  })
  assert.equal(outcome, null)
  assert.equal(reads, 2)
})

test('only an eligible, nonempty handoff incurs one extra local read', async t => {
  const f = await fixture(t)
  const original = fs.readFile
  let reads = 0
  t.mock.method(fs, 'readFile', async (file, ...args) => {
    if (file === f.file) reads++
    return original(file, ...args)
  })
  assert.match(await f.read(), /prior text/)
  assert.equal(reads, 2)
  reads = 0
  f.state.onVerify = () => { f.state.ownerTools = false }
  assert.equal(await f.read(), null)
  assert.equal(reads, 1)
  f.state.ownerTools = true
  f.state.onVerify = undefined
  await createWorkbenchMemoryStore(path.dirname(f.file), { authorize: () => true })
    .update('customers', 2, { type: 'save-handoff' }, { owner: f.state.account, title: 'Same title' })
  reads = 0
  assert.equal(await f.read(), null)
  assert.equal(reads, 1)
  reads = 0
  f.state.allowed = false
  assert.equal(await f.read(), null)
  assert.equal(reads, 0)
})

test('different contents under a reused revision do not validate the old section', async t => {
  const f = await fixture(t)
  f.state.onVerify = async () => {
    const data = JSON.parse(await fs.readFile(f.file, 'utf8'))
    data.scenes.find(row => row.id === 'customers').handoff.next = 'replacement'
    await fs.writeFile(f.file, JSON.stringify(data))
  }
  const result = await f.read()
  const current = await f.snapshot()
  assert.equal(current.revision, 2)
  assert.equal(current.scene.handoff.next, 'replacement')
  assert.equal(result, null)
})

test('the last snapshot cannot confirm a handoff replaced while its read is in flight', async t => {
  const f = await fixture(t)
  const readFile = fs.readFile
  const rename = fs.rename
  const paused = Promise.withResolvers()
  const release = Promise.withResolvers()
  let reads = 0
  let outcomes
  t.mock.method(fs, 'readFile', async (file, ...args) => {
    const bytes = await readFile(file, ...args)
    if (file === f.file && ++reads === 2) {
      // The open file still points at the prior generation during atomic replacement.
      const winner = f.save('winner', 2)
      await Promise.race([paused.promise, winner.then(() => assert.fail('missed the rename barrier'))])
      const contender = f.save('loser', 2)
      release.resolve()
      outcomes = await Promise.allSettled([winner, contender])
    }
    return bytes
  })
  t.mock.method(fs, 'rename', async (from, to) => {
    if (to === f.file) {
      paused.resolve()
      await release.promise
    }
    return rename(from, to)
  })
  const delayed = await f.read()
  assert.equal(outcomes[0].status, 'fulfilled')
  assert.equal(outcomes[1].reason?.code, 'MEMORY_STALE')
  const current = await f.snapshot()
  assert.equal(current.revision, 3)
  assert.equal(current.scene.handoff.next, 'winner')
  assert.equal(current.scene.archive.length, 1)
  assert.equal(delayed, null, 'a winning save must retire the in-flight old bytes')
  assert.deepEqual(f.calls, { scope: 7, policy: 3, binding: 2 })
  const fresh = await f.read()
  assert.match(fresh, /winner/)
  assert.doesNotMatch(fresh, /loser|prior text/)
})

test('a rejected stale editor does not suppress an unchanged handoff', async t => {
  const f = await fixture(t)
  const readFile = fs.readFile
  let reads = 0
  let outcome
  t.mock.method(fs, 'readFile', async (file, ...args) => {
    const bytes = await readFile(file, ...args)
    if (file === f.file && ++reads === 2) {
      outcome = await f.save('stale writer', 1).catch(error => error.code)
    }
    return bytes
  })
  const projected = await f.read()
  assert.equal(outcome, 'MEMORY_STALE')
  assert.match(projected, /prior text/)
  assert.doesNotMatch(projected, /stale writer|other scene/)
  assert.equal((await f.snapshot()).revision, 2)
  assert.deepEqual(f.calls, { scope: 7, policy: 3, binding: 2 })
})

test('handoff expires at the native budget even when a blocked timer has not fired', async t => {
  const f = await fixture(t)
  const signal = new AbortController().signal
  let now = 100
  t.mock.method(performance, 'now', () => now)
  f.state.onVerify = () => { now += 2799 }
  assert.match(await f.read(undefined, signal), /prior text/)
  f.reset()
  f.state.onVerify = () => { now += 2800 }
  const late = await f.read(undefined, signal)
  assert.equal(signal.aborted, false)
  assert.equal(late, null, 'overdue handoff must not be returned')
  f.state.onVerify = undefined
  assert.match(await f.read(undefined, signal), /prior text/)
})
