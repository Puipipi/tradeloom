import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { describe, test } from 'node:test'
import { setImmediate as turn } from 'node:timers/promises'
import { pathToFileURL } from 'node:url'

const read = path => readFileSync(new URL('../../../workbench/' + path, import.meta.url), 'utf8')
const origin = 'https://fixture.invalid'
const json = (data, status = 200) => ({ ok: status === 200, status, headers: { get: () => 'application/json' }, json: async () => data })
const settle = async () => { for (let i = 0; i < 5; i++) await turn() }

// Keep the non-enterprise branches of the actual paired templates.
function markup() {
  const template = name => read('templates/workbench/' + name + '.html')
  const html = template('artifacts')
    .replace('{% include "workbench/intake_sources.html" %}', template('intake_sources'))
    .replace('{% include "workbench/file_browser.html" %}', template('file_browser'))
    .replace(/\{\{ file_browser_rows[^}]*\}\}/, '<script type="application/json" id="file-browser-rows">' +
      '[{"id":"result","kind":"artifact","name":"Result.md","download_url":"/raw/result","preview_url":"/result"}]</script>')
    .replace(/\{% business_path '([^']+)' %\}/g, '$1')
  let enabled = true, body = ''
  const stack = []
  for (const part of html.split(/(\{%[^%]+%\})/g)) {
    if (part.startsWith('{% if ')) { stack.push(enabled); enabled = enabled && part.startsWith('{% if not ') }
    else if (part === '{% else %}') enabled = stack.at(-1) && !enabled
    else if (part === '{% endif %}') enabled = stack.pop()
    else if (enabled && !part.startsWith('{%')) body += part.replace(/\{\{[^}]+\}\}/g, '')
  }
  return body
}

async function fixture(t, local = false) {
  const { JSDOM } = await import(pathToFileURL(process.env.TRADELOOM_DOM_MODULE).href)
  const { window: top } = new JSDOM('<main/>', { url: origin + '/business/artifacts#files', runScripts: 'outside-only' })
  t.after(() => top.close())
  const frame = top.document.createElement('iframe')
  frame.src = origin + '/business/artifacts#preview'
  if (!local) top.document.body.append(frame)
  const w = local ? top : frame.contentWindow, doc = w.document, q = s => doc.querySelector(s)
  doc.open()
  doc.write(markup())
  doc.close()
  doc.documentElement.dataset.businessEmbed = 'true'
  const pages = [], posts = [], reads = [], phases = [], errors = []
  const held = new Map()
  const hold = key => { const gate = Promise.withResolvers(); held.set(key, gate); return gate }
  const sources = Array.from({ length: 201 }, (_, i) => ({
    id: 's' + (i + 1), display_name: 'Book' + (i + 1) + '.xlsx', byte_size: 90, snapshots: [],
  }))
  w.fetch = async (address, options) => {
    const url = new URL(address, w.location.href)
    assert.equal(url.origin, origin)
    const path = url.pathname.replace('/business-api/intake/', '')
    if (path === 'sources') {
      const start = Number(url.searchParams.get('offset'))
      pages.push(start)
      const next = start + 100
      return json({ sources: sources.slice(start, next), next_offset: next < sources.length ? next : null })
    }
    if (['narratives', 'candidates'].includes(path)) return json({ narratives: [], candidates: [] })
    if (path.startsWith('sources/')) {
      assert.equal(options.method, 'POST')
      const id = path.split('/')[1]
      posts.push(id)
      return held.get('post:' + id)?.promise ?? json({ preview: { id } })
    }
    if (path.startsWith('previews/')) {
      const id = path.split('/')[1], row = url.searchParams.get('row_start')
      reads.push([id, row])
      if (row === null) return json({ sheets: [{ sheet_index: 1, title: 'Sheet' }], images: [] })
      return held.get('grid:' + id)?.promise ?? grid(id, row)
    }
    throw Error('Unexpected synthetic request')
  }
  w.addEventListener('error', e => errors.push(e.message))
  w.addEventListener('tradeloom:source-preview-state', e => phases.push([e.detail.sourceId, e.detail.phase]))
  for (const name of ['business-url', 'intake', 'artifact-browser']) w.eval(read('static/workbench/' + name + '.js'))
  await settle()
  t.after(() => assert.deepEqual(errors, []))
  const select = (id, kind = 'source') => w.dispatchEvent(new w.MessageEvent('message', {
    source: top, origin, data: { type: 'tradeloom:file-selection', kind, id },
  }))
  return { w, q, select, hold, pages, posts, reads, phases }
}

function grid(id, row) {
  return json({ preview: { status: 'ready', cell_count: 1 }, window: { sheet_index: 1 },
    rows: [[{ coordinate: 'A' + row, normalized_value: id }]], images: [] })
}

