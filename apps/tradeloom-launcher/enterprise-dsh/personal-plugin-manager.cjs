const { createHash } = require('node:crypto')
const { exactKeys } = require('./panel-theme.cjs')

const pluginInventoryPath = '/api/pluginInventory/list'
const listBundles = '/api/pluginManager/listBundles'
const listPlugins = '/api/pluginManager/listPlugins'
const listVersions = '/api/pluginManager/listVersions'
const updateBundle = '/api/pluginManager/updateBundle'
const installBundle = '/api/pluginManager/installBundle'
const registryPath = '/api/pluginManager/registries'
const pluginPaths = new Set([pluginInventoryPath, listBundles, listPlugins, listVersions, updateBundle, installBundle, registryPath])
const npmRegistry = 'https://registry.npmjs.org/'
const trustedRegistries = new Set([npmRegistry, 'https://registry.npmmirror.com/'])
const namePattern = /^(?:@[a-z0-9][a-z0-9._-]*\/)?[a-z0-9][a-z0-9._-]*$/u
const semver = /^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$/u
const requestId = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/iu
const pluginPhases = new Set([null, 'pending', 'loading', 'active', 'failed', 'unloading'])
const availability = new Set(['installation', 'profile', 'missing'])
const restartReasons = new Set(['no-hmr', 'package-moved', 'host-module', 'unmanaged-plugin', 'module-comparison'])
const applications = new Set(['applied', 'restart-required', 'overridden', 'failed', 'cancelled'])
const typedErrors = new Set(['invalid-spec', 'not-bundle', 'unexpected-package', 'incompatible-version', 'operation-error'])

const packageName = value => typeof value === 'string' && value.length <= 214 && namePattern.test(value)
const prereleaseParts = value => value.split('+', 1)[0].split('-').slice(1).join('-').split('.').filter(Boolean)
const versionName = value => typeof value === 'string' && value.length <= 128 && semver.test(value)
  && !prereleaseParts(value).some(part => /^0[0-9]+$/.test(part))
const rowKey = value => typeof value === 'string' && value.length <= 256 && value
  ? createHash('sha256').update(value).digest('hex') : undefined
const arrays = value => Array.isArray(value) ? value : []
const validResult = value => value && typeof value === 'object' && !Array.isArray(value)

function newerVersion(candidate, installed) {
  const parts = value => [value.split(/[-+]/, 1)[0].split('.').map(BigInt), prereleaseParts(value)]
  const [version, prerelease] = parts(candidate)
  const [previous, previousPrerelease] = parts(installed)
  for (let index = 0; index < version.length; index++) {
    if (version[index] !== previous[index]) return version[index] > previous[index]
  }
  if (!prerelease.length || !previousPrerelease.length) return !prerelease.length && previousPrerelease.length > 0
  for (let index = 0; index < Math.min(prerelease.length, previousPrerelease.length); index++) {
    const left = prerelease[index], right = previousPrerelease[index]
    if (left === right) continue
    const leftNumeric = /^[0-9]+$/.test(left), rightNumeric = /^[0-9]+$/.test(right)
    if (leftNumeric && rightNumeric) return BigInt(left) > BigInt(right)
    if (leftNumeric !== rightNumeric) return !leftNumeric
    return left > right
  }
  return prerelease.length > previousPrerelease.length
}

function trustedRegistryPlan(value) {
  return exactKeys(value, ['registry', 'fallbackRegistries', 'resolved'])
    && (value.registry === null || trustedRegistries.has(value.registry))
    && (value.resolved === null || trustedRegistries.has(value.resolved))
    && Array.isArray(value.fallbackRegistries) && value.fallbackRegistries.every(registry => trustedRegistries.has(registry))
}

function projectEntry(entry) {
  const entryId = rowKey(entry?.entryId)
  if (!entryId || !packageName(entry.moduleName) || typeof entry.enabled !== 'boolean'
      || !pluginPhases.has(entry.fiberPhase)) return null
  return { entryId, moduleName: entry.moduleName, enabled: entry.enabled, fiberPhase: entry.fiberPhase }
}

