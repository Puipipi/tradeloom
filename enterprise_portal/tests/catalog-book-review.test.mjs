import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

class Control {
  children = []
  value = ''
  classList = { toggle() {} }
  dataset = {}
  append(...nodes) { for (const n of nodes) { n.parentElement = this; this.children.push(n) } }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes) }
  setAttribute() {}
  addEventListener() {}
  closest() { return this }
  querySelectorAll(selector) {
    if (selector === '[data-select]') return [{ dataset: { select: 'photos' } }]
    if (selector === 'input') return this.children.flatMap(node => node.children).filter(node => node.type === 'text')
    return []
  }
}

test('customer export rechecks silent changes to the reviewed output, currency, quote and unit', async () => {
  const elements = {}
  const get = id => elements[id] ??= new Control()
  const form = get('photo-form')
  form.elements = Object.fromEntries(['purpose','recipient','title','format','book','book_currency','sheet',
    'sharpness','brightness','color','edge'].map(k => [k, get(k)]))
  get('book').value = 'en'
  get('book_currency').value = 'EUR'
  runInNewContext(readFileSync(new URL('../static/enterprise_portal/catalog-images.js', import.meta.url), 'utf8'), {
    document: { getElementById: get, createElement: () => new Control() },
    Image: Control, Option: Control, AbortController, File,
    FormData: class extends FormData { constructor() { super() } },
    DataTransfer: class { items = { add() {} } },
    location: { pathname: '/fixture/' },
    fetch: async () => ({ ok: true, json: async () => ({ ok: true, rows: [{ src: 'fixture', summary: 'reviewed' }] }) }),
  })
  get('photos').files = [new File(['x'], 'internal.png')]
  get('photos').onchange()
  const inputs = get('gallery').children[0].children[3].querySelectorAll('input')
  const submit = () => {
    let blocked = false
    form.onsubmit({ submitter: get('export'), preventDefault() { blocked = true } })
    return blocked
  }
  for (const field of [inputs[5], inputs[4], get('book_currency'), get('book'),
    get('brightness'), get('sharpness'), get('color')]) {
    await get('preview').onclick()
    assert.equal(submit(), false)
    const old = field.value
    field.value = field === get('book') ? '' : 'changed'
    assert.equal(submit(), true)
    assert.equal(get('export').disabled, true)
    field.value = old
  }
  get('book').value = ''
  for (const field of [get('format'), get('edge')]) {
    await get('preview').onclick()
    assert.equal(submit(), false)
    field.value = field === get('format') ? 'png' : '1200'
    assert.equal(submit(), true)
    assert.equal(get('export').disabled, true)
  }
})
