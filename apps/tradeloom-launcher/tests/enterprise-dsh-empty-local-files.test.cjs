const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { mkdtemp, mkdir, readFile, rename, rm, writeFile } = require('node:fs/promises')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { setImmediate: turn } = require('node:timers/promises')
const { pathToFileURL } = require('node:url')
const { runInNewContext } = require('node:vm')
const { JSDOM, VirtualConsole } = require(process.env.TRADELOOM_DOM_MODULE || 'jsdom')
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

function fileWindow(t, markup = '') {
  const errors = []
  const virtualConsole = new VirtualConsole()
  virtualConsole.on('jsdomError', error => errors.push(error.message))
  const { window } = new JSDOM(markup, { virtualConsole })
  t.after(() => { window.close(); assert.deepEqual(errors, []) })
  return window
}

function findText(content, text) {
  return [...content.querySelectorAll('*')].find(node => !node.childElementCount && node.textContent === text)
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
  const window = fileWindow(t)
  const { document, Event } = window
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
  runInNewContext(ui, { window, document, setTimeout, clearTimeout })
  function mount(id, hostPanelId = 'files') {
    const panel = runInNewContext('(() => {' + renderer.slice(start, end) + '})()', {
      config, localFileScenes: new Set(config.localFileScenes), routes: new Set(config.routes),
      scene: { id }, panel: { sceneId: id, hostPanelId }, surfaceId: id + '/' + hostPanelId,
    })
    const content = document.createElement('div')
    document.body.append(content)
    const dispose = window.enterprisePanelRenderers[panel.enterpriseType](panel, content)
    return { content, dispose, find: text => findText(content, text) }
  }
  return Object.assign(control, { mount, activate, request, reloadConfig: () => { config = scenes() },
    focus: () => window.dispatchEvent(new Event('focus')),
    changed: id => { for (const fn of listeners) fn(id) },
    async settle() { await control.pending?.catch(() => {}); await turn() },
  })
}

test('business documents cannot refresh or revoke the hidden local directory from a stale menu', async t => {
  const window = fileWindow(t, `
    <section class="panel"><header class="panel-header"><span class="panel-title"></span></header>
      <main></main>
    </section>`)
  const { document, CustomEvent, Event } = window
  const panel = document.querySelector('.panel')
  const header = panel.querySelector('.panel-header')
  const content = panel.querySelector('main')
  const requests = []
  window.enterprisePanelRenderers = { 'enterprise-surface': () => () => {} }
  window.enterpriseWorkbench = {
    onWorkflowFolderChanged: () => () => {},
    async localFiles(id, { operation }) {
      requests.push(operation)
      return operation === 'revoke' ? null : { path: 'fixture', entries: [] }
    },
  }
  const source = await readFile(path.join(__dirname, '../enterprise-dsh/local-files-ui.js'), 'utf8')
  runInNewContext(source, { window, document, setTimeout, clearTimeout })
  const dispose = window.enterprisePanelRenderers['enterprise-local-files']({
    sceneId: 'products', hostPanelId: 'files', enterpriseFileRoute: '业务资料',
  }, content)
  t.after(dispose)
  await turn()
  // The staged header captures the directory identity when the menu opens.
  const body = content.querySelector('.tl-workflow-directory-body')
  const first = body.directoryToken
  assert.ok(first)
  assert.deepEqual(Object.keys(first), [])
  const send = async (action, directoryToken) => {
    panel.dispatchEvent(new CustomEvent('workflow-files-menu-action', { detail: { action, directoryToken } }))
    await turn()
  }
  findText(header, '业务资料').click()
  assert.ok(body.closest('[hidden]'))
  await send('reload')
  await send('close')
  await send('reload', first)
  await send('close', first)
  assert.deepEqual(requests, ['current'])
  window.dispatchEvent(new Event('focus'))
  await turn()
  assert.deepEqual(requests, ['current', 'current'])
  findText(header, '本地素材').click()
  assert.equal(body.closest('[hidden]'), null)
  assert.equal(body.directoryToken, first)
  await send('reload')
  await send('close')
  await send('close', {})
  assert.deepEqual(requests, ['current', 'current'])
  assert.equal(content.querySelector('.tl-workflow-directory-status').textContent, '目录已变更，请重新打开菜单。')
  await send('reload', first)
  const refreshed = body.directoryToken
  assert.ok(refreshed)
  assert.notEqual(refreshed, first)
  await send('reload', first)
  await send('close', first)
  assert.deepEqual(requests, ['current', 'current', 'refresh'])
  await send('close', refreshed)
  await send('close', refreshed)
  assert.deepEqual(requests, ['current', 'current', 'refresh', 'revoke'])
  assert.equal(body.dataset.listView, 'files-empty')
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
  assert.ok(files.find('选择文件夹'))
  host.activate('user-profile')
  files.dispose()
  preview.dispose()
  const next = host.mount('user-profile')
  gate.resolve()
  await host.settle()
  host.focus()
  await host.settle()
  assert.ok(next.find('选择文件夹'))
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
  files.find('选择文件夹').click()
  await host.settle()
  assert.ok(files.find('sample.txt'))
  files.dispose()
  files = host.mount('products')
  await host.settle()
  assert.ok(files.find('sample.txt'))
  await rename(root, path.join(scratch, 'old'))
  await mkdir(root)
  host.focus()
  await host.settle()
  assert.equal(files.find('sample.txt'), undefined)
  assert.ok(!files.content.textContent.includes('sample.txt'))
  assert.match(host.errors[0].message, /工作流目录不可用/)
  files.dispose()
  host.activate('agent-center')
  const workflow = host.mount('agent-center')
  await host.settle()
  await writeFile(path.join(root, 'project.txt'), 'synthetic')
  await host.request('agent-center', { operation: 'pick' })
  host.changed('agent-center')
  await host.settle()
  assert.ok(workflow.find('project.txt'))
  workflow.dispose()
  host.activate('center')
  await host.request('center', { operation: 'pick' })
  host.reloadConfig()
  const attached = host.mount('center')
  await host.settle()
  assert.ok(attached.find('project.txt'))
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
  files.find('选择文件夹').click()
  await host.settle()
  assert.ok(files.find('synthetic.txt'))
  await rename(root, path.join(scratch, 'moved'))
  host.focus()
  await host.settle()
  assert.equal(host.errors[0].code, 'ENOENT')
  assert.ok(files.find('无法访问所选目录或文件。请重新打开目录。'))
  assert.equal(files.find('synthetic.txt'), undefined)
  assert.ok(!files.content.textContent.includes('synthetic.txt'))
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
