import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'
import { runInContext } from 'node:vm'

const require = createRequire(new URL('../../packages/tradeloom-shell/package.json', import.meta.url))
const { JSDOM } = require(process.env.TRADELOOM_DOM_MODULE || 'jsdom')
const read = path => readFileSync(new URL('../../workbench/' + path, import.meta.url), 'utf8')
const template = read('templates/workbench/enterprise_customer_detail.html')
const start = template.lastIndexOf('<details', template.indexOf('分析本次询盘摘录'))
const fragment = template.slice(start, template.indexOf('</details>', start) + 10)
const tick = () => new Promise(resolve => setImmediate(resolve))

function fixture(t, mode = 'normal') {
  const html = ['a', 'b'].map(id => fragment.replaceAll('{{ inquiry.id }}', id).replace(/{%.*?%}/g, '')).join('')
  const dom = new JSDOM(html, { runScripts: 'outside-only', url: 'https://example.invalid/' })
  const w = dom.window
  const calls = []
  const record = () => { calls.push('unexpected action') }
  w.fetch = w.XMLHttpRequest = w.navigator.sendBeacon = record
  w.Storage.prototype.setItem = record
  w.HTMLFormElement.prototype.submit = w.HTMLFormElement.prototype.requestSubmit = record
  w.document.addEventListener('submit', e => { e.preventDefault(); record() })
  t.after(() => { w.close(); assert.deepEqual(calls, []) })
  if (mode === 'unsupported') w.TextDecoder = undefined
  if (mode !== 'noscript') runInContext(read('static/workbench/inquiry-transcript.js'), dom.getInternalVMContext())
  const cards = [...w.document.querySelectorAll('details')].map(root => {
    const file = root.querySelector('input[type=file]')
    const text = root.querySelector('[name=excerpt_text]')
    const note = root.querySelector('[role=status]')
    const pick = value => {
      Object.defineProperty(file, 'files', { configurable: true, value: value ? [value] : [] })
      file.dispatchEvent(new w.Event('change', { bubbles: true }))
    }
    return { root, file, text, note, pick }
  })
  const txt = (data, name = 'test.txt', type = 'text/plain') => new w.File([data], name, { type })
  return { w, cards, txt }
}

test('the picker is outside the preview form and remains hidden when paste is the only option', t => {
  assert.equal(template.match(/workbench\/inquiry-transcript\.js/g)?.length, 1)
  for (const mode of ['noscript', 'unsupported']) {
    const { cards: [a] } = fixture(t, mode)
    assert.ok(a.file.closest('[hidden]'))
    assert.equal(a.file.form, null)
    assert.equal(a.file.hasAttribute('name'), false)
    a.text.value = '买方：直接粘贴'
    assert.equal(a.text.form.querySelector('[type=submit]').value, 'preview_owner_inquiry_assessment')
    assert.equal(a.text.value, '买方：直接粘贴')
  }
})

test('BOM and Windows lines produce reviewable literal text only in the chosen inquiry', async t => {
  const { w, cards: [a,b], txt } = fixture(t)
  const sample = '买方：SKU-A <img src=x>\r\n卖方：可以生产。'
  assert.equal(a.file.closest('[hidden]'), null)
  assert.equal(a.file.labels.length, 1)
  assert.equal(a.file.accept, '.txt')
  assert.equal(a.file.getAttribute('aria-controls'), a.text.id)
  assert.equal(a.note.getAttribute('aria-atomic'), 'true')
  a.text.form.elements.topic.value = 'SKU-A'
  a.pick(txt('\ufeff' + sample, 'transcript.TXT', ''))
  await tick()
  assert.equal(a.text.value, sample.replace('\r\n', '\n'))
  assert.equal(b.text.value, '')
  assert.equal(b.note.textContent, '')
  assert.equal(a.root.querySelector('img'), null)
  assert.match(a.note.textContent, /核对/)
  assert.equal(a.text.form.elements.topic.value, 'SKU-A')
  assert.deepEqual([...new w.FormData(a.text.form).keys()], ['event_id','buyer_label','seller_label','topic','excerpt_text'])
  a.text.value += ' 已核对'
  assert.match(new w.FormData(a.text.form).get('excerpt_text'), /已核对$/)
})

test('a nonempty draft, edits during reading and programmatic fills always win', async t => {
  const { w, cards: [a], txt } = fixture(t)
  const file = txt('new')
  let reads = 0
  const original = file.arrayBuffer.bind(file)
  file.arrayBuffer = () => { reads++; return original() }
  a.text.value = ' '
  a.pick(file)
  assert.equal(reads, 0)
  assert.equal(a.text.value, ' ')
  assert.match(a.note.textContent, /清空/)
  for (const edit of ['manual','cleared','programmatic']) {
    a.text.value = ''
    const read = Promise.withResolvers()
    a.pick({ name: 'new.txt', size: 3, arrayBuffer: () => read.promise })
    a.text.value = '手动输入'
    if (edit !== 'programmatic') a.text.dispatchEvent(new w.Event('input'))
    if (edit === 'cleared') a.text.value = ''
    read.resolve(await original())
    await tick()
    assert.equal(a.text.value, edit === 'cleared' ? '' : '手动输入')
  }
})

test('new selections and leaving the page invalidate stale success and failure', async t => {
  const { w, cards: [a,b], txt } = fixture(t)
  const stale = Promise.withResolvers()
  const failure = Promise.withResolvers()
  a.pick({ name:'a.txt', size:3, arrayBuffer: () => stale.promise })
  a.pick({ name:'b.txt', size:3, arrayBuffer: () => failure.promise })
  a.pick(txt('current'))
  await tick()
  const message = a.note.textContent
  failure.reject(new Error('ignored'))
  stale.resolve(await txt('old').arrayBuffer())
  await tick()
  assert.equal(a.text.value, 'current')
  assert.equal(a.note.textContent, message)
  b.pick(txt('abandoned'))
  w.dispatchEvent(new w.Event('pagehide'))
  await tick()
  assert.equal(b.text.value, '')
})

test('invalid, binary, empty, oversize and unreadable files fail without inserting partial data', async t => {
  const { cards:[a], txt } = fixture(t)
  let reads = 0
  for (const file of [
    txt('x','x.csv'), txt('x','x.txt','application/octet-stream'), txt(''), txt('  \r\n'),
    txt(new Uint8Array([0xc3,0x28])), txt('买方：\x00hidden'), txt('A\x1bB'),
    txt('a'.repeat(12001)), txt('😀'.repeat(6001)), txt('a'.repeat(11999)+'\n'),
    txt('x\n'.repeat(200)+'x'), txt('x\u2028'.repeat(200)+'x'),
    { name:'huge.txt', size:36004, arrayBuffer() { reads++; throw Error('large') } },
    { name:'failed.txt', size:12, arrayBuffer: async () => { throw Error('private error') } },
  ]) {
    a.note.textContent = ''
    a.pick(file)
    await tick()
    assert.equal(a.text.value,'')
    assert.ok(a.note.textContent)
    assert.doesNotMatch(a.note.textContent,/private error|failed\.txt/)
  }
  assert.equal(reads,0)
  a.pick(txt('x\n'.repeat(200)))
  await tick()
  assert.equal(a.text.value,'x\n'.repeat(200))
  a.text.value = ''
  a.pick(txt('\ufeff'+'字'.repeat(12000)))
  await tick()
  assert.equal(a.text.value.length,12000)
})
