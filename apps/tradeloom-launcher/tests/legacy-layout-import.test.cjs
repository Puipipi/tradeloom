const { test } = require('node:test')
const assert = require('node:assert/strict')
const Module = require('node:module')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')

function loadImporter() {
  const originalLoad = Module._load
  Module._load = function (request, parent, isMain) {
    if (request === 'electron') return { app: {} }
    return originalLoad.call(this, request, parent, isMain)
  }
  try { return require('../enterprise-dsh/legacy-layout-import.cjs') }
  finally { Module._load = originalLoad }
}

test('portable Stage 6.17 launcher.json resolves its contained local-appdata without requiring ports', t => {
  const { legacyLayoutAvailable, resolveLegacyLayoutLocalAppData } = loadImporter()
  const packageRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'tl-layout-portable-test-'))
  t.after(() => fs.rmSync(packageRoot, { recursive: true, force: true }))

  const programDirectory = path.join(packageRoot, 'program')
  const dataRoot = path.join(packageRoot, 'profile-data-f630-s6-20261122-17')
  const localAppData = path.join(dataRoot, 'local-appdata')
  const levelDb = path.join(localAppData, 'TradeLoom', 'desktop', 'user-data', 'Local Storage', 'leveldb')
  fs.mkdirSync(programDirectory)
  fs.mkdirSync(levelDb, { recursive: true })
  const launcherConfigPath = path.join(programDirectory, 'launcher.json')
  fs.writeFileSync(launcherConfigPath, JSON.stringify({
    schemaVersion: 2,
    dataDirectory: '..\\profile-data-f630-s6-20261122-17',
    hostPort: 0,
    djangoPort: 'offline-backup',
    postgresPort: -1,
    archivedNote: 'non-semantic metadata',
  }))
  fs.writeFileSync(path.join(levelDb, 'CURRENT'), 'MANIFEST-1\n')
  fs.writeFileSync(path.join(levelDb, 'MANIFEST-1'), 'synthetic only\n')

  assert.equal(resolveLegacyLayoutLocalAppData(launcherConfigPath), localAppData)
  assert.equal(legacyLayoutAvailable(localAppData), true)
  assert.equal(resolveLegacyLayoutLocalAppData(path.join(packageRoot, 'launcher.json')), null)

  fs.writeFileSync(launcherConfigPath, JSON.stringify({
    schemaVersion: 2,
    dataDirectory: '..\\..\\outside',
    extra: true,
  }))
  assert.equal(resolveLegacyLayoutLocalAppData(launcherConfigPath), null)
})
