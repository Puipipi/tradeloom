const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const crypto = require('node:crypto')
const { spawn } = require('node:child_process')
const { app } = require('electron')

const workerSwitch = '--tradeloom-legacy-layout-reader'
const rootArg = '--tradeloom-legacy-layout-root='
const maxPayloadBytes = 1024 * 1024
const levelDbFileName = /^(?:CURRENT|LOCK|LOG(?:\.old)?|MANIFEST-\d+|OPTIONS-\d+|\d+\.(?:ldb|log))$/u

function samePath(left, right) {
  return path.resolve(left).replace(/[\\/]+$/u, '').toLowerCase()
    === path.resolve(right).replace(/[\\/]+$/u, '').toLowerCase()
}

function safeDirectory(directory) {
  const info = fs.lstatSync(directory)
  return info.isDirectory() && !info.isSymbolicLink()
    && samePath(fs.realpathSync.native(directory), directory)
}

function safeRegularFile(file) {
  const info = fs.lstatSync(file)
  return info.isFile() && !info.isSymbolicLink()
    && samePath(fs.realpathSync.native(file), file)
}

function safeConfigRecord(value) {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
    && value.schemaVersion === 2
    && typeof value.dataDirectory === 'string' && value.dataDirectory.trim() === value.dataDirectory
    && value.dataDirectory.length > 0
}

function inside(root, target) {
  const relative = path.relative(root, target)
  return relative !== '' && relative !== '..' && !relative.startsWith('..' + path.sep) && !path.isAbsolute(relative)
}

function resolveLegacyLayoutLocalAppData(launcherConfigPath) {
  try {
    if (typeof launcherConfigPath !== 'string' || !path.isAbsolute(launcherConfigPath)
        || path.basename(launcherConfigPath).toLowerCase() !== 'launcher.json') return null
    const configPath = path.resolve(launcherConfigPath)
    const programDirectory = path.dirname(configPath)
    if (path.basename(programDirectory).toLowerCase() !== 'program' || !safeDirectory(programDirectory)) return null
    const packageRoot = path.dirname(programDirectory)
    if (!safeDirectory(packageRoot) || !safeRegularFile(configPath)) return null
    const info = fs.lstatSync(configPath)
    if (info.size <= 0 || info.size > 16 * 1024) return null
    const config = JSON.parse(fs.readFileSync(configPath, 'utf8'))
    if (!safeConfigRecord(config) || path.isAbsolute(config.dataDirectory)
        || path.win32.isAbsolute(config.dataDirectory) || /^[a-z][a-z\d+.-]*:/iu.test(config.dataDirectory)) return null
    const dataRoot = path.resolve(programDirectory, config.dataDirectory)
    if (!inside(packageRoot, dataRoot) || !safeDirectory(dataRoot)) return null
    const localAppData = path.join(dataRoot, 'local-appdata')
    if (!safeDirectory(localAppData)) return null
    return localAppData
  } catch { return null }
}

function sourceInfo(localAppData = process.env.LOCALAPPDATA) {
  if (typeof localAppData !== 'string' || !path.isAbsolute(localAppData)) return null
  let directory = path.resolve(localAppData)
  try {
    for (const part of ['TradeLoom', 'desktop', 'user-data', 'Local Storage', 'leveldb']) {
      directory = path.join(directory, part)
      if (!safeDirectory(directory)) return null
    }
    const names = fs.readdirSync(directory)
    if (names.some(name => !levelDbFileName.test(name) || !safeRegularFile(path.join(directory, name)))) return null
    const files = names.sort()
    if (files.length < 2 || !files.includes('CURRENT')
        || !files.some(name => /^MANIFEST-\d+$/u.test(name))) return null
    return { directory, files }
  } catch { return null }
}

function legacyLayoutAvailable(localAppData = process.env.LOCALAPPDATA) {
  return sourceInfo(localAppData) !== null
}

