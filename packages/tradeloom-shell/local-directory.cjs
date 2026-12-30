const { randomUUID } = require('node:crypto')
const { constants } = require('node:fs')
const { lstat, open, opendir, realpath } = require('node:fs/promises')
const path = require('node:path')

const MAX_ENTRIES = 500
const MAX_PREVIEW = 1024 * 1024
const MAX_DOWNLOAD = 20 * 1024 * 1024
const entryId = /^[0-9a-f-]{36}$/
const reject = () => new Error('工作流目录不可用或已变更。')
const samePath = (a, b) => path.relative(a, b) === ''
const identity = (a, b) => a.dev === b.dev && a.ino === b.ino && a.birthtimeNs === b.birthtimeNs
const unchanged = (a, b) => a.ino !== 0n && identity(a, b) && a.size === b.size && a.mtimeNs === b.mtimeNs && a.ctimeNs === b.ctimeNs
const inspect = name => lstat(name, { bigint: true })

async function ordinary(target) {
  const root = path.parse(target).root
  let current = root
  for (const part of path.relative(root, target).split(path.sep).filter(Boolean)) {
    current = path.join(current, part)
    if ((await inspect(current)).isSymbolicLink()) throw reject()
  }
  if (!samePath(await realpath(target), target)) throw reject()
  return inspect(target)
}

function preview(bytes, name) {
  const ext = path.extname(name).toLowerCase()
  if (ext === '.png' && bytes.subarray(0, 8).equals(Buffer.from('89504e470d0a1a0a', 'hex'))) {
    return { type: 'image/png', data: bytes.toString('base64') }
  }
  if (['.jpg', '.jpeg'].includes(ext) && bytes.subarray(0, 3).equals(Buffer.from('ffd8ff', 'hex'))) {
    return { type: 'image/jpeg', data: bytes.toString('base64') }
  }
  if (ext === '.pdf' && bytes.subarray(0, 5).equals(Buffer.from('%PDF-'))) {
    return { type: 'application/pdf', data: bytes.toString('base64') }
  }
  if (!['.txt', '.md', '.json', '.csv', '.log'].includes(ext) || bytes.includes(0)) return null
  try { return { type: 'text/plain', data: new TextDecoder('utf-8', { fatal: true }).decode(bytes) } }
  catch { return null }
}

