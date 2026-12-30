import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

const script = readFileSync(new URL('../static/enterprise_portal/catalog-images.js', import.meta.url), 'utf8')
const file = (name, bytes) => new File([bytes], name + '.png', { type: 'image/png' })

function batch() {
  let chooser, focus, preview
  class Control {
    value = ''
    children = []
    classList = { toggle() {} }
    listeners = {}
    append(...nodes) { for (const n of nodes) { n.parentElement = this; this.children.push(n) } }
    replaceChildren(...nodes) { this.children = []; this.append(...nodes) }
    set textContent(value) { this.text = value; this.children = [] }
    get textContent() { return this.text }
    setAttribute() {}
    addEventListener(name, listener) { this.listeners[name] = listener }
    closest() { return this }
    focus() { focus = this }
    click() { if (this.type === 'file') chooser = this }
    querySelectorAll(selector) {
      if (selector === '[data-select]') return [{ dataset: { select: 'photos' } }]
      if (selector === 'input') return this.children.flatMap(n => n.children).filter(n => n.type === 'text')
      return []
    }
  }
  const nodes = {}
  const get = id => nodes[id] ??= new Control()
  const form = get('photo-form')
  form.elements = Object.fromEntries(['purpose','recipient','title','format','book','book_currency','sheet','columns'].map(k => [k, get(k)]))
  get('sheet').checked = true
  get('columns').value = '2'
  const cards = () => get('gallery').children
  const captions = () => cards().map(card => card.children.find(n => n.name === 'caption'))
  const fields = () => cards().map(card => card.children[3].querySelectorAll('input'))
  const replaceButton = i => cards()[i].children.at(-1).children[0]
  runInNewContext(script, {
    document: { getElementById: get, createElement: () => new Control() },
    Image: Control, Option: Control, File, AbortController, location: { pathname: '/fixture/' },
    FormData: class extends FormData {
      constructor() {
        super()
        for (const name of ['purpose', 'recipient']) if (!get(name).disabled) this.append(name, get(name).value)
        for (const c of [...captions(), ...fields().flat()]) if (!c.disabled) this.append(c.name, c.value)
      }
    },
    DataTransfer: class { files = []; items = { add: f => this.files.push(f) } },
    async fetch(url, { body }) {
      preview = body
      const rows = await Promise.all(body.getAll('images').map(async f =>
        (await f.text()) === 'broken' ? { error: 'broken' } : { src: 'preview', output: f.name }))
      const ok = !rows.some(r => r.error)
      return { ok: true, json: async () => ({ rows, ok, sheet: ok ? 'proof' : undefined }) }
    },
  })
  get('photos').files = [file('same', 'red'), file('bad', 'broken'), file('same', 'blue')]
  get('photos').onchange()
  return {
    get, captions, fields,
    edit(i, text) {
      const target = captions()[i]
      target.value = text
      const event = { target }
      target.oninput?.(event)
      target.listeners.input?.(event)
      form.listeners.input(event)
    },
    replace(i, f) {
      replaceButton(i).onclick()
      chooser.files = [f]
      chooser.onchange()
    },
    async preview() { await get('preview').onclick(); return preview },
    jump() { get('notice').children[0].onclick(); assert.equal(focus, replaceButton(1)) },
    submit() {
      let sent = true
      form.onsubmit({ submitter: get('export'), preventDefault() { sent = false } })
      return sent
    },
  }
}

test('a second failed photo never turns a typed caption back into a filename', async () => {
  const b = batch()
  b.edit(1, 'SKU-02')
  for (const retry of [file('SKU-02', 'broken'), file('internal-replacement', 'green')]) {
    await b.preview()
    assert.equal(b.submit(), false)
    b.jump()
    b.replace(1, retry)
    assert.equal(b.captions()[1].value, 'SKU-02')
    assert.equal(b.submit(), false)
  }
  const preview = await b.preview()
  assert.deepEqual(preview.getAll('caption'), ['same', 'SKU-02', 'same'])
  assert.equal(b.submit(), true)
  for (const files of [preview.getAll('images'), b.get('images').files]) {
    assert.deepEqual(files.map(f => f.name), ['same.png', 'internal-replacement.png', 'same.png'])
    assert.deepEqual(await Promise.all(files.map(f => f.text())), ['red', 'green', 'blue'])
  }
})