function fileFingerprint(file) {
  return new Promise((resolve, reject) => {
    let before
    try {
      before = fs.lstatSync(file)
      if (!before.isFile() || before.isSymbolicLink()) return reject(new Error('source_moving'))
    } catch { return reject(new Error('source_moving')) }
    const hash = crypto.createHash('sha256')
    const stream = fs.createReadStream(file, { flags: 'r' })
    stream.on('data', chunk => hash.update(chunk))
    stream.on('error', () => reject(new Error('source_moving')))
    stream.on('end', () => {
      try {
        const after = fs.lstatSync(file)
        if (!after.isFile() || after.isSymbolicLink() || before.size !== after.size
            || before.mtimeMs !== after.mtimeMs || before.ctimeMs !== after.ctimeMs) return reject(new Error('source_moving'))
        resolve({ size: after.size, mtimeMs: after.mtimeMs, ctimeMs: after.ctimeMs, sha256: hash.digest('hex') })
      } catch { reject(new Error('source_moving')) }
    })
  })
}

async function fingerprintSource(info) {
  const result = []
  for (const name of info.files) result.push([name, await fileFingerprint(path.join(info.directory, name))])
  return result
}

function ownedTempPath(tempRoot) {
  try {
    const info = fs.lstatSync(tempRoot)
    if (!info.isDirectory() || info.isSymbolicLink() || !samePath(fs.realpathSync.native(tempRoot), tempRoot)) return false
    const root = fs.realpathSync.native(os.tmpdir())
    const actual = fs.realpathSync.native(tempRoot)
    const relative = path.relative(root, actual)
    return relative !== '' && relative !== '..' && !relative.startsWith('..' + path.sep) && !path.isAbsolute(relative)
  } catch { return false }
}

function removeOwnedTemp(tempRoot) {
  if (!ownedTempPath(tempRoot)) return false
  fs.rmSync(tempRoot, { recursive: true, force: true })
  return !fs.existsSync(tempRoot)
}

function launchReader(electronPath, tempRoot) {
  const userDataDir = path.join(tempRoot, 'reader-user-data')
  const args = ['--user-data-dir=' + userDataDir]
  if (process.defaultApp === true) args.push(app.getAppPath())
  args.push(workerSwitch, rootArg + tempRoot)
  const child = spawn(electronPath, [
    ...args,
  ], { windowsHide: true, shell: false, stdio: 'ignore' })
  let timedOut = false
  let settled = false
  let mainTimer
  let killTimer
  let resolveClosed
  let resolveResult
  const closed = new Promise(resolve => { resolveClosed = resolve })
  const outcome = new Promise(resolve => { resolveResult = resolve })
  const finish = result => {
    if (settled) return
    settled = true
    clearTimeout(mainTimer)
    clearTimeout(killTimer)
    resolveResult(result)
  }
  child.once('error', () => {
    const result = { closed: true, code: null, timedOut }
    resolveClosed(result)
    finish(result)
  })
  child.once('close', (code, signal) => {
    const result = { closed: true, code, signal, timedOut }
    resolveClosed(result)
    finish(result)
  })
  mainTimer = setTimeout(() => {
    timedOut = true
    try { child.kill() } catch {}
    killTimer = setTimeout(() => finish({ closed: false, code: null, timedOut, closePromise: closed }), 3000)
  }, 20000)
  return outcome
}

