const { existsSync, readFileSync, renameSync, rmSync, writeFileSync } = require('node:fs')
const { randomUUID } = require('node:crypto')
const { lstat, realpath } = require('node:fs/promises')
const path = require('node:path')

const bundled = path.join(__dirname, 'local-directory.cjs')
const { createWorkflowFiles } = require(existsSync(bundled) ? bundled : '../../../packages/tradeloom-shell/local-directory.cjs')
const unavailable = () => new Error('素材目录不可用或已变更。')
const systemOperations = new Set(['open', 'reveal', 'open-directory'])
const entryOperations = new Set(['enter', 'preview', 'download', 'open', 'reveal'])
const directoryOperations = new Set(['pick', 'current', 'refresh', 'revoke', 'up', 'open-directory'])

function readProjectFolder(filename) {
  try {
    const value = JSON.parse(readFileSync(filename, 'utf8'))
    if (value?.version === 1 && typeof value.directory === 'string' && path.isAbsolute(value.directory)) return value.directory
  } catch { /* Associations do not grant access and may be absent. */ }
  return null
}

function saveProjectFolder(filename, directory) {
  const temporary = filename + '.' + randomUUID() + '.tmp'
  try {
    writeFileSync(temporary, JSON.stringify({ version: 1, directory }), { flag: 'wx', mode: 0o600 })
    renameSync(temporary, filename)
  } finally { rmSync(temporary, { force: true }) }
}

function folderName(directory) {
  return path.basename(directory).replace(/[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/gu, '').slice(0, 255) || '项目文件夹'
}

function createLocalFiles({ platform, win, authorize, localSender, scenes }) {
  const files = createWorkflowFiles()
  const scopes = new Map(scenes.map(scene => [scene.id, { revision: 0 }]))
  let activeId
  let generation = 0
  let picking = false

  function activate(id) {
    if (id === activeId && scopes.has(id)) return
    activeId = scopes.has(id) ? id : undefined
    generation++
  }

  async function request(event, id, input) {
    const operation = input?.operation
    const hasEntry = entryOperations.has(operation)
    if (!localSender(event) || !scopes.has(id) || id !== activeId
      || !input || Array.isArray(input) || (!hasEntry && !directoryOperations.has(operation))
      || Object.keys(input).sort().join(',') !== (hasEntry ? 'id,operation' : 'operation')) throw unavailable()

    return access(id, input, () => localSender(event), win, authorize)
  }

  async function access(id, input, current, owner, confirm, commitPick) {
    const operation = input.operation
    const sceneGeneration = generation
    if (!scopes.has(id) || id !== activeId || !current() || !await confirm()
        || !current() || sceneGeneration !== generation) throw unavailable()
    if (operation === 'pick' && (picking || !owner.isFocused())) throw unavailable()
    const scope = scopes.get(id)
    if (operation === 'pick' || operation === 'revoke') scope.revision++
    const revision = scope.revision
    const assertActive = () => {
      if (!current() || sceneGeneration !== generation || revision !== scope.revision) throw unavailable()
    }
    let chosen
    if (operation === 'pick') {
      picking = true
      try {
        const result = await platform.dialog.showOpenDialog(owner, { properties: ['openDirectory'] })
        assertActive()
        if (result.canceled || result.filePaths.length !== 1) return null
        if (!await confirm()) throw unavailable()
        assertActive()
        chosen = result.filePaths[0]
        if (process.platform === 'win32' && !/^[A-Za-z]:[\\/]/.test(chosen)) throw unavailable()
      } finally { picking = false }
    }

    const result = await files(scope, input, assertActive, chosen, commitPick)
    assertActive()
    if (!systemOperations.has(operation)) return result

    const canonical = await realpath(result.path)
    const info = await lstat(result.path, { bigint: true })
    const sameKind = operation === 'open-directory' ? info.isDirectory() : info.isFile()
    if (path.relative(canonical, result.path) || !sameKind || info.isSymbolicLink()
      || Object.entries(result.identity).some(([key, value]) => String(info[key]) !== value)) throw unavailable()
    assertActive()
    if (operation === 'reveal') platform.shell.showItemInFolder(result.path)
    else if (await platform.shell.openPath(result.path)) throw unavailable()
    return true
  }

  async function projectFolder(id, operation, filename, current, owner, confirm) {
    if (!current() || id !== activeId) throw unavailable()
    const saved = readProjectFolder(filename)
    if (operation === 'read') return { status: 'ready', name: saved ? folderName(saved) : null }
    if (operation === 'pick') {
      const directory = await access(id, { operation: 'pick' }, current, owner, confirm,
        root => saveProjectFolder(filename, root))
      return directory ? { status: 'selected', name: folderName(directory.path) } : { status: 'cancelled' }
    }
    if (operation === 'open' && saved) {
      await access(id, { operation: 'open-root', expectedPath: saved }, current, owner, confirm)
      return { status: 'opened', name: folderName(saved) }
    }
    throw unavailable()
  }

  return { activate, request, projectFolder, sceneIds: [...scopes.keys()] }
}

module.exports = { createLocalFiles }