test('a restored contact sheet caption after retry needs fresh review before export', async () => {
  const b = batch()
  b.replace(1, file('clean', 'green'))
  assert.equal(b.captions()[1].value, 'clean')
  b.edit(1, 'approved')
  const preview = await b.preview()
  assert.equal(preview.getAll('caption')[1], 'approved')
  assert.equal(b.submit(), true)
  b.captions()[1].value = 'unreviewed'
  assert.equal(b.submit(), false, 'unreviewed caption must not reach export')
  assert.equal(b.get('proof').hidden, true)
  assert.equal(b.get('export').disabled, true)
  assert.equal((await b.preview()).getAll('caption')[1], 'unreviewed')
  assert.equal(b.submit(), true)
})

test('sheet title, column changes and disabling the sheet cannot reuse the reviewed layout', async () => {
  const b = batch()
  b.replace(1, file('clean', 'green'))
  for (const change of [() => { b.get('title').value = 'unreviewed' },
    () => { b.get('columns').value = '3' }, () => { b.get('sheet').checked = false }]) {
    await b.preview()
    assert.equal(b.submit(), true)
    change()
    assert.equal(b.submit(), false)
  }
})

test('supplier preview needs one recipient and cannot authorize a different or unmarked copy', async () => {
  const b = batch()
  const edit = (name, value) => {
    const target = b.get(name)
    target.value = value
    b.get('photo-form').listeners.input({ target })
  }
  b.replace(1, file('clean', 'green'))
  edit('purpose', 'quote')
  edit('recipient', '   ')
  assert.equal(await b.preview(), undefined, 'do not upload until a recipient is entered')
  assert.equal(b.submit(), false)
  assert.match(b.get('notice').textContent, /收件单位/)
  for (const purpose of ['quote', 'sample']) {
    edit('purpose', purpose)
    edit('recipient', 'Factory-A')
    assert.equal(b.submit(), false)
    assert.equal(b.get('preview').textContent, '预览水印版')
    const body = await b.preview()
    assert.deepEqual(body.getAll('purpose'), [purpose])
    assert.deepEqual(body.getAll('recipient'), ['Factory-A'])
    assert.match(b.get('notice').textContent, /Factory-A/)
    assert.equal(b.get('export').textContent, '导出水印 ZIP')
    assert.equal(b.submit(), true)
    b.get('recipient').value = 'Factory-B'
    assert.equal(b.submit(), false)
    await b.preview()
    assert.match(b.get('notice').textContent, /Factory-B/)
  }
  edit('purpose', '')
  assert.equal(b.get('recipient').value, '')
  assert.equal(b.submit(), false)
  assert.equal(b.get('proof').hidden, true)
  assert.equal((await b.preview()).has('recipient'), false)
  assert.equal(b.get('export').textContent, '导出无水印 ZIP')
  assert.equal(b.submit(), true)
})

test('supplier copies omit internal captions and recheck the recipient after retry', async () => {
  const b = batch()
  b.edit(1, 'internal memo')
  b.get('purpose').value = 'exclusive'
  b.get('recipient').value = 'Supplier 1'
  await b.preview()
  assert.equal(b.submit(), false)
  b.replace(1, file('clean', 'green'))
  const preview = await b.preview()
  assert.deepEqual(preview.getAll('caption'), [])
  assert.equal(b.submit(), true)
  b.get('recipient').value = 'Supplier 2'
  assert.equal(b.submit(), false)
  assert.equal(b.get('export').disabled, true)
})

test('explicitly typing the original filename stem keeps it even on a single retry', () => {
  const b = batch()
  b.edit(1, 'manual')
  b.edit(1, 'bad')
  b.replace(1, file('fixed', 'green'))
  assert.equal(b.captions()[1].value, 'bad')
})

test('replacing one failed catalog photo keeps its offer and the surrounding offers in place', async () => {
  const b = batch()
  b.get('book').value = 'en'
  b.get('book_currency').value = 'USD'
  b.fields().forEach((row, i) => {
    const values = ['P' + i, 'Ribbon', '20 mm', '10', 'pc', String(11 * (i + 1))]
    row.forEach((field, j) => { field.value = values[j] })
  })
  const failed = await b.preview()
  assert.equal(b.submit(), false)
  b.replace(1, file('clean', 'green'))
  const reviewed = await b.preview()
  for (const body of [failed, reviewed]) {
    assert.deepEqual(body.getAll('book_code'), ['P0', 'P1', 'P2'])
    assert.deepEqual(body.getAll('book_price'), ['11', '22', '33'])
    assert.deepEqual(body.getAll('caption'), [])
  }
  assert.equal(b.submit(), true)
  b.fields()[1][5].value = '100'
  assert.equal(b.submit(), false)
})
