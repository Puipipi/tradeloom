import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'

const script = readFileSync(new URL('../static/enterprise_portal/quote-working.js', import.meta.url), 'utf8')
const endpoint = '/enterprise/business/quotation-drafts/'
const turn = () => new Promise(resolve => setImmediate(resolve))
function target() {
  const events = {}
  return {
    addEventListener(name, fn) { (events[name] ??= []).push(fn) },
    emit(name, value = {}) { for (const fn of events[name] ?? []) fn(value) },
  }
}
function fixture({ source = false, manual = true, delay = false, failed = false, extra = '' } = {}) {
  const fields = { action:'create', request_key:'test-key', csrfmiddlewaretoken:'fixture',
    copy_version:'0', item_label:'', manual_basis_confirmed:'yes' }
  if (source) fields.source_token = 'excluded'
  if (extra) fields[extra] = 'excluded'
  const controls = Object.fromEntries(Object.entries(fields).map(([name,value]) => [name,{name,value}]))
  const version = controls.copy_version
  const button = target(), note = {}
  const form = Object.assign(target(), {
    // LegacyOverrideBuiltIns exposes the named control in place of the reflected action.
    action: Object.assign(controls.action, { [Symbol.toStringTag]:'HTMLInputElement' }),
    getAttribute: key => key === 'action' ? endpoint : null,
    elements: { namedItem: name => controls[name] },
    querySelector: selector => {
      if (source || !manual) return null
      if (selector === '[data-working-status]') return note
      if (selector === '[data-save-input]') return button
      if (extra && selector.includes('"' + extra + '"')) return controls[extra]
      return null
    },
  })
  const window = target()
  const document = Object.assign(target(), { querySelectorAll: () => [form], visibilityState:'visible' })
  const calls = [], timers = new Map(), release = []
  const result = n => ({ ok:!failed, json:async () => failed ? {error:'conflict'} : {version:n} })
  const fetch = (url, options) => {
    calls.push({ url: new URL(url, 'https://fixture.invalid' + endpoint + '?resume=8').pathname,
      ...options, payload:Object.fromEntries(options.body) })
    const n = calls.length
    return delay ? new Promise((done, fail) => release.push((reply = n) =>
      reply instanceof Error ? fail(reply) : done(result(reply)))) : Promise.resolve(result(n))
  }
  class FormData {
    constructor() { return Object.entries(controls).map(([k,c]) => [k,c.value]) }
  }
  function input(value, name = 'item_label') {
    controls[name].value = value
    form.emit('input', { target:controls[name] })
  }
  function submit(key, prevented = false) {
    const other = { action:{value:'discard_input'}, request_key:{value:key} }
    const selected = key ? {elements:{namedItem:name=>other[name]}} : form
    const event = { target:selected, defaultPrevented:prevented }
    if (!key) form.emit('submit',event)
    document.emit('submit',event)
  }
  runInNewContext(script, {document,window,FormData,fetch,URLSearchParams,AbortSignal,
    setTimeout(fn, ms) { timers.set(fn,ms); return fn }, clearTimeout(fn) { timers.delete(fn) }})
  return { calls, note, input, submit, version, release, button, controls, window, document, timers,
    fire: () => { for (const fn of [...timers.keys()]) fn() } }
}

test('The real action attribute survives the field named action and the resume query', async () => {
  const f = fixture()
  f.input('Draft')
  assert.deepEqual([...f.timers.values()], [900])
  f.fire()
  await turn()
  const [post] = f.calls
  assert.equal(post.url, endpoint)
  assert.equal(post.payload.action,'keep_input')
  assert.equal(post.payload.csrfmiddlewaretoken,'fixture')
  assert.equal(post.payload.manual_basis_confirmed,undefined)
  assert.equal(post.method,'POST')
  assert.equal(post.mode,'same-origin')
  assert.equal(post.credentials,'same-origin')
  assert.equal(post.redirect,'error')
  assert.equal(post.keepalive,true)
  assert.equal(f.version.value,'1')
})

for (const boundary of ['tradeloom:suspend','blur','pagehide','visibilitychange']) {
  test('Dirty input flushes before debounce on ' + boundary + ' without duplication', async () => {
    const f = fixture()
    f.input('First')
    f.input('Latest')
    if (boundary === 'visibilitychange') {
      f.document.visibilityState = 'hidden'
      f.document.emit(boundary)
    } else f.window.emit(boundary)
    assert.equal(f.calls.length,1)
    assert.equal(f.calls[0].payload.item_label,'Latest')
    assert.equal(f.timers.size,0)
    f.window.emit('pagehide')
    await turn()
    f.window.emit('tradeloom:suspend')
    f.fire()
    assert.equal(f.calls.length,1)
  })
}

test('Discard suppresses only the matching copy, and final submission suppresses any late flush', () => {
  for (const key of ['test-key',null,'different']) {
    const f = fixture()
    f.input('Draft')
    f.submit(key)
    f.window.emit('pagehide')
    f.fire()
    assert.equal(f.calls.length,key === 'different' ? 1 : 0)
  }
  const cancelled = fixture()
  cancelled.input('Draft')
  cancelled.submit('test-key',true)
  cancelled.window.emit('pagehide')
  assert.equal(cancelled.calls.length,1)
})

