'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const { startupPresentation } = require('../startup-presentation.cjs')

const flag = '--tradeloom-cua-secondary-inactive=-1880,40'

function environment() {
  const secondary = { id: 2, workArea: { x: -960, y: 0, width: 960, height: 800 } }
  const screen = {
    screenToDipPoint: point => ({ x: point.x / 2, y: point.y / 2 }),
    getDisplayNearestPoint: () => secondary,
    getPrimaryDisplay: () => ({ id: 1 }),
  }
  return { secondary, app: startupPresentation([flag], () => screen) }
}

test('manual startup does not expose or resolve a secondary surface', () => {
  assert.equal(startupPresentation([], () => assert.fail('manual startup must not query displays')), null)
})

test('cooperative secondary surface stays placed and inactive during app interaction', () => {
  const { app } = environment()
  const calls = []
  const win = {
    isVisible: () => false,
    getBounds: () => ({ width: 650, height: 720 }),
    getMinimumSize: () => [0, 0],
    setBounds: bounds => calls.push(['bounds', bounds.x, bounds.y]),
    showInactive: () => calls.push(['inactive']),
    show: () => calls.push(['show']),
    focus: () => calls.push(['focus']),
  }

  assert.deepEqual(app.secondarySurface.options(650, 720), { x: -805, y: 40, width: 650, height: 720 })
  app.setInteractive(true)
  assert.deepEqual(app.options(650, 720), {}, 'the existing interactive option behavior remains unchanged')
  assert.deepEqual(app.secondarySurface.options(650, 720), { x: -805, y: 40, width: 650, height: 720 })
  app.show(win, true)
  app.secondarySurface.show(win)
  assert.deepEqual(calls, [
    ['show'], ['focus'], ['bounds', -805, 40], ['inactive'],
  ])
})
