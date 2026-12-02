const path = require('node:path')
const { pathToFileURL } = require('node:url')

function createMemoryWindow({ BrowserWindow, parent, currentScene, resolveScope, colorScheme,
  createStore = (...args) => require('./workbench-memory.cjs').createWorkbenchMemoryStore(...args),
}) {
  const page = path.join(__dirname, 'workbench-memory.html')
  const pageUrl = pathToFileURL(page).href
  let active

  function close(binding = active) {
    if (!binding || active !== binding) return
    active = undefined
    binding.controller.abort()
    clearInterval(binding.timer)
    if (binding.child && !binding.child.isDestroyed()) binding.child.destroy()
  }

  async function open() {
    const scene = currentScene()
    if (!scene) return false
    if (active) {
      const binding = active
      if (binding.sceneId === scene.id && binding.verify && await binding.verify()) {
        binding.child?.focus()
        return true
      }
      if (active === binding && !binding.verify) return false
      close(binding)
      return false
    }

    const binding = { sceneId: scene.id, controller: new AbortController() }
    active = binding
    let child
    try {
      const current = () => active === binding && !binding.controller.signal.aborted
        && currentScene()?.id === scene.id && (!child || !child.isDestroyed())
      const scope = await resolveScope(binding.controller.signal)
      if (!scope || !current()) {
        close(binding)
        return false
      }
      const verify = async () => {
        if (current()) {
          try { if (await scope.verify() && current()) return true } catch { /* Revoke below. */ }
        }
        close(binding)
        return false
      }
      binding.verify = verify
      const identity = Object.freeze({ owner: scope.identity, title: scene.name ?? scene.label ?? scene.id })
      const store = createStore(scope.profileRoot, {
        authorize: request => request.sceneId === scene.id
          && request.identity === identity
          && ['read', 'write'].includes(request.operation)
          && verify(),
      })
      child = new BrowserWindow({
        parent, title: '工作台记忆', width: 820, height: 760, minWidth: 580, minHeight: 480,
        show: false, autoHideMenuBar: true,
        webPreferences: {
          preload: path.join(__dirname, 'workbench-memory-preload.cjs'),
          sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true, devTools: false,
        },
      })
      binding.child = child
      child.once('closed', () => close(binding))
      const contents = child.webContents
      contents.setWindowOpenHandler(() => ({ action: 'deny' }))
      contents.on('will-navigate', event => event.preventDefault())
      contents.on('will-frame-navigate', event => event.preventDefault())
      const allowedSender = event => current() && event.senderFrame === contents.mainFrame
        && event.senderFrame?.url === pageUrl
      const respond = async (event, read) => {
        if (!allowedSender(event)) return null
        try {
          const snapshot = await read()
          return allowedSender(event) ? { ok: true, snapshot, colorScheme: colorScheme() } : null
        } catch (error) {
          return allowedSender(event) ? { ok: false, code: error?.code } : null
        }
      }
      contents.ipc.handle('workbench-memory:read', event =>
        respond(event, () => store.snapshot(scene.id, identity)))
      contents.ipc.handle('workbench-memory:update', (event, revision, command) =>
        respond(event, () => store.update(scene.id, revision, command, identity)))
      binding.timer = setInterval(() => { void verify() }, 15000)
      binding.timer.unref()
      await child.loadFile(page)
      if (!await verify()) return false
      child.show()
      return true
    } catch {
      close(binding)
      return false
    }
  }

  return { open, close }
}

module.exports = { createMemoryWindow }
