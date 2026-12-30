const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { mkdtemp, mkdir, readFile, rename, rm, writeFile } = require('node:fs/promises')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { setImmediate: turn } = require('node:timers/promises')
const { pathToFileURL } = require('node:url')
const { runInNewContext } = require('node:vm')
const { openEnterpriseWorkbench } = require('../enterprise-dsh/host.cjs')

class Window extends EventEmitter {
  ipc = Object.assign(new EventEmitter(), { handle(name, fn) { this[name] = fn } })
  webContents = Object.assign(new EventEmitter(), { ipc: this.ipc, setWindowOpenHandler() {}, send() {} })
  async loadFile(file) {
    this.page = file
    this.webContents.mainFrame = { url: pathToFileURL(file).href }
  }
  show() {}
  isFocused() { return true }
  isDestroyed() { return Boolean(this.closed) }
  destroy() { if (!this.closed) { this.closed = true; this.emit('closed') } }
}

class Element extends EventTarget {
  children = []
  classList = { add() {}, remove() {}, toggle() {} }
  dataset = {}
  isConnected = true
  get childElementCount() { return this.children.length }
  append(...nodes) { this.children.push(...nodes) }
  prepend(node) { this.children.unshift(node) }
  replaceChildren(...nodes) { this.children = nodes }
  closest() { return null }
  setAttribute() {}
  remove() { this.isConnected = false }
  find(text) {
    if (this.textContent === text) return this
    return this.children.map(child => child.find(text)).find(Boolean)
  }
}

async function setup(t) {
  const origin = 'http://127.0.0.1:41951'
  const control = { authorized: true, requests: [], errors: [] }
  const win = await openEnterpriseWorkbench({
    BrowserWindow: Window, mode: 'personal', requireOwner: true, origin,
    session: { async fetch(url) {
      assert.equal(url, origin + '/enterprise/capabilities/?ui=1')
      await control.wait
      return Response.json({
        role: 'owner', authentication: { windows_local_owner: control.authorized },
        ui_revision: 'a'.repeat(64), configuration_conflict: false,
        capabilities: { local_workbench: true, owner_tools: true },
        workbench: { personal: ['records', 'products', 'workflows'] },
      })
    } },
    localFilePlatform: { dialog: { showOpenDialog: async () => control.choice } },
  })
  assert.ok(win)
  t.after(() => win.destroy())
  const event = { senderFrame: win.webContents.mainFrame }
  const scenes = () => win.ipc['enterprise-dsh:scenes'](event)
  const activate = id => win.ipc.emit('enterprise-dsh:active-local-scene', event, id)
  const request = (id, input, sender = event) => win.ipc['enterprise-dsh:local-files'](sender, id, input)
  const assets = path.join(path.dirname(win.page), 'replica-ui')
  const renderer = await readFile(path.join(assets, 'renderer.js'), 'utf8')
  const ui = await readFile(path.join(assets, 'local-files-ui.js'), 'utf8')
  // Run the generated local-panel projection and renderer without launching Electron.
  const start = renderer.indexOf('if (localFileScenes.has(scene.id)')
  const end = renderer.indexOf('return { ...panel, surfaceId,\n', start)
  assert.ok(start > 0 && end > start)
  const window = new EventTarget()
  const listeners = new Set()
  window.enterprisePanelRenderers = { 'enterprise-surface': () => () => {} }
  window.enterpriseWorkbench = {
    onWorkflowFolderChanged(fn) { listeners.add(fn); return () => listeners.delete(fn) },
    onDeliveryPreview: () => () => {},
    localFiles(id, input) {
      control.requests.push(input.operation)
      // Electron logs rejected IPC handlers before the renderer's catch runs.
      control.pending = request(id, input).catch(error => { control.errors.push(error); throw error })
      return control.pending
    },
  }
  let config = scenes()
  runInNewContext(ui, { window, document: { createElement: () => new Element() }, setTimeout, clearTimeout })
  function mount(id, hostPanelId = 'files') {
    const panel = runInNewContext('(() => {' + renderer.slice(start, end) + '})()', {
      config, localFileScenes: new Set(config.localFileScenes), routes: new Set(config.routes),
      scene: { id }, panel: { sceneId: id, hostPanelId }, surfaceId: id + '/' + hostPanelId,
    })
    const content = new Element()
    const dispose = window.enterprisePanelRenderers[panel.enterpriseType](panel, content)
    return { content, dispose }
  }
  return Object.assign(control, { mount, activate, request, reloadConfig: () => { config = scenes() },
    focus: () => window.dispatchEvent(new Event('focus')),
    changed: id => { for (const fn of listeners) fn(id) },
    async settle() { await control.pending?.catch(() => {}); await turn() },
  })
}

