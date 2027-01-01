import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { describe, test } from 'node:test'
import { setImmediate as settle } from 'node:timers/promises'
import { pathToFileURL } from 'node:url'

const script = name => readFileSync(new URL('../../../workbench/static/workbench/' + name, import.meta.url), 'utf8')
const origin = 'https://fixture.invalid'
const first = { id: 'one', display_name: 'One.xlsx' }
const older = { id: 'two', display_name: 'Two.xlsx' }
const output = { kind: 'artifact', id: 'result', name: 'Result.md', preview_url: '/show', download_url: '/download' }
const page = (sources, next_offset = null) => ({ ok: true, json: async () => ({ sources, next_offset }) })

async function fixture(t, mode = 'preview', embedded = true) {
  const { JSDOM } = await import(pathToFileURL(process.env.TRADELOOM_DOM_MODULE).href)
  const dom = new JSDOM('<main></main>', { url: origin + '/', runScripts: 'outside-only' })
  const top = dom.window
  t.after(() => top.close())
  const frame = top.document.createElement('iframe')
  frame.src = origin + '/business/artifacts#' + mode
  if (embedded) top.document.body.append(frame)
  const w = embedded ? frame.contentWindow : top
  const doc = w.document
  doc.open()
  doc.write('<div data-testid="intake-workbench" data-sources-url="/sources" data-source-download-url="/raw/__SOURCE__"></div>' +
    '<script type="application/json" id="file-browser-rows">' + JSON.stringify([output]) + '</script>' +
    '<section data-file-browser data-browser-mode="' + mode + '"><button data-file-refresh></button><div data-file-list-pane><div data-file-list></div></div>' +
    '<section data-file-preview-pane><div data-file-preview-heading><b data-file-preview-name></b><p data-file-preview-status></p></div>' +
    '<a data-file-download hidden></a><div data-file-source-preview></div><div data-file-preview-metadata></div>' +
    '<details data-file-technical-details><div data-file-technical-content></div></details><iframe data-artifact-inline-preview></iframe>' +
    '<div data-file-image-viewer><div data-file-image-strip></div><img data-file-image></div>' +
    '<div data-file-preview-empty><h3></h3><p></p></div></section></section>')
  doc.close()
  doc.documentElement.dataset.businessEmbed = String(embedded)
  const element = suffix => doc.querySelector('[data-file-' + suffix + ']')
  const requests = [], opened = [], sent = []
  top.postMessage = data => sent.push(data)
  w.fetch = (url, options) => {
    const offset = Number(new URL(url).searchParams.get('offset'))
    if (!offset) return Promise.resolve(page([first], 100))
    // Release even canceled work to exercise transports and body readers that complete late.
    let resolve, reject
    const response = new Promise((ok, fail) => { resolve = ok; reject = fail })
    requests.push({ resolve, reject, offset, signal: options.signal })
    return response
  }
  const post = data => w.dispatchEvent(new w.MessageEvent('message', { source: top, origin, data }))
  const select = (id, kind = 'source') => post({ type: 'tradeloom:file-selection', id, kind })
  w.addEventListener('tradeloom:file-selection', e => opened.push(e.detail.id))
  w.eval(script('business-url.js'))
  w.eval(script('artifact-browser.js'))
  await settle()
  return { w, doc, element, requests, opened, sent, post, select, name: () => element('preview-name').textContent }
}

