const { existsSync } = require('node:fs')
const { createHash } = require('node:crypto')
const path = require('node:path')
const { createOriginalRuntime } = require('./original-runtime-manifest.cjs')
const { startNativeHost } = require('./native-host.cjs')
const { provisionProfile, readScope } = require('./assistant-provider.cjs')
const { boundedBytes } = require('./native-host-origin-grant.cjs')
const { exactKeys } = require('./panel-theme.cjs')

function createAccountProvider({ origin, session, profileBase, ownsSession, scopeHeaders = {},
  readAccountScope = signal => readScope(session, origin, scopeHeaders, signal),
  mode = 'server', localOwnerPersonal = false, stockTools = mode === 'personal', hasLocalDeepSeekKey, readLocalDeepSeekKey,
  launchHost = startNativeHost,
  runtime = createOriginalRuntime(path.join(__dirname, 'original-runtime-stage617'), 'stage6.17'),
}) {
  if (!existsSync(path.join(runtime.root, 'release-manifest.json'))) return null
  const personalSettings = mode === 'personal' || localOwnerPersonal
  const archive = path.join(runtime.root, 'resources', 'app.asar')
  const frontendRoot = path.join(archive, 'dsh', 'node_modules', '@deepseek-ai', 'dsh-web-frontend', 'dist')
  const preloadPath = path.join(archive, 'lib', 'preload-app.cjs')

  async function scopeFor(signal) {
    if (signal.aborted || !ownsSession()) return null
    const scope = await readAccountScope(signal)
    return signal.aborted || !ownsSession() ? null : scope
  }

  function scopeProfileRoot(scope) {
    const key = mode === 'personal'
      ? createHash('sha256').update(JSON.stringify([origin, scope])).digest('hex') : scope
    return path.join(profileBase, key)
  }

  async function resolveMemoryScope({ signal, authorize, policyRevision }) {
    const current = () => !signal.aborted && ownsSession()
    const getScope = async () => current() && await authorize() ? scopeFor(signal) : null
    const first = await getScope()
    if (!current() || first?.revision !== policyRevision) return null
    const profileRoot = scopeProfileRoot(first.scope)
    const verify = async () => {
      const latest = await getScope()
      return current() && latest?.scope === first.scope && latest.revision === policyRevision
    }
    await provisionProfile(profileBase, profileRoot)
    if (!await verify()) return null
    return Object.freeze({ profileRoot, identity: first.scope, verify })
  }

  async function open({ signal, authorizeRequest, authorizeGuest, policyRevision, authorize }) {
    const current = () => !signal.aborted && ownsSession()
    const getScope = async () => current() && await authorize() ? scopeFor(signal) : null
    if (!current()) return null
    const first = await getScope()
    if (!current() || first?.revision !== policyRevision) return null
    const identity = first.scope
    const profileRoot = scopeProfileRoot(identity)
    await provisionProfile(profileBase, profileRoot)
    const sameScope = value => current() && value?.scope === identity && value.revision === policyRevision
    if (!sameScope(await getScope())) return null
    async function readAccountMemoryTag() {
      // A personal profile path includes the origin. Only the verified account identifies its owner.
      if (typeof identity !== 'string' || !/^[a-f0-9]{64}$/u.test(identity)
          || !sameScope(await getScope())) return undefined
      return createHash('sha256').update('workbench-memory-v1:' + identity).digest('hex')
    }
    async function resolveLocalDeepSeekKey() {
      if (!hasLocalDeepSeekKey?.(first.scope)) return undefined
      try {
        if (!sameScope(await getScope())) return undefined
        const key = await readLocalDeepSeekKey(first.scope, policyRevision)
        return sameScope(await getScope()) ? key : undefined
      } catch { return undefined }
    }
    async function readStock(input, requestSignal) {
      const query = new URLSearchParams({ doctype: 'Stock Entry' })
      let endpoint
      if (exactKeys(input, ['kind', 'offset']) && input.kind === 'list'
          && Number.isSafeInteger(input.offset) && input.offset >= 0) {
        endpoint = 'records'
        query.set('offset', String(input.offset))
        query.set('limit', '20')
      } else if (exactKeys(input, ['kind', 'name']) && input.kind === 'detail'
          && typeof input.name === 'string' && input.name.trim() && input.name.length <= 256) {
        endpoint = 'record'
        query.set('name', input.name)
      } else return null

      const verify = async () => !requestSignal.aborted && current()
        && await authorize() && sameScope(await scopeFor(requestSignal))
      if (!await verify()) return null
      const target = origin + '/enterprise/business/api/erpnext/' + endpoint + '?' + query
      const response = await session.fetch(target, {
        method: 'GET', redirect: 'error', cache: 'no-store', credentials: 'include', signal: requestSignal,
      })
      if (!response.ok || response.redirected || (response.url && response.url !== target)
          || !response.headers.get('content-type')?.startsWith('application/json')) return null
      const bytes = await boundedBytes(response)
      if (!bytes) return null
      const data = JSON.parse(bytes.toString('utf8'))
      if (data?.doctype !== 'Stock Entry' || (endpoint === 'records' && !Array.isArray(data.records))
          || (endpoint === 'record' && (data.data?.name !== input.name || data.external_ref?.name !== input.name))) return null
      return await verify() ? JSON.stringify(data) : null
    }
    const transport = await launchHost({
      runtime, profileRoot, signal, account: true, accountSettings: personalSettings, readAccountMemoryTag,
      verifyAccountPluginAuthority: personalSettings ? async () => sameScope(await getScope()) : undefined,
      readStock: stockTools && session?.fetch ? readStock : undefined,
      readDeepSeekKey: personalSettings && readLocalDeepSeekKey ? resolveLocalDeepSeekKey : undefined,
      authorizeRequest: request => current() && authorizeRequest(request) === true,
      authorizeGuest: (operation, event) => current() && authorizeGuest(operation, event) === true,
    })
    try {
      if (!sameScope(await getScope()) || transport.signal.aborted) {
        await transport.stop()
        return null
      }
    } catch (error) {
      await transport.stop()
      throw error
    }
    return Object.freeze({ transport, frontendRoot, preloadPath, shortcutProfile: profileRoot,
      verify: async () => sameScope(await getScope()),
      isCurrent: () => current() && !transport.signal.aborted,
    })
  }

  return Object.freeze({ open, ownsSession, resolveMemoryScope, pluginNavigation: personalSettings && runtime.release === 'stage6.17' })
}

module.exports = { createAccountProvider }
