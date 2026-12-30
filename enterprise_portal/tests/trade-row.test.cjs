'use strict'
const {test} = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const {readFileSync} = require('node:fs')
const {runInNewContext} = require('node:vm')
const js = readFileSync(path.join(__dirname,'../static/enterprise_portal/trade-row.js'),'utf8')
function paste(input, labels = ['Units','Note']) {
  let click
  const status = {}
  const box = {querySelector: q => ({
    '[data-columns]': {}, '[role=status]': status, button: {addEventListener(event,fn){click = fn}},
    textarea: {value:input}
  }[q]),after(){}}
  const fields = labels.map((label,i)=>({
    name: ['units','note'][i], type:'text',tagName:'INPUT',value:'old',
    closest(){return {firstChild:{textContent:label}}},
    cloneNode(){return {value:'',maxLength:-1,checkValidity(){return true}}}
  }))
  const document = {querySelector:q => q === '[data-paste]' ? box : null, querySelectorAll:()=>fields,
    createElement:()=>({dataset:{},setAttribute(){},scrollIntoView(){}})}
  runInNewContext(js,{document})
  click()
  return [status.textContent.includes('已填入'),fields[0].value,fields[1].value]
}
test('Named and TSV controls only fill the requested fields',()=>{
  assert.deepEqual(paste('Units=7\n'),[true,'7','old'])
  assert.deepEqual(paste('7\t\n'),[true,'7','old'])
  assert.deepEqual(paste('7\tA\n3\tB'),[false,'old','old'])
  assert.deepEqual(paste('Units=7\nUnits=8'),[false,'old','old'])
})
test('Reject named duplicates before any write, including blank values in either order',()=>{
  for (const values of ['Units=\nUnits=7','Units=7\nUnits=',' Units =\nUnits=','Units=7\nUnits=8']) {
    assert.deepEqual(paste('Note=New\n'+values),[false,'old','old'])
  }
  assert.deepEqual(paste('Units=\nNote=New'),[true,'old','New'])
  assert.deepEqual(paste('Note=New',['Note','Note']),[false,'old','old'])
  assert.deepEqual(paste('7\tNew',['Note','Note']),[true,'7','New'])
})

test('A failed repeat paste clears the previous success message without changing the row', () => {
  let click, banner
  const status = {}, textarea = {}
  const box = {
    querySelector: q => ({'[data-columns]': {}, '[role=status]': status, textarea,
      button: {addEventListener(event, fn) { click = fn }}}[q]),
    parentElement: {querySelector: q => q === '[data-paste-result]' ? banner : null},
    after(node) { banner = node }
  }
  const field = {
    name: 'units', type: 'text', tagName: 'INPUT', value: 'old',
    closest: () => ({firstChild: {textContent: 'Units'}}),
    cloneNode: () => ({maxLength: 8, checkValidity: () => true})
  }
  const document = {
    querySelector: q => q === '[data-paste]' ? box : null, querySelectorAll: () => [field],
    createElement: () => ({dataset: {}, setAttribute() {}, scrollIntoView() {}, remove() { banner = null }})
  }
  runInNewContext(js, {document})
  function fill(value) { box.open = true; textarea.value = value; click() }
  for (const bad of ['Units=\nUnits=8', '7\tB\n3\tD', 'Units=123456789', 'Units=']) {
    fill('Units=7')
    assert.match(banner.textContent, /已填入 1 项/)
    assert.equal(box.open, false)
    fill(bad)
    assert.equal(field.value, '7')
    assert.equal(box.open, true)
    assert.doesNotMatch(status.textContent, /已填入 1 项/)
    assert.ok(!banner, 'previous success remains after ' + bad)
  }
  fill('Units=9')
  assert.equal(field.value, '9')
  assert.match(banner.textContent, /已填入 1 项/)
})
