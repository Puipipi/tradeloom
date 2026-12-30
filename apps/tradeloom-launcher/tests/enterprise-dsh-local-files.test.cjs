const assert = require('node:assert/strict')
const { mkdtemp, mkdir, readFile, rename, rm, writeFile } = require('node:fs/promises')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { runInNewContext } = require('node:vm')
const { createLocalFiles } = require('../enterprise-dsh/local-files.cjs')

test('Personal file bridge uses the picker grant and isolates scene, sender, and session', async t => {
  const scratch = await mkdtemp(path.join(tmpdir(), 'tl-local-files-'))
  t.after(() => rm(scratch, { recursive: true, force: true }))
  const root = path.join(scratch, 'selected')
  await mkdir(path.join(root, 'nested'), { recursive: true })
  await writeFile(path.join(root, 'nested', 'hello.txt'), 'Synthetic preview')
  await writeFile(path.join(scratch, 'outside.txt'), 'Outside grant')
  const mainFrame = {}
  const win = { isFocused: () => true }
  const opened = []
  let authorized = true
  let pick = async () => ({ canceled: false, filePaths: [root] })
  const bridge = createLocalFiles({
    platform: {
      dialog: { async showOpenDialog(window, options) {
        assert.equal(window, win)
        assert.deepEqual(options.properties, ['openDirectory'])
        return pick()
      } },
      shell: { async openPath(filename) { opened.push(filename); return '' } },
    },
    win,
    authorize: async () => authorized,
    localSender: event => event.senderFrame === mainFrame,
    scenes: [{ id: 'products' }, { id: 'center' }],
  })
  const request = (operation, id) => bridge.request({ senderFrame: mainFrame }, 'products',
    id ? { operation, id } : { operation })
  bridge.activate('products')
  assert.equal(await request('current'), null)
  await assert.rejects(bridge.request({}, 'products', { operation: 'current' }))
  await assert.rejects(bridge.request({ senderFrame: mainFrame }, 'products', { operation: 'pick', path: scratch }))
  const selected = await request('pick')
  assert.equal(selected.canGoUp, false)
  assert.deepEqual(selected.entries.map(entry => entry.name), ['nested'])
  assert.equal(await request('open-directory'), true)
  assert.equal(opened[0], root)
  await assert.rejects(request('up'))
  const folder = await request('enter', selected.entries[0].id)
  const current = await request('preview', folder.entries[0].id)
  assert.deepEqual(current.preview, { type: 'text/plain', data: 'Synthetic preview' })
  const uploadFree = await request('download', folder.entries[0].id)
  assert.deepEqual(Buffer.from(uploadFree.data, 'base64'), await readFile(path.join(root, 'nested', 'hello.txt')))
  await writeFile(path.join(root, 'nested', 'second.txt'), 'Refresh fixture')
  assert.deepEqual((await request('refresh')).entries.map(entry => entry.name), ['hello.txt', 'second.txt'])
  bridge.activate('center')
  await assert.rejects(request('current'))
  assert.equal(await bridge.request({ senderFrame: mainFrame }, 'center', { operation: 'current' }), null)
  bridge.activate('products')
  assert.equal((await request('up')).path, root)
  pick = async () => ({ canceled: true, filePaths: [] })
  assert.equal(await request('pick'), null)
  assert.equal((await request('current')).path, root)
  authorized = false
  await assert.rejects(request('current'))
  authorized = true
  await request('revoke')
  assert.equal(await request('current'), null)
})

