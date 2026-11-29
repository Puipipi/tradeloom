const assert = require('node:assert/strict')
const { mkdtemp, mkdir, readFile, rm, writeFile } = require('node:fs/promises')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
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
