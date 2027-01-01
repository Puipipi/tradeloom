const { createHash, randomUUID } = require('node:crypto')
const fs = require('node:fs')
const path = require('node:path')

const companyPattern = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/u
const scopePattern = /^[a-f0-9]{64}$/u
const valuePattern = /^[\x21-\x7e]{1,1024}$/u

function createLocalProviderStore(profile, encryption) {
  const available = () => encryption?.isEncryptionAvailable() === true
  const directory = path.join(fs.realpathSync(profile), 'enterprise-provider-secrets')
  function filename(origin, companyId, scope) {
    if (new URL(origin).origin !== origin || typeof companyId !== 'string' || !companyPattern.test(companyId)
        || typeof scope !== 'string' || !scopePattern.test(scope)) throw new TypeError('Invalid provider scope')
    const key = createHash('sha256').update(JSON.stringify([origin, companyId, scope])).digest('hex')
    return path.join(directory, key + '.bin')
  }
  function verifyDirectory(create) {
    if (create) {
      try { fs.mkdirSync(directory, { mode: 0o700 }) } catch (error) { if (error.code !== 'EEXIST') throw error }
    }
    try {
      if (!fs.lstatSync(directory).isDirectory() || fs.realpathSync(directory) !== directory) {
        throw new Error('Invalid provider storage directory')
      }
      return true
    } catch (error) {
      if (error.code !== 'ENOENT') throw error
      return false
    }
  }
  function present(file) {
    if (!verifyDirectory(false)) return false
    try {
      const stat = fs.lstatSync(file)
      if (!stat.isFile() || stat.nlink !== 1 || stat.size > 16384) throw new Error('Invalid provider storage file')
      return true
    } catch (error) {
      if (error.code !== 'ENOENT') throw error
      return false
    }
  }
  function decrypt(file, bytes = fs.readFileSync(file)) {
    const envelope = JSON.parse(encryption.decryptString(bytes))
    if (envelope?.scope !== path.basename(file) || typeof envelope.value !== 'string' || !valuePattern.test(envelope.value)) {
      throw new Error('Invalid provider credential')
    }
    return envelope.value
  }
  return Object.freeze({
    available,
    describe(origin, companyId, scope) {
      const file = filename(origin, companyId, scope)
      return { configured: present(file) }
    },
    read(origin, companyId, scope) {
      const file = filename(origin, companyId, scope)
      if (!present(file)) return undefined
      if (!available()) throw new Error('Provider encryption unavailable')
      return decrypt(file)
    },
    set(origin, companyId, scope, value) {
      if (typeof value !== 'string' || !valuePattern.test(value)) throw new TypeError('Invalid provider credential')
      const file = filename(origin, companyId, scope)
      if (!available()) throw new Error('Provider encryption unavailable')
      const bytes = encryption.encryptString(JSON.stringify({ scope: path.basename(file), value }))
      verifyDirectory(true)
      present(file)
      const pending = file + '.' + randomUUID() + '.tmp'
      try {
        fs.writeFileSync(pending, bytes, { flag: 'wx', mode: 0o600 })
        // Check the staged bytes against the final scope before replacing a working setting.
        const saved = fs.readFileSync(pending)
        if (!saved.length || saved.length > 16384 || !bytes.equals(saved) || decrypt(file, saved) !== value) {
          throw new Error('Provider credential verification failed')
        }
        fs.renameSync(pending, file)
      } finally { fs.rmSync(pending, { force: true }) }
    },
    unset(origin, companyId, scope) {
      const file = filename(origin, companyId, scope)
      if (present(file)) fs.unlinkSync(file)
    },
  })
}

module.exports = { createLocalProviderStore }
