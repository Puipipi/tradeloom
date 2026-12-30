import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

const script = readFileSync(new URL('../../workbench/static/workbench/customer-outreach-review.js', import.meta.url), 'utf8')

function fixture(initial = '') {
  class Element {
    value = ''
    textContent = ''
    children = []
    handlers = {}
    addEventListener(key, fn) { this.handlers[key] = fn }
    append(...nodes) { this.children.push(...nodes) }
    replaceChildren() { this.children = [] }
    select() { this.selected = true }
    set innerHTML(_) { assert.fail('No markup from draft text') }
  }
  const nodes = Object.fromEntries(['text', 'check', 'note', 'results'].map(key => ['[data-review-' + key + ']', new Element()]))
  const input = nodes['[data-review-text]']
  input.value = initial
  const root = { hidden: true, querySelector: key => nodes[key] }
  const window = new Element()
  const document = {
    querySelector(key) { assert.equal(key, '[data-outreach-review]'); return root },
    createElement(tag) { return Object.assign(new Element(), { tag }) },
  }
  // Only the review panel is visible. There is no form, storage, clipboard or network API.
  runInNewContext(script, { document, window }, { timeout: 1000 })
  assert.equal(root.hidden, false)
  const results = nodes['[data-review-results]']
  function check() {
    nodes['[data-review-check]'].handlers.click()
    return results.children.map(row => row.children[0].children[0].value)
  }
  return { input, window, check, results, note: nodes['[data-review-note]'] }
}

test('copyable suggestions distinguish loading, destination and delivery without choosing an edition', () => {
  for (const [term, point] of [['FOB', 'port of loading'], ['CIF', 'port of destination'],
    ['EXW', 'place of delivery'], ['DAP', 'place of destination']]) {
    const f = fixture('Terms: ' + term + '.')
    const [suggestion] = f.check()
    assert.ok(suggestion.includes(term) && suggestion.includes(point))
    assert.doesNotMatch(suggestion, /\d/)
    const box = f.results.children[0].children[0].children[0]
    assert.equal(box.readOnly, true)
    box.handlers.focus()
    assert.ok(box.selected)
    box.selected = false
    box.handlers.click()
    assert.ok(box.selected)
  }
})

test('review clarifies units, currency and time without supplying commercial facts', () => {
  const original = 'MOQ: 2000. Unit price $3.55. Lead time: 20 days. FOB. FOB.'
  const f = fixture(original)
  const results = f.check()
  assert.equal(results.length, 4)
  assert.deepEqual(f.check(), results)
  assert.match(results.join(' '), /minimum order quantity/)
  assert.match(results.join(' '), /currency/)
  assert.match(results.join(' '), /lead time/)
  assert.doesNotMatch(results.join(' '), /USD|\d|Shanghai|deposit/i)
  assert.equal(f.input.value, original)
})

test('no automatic clearance, no change to specific terms or matches inside words', () => {
  const f = fixture('FOB Ningbo, Incoterms® 2020. USD 2 per metre. MOQ: 500 metres. ' +
    'Lead time: 14 days after sample approval. MyFOBCode. US$3.')
  assert.deepEqual(f.check(), [])
  assert.match(f.note.textContent, /人工/)
})

test('clarity alternatives for the generated ribbon intro and a vague follow-up preserve the source', () => {
  const text = "I'd like to introduce satin ribbon. Which sizes or colours would you like to see?"
  const f = fixture(text)
  assert.match(f.check().join(' '), /ribbon widths and colours/)
  assert.equal(f.input.value, text)
  f.input.value = 'Please kindly revert back ASAP. <img src=x onerror=bad()>'
  f.input.handlers.input()
  assert.equal(f.results.children.length, 0)
  assert.equal(f.note.textContent, '')
  const words = f.check().join(' ')
  assert.match(words, /reply/i)
  assert.match(words, /when you expect to reply/i)
  assert.doesNotMatch(words, /img|<|onerror/)
  f.window.handlers.pagehide()
  assert.equal(f.input.value, '')
  assert.equal(f.results.children.length, 0)
})

test('an update and a common closing error get usable alternatives without changing names', () => {
  const f = fixture('Would you like updated specifications or sample information for <Private>?\n' +
    'We look forward to hear from you.')
  const suggestions = f.check()
  assert.equal(suggestions.length, 2)
  assert.match(suggestions.join(' '), /or both\?/)
  assert.ok(suggestions.includes('We look forward to hearing from you.'))
  assert.doesNotMatch(suggestions.join(' '), /Private/)
  assert.deepEqual(fixture('I look forward to hearing from you.').check(), [])
})

test('the reviewer will not infer terms from an explicit currency or convert a specific price', () => {
  const f = fixture('Price USD $2.50 per piece. MOQ 12 rolls. CIF Oslo, Incoterms 2010.')
  assert.deepEqual(f.check(), [])
  assert.match(fixture('Blue and $2 per piece.').check().join(' '), /currency/)
})

test('blank and oversized reviews produce no suggestions', () => {
  for (const text of ['   ', 'FOB. ' + 'a'.repeat(4001)]) {
    const f = fixture(text)
    assert.deepEqual(f.check(), [])
    assert.ok(f.note.textContent.length)
  }
})
