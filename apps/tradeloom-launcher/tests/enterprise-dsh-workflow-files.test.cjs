'use strict'
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { describe, test } = require('node:test')
const { setImmediate: drain } = require('node:timers/promises')
const script = readFileSync(require.resolve('../enterprise-dsh/local-files-ui.js'), 'utf8')

async function mount(t) {
  const { JSDOM } = require(process.env.TRADELOOM_DOM_MODULE)
  const dom = new JSDOM('<body></body>', { runScripts: 'outside-only' })
  const { window } = dom
  const document = window.document
  t.after(() => window.close())
  const revisions = { a: 1, b: 1 }
  const file = id => ({ id, name: id + '.txt', kind: 'file' })
  const listing = { path: 'demo', entries: [file('a'), file('b')] }
  const calls = []
  let receive, pending, currentRead, folderChanged, revoking, revoked = false
  window.enterprisePanelRenderers = { 'enterprise-surface': () => () => {} }
  window.sourcePanelTabs = { activate: () => true }
  window.enterpriseWorkbench = {
    onWorkflowNodeFile(fn) { receive = fn },
    onWorkflowFolderChanged(fn) { folderChanged = fn; return () => {} },
    onDeliveryPreview: () => () => {},
    async localFiles(scene, { operation, id }) {
      assert.equal(scene, 'agent-center')
      calls.push(operation + (id || ''))
      if (operation === 'revoke') { if (revoking) await revoking.promise; revoked = true; return null }
      if (operation === 'refresh') return { ...listing, entries: [] }
      if (operation === 'current') {
        if (revoked) return null
        const wait = currentRead
        currentRead = undefined
        if (wait) return wait.promise
        return JSON.parse(JSON.stringify(listing))
      }
      assert.equal(operation, 'preview')
      const wait = pending
      pending = undefined
      if (wait) await wait.promise
      return { ...file(id), version: id + revisions[id], preview: { type: 'text/plain', data: id + revisions[id] } }
    },
  }
  window.eval(script)
  const dispose = {}
  for (const hostPanelId of ['files', 'preview']) {
    const pane = document.createElement('main')
    pane.className = 'panel'
    pane.innerHTML = '<header class="panel-header"><b class="panel-title"></b><div class="panel-controls"></div></header>'
    document.body.append(pane)
    dispose[hostPanelId] = window.enterprisePanelRenderers['enterprise-local-files']({ sceneId: 'agent-center', hostPanelId }, pane)
  }
  await drain()
  const q = selector => document.querySelector('[data-directory-view="preview"] ' + selector)
  const node = (index, revision = '1') => receive('agent-center', { id: 'canvas', revision, index, title: '交付' + index })
  const row = id => document.querySelector('.tl-workflow-directory-row[title="' + file(id).name + '"]').click()
  const click = name => {
    const button = [...document.querySelectorAll('[data-directory-view="preview"] button')].find(b => b.textContent === name)
    assert(button && !button.disabled, name)
    button.click()
  }
  node(0)
  row('a')
  await drain()
  click('关联此文件')
  await drain()
  assert.equal(q('.tl-node-file span').textContent, '交付0 · 已关联')
  q('[aria-label="关闭预览"]').click()
  calls.length = 0
  const focus = async () => { window.dispatchEvent(new window.Event('focus')); await drain() }
  const hint = id => document.querySelector('[data-directory-view="files"] [title="' + id + '.txt"] .tl-file-node-hint')
  const listingBody = document.querySelector('[data-directory-view="files"] [data-list-view]')
  const menu = (action, directoryToken = listingBody.directoryToken) => {
    listingBody.closest('.panel').dispatchEvent(new window.CustomEvent('workflow-files-menu-action', {
      detail: { action, directoryToken },
    }))
  }
  const marked = () => [...listingBody.querySelectorAll('.tl-workflow-directory-row[aria-current="true"]')].map(row => row.title)
  return { marked, menu, listingBody, change: () => folderChanged('agent-center'),
    pauseClose: () => (revoking = Promise.withResolvers()), q, node, row, click, calls, revisions, listing, focus, hint, dispose, receive,
    pauseFocus: () => (currentRead = Promise.withResolvers()), hold: () => (pending = Promise.withResolvers()) }
}