test('a saved project folder reuses the active grant and survives restart without granting access', async t => {
  const scratch = await mkdtemp(path.join(tmpdir(), 'tl-project-folder-'))
  t.after(() => rm(scratch, { recursive: true, force: true }))
  const rootA = path.join(scratch, 'project-a')
  const rootB = path.join(scratch, 'project-b')
  const canvasA = path.join(scratch, 'canvas-a.json')
  const canvasB = path.join(scratch, 'canvas-b.json')
  const otherCompany = path.join(scratch, 'other-company-canvas-a.json')
  await mkdir(path.join(rootA, 'nested'), { recursive: true })
  await mkdir(rootB)
  const win = { isFocused: () => true }
  let choice = [rootA], active = true, authority = true, modal
  const dialog = { async showOpenDialog(owner) {
    assert.equal(owner, win)
    if (modal) return modal
    return { canceled: choice.length === 0, filePaths: choice }
  } }
  const create = () => {
    const bridge = createLocalFiles({
      platform: { dialog }, win, localSender: event => event === win,
      authorize: async () => authority, scenes: [{ id: 'agent-center' }, { id: 'other' }],
    })
    bridge.activate('agent-center')
    return bridge
  }
  let bridge = create()
  const project = (operation, filename) =>
    bridge.projectFolder('agent-center', operation, filename, () => active, win, async () => authority)
  const file = (operation, id) => bridge.request(win, 'agent-center', id ? { operation, id } : { operation })
  assert.deepEqual(await project('pick', canvasA), { status: 'selected', name: 'project-a' })
  const root = await file('current')
  await file('enter', root.entries[0].id)
  assert.deepEqual(await project('open', canvasA), { status: 'opened', name: 'project-a' })
  assert.equal((await file('current')).path, rootA)
  assert.deepEqual(await project('read', otherCompany), { status: 'ready', name: null })
  choice = [rootB]
  assert.deepEqual(await project('pick', canvasB), { status: 'selected', name: 'project-b' })
  await assert.rejects(project('open', canvasA))
  await assert.rejects(project('pick', path.join(scratch, 'missing-directory', 'save.json')))
  assert.equal((await file('current')).path, rootB)
  choice = []
  assert.deepEqual(await project('pick', canvasB), { status: 'cancelled' })
  assert.equal((await file('current')).path, rootB)
  choice = [rootA]
  const picker = Promise.withResolvers()
  modal = picker.promise
  const stale = project('pick', canvasB)
  await new Promise(resolve => setImmediate(resolve))
  authority = false
  picker.resolve({ canceled: false, filePaths: choice })
  await assert.rejects(stale)
  authority = true
  modal = undefined
  assert.equal((await file('current')).path, rootB)
  assert.deepEqual(await project('read', canvasB), { status: 'ready', name: 'project-b' })
  active = false
  await assert.rejects(project('read', canvasA))
  active = true

  bridge = create()
  assert.equal(await file('current'), null)
  assert.deepEqual(await project('read', canvasA), { status: 'ready', name: 'project-a' })
  await assert.rejects(project('open', canvasA))
  await file('pick')
  assert.deepEqual(await project('open', canvasA), { status: 'opened', name: 'project-a' })
})