test('No flush for an opted-out source form, an inactive form, an acknowledgement or a clean page', () => {
  for (const options of [{source:true},{manual:false},{}]) {
    const f = fixture(options)
    if (options.source || options.manual === false) f.input('Ignored')
    f.input('yes','manual_basis_confirmed')
    f.window.emit('blur')
    f.window.emit('tradeloom:suspend')
    f.window.emit('pagehide')
    f.fire()
    assert.equal(f.calls.length,0)
  }
})

test('Extra clicks while awaiting acknowledgement cannot queue the same edit twice', async () => {
  const f = fixture({delay:true})
  f.input('Single edit')
  f.button.emit('click')
  f.button.emit('click')
  f.window.emit('pagehide')
  assert.equal(f.calls.length,1)
  assert.equal(f.version.value,'0')
  assert.doesNotMatch(f.note.textContent,/已暂存/)
  f.release.shift()()
  await turn()
  assert.equal(f.calls.length,1)
  assert.equal(f.version.value,'1')
  assert.match(f.note.textContent,/已暂存/)
  assert.equal(f.button.disabled,false)
})

test('A delayed success serializes newer edits with the acknowledged version', async () => {
  const f = fixture({delay:true})
  f.input('Old')
  f.fire()
  f.input('New')
  f.window.emit('tradeloom:suspend')
  assert.equal(f.calls.length,1)
  assert.match(f.note.textContent,/上次修改正在暂存，最新修改尚未暂存/)
  f.release.shift()()
  await turn()
  assert.equal(f.calls.length,2)
  assert.match(f.note.textContent,/尚未收到确认/)
  assert.equal(f.calls[1].payload.copy_version,'1')
  assert.equal(f.calls[1].payload.item_label,'New')
  f.release.shift()()
  await turn()
  assert.equal(f.version.value,'2')
})

test('A late receipt for an older edit cannot describe newer input as saved during navigation', async () => {
  const f = fixture({delay:true})
  f.input('Old')
  f.fire()
  f.input('New')
  f.submit(null)
  f.window.emit('pagehide')
  f.release.shift()()
  await turn()
  assert.equal(f.calls.length,1)
  assert.equal(f.calls[0].payload.item_label,'Old')
  assert.equal(f.controls.item_label.value,'New')
  assert.equal(f.version.value,'1')
  assert.match(f.note.textContent,/最新修改尚未暂存/)
  assert.doesNotMatch(f.note.textContent,/已暂存到当前账号/)
})

test('After a lost acknowledgement, reconnect and navigation wait for an explicit retry of current input', async () => {
  const f = fixture({delay:true})
  f.input('Confirmed')
  f.fire()
  f.release.shift()()
  await turn()
  f.input('In flight')
  f.fire()
  f.input('Newer')
  f.release.shift()(new Error('connection lost'))
  await turn()
  assert.equal(f.version.value,'1')
  assert.equal(f.button.disabled,false)
  assert.match(f.note.textContent,/最新修改尚未暂存/)
  assert.match(f.note.textContent,/未确认/)
  assert.match(f.note.textContent,/立即暂存/)
  f.fire()
  f.window.emit('offline')
  f.window.emit('blur')
  f.window.emit('online')
  f.window.emit('tradeloom:suspend')
  f.window.emit('pagehide')
  f.window.emit('pageshow')
  assert.equal(f.calls.length,2)
  f.input('Latest')
  f.fire()
  assert.equal(f.calls.length,2)
  assert.match(f.note.textContent,/立即暂存/)
  f.button.emit('click')
  assert.equal(f.calls.length,3)
  assert.equal(f.calls[2].payload.copy_version,'1')
  assert.equal(f.calls[2].payload.item_label,'Latest')
  assert.equal(f.calls[2].payload.action,'keep_input')
  assert.equal(f.button.disabled,true)
  assert.match(f.note.textContent,/尚未收到确认/)
  f.release.shift()(2)
  await turn()
  assert.equal(f.version.value,'2')
  assert.match(f.note.textContent,/已暂存/)
  f.input('Normal autosave resumes')
  f.fire()
  assert.equal(f.calls.length,4)
  assert.equal(f.calls[3].payload.copy_version,'2')
  f.release.shift()(3)
  await turn()
})

test('An unexpected password, file or source token is never serialized on suspend', () => {
  for (const extra of ['password','file','source_token']) {
    const f = fixture({extra})
    f.input('Draft')
    f.window.emit('tradeloom:suspend')
    f.window.emit('pagehide')
    assert.equal(f.calls.length,0)
  }
})

test('A conflict never acknowledges or overwrites the local input', async () => {
  const f = fixture({failed:true})
  f.input('Keep me')
  f.button.emit('click')
  await turn()
  assert.equal(f.version.value,'0')
  assert.equal(f.controls.item_label.value,'Keep me')
  assert.equal(f.note.textContent,'conflict')
  f.window.emit('blur')
  f.window.emit('online')
  f.window.emit('pagehide')
  assert.equal(f.calls.length,1)
})
