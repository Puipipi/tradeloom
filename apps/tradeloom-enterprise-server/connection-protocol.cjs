'use strict'

function httpsOrigin(value) {
  if (typeof value !== 'string' || value.length > 254 || !/^https:\/\/[^\s/\\?#@]+(?:\/enterprise\/|\/)?$/i.test(value)) return null
  try {
    const url = new URL(value)
    return url.port === '0' ? null : url.origin
  } catch { return null }
}

const companyIdPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/
function validCompanyName(value) {
  return typeof value === 'string' && value === value.trim() && value.length > 0
    && [...value].length <= 80 && !/[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(value)
}

function companyInfo(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)
      || Object.keys(value).sort().join(',') !== 'companyId,companyName,product,protocol'
      || value.product !== 'tradeloom-enterprise' || value.protocol !== 1
      || typeof value.companyId !== 'string' || !companyIdPattern.test(value.companyId)
      || !validCompanyName(value.companyName)) return null
  return value
}

module.exports = { httpsOrigin, companyInfo, validCompanyName }
