'use strict'
const assert = require('node:assert/strict')
const { test } = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const { tmpdir } = require('node:os')
const { pathToFileURL } = require('node:url')
const { setTimeout: delay } = require('node:timers/promises')
const { createLocalFiles } = require('../enterprise-dsh/local-files.cjs')
const script = fs.readFileSync(require.resolve('../enterprise-dsh/local-files-ui.js'), 'utf8')
const dom = process.env.TRADELOOM_DOM_MODULE
const error = '此 PDF 文件无效或无法解析。'

async function wait(predicate, description) {
  for (let i = 0; i < 500; i++) {
    if (predicate()) return
    await delay(10)
  }
  assert.fail(description)
}

async function fixture(t, pickAgain) {
  const { JSDOM } = require(dom)
  const { window } = new JSDOM('', { runScripts: 'outside-only' })
  const { document } = window
  const dir = fs.mkdtempSync(path.join(tmpdir(), 'local-pdf-'))
  t.after(() => { window.close(); fs.rmSync(dir, { recursive: true, force: true }) })
  for (const name of ['A', 'B']) {
    fs.mkdirSync(path.join(dir, name))
    fs.writeFileSync(path.join(dir, name, 'same.pdf'), '%PDF-1.6\n' + name + '\n%%EOF\n')
  }
  fs.writeFileSync(path.join(dir, 'B', 'note.md'), 'current note')
  const scene = 'agent-center', sender = {}, calls = []
  let picked = false
  const host = createLocalFiles({
    platform: { dialog: { async showOpenDialog() {
      if (picked && pickAgain) return pickAgain(dir)
      picked = true
      return { canceled: false, filePaths: [dir] }
    } } },
    win: { isFocused: () => true }, authorize: async () => true,
    localSender: event => event === sender, scenes: [{ id: scene }],
  })
  host.activate(scene)
  let receive, hold, release
  window.enterprisePanelRenderers = {}
  window.enterpriseWorkbench = {
    onWorkflowFolderChanged: () => () => {},
    onWorkflowNodeFile(fn) { receive = fn },
    async localFiles(id, request) {
      assert(['current', 'pick', 'preview', 'enter', 'up', 'return-list', 'resume', 'refresh'].includes(request.operation))
      calls.push(request.operation)
      const result = await host.request(sender, id, request)
      if (hold && request.operation === 'preview') {
        const gate = hold
        hold = null
        release = gate.resolve
        await gate.promise
      }
      return structuredClone(result)
    },
  }
  window.eval(script)
  const q = selector => document.querySelector('[data-directory-view="preview"] ' + selector)
  const row = name => document.querySelector('.tl-workflow-directory-row[title="' + name + '"]')
  const button = name => [...document.querySelectorAll('button')].find(b =>
    b.textContent === name || b.getAttribute('aria-label') === name)
  const click = name => {
    const control = row(name) || button(name)
    assert(control && !control.disabled, name)
    control.click()
  }
  const idle = () => !document.querySelector('[data-directory-view="files"] .tl-workflow-directory-body').directoryBusy &&
    !document.querySelector('.tl-workflow-directory-row:disabled') && !button('选择文件夹')?.disabled
  const act = async name => {
    const count = calls.length
    click(name)
    await wait(() => calls.length > count && idle() && !q('.tl-workflow-directory-path[role="status"]'), name)
  }
  let dispose
  const mount = async () => {
    dispose = ['files', 'preview'].map(hostPanelId => {
      const pane = document.createElement('main')
      document.body.append(pane)
      return window.enterprisePanelRenderers['enterprise-local-files']({ sceneId: scene, hostPanelId }, pane)
    })
    await wait(idle, 'initial folder read')
  }
  const remount = async () => {
    dispose.forEach(fn => fn('scene-change'))
    document.body.replaceChildren()
    await mount()
  }
  await mount()
  await act('选择文件夹')
  return { window, dir, q, row, button, click, act, calls, remount,
    node: () => receive(scene, { id: 'canvas', revision: '1', index: 0, title: '交接附件' }),
    pause: () => { hold = Promise.withResolvers() }, pending: () => release, resume: () => release() }
}

