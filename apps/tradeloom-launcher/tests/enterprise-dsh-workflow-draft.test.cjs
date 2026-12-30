'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { runInNewContext } = require('node:vm')

const read = file => readFileSync(join(__dirname, '../enterprise-dsh', file), 'utf8')
const host = read('host.cjs')
const channel = 'enterprise-dsh:prepare-workflow-leave'
const section = (a, b) => host.slice(host.indexOf(a), host.indexOf(b, host.indexOf(a)))
const guard = section('const canvasQuery = ', 'const erpNextStatusPath =')
  + section("  contents.ipc.handle('" + channel + "'", "  contents.ipc.handle('enterprise-dsh:workflow-refresh'")

function setup(popup) {
  const base = 'https://fixture.invalid'
  const route = '/enterprise/workbench/panes/workflow-canvas/'
  const query = '?canvas=00000000-0000-0000-0000-000000000001'
  const workflowPanel = 'agent-center/business-main'
  const url = base + route + query + (popup ? '&node=0&revision=1' : '')
  const title = { value: 'Saved', defaultValue: 'Saved' }
  const description = { value: 'Saved note', defaultValue: 'Saved note' }
  const button = { disabled: false }
  const form = {
    elements: { node_title: title, description }, querySelector: () => button,
    addEventListener(type, fn) { assert.equal(type, 'input'); this.input = fn },
  }
  const editor = { open: !popup, querySelector: name => name === 'form' ? form : null }
  const canvas = { querySelector: () => editor, getAttribute: () => null }
  // The popup also has .workbench-workflow .tl-wf, but is not an open dialog.
  const document = { querySelector(name) {
    if (name === '.workbench-workflow .tl-wf') return popup ? editor : canvas
    if (name === '.workflow-node-window .workbench-node-editor' && popup) return editor
  } }
  const guest = {
    mainFrame: {}, getURL: () => url, isDestroyed: () => false,
    executeJavaScript: async code => runInNewContext(code, { document, location: { href: url } }),
  }
  const panel = { surfaceGeneration: 12, ready: true, view: { webContents: guest } }
  if (popup) {
    panel.nodeEditor = { webContents: guest, isDestroyed: () => false }
    panel.nodeEditorURL = url
  }
  let invoke, bridge, prompts = 0
  const sender = {}
  const context = {
    base, workflowPanel, workflowScene: 'agent-center', activeScene: 'agent-center', workflowWindow: null,
    originalPaneRoutes: { workflowCanvas: route }, projection: { routes: new Map([[workflowPanel, route]]) },
    panels: new Map([[workflowPanel, panel]]), contents: { executeJavaScript: async () => true, ipc: { handle(key, fn) { assert.equal(key, channel); invoke = fn } } },
    stillCurrent: () => true, localSender: event => event === sender, accountVisible: false, policyPaused: false,
    lifecycle: new AbortController(), setTimeout, clearTimeout, win: {}, response: 0,
    require: name => {
      assert.equal(name, 'electron')
      return { dialog: { async showMessageBox(parent, options) {
        prompts++
        assert.equal(options.cancelId, 0)
        assert.equal(options.defaultId, 0)
        assert(!JSON.stringify(options).includes('Draft'))
        context.duringPrompt?.()
        return { response: context.response }
      } } }
    },
  }
  runInNewContext(guard, context)
  runInNewContext(read('preload.cjs'), { require: () => ({
    contextBridge: { exposeInMainWorld(key, api) { bridge = api } },
    ipcRenderer: { on() {}, invoke(key, ...args) {
      assert.equal(key, channel)
      assert.deepEqual(args, [])
      return invoke(sender)
    } },
  }) })
  return { context, panel, title, description, form, button, guest, invoke, get prompts() { return prompts },
    leave: () => bridge.prepareWorkflowLeave() }
}

