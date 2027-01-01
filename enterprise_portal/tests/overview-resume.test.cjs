'use strict'
const {test} = require('node:test')
const assert = require('node:assert/strict')
const {readFileSync} = require('node:fs')
const path = require('node:path')
const {runInNewContext} = require('node:vm')
const source = readFileSync(path.join(__dirname, '../static/enterprise_portal/panel-snapshot.js'), 'utf8')

async function resume({open = true, marked = true, nested = false, focus = false, draft = false} = {}) {
  const events = {}
  const current = {open}
  const incoming = {open: true}
  const version = 'a'.repeat(64)
  const note = {setAttribute() {}}
  const panel = {
    isConnected: true,
    dataset: {panelVersion: version},
    before() {},
    contains: () => focus,
    querySelector(selector) {
      if (selector === 'details[data-overview-batches]') return marked ? current : null
      if (selector === 'details[open]') return nested || open ? current : null
      if (selector === 'details[open]:not([data-overview-batches])') return nested || (!marked && open) ? current : null
      return null
    },
    replaceChildren(content) { this.replaced = content.querySelector('details[data-overview-batches]') },
  }
  const document = {
    documentElement: {dataset: {tradeloomDesktop: '1'}},
    querySelector(selector) {
      if (selector === '[data-panel-version]') return panel
      if (selector.startsWith('meta')) return {content: 'revision'}
      return null
    },
    createElement(tag) {
      if (tag === 'p') return note
      return {content: {querySelector: selector => selector === 'details[data-overview-batches]' && marked ? incoming : null}}
    },
  }
  let calls = 0
  const fetch = async () => {
    calls++
    return {ok: true, status: 200, headers: {get: () => 'application/json'},
      json: async () => ({revision: 'revision', version: 'b'.repeat(64), html: '<section></section>'})}
  }
  runInNewContext(source, {window: {addEventListener(type, fn) { events[type] = fn }},
    location: {href: '/overview/'}, document, fetch, AbortController, AbortSignal})
  await events['tradeloom:resume']({detail: {preserveEdits: draft}})
  return {replaced: panel.replaced, changed: panel.dataset.panelVersion !== version, note, calls}
}

test('A default expanded overview accepts new totals and keeps the batch section open', async () => {
  const result = await resume()
  assert.ok(result.changed && result.replaced.open && result.note.hidden)
})
test('A collapsed batch section stays collapsed on refresh', async () => {
  const result = await resume({open: false})
  assert.ok(result.changed && !result.replaced.open)
})
test('Other open disclosures, focused controls and retained drafts still defer replacement', async () => {
  for (const state of [{nested: true}, {marked: false}, {focus: true}, {draft: true}]) {
    const result = await resume(state)
    assert.equal(result.changed, false)
    assert.equal(result.calls, state.draft ? 0 : 1)
    if (!state.draft) assert.equal(result.note.hidden, false)
  }
})
