'use strict'
const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const security = require('../security.cjs')

// Run the desktop's actual menu and navigation handlers without starting Electron.
function menuHarness (initial, origin) {
  let policy = initial
  let menu = []
  const loads = []
  const source = fs.readFileSync(path.join(__dirname, '../main.cjs'), 'utf8')
  const begin = source.indexOf('function restrictedSurface(')
  const end = source.indexOf('function configPath(', begin)
  assert.ok(begin >= 0 && end > begin)
  const context = {
    origin, url: origin + '/enterprise/',
    win: { loadURL: async url => { loads.push(url); context.url = url } }
  }
  const run = vm.runInNewContext(
    'let installedMenuState; \n' + source.slice(begin, end) +
    '\n;({refreshLocalMenu, restrictedSurface})',
    {
      ...security, path, URL, signedOut: Symbol(), SMOKE_ENTERPRISE: false,
      app: { getPath: () => '/synthetic/application.exe' },
      fs: { existsSync: () => false },
      Menu: { setApplicationMenu: items => { menu = items }, buildFromTemplate: items => items },
      currentPolicy: async () => policy, permits: () => false,
      policyContext: () => context, currentContext: c => c === context
    }
  )
  return {
    loads, context, run, setPolicy: value => { policy = value },
    entries: () => menu[0].submenu.find(k => k.label === '企业场景')?.submenu || []
  }
}

function policyFor (role, surface) {
  return {
    authentication: { email_verified: true }, configuration_conflict: false,
    role, workbench: { personal: [surface] }, capabilities: { trade_tasks: role === 'member' }
  }
}

for (const [role, route, label] of [
  ['owner', 'trade-operations', '订单工作台'], ['member', 'trade-tasks', '我的待办']
]) {
  test(role + ' opens the same-origin queue and a retained item rechecks access', async () => {
    const origin = 'https://synthetic-' + role + '.invalid:8443'
    const h = menuHarness(policyFor(role, route), origin)
    await h.run.refreshLocalMenu()
    assert.equal(h.entries().length, 1)
    const item = h.entries()[0]
    assert.equal(item.label, '业务 ERP · ' + label)
    await item.click()
    assert.deepEqual(h.loads, [origin + '/enterprise/workbench/panes/' + route + '/?workspace=erp'])
    assert.equal(h.run.restrictedSurface(h.context.url)[0], route)
    h.context.url = h.context.url.split('?')[0] + '?order=synthetic'
    if (role === 'owner') {
      h.context.url = h.context.url.replace('/trade-operations/', '/trade-shipping/')
      assert.equal(h.run.restrictedSurface(h.context.url)[0], route)
    }
    h.setPolicy(policyFor(role, 'none'))
    await h.run.refreshLocalMenu()
    assert.equal(h.entries().length, 0)
    assert.equal(h.loads[1], origin + '/enterprise/')
    await item.click()
    assert.equal(h.loads.length, 2)
  })
}
test('fixed roles, conflict, unverified sessions and stale member capability do not project ERP', () => {
  const owner = policyFor('owner', 'trade-operations')
  const worker = policyFor('member', 'trade-tasks')
  for (const p of [
    { ...owner, role: 'registrar' }, { ...owner, role: 'member' }, { ...worker, role: 'owner' },
    { ...worker, capabilities: {} }, { ...owner, configuration_conflict: true },
    { ...worker, authentication: { email_verified: false } },
    policyFor('owner', 'https://other.invalid/')
  ]) assert.deepEqual(security.availableWorkbenchSurfaces(p), [])
})