test('business documents cannot refresh or revoke the hidden local directory from a stale menu', async t => {
  const panel = new Element(), header = new Element(), title = new Element()
  panel.querySelector = selector => selector === '.panel-header' ? header : null
  header.querySelector = selector => selector === '.panel-title' ? title : null
  header.insertBefore = node => header.append(node)
  const element = () => Object.assign(new Element(), { closest: selector => selector === '.panel' ? panel : null })
  const requests = []
  const window = new EventTarget()
  window.enterprisePanelRenderers = { 'enterprise-surface': () => () => {} }
  window.enterpriseWorkbench = {
    onWorkflowFolderChanged: () => () => {},
    async localFiles(id, { operation }) {
      requests.push(operation)
      return operation === 'revoke' ? null : { path: 'fixture', entries: [] }
    },
  }
  const source = await readFile(path.join(__dirname, '../enterprise-dsh/local-files-ui.js'), 'utf8')
  runInNewContext(source, { window, document: { createElement: element }, setTimeout, clearTimeout })
  const dispose = window.enterprisePanelRenderers['enterprise-local-files']({
    sceneId: 'products', hostPanelId: 'files', enterpriseFileRoute: '业务资料',
  }, element())
  t.after(dispose)
  await turn()
  const send = async action => {
    panel.dispatchEvent(new CustomEvent('workflow-files-menu-action', { detail: { action } }))
    await turn()
  }
  header.find('业务资料').dispatchEvent(new Event('click'))
  await send('reload')
  await send('close')
  assert.deepEqual(requests, ['current'])
  window.dispatchEvent(new Event('focus'))
  await turn()
  assert.deepEqual(requests, ['current', 'current'])
  header.find('本地素材').dispatchEvent(new Event('click'))
  await send('reload')
  await send('close')
  await send('close')
  assert.deepEqual(requests, ['current', 'current', 'refresh', 'revoke'])
})

test('LocalOwner fresh File and Preview do not dispatch a grantless read across a pending scene change', async t => {
  const host = await setup(t)
  host.activate('center')
  const gate = Promise.withResolvers()
  host.wait = gate.promise
  const files = host.mount('center')
  const preview = host.mount('center', 'preview')
  host.focus()
  await turn()
  assert.ok(files.content.find('选择文件夹'))
  host.activate('user-profile')
  files.dispose()
  preview.dispose()
  const next = host.mount('user-profile')
  gate.resolve()
  await host.settle()
  host.focus()
  await host.settle()
  assert.ok(next.content.find('选择文件夹'))
  next.dispose()
  for (const error of host.errors) t.diagnostic(error.stack)
  assert.deepEqual(host.errors, [])
  assert.deepEqual(host.requests, [])
})

test('LocalOwner first picker, remount, replacement and project grants still use the guarded bridge', async t => {
  const host = await setup(t)
  const scratch = await mkdtemp(path.join(tmpdir(), 'tl-empty-directory-'))
  t.after(() => rm(scratch, { recursive: true, force: true }))
  const root = path.join(scratch, 'synthetic')
  await mkdir(root)
  await writeFile(path.join(root, 'sample.txt'), 'synthetic')
  host.choice = { canceled: false, filePaths: [root] }
  host.activate('products')
  let files = host.mount('products')
  await host.settle()
  files.content.find('选择文件夹').dispatchEvent(new Event('click'))
  await host.settle()
  assert.ok(files.content.find('sample.txt'))
  files.dispose()
  files = host.mount('products')
  await host.settle()
  assert.ok(files.content.find('sample.txt'))
  await rename(root, path.join(scratch, 'old'))
  await mkdir(root)
  host.focus()
  await host.settle()
  assert.equal(files.content.find('sample.txt'), undefined)
  assert.match(host.errors[0].message, /工作流目录不可用/)
  files.dispose()
  host.activate('agent-center')
  const workflow = host.mount('agent-center')
  await host.settle()
  await writeFile(path.join(root, 'project.txt'), 'synthetic')
  await host.request('agent-center', { operation: 'pick' })
  host.changed('agent-center')
  await host.settle()
  assert.ok(workflow.content.find('project.txt'))
  workflow.dispose()
  host.activate('center')
  await host.request('center', { operation: 'pick' })
  host.reloadConfig()
  const attached = host.mount('center')
  await host.settle()
  assert.ok(attached.content.find('project.txt'))
  attached.dispose()
})

test('LocalOwner never treats an invalid picker result or a missing grant root as pristine', async t => {
  const host = await setup(t)
  host.activate('center')
  const scratch = await mkdtemp(path.join(tmpdir(), 'tl-granted-directory-'))
  t.after(() => rm(scratch, { recursive: true, force: true }))
  const root = path.join(scratch, 'directory')
  await mkdir(root)
  const item = path.join(root, 'synthetic.txt')
  await writeFile(item, 'synthetic')
  host.choice = { canceled: false, filePaths: [item] }
  await assert.rejects(host.request('center', { operation: 'pick' }), /工作流目录不可用/)
  host.choice.filePaths = [root]
  const files = host.mount('center')
  await host.settle()
  files.content.find('选择文件夹').dispatchEvent(new Event('click'))
  await host.settle()
  assert.ok(files.content.find('synthetic.txt'))
  await rename(root, path.join(scratch, 'moved'))
  host.focus()
  await host.settle()
  assert.equal(host.errors[0].code, 'ENOENT')
  assert.ok(files.content.find('无法访问所选目录或文件。请重新打开目录。'))
  assert.equal(files.content.find('synthetic.txt'), undefined)
  files.dispose()
})

test('LocalOwner direct current still rejects inactive, malformed, foreign, stale and unauthorized requests', async t => {
  const host = await setup(t)
  const read = () => host.request('center', { operation: 'current' })
  await assert.rejects(read(), /素材目录不可用/)
  host.activate('center')
  assert.equal(await read(), null)
  await assert.rejects(host.request('center', { operation: 'current', path: 'invalid' }), /素材目录不可用/)
  await assert.rejects(host.request('center', { operation: 'current' }, {}), /素材目录不可用/)
  await assert.rejects(host.request('center', { operation: 'open-directory' }), /工作流目录不可用/)
  const gate = Promise.withResolvers()
  host.wait = gate.promise
  const pending = read()
  host.activate('products')
  gate.resolve()
  await assert.rejects(pending, /素材目录不可用/)
  host.activate('center')
  host.authorized = false
  await assert.rejects(read(), /素材目录不可用/)
})
