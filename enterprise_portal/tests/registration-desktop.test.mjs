import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'

const require = createRequire(new URL('../../packages/tradeloom-shell/package.json', import.meta.url))
const { JSDOM } = require(process.env.TRADELOOM_DOM_MODULE || 'jsdom')
const script = readFileSync(new URL('../static/enterprise_portal/registration-tabs.js', import.meta.url), 'utf8')
const records = '<a href="#record-new">登记</a><a href="#record-log"><span>历史</span></a>'
const root = 'http://127.0.0.1/enterprise/workbench/panes/overview/?scope=mine'

function open(t, mode, fragment = '') {
  const markup = mode === 'owner'
    ? '<div class="home-page"><div class="filter-actions">' + records +
      '<a href="#owner-quote-entry-title">草稿</a><a href="#unknown">其他</a></div><section class="panel"><h2 id="owner-quote-entry-title">个人报价草稿</h2></section></div>'
    : '<div class="record-switch">' + records + '</div>'
  const { window: w } = new JSDOM(markup +
    '<section id="record-new"><textarea></textarea></section><section id="record-log">test log</section>',
    { url: root + fragment, runScripts: 'outside-only' })
  t.after(() => w.close())
  const doc = w.document
  const q = selector => doc.querySelector(selector)
  const scrolls = []
  w.HTMLElement.prototype.scrollIntoView = function () { scrolls.push(this.id) }
  w.eval(script)
  q('textarea').value = 'unsaved'
  const desktop = () => { doc.documentElement.dataset.tradeloomDesktop = '1' }
  function click(selector, opts = {}) {
    const event = new w.MouseEvent('click', {bubbles: true, cancelable: true, ...opts})
    q(selector).dispatchEvent(event)
    return event.defaultPrevented
  }
  return { w, doc, q, desktop, click, scrolls }
}

test('owner shortcuts keep all authorized sections in place, without rewriting the desktop URL', t => {
  const {w, doc, q, desktop, click, scrolls} = open(t, 'owner')
  desktop()
  for (const key of ['record-new', 'record-log', 'owner-quote-entry-title', 'record-new']) {
    const selector = 'a[href="#' + key + '"]'
    q(selector).focus()
    assert.equal(click(selector), true)
    assert.equal(doc.activeElement.id, key)
    assert.equal(scrolls.at(-1), key)
    assert.deepEqual([...doc.querySelectorAll('[aria-current="location"]')], [q(selector)])
    assert.deepEqual([...doc.querySelectorAll('[data-overview-current]')], [doc.activeElement.closest('section')])
    assert.equal(w.location.href, root)
    assert.equal(q('textarea').value, 'unsaved')
    assert.equal(q('#record-new').hidden || q('#record-log').hidden, false)
  }
  q('textarea').focus()
  assert.equal(q('[aria-current="location"], [data-overview-current]'), null)
  assert.equal(click('a[href="#unknown"]'), false)
  assert.equal(click('a', {ctrlKey: true}), false)
  q('#record-new').remove()
  assert.equal(click('a'), false)
})

test('registration-only pane keeps draft, visible section and current marker without desktop navigation', t => {
  const {w, q, desktop, click} = open(t, 'registrar', '#record-log')
  assert.equal(q('#record-new').hidden, true)
  desktop()
  for (const target of ['a', 'span', 'span', 'a']) {
    assert.equal(click(target), true)
    assert.equal(q('#record-log').hidden, target === 'a')
    assert.equal(q('#record-new').hidden, target !== 'a')
    assert.equal(q('[aria-current]').hash, target === 'a' ? '#record-new' : '#record-log')
    assert.equal(w.location.href, root + '#record-log')
    assert.equal(q('textarea').value, 'unsaved')
  }
  assert.equal(q('a[href="#owner-quote-entry-title"]'), null)
})

test('web owner keeps native links, web registration keeps its address and hashchange handling', t => {
  assert.equal(open(t, 'owner').click('span'), false)
  const {w, q, click} = open(t, 'registrar')
  assert.equal(click('span'), true)
  assert.equal(w.location.hash, '#record-log')
  w.history.replaceState(null, '', '#record-new')
  w.dispatchEvent(new w.HashChangeEvent('hashchange'))
  assert.equal(q('#record-log').hidden, true)
  assert.equal(q('textarea').value, 'unsaved')
})
