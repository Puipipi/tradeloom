'use strict'
const {test} = require('node:test')
const assert = require('node:assert/strict')
const {readFileSync} = require('node:fs')
const path = require('node:path')
const {runInNewContext} = require('node:vm')
const js = readFileSync(path.join(__dirname, '../static/enterprise_portal/trade-row.js'), 'utf8')

function design() {
  function input(name, label, value) {
    return Object.assign(new EventTarget(), {
      name, value, type: 'text', tagName: 'INPUT',
      closest: () => ({firstChild: {textContent: label}}),
      cloneNode: () => ({maxLength: 180, checkValidity: () => true})
    })
  }
  const item = input('item', '款号或 SKU', 'A')
  const unit = input('code', '单件条码（选填）', '0012')
  const carton = input('carton_code', '外箱条码（选填）', 'BOX-A')
  const check = {type: 'checkbox', name: 'other_barcodes', checked: true}
  const button = new EventTarget()
  const textarea = {}, status = {}
  const box = {
    querySelector: q => ({button, textarea, '[data-columns]': {}, '[role=status]': status})[q],
    after() {}
  }
  const document = {
    querySelector: q => ({'[data-paste]': box, '#step-form [name="other_barcodes"]': check})[q] || null,
    querySelectorAll: () => [item, unit, carton, check],
    createElement: () => ({dataset: {}, setAttribute() {}, scrollIntoView() {}})
  }
  runInNewContext(js, {document})
  function paste(value) {
    textarea.value = value
    button.dispatchEvent(new Event('click'))
    return status.textContent.startsWith('已填入')
  }
  return {paste, item, unit, carton, check}
}

test('Replacing either barcode by named or tab-separated paste needs fresh review', () => {
  const {paste, item, unit, carton, check} = design()
  assert.ok(paste('单件条码=12'))
  assert.equal(unit.value, '12')
  assert.equal(check.checked, false)
  check.checked = true
  assert.ok(paste('B\t\tBOX-B'))
  assert.deepEqual([item.value, unit.value, carton.value, check.checked], ['B', '12', 'BOX-B', false])
})

test('Typing or clearing either barcode invalidates only a review of a different value', () => {
  const {paste, unit, carton, check} = design()
  unit.dispatchEvent(new Event('input'))
  assert.equal(check.checked, true)
  unit.value = '00012'
  unit.dispatchEvent(new Event('input'))
  assert.equal(check.checked, false)
  check.checked = true
  unit.dispatchEvent(new Event('change'))
  assert.equal(check.checked, true)
  assert.ok(paste('外箱条码=BOX-B'))
  assert.equal(check.checked, false)
  check.checked = true
  carton.dispatchEvent(new Event('input'))
  assert.equal(check.checked, true)
  carton.value = 'BOX-A'
  carton.dispatchEvent(new Event('input'))
  assert.equal(check.checked, false)
  check.checked = true
  unit.value = ''
  unit.dispatchEvent(new Event('change'))
  assert.equal(check.checked, false)
})

test('Unchanged codes, blanks and unrelated edits retain the current decision', () => {
  const {paste, item, unit, carton, check} = design()
  assert.ok(paste('单件条码=0012'))
  assert.ok(paste('B\t\tBOX-A'))
  item.value = 'C'
  item.dispatchEvent(new Event('input'))
  assert.deepEqual([item.value, unit.value, carton.value, check.checked], ['C', '0012', 'BOX-A', true])
  check.checked = false
  assert.ok(paste('外箱条码=BOX-B'))
  assert.equal(check.checked, false)
  assert.equal(paste('客户另有非 13 位条码格式，已核对原件=on'), false)
  assert.equal(check.checked, false)
})

test('A failed paste leaves the entire row and the previous review intact', () => {
  const {paste, item, unit, carton, check} = design()
  for (const text of ['单件条码=12\n单件条码=', 'B\t12\t' + 'X'.repeat(181), '外箱条码=BOX-B\n未知=1']) {
    assert.equal(paste(text), false)
    assert.deepEqual([item.value, unit.value, carton.value, check.checked], ['A', '0012', 'BOX-A', true])
  }
})
