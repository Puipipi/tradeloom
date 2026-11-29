const { existsSync } = require('node:fs')
const { createHash } = require('node:crypto')
const path = require('node:path')
const { createOriginalRuntime } = require('./original-runtime-manifest.cjs')
const { startNativeHost } = require('./native-host.cjs')
const { provisionProfile, readScope } = require('./assistant-provider.cjs')

function createAccountProvider({ origin, session, profileBase, ownsSession, scopeHeaders = {},
  readAccountScope = signal => readScope(session, origin, scopeHeaders, signal),
  mode = 'server', hasLocalDeepSeekKey, readLocalDeepSeekKey,
  launchHost = startNativeHost,
  runtime = createOriginalRuntime(path.join(__dirname, 'original-runtime-stage617'), 'stage6.17'),
}) {
  if (!existsSync(path.join(runtime.root, 'release-manifest.json'))) return null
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
    const profileRoot = scopeProfileRoot(first.scope)
    await provisionProfile(profileBase, profileRoot)
    const sameScope = value => current() && value?.scope === first.scope && value.revision === policyRevision
    if (!sameScope(await getScope())) return null
    async function resolveLocalDeepSeekKey() {
      if (!hasLocalDeepSeekKey?.(first.scope)) return undefined
      try {
        if (!sameScope(await getScope())) return undefined
        const key = await readLocalDeepSeekKey(first.scope, policyRevision)
        return sameScope(await getScope()) ? key : undefined
      } catch { return undefined }
    }
    const transport = await launchHost({
      runtime, profileRoot, signal, account: true, accountSettings: mode === 'personal',
      verifyAccountPluginAuthority: mode === 'personal' ? async () => sameScope(await getScope()) : undefined,
      readDeepSeekKey: mode === 'personal' && readLocalDeepSeekKey ? resolveLocalDeepSeekKey : undefined,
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
    return Object.freeze({ transport, frontendRoot, preloadPath,
      verify: async () => sameScope(await getScope()),
      isCurrent: () => current() && !transport.signal.aborted,
    })
  }

  return Object.freeze({ open, ownsSession, resolveMemoryScope, pluginNavigation: mode === 'personal' && runtime.release === 'stage6.17' })
}

module.exports = { createAccountProvider }
