const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { mkdtemp, rm } = require('node:fs/promises')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { pathToFileURL } = require('node:url')
const { createMemoryWindow } = require('../enterprise-dsh/workbench-memory-window.cjs')

test('memory IPC is bound to the local child, owner authorization and the active scene', async t => {
  const root = await mkdtemp(path.join(tmpdir(), 'tl-memory-window-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  let child
  let scene = { id: 'products', name: '商品' }
  let authorized = true
  const parent = {}
  class TestWindow extends EventEmitter {
    constructor(options) {
      super()
      child = this
      assert.equal(options.parent, parent)
      assert.equal(options.webPreferences.sandbox, true)
      this.webContents = new EventEmitter()
      this.webContents.setWindowOpenHandler = handler => assert.deepEqual(handler(), { action: 'deny' })
      this.webContents.ipc = new Map()
      this.webContents.ipc.handle = this.webContents.ipc.set.bind(this.webContents.ipc)
    }
    async loadFile(file) { this.webContents.mainFrame = { url: pathToFileURL(file).href } }
    show() { this.shown = true }
    focus() {}
    isDestroyed() { return this.destroyed === true }
    destroy() {
      this.destroyed = true
      this.emit('closed')
    }
    invoke(action, ...args) {
      return this.webContents.ipc.get('workbench-memory:' + action)(
        { senderFrame: this.webContents.mainFrame }, ...args,
      )
    }
  }
  const memory = createMemoryWindow({
    BrowserWindow: TestWindow, parent, currentScene: () => scene, colorScheme: () => 'light',
    resolveScope: async signal => authorized
      ? { profileRoot: root, identity: 'owner', verify: async () => authorized && !signal.aborted }
      : null,
  })
  t.after(() => memory.close())

  assert.equal(await memory.open(), true)
  assert.ok(child.shown)
  const valid = await child.invoke('read')
  assert.equal(valid.colorScheme, 'light')
  assert.equal(valid.snapshot.scene.title, '商品')
  const { snapshot } = await child.invoke('update', valid.snapshot.revision, {
    type: 'save-handoff', previous: '已核对商品',
  })
  assert.equal(snapshot.scene.handoff.previous, '已核对商品')
  assert.equal(snapshot.scene.title, '商品')

  const foreign = child.webContents.ipc.get('workbench-memory:update')
  assert.equal(await foreign({ senderFrame: { url: child.webContents.mainFrame.url } }, snapshot.revision,
    { type: 'set-rules', text: '拒绝' }), null)
  const oldChild = child
  memory.close()
  assert.ok(oldChild.isDestroyed())
  assert.equal(await oldChild.invoke('read'), null)

  assert.equal(await memory.open(), true)
  assert.equal((await child.invoke('read')).snapshot.scene.handoff.previous, '已核对商品')
  scene = { id: 'runs', name: '运行' }
  assert.equal(await child.invoke('read'), null)
  memory.close()
  assert.equal(await memory.open(), true)
  assert.equal((await child.invoke('read')).snapshot.scene.handoff.previous, '')
  authorized = false
  assert.equal(await child.invoke('read'), null)
  assert.ok(child.isDestroyed())
  assert.equal(await memory.open(), false)
})