function officialRegistryTarget(bundle) {
  if (!packageName(bundle?.name) || !bundle.name.startsWith('@deepseek-ai/') || bundle.official !== true
      || bundle.installed !== false || bundle.availability !== 'missing'
      || bundle.error !== undefined || bundle.readOnlyReason !== undefined) return null
  const target = bundle.installTarget
  if (!exactKeys(target, ['spec', 'version']) || !versionName(target.version)
      || target.spec !== `${bundle.name}@${target.version}`) return null
  return { spec: target.spec, version: target.version }
}

function projectBundle(bundle, manageable, installTarget) {
  if (!packageName(bundle?.name) || !availability.has(bundle.availability)) return null
  const { name, official, version, enabled, installed, optional, listedByDefault } = bundle
  const rows = arrays(bundle.rows).flatMap(row => {
    const rowId = rowKey(row?.rowId)
    if (!rowId || !packageName(row.moduleName)) return []
    const entryId = rowKey(row.entryId)
    return [{ rowId, moduleName: row.moduleName, ...(entryId ? { entryId } : {}) }]
  })
  return {
    name, official: official === true, availability: bundle.availability, installed: installed === true,
    optional: optional === true, enabled: enabled === true, rows, overrides: [], removable: false,
    ...(installTarget ? { installTarget } : { readOnlyReason: 'unaddressable' }),
    ...(typeof listedByDefault === 'boolean' ? { listedByDefault } : {}),
    ...(versionName(version) ? { version } : {}),
    ...(manageable ? { update: 'registry' } : {}),
  }
}

function projectVersions(value, installed, resolvedRegistry) {
  const refusal = { status: 'refused', problem: 'unknown', reason: '无法读取已批准仓库中的插件版本。', attempts: [] }
  if (value?.status !== 'listed' || value.installed !== installed || !Array.isArray(value.versions)) return refusal
  const registry = value.registry === null ? resolvedRegistry : value.registry
  if (!trustedRegistries.has(registry)) return refusal
  const versions = value.versions.filter(row => versionName(row?.version) && newerVersion(row.version, installed)
    && row.bundle === true && row.incompatible === undefined).map(row => ({
    version: row.version, tags: arrays(row.tags).filter(tag => ['latest', 'next', 'beta', 'alpha', 'rc'].includes(tag)),
    prerelease: row.prerelease === true || prereleaseParts(row.version).length > 0, bundle: true,
    ...(typeof row.deprecated === 'string' ? { deprecated: '此版本已弃用。' } : {}),
  }))
  // The bundled client calls an empty listing "latest". Keep blocked versions out of updateOffers.
  if (!versions.length && value.versions.some(row => versionName(row?.version) && newerVersion(row.version, installed)
      && row.bundle === true && row.incompatible?.version === row.version && versionName(row.incompatible.runtimeVersion))) {
    return { ...refusal, problem: 'not-updatable', reason: '检测到新版插件，但与当前 DSH 不兼容。请继续使用已安装的版本。' }
  }
  return {
    status: 'listed', installed, registry, versions, attempts: [],
    omitted: (Number.isSafeInteger(value.omitted) && value.omitted >= 0 ? value.omitted : 0) + value.versions.length - versions.length,
  }
}

function projectChange(value, name) {
  if (!validResult(value) || typeof value.changed !== 'boolean' || !applications.has(value.application)
      || !['install', 'remove', 'enable'].includes(value.stage)) return null
  return {
    changed: value.changed, application: value.application, stage: value.stage, target: name,
    ...(restartReasons.has(value.restartReason) ? { restartReason: value.restartReason } : {}),
    ...(value.error ? { error: { code: typedErrors.has(value.error.code) ? value.error.code : 'operation-error' } } : {}),
  }
}

