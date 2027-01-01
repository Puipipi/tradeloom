'use strict'

const { spawn } = require('node:child_process')
const path = require('node:path')
const { httpsOrigin, companyInfo, validCompanyName } = require('./connection-protocol.cjs')

const simple = new Set(['status', 'status-console-target', 'start', 'open', 'manage-status', 'manage-start', 'manage-stop', 'manage-restart', 'company-read'])
const startupProgressOrder = Object.freeze(['runtime-files', 'runtime-packages', 'runtime-database',
  'postgresql', 'application', 'business-data', 'pages-access', 'web-service'])
const emailStates = new Set(['missing', 'inactive', 'unbound', 'pending', 'ready'])
const boolFields = ['installed', 'running', 'database_running', 'healthy', 'has_admin', 'smtp_configured', 'admin_binding_pending', 'admin_email_verified', 'binding_confirmation_required']
const primitive = (value, size) => typeof value === 'string' && value.length > 0 && value.length <= size && !/[\0\r\n]/.test(value)
const keys = (value, expected) => value && typeof value === 'object' && !Array.isArray(value)
  && Object.keys(value).length === expected.length && expected.every((key) => Object.hasOwn(value, key))
const email = (value) => primitive(value, 254) && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value)

function payloadFor(action, value) {
  if (action === 'company-save' && keys(value, ['companyName', 'sessionKey'])
    && validCompanyName(value.companyName) && typeof value.sessionKey === 'string'
    && /^[a-z0-9]{32}$/.test(value.sessionKey)) return value
  if (action === 'manage-activate-https' && (keys(value, ['origin', 'current'])
    || (keys(value, ['origin', 'current', 'cloudflare']) && value.cloudflare === true))
    && primitive(value.origin, 254) && primitive(value.current, 254)
    && httpsOrigin(value.origin) === value.origin
    && localConsoleOrigin(value.current + '/enterprise/console/') === value.current) return value
  if (simple.has(action)) {
    if (value !== undefined && value !== null) throw new Error('该操作不接受参数。')
    return ['manage-stop', 'manage-restart'].includes(action) ? { confirmed: true } : null
  }
  if (action === 'create' && primitive(value?.username, 150) && email(value.email)) {
    if (keys(value, ['username', 'email'])) return value
    if (keys(value, ['username', 'email', 'password', 'code'])
      && primitive(value.password, 4096) && /^[0-9]{8}$/.test(value.code) && typeof value.code === 'string') return value
  }
  if (action === 'mail' && value && typeof value === 'object') {
    const operation = value.operation
    if (['smtp', 'smtp-replace'].includes(operation) && keys(value, ['operation', 'smtp'])) {
      const data = value.smtp
      if (keys(data, ['host', 'port', 'security', 'username', 'password', 'from_email'])
        && primitive(data.host, 253) && /^[a-z0-9.-]+$/i.test(data.host)
        && Number.isInteger(data.port) && data.port >= 1 && data.port <= 65535
        && ['ssl', 'starttls'].includes(data.security)
        && typeof data.username === 'string' && data.username.length <= 254 && !/[\0\r\n]/.test(data.username)
        && typeof data.password === 'string' && data.password.length <= 4096 && !/[\0\r\n]/.test(data.password)
        && email(data.from_email)) return value
    }
    if (operation === 'bind-email-start' && keys(value, ['operation', 'username', 'email'])
      && primitive(value.username, 150) && email(value.email)) return value
    if (operation === 'bind-email-resend' && keys(value, ['operation', 'username'])
      && primitive(value.username, 150)) return value
    if (operation === 'bind-email-verify' && keys(value, ['operation', 'username', 'code'])
      && primitive(value.username, 150) && typeof value.code === 'string' && /^[0-9]{8}$/.test(value.code)) return value
  }
  throw new Error('操作或输入不符合服务器工作台要求。')
}