describe('workflow node file comparison', { skip: !process.env.TRADELOOM_DOM_MODULE }, () => {
  test('close keeps the completed row marked without keeping its contents or reopening the preview', async t => {
    const x = await mount(t)
    assert.deepEqual(x.marked(), ['a.txt'])
    assert.equal(x.q('pre'), null)
    await x.focus()
    assert.deepEqual(x.marked(), ['a.txt'])
    assert.equal(x.q('pre'), null)
    assert.deepEqual(x.calls, ['current'])
    x.row('b')
    await drain()
    assert.deepEqual(x.marked(), ['b.txt'])
    assert.equal(x.q('pre').textContent, 'b1')
    x.q('[aria-label="关闭预览"]').click()
    assert.deepEqual(x.marked(), ['b.txt'])
    x.row('b')
    await drain()
    assert.equal(x.q('pre').textContent, 'b1')
    assert.deepEqual(x.calls, ['current', 'previewb', 'previewb'])
  })
  for (const mode of ['stale', 'replaced', 'folder', 'reading', 'unavailable']) {
    test('discard a closed row marker on ' + mode, async t => {
      const x = await mount(t)
      assert.deepEqual(x.marked(), ['a.txt'])
      if (mode === 'folder') x.change()
      else if (mode === 'reading') {
        const gate = x.hold()
        x.row('b')
        assert.deepEqual(x.marked(), ['b.txt'])
        x.q('[aria-label="关闭预览"]').click()
        gate.resolve()
      } else {
        const read = x.pauseFocus()
        const focus = x.focus()
        if (mode === 'unavailable') read.reject(new Error('directory unavailable'))
        else read.resolve(mode === 'stale'
          ? { ...x.listing, stalePreview: 'a' }
          : { ...x.listing, entries: [{ ...x.listing.entries[0], id: 'new' }] })
        await focus
      }
      await drain()
      assert.deepEqual(x.marked(), [])
      assert.equal(x.q('pre'), null)
    })
  }

  test('closing the file panel after requesting revoke clears the remaining preview', async t => {
    const x = await mount(t)
    x.row('a')
    await drain()
    assert.equal(x.q('pre').textContent, 'a1')
    const gate = x.pauseClose()
    x.menu('close')
    assert.equal(x.q('pre'), null)
    x.dispose.files()
    gate.resolve()
    await drain()
    assert.equal(x.q('pre'), null)
    assert.equal(x.q('[data-list-view]').dataset.listView, 'preview-empty')
    assert.deepEqual(x.calls, ['previewa', 'revoke'])
  })

  test('reload immediately hides a displayed preview even when only the preview pane stays open', async t => {
    const x = await mount(t)
    x.row('a')
    await drain()
    assert.equal(x.q('pre').textContent, 'a1')
    x.menu('reload')
    assert.equal(x.q('pre'), null)
    x.dispose.files()
    await drain()
    assert.equal(x.q('pre'), null)
    assert.equal(x.q('.tl-workflow-directory-status').textContent, '')
    assert.deepEqual(x.calls, ['previewa', 'refresh'])
  })

  for (const action of ['close', 'reload']) {
    test(action + ' takes precedence over an outstanding preview and its queued replacement', async t => {
      const x = await mount(t)
      const gate = x.hold()
      x.row('a')
      await drain()
      x.row('b')
      x.menu(action)
      await drain()
      assert.deepEqual(x.calls, action === 'close' ? ['previewa', 'revoke'] : ['previewa'])
      gate.resolve()
      await drain()
      assert.deepEqual(x.calls, ['previewa', action === 'close' ? 'revoke' : 'refresh'])
      assert.equal(x.q('pre'), null)
      assert.equal(x.listingBody.querySelector('.tl-workflow-directory-row'), null)
      assert.equal(x.listingBody.dataset.listView, action === 'close' ? 'files-empty' : 'files')
    })
  }

  test('a failed late preview cannot restore a revoked directory or surface a stale error', async t => {
    const x = await mount(t)
    const gate = x.hold()
    x.row('a')
    await drain()
    x.menu('close')
    await drain()
    assert.equal(x.listingBody.dataset.listView, 'files-empty')
    gate.reject(new Error('old read'))
    await drain()
    assert.deepEqual(x.calls, ['previewa', 'revoke'])
    assert.equal(x.q('pre'), null)
    assert.equal(x.q('.tl-workflow-directory-status').textContent, '')
  })

  test('a stale menu must not close a different project directory', async t => {
    const x = await mount(t)
    const token = x.listingBody.directoryToken
    x.listing.path = 'replacement'
    x.change()
    await drain()
    x.menu('close', token)
    await drain()
    assert.deepEqual(x.calls, ['current'])
    assert.equal(x.listingBody.closest('.panel').querySelector('.tl-workflow-file-path-badge').textContent, 'replacement')
    assert.match(x.q('.tl-workflow-directory-status').textContent, /已变更/)
  })

  test('a project change while reload waits for a preview cancels the old reload', async t => {
    const x = await mount(t)
    const gate = x.hold()
    x.row('a')
    await drain()
    x.menu('reload')
    x.listing.path = 'replacement'
    x.change()
    gate.resolve()
    await drain()
    assert.deepEqual(x.calls, ['previewa', 'current'])
    assert.equal(x.q('pre'), null)
    assert.equal(x.listingBody.closest('.panel').querySelector('.tl-workflow-file-path-badge').textContent, 'replacement')
  })


  test('returning focus keeps the original click target on an unchanged snapshot', async t => {
    const x = await mount(t)
    const original = x.q('.tl-node-file-recall')
    assert.equal(x.q('.tl-node-file span').textContent, '交付0 · 可重新核对')
    await x.focus()
    assert.equal(original.isConnected, true)
    original.click()
    await drain()
    assert.deepEqual(x.calls, ['current', 'previewa'])
    assert.equal(x.q('pre').textContent, 'a1')
  })

  test('a slow focus probe neither blocks a fresh choice nor replaces it with old data', async t => {
    const x = await mount(t)
    const gate = x.pauseFocus()
    const delayed = x.focus()
    x.row('b')
    await drain()
    assert.equal(x.q('pre').textContent, 'b1')
    gate.resolve(null)
    await delayed
    await drain()
    assert.equal(x.q('pre').textContent, 'b1')
    assert.equal(x.calls.filter(s => s === 'previewb').length, 1)
  })

  test('a rejected focus read clears the preview and the associations', async t => {
    const x = await mount(t)
    x.node(0)
    await drain()
    const gate = x.pauseFocus()
    const delayed = x.focus()
    gate.reject(new Error('revoked'))
    await delayed
    await drain()
    assert.equal(x.q('pre'), null)
    assert.equal(x.hint('a'), null)
    assert.equal(x.q('.tl-node-file-recall'), null)
  })

  test('failure confirming a new version drops only the old association to the same file', async t => {
    const x = await mount(t)
    x.revisions.a++
    x.row('a')
    await drain()
    const p = x.hold()
    x.click('关联此版本')
    p.reject(new Error('A unavailable'))
    await drain()
    assert.equal(x.q('.tl-node-file-recall'), null)
    assert.equal(x.hint('a'), null)
    assert.match(x.q('.tl-node-file-previous').textContent, /失效.*a\.txt/)
  })

  test('a missing identity and a failed replacement cannot turn a different file into a match', async t => {
    const x = await mount(t)
    x.row('b')
    await drain()
    const p = x.hold()
    x.click('改用此文件')
    p.reject(new Error('B unavailable'))
    await drain()
    assert.match(x.hint('a').textContent, /交付0/)
    assert.equal(x.hint('b'), null)
    x.row('b')
    await drain()
    x.listing.entries[0].id = 'a2'
    await x.focus()
    assert.equal(x.hint('a'), null)
    assert.equal(x.q('.tl-node-file-recall'), null)
    assert.match(x.q('.tl-node-file span').textContent, /^未关联/)
    x.click('关联此文件')
    await drain()
    assert.match(x.hint('b').textContent, /交付0/)
  })

  test('local hints render node titles as plain text and leave with the preview companion', async t => {
    const x = await mount(t)
    const title = '<em>交付</em> & 预览'
    x.receive('agent-center', {id:'canvas',revision:'1',index:3,title})
    x.row('b')
    await drain()
    x.click('关联此文件')
    await drain()
    assert(x.hint('b').textContent.includes(title))
    assert.equal(x.hint('b').children.length, 0)
    x.dispose.preview()
    assert.equal(x.hint('a'), null)
    assert.equal(x.hint('b'), null)
  })

  test('a stale last read is invalidated on focus even after Close cancelled presentation', async t => {
    const x = await mount(t)
    const p = x.hold()
    x.node(0)
    await drain()
    x.q('[aria-label="关闭预览"]').click()
    p.resolve()
    await drain()
    assert.equal(x.q('.tl-node-file-recall bdi').textContent, 'a.txt')
    x.listing.stalePreview = 'a'
    await x.focus()
    assert.equal(x.q('.tl-node-file-recall'), null)
    assert.equal(x.hint('a'), null)
    assert.match(x.q('.tl-node-file-previous').textContent, /失效.*a\.txt/)
    x.node(0)
    await drain()
    assert.deepEqual(x.calls, ['previewa', 'current'])
  })

  test('all local references to a stale file expire without clearing unrelated files', async t => {
    const x = await mount(t)
    x.node(1)
    x.row('a')
    await drain()
    x.click('关联此文件')
    await drain()
    assert.match(x.hint('a').title, /交付0.*交付1/)
    x.node(2)
    x.row('b')
    await drain()
    x.click('关联此文件')
    await drain()
    x.node(1)
    await drain()
    x.q('[aria-label="关闭预览"]').click()
    x.listing.stalePreview = 'a'
    await x.focus()
    assert.equal(x.hint('a'), null)
    assert.match(x.hint('b').textContent, /交付2/)
    assert.equal(x.q('.tl-workflow-directory-card .tl-file-node-hint').textContent, x.hint('b').textContent)
    x.calls.length = 0
    x.node(0)
    x.node(2)
    await drain()
    assert.deepEqual(x.calls, ['previewb'])
    assert.equal(x.q('pre').textContent, 'b1')
    x.click('解除关联')
    assert.equal(x.hint('b'), null)
  })

  test('local node hints reflect replacement, changed file versions and canvas changes', async t => {
    const x = await mount(t)
    assert.match(x.hint('a').textContent, /交付0/)
    x.revisions.a++
    x.row('a')
    await drain()
    assert.match(x.hint('a').textContent, /版本变化/)
    x.row('b')
    await drain()
    assert.equal(x.hint('b'), null)
    x.click('改用此文件')
    await drain()
    assert.equal(x.hint('a'), null)
    assert.match(x.hint('b').textContent, /交付0/)
    x.node(0, '2')
    assert.equal(x.hint('b'), null)
  })

  test('a late error from another node does not clear the link or request a directory reload', async t => {
    const x = await mount(t)
    const p = x.hold()
    x.node(0)
    x.node(1)
    p.reject(new Error('old read'))
    await drain()
    assert.equal(x.q('.tl-node-file span').textContent, '交付1 · 请选择文件')
    assert.equal(x.q('.tl-workflow-directory-status').textContent, '')
    assert.deepEqual(x.calls, ['previewa'])
    x.node(0)
    await drain()
    assert.equal(x.q('pre').textContent, 'a1')
  })

  test('reuse only a pending recall of the same node, recheck every later open', async t => {
    const x = await mount(t)
    const p = x.hold()
    x.node(0)
    x.node(0)
    p.resolve()
    await drain()
    assert.deepEqual(x.calls, ['previewa'])
    x.revisions.a++
    x.node(0)
    await drain()
    assert.deepEqual(x.calls, ['previewa', 'previewa'])
    assert.equal(x.q('pre'), null)
    assert.match(x.q('.tl-node-file-previous').textContent, /失效.*a\.txt/)
    assert.equal(x.q('.tl-node-file-recall'), null)
  })

  test('previewing b keeps a until the replacement is verified and explicitly chosen', async t => {
    const x = await mount(t)
    x.row('b')
    await drain()
    const recall = x.q('.tl-node-file-recall')
    assert.equal(recall.querySelector('bdi').textContent, 'a.txt')
    assert.equal(x.q('pre').textContent, 'b1')
    recall.click()
    await drain()
    assert.equal(x.q('pre').textContent, 'a1')
    x.row('b')
    await drain()
    x.revisions.b++
    x.click('改用此文件')
    await drain()
    assert.equal(x.q('pre'), null)
    assert.equal(x.q('.tl-node-file-recall bdi').textContent, 'a.txt')
    x.row('b')
    await drain()
    x.click('改用此文件')
    await drain()
    assert.equal(x.q('pre').textContent, 'b2')
    x.row('a')
    await drain()
    assert.equal(x.q('.tl-node-file-recall bdi').textContent, 'b.txt')
    const detached = x.q('.tl-node-file-recall')
    x.node(0, '2')
    const before = x.calls.length
    detached.click()
    await drain()
    assert.equal(x.calls.length, before)
    assert.equal(x.q('.tl-node-file-recall'), null)
    assert(!x.q('.tl-node-file').textContent.includes('b.txt'))
  })

  test('refreshing a changed file requires a separate version confirmation', async t => {
    const x = await mount(t)
    x.revisions.a++
    x.row('a')
    await drain()
    assert.match(x.q('.tl-node-file span').textContent, /已更新/)
    assert.equal(x.q('.tl-node-file-recall'), null)
    x.click('关联此版本')
    await drain()
    assert.equal(x.q('pre').textContent, 'a2')
    assert.equal(x.q('.tl-node-file span').textContent, '交付0 · 已关联')
  })
})

