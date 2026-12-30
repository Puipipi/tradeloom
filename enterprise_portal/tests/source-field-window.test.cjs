'use strict'

const { test } = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { runInNewContext } = require('node:vm')

const script = readFileSync(join(__dirname, '../../workbench/static/workbench/enterprise-source-fields.js'), 'utf8')

function fixture() {
  const handlers = {}, requests = []
  const form = { isConnected: true, sheet: '1', matches: () => true }
  const select = { value: 'quantity', selectedOptions: [{ textContent: '数量' }] }
  const status = {}, input = { value: '1:A2' }
  const control = () => ({
    dataset: {}, closest() { return this }, focus() { this.focused = true },
    setAttribute() {}, removeAttribute() {}, hasAttribute() { return false },
  })
  const start = control(), apply = control(), cancel = control()
  const cells = ['1:C2', '1:C3', '1:C4', '1:C6', '1:D4'].map(id => ({
    ...control(), dataset: { intakeMapCell: id }, textContent: '37',
  }))
  const cell = cells[0]
  const byId = Object.fromEntries(cells.map(b => ['[data-intake-map-cell="' + b.dataset.intakeMapCell + '"]', b]))
  input.name = 'field_quantity'
  const elements = Object.assign([input], { namedItem: () => input })
  const mappingForm = { elements }
  const preview = {
    contains: () => true,
    querySelector: selector => ({
      ...byId,
      '[data-intake-range-start]': start,
      '[data-intake-range-apply]': apply,
      '[data-intake-range-cancel]': cancel,
      '[data-intake-field-window]': form,
      '[data-intake-field-picker]': { querySelector: () => select },
      '[data-intake-assign-field]': select,
      '[data-intake-field-status]': status,
    })[selector],
    querySelectorAll: selector => selector === '[data-intake-map-cell]' ? cells : [],
    setAttribute() {},
    replaceWith() { form.isConnected = false },
  }
  const document = {
    getElementById: id => id === 'intake-field-preview' ? preview : mappingForm,
    addEventListener: (type, fn) => { handlers[type] = fn },
  }
  runInNewContext(script, {
    document, URL, URLSearchParams, AbortController, location: { href: 'https://example.invalid/source/' },
    FormData: class { constructor(form) { return [['sheet', form.sheet]] } },
    fetch: (url, { signal }) => new Promise(resolve => requests.push({ resolve, signal })),
    DOMParser: class { parseFromString() { return { getElementById: () => preview } } },
    history: { replaceState() {} },
  })
  return {
    requests, input, status, cell, form,
    choose(sheet) { form.sheet = sheet; handlers.change({ target: { form } }) },
    click(target = cell) { handlers.click({ target }) },
    start, apply, cancel, cells, elements, select,
    changeTarget() { handlers.change({ target: select }) },
    editField() { handlers.input({ target: input }) },
    async save() {
      let blocked = false
      mappingForm.matches = () => false
      await handlers.submit({ target: mappingForm, preventDefault() { blocked = true } })
      return !blocked
    },
    submit() { return handlers.submit({ target: form, preventDefault() {} }) },
  }
}

test('a changed sheet cannot add an old coordinate, including after load failure', async () => {
  const view = fixture()
  view.choose('2')
  assert.ok(view.cell.disabled)
  view.click()
  const pending = view.submit()
  view.requests[0].resolve({ ok: false })
  await pending
  assert.match(view.status.textContent, /无法加载/)
  view.click()
  assert.equal(view.input.value, '1:A2')
  view.choose('1')
  view.click()
  assert.equal(view.input.value, '1:A2\n1:C2')
})

test('a stale pane cannot replace the grid while the latest request is pending', async () => {
  const view = fixture()
  view.choose('2')
  const first = view.submit()
  view.choose('3')
  const last = view.submit()
  assert.ok(view.requests[0].signal.aborted)
  // Simulate an already completed response whose handler runs after cancellation.
  view.requests[0].resolve({ ok: true, text: async () => '<section></section>' })
  await first
  assert.ok(view.form.isConnected)
  assert.ok(view.cell.disabled)
  view.requests[1].resolve({ ok: true, text: async () => '<section></section>' })
  await last
  assert.equal(view.form.isConnected, false)
  assert.equal(view.input.value, '1:A2')
})


test('selecting a column is explicit, sorted by row and deduplicated by address', async () => {
  const v = fixture()
  v.click(v.start)
  v.click(v.cells[2])
  v.click(v.cells[0])
  assert.equal(v.input.value, '1:A2')
  assert.equal(v.apply.hidden, false)
  assert.equal(v.apply.textContent, '添加 3 格')
  assert.equal(await v.save(), false)
  assert.ok(v.apply.focused)
  v.click(v.apply)
  assert.equal(v.input.value, '1:A2\n1:C2\n1:C3\n1:C4')
  assert.equal(await v.save(), true)
  v.click(v.start)
  v.click(v.cells[1])
  v.click(v.cells[2])
  assert.equal(v.apply.textContent, '完成')
  assert.match(v.status.textContent, /已有 2 格/)
  v.click(v.apply)
  assert.equal(v.input.value, '1:A2\n1:C2\n1:C3\n1:C4')
})

test('a gap, blank or second column cannot silently append a partial range', () => {
  for (const index of [2, 3, 4]) {
    const v = fixture()
    if (index === 2) v.cells[1].hasAttribute = key => key === 'data-intake-empty'
    v.click(v.start)
    v.click(v.cell)
    v.click(v.cells[index])
    assert.equal(v.apply.hidden, true)
    v.click(v.cancel)
    assert.equal(v.input.value, '1:A2')
    v.click()
    assert.equal(v.input.value, '1:A2\n1:C2')
  }
})

test('pending ranges cannot cross targets, sheets or field and total limits', () => {
  for (const reason of ['target', 'manual', 'sheet', 'field-limit', 'total-limit']) {
    const v = fixture()
    if (reason === 'field-limit') v.input.value = Array.from({ length: 49 }, (_, i) => '1:A' + (i + 1)).join('\n')
    if (reason === 'total-limit') v.elements.push({ name: 'field_other', value: '1:A2 '.repeat(398) })
    const old = v.input.value
    v.click(v.start)
    v.click(v.cell)
    v.click(v.cells[1])
    if (reason === 'manual') v.editField()
    if (reason === 'target') v.changeTarget()
    if (reason === 'sheet') v.choose('2')
    v.click(v.apply)
    assert.equal(v.input.value, old)
    assert.ok(v.apply.hidden)
    if (reason.endsWith('-limit')) assert.match(v.status.textContent, /本次未添加/)
  }
})