function publicResult(raw) {
  if (!raw || typeof raw !== 'object' || typeof raw.ok !== 'boolean') throw new Error('服务器后端未返回有效状态。')
  const result = { ok: raw.ok }
  const company = companyInfo(raw.company)
  if (company) result.company = company
  for (const field of boolFields) if (typeof raw[field] === 'boolean') result[field] = raw[field]
  if (emailStates.has(raw.admin_email_state)) result.admin_email_state = raw.admin_email_state
  if (email(raw.smtp_from_email)) result.smtp_from_email = raw.smtp_from_email
  if (primitive(raw.message, 900)) result.message = raw.message
  if (raw.console_target !== undefined) {
    if (typeof raw.console_target !== 'string' || !configuredConsoleOrigin(raw.console_target)) {
      throw new Error('服务器后端返回的登录地址无效。')
    }
    result.console_target = raw.console_target
  }
  if (raw.local_console_target !== undefined) {
    if (typeof raw.local_console_target !== 'string' || !localConsoleOrigin(raw.local_console_target)) {
      throw new Error('服务器后端返回的本机登录地址无效。')
    }
    result.local_console_target = raw.local_console_target
  }
  if (raw.reason === 'windows-login-recovery-enable-failed') result.reason = raw.reason
  return result
}

function createStartupOutputParser(onProgress) {
  let pending = ''
  let finished = false
  let lastStageIndex = -1
  return {
    push(chunk) {
      if (finished) return { done: true, line: null }
      pending += chunk
      for (;;) {
        const newline = pending.indexOf('\n')
        if (newline < 0) break
        let line = pending.slice(0, newline)
        pending = pending.slice(newline + 1)
        if (line.endsWith('\r')) line = line.slice(0, -1)
        if (line.length > 16384) {
          finished = true
          return { done: true, line: null }
        }
        const match = /^TL_SERVER_STAGE:([a-z-]+)$/.exec(line)
        const stageIndex = match ? startupProgressOrder.indexOf(match[1]) : -1
        if (stageIndex >= 0) {
          const previous = startupProgressOrder[lastStageIndex]
          // Warm starts skip copying. Older installers reported only runtime-files.
          const databaseStart = match[1] === 'postgresql' && (lastStageIndex === -1 || previous === 'runtime-files')
          const legacyStart = previous === 'application' && match[1] === 'web-service'
          if (stageIndex === lastStageIndex + 1 || databaseStart || legacyStart) {
            lastStageIndex = stageIndex
            try { onProgress(match[1]) } catch { /* Status observers cannot disrupt the startup result pipe. */ }
          }
          continue
        }
        finished = true
        return { done: true, line }
      }
      if (pending.length > 16384) {
        finished = true
        return { done: true, line: null }
      }
      return { done: false, line: null }
    },
    close() {
      if (finished) return { done: true, line: null }
      finished = true
      return { done: true, line: pending.length <= 16384 ? pending : null }
    },
  }
}