function createWorkflowFiles({ previewVersions = false } = {}) {
  const scopes = new WeakMap()
  const fresh = async (owner, record, assertOwner) => {
    await assertOwner()
    if (scopes.get(owner) !== record) throw reject()
  }

  async function verify(grant, target, expected) {
    const relative = path.relative(grant.root, target)
    if (path.isAbsolute(relative) || relative === '..' || relative.startsWith('..' + path.sep)) throw reject()
    const root = await ordinary(grant.root)
    if (!root.isDirectory() || !identity(root, grant.rootIdentity)) throw reject()
    const result = relative === '' ? root : await ordinary(target)
    if (expected && !identity(result, expected)) throw reject()
    return result
  }

  async function directory(grant, target, expected) {
    const before = await verify(grant, target, expected)
    if (!before.isDirectory()) throw reject()
    const names = []
    const entries = new Map()
    let truncated = false
    const dir = await opendir(target)
    try {
      for (let scanned = 0; ; scanned++) {
        const item = await dir.read()
        if (!item) break
        if (scanned >= MAX_ENTRIES) { truncated = true; break }
        if (!item.isDirectory() && !item.isFile()) continue
        const child = path.join(target, item.name)
        const info = await inspect(child).catch(() => undefined)
        if (!info || (!info.isDirectory() && !info.isFile())) continue
        const id = randomUUID(), kind = info.isDirectory() ? 'folder' : 'file'
        entries.set(id, { name: item.name, kind, target: child, identity: info })
        names.push({ id, name: item.name, kind, size: Number(info.size), modifiedAt: Number(info.mtimeMs) })
      }
    } finally {
      await dir.close()
    }
    await verify(grant, target, before)
    names.sort((a, b) => a.kind === b.kind ? a.name.localeCompare(b.name) : a.kind === 'folder' ? -1 : 1)
    return { target, identity: before, entries, view: { path: target, canGoUp: !samePath(target, grant.root), entries: names, truncated } }
  }

  async function file(grant, item, download, onRead) {
    const before = await verify(grant, item.target, item.identity)
    if (!before.isFile()) throw reject()
    const limit = download ? MAX_DOWNLOAD : MAX_PREVIEW
    if (before.size > BigInt(limit)) {
      if (download) throw new Error('文件超过下载大小限制。')
      onRead?.(before)
      return { name: item.name, preview: null }
    }
    const handle = await open(item.target, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0))
    try {
      const opened = await handle.stat({ bigint: true })
      if (!opened.isFile() || !identity(before, opened) || opened.size !== before.size || opened.mtimeNs !== before.mtimeNs) throw reject()
      await verify(grant, item.target, opened)
      const buffer = Buffer.alloc(Number(opened.size) + 1)
      let bytesRead = 0
      while (bytesRead < buffer.length) {
        const chunk = await handle.read(buffer, bytesRead, buffer.length - bytesRead, bytesRead)
        if (chunk.bytesRead === 0) break
        bytesRead += chunk.bytesRead
      }
      const after = await handle.stat({ bigint: true })
      if (bytesRead !== Number(opened.size) || after.size !== opened.size || after.mtimeNs !== opened.mtimeNs) throw reject()
      await verify(grant, item.target, opened)
      const bytes = buffer.subarray(0, bytesRead)
      onRead?.(after)
      return download ? { name: item.name, data: bytes.toString('base64') } : { name: item.name, preview: preview(bytes, item.name) }
    } finally {
      await handle.close()
    }
  }

  return async (owner, request, assertOwner, chosen, commitPick, revision) => {
    await assertOwner()
    const operation = request?.operation
    const hasEntry = ['enter', 'preview', 'download', 'open', 'reveal', 'return-list', 'resume'].includes(operation)
    const opensRoot = operation === 'open-root'
    if (!['pick', 'current', 'refresh', 'revoke', 'up', 'enter', 'preview', 'download', 'open', 'reveal', 'open-directory', 'open-root', 'return-list', 'resume'].includes(operation)
      || Object.keys(request).sort().join(',') !== (hasEntry ? 'id,operation' : opensRoot ? 'expectedPath,operation' : 'operation')
      || hasEntry && (typeof request.id !== 'string' || !entryId.test(request.id))) throw reject()
    if (operation === 'revoke') {
      scopes.delete(owner)
      return null
    }
    // An obsolete return must not refresh a newer listing and invalidate its IDs.
    if (operation === 'current' || (operation === 'return-list'
        && scopes.get(owner)?.stack?.at(-1)?.entries.has(request.id) === false)) {
      // A directory listing reads the committed snapshot. It must not block an
      // unrelated preview or acquire the lock used by grant and navigation.
      for (let attempt = 0; attempt < 2; attempt++) {
        const { grant, stack } = scopes.get(owner) ?? {}
        const current = stack?.at(-1)
        if (!grant || !current) return null
        await verify(grant, current.target, current.identity)
        // Revalidate only the last preview. Never return native paths or
        // identity details beyond the existing directory listing.
        const seen = current.lastPreview
        let stale = false
        if (seen) {
          const info = await verify(grant, current.entries.get(seen.id)?.target, seen.stat).catch(() => null)
          stale = !info || !info.isFile() || info.size !== seen.stat.size || info.mtimeNs !== seen.stat.mtimeNs
            || (seen.returned && (!unchanged(info, seen.stat) || revision !== seen.revision))
        }
        await assertOwner()
        const latest = scopes.get(owner)
        if (latest?.grant === grant && latest.stack === stack && current.lastPreview === seen) {
          return stale ? { ...current.view, stalePreview: seen.id } : current.view
        }
      }
      throw reject()
    }
    const previous = scopes.get(owner)
    if (previous?.busy) throw reject()
    const record = { busy: true, grant: previous?.grant, stack: previous?.stack }
    scopes.set(owner, record)
    try {
      if (operation === 'pick') {
        if (typeof chosen !== 'string' || !path.isAbsolute(chosen)) throw reject()
        const root = await realpath(chosen)
        const grant = { root, rootIdentity: await ordinary(root) }
        const opened = await directory(grant, root, grant.rootIdentity)
        await fresh(owner, record, assertOwner)
        commitPick?.(root)
        record.grant = grant
        record.stack = [opened]
        return opened.view
      }
      const grant = record.grant, current = record.stack?.at(-1)
      if (!grant || !current) throw reject()
      if (operation === 'open-root') {
        if (request.expectedPath !== grant.root) throw reject()
        const opened = await directory(grant, grant.root, grant.rootIdentity)
        await fresh(owner, record, assertOwner)
        record.stack = [opened]
        return opened.view
      }
      if (operation === 'open-directory') {
        const info = await verify(grant, current.target, current.identity)
        if (!info.isDirectory()) throw reject()
        const resolved = { path: current.target, identity: {
          dev: String(info.dev), ino: String(info.ino), size: String(info.size),
          mtimeNs: String(info.mtimeNs), birthtimeNs: String(info.birthtimeNs),
        } }
        await fresh(owner, record, assertOwner)
        return resolved
      }
      if (operation === 'refresh' || operation === 'return-list') {
        const opened = await directory(grant, current.target, current.identity)
        await fresh(owner, record, assertOwner)
        record.stack = [...record.stack.slice(0, -1), opened]
        // Refresh assigns new IDs. Only a completed preview in this exact grant can be offered.
        const seen = current.lastPreview
        if (operation === 'return-list' && seen?.id === request.id && Number.isSafeInteger(revision)
            && revision === seen.revision && !opened.view.truncated) {
          for (const [id, item] of opened.entries) {
            if (item.kind === 'file' && item.target === current.entries.get(seen.id)?.target && unchanged(item.identity, seen.stat)) {
              opened.lastPreview = { ...seen, id, returned: true }
              return { ...opened.view, resumeId: id }
            }
          }
        }
        return opened.view
      }
      if (operation === 'up') {
        const parent = record.stack.at(-2)
        if (!parent) throw reject()
        const opened = await directory(grant, parent.target, parent.identity)
        await fresh(owner, record, assertOwner)
        record.stack = [...record.stack.slice(0, -2), opened]
        return opened.view
      }
      await verify(grant, current.target, current.identity)
      const entry = current.entries.get(request.id)
      if (entry?.kind !== (operation === 'enter' ? 'folder' : 'file')) throw reject()
      if (operation === 'enter') {
        const opened = await directory(grant, entry.target, entry.identity)
        await fresh(owner, record, assertOwner)
        record.stack = [...record.stack, opened]
        return opened.view
      }
      if (operation === 'open' || operation === 'reveal') {
        const info = await verify(grant, entry.target, entry.identity)
        if (!info.isFile()) throw reject()
        if (operation === 'open' && !(await file(grant, entry, false)).preview) throw reject()
        const resolved = { path: entry.target, identity: {
          dev: String(info.dev), ino: String(info.ino), size: String(info.size),
          mtimeNs: String(info.mtimeNs), birthtimeNs: String(info.birthtimeNs),
        } }
        await fresh(owner, record, assertOwner)
        return resolved
      }
      const seen = operation === 'resume' ? current.lastPreview : null
      if (operation === 'resume') {
        if (!seen?.returned || seen.id !== request.id || seen.revision !== revision) throw reject()
        current.lastPreview = undefined
        if (!unchanged(await verify(grant, entry.target, seen.stat), seen.stat)) throw reject()
        await fresh(owner, record, assertOwner)
      }
      let readStat
      const result = await file(grant, entry, operation === 'download', stat => { readStat = stat })
      await fresh(owner, record, assertOwner)
      if (seen && !unchanged(readStat, seen.stat)) throw reject()
      if (operation === 'preview' || operation === 'resume') {
        current.lastPreview = { id: request.id, stat: readStat, revision }
        // Only the local shell gets an opaque version. A new listing has new
        // entries, so no link can silently follow a same-name replacement.
        if (previewVersions && result.preview) {
          if (!entry.previewVersion || !unchanged(entry.previewVersion.stat, readStat)) {
            entry.previewVersion = { stat: readStat, token: randomUUID() }
          }
          result.version = entry.previewVersion.token
        }
      }
      return result
    } finally {
      record.busy = false
    }
  }
}

module.exports = { createWorkflowFiles }
