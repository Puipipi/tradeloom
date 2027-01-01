'use strict'
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { win32: path } = require('node:path')
const { test } = require('node:test')
const { runInNewContext } = require('node:vm')

// Exercise the real factory with an in-memory Windows file set, without starting Electron.
const main = readFileSync(require.resolve('../main.cjs'), 'utf8')
const start = main.indexOf('function openConfiguredWorkbench(')
const end = main.indexOf('class OwnerHandoffTimeout', start)
assert.ok(start >= 0 && end > start)
const root = 'D:/fixture/server'
const bundled = path.join(root, 'enterprise-dsh')
const source = path.join(root, '..', 'tradeloom-launcher', 'enterprise-dsh')
const desktop = 'original-runtime-desktop040'
const legacy = 'original-runtime'
const manifest = (dir, runtime) => path.join(dir, runtime, 'release-manifest.json')

function open(runtimes, { dir = bundled, provider = true, options = {} } = {}) {
  const host = path.join(dir, 'host.cjs')
  const assistant = path.join(dir, 'assistant-provider.cjs')
  const files = new Set([host, ...runtimes.map(runtime => manifest(dir, runtime))])
  if (provider) files.add(assistant)
  if (dir === bundled) files.add(manifest(source, desktop)) // Never borrow from a different host.
  const probes = []
  const authority = { ownsSession: () => true }
  const request = { mode: 'personal', requireOwner: true, nativeAccountAuthority: authority,
    origin: 'https://fixture.invalid', session: {}, ...options }
  const openWorkbench = runInNewContext(main.slice(start, end) + '\nopenConfiguredWorkbench', {
    __dirname: root, path, dialog: {}, shell: {}, app: { getPath: () => root },
    fs: { existsSync(file) {
      if (path.basename(file) === 'release-manifest.json') probes.push(file)
      return files.has(file)
    } },
    require(file) {
      if (file === host) return { openEnterpriseWorkbench: config => config }
      assert.equal(file, assistant)
      return { createAssistantProvider: config => config }
    },
  })
  const { nativeAssistant } = openWorkbench(request)
  if (nativeAssistant) {
    assert.equal(nativeAssistant.localOwner, true)
    assert.equal(nativeAssistant.ownsSession, authority.ownsSession)
    assert.equal(nativeAssistant.origin, request.origin)
    assert.equal(nativeAssistant.session, request.session)
  }
  return { nativeAssistant, probes }
}

test('LocalOwner accepts Desktop 0.4 alone and checks it before legacy when both ship', () => {
  for (const runtimes of [[desktop], [desktop, legacy]]) {
    const { nativeAssistant, probes } = open(runtimes)
    assert.ok(nativeAssistant)
    assert.deepEqual(probes, [manifest(bundled, desktop)])
  }
})

test('LocalOwner still accepts legacy under the selected bundled or source host', () => {
  for (const dir of [bundled, source]) {
    const { nativeAssistant, probes } = open([legacy], { dir })
    assert.ok(nativeAssistant)
    assert.deepEqual(probes, [manifest(dir, desktop), manifest(dir, legacy)])
  }
})

test('missing host-local manifests, missing provider or absent owner authority leave the assistant disabled', () => {
  assert.equal(open([]).nativeAssistant, null)
  for (const settings of [{ provider: false }, { options: { mode: 'server' } },
    { options: { requireOwner: false } }, { options: { nativeAccountAuthority: null } }]) {
    assert.deepEqual(open([desktop, legacy], settings), { nativeAssistant: null, probes: [] })
  }
})