function safePayload(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  let size
  try { size = Buffer.byteLength(JSON.stringify(value), 'utf8') } catch { return false }
  if (size > maxPayloadBytes) return false
  const keys = Object.keys(value).sort().join('|')
  const hasLegacyLayout = keys === 'uiClosedPanels:v1|uiGridTrackWeights:v1|uiPanelSplitTree:v2|uiSceneLayoutPresets:v1|uiScenePanelTabs:v1'
  if (!hasLegacyLayout && keys !== 'uiClosedPanels:v1|uiGridTrackWeights:v1') return false
  const currentKeysValid = value['uiClosedPanels:v1'] && typeof value['uiClosedPanels:v1'] === 'object'
    && !Array.isArray(value['uiClosedPanels:v1'])
    && value['uiGridTrackWeights:v1']?.version === 1
    && value['uiGridTrackWeights:v1']?.scenes
    && typeof value['uiGridTrackWeights:v1'].scenes === 'object'
    && !Array.isArray(value['uiGridTrackWeights:v1'].scenes)
  if (!currentKeysValid) return false
  if (!hasLegacyLayout) return true
  return value['uiPanelSplitTree:v2']?.version === 2
    && value['uiPanelSplitTree:v2']?.scenes
    && typeof value['uiPanelSplitTree:v2'].scenes === 'object'
    && !Array.isArray(value['uiPanelSplitTree:v2'].scenes)
    && value['uiSceneLayoutPresets:v1'] && typeof value['uiSceneLayoutPresets:v1'] === 'object'
    && !Array.isArray(value['uiSceneLayoutPresets:v1'])
    && value['uiScenePanelTabs:v1'] && typeof value['uiScenePanelTabs:v1'] === 'object'
    && !Array.isArray(value['uiScenePanelTabs:v1'])
}

async function readLegacyLayout(electronPath = process.execPath, localAppData = process.env.LOCALAPPDATA) {
  const source = sourceInfo(localAppData)
  if (!source) return { ok: false, reason: 'no_source' }
  let tempRoot
  let childClosed = true
  try {
    const before = await fingerprintSource(source)
    tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'tradeloom-layout-import-'))
    if (!ownedTempPath(tempRoot)) throw new Error('temp_unavailable')
    const profileDir = path.join(tempRoot, 'profile')
    const levelDbCopy = path.join(profileDir, 'Local Storage', 'leveldb')
    const userDataDir = path.join(tempRoot, 'reader-user-data')
    const outputPath = path.join(tempRoot, 'result.json')
    fs.mkdirSync(levelDbCopy, { recursive: true })
    fs.mkdirSync(userDataDir)
    for (const name of source.files) {
      fs.copyFileSync(path.join(source.directory, name), path.join(levelDbCopy, name), fs.constants.COPYFILE_EXCL)
    }
    const afterInfo = sourceInfo(localAppData)
    if (!afterInfo || !samePath(source.directory, afterInfo.directory)
        || JSON.stringify(source.files) !== JSON.stringify(afterInfo.files)) throw new Error('source_moving')
    const after = await fingerprintSource(afterInfo)
    if (JSON.stringify(before) !== JSON.stringify(after)) throw new Error('source_moving')

    const result = await launchReader(electronPath, tempRoot)
    childClosed = result.closed
    if (!result.closed) {
      void result.closePromise.then(() => removeOwnedTemp(tempRoot))
      tempRoot = null
      return { ok: false, reason: 'reader_busy' }
    }
    if (result.timedOut || result.code !== 0 || !fs.existsSync(outputPath)) return { ok: false, reason: 'reader_failed' }
    const outputInfo = fs.lstatSync(outputPath)
    if (!outputInfo.isFile() || outputInfo.isSymbolicLink() || outputInfo.size > maxPayloadBytes) {
      return { ok: false, reason: 'reader_failed' }
    }
    const payload = JSON.parse(fs.readFileSync(outputPath, 'utf8'))
    if (!safePayload(payload)) return { ok: false, reason: 'reader_failed' }
    return { ok: true, value: payload }
  } catch (error) {
    if (error?.message === 'source_moving' || ['EBUSY', 'EPERM', 'EACCES'].includes(error?.code)) return { ok: false, reason: 'source_busy' }
    return { ok: false, reason: 'reader_failed' }
  } finally {
    if (tempRoot && childClosed) {
      try { removeOwnedTemp(tempRoot) } catch { /* Preserve any path that no longer matches our temporary directory. */ }
    }
  }
}

module.exports = { legacyLayoutAvailable, readLegacyLayout, resolveLegacyLayoutLocalAppData }
