import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdir, mkdtemp, readFile, readdir, realpath, rm, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { compileFunction } from 'node:vm'

// The public host entry also needs a signed distribution. Run just the unchanged
// private installer with normal Node dependencies against a disposable project.
const runtime = new URL('../enterprise-dsh/native-host-runtime.cjs', import.meta.url)
const folder = path.dirname(fileURLToPath(runtime))
const load = compileFunction(await readFile(runtime, 'utf8') +
  '\nreturn { installProfileBundle, previousBundles }', ['module', 'require', '__dirname'])
const { installProfileBundle, previousBundles } = load({ exports: {} }, createRequire(runtime), folder)
const bundle = 'stock-tools'
const packageName = '@tradeloom/dsh-stock-tools'
const names = ['cordis.patch.yml', 'index.mjs', 'package.json']
const shipped = async name => readFile(path.join(folder, bundle, name), 'utf8')
const digest = s => createHash('sha256').update(s.replace(/\r\n/g, '\n')).digest('hex')
const current = await shipped('index.mjs')

// Only the list description changed in this release. Recreate the prior fixture
// from shared bytes and verify it against the independent normalized release pin.
const previous = current.replace(/description: 'Read up to 20 [^\r\n]+/,
  "description: 'Read up to 20 ERPNext Stock Entries for the signed-in company. Pass the previous result’s next_offset to continue.',")
const previousHash = 'c9693be5ae45163ab7a20ab3612f9544a56adf97290da639777ecf5232f0c73d'
assert.equal(digest(previous), previousHash)

async function project(t, declared = [], target = bundle) {
  const root = await mkdtemp(path.join(await realpath(tmpdir()), 'tl-stock-upgrade-'))
  t.after(async () => {
    assert.equal(await realpath(root), root)
    await rm(root, { recursive: true })
  })
  const manifest = path.join(root, 'package.json')
  const scope = path.join(root, 'node_modules', '@tradeloom')
  const dir = path.join(scope, 'dsh-' + target)
  await mkdir(scope, { recursive: true })
  await writeFile(manifest, JSON.stringify({ dsh: { profile: { bundles: declared } } }))
  async function seed(index, pkg) {
    await mkdir(dir)
    await writeFile(path.join(dir, 'index.mjs'), index)
    await writeFile(path.join(dir, 'package.json'), pkg ?? await readFile(path.join(folder, target, 'package.json')))
    await writeFile(path.join(dir, 'cordis.patch.yml'), await readFile(path.join(folder, target, 'cordis.patch.yml')))
  }
  async function snapshot() {
    const files = {}
    for (const file of await readdir(dir)) files[file] = await readFile(path.join(dir, file), 'utf8')
    return { files, manifest: await readFile(manifest, 'utf8'), entries: await readdir(scope) }
  }
  const install = () => installProfileBundle(root, new AbortController().signal, target)
  async function verify() {
    await install()
    const state = await snapshot()
    assert.deepEqual(state.entries, ['dsh-stock-tools'])
    assert.deepEqual(Object.keys(state.files).sort(), names)
    for (const file of names) assert.equal(state.files[file], await shipped(file))
    assert.deepEqual(JSON.parse(state.manifest).dsh.profile.bundles, [packageName])
    await install()
    assert.deepEqual(await snapshot(), state)
  }
  return { install, snapshot, seed, verify, dir }
}

test('a fresh stock install declares the reader exactly once', async t => {
  await (await project(t)).verify()
})

for (const [ending, eol] of [['LF', '\n'], ['CRLF', '\r\n']]) {
  test('a declared 0.1.1 stock index upgrades from ' + ending + ' to the shipping reader', async t => {
    const p = await project(t, [packageName])
    await p.seed(previous.replace(/\r?\n/g, eol))
    await p.verify()
  })
}

test('a partial 0.1.0 upgrade accepts the legacy manifest and preserves the historical index pin', async t => {
  const legacy = (await shipped('package.json')).replace('"0.1.1"', '"0.1.0"')
  assert.equal(digest(legacy), '23a2dd14bbc67d9443fee7d359cc0e7d8bd85e4096adf213d98da5957c3d2682')
  assert.equal(previousBundles[bundle]['index.mjs'], '42eb63b14a3d3f3f45211aeef4844e8e48f1755069d0324cb02303056d2deaf7')
  const p = await project(t, [packageName])
  await p.seed(current, legacy)
  await p.verify()
})

for (const scenario of ['undeclared', 'duplicate', 'unknown index', 'unexpected neighbor', 'extra file', 'wrong file', 'wrong bundle']) {
  test('refuse ' + scenario + ' before replacing any stock files', async t => {
    const count = scenario === 'undeclared' ? 0 : scenario === 'duplicate' ? 2 : 1
    const target = scenario === 'wrong bundle' ? 'account-memory-prompt' : bundle
    const p = await project(t, Array(count).fill('@tradeloom/dsh-' + target), target)
    // Force a replacement even on the original build. Exact bytes can be adopted
    // without taking the upgrade path.
    let index = previous.replace(/\r?\n/g, current.includes('\r\n') ? '\n' : '\r\n')
    if (scenario === 'unknown index') index += '\n'
    if (scenario === 'wrong file') index = current
    const pkg = scenario === 'wrong file' ? previous : scenario === 'unexpected neighbor' ? '{}' : undefined
    await p.seed(index, pkg)
    if (scenario === 'extra file') await writeFile(path.join(p.dir, 'extra.txt'), 'fixture')
    const before = await p.snapshot()
    await assert.rejects(p.install(), scenario === 'duplicate'
      ? /Duplicate native DSH profile bundle/ : /Unexpected native DSH profile bundle contents/)
    assert.deepEqual(await p.snapshot(), before)
  })
}
