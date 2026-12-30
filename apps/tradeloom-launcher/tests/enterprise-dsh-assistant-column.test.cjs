const { test } = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { runInNewContext } = require('node:vm')
const source = readFileSync(require.resolve('../stage5-source06/asar/renderer/source-shell/replica-ui/panel-interactions.js'), 'utf8')
const section = (a, b) => source.slice(source.indexOf('function ' + a + '('), source.indexOf('function ' + b + '('))

function fixture({ scale = 1, visible = true, width = 890 } = {}) {
  const row = (path, a, b, ratio) => ({ kind: 'split', path, axis: 'x', ratio,
    first: { kind: 'leaf', id: a }, second: { kind: 'leaf', id: b } })
  const tree = { kind: 'split', path: 'r', axis: 'y', ratio: .65,
    first: row('r0', 'main', 'files', 1), second: row('r1', 'preview', 'chat', .5) }
  const region = { width: width * scale, height: 530, left: 0, top: 0, right: width * scale, bottom: 530 }
  const slots = new Map([['main', 'main'], ['files', 'files'], ['preview', 'preview'], ['chat', 'assistant']])
  let expanded
  const panels = [...slots.values()].map(id => ({
    dataset: { panelId: id }, style: { setProperty(key, value) { this[key] = value } },
    querySelector: selector => visible && id === 'assistant' && selector.includes('business-assistant-tab-row'),
    classList: { contains: name => name === 'panel-expanded' && expanded && id === 'main', toggle() {} },
  }))
  const info = { panels }
  const { applyClosedPanelReflow, adjustTreeNode } = runInNewContext([
    section('treeRects', 'gridContentBounds'), section('applyClosedPanelReflow', 'updateSwappedPanelSlots'),
    section('collectTreeRegions', 'applyTreeState'), section('subtreeConstraint', 'createTreeHandle'),
    '({applyClosedPanelReflow,adjustTreeNode})',
  ].join('\n'), {
    document: { getElementById: () => ({}) }, gridContentBounds: () => region, gridScale: () => ({ x: scale, y: 1 }),
    activePanelSlots: () => slots, sceneGridGap: (_, axis) => axis === 'x' ? 8 * scale : 8,
    panelConstraint: (_, axis, property) => property.startsWith('max') ? Infinity : 0,
  })
  function widths(active) {
    expanded = active
    applyClosedPanelReflow({}, info, tree)
    return panels.map(panel => parseFloat(panel.style['--pi-reflow-width']))
  }
  return { tree, widths, move: dx => adjustTreeNode(info, tree.first, dx * scale, { tree }) }
}

test('a collapsed file column does not hide the ready assistant on vertical extension', () => {
  for (const scale of [1, 1.25, 1.5]) {
    const { tree, widths } = fixture({ scale })
    const before = widths(false)
    const active = widths(true)
    assert.deepEqual(active.slice(0, 3), before.slice(0, 3))
    assert.ok(active[3] >= 217.99 && active[3] === active[1])
    assert.deepEqual(widths(false), before)
    assert.equal(tree.first.ratio, 1)
  }
})

test('moving away from a previously pinched split starts at the visible divider', () => {
  const { tree, widths, move } = fixture()
  const start = widths(false)[1]
  move(24)
  assert.equal(tree.first.ratio, 1)
  move(-24)
  assert.ok(Math.abs(widths(false)[1] - start - 24) < .001)
  assert.equal(tree.second.ratio, .5)
})

test('no visible assistant leaves the original split free to reach either endpoint', () => {
  const { widths, move } = fixture({ visible: false })
  assert.equal(widths(false)[1], 0)
  move(-24)
  assert.ok(Math.abs(widths(false)[1] - 24) < .001)
  move(24)
  assert.equal(widths(false)[1], 0)
})

test('a smaller grid preserves the existing quarter-width file edge', () => {
  const { widths, tree } = fixture({ width: 808 })
  tree.first.ratio = .75
  assert.deepEqual(widths(false), [600, 200, 400, 400])
  assert.deepEqual(widths(true), [600, 200, 400, 200])
})