// The update dialog names the requested version (or the previous one on restore).
// Do not confirm that label when the host reports a different bundle or manifest version.
function projectUpdateChange(value, name, version) {
  const change = projectChange(value, name)
  if (!change || change.application === 'failed' || change.application === 'cancelled') return change
  if ((value.bundle !== undefined && value.bundle !== name)
      || (value.version !== undefined && value.version !== version)) return null
  return change
}

function projectInstall(value, { spec, options: { expected } }) {
  const { name, version } = expected
  const change = projectChange(value, name)
  if (!change || change.stage === 'remove' || value.target !== (change.stage === 'enable' ? name : spec)
      || (value.enabled !== undefined && typeof value.enabled !== 'boolean')) return null
  const hasBundle = value.bundle !== undefined || value.version !== undefined
  const succeeded = !['failed', 'cancelled'].includes(change.application)
  if ((succeeded || hasBundle) && (value.bundle !== name || value.version !== version)) return null
  return { ...change, ...(hasBundle ? { bundle: name, version } : {}),
    ...(value.enabled === undefined ? {} : { enabled: value.enabled }) }
}

function createPersonalPluginManager() {
  let managementAvailable = false
  let mutationPending = false
  let mutationOutcomeUnknown = false
  let generation = 0
  let registryUpdateVersions = new Map()
  let catalogInstallTargets = new Map()
  const updateOffers = new Map()
  const latestReads = new Map()

  function remember(ticket, key = ticket.path) {
    latestReads.set(key, ticket)
    return ticket
  }

  function resetOffers() {
    latestReads.clear()
    registryUpdateVersions.clear()
    catalogInstallTargets.clear()
    updateOffers.clear()
  }

  function beginMutation(ticket, args) {
    mutationPending = true
    generation++
    resetOffers()
    // The unary reply settles the dialog without subscribing to raw install logs.
    return { ...ticket, generation, args, mutation: true, needsRegistryPlan: true }
  }

  function accept(path, envelope) {
    if (!exactKeys(envelope, ['type', 'rpcId', 'method', 'payload']) || !exactKeys(envelope.payload, ['args'])) return null
    const { args } = envelope.payload
    const ticket = { path, generation, args }
    if (path === pluginInventoryPath) return exactKeys(args, []) ? remember(ticket) : null
    if (!managementAvailable || mutationPending) return null
    if (path === listBundles || path === listPlugins) return exactKeys(args, []) ? remember(ticket) : null
    if (mutationOutcomeUnknown) return null
    if (path === registryPath) return catalogInstallTargets.size && exactKeys(args, []) ? ticket : null
    if (path === listVersions) {
      if (!exactKeys(args, ['name', 'options']) || !exactKeys(args.options, []) || !registryUpdateVersions.has(args.name)) return null
      updateOffers.delete(args.name)
      return remember({ ...ticket, installed: registryUpdateVersions.get(args.name), needsRegistryPlan: true,
        args: { name: args.name, options: { registry: npmRegistry } } }, args.name)
    }
    if (path === installBundle) {
      if (!exactKeys(args, ['spec', 'options']) || !exactKeys(args.options, ['requestId', 'registry', 'saveExact', 'enabled'])) return null
      const { registry, saveExact, enabled, requestId: installRequestId } = args.options
      if ((registry !== null && !trustedRegistries.has(registry)) || saveExact !== true || typeof enabled !== 'boolean'
          || typeof installRequestId !== 'string' || !requestId.test(installRequestId)) return null
      const expected = catalogInstallTargets.get(args.spec)
      if (!expected) return null
      return beginMutation(ticket, { spec: args.spec, options: { registry, saveExact, enabled, expected } })
    }
    if (path !== updateBundle || !exactKeys(args, ['name', 'version', 'options']) || !exactKeys(args.options, ['registry', 'requestId'])
        || typeof args.options.requestId !== 'string' || !requestId.test(args.options.requestId)) return null
    const offer = updateOffers.get(args.name)
    if (!offer || offer.installed !== registryUpdateVersions.get(args.name) || offer.registry !== args.options.registry
        || !offer.versions.some(version => version.version === args.version)) return null
    return beginMutation({ ...ticket, installed: offer.installed },
      { name: args.name, version: args.version, options: { registry: offer.registry } })
  }

  function dispatchArgs(ticket, registries) {
    if (ticket.path !== installBundle) return ticket.args
    const { spec, options } = ticket.args
    const registry = options.registry ?? registries?.resolved
    return trustedRegistries.has(registry) ? { spec, options: { ...options, registry } } : null
  }

  function project(ticket, value, resolvedRegistry) {
    if (ticket.generation !== generation) return null
    // Package names cannot start with '/', unlike inventory and catalog paths.
    if (!ticket.mutation && ticket.path !== registryPath) {
      const key = ticket.path === listVersions ? ticket.args.name : ticket.path
      if (latestReads.get(key) !== ticket) return null
      latestReads.delete(key)
    }
    if (ticket.path === pluginInventoryPath) {
      if (!Array.isArray(value?.entries)) return null
      managementAvailable = value.managementAvailable === true
      if (!managementAvailable) resetOffers()
      return { entries: value.entries.map(projectEntry).filter(Boolean), ...(managementAvailable ? { managementAvailable: true } : {}) }
    }
    if (!managementAvailable) return null
    if (ticket.path === registryPath) return trustedRegistryPlan(value) ? value : null
    if (ticket.path === listPlugins) {
      return Array.isArray(value) ? value.map(projectEntry).filter(Boolean)
        .map(entry => ({ ...entry, readOnlyReason: 'unaddressable' })) : null
    }
    if (ticket.path === listBundles) {
      if (!Array.isArray(value)) return null
      const eligible = new Map()
      const targets = new Map()
      const result = value.map(bundle => {
        const manageable = !mutationOutcomeUnknown && bundle?.update === 'registry' && bundle.installed === true
          && bundle.official === false && bundle.readOnlyReason === undefined && bundle.availability === 'profile'
          && packageName(bundle.name) && versionName(bundle.version)
        if (manageable) eligible.set(bundle.name, bundle.version)
        const target = !mutationOutcomeUnknown && officialRegistryTarget(bundle)
        if (target) targets.set(target.spec, { name: bundle.name, version: target.version })
        return projectBundle(bundle, manageable, target)
      }).filter(Boolean)
      registryUpdateVersions = eligible
      catalogInstallTargets = targets
      for (const [key, read] of latestReads) {
        if (read.path === listVersions && eligible.get(key) !== read.installed) latestReads.delete(key)
      }
      for (const [name, offer] of updateOffers) if (registryUpdateVersions.get(name) !== offer.installed) updateOffers.delete(name)
      return result
    }
    if (ticket.path === listVersions) {
      if (registryUpdateVersions.get(ticket.args.name) !== ticket.installed) return null
      const result = projectVersions(value, ticket.installed, resolvedRegistry)
      if (result.status === 'listed') updateOffers.set(ticket.args.name, result)
      return result
    }
    if (ticket.path === installBundle) return projectInstall(value, ticket.args)
    const { name, version } = ticket.args
    if (value?.from !== ticket.installed || value.to !== version || !['check', 'remove', 'install'].includes(value.step)) return null
    const result = projectUpdateChange(value.result, name, version)
    const restore = value.restore === undefined ? undefined : projectUpdateChange(value.restore, name, ticket.installed)
    if (!result || restore === null) return null
    return { from: value.from, to: value.to, step: value.step, result, ...(restore ? { restore } : {}) }
  }

  function finish(ticket, dispatched, settled) {
    if (!ticket.mutation) {
      const key = ticket.path === listVersions ? ticket.args.name : ticket.path
      if (latestReads.get(key) === ticket) latestReads.delete(key)
      return
    }
    mutationPending = false
    mutationOutcomeUnknown ||= dispatched && !settled
    generation++
    resetOffers()
  }

  return { accept, dispatchArgs, project, finish }
}

module.exports = { pluginInventoryPath, pluginPaths, registryPath, trustedRegistryPlan, createPersonalPluginManager }