describe('workflow preview return and focus', { skip: !process.env.TRADELOOM_DOM_MODULE }, () => {
  for (const timing of ['before', 'after', 'during', 'repeat', 'repeat-stale', 'stale', 'changed', 'revoked', 'failed', 'folder', 'leave']) {
    test(timing + ' — validate the returned row before offering an explicit resume', async t => {
      const { JSDOM } = require(process.env.TRADELOOM_DOM_MODULE)
      const { window } = new JSDOM('<body></body>', { runScripts: 'outside-only' })
      const { document } = window
      t.after(() => window.close())
      const listing = id => ({ path: 'demo', entries: [{ id, name: 'file.txt', kind: 'file' }] })
      const returning = Promise.withResolvers()
      const checking = Promise.withResolvers()
      const calls = []
      const folders = new Set()
      let returned = false
      window.enterprisePanelRenderers = {}
      window.enterpriseWorkbench = {
        onWorkflowFolderChanged(fn) { folders.add(fn); return () => folders.delete(fn) },
        async localFiles(scene, { operation, id }) {
          calls.push([operation, id])
          if (operation === 'return-list') {
            await returning.promise
            returned = true
            return { ...listing('b'), resumeId: 'b' }
          }
          if (operation === 'current') {
            if (timing === 'repeat-stale' && calls.length === 3) return { ...listing('b'), stalePreview: 'b' }
            return returned ? checking.promise : listing('a')
          }
          return { name: 'file.txt', version: '1', preview: { type: 'text/plain', data: 'example' } }
        },
      }
      window.eval(script)
      const enter = () => {
        const disposers = ['files', 'preview'].map(hostPanelId => {
          const pane = document.createElement('main')
          document.body.append(pane)
          return window.enterprisePanelRenderers['enterprise-local-files']({ sceneId: 'agent-center', hostPanelId }, pane)
        })
        return () => disposers.forEach(dispose => dispose('scene-change'))
      }
      const offer = () => [...document.querySelectorAll('button')].find(b => b.textContent === '继续上次预览')
      const focus = () => window.dispatchEvent(new window.Event('focus'))
      const leave = enter()
      await drain()
      document.querySelector('.tl-workflow-directory-row').click()
      await drain()
      assert.equal(document.querySelector('pre').textContent, 'example')
      if (timing === 'before') { focus(); await drain() }
      leave()
      calls.length = 0
      const exit = enter()
      assert.deepEqual(calls, [['return-list', 'a']])
      const offers = []
      const observer = new window.MutationObserver(records => {
        for (const entry of records) for (const el of entry.addedNodes) {
          if (el.textContent === '继续上次预览') offers.push(el)
        }
      })
      observer.observe(document.body, { childList: true, subtree: true })
      const queued = timing !== 'before' && timing !== 'after'
      if (queued) focus()
      returning.resolve()
      await drain()
      if (queued) {
        assert.deepEqual(calls, [['return-list', 'a'], ['current', undefined]])
        assert.equal(offers.length, 0)
        assert.equal(offer(), undefined)
        if (timing.startsWith('repeat')) focus()
        if (timing === 'leave') exit()
        if (timing === 'folder') for (const notify of folders) notify('agent-center')
      }
      if (timing === 'after') focus()
      if (timing === 'failed') checking.reject(new Error('unavailable'))
      else if (timing === 'revoked') checking.resolve(null)
      else if (timing === 'stale') checking.resolve({ ...listing('b'), stalePreview: 'b' })
      else checking.resolve(listing(['changed', 'folder'].includes(timing) ? 'c' : 'b'))
      await drain()
      observer.disconnect()
      assert.equal(document.querySelector('pre'), null)
      assert.equal(calls.filter(([op]) => op === 'current').length,
        timing === 'before' ? 0 : ['repeat', 'repeat-stale', 'folder'].includes(timing) ? 2 : 1)
      assert(calls.every(([op]) => op === 'return-list' || op === 'current'))
      if (['before', 'after', 'during', 'repeat'].includes(timing)) {
        assert(offer() && !offer().disabled)
        offer().click()
        await drain()
        assert.deepEqual(calls.at(-1), ['resume', 'b'])
        assert.equal(document.querySelector('pre').textContent, 'example')
      } else {
        assert.equal(offers.length, 0)
        assert.equal(offer(), undefined)
      }
    })
  }
})


