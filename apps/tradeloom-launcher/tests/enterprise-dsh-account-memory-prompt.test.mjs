import assert from 'node:assert/strict'
import { cp, link, mkdir, mkdtemp, realpath, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { test } from 'node:test'
import { pathToFileURL } from 'node:url'

const bundle = new URL('../enterprise-dsh/account-memory-prompt/', import.meta.url)
const memoryData = rules => ({
  version: 1, revision: 1, rules,
  scenes: [{ id: 'scene', private: 'private scene' }],
  shared: { notices: ['shared notice'], tasks: [], index: [] },
})

test('verified account Host adds only current short rules to the literal system prompt', async t => {
  const root = await realpath(await mkdtemp(path.join(tmpdir(), 'tradeloom-account-prompt-')))
  const before = { home: process.env.DSH_HOME, enabled: process.env.TRADELOOM_ACCOUNT_MEMORY_PROMPT }
  t.after(async () => {
    if (before.home === undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME = before.home
    if (before.enabled === undefined) delete process.env.TRADELOOM_ACCOUNT_MEMORY_PROMPT
    else process.env.TRADELOOM_ACCOUNT_MEMORY_PROMPT = before.enabled
    await rm(root, { recursive: true, force: true })
  })
  const home = path.join(root, 'native-dsh-host')
  const destination = path.join(home, 'profiles', 'desktop', 'node_modules', '@tradeloom', 'dsh-account-memory-prompt')
  await mkdir(path.dirname(destination), { recursive: true })
  await cp(bundle, destination, { recursive: true })
  const { apply } = await import(pathToFileURL(path.join(destination, 'index.mjs')).href)
  let assemble
  const ctx = { on(event, callback) {
    assert.equal(event, 'system-prompt/assemble')
    assemble = callback
  } }
  process.env.DSH_HOME = home
  delete process.env.TRADELOOM_ACCOUNT_MEMORY_PROMPT
  apply(ctx)
  assert.equal(assemble, undefined)
  process.env.TRADELOOM_ACCOUNT_MEMORY_PROMPT = '1'
  process.env.DSH_HOME = path.join(root, 'foreign')
  apply(ctx)
  assert.equal(assemble, undefined)
  process.env.DSH_HOME = home
  apply(ctx)

  const file = path.join(root, 'workbench-memory.json')
  const save = rules => writeFile(file, JSON.stringify(memoryData(rules)))
  const base = { sections: [{ name: 'default', text: 'unchanged' }], contexts: [], variables: {} }
  const run = () => assemble(base, {}, async () => base)
  assert.equal(await run(), base)
  for (const rules of ['', '规'.repeat(342), '\ud800']) {
    await save(rules)
    assert.equal(await run(), base)
  }
  await writeFile(file, '{"version":1,"rules":"foreign format"}')
  assert.equal(await run(), base)
  await writeFile(file, Buffer.from([0xff]))
  assert.equal(await run(), base)

  for (const rules of ['{{literal}}\n用户规则', '规'.repeat(341) + 'a']) {
    await save(rules)
    const assembled = await run()
    assert.deepEqual(assembled, {
      ...base, sections: [...base.sections, { name: 'tradeloom:account-memory-rules', text: rules, interpolate: false }],
    })
    assert.equal(base.sections.length, 1)
  }
  await link(file, path.join(root, 'foreign-memory-link.json'))
  assert.equal(await run(), base)
})
