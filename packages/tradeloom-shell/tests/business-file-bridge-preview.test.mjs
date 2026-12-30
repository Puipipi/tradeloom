import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'

const source = readFileSync(new URL('../../../apps/tradeloom-launcher/stage5-source06/asar/renderer/source-shell/replica-ui/business-file-bridge.js', import.meta.url), 'utf8')
const origin = 'https://fixture.invalid'
const ready = { type: 'tradeloom:preview-ready' }
const request = { type: 'tradeloom:file-request-selection' }
const A = { type: 'tradeloom:file-selection', kind: 'artifact', id: 'alpha', previewMime: 'text/markdown' }
const B = { type: 'tradeloom:file-selection', kind: 'source', id: 'bravo' }

function setup(t) {
  const window = { setTimeout, clearTimeout }
  runInNewContext(source, { window, URL })
  const panels = ['files', 'preview'].map(id => ({ type: 'business-iframe', path: '/artifacts#' + id, id }))
  const frames = panels.map(({ id, path }) => ({
    tagName: 'IFRAME', isConnected: true, src: origin + '/business' + path,
    dataset: { tradeloomPanelId: id }, contentWindow: receiver(),
  }))
  function receiver() {
    return {
      sent: [],
      postMessage(payload, target) {
        assert.equal(target, origin)
        this.sent.push({ ...payload })
      },
    }
  }
  const bridge = window.TradeLoomBusinessFileBridge.create({
    scene: { id: 'sample', panels }, origin, getFrames: () => frames,
  })
  t.after(() => bridge.dispose())
  const [files, preview] = frames
  const deliver = (frame, data) => bridge({ origin, source: frame.contentWindow, data })
  return { bridge, files, preview, deliver, receiver }
}

for (const selection of [A, B]) {
  test('preview-ready plus its paired request restores ' + selection.kind + ' once, preserving later requests', t => {
    const { files, preview, deliver } = setup(t)
    preview.isConnected = false
    assert.ok(deliver(files, selection))
    preview.isConnected = true
    assert.ok(deliver(preview, ready))
    assert.deepEqual(preview.contentWindow.sent, [selection])
    assert.ok(deliver(preview, request))
    assert.deepEqual(preview.contentWindow.sent, [selection])
    assert.ok(deliver(preview, request))
    assert.deepEqual(preview.contentWindow.sent, [selection, selection])
    assert.ok(deliver(preview, ready))
    assert.ok(deliver(preview, request))
    assert.deepEqual(preview.contentWindow.sent, [selection, selection, selection])
  })
}

test('no selection still asks the files pane, and a different receiver can request a restore', t => {
  const { files, preview, deliver, receiver } = setup(t)
  deliver(preview, ready)
  deliver(preview, request)
  assert.deepEqual(files.contentWindow.sent, [request])
  deliver(files, A)
  deliver(preview, ready)
  preview.contentWindow = receiver()
  deliver(preview, request)
  assert.deepEqual(preview.contentWindow.sent, [A])
})

test('direct A → B → A, repeat and explicit request survive an older ready, stale focus is rejected', t => {
  const { bridge, files, preview, deliver } = setup(t)
  deliver(files, A)
  deliver(preview, ready)
  const results = []
  assert.ok(bridge.requestFileFocus('artifact', A.id, result => results.push(result.ok)))
  const { nonce } = files.contentWindow.sent.at(-1)
  deliver(files, B)
  deliver(files, A)
  deliver(files, A)
  assert.equal(deliver(files, { type: 'tradeloom:file-focus-result', kind: 'artifact', id: A.id, nonce, found: true }), false)
  assert.deepEqual(results, [false])
  deliver(preview, request)
  assert.deepEqual(preview.contentWindow.sent, [A, A, B, A, A, A])
})

test('failed ready delivery does not swallow the recovery request', t => {
  const { files, preview, deliver } = setup(t)
  deliver(files, B)
  const target = preview.contentWindow
  const send = target.postMessage
  target.postMessage = () => { throw new Error('synthetic transient') }
  deliver(preview, ready)
  target.postMessage = send
  deliver(preview, request)
  assert.deepEqual(target.sent, [B, B])
})