for (const popup of [true, false]) {
  const label = popup ? 'native node window' : 'selected inline dialog'
  test(label + ' allows clean and reverted input, protects edits until explicit discard', async () => {
    const s = setup(popup)
    assert.equal(await s.leave(), 'ok')
    s.description.value = 'Draft'
    assert.equal(await s.leave(), 'cancel')
    assert.equal(s.description.value, 'Draft')
    s.description.value = s.description.defaultValue
    assert.equal(await s.leave(), 'ok')
    assert.equal(s.prompts, 1)
    s.title.value = 'Draft'
    s.button.disabled = true
    assert.equal(await s.leave(), 'pending')
    s.button.disabled = false
    s.context.response = 1
    assert.equal(await s.leave(), 'ok')
    assert.equal(Boolean(s.panel.discardInlineOnLeave), !popup)
    assert.equal(s.prompts, 2)
  })

  test(label + ' rejects late decisions after user input or generation change', async () => {
    const s = setup(popup)
    s.title.value = 'Draft'
    s.context.response = 1
    s.context.duringPrompt = () => { s.title.value += ' again'; s.form.input() }
    assert.equal(await s.leave(), 'cancel')
    s.context.duringPrompt = () => { s.panel.surfaceGeneration++ }
    assert.equal(await s.leave(), 'cancel')
    assert(!s.panel.discardInlineOnLeave)
  })
}

test('unrelated documents skip the editor probe and invalid callers cannot invoke it', async () => {
  const s = setup(false)
  let probes = 0
  s.guest.executeJavaScript = async () => { probes++; throw Error('unexpected probe') }
  assert.equal(await s.invoke({}), 'cancel')
  s.context.policyPaused = true
  assert.equal(await s.leave(), 'cancel')
  s.context.policyPaused = false
  s.guest.getURL = () => s.context.base + '/enterprise/canvas/'
  assert.equal(await s.leave(), 'ok')
  assert.equal(probes, 0)
  assert.equal(s.prompts, 0)
})
test('forced removal during the prompt neither revives nor approves a replacement', async () => {
  const s = setup(true)
  s.description.value = 'Draft'
  s.context.response = 1
  s.context.duringPrompt = () => {
    s.context.lifecycle.abort()
    s.context.panels.clear()
    s.context.stillCurrent = () => false
  }
  assert.equal(await s.leave(), 'cancel')
  assert.equal(s.context.panels.size, 0)
  assert.equal(s.prompts, 1)
})

test('guest failure or a changed main frame cannot discard input', async () => {
  const s = setup(false)
  s.title.value = 'Draft'
  s.context.response = 1
  s.context.duringPrompt = () => { s.guest.mainFrame = {} }
  assert.equal(await s.leave(), 'cancel')
  s.guest.executeJavaScript = async () => { throw Error('guest unavailable') }
  assert.equal(await s.leave(), 'unavailable')
  assert(!s.panel.discardInlineOnLeave)
})

for (const popup of [true, false]) {
  const label = popup ? 'popup' : 'inline'
  test(label + ' drops a superseded probe, then checks the current draft before prompting', async () => {
    const s = setup(popup)
    s.title.value = 'Draft'
    s.context.response = 1
    s.context.contents.executeJavaScript = async () => false
    assert.equal(await s.leave(), 'superseded')
    assert.equal(s.prompts, 0)
    assert(!s.panel.discardInlineOnLeave)
    s.context.contents.executeJavaScript = async () => true
    s.context.duringPrompt = () => { s.title.value = 'Later'; s.form.input() }
    assert.equal(await s.leave(), 'cancel')
    assert.equal(s.prompts, 1)
    assert(!s.panel.discardInlineOnLeave)
  })

  test(label + ' keeps the same inspection deadline for a stalled shell and never prompts on late completion', async () => {
    const s = setup(popup)
    s.description.value = 'Draft'
    let expire, release
    s.context.setTimeout = (fn, ms) => { assert.equal(ms, 2000); expire = fn }
    s.context.contents.executeJavaScript = () => new Promise(resolve => { release = resolve })
    const result = s.leave()
    await new Promise(resolve => setImmediate(resolve))
    expire()
    assert.equal(await result, 'unavailable')
    release(true)
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(s.prompts, 0)
    assert(!s.panel.discardInlineOnLeave)
  })
}
