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
  assert.deepEqual(successorOptions,{x:-960,y:0,width:960,height:800})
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