test('late PDF bootstrap and late file read cannot displace a newer selection or a close', { skip: !dom }, async t => {
  const x = await fixture(t)
  const ready = Promise.withResolvers()
  let mounts = 0
  x.window.TradeLoomPdfPreviewReady = ready.promise
  await x.act('B')
  await x.act('same.pdf')
  assert(x.q('.tl-pdf-preview-host'))
  await x.act('note.md')
  ready.resolve({ mount() { mounts++ } })
  await delay(0)
  assert.equal(mounts, 0)
  assert.equal(x.q('pre').textContent, 'current note')
  x.pause()
  x.click('same.pdf')
  await wait(x.pending, 'held response')
  x.click('关闭预览')
  x.resume()
  await wait(() => !x.row('same.pdf').disabled, 'settled canceled read')
  assert.equal(mounts, 0)
  assert(!x.q('pre') && !x.q('.tl-pdf-preview-host'))
  x.window.TradeLoomPdfPreviewReady = Promise.resolve({})
  await x.act('same.pdf')
  assert.equal(x.q('.tl-pdf-preview-host').textContent, 'PDF 预览组件加载失败。')
})

test('a disconnected preview cannot start a delayed PDF viewer', { skip: !dom }, async t => {
  const x = await fixture(t)
  const ready = Promise.withResolvers()
  x.window.TradeLoomPdfPreviewReady = ready.promise
  await x.act('B')
  await x.act('same.pdf')
  let mounts = 0
  x.q('.tl-pdf-preview-host').closest('main').remove()
  ready.resolve({ mount() { mounts++ } })
  await delay(0)
  assert.equal(mounts, 0)
})

function canRender() {
  try { require.resolve('@napi-rs/canvas'); require.resolve('pdf-lib'); return true } catch { return false }
}