test('Workbench refocus revalidates the directory once for File and Preview', async t => {
  const scratch = await mkdtemp(path.join(tmpdir(), 'tl-local-refocus-'))
  t.after(() => rm(scratch, { recursive: true, force: true }))
  const directory = path.join(scratch, 'selected')
  await mkdir(directory)
  await writeFile(path.join(directory, 'hello.txt'), 'Synthetic preview')
  const bridge = createLocalFiles({
    platform: { dialog: { showOpenDialog: async () => ({ canceled: false, filePaths: [directory] }) } },
    win: { isFocused: () => true },
    authorize: async () => true,
    localSender: () => true,
    scenes: [{ id: 'products' }],
  })
  bridge.activate('products')

  class Element extends EventTarget {
    children = []
    classList = { add() {}, remove() {} }
    dataset = {}
    isConnected = true
    textContent = ''
    get childElementCount() { return this.children.length }
    append(...nodes) { this.children.push(...nodes) }
    prepend(node) { this.children.unshift(node) }
    replaceChildren(...nodes) { this.children = nodes }
    closest() { return null }
    setAttribute() {}
    remove() { this.isConnected = false }
    find(predicate) {
      if (predicate(this)) return this
      for (const child of this.children) {
        const match = child.find(predicate)
        if (match) return match
      }
    }
  }

  const operations = []
  const window = new EventTarget()
  const addListener = t.mock.method(window, 'addEventListener')
  const removeListener = t.mock.method(window, 'removeEventListener')
  let pending
  let waitForCurrent
  window.enterprisePanelRenderers = {}
  window.enterpriseWorkbench = {
    onWorkflowFolderChanged: () => () => {},
    localFiles(sceneId, request) {
      operations.push(request.operation)
      pending = (async () => {
        if (request.operation === 'current') await waitForCurrent
        return bridge.request({}, sceneId, request)
      })()
      return pending
    },
  }
  const source = await readFile(path.join(__dirname, '../enterprise-dsh/local-files-ui.js'), 'utf8')
  runInNewContext(source, { window, document: { createElement: () => new Element() }, setTimeout, clearTimeout })
  const mount = (hostPanelId, content) =>
    window.enterprisePanelRenderers['enterprise-local-files']({ sceneId: 'products', hostPanelId }, content)
  const focus = () => window.dispatchEvent(new Event('focus'))
  const settle = async () => { await pending.catch(() => {}); await new Promise(setImmediate) }
  const files = new Element()
  const preview = new Element()
  const disposeFiles = mount('files', files)
  let disposePreview = mount('preview', preview)
  await settle()
  assert.deepEqual(operations.splice(0), ['current'])
  const click = (root, predicate) => root.find(predicate).dispatchEvent(new Event('click'))
  const previewBody = () => preview.find(node => node.dataset.listView)
  const showsSelection = () => preview.find(node => node.textContent === 'Synthetic preview')
  click(files, node => node.textContent === '打开')
  await settle()
  click(files, node => node.className === 'tl-workflow-directory-row')
  await settle()
  assert.ok(showsSelection())
  assert.deepEqual(operations.splice(0), ['pick', 'preview'])
  const previewTitle = () => preview.find(node => node.className === 'tl-workflow-directory-path')
  assert.equal(previewTitle().textContent, 'hello.txt')
  assert.equal(previewTitle().title, path.join(directory, 'hello.txt'))
  const toggleActions = () => click(preview, node => node.textContent === '文件操作')
  const pathBar = () => preview.find(node => node.className === 'tl-workflow-directory-pathbar')
  assert.equal(pathBar().dataset.expanded, 'false')
  toggleActions()
  assert.equal(pathBar().dataset.expanded, 'true')

  focus()
  await settle()
  assert.deepEqual(operations.splice(0), ['current'])
  assert.ok(showsSelection())

  // An in-place edit can leave the folder's identity and modified time intact.
  await writeFile(path.join(directory, 'hello.txt'), 'Revised preview content')
  focus()
  await settle()
  await settle()
  assert.equal(showsSelection(), undefined)
  assert.equal(previewBody().dataset.listView, 'cards')
  assert.ok(!previewTitle().textContent.includes('hello.txt'))
  assert.equal(preview.find(node => node.textContent === '文件操作'), undefined)
  assert.deepEqual(operations.splice(0), ['current', 'refresh'])
  click(files, node => node.className === 'tl-workflow-directory-row')
  await settle()
  assert.equal(pathBar().dataset.expanded, 'false')
  assert.ok(preview.find(node => node.textContent === 'Revised preview content'))
  await rename(path.join(directory, 'hello.txt'), path.join(scratch, 'previous.txt'))
  await writeFile(path.join(directory, 'hello.txt'), 'Replacement')
  focus()
  await settle()
  await settle()
  assert.equal(preview.find(node => node.textContent === 'Revised preview content'), undefined)
  assert.deepEqual(operations.splice(0), ['preview', 'current', 'refresh'])
  click(files, node => node.className === 'tl-workflow-directory-row')
  await settle()
  assert.ok(preview.find(node => node.textContent === 'Replacement'))
  await rm(path.join(directory, 'hello.txt'))
  focus()
  await settle()
  await settle()
  assert.equal(preview.find(node => node.textContent === 'Replacement'), undefined)
  assert.ok(preview.find(node => node.textContent === '此目录没有可浏览的条目。'))
  assert.deepEqual(operations.splice(0), ['preview', 'current', 'refresh'])

  let releaseCurrent
  waitForCurrent = new Promise(resolve => { releaseCurrent = resolve })
  focus()
  disposeFiles()
  assert.equal(removeListener.mock.calls.length, 0)
  await rename(directory, path.join(scratch, 'former-directory'))
  await mkdir(directory)
  releaseCurrent()
  await settle()
  assert.deepEqual(operations.splice(0), ['current'])
  assert.equal(previewBody().dataset.listView, 'preview-empty')
  assert.equal(showsSelection(), undefined)

  await bridge.request({}, 'products', { operation: 'pick' })
  focus()
  await settle()
  assert.deepEqual(operations.splice(0), ['current'])
  assert.equal(previewBody().dataset.listView, 'cards')
  await rm(directory, { recursive: true })
  focus()
  await settle()
  assert.deepEqual(operations.splice(0), ['current'])
  assert.equal(previewBody().dataset.listView, 'preview-empty')

  disposePreview()
  assert.equal(addListener.mock.calls.filter(call => call.arguments[0] === 'focus').length, 1)
  assert.equal(removeListener.mock.calls.filter(call => call.arguments[0] === 'focus').length, 1)
  focus()
  assert.deepEqual(operations, [])
  disposePreview = mount('preview', new Element())
  await settle()
  focus()
  await settle()
  assert.deepEqual(operations, ['current', 'current'])
  disposePreview()
})

