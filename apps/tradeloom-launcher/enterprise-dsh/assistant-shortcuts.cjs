'use strict'

const fs = require('node:fs/promises')
const path = require('node:path')
const { randomUUID } = require('node:crypto')

// Only the native provider chooses the verified archive and the scoped profile.
// Keep both out of the renderer contract. Never load a plugin by renderer input.
function packagedProtocol(preloadPath) {
  const archive = path.dirname(path.dirname(preloadPath))
  return require(path.join(archive, 'dsh', 'node_modules', '@deepseek-ai',
    'dsh-client-shortcuts', 'lib', 'protocol.js'))
}

function profileStorage(root, check) {
  const file = path.join(root, 'keybindings.json')
  async function regular() {
    check()
    if (!(await fs.lstat(root)).isDirectory()) throw new Error('Missing shortcut profile')
    const stat = await fs.lstat(file).catch(error => {
      if (error.code !== 'ENOENT') throw error
    })
    check()
    if (stat && (!stat.isFile() || stat.nlink !== 1 || stat.size > 1024 * 1024)) {
      throw new Error('Invalid shortcut file')
    }
    return !!stat
  }
  return {
    async read() {
      if (!await regular()) return null
      const value = await fs.readFile(file, 'utf8')
      check()
      return value
    },
    async write(raw) {
      if (Buffer.byteLength(raw) > 1024 * 1024) throw new Error('Invalid shortcut size')
      await regular()
      const temporary = file + '.' + randomUUID() + '.tmp'
      const output = await fs.open(temporary, 'wx', 0o600)
      try {
        try { await output.writeFile(raw) } finally { await output.close() }
        await regular()
        check()
        await fs.rename(temporary, file)
      } catch (error) {
        await fs.unlink(temporary).catch(() => {})
        throw error
      }
    },
  }
}

// A guest owns a single registry. Handlers are installed through the same
// exact-frame and account/role authorization gate as the rest of its preload.
function attachShortcuts({ guest, signal, handle, current, visible = () => true, epoch, profileRoot, preloadPath, load = packagedProtocol }) {
  let protocol, owner, version, recording = false, deadKey = false
  let keys = new Set(), revision, definitions, queue = Promise.resolve()
  const held = new Set(), consumed = new Map()
  function clear() {
    held.clear()
    consumed.clear()
    deadKey = false
  }
  function check() {
    if (signal.aborted || epoch() !== version || !current()) throw new Error('Shortcut guest expired')
  }
  function serialize(operation) {
    const requested = epoch()
    const result = queue.then(async () => {
      version = requested
      check()
      const value = await operation()
      check()
      return value
    })
    queue = result.catch(() => {})
    return result
  }
  function apply(snapshot) {
    clear()
    keys.clear()
    revision = undefined
    if (snapshot.status !== 'ready') return
    const rows = protocol.effectiveShortcuts(definitions, snapshot.document, 'desktop', 'windows')
    for (const row of rows) {
      // Window lifetime belongs to TradeLoom, never to an embedded document.
      if (row.id !== 'page.close' && row.binding && !row.issue && !row.conflicts.length) {
        keys.add(protocol.bindingKey(row.binding))
      }
    }
    revision = snapshot.revision
  }
  handle('shortcuts-get', (_event, input) => serialize(async () => {
    protocol ??= load(preloadPath)
    const next = protocol.parseShortcutDefinitions(input)
    if (!owner) {
      owner = new protocol.ShortcutPersistence(profileStorage(profileRoot, check),
        'desktop', 'windows', true, () => {})
    }
    definitions = next
    owner.setDefinitions(next)
    // A plugin registers commands one by one. Read once per guest, not per
    // command. The protocol re-reads before persisting any preference edit.
    const snapshot = owner.snapshot.status === 'ready' ? owner.snapshot : await owner.readCurrent()
    check()
    apply(snapshot)
    return snapshot
  }))
  handle('shortcuts-edit', (_event, edit, expected) => serialize(async () => {
    if (!owner || typeof expected !== 'string') throw new Error('Shortcut catalog unavailable')
    const result = await owner.edit(protocol.parseShortcutEdit(edit), expected)
    check()
    apply(result.snapshot)
    if (result.snapshot.revision !== expected) guest.mainFrame.send('dsh-desktop:shortcuts-changed', result.snapshot)
    return result
  }))
  handle('shortcuts-recording', (_event, value) => {
    if (typeof value !== 'boolean') throw new Error('Invalid shortcut recording state')
    recording = value
    clear()
  })
  function onInput(event, input) {
    if (!revision || event.defaultPrevented || recording || signal.aborted || !current() || !visible()
      || !guest.isFocused() || guest.focusedFrame !== guest.mainFrame) return clear()
    if (input.type !== 'keyDown' && input.type !== 'keyUp') return
    const composing = input.isComposing || input.key === 'Dead' || deadKey || input.modifiers?.includes('altgr')
    if (input.type === 'keyDown') deadKey = input.key === 'Dead'
    if (composing) { held.clear(); consumed.clear(); return }
    const { code } = input
    const modifier = /^(Control|Alt|Shift|Meta)(Left|Right)$/.test(code)
    if (input.type === 'keyUp') {
      if (consumed.get(code) === 'press') event.preventDefault()
      consumed.delete(code)
      held.delete(code)
      if (modifier) held.clear()
      return
    }
    if (modifier) { held.clear(); return }
    if (!input.isAutoRepeat) consumed.delete(code)
    const modifiers = ['control', 'alt', 'shift', 'meta'].filter(name => input[name])
    let binding = { code, modifiers }
    const match = keys.has(protocol.bindingKey(binding))
    if (input.isAutoRepeat && !match && consumed.has(code)) return event.preventDefault()
    if (input.isAutoRepeat && !match && !held.has(code)) return
    held.add(code)
    if (held.size === 2) {
      const [first, secondCode] = [...held].sort()
      const pair = { code: first, secondCode, modifiers }
      if (keys.has(protocol.bindingKey(pair))) binding = pair
    }
    if (!match && !binding.secondCode) return
    guest.mainFrame.send('dsh-desktop:shortcuts-input', {
      kind: 'keyboard', revision, frameName: '', code: binding.code,
      ...(binding.secondCode ? { secondCode: binding.secondCode } : {}),
      control: !!input.control, alt: !!input.alt, shift: !!input.shift, meta: !!input.meta,
      repeat: !!input.isAutoRepeat,
    })
    event.preventDefault()
    if (!input.isAutoRepeat) {
      if (binding.secondCode) for (const key of held) consumed.set(key, 'repeat')
      consumed.set(code, 'press')
    }
    held.clear()
  }
  guest.on('before-input-event', onInput)
  guest.on('blur', clear)
  signal.addEventListener('abort', () => {
    clear()
    owner?.dispose()
    guest.removeListener?.('before-input-event', onInput)
    guest.removeListener?.('blur', clear)
  }, { once: true })
  return clear
}

module.exports = { attachShortcuts }
