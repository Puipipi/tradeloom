'use strict'

const fs = require('node:fs')
const path = require('node:path')

const markerName = 'local-owner-edition.json'
const markerValue = Object.freeze({ format: 1, edition: 'local-owner' })

function packagedEdition(packageRoot, packaged) {
  if (!packaged) return 'server'
  const marker = path.join(packageRoot, markerName)
  if (!fs.existsSync(marker)) return 'server'
  let value
  try { value = JSON.parse(fs.readFileSync(marker, 'utf8')) }
  catch { throw new Error('Local Owner edition marker is invalid.') }
  if (JSON.stringify(value) !== JSON.stringify(markerValue)) throw new Error('Local Owner edition marker is invalid.')
  return 'local-owner'
}

function localOwnerPaths(localAppData) {
  if (typeof localAppData !== 'string' || !path.isAbsolute(localAppData)) {
    throw new TypeError('Local Owner storage requires the current Windows account Local AppData folder.')
  }
  const root = path.join(localAppData, 'TradeLoomLocalOwner')
  return Object.freeze({ dataRoot: path.join(root, 'Data'), profileRoot: path.join(root, 'Profile') })
}

function localOwnerOptions(options, localAppData, packageRoot) {
  const expected = localOwnerPaths(localAppData)
  const expectedRuntime = path.resolve(packageRoot, 'enterprise-runtime-bundle')
  const same = (actual, canonical) => !actual || path.resolve(actual).toLowerCase() === path.resolve(canonical).toLowerCase()
  if (!same(options.DataRoot, expected.dataRoot) || !same(options.ProfileRoot, expected.profileRoot)
      || !same(options.RuntimeSource, expectedRuntime)) {
    throw new Error('Local Owner uses its own data, profile and packaged runtime. Do not point it at another Server installation.')
  }
  return { ...options, DataRoot: expected.dataRoot, ProfileRoot: expected.profileRoot }
}

function localOwnerConsoleOrigin(value) {
  if (typeof value !== 'string' || !/^http:\/\/127\.0\.0\.1:[0-9]{4,5}\/enterprise\/console\/$/.test(value)) return null
  try {
    const url = new URL(value)
    return url.protocol === 'http:' && url.hostname === '127.0.0.1'
      && Number(url.port) >= 1024 && Number(url.port) <= 65535
      && url.pathname === '/enterprise/console/' && !url.username && !url.password && !url.search && !url.hash
      ? url.origin : null
  } catch { return null }
}

function localOwnerFolderFile(profile, origin, company, scope, canvas) {
  const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/u
  if (typeof origin !== 'string' || localOwnerConsoleOrigin(origin + '/enterprise/console/') !== origin
      || typeof company !== 'string' || !uuid.test(company) || typeof canvas !== 'string' || !uuid.test(canvas)
      || typeof scope !== 'string' || !/^[a-f0-9]{64}$/u.test(scope)) return null
  const key = [new URL(origin).port, company.replaceAll('-', ''), scope, canvas.replaceAll('-', '')].join('-')
  return path.join(profile, 'wf-' + key + '.json')
}

function publicHttpsConfigured(dataRoot) {
  const config = path.join(dataRoot, 'server-config.json')
  if (!fs.existsSync(config)) return false
  try {
    const contents = fs.readFileSync(config, 'utf8')
    return Boolean(JSON.parse(contents.charCodeAt(0) === 0xFEFF ? contents.slice(1) : contents).https_enabled)
  }
  catch { return true }
}

function localOwnerBackend(backend, dataRoot) {
  const guarded = async (action, input) => {
    if (['start', 'manage-start', 'manage-restart', 'manage-activate-https', 'company-save'].includes(action)
        && publicHttpsConfigured(dataRoot)) {
      return { ok: false, stage: 'local-owner-policy', message: '本机老板版不会启动或发布启用公网 HTTPS 的 Server 数据目录。' }
    }
    return backend(action, input)
  }
  for (const method of ['statusWithConsoleTarget', 'consoleTarget', 'localConsoleTarget', 'databaseBackup', 'readNativeAccountScope']) {
    if (typeof backend[method] === 'function') guarded[method] = backend[method].bind(backend)
  }
  guarded.startLocalOwner = async (confirmUpgrade, onProgress) => {
    if (publicHttpsConfigured(dataRoot)) throw new Error('Local Owner requires private HTTP.')
    const result = await backend.startLocalOwner(onProgress)
    if (result?.upgradeRequired !== true) return result
    if (typeof confirmUpgrade !== 'function' || await confirmUpgrade() !== true) return null
    if (publicHttpsConfigured(dataRoot)) throw new Error('Local Owner requires private HTTP.')
    return backend.upgradeLocalOwner()
  }
  if (typeof backend.startWithProgress === 'function') {
    guarded.startWithProgress = onProgress => {
      if (publicHttpsConfigured(dataRoot)) {
        return Promise.resolve({ ok: false, stage: 'local-owner-policy', message: '本机老板版不会启动或发布启用公网 HTTPS 的 Server 数据目录。' })
      }
      return backend.startWithProgress(onProgress)
    }
  }
  return guarded
}

module.exports = { markerName, markerValue, packagedEdition, localOwnerPaths, localOwnerOptions,
  localOwnerConsoleOrigin, localOwnerFolderFile, publicHttpsConfigured, localOwnerBackend }