describe('business file preview with deferred pages', { skip: !process.env.TRADELOOM_DOM_MODULE }, () => {
  for (const result of ['success', 'failure']) {
    test('a newer artifact survives a late source ' + result, async t => {
      const f = await fixture(t)
      f.select(older.id)
      f.select(output.id, output.kind)
      const pending = f.requests[0]
      if (result === 'success') pending.resolve(page([older], 200))
      else pending.reject(new Error('stale failure'))
      await settle()
      assert.equal(f.name(), output.name)
      assert.equal(f.element('preview-status').textContent, '交付文件预览')
      assert.equal(f.element('preview-empty').hidden, true)
      assert.equal(f.element('download').pathname, '/business/download')
      assert.equal(f.doc.querySelector('iframe').getAttribute('src'), '/business/show')
      assert.deepEqual(f.opened, [])
      assert.equal(pending.signal.aborted, true)
      f.select(older.id)
      assert.deepEqual(f.requests.map(r => r.offset), [100, 100])
      f.requests[1].resolve(page([older]))
      await settle()
      assert.deepEqual(f.opened, [older.id])
    })
  }

  test('A → B → A accepts only the latest lookup, even with a late first response body', async t => {
    const f = await fixture(t)
    f.select(older.id)
    let releaseBody
    f.requests[0].resolve({ ok: true, json: () => new Promise(resolve => { releaseBody = resolve }) })
    await settle()
    f.select(first.id)
    f.select(older.id)
    f.requests[1].resolve(page([older]))
    await settle()
    releaseBody({ sources: [{ ...older, display_name: 'Obsolete.xlsx' }], next_offset: null })
    await settle()
    assert.equal(f.name(), older.display_name)
    assert.deepEqual(f.opened, [first.id, older.id])
    f.select(older.id)
    assert.equal(f.name(), older.display_name)
    assert.deepEqual(f.opened, [first.id, older.id, older.id])
  })

  test('repeat during lookup shares pending work, later deliberate selection still opens', async t => {
    const f = await fixture(t)
    f.select(older.id)
    f.select(older.id)
    assert.equal(f.requests.length, 1)
    f.requests[0].resolve(page([older]))
    await settle()
    assert.deepEqual(f.opened, [older.id])
    f.select(older.id)
    assert.deepEqual(f.opened, [older.id, older.id])
  })

  test('a current error clears the previous download and allows retry', async t => {
    const f = await fixture(t)
    f.select(output.id, output.kind)
    f.select(older.id)
    assert.equal(f.element('download').hidden, true)
    assert.equal(f.doc.querySelector('iframe').hasAttribute('src'), false)
    f.requests[0].reject(new Error('synthetic load error'))
    await settle()
    assert.match(f.element('preview-empty').textContent, /synthetic load error/)
    assert.equal(f.element('preview-empty').hidden, false)
    f.select(older.id)
    f.requests[1].resolve(page([older]))
    await settle()
    assert.equal(f.element('download').pathname, '/business/raw/two')
    assert.deepEqual(f.opened, [older.id])
  })

  test('a missing artifact in an older preview frame still supersedes a pending source', async t => {
    const f = await fixture(t)
    f.select(older.id)
    f.select('missing', output.kind)
    f.requests[0].resolve(page([older]))
    await settle()
    assert.deepEqual(f.opened, [])
    assert.match(f.element('preview-empty').textContent, /交付版本/)
    assert.equal(f.element('download').hidden, true)
  })

  test('cooperative abort while switching to a known source does not surface as an error', async t => {
    const f = await fixture(t)
    f.select(older.id)
    const job = f.requests[0]
    assert.ok(job.signal)
    job.signal.addEventListener('abort', () => job.reject(job.signal.reason), { once: true })
    f.select(first.id)
    await settle()
    assert.equal(job.signal.aborted, true)
    assert.deepEqual(f.opened, [first.id])
    assert.equal(f.name(), first.display_name)
    assert.equal(f.element('download').pathname, '/business/raw/one')
    assert.doesNotMatch(f.element('preview-status').textContent, /abort/i)
  })

  for (const action of ['pagehide', 'mode', 'hidden', 'disconnect', 'refresh']) {
    test(action + ' discards an obsolete page before it can open a source or fetch again', async t => {
      const f = await fixture(t)
      f.select(older.id)
      if (action === 'pagehide') f.w.dispatchEvent(new f.w.Event('pagehide'))
      if (action === 'mode') {
        f.w.history.replaceState(null, '', '#files')
        f.w.dispatchEvent(new f.w.Event('hashchange'))
      }
      if (action === 'disconnect') f.element('browser').remove()
      if (action === 'hidden') f.element('preview-pane').hidden = true
      if (action === 'refresh') f.element('refresh').click()
      await settle()
      f.requests[0].resolve(page([], 200))
      await settle()
      assert.deepEqual(f.requests.map(r => r.offset), [100])
      assert.deepEqual(f.opened, [])
    })
  }

  test('an active lookup can advance through multiple pages and surface a missing file', async t => {
    const f = await fixture(t)
    f.select(older.id)
    f.requests[0].resolve(page([], 200))
    await settle()
    assert.equal(f.requests[1].offset, 200)
    f.requests[1].resolve(page([]))
    await settle()
    assert.deepEqual(f.opened, [])
    assert.match(f.element('preview-status').textContent, /来源资料不在当前可载入范围内/)
  })

  test('a file-list focus can still resolve a later page without opening a preview', async t => {
    const f = await fixture(t, 'files')
    f.post({ type: 'tradeloom:file-focus', kind: 'source', id: older.id, nonce: 'fixture' })
    f.requests[0].resolve(page([older]))
    await settle()
    assert.equal(f.doc.activeElement.dataset.fileId, older.id)
    assert.equal(f.sent.at(-1).found, true)
    assert.deepEqual(f.opened, [])
  })

  test('standalone combined view ignores parent selections and still handles local row clicks', async t => {
    const f = await fixture(t, 'files', false)
    f.select(older.id)
    assert.equal(f.requests.length, 0)
    f.doc.querySelector('[data-file-id="one"]').click()
    assert.deepEqual(f.opened, [first.id])
    assert.equal(f.sent.length, 0)
  })

  test('an explicit files-pane export still performs its independent source lookup', async t => {
    const f = await fixture(t, 'files')
    f.post({ type: 'tradeloom:file-export-request', kind: 'source', id: older.id, nonce: 'export' })
    assert.equal(f.requests[0].signal, undefined)
    const blob = new f.w.Blob(['abc'])
    f.w.fetch = async () => ({ ok: true, headers: { get: () => '' }, blob: async () => blob })
    f.requests[0].resolve(page([{ ...older, byte_size: 3 }]))
    await settle()
    assert.equal(f.sent.at(-1).type, 'tradeloom:file-export-response')
    assert.equal(f.sent.at(-1).name, older.display_name)
    assert.equal(f.sent.at(-1).blob.size, 3)
    assert.deepEqual(f.opened, [])
  })
})
