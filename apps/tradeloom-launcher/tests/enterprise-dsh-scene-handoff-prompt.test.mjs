import assert from 'node:assert/strict'
import { fork } from 'node:child_process'
import { once } from 'node:events'
import { cp, mkdir, mkdtemp, realpath, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { test } from 'node:test'

test('scene handoff reaches only an active first-turn assembly via the owned child channel', async t => {
  const home = await realpath(await mkdtemp(path.join(tmpdir(), 'tradeloom-scene-prompt-')))
  const bundle = new URL('../enterprise-dsh/scene-handoff-prompt/', import.meta.url)
  const destination = path.join(home, 'profiles', 'desktop', 'node_modules', '@tradeloom', 'dsh-scene-handoff-prompt')
  await mkdir(path.dirname(destination), { recursive: true })
  await cp(bundle, destination, { recursive: true })
  const entry = path.join(home, 'test.mjs')
  await writeFile(entry, `
    import assert from 'node:assert/strict'
    import { apply } from './profiles/desktop/node_modules/@tradeloom/dsh-scene-handoff-prompt/index.mjs'
    const base = { sections: [{ name: 'base', text: 'original' }], contexts: [], variables: {} }
    const session = { id: 'durable-role-session' }
    let hook
    let boundary
    const ctx = {
      on(event, listener) {
        assert.equal(event, 'system-prompt/assemble')
        hook = listener
      },
      agents: { turnBoundaryOf(value) { assert.equal(value, session); return boundary } },
    }
    const controller = new AbortController()
    const context = { agent: { session }, signal: controller.signal, modelSelection: {} }
    const run = (overrides = {}) => hook(base, { ...context, ...overrides }, async () => base)
    delete process.env.TRADELOOM_SCENE_HANDOFF_PROMPT
    apply(ctx)
    assert.equal(hook, undefined)
    process.env.TRADELOOM_SCENE_HANDOFF_PROMPT = '1'
    apply(ctx)
    boundary = { lastTurn: 0, openTurnStartSeq: null }
    assert.equal(await run(), base)
    boundary = { lastTurn: 2, openTurnStartSeq: 38 }
    assert.equal(await run(), base)
    boundary = { lastTurn: 1, openTurnStartSeq: null }
    assert.equal(await run(), base)
    boundary = { lastTurn: 1, openTurnStartSeq: 12 }
    assert.equal(await run({ modelSelection: undefined }), base)
    assert.equal(await run({ agent: undefined }), base)
    assert.deepEqual(await run(), { ...base, sections: [...base.sections,
      { name: 'tradeloom:scene-handoff', text: 'private {{literal}}', interpolate: false }] })
    assert.equal(await run(), base)
    const revoked = run()
    controller.abort()
    assert.equal(await revoked, base)
    const closed = run({ signal: new AbortController().signal })
    setImmediate(() => { boundary.openTurnStartSeq = null })
    assert.equal(await closed, base)
    process.disconnect()
  `)
  const child = fork(entry, { env: { DSH_HOME: home }, stdio: ['ignore', 'ignore', 'inherit', 'ipc'] })
  t.after(async () => {
    if (child.exitCode === null) {
      child.kill()
      await once(child, 'close')
    }
    await rm(home, { recursive: true, force: true })
  })
  let replies = 0
  child.on('message', message => {
    assert.equal(message.type, 'tradeloom-scene-handoff')
    assert.equal(message.sessionId, 'durable-role-session')
    assert.deepEqual(Object.keys(message).sort(), ['requestId', 'sessionId', 'type'])
    child.send({ type: 'tradeloom-scene-handoff-result', requestId: message.requestId,
      text: ++replies === 2 ? '界'.repeat(1400) : 'private {{literal}}' }, () => {})
  })
  assert.deepEqual(await once(child, 'exit'), [0, null])
  assert.equal(replies, 3)
})
