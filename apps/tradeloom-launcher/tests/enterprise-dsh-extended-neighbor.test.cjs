const { test } = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { runInNewContext } = require('node:vm')
const source = readFileSync(require.resolve('../stage5-source06/asar/renderer/source-shell/replica-ui/panel-interactions.js'), 'utf8')
const section = (a, b) => source.slice(source.indexOf('function ' + a + '('), source.indexOf('function ' + b + '('))

function scene(projected, upper = .75, lower = .5) {
  const row = (a, b, ratio) => ({ kind: 'split', axis: 'x', ratio, first: { kind: 'leaf', id: a }, second: { kind: 'leaf', id: b } })
  const tree = { kind: 'split', axis: 'y', ratio: .65, first: row('main', 'files', upper), second: row('preview', 'chat', lower) }
  const original = JSON.stringify(tree)
  const names = ['main', 'files', 'preview', 'chat']
  const slots = new Map(names.map(id => [id, id]))
  let expanded
  const panels = names.map(id => ({
    dataset: { panelId: id, splitTreeManaged: projected ? undefined : 'true' },
    classList: {
      contains: name => name === 'panel-expanded' && expanded.includes(id),
      toggle(name, on) { if (name === 'pi-closed-reflow') this.reflow = on },
    },
    style: { setProperty(name, value) { this[name] = value } },
  }))
  const info = { sceneId: 'demo', panels }
  const apply = runInNewContext([
    section('treeRects', 'gridContentBounds'), section('applyClosedPanelReflow', 'panelsBySlot'),
    'applyClosedPanelReflow',
  ].join('\n'), {
    gridContentBounds: () => ({ left: 5, top: 83, right: 1561, bottom: 911, width: 1556, height: 828 }),
    gridScale: () => ({ x: 1, y: 1 }), sceneGridGap: () => 8, activePanelSlots: () => slots,
    resizeTrees: new Map([['demo', { tree }]]),
  })
  return (...ids) => {
    expanded = ids
    apply({}, info, projected ? tree : undefined)
    assert.equal(JSON.stringify(tree), original)
    return panels.map(panel => panel.classList.reflow
      ? ['left', 'top', 'width', 'height'].map(k => parseFloat(panel.style['--pi-reflow-' + k])) : null)
  }
}

test('projected workflow fits the assistant below files, then restores its original wider row', () => {
  const apply = scene(true)
  const initial = apply()
  const active = apply('main')
  assert.deepEqual(active[3], [1169, 541, 387, 287])
  assert.deepEqual(active.slice(0, 3), initial.slice(0, 3))
  assert.deepEqual(apply(), initial)
  for (const id of ['files', 'preview']) assert.deepEqual(apply(id), initial)
})

test('expanding the assistant leaves the native canvas visible above the preview', () => {
  for (const projected of [false, true]) {
    const apply = scene(projected)
    const initial = apply()
    const active = apply('chat')
    assert.deepEqual(active[0], [0, 0, 774, 533])
    assert.deepEqual(active.slice(1), initial.slice(1))
    assert.deepEqual(apply(), initial)
    assert.deepEqual(apply('main')[3], [1169, 541, 387, 287])
    assert.deepEqual(apply('chat'), active)
    assert.deepEqual(apply(), initial)
  }
})

test('a second vertical extension still fits the exposed workflow canvas and unwinds one layer at a time', () => {
  for (const projected of [true, false]) {
    const apply = scene(projected)
    const initial = apply()
    const chat = apply('chat')
    assert.deepEqual(chat[0], [0, 0, 774, 533])
    assert.deepEqual(apply('files', 'chat'), chat)
    assert.deepEqual(apply('files'), initial)
    assert.deepEqual(apply('files', 'chat'), chat)
    assert.deepEqual(apply('chat'), chat)
    assert.deepEqual(apply(), initial)
  }
})

test('stacked extensions respect inverted splits and never resize another expanded slot', () => {
  for (const projected of [true, false]) {
    const apply = scene(projected, .5, .75)
    const initial = apply()
    const preview = apply('preview')
    assert.deepEqual(preview[1], [1169, 0, 387, 533])
    assert.deepEqual(apply('main', 'preview'), preview)
    assert.deepEqual(apply('files', 'preview'), initial)
    assert.deepEqual(apply(), initial)
  }
})

test('inverted dividers fit only the diagonally covered native view', () => {
  for (const projected of [false, true]) {
    const apply = scene(projected, .5, .75)
    const initial = apply()
    for (const id of ['main', 'chat']) assert.deepEqual(apply(id), initial)
    const files = apply('files')
    assert.deepEqual(files[2], [0, 541, 774, 287])
    assert.deepEqual(files.filter((_, i) => i !== 2), initial.filter((_, i) => i !== 2))
    const preview = apply('preview')
    assert.deepEqual(preview[1], [1169, 0, 387, 533])
    assert.deepEqual(preview.filter((_, i) => i !== 1), initial.filter((_, i) => i !== 1))
    assert.deepEqual(apply(), initial)
  }
})

test('a divider delta smaller than the gap does not resize any neighbor', () => {
  for (const upper of [.497, .5, .503]) {
    const apply = scene(false, upper)
    for (const id of ['main', 'chat', 'files', 'preview']) assert.deepEqual(apply(id), apply())
  }
})

test('saved sibling split adjusts only the covered neighbor and drops its override when folded', () => {
  const apply = scene(false, .625, .5)
  const normal = [null, null, null, null]
  assert.deepEqual(apply(), normal)
  assert.deepEqual(apply('main'), [null, null, null, [975.5, 541, 580.5, 287]])
  assert.deepEqual(apply(), normal)
})

test('no change for aligned, near-aligned or non-overlapping columns', () => {
  for (const upper of [.45, .5, .503]) {
    const apply = scene(true, upper, .5)
    assert.deepEqual(apply('main'), apply())
  }
})
