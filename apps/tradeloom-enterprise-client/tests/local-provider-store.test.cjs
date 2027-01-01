const assert = require('node:assert/strict')
const { randomBytes, createCipheriv, createDecipheriv, randomUUID } = require('node:crypto')
const { mkdtempSync, readdirSync, readFileSync, rmSync, renameSync } = require('node:fs')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { createLocalProviderStore } = require('../local-provider-store.cjs')

const origin = 'https://enterprise.example.invalid'
const company = '12345678-1234-4321-9876-123456789abc'
const scope = '1'.repeat(64)

function fixtureEncryption() {
  const key = randomBytes(32)
  return {
    isEncryptionAvailable: () => true,
    encryptString(value) {
      const iv = randomBytes(12)
      const cipher = createCipheriv('aes-256-gcm', key, iv)
      const payload = Buffer.concat([cipher.update(value), cipher.final()])
      return Buffer.concat([iv, cipher.getAuthTag(), payload])
    },
    decryptString(bytes) {
      const cipher = createDecipheriv('aes-256-gcm', key, bytes.subarray(0, 12))
      cipher.setAuthTag(bytes.subarray(12, 28))
      return Buffer.concat([cipher.update(bytes.subarray(28)), cipher.final()]).toString()
    },
  }
}

test('local provider ciphertext is persistent and isolated by origin, company and account', t => {
  const profile = mkdtempSync(path.join(tmpdir(), 'tl-provider-settings-'))
  t.after(() => rmSync(profile, { recursive: true, force: true }))
  const encryption = fixtureEncryption()
  const store = createLocalProviderStore(profile, encryption)
  const first = randomUUID()
  const replacement = randomUUID()
  assert.deepEqual(store.describe(origin, company, scope), { configured: false })
  store.set(origin, company, scope, first)
  assert.deepEqual(store.describe(origin, company, scope), { configured: true })
  const reopened = createLocalProviderStore(profile, encryption)
  assert.ok(reopened.read(origin, company, scope) === first)
  reopened.set(origin, company, scope, replacement)
  assert.ok(store.read(origin, company, scope) === replacement)
  const otherCompany = '12345678-1234-4321-9876-123456789def'
  assert.equal(store.read(origin, otherCompany, scope), undefined)
  assert.equal(store.read('https://other.example.invalid', company, scope), undefined)
  assert.equal(store.read(origin, company, '2'.repeat(64)), undefined)
  const dir = path.join(profile, 'enterprise-provider-secrets')
  const names = readdirSync(dir)
  assert.equal(names.length, 1)
  const ciphertext = readFileSync(path.join(dir, names[0]))
  assert.ok(!ciphertext.includes(first) && !ciphertext.includes(replacement))
  reopened.set(origin, otherCompany, scope, randomUUID())
  const otherName = readdirSync(dir).find(name => name !== names[0])
  reopened.unset(origin, otherCompany, scope)
  renameSync(path.join(dir, names[0]), path.join(dir, otherName))
  assert.throws(() => reopened.read(origin, otherCompany, scope), /Invalid provider credential/)
  reopened.unset(origin, otherCompany, scope)
  assert.deepEqual(store.describe(origin, company, scope), { configured: false })
  assert.equal(reopened.read(origin, company, scope), undefined)
  assert.throws(() => reopened.set(origin, company, scope, 'invalid value'), /Invalid provider credential/)
  assert.throws(() => reopened.set(origin, company, '../outside', replacement), /Invalid provider scope/)
  const unavailable = createLocalProviderStore(profile, { isEncryptionAvailable: () => false })
  assert.equal(unavailable.available(), false)
  assert.throws(() => unavailable.set(origin, company, scope, replacement), /Provider encryption unavailable/)
  assert.deepEqual(readdirSync(dir), [])
})

for (const fault of ['short write', 'different bytes', 'read error', 'decrypt error', 'wrong scope', 'wrong value']) {
  test('local provider rejects an unverified replacement: ' + fault, t => {
    const fs = require('node:fs')
    const files = new Map()
    const encryption = fixtureEncryption()
    let directory
    let before
    let fail = false
    t.mock.method(fs, 'realpathSync', name => name)
    t.mock.method(fs, 'mkdirSync', name => { directory = name })
    t.mock.method(fs, 'lstatSync', name => {
      if (name === directory) return { isDirectory: () => true }
      if (!files.has(name)) throw Object.assign(new Error('missing'), { code: 'ENOENT' })
      return { isFile: () => true, nlink: 1, size: files.get(name).length }
    })
    t.mock.method(fs, 'writeFileSync', (name, bytes) => {
      if (fail && fault === 'short write') bytes = bytes.subarray(0, 1)
      // A valid second encryption still differs from what the store submitted.
      if (fail && fault === 'different bytes') bytes = encryption.encryptString(encryption.decryptString(bytes))
      files.set(name, bytes)
    })
    t.mock.method(fs, 'readFileSync', name => {
      if (fail && fault === 'read error' && !before.has(name)) throw new Error('unreadable pending file')
      return files.get(name)
    })
    t.mock.method(fs, 'renameSync', (from, to) => {
      files.set(to, files.get(from))
      files.delete(from)
    })
    t.mock.method(fs, 'rmSync', name => files.delete(name))

    const open = () => createLocalProviderStore('virtual-profile', encryption)
    const store = open()
    store.set(origin, company, scope, 'original')
    before = new Map(files)
    const decrypt = encryption.decryptString
    encryption.decryptString = bytes => {
      if (fail && fault === 'decrypt error') throw new Error('unreadable envelope')
      const data = JSON.parse(decrypt(bytes))
      if (fail && fault === 'wrong scope') data.scope = 'other.bin'
      if (fail && fault === 'wrong value') data.value = 'other'
      return JSON.stringify(data)
    }
    fail = true
    assert.throws(() => store.set(origin, company, scope, 'replacement'))
    fail = false
    assert.deepEqual(files, before)
    assert.equal(open().read(origin, company, scope), 'original')
    store.set(origin, company, scope, 'retry')
    assert.equal(open().read(origin, company, scope), 'retry')
  })
}