describe('workbook file selection reaches the intake grid', { skip: !process.env.TRADELOOM_DOM_MODULE }, () => {
  test('later pages, earlier choices and a different cell window preserve one active selection', async t => {
    const f = await fixture(t)
    for (const id of ['s100', 's101', 's201', 's101', 's1']) {
      f.select(id)
      await settle()
      assert.equal(f.q('[data-file-kind="source"][aria-current="true"]').dataset.fileId, id)
      assert.equal(f.q('[data-file-download]').getAttribute('href'), '/business-api/intake/sources/' + id + '/download')
      assert.equal(f.q('[data-file-source-preview]').hidden, false)
      assert.equal(f.q('.intake-cell-pick').textContent, id)
      assert.deepEqual(f.phases.at(-1), [id, 'ready'])
    }
    assert.deepEqual(f.posts, ['s100', 's101', 's201', 's101', 's1'])
    assert.deepEqual(f.pages, [0, 0, 100, 200])
    f.q('[data-intake-row-start]').value = '21'
    f.q('[data-intake-load-window]').click()
    await settle()
    assert.equal(f.q('.intake-cell-pick').dataset.coordinate, 'A21')
  })

  test('combined More control and a later retry after a current error', async t => {
    const f = await fixture(t, true)
    f.q('.file-list-more').click()
    await settle()
    const row = () => f.q('[data-file-id="s101"]')
    row().click()
    await settle()
    assert.equal(f.q('.intake-cell-pick')?.textContent, 's101')
    assert.equal(row().getAttribute('aria-current'), 'true')
    const post = f.hold('post:s101')
    row().click()
    post.resolve(json({}, 404))
    await settle()
    assert.deepEqual(f.phases.at(-1), ['s101', 'error'])
    f.hold('post:s101').resolve(json({ preview: { id: 's101' } }))
    row().click()
    await settle()
    assert.deepEqual(f.phases.at(-1), ['s101', 'ready'])
  })

  test('unmatched events cannot start a preview, direct intake still works', async t => {
    const f = await fixture(t)
    f.w.dispatchEvent(new f.w.CustomEvent('tradeloom:file-selection', { detail: { kind: 'source', id: 's201' } }))
    await settle()
    assert.deepEqual(f.posts, [])
    f.w.location.hash = 'sources'
    f.w.dispatchEvent(new f.w.Event('hashchange'))
    f.q('[data-source-id="s1"]').click()
    await settle()
    assert.deepEqual(f.posts, ['s1'])
    assert.equal(f.q('.intake-cell-pick').textContent, 's1')
  })

  for (const action of ['artifact', 'pagehide', 'hidden', 'switch mode']) {
    test(action + ' before a pending POST resolves stops follow-up reads', async t => {
      const f = await fixture(t)
      const post = f.hold('post:s1')
      f.select('s1')
      await settle()
      assert.deepEqual(f.posts, ['s1'])
      if (action === 'artifact') f.select('result', 'artifact')
      if (action === 'pagehide') f.w.dispatchEvent(new f.w.Event('pagehide'))
      if (action === 'hidden') f.q('[data-file-preview-pane]').hidden = true
      if (action === 'switch mode') { f.w.location.hash = 'files'; f.w.dispatchEvent(new f.w.Event('hashchange')) }
      post.resolve(json({ preview: { id: 's1' } }))
      await settle()
      assert.deepEqual(f.reads, [])
      assert.deepEqual(f.phases, [['s1', 'loading']])
    })
  }

  test('a stale grid completion cannot announce ready for the replacement grid', async t => {
    const f = await fixture(t)
    const first = f.hold('grid:s1')
    f.select('s1')
    await settle()
    f.select('s2')
    await settle()
    first.resolve(grid('s1', '1'))
    await settle()
    assert.equal(f.q('.intake-cell-pick').textContent, 's2')
    assert.deepEqual(f.phases, [['s1', 'loading'], ['s2', 'loading'], ['s2', 'ready']])
  })
  test('a failed grid request must report an error, never ready', async t => {
    const f = await fixture(t)
    f.hold('grid:s1').resolve(json({}, 503))
    f.select('s1')
    await settle()
    assert.deepEqual(f.phases.at(-1), ['s1', 'error'])
    assert.equal(f.q('[data-file-source-preview]').hidden, true)
    assert.match(f.q('[data-file-preview-status]').textContent, /503/)
  })

  test('a stale failure cannot dismiss a replacement of the same workbook', async t => {
    const f = await fixture(t)
    const old = f.hold('grid:s1')
    f.select('s1')
    await settle()
    f.select('result', 'artifact')
    f.hold('grid:s1').resolve(grid('newer', '1'))
    f.select('s1')
    await settle()
    old.resolve(json({}, 503))
    await settle()
    assert.equal(f.q('.intake-cell-pick').textContent, 'newer')
    assert.deepEqual(f.phases, [['s1', 'loading'], ['s1', 'loading'], ['s1', 'ready']])
  })

  test('the active workbook still loads if a later list filter temporarily hides its row', async t => {
    const f = await fixture(t, true)
    const post = f.hold('post:s1')
    f.q('[data-file-id="s1"]').click()
    const filter = f.q('[data-file-filter]')
    filter.value = 'artifact'
    filter.dispatchEvent(new f.w.Event('change'))
    assert.equal(f.q('[data-file-id="s1"]'), null)
    post.resolve(json({ preview: { id: 's1' } }))
    await settle()
    assert.equal(f.q('.intake-cell-pick').textContent, 's1')
    assert.deepEqual(f.phases.at(-1), ['s1', 'ready'])
  })
  test('a filtered-out selection offers recovery without starting the reader', async t => {
    const f = await fixture(t)
    const filter = f.q('[data-file-filter]')
    filter.value = 'artifact'
    filter.dispatchEvent(new f.w.Event('change'))
    f.select('s101')
    await settle()
    assert.deepEqual(f.posts, [])
    assert.match(f.q('[data-file-preview-status]').textContent, /全部资料/)
    f.q('[data-file-up]').click()
    f.select('s101')
    await settle()
    assert.deepEqual(f.posts, ['s101'])
    assert.equal(f.q('.intake-cell-pick').textContent, 's101')
  })
})