describe('cancel directory selection after switching scenes', { skip: !process.env.TRADELOOM_DOM_MODULE }, () => {
  for (const state of ['cancel', 'refocus', 'changed', 'revoked', 'replaced', 'failed', 'new-folder']) {
    test(state + ' — the only eligible offer needs the same file and a current listing', async t => {
      const { JSDOM } = require(process.env.TRADELOOM_DOM_MODULE)
      const { window } = new JSDOM('<body></body>', { runScripts: 'outside-only' })
      t.after(() => window.close())
      const { document } = window
      const rows = id => ({ path: 'demo', entries: [{ id, name: 'file.txt', kind: 'file' }] })
      const picking = Promise.withResolvers(), check = Promise.withResolvers()
      const calls = []
      let picked = false
      window.enterprisePanelRenderers = {}
      window.enterpriseWorkbench = {
        onWorkflowFolderChanged: () => () => {},
        async localFiles(scene, { operation, id }) {
          calls.push([operation, id])
          if (operation === 'current') return picked ? check.promise : rows('a')
          if (operation === 'return-list') return { ...rows('b'), resumeId: 'b' }
          if (operation === 'pick') { picked = true; return picking.promise }
          return { name: 'file.txt', version: '1', preview: { type: 'text/plain', data: 'example' } }
        },
      }
      window.eval(script)
      const enter = () => {
        const disposers = ['files', 'preview'].map(hostPanelId => {
          const pane = document.createElement('main')
          document.body.append(pane)
          return window.enterprisePanelRenderers['enterprise-local-files']({ sceneId: 'agent-center', hostPanelId }, pane)
        })
        return () => disposers.forEach(dispose => dispose('scene-change'))
      }
      const byName = label => [...document.querySelectorAll('button')].find(b => b.textContent === label)
      const leave = enter()
      await drain()
      document.querySelector('.tl-workflow-directory-row').click()
      await drain()
      assert.equal(document.querySelector('pre').textContent, 'example')
      leave()
      enter()
      await drain()
      assert(byName('继续上次预览'))
      byName('打开').click()
      if (state === 'refocus') window.dispatchEvent(new window.Event('focus'))
      assert(!byName('继续上次预览'))
      picking.resolve(state === 'new-folder' ? rows('c') : null)
      await drain()
      assert(!byName('继续上次预览'))
      assert.equal(document.querySelector('pre'), null)
      assert.equal(calls.at(-1)[0], state === 'new-folder' ? 'pick' : 'current')
      if (state === 'failed') check.reject(new Error('unavailable'))
      else check.resolve(state === 'changed' ? { ...rows('b'), stalePreview: 'b' }
        : state === 'revoked' ? null : rows(state === 'replaced' ? 'c' : 'b'))
      await drain()
      assert.equal(document.querySelector('pre'), null)
      const offer = byName('继续上次预览')
      if (state === 'cancel' || state === 'refocus') {
        assert(offer && !offer.disabled)
        offer.click()
        await drain()
        assert.deepEqual(calls.at(-1), ['resume', 'b'])
        assert.equal(document.querySelector('pre').textContent, 'example')
      } else {
        assert(!offer)
        assert(!calls.some(([op]) => op === 'resume'))
      }
    })
  }
})
