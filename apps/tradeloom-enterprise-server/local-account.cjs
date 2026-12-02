'use strict'

const scopePath = '/enterprise/workbench/assistant-scope/'
const digest = /^[a-f0-9]{64}$/u
const djangoSessionKey = /^[a-z0-9]{32}$/u

function localAccountAuthority(origin, win, contents, pageUrl, backend) {
  const ownsSession = () => !win.isDestroyed() && !contents.isDestroyed()
    && contents.getURL() === pageUrl && contents.mainFrame.url === pageUrl
  if (/^http:\/\/127\.0\.0\.1:[1-9]\d{3,4}$/u.test(origin)) return { ownsSession }
  if (!origin.startsWith('https://') || typeof backend?.readNativeAccountScope !== 'function') return undefined

  const { hostname } = new URL(origin)
  const serviceIdentities = new WeakMap()
  async function readAccountScope(signal) {
    if (signal.aborted || !ownsSession()) return null
    const cookies = await contents.session.cookies.get({ url: origin + scopePath, name: 'sessionid' })
    if (signal.aborted || !ownsSession() || cookies.length !== 1) return null
    const [cookie] = cookies
    if (cookie.domain !== hostname || !cookie.hostOnly || cookie.path !== '/'
        || !cookie.secure || !cookie.httpOnly || typeof cookie.value !== 'string' || !djangoSessionKey.test(cookie.value)) return null
    const serviceIdentity = serviceIdentities.get(signal)
    const result = await backend.readNativeAccountScope(origin, cookie.value, signal, serviceIdentity)
    if (signal.aborted || !ownsSession() || typeof result?.scope !== 'string' || !digest.test(result.scope)
        || typeof result.revision !== 'string' || !digest.test(result.revision)
        || typeof result.identity !== 'string' || !/^\d{4,5}:\d+:\d+$/u.test(result.identity)) return null
    const anchored = serviceIdentities.get(signal)
    if (anchored && anchored !== result.identity) return null
    serviceIdentities.set(signal, result.identity)
    return { scope: result.scope, revision: result.revision }
  }
  return { ownsSession, readAccountScope }
}

module.exports = { localAccountAuthority }