function backendConfig(args, root) {
  const names = new Map([['-dataroot', 'DataRoot'], ['-runtimesource', 'RuntimeSource'], ['-profileroot', 'ProfileRoot'], ['-port', 'Port'], ['-postgresport', 'PostgresPort']])
  const options = { RuntimeSource: path.join(root, 'enterprise-runtime-bundle') }
  const seen = new Set()
  for (let i = 0; i < args.length; i += 2) {
    const option = names.get(args[i].toLowerCase())
    const value = args[i + 1]
    if (!option || seen.has(option) || !primitive(value, 1000)) throw new Error('启动参数无效。')
    seen.add(option)
    if (option.endsWith('Port')) {
      if (!/^[0-9]{4,5}$/.test(value) || Number(value) < 1024 || Number(value) > 65535) throw new Error('启动端口无效。')
    } else if (!/^[a-z]:[\\/]/i.test(value) || /["<>|?*]/.test(value)) {
      throw new Error('数据与运行库目录须为本机绝对路径。')
    }
    options[option] = value
  }
  return options
}

class OwnerStartError extends Error {
  constructor(code) {
    super('未能确认老板版启动结果。')
    this.code = code
  }
}

function makeBackend(root, { ProfileRoot: _profileRoot, ...options }) {
  const system = process.env.SystemRoot
  if (!system || !path.isAbsolute(system)) throw new Error('找不到本机 PowerShell。')
  const executable = path.join(system, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
  function invoke(scriptName, args, payload, read, signal, onProgress, ownerStart = false) {
    const script = path.join(root, 'scripts', scriptName)
    return new Promise((resolve, reject) => {
      const argv = ['-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'RemoteSigned', '-File', script, ...args]
      // Windows PowerShell 5.1 can fall back to the working directory when
      // the profile's known folder is unavailable. Keep its cache out of the install.
      const local = process.env.LOCALAPPDATA
      const env = !process.env.PSModuleAnalysisCachePath && local && path.isAbsolute(local)
        ? { ...process.env, PSModuleAnalysisCachePath: path.join(local, 'Microsoft', 'Windows', 'PowerShell', 'ModuleAnalysisCache') }
        : process.env
      const child = spawn(executable, argv, { cwd: root, env, windowsHide: true, shell: false, stdio: ['pipe', 'pipe', 'ignore'], signal })
      let output = ''
      let done = false
      const timer = setTimeout(() => finish(null, true), 10 * 60 * 1000)
      const progressParser = typeof onProgress === 'function' ? createStartupOutputParser(onProgress) : null
      function finish(line, expired = false) {
        if (done) return
        done = true
        clearTimeout(timer)
        child.stdout.destroy()
        try {
          if (ownerStart && expired) throw new OwnerStartError('TL_OWNER_START_TIMEOUT')
          if (!line) throw new Error()
          resolve(read(line.trim()))
        } catch (error) {
          reject(error instanceof OwnerStartError ? error : new Error('未取得有效结果，请刷新确认服务器状态。'))
        }
      }
      child.stdout.setEncoding('utf8')
      child.stdout.on('data', (chunk) => {
        if (done) return
        if (progressParser) {
          const parsed = progressParser.push(chunk)
          if (parsed.done) finish(parsed.line)
          return
        }
        output += chunk
        const nextLine = output.indexOf('\n')
        // PostgreSQL may retain the inherited pipe after the backend exits.
        if (nextLine >= 0) finish(nextLine <= 16384 ? output.slice(0, nextLine) : null)
        else if (output.length > 16384) finish(null)
      })
      child.on('error', () => finish(null))
      child.on('close', () => finish(progressParser ? progressParser.close().line : output))
      child.stdin.on('error', () => {})
      child.stdin.end(payload ? JSON.stringify(payload) + '\n' : undefined)
    })
  }
  const backend = (action, input, onProgress) => {
    if (onProgress !== undefined && (action !== 'start' || typeof onProgress !== 'function')) {
      throw new Error('启动进度仅适用于本机服务启动。')
    }
    const args = ['-Action', action]
    for (const [key, value] of Object.entries(options)) args.push('-' + key, value)
    if (onProgress) args.push('-EmitStartupStages')
    // Bound read-only PowerShell checks without interrupting installs, restarts or writes.
    const deadline = ['status', 'status-console-target', 'manage-status', 'company-read'].includes(action)
      ? AbortSignal.timeout(20000) : undefined
    return invoke('ServerGuiBackend.ps1', args, payloadFor(action, input), (line) => publicResult(JSON.parse(line)), deadline, onProgress)
  }
  // Only called by the packaged LocalOwner main process. Never project the
  // session through publicResult or a renderer-invokable action.
  function startOwner(upgrade, onProgress) {
    const args = ['-Action', 'start', '-LocalOwnerSession']
    if (upgrade) args.push('-UpgradeLocalOwner')
    else if (typeof onProgress === 'function') args.push('-EmitStartupStages')
    for (const [key, value] of Object.entries(options)) args.push('-' + key, value)
    return invoke('ServerGuiBackend.ps1', args, upgrade ? { confirmed: true } : null, line => {
      const result = JSON.parse(line)
      if (upgrade) {
        if (result.ok !== true || result.upgraded !== true) throw new Error()
        return { upgraded: true }
      }
      if (keys(result, ['ok', 'reason']) && result.ok === false) {
        if (result.reason === 'local-owner-start-busy') throw new OwnerStartError('TL_OWNER_START_BUSY')
        if (result.reason === 'local-owner-incomplete-data') throw new OwnerStartError('TL_OWNER_INCOMPLETE_DATA')
      }
      if (result.ok === false && result.reason === 'local-owner-upgrade-required') {
        return { upgradeRequired: true }
      }
      const origin = localConsoleOrigin('http://127.0.0.1:' + result.port + '/enterprise/console/')
      if (result.ok !== true || !origin || !Number.isInteger(result.port)
          || typeof result.sessionKey !== 'string' || !/^[a-z0-9]{32}$/.test(result.sessionKey)) throw new Error()
      return { origin, sessionKey: result.sessionKey, companyId: result.companyId }
    }, undefined, onProgress, !upgrade)
  }
  backend.startLocalOwner = onProgress => startOwner(false, onProgress)
  backend.upgradeLocalOwner = () => startOwner(true)
  // Main-process only. Never register this as a renderer command.
  backend.upgradeServer = () => {
    const args = ['-Action', 'start', '-UpgradeServer']
    for (const [key, value] of Object.entries(options)) args.push('-' + key, value)
    return invoke('ServerGuiBackend.ps1', args, { confirmed: true }, line => publicResult(JSON.parse(line)))
  }
  backend.startWithProgress = onProgress => backend('start', undefined, onProgress)
  backend.statusWithConsoleTarget = () => backend('status-console-target')
  backend.databaseBackup = (request, sessionKey) => {
    const pinned = keys(request, ['jobId', 'copy']) && typeof request.jobId === 'string'
      && /^[a-f0-9]{32}$/.test(request.jobId) && ['local', 'offline'].includes(request.copy)
    const action = pinned ? 'verify' : request
    if (!['status', 'start', 'verify'].includes(action) || typeof sessionKey !== 'string' || !/^[a-z0-9]{32}$/u.test(sessionKey)) {
      return { ok: false, code: 'denied' }
    }
    const dataRoot = options.DataRoot ?? path.join(process.env.LOCALAPPDATA, 'TradeLoomEnterpriseServer')
    const directory = path.resolve(dataRoot, 'backups', 'database')
    return invoke('ServerGuiBackend.ps1', ['-Action', 'backup-' + action, '-DataRoot', dataRoot],
      pinned ? { sessionKey, jobId: request.jobId, copy: request.copy } : { sessionKey },
      line => publicBackupResult(JSON.parse(line), directory, action, pinned ? request : null),
      AbortSignal.timeout({ status: 50000, start: 210000, verify: 295000 }[action]))
  }
  backend.consoleTarget = () => {
    const args = ['-PrintUrlOnly']
    if (options.DataRoot) args.push('-DataRoot', options.DataRoot)
    return invoke('Open-ServerConsole.ps1', args, null, (line) => line, AbortSignal.timeout(20000))
  }
  backend.localConsoleTarget = async () => (await backend.statusWithConsoleTarget()).local_console_target
  backend.readNativeAccountScope = (origin, sessionKey, signal, identity = '') => {
    if (httpsOrigin(origin) !== origin || !/^[a-z0-9]{32}$/u.test(sessionKey) || signal.aborted
        || (identity && !/^\d{4,5}:\d+:\d+$/u.test(identity))) return null
    const args = ['-Action', 'native-account-scope']
    if (options.DataRoot) args.push('-DataRoot', options.DataRoot)
    return invoke('ServerGuiBackend.ps1', args, { origin, sessionKey, identity }, JSON.parse,
      AbortSignal.any([signal, AbortSignal.timeout(identity ? 4500 : 12000)]))
  }
  return backend
}

function publicBackupResult(result, directory, action, expected) {
  const validTime = value => Number.isSafeInteger(value) && value > 0 && value <= 253402300799
  if (result?.ok !== true) {
    if (result?.code === 'copy-only' && action === 'verify' && expected?.copy === 'offline'
        && result.jobId === expected.jobId && validTime(result.checkedAt)) {
      return { ok: false, code: 'copy-only', jobId: expected.jobId, checkedAt: result.checkedAt }
    }
    return { ok: false, code: ['denied', 'busy'].includes(result?.code)
      || (action === 'verify' && ['unverified', 'cleanup', 'changed', 'missing-copy', 'bad-copy'].includes(result?.code))
      ? result.code : 'failed' }
  }
  if (typeof result.directory !== 'string' || path.resolve(result.directory).toLowerCase() !== directory.toLowerCase()) {
    return { ok: false, code: 'failed' }
  }
  const archive = result.latest
  if (archive === null && action === 'status') return { ok: true, directory, latest: null }
  if ((action === 'verify' && (result.verified !== true || archive?.verifiable !== true))
      || typeof archive?.name !== 'string' || !/^tradeloom-\d{8}T\d{12}Z-[a-f0-9]{32}\.dump$/u.test(archive.name)
      || !Number.isSafeInteger(archive.bytes) || archive.bytes < 1
      || typeof archive.createdAt !== 'string'
      || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?\+00:00$/u.test(archive.createdAt)
      || !Number.isFinite(Date.parse(archive.createdAt))) {
    return { ok: false, code: 'failed' }
  }
  const latest = { name: archive.name, bytes: archive.bytes,
    createdAt: archive.createdAt, verifiable: archive.verifiable === true }
  if (archive.jobId !== undefined) {
    if (archive.jobId !== archive.name.slice(-37, -5)) return { ok: false, code: 'failed' }
    latest.jobId = archive.jobId
    if (latest.verifiable) {
      latest.creationRecorded = archive.creationRecorded === true
      latest.hasSample = latest.creationRecorded && archive.hasSample === true
      for (const key of ['localAt', 'offlineCheckedAt', 'offlineAt']) {
        const value = archive[key]
        if (value == null) continue
        if (!validTime(value)) return { ok: false, code: 'failed' }
        latest[key] = value
      }
    } else if (archive.invalidEvidence === true) latest.invalidEvidence = true
  }
  if (expected && (action !== 'verify' || latest.jobId !== expected.jobId
      || result.checkedCopy !== expected.copy || !latest[expected.copy + 'At']
      || (expected.copy === 'offline' && !latest.offlineCheckedAt))) return { ok: false, code: 'failed' }
  return { ok: true, directory, latest, ...(action === 'verify' ? { verified: true } : {}),
    ...(expected ? { checkedCopy: expected.copy } : {}) }
}

function localConsoleOrigin(value) {
  if (typeof value !== 'string' || !/^http:\/\/127\.0\.0\.1:[0-9]{4,5}\/enterprise\/console\/$/.test(value)) return null
  try {
    const url = new URL(value)
    return url.protocol === 'http:' && url.hostname === '127.0.0.1' && Number(url.port) >= 1024
      && url.pathname === '/enterprise/console/' && !url.search && !url.hash && !url.username && !url.password
      ? url.origin : null
  } catch { return null }
}

function isStartupProgressStage(stage) {
  return typeof stage === 'string' && startupProgressOrder.includes(stage)
}

function configuredConsoleOrigin(value) {
  const loopback = localConsoleOrigin(value)
  if (loopback) return loopback
  try {
    const url = new URL(value)
    return url.protocol === 'https:' && !url.username && !url.password
      && value === url.origin + '/enterprise/console/' ? url.origin : null
  } catch { return null }
}

function permitsConsoleRequest(origin, value) {
  try {
    const url = new URL(value)
    if (url.origin !== origin || url.username || url.password) return false
    if (url.pathname.startsWith('/enterprise/local-console')) return false
    if (url.pathname === '/enterprise/capabilities/') return url.search === '?ui=1' && !url.hash
    return ['/accounts/login/', '/accounts/logout/', '/enterprise/console', '/api/enterprise/records'].includes(url.pathname)
      || ['/enterprise/', '/api/enterprise/operations/', '/static/', '/admin/'].some((base) => url.pathname.startsWith(base))
  } catch { return false }
}

const isReady = (status) => status.ok === true && status.running === true && status.has_admin === true
  && status.database_running === true && status.healthy === true
  && status.smtp_configured === true && email(status.smtp_from_email) && status.admin_email_state === 'ready'

module.exports = { publicBackupResult, backendConfig, createStartupOutputParser, isStartupProgressStage, isReady, makeBackend, payloadFor, publicResult, localConsoleOrigin, configuredConsoleOrigin, permitsConsoleRequest }
