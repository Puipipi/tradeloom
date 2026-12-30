import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { describe, test } from 'node:test'
import { setImmediate as drain } from 'node:timers/promises'
import { pathToFileURL } from 'node:url'

const load = name => readFileSync(new URL('../../../workbench/' + name, import.meta.url), 'utf8')
const script = load('static/workbench/artifact-browser.js')
const url = 'https://fixture.invalid/enterprise/workbench/panes/files/?versions_page=4'
const item = (id, version = 1) => ({ kind: 'artifact', id, name: 'same.html',
  preview_url: '/preview/' + id + '/' + version, download_url: '/download/' + id + '/' + version })

// Select the enterprise branch of the real file browser fragment.
function markup(rows, policy = 'owner') {
  const fragment = load('templates/workbench/file_browser.html')
    .replace(/\{% if (not )?enterprise_file_browser %\}([\s\S]*?)\{% endif %\}/g,
      (_, invert, body) => body.split('{% else %}')[invert ? 1 : 0] || '')
    .replace(/\{\{ file_browser_rows[^}]*\}\}/, '<script type="application/json" id="file-browser-rows">' + JSON.stringify(rows) + '</script>')
  return '<div data-delivery-policy="' + policy + '"><nav class="delivery-version-actions">' + rows.length + '</nav>' + fragment + '</div>'
}
const ok = body => ({ ok: true, status: 200, text: async () => body })

async function fixture(t, rows = [item('a'), item('b')]) {
  const { JSDOM } = await import(pathToFileURL(process.env.TRADELOOM_DOM_MODULE).href)
  const { window: w } = new JSDOM(markup(rows), { url, runScripts: 'outside-only' })
  t.after(() => w.close())
  const calls = [], opened = [], errors = [], timers = new Map()
  let clock = 0, seq = 0
  w.setTimeout = (fn, delay) => { timers.set(++seq, { at: clock + delay, fn }); return seq }
  w.clearTimeout = id => timers.delete(id)
  const tick = async ms => {
    clock += ms
    for (const [id, timer] of timers) if (timer.at <= clock) { timers.delete(id); timer.fn() }
    await drain()
  }
  w.open = (...args) => opened.push(args)
  w.addEventListener('error', e => errors.push(e.message))
  w.fetch = (address, options) => {
    const pending = Promise.withResolvers()
    calls.push({ ...pending, address, options })
    return pending.promise // Ignore abort deliberately. A stranded transport must not own the UI.
  }
  w.eval(script)
  const q = s => w.document.querySelector(s)
  const refresh = q('[data-file-refresh]')
  const retry = () => q('[data-file-list-pane] [role="status"] button')
  const pick = id => q('[data-file-id="' + id + '"]').click()
  const active = () => q('[data-file-id][aria-current=true]')?.dataset.fileId
  t.after(() => assert.deepEqual(errors, []))
  return { w, calls, opened, timers, tick, q, refresh, retry, pick, active }
}

describe('embedded delivery refresh', { skip: !process.env.TRADELOOM_DOM_MODULE }, () => {
  for (const stall of ['headers', 'body']) {
    test('bounded ' + stall + ' wait, retry, retention and late old result', async t => {
      const f = await fixture(t)
      f.pick('a')
      f.refresh.click()
      f.refresh.click()
      assert.equal(f.calls.length, 1)
      const first = f.calls[0]
      assert.equal(first.address, url)
      const { mode, cache, redirect, signal } = first.options
      assert.deepEqual([mode, cache, redirect], ['same-origin', 'no-store', 'manual'])
      const body = Promise.withResolvers()
      if (stall === 'body') first.resolve(ok(body.promise))
      await drain()
      f.pick('b')
      await f.tick(7999)
      assert.equal(f.refresh.disabled, true)
      assert(!signal.aborted)
      await f.tick(1)
      assert.equal(f.refresh.disabled, false, 'refresh remained locked after 8 seconds')
      assert(signal.aborted)
      assert.equal(f.timers.size, 0)
      assert.equal(f.active(), 'b')
      assert.match(f.retry().parentElement.textContent, /超时.*重试/)
      assert.equal(f.q('[data-file-download]').pathname, '/download/b/1')
      f.retry().click()
      f.refresh.click()
      assert.equal(f.calls.length, 2)
      assert.equal(f.timers.size, 1)
      assert.equal(f.retry(), null)
      if (stall === 'headers') first.resolve({ status: 403 })
      else body.resolve(markup([item('a')], 'different'))
      await drain()
      assert(f.refresh.disabled)
      assert.equal(f.active(), 'b')
      f.calls[1].resolve(ok(markup([item('b', 2), item('a')])))
      await drain()
      assert.equal(f.active(), 'b')
      assert.equal(f.q('[data-file-download]').pathname, '/download/b/2')
      assert.equal(f.q('[data-file-external-preview]').pathname, '/preview/b/2')
      assert.equal(f.opened.length, 2)
      assert.equal(f.timers.size, 0)
      assert(!f.refresh.disabled)
    })
  }

  test('pagehide cancels silently even when the transport hangs, and a restored page can retry', async t => {
    const f = await fixture(t)
    f.pick('a')
    f.refresh.click()
    f.w.dispatchEvent(new f.w.Event('pagehide'))
    await drain()
    assert(f.calls[0].options.signal.aborted)
    assert.equal(f.timers.size, 0)
    assert(!f.refresh.disabled)
    await f.tick(9000)
    assert.equal(f.retry(), null)
    f.refresh.click()
    f.calls[1].resolve(ok(markup([item('b')])))
    await drain()
    f.calls[0].resolve(ok(markup([item('a')])))
    await drain()
    assert.equal(f.active(), undefined)
    assert.equal(f.q('[data-file-id="a"]'), null)
    assert(f.q('[data-file-id="b"]'))
    assert.equal(f.q('[data-file-preview-empty]').hidden, false)
    assert.equal(f.q('[data-file-download]').hidden, true)
    assert.equal(f.timers.size, 0)
  })

  test('retry from an empty list, policy replacement and active denial', async t => {
    const f = await fixture(t, [])
    f.refresh.click()
    await f.tick(8000)
    assert(f.retry())
    f.retry().click()
    f.calls[1].resolve(ok(markup([item('a')])))
    await drain()
    f.pick('a')
    f.refresh.click()
    f.calls[2].resolve(ok(markup([item('a')], 'changed')))
    await drain()
    assert.equal(f.active(), undefined)
    assert(f.q('[data-file-download]').hidden)
    f.pick('a')
    f.refresh.click()
    f.calls[3].resolve({ status: 403 })
    await f.tick(1)
    assert.equal(f.q('[data-file-browser]'), null)
    assert.match(f.w.document.body.textContent, /无权读取/)
    assert.equal(f.timers.size, 0)
    assert.equal(f.opened.length, 2)
  })
})
