const test = require('node:test')
const assert = require('node:assert/strict')
const { createPersonalPluginManager } = require('../enterprise-dsh/personal-plugin-manager.cjs')

const name = 'fixture-preset', from = '1.0.0', to = '1.1.0'
const registry = 'https://registry.npmjs.org/'
const options = { registry, requestId: '00000001-0000-4000-8000-000000000001' }
const inventory = '/api/pluginInventory/list'
const bundles = '/api/pluginManager/listBundles'
const versions = '/api/pluginManager/listVersions'
const update = '/api/pluginManager/updateBundle'
const envelope = args => ({ type: 'client-request', rpcId: 1, method: 'fixture', payload: { args } })
const listing = { status: 'listed', installed: from, registry, versions: [{ bundle: true, version: to }] }
const applied = { stage: 'enable', application: 'applied', changed: true, target: name, bundle: name, version: to }
const failed = { stage: 'install', application: 'failed', changed: false, target: name + '@' + to, error: { code: 'operation-error' } }
const reply = (result, restore) => ({ from, to, step: 'install', result, restore })

function make() {
  const manager = createPersonalPluginManager()
  const accept = (path, args = {}) => manager.accept(path, envelope(args))
  const read = (path, value, args) => {
    const ticket = accept(path, args)
    assert.ok(ticket)
    const result = manager.project(ticket, value)
    manager.finish(ticket, true, result !== null)
    return result
  }
  read(inventory, { entries: [], managementAvailable: true })
  const catalog = version => read(bundles, [{ name, version, availability: 'profile', installed: true, official: false, update: 'registry' }])
  catalog(from)
  const args = { name, options: {} }
  const offer = value => read(versions, value, args)
  const choose = version => accept(update, { name, version, options })
  return { manager, accept, catalog, args, offer, choose }
}

function project(value) {
  const h = make()
  assert.equal(h.offer(listing).versions[0].version, to)
  const ticket = h.choose(to)
  assert.equal(ticket.installed, from)
  const result = h.manager.project(ticket, value)
  h.manager.finish(ticket, true, result !== null)
  return result
}

test('conflicting installed version cannot confirm the requested update', () => {
  assert.equal(project(reply({ ...applied, version: from })), null)
})
test('another bundle cannot confirm this update', () => {
  assert.equal(project(reply({ ...applied, bundle: 'other-preset' })), null)
})
test('conflicting restart version cannot confirm pending activation', () => {
  assert.equal(project(reply({ ...applied, application: 'restart-required', version: from })), null)
})
test('restoration must agree with the original version', () => {
  assert.equal(project(reply(failed, applied)), null)
})
test('a different bundle cannot confirm restoration', () => {
  assert.equal(project(reply(failed, { ...applied, version: from, bundle: 'other-preset' })), null)
})
test('matching, pending, failed, cancelled, restored and older optional fields keep their established projection', () => {
  assert.deepEqual(project(reply(applied)).result, { changed: true, application: 'applied', stage: 'enable', target: name })
  assert.equal(project(reply({ ...applied, version: undefined, bundle: undefined })).result.application, 'applied')
  assert.equal(project(reply({ ...applied, application: 'restart-required', restartReason: 'no-hmr' })).result.restartReason, 'no-hmr')
  assert.equal(project(reply(failed)).result.application, 'failed')
  assert.equal(project(reply({ ...failed, application: 'cancelled' })).result.application, 'cancelled')
  assert.equal(project(reply(failed, { ...applied, version: from })).restore.application, 'applied')
  assert.equal(project({ ...reply(failed), step: 'check' }).step, 'check')
  assert.equal(project({ ...reply(failed), step: 'remove', result: { ...failed, target: name, stage: 'remove' } }).step, 'remove')
})
test('version eligibility and stale catalog replies are gated before choosing', () => {
  const h = make()
  const old = h.accept(versions, h.args)
  const blocked = { bundle: true, version: '2.0.0', incompatible: { version: '2.0.0', runtimeVersion: from } }
  const seen = h.offer({ ...listing, versions: [...listing.versions, blocked, { bundle: true, version: from }] })
  assert.deepEqual(seen.versions.map(row => row.version), [to])
  assert.equal(h.manager.project(old, listing), null)
  assert.equal(h.choose(blocked.version), null)
  assert.equal(h.choose(from), null)
  h.catalog('1.0.2')
  assert.equal(h.choose(to), null)
  assert.equal(h.offer(listing).status, 'refused')
  assert.equal(h.choose(to), null)
})
test('revoked management, pending mutation and stale outer version stay denied', () => {
  const h = make()
  h.offer(listing)
  const ticket = h.choose(to)
  assert.ok(ticket)
  assert.equal(h.choose(to), null)
  h.manager.project(h.accept(inventory), { managementAvailable: false, entries: [] })
  assert.equal(h.manager.project(ticket, reply(applied)), null)
  assert.equal(project({ ...reply(applied), to: '2.0.0' }), null)
  assert.equal(project({ ...reply(applied), from: '0.1.0' }), null)
})