test('PDF link records file identity only, including after parser failure and manual recovery',
  { skip: !dom || !canRender() }, async t => {
    const x = await fixture(t)
    const { createCanvas, DOMMatrix, ImageData, Path2D } = require('@napi-rs/canvas')
    const { PDFDocument, rgb } = require('pdf-lib')
    const { window } = x
    const globals = { window, document: window.document, DOMMatrix, ImageData, Path2D }
    for (const [key, value] of Object.entries(globals)) {
      const old = Object.getOwnPropertyDescriptor(globalThis, key)
      t.after(() => old ? Object.defineProperty(globalThis, key, old) : delete globalThis[key])
      globalThis[key] = value
    }
    window.requestAnimationFrame = fn => setImmediate(fn, performance.now())
    window.cancelAnimationFrame = clearImmediate
    window.HTMLCanvasElement.prototype.getContext = function () {
      this.surface ||= createCanvas(this.width, this.height)
      return this.surface.getContext('2d')
    }
    const pdf = await PDFDocument.create()
    for (const color of [rgb(1, 0, 0), rgb(0, 0, 1)]) {
      pdf.addPage([40, 40]).drawRectangle({ width: 40, height: 40, color })
    }
    fs.writeFileSync(path.join(x.dir, 'B', 'ok.pdf'), await pdf.save({ useObjectStreams: false }))
    const modulePath = require.resolve('../stage5-source06/asar/renderer/source-shell/replica-ui/pdf-preview-runtime.mjs')
    const { mountPdfPreview } = await import(pathToFileURL(modulePath).href)
    window.TradeLoomPdfPreviewReady = Promise.resolve({ mount: mountPdfPreview })
    const status = () => x.q('.tl-pdf-preview-status')?.textContent
    const failed = () => wait(() => status() === error, 'real PDF parse error')
    const caption = () => x.q('.tl-node-file span').textContent
    for (const folder of ['A', 'B']) {
      await x.act(folder)
      assert(!status())
      await x.act('same.pdf')
      await failed()
      assert.equal(x.q('.tl-workflow-directory-path').title, path.join(x.dir, folder, 'same.pdf'))
      assert.equal(x.row('same.pdf').getAttribute('aria-current'), 'true')
      if (folder === 'A') await x.act('上一级')
    }
    x.node()
    await x.act('关联此文件')
    await failed()
    assert(x.button('解除关联'))
    const failedLink = caption()
    const old = x.q('.tl-pdf-preview-host')
    await x.act('刷新')
    await failed()
    assert(!old.isConnected)
    assert.equal(caption(), failedLink)
    await x.remount()
    assert.equal(x.calls.at(-1), 'return-list')
    assert(!status() && !x.button('解除关联'))
    await x.act('继续上次预览')
    assert.equal(x.calls.at(-1), 'resume')
    await failed()
    assert.equal(x.q('.tl-workflow-directory-path').title, path.join(x.dir, 'B', 'same.pdf'))
    const replaced = path.join(x.dir, 'B', 'same.pdf')
    fs.writeFileSync(replaced + '.new', '%PDF-1.6\nC\n%%EOF\n')
    fs.renameSync(replaced + '.new', replaced)
    await x.remount()
    assert.equal(x.calls.at(-1), 'return-list')
    assert(!x.button('继续上次预览') && !status())
    await x.act('ok.pdf')
    x.node()
    await x.act('关联此文件')
    for (const page of [1, 2]) {
      if (page === 2) x.click('下一页')
      await wait(() => status() === '第 ' + page + ' 页 / 共 2 页', 'render page ' + page)
      const pixel = x.q('canvas').getContext('2d').getImageData(10, 10, 1, 1).data
      assert.deepEqual([...pixel], page === 1 ? [255, 0, 0, 255] : [0, 0, 255, 255])
      assert.equal(caption(), failedLink)
    }
    x.click('关闭预览')
    assert(!status() && !x.q('canvas'))
    await x.remount()
    assert.equal(x.calls.at(-1), 'current')
    assert(!x.button('继续上次预览'))
    assert.equal(failedLink, '仅关联文件版本 · 内容需核验 · 交接附件')
  })

test('cancelled picker without a focus event rechecks the open PDF before retaining its link',
  { skip: !dom }, async t => {
    let replace = false
    const x = await fixture(t, dir => {
      if (replace) {
        const file = path.join(dir, 'A', 'same.pdf')
        fs.writeFileSync(file + '.new', '%PDF-1.6\nX\n%%EOF\n')
        fs.renameSync(file + '.new', file)
      }
      return { canceled: true, filePaths: [] }
    })
    await x.act('A')
    await x.act('same.pdf')
    x.node()
    await x.act('关联此文件')
    const old = x.q('.tl-pdf-preview-host')
    assert(old && x.button('解除关联'))
    await x.act('打开')
    assert.equal(x.q('.tl-pdf-preview-host'), old)
    assert(x.button('解除关联'))
    replace = true
    const start = x.calls.length
    await x.act('打开')
    assert(!old.isConnected, 'replaced PDF stayed mounted after picker cancellation')
    assert(!x.q('.tl-pdf-preview-host') && !x.button('解除关联'))
    assert(!x.row('same.pdf').querySelector('.tl-file-node-hint'))
    assert.deepEqual(x.calls.slice(start), ['pick', 'current', 'refresh'])
    assert.match(x.q('.tl-workflow-directory-status').textContent, /已变更或移除/)
    await x.remount()
    assert.equal(x.calls.at(-1), 'current')
    assert(!x.button('继续上次预览'))
    await x.act('same.pdf')
    x.node()
    assert(x.button('关联此文件') && !x.button('解除关联'))
  })
