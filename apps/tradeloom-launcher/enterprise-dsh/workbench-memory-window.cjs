const path = require('node:path')
const { URL, pathToFileURL } = require('node:url')

function createMemoryWindow({ BrowserWindow, parent, currentScene, resolveScope, colorScheme, startupPresentation,
  createStore = (...args) => require('./workbench-memory.cjs').createWorkbenchMemoryStore(...args),
}) {
  const page = path.join(__dirname, 'workbench-memory.html')
  const pageUrl = pathToFileURL(page).href
  let active
  let generation = 0
  let prepared
  const shell = parent?.webContents

  // Only the current shell's canvas and its direct node popup participate.
  // The host owns the prompt and edit counter. Read a state only, never field text.
  const canvasPath = require('./projection.cjs').originalPaneRoutes.workflowCanvas
  function workflowFrames() {
    const frames = []
    const children = parent.getChildWindows?.() ?? []
    for (const view of [...(parent.contentView?.children ?? []), ...children]) {
      const guest = view.webContents
      if (!guest || guest.isDestroyed?.()) continue
      const frame = guest.mainFrame
      const url = frame?.url
      if (!url || !/^https?:\/\//.test(url)) continue
      const page = new URL(url)
      if (page.pathname !== canvasPath || page.username || page.password || page.hash) continue
      if (page.search && !/^\?canvas=[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}(?:&node=(?:[0-9]|[1-3][0-9])&revision=[0-9]{1,16})?$/.test(page.search)) continue
      const popup = page.searchParams.has('node')
      if (popup !== children.includes(view)) continue
      frames.push({ guest, frame, url, popup })
    }
    return frames
  }

  function sameFrames(a, b) {
    return a.length === b.length && a.every(({ guest, frame, url }, i) =>
      guest === b[i].guest && frame === b[i].frame && url === b[i].url)
  }

  function editorState({ guest, url, popup }, recheck) {
    return guest.executeJavaScript(`(() => {
      if (location.href !== ${JSON.stringify(url)}) return null
      const popup = ${popup}
      const canvas = popup ? null : document.querySelector('.workbench-workflow .tl-wf')
      const editor = popup ? document.querySelector('.workflow-node-window .workbench-node-editor')
        : canvas?.querySelector('.workbench-node-editor')
      if (!popup && !editor?.open) return 'closed'
      const form = editor?.querySelector('form')
      if (!form) return null
      const { node_title, description } = form.elements
      if (canvas?.getAttribute('aria-busy') === 'true' ||
          (!node_title.disabled && form.querySelector('[type=submit]').disabled)) return 'pending'
      if (node_title.value === node_title.defaultValue && description.value === description.defaultValue) return 'clean'
      // The host initializes this to zero at its first dirty inspection.
      // A dirty replacement form that the host never approved has no counter.
      return form.workflowEditVersion ?? (${recheck} ? null : 0)
    })()`)
  }

  // Only voluntary navigation asks. Forced close() never waits for this dialog.
  shell?.ipc.handle('enterprise-dsh:prepare-memory-leave', async (event, version, recheck) => {
    const frame = event.senderFrame
    if (!frame || frame !== shell.mainFrame || !Number.isSafeInteger(version) || typeof recheck !== 'boolean') return 'cancel'
    const prior = prepared
    prepared = undefined
    if (recheck && (prior?.version !== version || prior.generation !== generation)) return 'cancel'
    const binding = active
    if (!binding) {
      if (!recheck) prepared = { version, generation }
      return 'ok'
    }
    const child = binding.child
    if (!child || !binding.frame) return 'pending'
    const ownsScene = () => {
      if (active !== binding || binding.controller.signal.aborted) return false
      if (currentScene()?.id === binding.sceneId) return true
      // A lost session can invalidate currentScene before the next scope poll.
      close(binding)
      return false
    }
    const current = () => ownsScene() && !child.isDestroyed()
      && frame === binding.shellFrame && shell.mainFrame === frame && frame.url === binding.shellURL
      && child.webContents.mainFrame === binding.frame && binding.frame.url === pageUrl
    let observed
    const inspect = async ({ confirmed, verifyOnly } = {}) => {
      let timer
      const timeout = new Promise(resolve => { timer = setTimeout(() => resolve('unavailable'), 2000) })
      try {
        if (!current()) return 'cancel'
        const verified = await Promise.race([binding.verify(), timeout])
        if (!current() || !verified) return 'cancel'
        if (verified !== true || verifyOnly) return 'unavailable'
        const freshness = async () => {
          const latest = await Promise.race([shell.executeJavaScript('sceneRequestVersion'), timeout])
          if (!current()) return 'cancel'
          if (!Number.isSafeInteger(latest)) return 'unavailable'
          return latest === version ? null : 'superseded'
        }
        if (confirmed || recheck) {
          const stop = await freshness()
          if (stop) return stop
        }
        const epoch = binding.leaveEpoch
        const state = await Promise.race([child.webContents.executeJavaScript('memoryLeaveState()'), timeout])
        if (!current()) return 'cancel'
        if (state === 'pending' || state === 'cancel') return state
        if (state !== 'clean' && !Number.isSafeInteger(state)) return 'unavailable'
        if (!confirmed && !recheck && state !== 'clean') return (await freshness()) || state
        if (binding.sceneId === 'agent-center') {
          // A node may change while the second memory authorization is in flight.
          const frames = workflowFrames()
          if (recheck && !sameFrames(frames, prior.frames)) return 'cancel'
          const edits = await Promise.race([Promise.all(frames.map(item => editorState(item, recheck))), timeout])
          if (!current() || !sameFrames(frames, workflowFrames())) return 'cancel'
          if (!Array.isArray(edits) || edits.some(x => !['clean', 'closed', 'pending'].includes(x)
              && !Number.isSafeInteger(x))) return 'unavailable'
          if (recheck && edits.some((x, i) => x === 'pending' || x !== prior.edits[i])) return 'cancel'
          observed = { frames, edits }
        }
        // An edit in the other window during the editor read invalidates the snapshot.
        return binding.leaveEpoch === epoch ? state : 'cancel'
      } finally { clearTimeout(timer) }
    }
    try {
      const state = await inspect()
      if (!current()) return 'cancel'
      if (state !== 'clean' && !Number.isSafeInteger(state)) return state
      if (recheck) return state === prior.state ? 'ok' : 'cancel'
      if (state !== 'clean') {
        let answer
        try {
          answer = await require('electron').dialog.showMessageBox(parent, {
            type: 'warning', title: '工作台记忆尚未保存', message: '切换场景会丢失工作台记忆中所有未保存的草稿。',
            buttons: ['继续编辑', '放弃草稿并切换'], defaultId: 0, cancelId: 0, noLink: true, signal: binding.controller.signal,
          })
        } catch {
          // A failed question can outlive access. Recheck without reading or focusing the editor.
          return await inspect({ verifyOnly: true })
        }
        if (!current()) return 'cancel'
        const confirmed = await inspect({ confirmed: true })
        if (!current()) return 'cancel'
        if (answer.response !== 1) {
          if (confirmed === state && !startupPresentation) child.focus()
          return 'cancel'
        }
        if (['pending', 'unavailable', 'superseded'].includes(confirmed)) return confirmed
        if (confirmed !== state) return 'cancel'
      }
      prepared = { version, generation, state, ...observed }
      return 'ok'
    } catch { return ownsScene() ? 'unavailable' : 'cancel' }
  })

  function close(binding = active) {
    if (!binding || active !== binding) return
    active = undefined
    prepared = undefined
    generation++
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
        if (!startupPresentation) binding.child?.focus()
        return true
      }
      if (active === binding && !binding.verify) return false
      close(binding)
      return false
    }

    const binding = { sceneId: scene.id, controller: new AbortController() }
    active = binding
    generation++
    // open() is gated by the host's localSender check. Pin its exact document.
    binding.shellFrame = shell?.mainFrame
    binding.shellURL = binding.shellFrame?.url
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
        // Only the verified owner window holds this exact object. Assistant reads never opt in.
        projectOwner: identity,
        authorize: request => request.sceneId === scene.id
          && request.identity === identity
          && ['read', 'write'].includes(request.operation)
          && verify(),
      })
      const width = 820, height = 760, minWidth = 580, minHeight = 480
      child = new BrowserWindow({
        parent, title: '工作台记忆', width, height, minWidth, minHeight,
        ...startupPresentation?.options(width, height, minWidth, minHeight),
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
      binding.leaveEpoch = 0
      if (shell) contents.ipc.on('workbench-memory:invalidate-leave', event => {
        if (allowedSender(event)) binding.leaveEpoch++
      })
      const respond = async (event, read) => {
        if (!allowedSender(event)) return null
        try {
          const snapshot = await read()
          return allowedSender(event) ? { ok: true, snapshot, colorScheme: colorScheme() } : null
        } catch (error) {
          // A failed disk read may retain drafts only while the same owner still holds this window.
          if (error?.code === 'MEMORY_UNREADABLE' && !await verify()) return null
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
      binding.frame = contents.mainFrame
      if (!await verify()) return false
      if (startupPresentation) startupPresentation.show(child)
      else child.show()
      return true
    } catch {
      close(binding)
      return false
    }
  }

  return { open, close }
}

module.exports = { createMemoryWindow }
