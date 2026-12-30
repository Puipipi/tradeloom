const { test } = require('node:test')
const assert = require('node:assert/strict')
const { createPersonalPluginManager } = require('../enterprise-dsh/personal-plugin-manager.cjs')

function fixture() {
  const manager = createPersonalPluginManager()
  const read = (method, args = {}) => manager.accept('/api/' + method, {
    type: 'client-request', method, rpcId: 'read', payload: { args },
  })
  const inventory = () => read('pluginInventory/list')
  const bundles = () => read('pluginManager/listBundles')
  const versions = name => read('pluginManager/listVersions', { name, options: {} })
  const registry = 'https://registry.npmjs.org/'
  const update = (name, version) => read('pluginManager/updateBundle', {
    name, version, options: { registry, requestId: '00000000-0000-4000-8000-000000000001' },
  })
  const list = version => ({ status: 'listed', installed: '1.0.0', registry, versions: [{ version, bundle: true }] })
  const catalog = ['first', 'second'].map(name => ({ name, installed: true, official: false,
    availability: 'profile', version: '1.0.0', update: 'registry' }))
  const enable = { entries: [], managementAvailable: true }
  manager.project(inventory(), enable)
  manager.project(bundles(), catalog)
  return { manager, inventory, bundles, versions, update, list, catalog, enable }
}

test('a late inventory cannot undo the latest read-only state', () => {
  const { manager, inventory, bundles, enable } = fixture()
  const old = inventory()
  manager.project(inventory(), { entries: [] })
  assert.equal(manager.project(old, enable), null)
  assert.equal(bundles(), null)
})

test('out-of-order bundle replies cannot bring a removed package back', () => {
  const { manager, bundles, versions, catalog } = fixture()
  const old = bundles()
  manager.project(bundles(), catalog.slice(1))
  assert.equal(manager.project(old, catalog), null)
  assert.equal(versions('first'), null)
  assert.ok(versions('second'))
})

test('version checks are independent per package and the last refresh wins', () => {
  const { manager, versions, list, update } = fixture()
  const first = versions('first')
  const second = versions('second')
  manager.project(versions('first'), list('1.3.0'))
  assert.equal(manager.project(second, list('1.4.0')).status, 'listed')
  assert.equal(manager.project(first, list('1.1.0')), null)
  assert.equal(update('first', '1.1.0'), null)
  assert.ok(update('first', '1.3.0'))
})

test('prerelease labels survive missing registry flags, excluding build metadata and invalid numbers', () => {
  const { manager, versions, list, update } = fixture()
  const response = list('1.2.0-rc.2')
  response.versions.push(
    { version: '1.2.0-rc.01', bundle: true },
    { version: '1.2.0-01a', bundle: true, prerelease: false },
    { version: '1.2.0+build-01', bundle: true },
    { version: '1.0.0+change', bundle: true },
    { version: '1.0.0-beta.1', bundle: true },
  )
  const result = manager.project(versions('first'), response)
  assert.deepEqual(result.versions.map(row => [row.version, row.prerelease]), [
    ['1.2.0-rc.2', true], ['1.2.0-01a', true], ['1.2.0+build-01', false],
  ])
  assert.equal(result.omitted, 3)
  assert.equal(update('first', '1.2.0-rc.01'), null)
  assert.ok(update('first', '1.2.0-rc.2'))
})

test('incompatible-only plugin listings do not claim latest or retain a previous offer', () => {
  const { manager, versions, list, update } = fixture()
  const answer = list('1.2.0')
  answer.versions[0].incompatible = {
    name: 'first', version: '1.2.0', runtimeVersion: '0.2.2-rc.3',
    requirements: { 'engines.dsh': '>=0.4.0-rc.1' }, diagnostic: 'private-detail',
  }
  assert.equal(manager.project(versions('first'), list('1.1.0')).status, 'listed')
  const blocked = manager.project(versions('first'), answer)
  assert.equal(blocked.status, 'refused')
  assert.equal(blocked.problem, 'not-updatable')
  assert.match(blocked.reason, /不兼容/)
  assert.doesNotMatch(JSON.stringify(blocked), /private-detail|engines|0\.4\.0/)
  assert.equal(update('first', '1.2.0'), null)
  assert.equal(update('first', '1.1.0'), null)
  assert.deepEqual(manager.project(versions('first'), { ...answer, versions: [] }).versions, [])
  const mixed = manager.project(versions('first'), { ...answer, versions: [...answer.versions, ...list('1.1.0').versions] })
  assert.equal(mixed.omitted, 1)
  assert.deepEqual(mixed.versions.map(row => row.version), ['1.1.0'])
  assert.equal(update('first', '1.2.0'), null)
  assert.ok(update('first', '1.1.0'))
})
