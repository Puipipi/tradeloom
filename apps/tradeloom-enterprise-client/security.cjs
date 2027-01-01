const ENTERPRISE_PATH = '/enterprise/'
const PERSONAL_OVERVIEW_PATH = '/enterprise/workbench/panes/overview/'
const COMPANY_CHECK_FALLBACK = '无法确认织贸企业服务，请检查地址、网络和 HTTPS 证书。'
class CompanyCheckError extends Error {}
class CompanyDiscoveryUnavailableError extends CompanyCheckError {}

function normalizeServerOrigin(raw) {
  if (typeof raw !== 'string' || raw.length > 2048) throw new CompanyCheckError('服务器地址无效')
  let url
  const value = raw.trim()
  if (!value || /[\\\s]/.test(value)) throw new CompanyCheckError('请输入域名或公网 IP，可带端口')
  try { url = new URL(/^[a-z][a-z\d+.-]*:\/\//i.test(value) ? value : `https://${value}`) } catch { throw new CompanyCheckError('请输入域名或公网 IP，可带端口；IPv6 请使用方括号') }
  if (url.username || url.password) throw new CompanyCheckError('服务器地址不能包含账号或密码')
  if (url.pathname !== '/' || url.search || url.hash) throw new CompanyCheckError('服务器地址只填写协议、主机名和可选端口')
  const loopback = url.hostname === '127.0.0.1' || url.hostname === '[::1]'
  if (url.protocol !== 'https:' && !(url.protocol === 'http:' && loopback)) {
    throw new CompanyCheckError('企业服务器必须使用 HTTPS；仅允许回环地址使用 HTTP 调试')
  }
  return url.origin
}

const companyIdPattern = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i

function parseCompanyAddress(raw) {
  if (typeof raw !== 'string') throw new CompanyCheckError('请输入企业连接地址。')
  const [address, fragment, ...extra] = raw.trim().split('#')
  if (extra.length || (fragment !== undefined && (!fragment.startsWith('company=') || !companyIdPattern.test(fragment.slice(8))))) {
    throw new CompanyCheckError('企业连接地址中的公司标识无效。')
  }
  return { serverOrigin: normalizeServerOrigin(address), companyId: fragment?.slice(8).toLowerCase() || '' }
}

class CompanyMismatchError extends CompanyCheckError {
  constructor() {
    super('服务器的公司标识与已确认的信息不一致。')
  }
}

class CompanyChallengeError extends CompanyCheckError {
  constructor() {
    super('公司地址被 Cloudflare 网页验证拦截，请联系公司管理员检查个人端连接地址。')
  }
}

class CompanyRoutingError extends CompanyCheckError {
  constructor() {
    super('已连接到该地址，但未找到织贸企业服务。请联系公司管理员核对端口和服务分流。')
  }
}

class CompanyPublicConnectionError extends CompanyCheckError {
  constructor() {
    super('公司服务器的公网连接暂不可用。请联系公司管理员检查发布状态，稍后重试。')
  }
}

async function checkCompany(fetch, serverOrigin, expected = '') {
  const url = serverOrigin + '/api/connection-info/'
  let data
  try {
    const result = await fetch(url, { method: 'GET', credentials: 'omit', redirect: 'error', cache: 'no-store',
      signal: AbortSignal.timeout(15000) })
    if (result.redirected || (result.url && result.url !== url) || (result.status >= 300 && result.status < 400)) {
      throw new Error()
    }
    // Electron can leave response.url empty for a direct response. The request rejects redirects.
    if (result.headers?.get('cf-mitigated') === 'challenge') throw new CompanyChallengeError()
    if (result.status === 403) throw new CompanyCheckError('企业信息核对请求被拒绝（HTTP 403）。本次核对未发送账号或密码，请联系公司管理员确认访问权限。')
    if (result.status === 530) throw new CompanyPublicConnectionError()
    if ([502, 503, 504].includes(result.status)) {
      throw new CompanyDiscoveryUnavailableError('公司服务器暂时无法响应，请稍后重试。如果问题持续，请联系公司管理员检查服务状态。')
    }
    const html = /^text\/html(?:\s*;|$)/i.test(result.headers?.get('content-type') || '')
    if (result.status === 404 && html) throw new CompanyRoutingError()
    if (!result.ok || html) throw new Error()
    data = await result.json()
    if (data?.product !== 'tradeloom-enterprise') throw new CompanyRoutingError()
    if (data.protocol !== 1 || typeof data.companyId !== 'string'
        || !companyIdPattern.test(data.companyId) || typeof data.companyName !== 'string'
        || !data.companyName.trim() || data.companyName.length > 200) throw new Error()
  } catch (error) {
    if (error instanceof CompanyCheckError) throw error
    throw new CompanyCheckError(COMPANY_CHECK_FALLBACK)
  }
  const companyId = data.companyId.toLowerCase()
  if (expected && companyId !== expected) throw new CompanyMismatchError()
  return { serverOrigin, companyId, companyName: data.companyName.trim() }
}

function enterpriseUrl(origin) {
  return new URL(ENTERPRISE_PATH, normalizeServerOrigin(origin)).href
}

function isSameOriginRequest(requestUrl, serverOrigin) {
  try {
    const candidate = new URL(requestUrl)
    return candidate.origin === normalizeServerOrigin(serverOrigin) && ['https:', 'http:'].includes(candidate.protocol)
  } catch {
    return false
  }
}

const workbenchSurfaces = Object.freeze([
  ['records', '业务记录', PERSONAL_OVERVIEW_PATH, 'personal'],
  ['trade-operations', '业务 ERP · 订单工作台', '/enterprise/workbench/panes/trade-operations/', 'personal', '?workspace=erp'],
  ['trade-tasks', '业务 ERP · 我的待办', '/enterprise/workbench/panes/trade-tasks/', 'personal', '?workspace=erp'],
  ['products', '商品', '/enterprise/business/products/', 'personal'],
  ['customers', '客户', '/enterprise/business/customers/', 'personal'],
  ['quotations', '报价', '/enterprise/business/quotations/', 'personal'],
  ['orders', '订单与生产', '/enterprise/business/orders/', 'personal'],
  ['workflows', '业务工作流', '/enterprise/workflows/', 'personal'],
  ['deliveries', '交付版本', '/enterprise/deliveries/', 'personal'],
].map(Object.freeze))

function availableWorkbenchSurfaces(policy) {
  if (policy?.authentication?.email_verified !== true || policy.configuration_conflict !== false) return []
  return workbenchSurfaces.filter(([id, , , group]) => {
    if (policy.role === 'registrar' && id !== 'records') return false
    if (id === 'trade-operations' && policy.role !== 'owner') return false
    if (id === 'trade-tasks' && (policy.role !== 'member' || policy.capabilities?.trade_tasks !== true)) return false
    return Array.isArray(policy.workbench?.[group]) && policy.workbench[group].includes(id)
  })
}

function isPersonalNavigation(target, origin) {
  try {
    const url = new URL(target)
    if (url.origin !== origin || url.username || url.password) return false
    const pathname = decodeURIComponent(url.pathname)
    return !/^\/(?:admin|enterprise\/(?:console|local-console)|api\/enterprise\/operations)(?:\/|$)/.test(pathname)
  } catch {
    return false
  }
}

module.exports = { COMPANY_CHECK_FALLBACK, CompanyCheckError, CompanyDiscoveryUnavailableError, CompanyMismatchError, parseCompanyAddress, checkCompany, ENTERPRISE_PATH, PERSONAL_OVERVIEW_PATH, isPersonalNavigation, normalizeServerOrigin, enterpriseUrl, isSameOriginRequest, workbenchSurfaces, availableWorkbenchSurfaces }
