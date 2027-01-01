const test = require('node:test')
const assert = require('node:assert/strict')
const {startupPresentation} = require('../startup-presentation.cjs')
const flag = '--tradeloom-cua-secondary-inactive=-1880,40'
function environment() {
  const secondary = {id:2,workArea:{x:-960,y:0,width:960,height:800}}
  const screen = {screenToDipPoint: p => ({x:p.x/2,y:p.y/2}),
    getDisplayNearestPoint: () => secondary, getPrimaryDisplay: () => ({id:1})}
  return {screen, secondary, app:startupPresentation(['--user-data-dir=fixture',flag],()=>screen)}
}
test('manual and profile-only startup never read the screen', () => {
  assert.equal(startupPresentation(['--user-data-dir=fixture'],()=>assert.fail()),null)
  for (const flags of [[flag,flag],['--tradeloom-cua-secondary-inactive=NaN,40']])
    assert.throws(()=>startupPresentation(flags,()=>assert.fail()))
})
test('pre-show coordinates use DIPs and fit the signed secondary work area', () => {
  const {app} = environment()
  assert.deepEqual(app.options(500,600,430,560),{x:-730,y:100,width:500,height:600})
  assert.deepEqual(app.options(1440,920,900,620),{x:-960,y:0,width:960,height:800})
})
test('first and delayed windows are positioned while hidden and shown inactive until interaction', () => {
  const {app} = environment()
  const calls = []
  const win = {isVisible:()=>false,getBounds:()=>({width:500,height:600}),getMinimumSize:()=>[430,560],
    setBounds:()=>calls.push('bounds'),showInactive:()=>calls.push('inactive'),
    show:()=>calls.push('show'),focus:()=>calls.push('focus')}
  app.show(win,true)
  app.show(win,true)
  win.isVisible=()=>true
  app.show(win)
  app.setInteractive(true)
  app.show(win,true)
  assert.deepEqual(calls,['bounds','inactive','bounds','inactive','inactive','show','focus'])
  assert.deepEqual(app.options(500,600,430,560),{})
  app.setInteractive(false)
  assert.equal(app.options(500,600,430,560).x,-730)
  app.show(win)
  assert.equal(calls.at(-1),'inactive')
})
test('an authenticated successor stays on the validated secondary after startup becomes interactive', () => {
  const {app} = environment()
  app.setInteractive(true)
  assert.deepEqual(app.options(1440,920,900,620),{})
  const successorOptions = app.secondarySurface.options(1440,920,900,620)
  assert.deepEqual(successorOptions,{x:-952,y:8,width:944,height:784})
  const calls = []
  let currentBounds = successorOptions
  let visible = false
  const win = {
    isVisible:()=>visible,
    getBounds:()=>currentBounds,
    getMinimumSize:()=>[900,620],
    setBounds:value=>{currentBounds=value;calls.push('bounds')},
    showInactive:()=>{visible=true;calls.push('inactive')},
    show:()=>calls.push('show'),
    focus:()=>calls.push('focus'),
  }
  app.secondarySurface.show(win,true)
  assert.deepEqual(currentBounds,successorOptions)
  assert.deepEqual(calls,['bounds','inactive'])
  assert.equal(app.secondarySurface.inactive,true)
})
test('stale display, lost secondary, or unfit minimum dimensions fail before showing', () => {
  const {app,secondary} = environment()
  app.options(500,600,430,560)
  for (const id of [1,3]) {
    secondary.id=id
    assert.throws(()=>app.options(500,600,430,560))
  }
  secondary.id=2
  secondary.workArea.width=100
  assert.throws(()=>app.options(500,600,430,560))
})

test('a secondary workbench leaves room for window edges at 125% scaling', () => {
  const secondary = { id: 2, workArea: { x: -1536, y: 0, width: 1536, height: 864 } }
  const app = startupPresentation(['--tradeloom-cua-secondary-inactive=-600,400'], () => ({
    screenToDipPoint: ({x, y}) => ({x: x / 1.25, y: y / 1.25}),
    getPrimaryDisplay: () => ({id: 1}),
    getDisplayNearestPoint: () => secondary,
  }))
  const area = app.secondarySurface.options(1440, 920, 900, 620)
  assert.deepEqual(area, { x: -1488, y: 8, width: 1440, height: 848 })
  secondary.workArea = { x: -960, y: 0, width: 900, height: 620 }
  assert.deepEqual(app.secondarySurface.options(1440, 920, 900, 620), secondary.workArea)
})

test('node editor uses absolute canvas DIP coordinates without recentering the secondary display', () => {
  const { app } = environment()
  const calls = []
  const win = {
    isVisible: () => false, getMinimumSize: () => [280, 220],
    setBounds: rect => calls.push(rect), showInactive: () => calls.push('inactive'),
    show: () => assert.fail('must not activate'), focus: () => assert.fail('must not focus'),
  }
  const preferred = { x: -870, y: 212, width: 370, height: 270 }
  app.setInteractive(true)
  app.secondarySurface.showWithin(win, preferred)
  assert.deepEqual(calls, [preferred, 'inactive'])
  assert.deepEqual(app.secondarySurface.options(370, 270), { x: -665, y: 265, width: 370, height: 270 })
  app.secondarySurface.showWithin(win, { ...preferred, x: -1920, y: 780 })
  assert.deepEqual(calls.slice(-2), [{ ...preferred, x: -952, y: 522 }, 'inactive'])
  app.secondarySurface.showWithin(win, { ...preferred, x: 3000, y: -90, width: 1600, height: 1800 })
  assert.deepEqual(calls.slice(-2), [{ x: -952, y: 8, width: 944, height: 784 }, 'inactive'])
})

test('node editor rejects invalid bounds and revalidates the pinned monitor before showing', () => {
  const { app, secondary } = environment()
  const calls = []
  const win = {
    isVisible: () => false, getMinimumSize: () => [280, 220],
    setBounds: rect => calls.push(rect), showInactive: () => calls.push('inactive'),
  }
  const b = { x: -850, y: 93, width: 370, height: 270 }
  app.secondarySurface.options(370, 270)
  for (const invalid of [null, {}, { ...b, width: -3 }, { ...b, height: 0 }, { ...b, y: NaN }, { ...b, x: Infinity }]) {
    assert.throws(() => app.secondarySurface.showWithin(win, invalid), /Invalid secondary window bounds/)
  }
  for (const id of [1, 3]) {
    secondary.id = id
    assert.throws(() => app.secondarySurface.showWithin(win, b), /unavailable/)
  }
  secondary.id = 2
  secondary.workArea.width = 279
  assert.throws(() => app.secondarySurface.showWithin(win, b), /unavailable/)
  assert.deepEqual(calls, [])
  secondary.workArea.width = 280
  secondary.workArea.height = 220
  app.secondarySurface.showWithin(win, b)
  assert.deepEqual(calls, [{ x: -960, y: 0, width: 280, height: 220 }, 'inactive'])
})