test('File header gives narrow tabs and the path their own space', async () => {
  const css = await readFile(path.join(__dirname, '../enterprise-dsh/local-files-ui.css'), 'utf8')
  const split = css.match(/@container \(max-width:230px\)\s*\{[^@]+?\n\}/)?.[0] || ''
  assert.match(split, /\.tl-workflow-file-header > \.pi-component-tabs\s*\{[^}]*grid-row:2;/)
  assert.match(split, /\.tl-workflow-file-head-actions\s*\{[^}]*grid-row:3;/)
  assert.match(css, /\.tl-workflow-file-head-actions:has\(\.enterprise-local-route\)\s*\{[^}]*flex-wrap:wrap;/)
  assert.match(css, /\.tl-workflow-file-path-badge\[tabindex="0"\]:focus\s*\{[^}]*overflow-x:auto;/)
})

test('File path follows the grant and resizing reveals the active tab without moving focus', async () => {
  class Element extends EventTarget {
    children = []
    classList = { add() {}, remove() {} }
    dataset = {}
    isConnected = true
    append(...nodes) { this.children.push(...nodes) }
    prepend(node) { this.children.unshift(node) }
    replaceChildren(...nodes) { this.children = nodes }
    closest(selector) { return selector === '.panel' ? panel : null }
    setAttribute() {}
    remove() { this.isConnected = false }
  }
  const panel = new Element()
  const header = new Element()
  const title = new Element()
  const bar = { clientWidth: 132, scrollLeft: 0 }
  const selected = { offsetParent: bar, offsetLeft: 136, offsetWidth: 54 }
  bar.querySelector = selector => selector === '[aria-selected="true"]' ? selected : null
  panel.querySelector = selector => selector === '.panel-header' ? header : null
  header.querySelector = selector => ({ '.panel-title': title, '.pi-component-tabs': bar })[selector]
  header.insertBefore = node => header.append(node)
  let resize
  class ResizeObserver {
    constructor(callback) { this.callback = callback }
    observe(target) { assert.equal(target, header); resize = this.callback }
    disconnect() { resize = undefined }
  }
  let grant = null
  const window = new EventTarget()
  window.enterprisePanelRenderers = {}
  window.enterpriseWorkbench = {
    onWorkflowFolderChanged: () => () => {},
    localFiles: async () => grant,
  }
  const source = await readFile(path.join(__dirname, '../enterprise-dsh/local-files-ui.js'), 'utf8')
  runInNewContext(source, { window, document: { createElement: () => new Element() }, ResizeObserver, setTimeout, clearTimeout })
  const mount = window.enterprisePanelRenderers['enterprise-local-files']
  const dispose = mount({ sceneId: 'products', hostPanelId: 'files' }, new Element())
  await new Promise(resolve => setImmediate(resolve))
  const badge = header.children[0].children[0]
  assert.equal(badge.tabIndex, -1)
  grant = { path: 'C:\\Synthetic\\商品文件', entries: [], canGoUp: true }
  window.dispatchEvent(new Event('focus'))
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(badge.tabIndex, 0)
  assert.equal(badge.title, grant.path)
  resize()
  assert.equal(bar.scrollLeft, 58)
  selected.offsetLeft = 10
  resize()
  assert.equal(bar.scrollLeft, 10)
  selected.offsetLeft = 40
  resize()
  assert.equal(bar.scrollLeft, 10)
  dispose()
  assert.equal(resize, undefined)
})
