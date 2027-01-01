'use strict'
const assert = require('node:assert/strict')
const { createHash } = require('node:crypto')
const fs = require('node:fs')
const path = require('node:path')
const { test } = require('node:test')
const { runInNewContext } = require('node:vm')

const root = path.resolve(__dirname, '../../..')
const marker = 'enterprise_portal/desktop-assets-v14.json'
const index = 'enterprise_portal/desktop-business-v1.txt'
const read = name => fs.readFileSync(path.join(root, name))
const manifest = JSON.parse(read(marker))
const lines = read(index).toString().trimEnd().split(/\r?\n/)
const script = read('apps/tradeloom-enterprise-server/main.cjs').toString()
const begin = script.indexOf('function packagedServiceState(')
const end = script.indexOf('async function start()', begin)
assert.ok(begin !== -1 && end > begin)
function load(filesystem) {
  // Evaluate only the real gate. No Electron startup or application data.
  return runInNewContext(script.slice(begin, end) + '\npackagedServiceState', {
    fs: filesystem, path, Buffer, require(name) {
      assert.equal(name, 'node:crypto')
      return require(name)
    },
  })
}
function fixture() {
  const base = path.resolve('synthetic-package'), data = path.resolve('synthetic-profile')
  const app = path.join(data, 'app')
  const store = new Map()
  const put = (dir, name, bytes) => store.set(path.join(dir, name), bytes)
  const remove = (dir, name) => store.delete(path.join(dir, name))
  const normal = Buffer.from('A'), stale = Buffer.from('B')
  for (const dir of [base, app]) {
    put(dir, marker, read(marker))
    put(dir, index, read(index))
    for (const name of [...manifest.required, ...manifest.updateFiles, ...lines]) {
      put(dir, name, name.endsWith('/__init__.py') && lines.includes(name) ? Buffer.alloc(0) : normal)
    }
  }
  let configured = false
  const gate = load({
    statSync(name) {
      const bytes = store.get(name)
      return bytes && { size: bytes.length, isFile: () => Buffer.isBuffer(bytes) }
    },
    readFileSync(name) { return store.get(name) },
    existsSync(name) {
      assert.equal(name, path.join(data, 'server-config.json'))
      return configured
    },
  })
  function setList(names) {
    const body = names.join('\n') + '\n'
    const payload = [...manifest.required, '', ...manifest.updateFiles, ''].join('\n') + '\n' + body
    const businessIndex = createHash('sha256').update(payload).digest('hex')
    put(base, marker, Buffer.from(JSON.stringify({ ...manifest, businessIndex })))
    put(base, index, Buffer.from(body))
  }
  return { base, app, setList, put, remove, stale, normal,
    get: (dir, name) => store.get(path.join(dir, name)), configure() { configured = true },
    before: () => gate(base), check: () => gate(base, data) }
}

test('the real source is ready and every supplementary path participates on both sides', () => {
  assert.equal(load(fs)(root), 'ready')
  const f = fixture()
  assert.equal(f.before(), 'ready')
  assert.equal(f.check(), 'fresh')
  f.configure()
  assert.equal(f.check(), 'current')
  for (const name of [...lines, index]) {
    const original = f.get(f.base, name)
    f.remove(f.app, name)
    assert.equal(f.check(), 'upgrade', 'missing ' + name)
    const modified = original.length ? Buffer.from(original) : Buffer.from('x')
    modified[0] ^= 1
    f.put(f.app, name, modified)
    assert.equal(f.check(), 'upgrade', 'stale ' + name)
    f.put(f.app, name, original)
    f.remove(f.base, name)
    assert.equal(f.check(), 'incomplete', 'missing source ' + name)
    f.put(f.base, name, original)
  }
  assert.equal(f.check(), 'current')
})

test('legacy private copy prompts upgrade, missing package index never falls back to the old list', () => {
  const f = fixture()
  const old = { ...manifest }
  delete old.businessIndex
  f.configure()
  f.remove(f.app, index)
  f.put(f.app, marker, Buffer.from(JSON.stringify(old)))
  assert.equal(f.check(), 'upgrade')
  f.remove(f.base, index)
  assert.equal(f.check(), 'incomplete')
  f.put(f.base, marker, Buffer.from(JSON.stringify(old)))
  assert.equal(f.before(), 'incomplete')
  f.put(f.base, index, read(index))
  assert.equal(f.before(), 'incomplete')
  f.put(f.base, marker, read(marker))
  assert.equal(f.check(), 'upgrade')
  f.put(f.app, marker, read(marker))
  f.put(f.app, index, read(index))
  assert.equal(f.check(), 'current')
})

test('inventory digest, path bounds and legacy path restrictions are enforced independently', () => {
  const f = fixture()
  f.put(f.base, index, Buffer.from(lines.slice(1).join('\n') + '\n'))
  assert.equal(f.before(), 'incomplete')
  f.put(f.base, index, read(index))
  f.put(f.base, marker, Buffer.from(JSON.stringify({ ...manifest, required: manifest.required.slice(0, -1) })))
  assert.equal(f.before(), 'incomplete')
  for (const name of ['../bad.py', '/outside.py', 'enterprise_portal/../x.py', 'enterprise_portal\\x.py',
    'enterprise_portal/a.js', 'workbench/assets/other.exe', 'workbench//a.py', 'config/a.py:stream',
    'enterprise_portal/' + 'a'.repeat(230) + '.py', manifest.required[0], lines[0]]) {
    // Use a correct digest and an existing synthetic file, even for invalid names.
    f.put(f.base, name, f.normal)
    f.setList([...lines, name].sort())
    assert.equal(f.before(), 'incomplete', name)
  }
  const names = Array.from({ length: 1025 }, (_, i) => 'enterprise_portal/x' + i + '.py').sort()
  for (const item of names) f.put(f.base, item, f.normal)
  f.setList(names)
  assert.equal(f.before(), 'incomplete')
  f.setList([...lines].reverse())
  assert.equal(f.before(), 'incomplete')
  f.setList(lines)
  assert.equal(f.before(), 'ready')
  for (const bytes of [Buffer.alloc(0), Buffer.alloc(4 * 1024 * 1024 + 1), { length: 3 }]) {
    f.put(f.base, 'enterprise_portal/trade_backplan.py', bytes)
    assert.equal(f.before(), 'incomplete')
  }
})
