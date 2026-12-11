// Synthetic-account acceptance through the production Personal Electron IPC.
// This runner is limited to the isolated local fixture used by the QA ledger.
const { app, BrowserWindow } = require('electron')
const fs = require('node:fs')
const path = require('node:path')
const { createHash } = require('node:crypto')
const { fileURLToPath } = require('node:url')

const args = process.argv.slice(process.argv.indexOf('--') + 1)
function arg(name) { const i = args.indexOf(name); return i < 0 ? null : args[i + 1] }
function option(name) { return process.argv.find(value => value.startsWith(name + '='))?.slice(name.length + 1) || null }

const credentialsFile = arg('--credentials-file')
const evidenceFile = arg('--result-file')
const qaRootValue = option('--enterprise-qa-root')
const productionMainValue = option('--production-main')
const label = arg('--account') || 'registrar'
const codeStdinMode = process.argv.includes('--code-stdin')
const codeFileMode = process.argv.includes('--code-file')
const qaRoot = qaRootValue ? path.resolve(qaRootValue) : ''
const productionMain = productionMainValue ? path.resolve(productionMainValue) : path.resolve(__dirname, '..', 'main.cjs')
const productionDir = path.dirname(productionMain)
if (!fs.existsSync(productionMain) || path.basename(productionMain).toLowerCase() !== 'main.cjs') {
  throw new Error('production main must be an existing main.cjs file')
}
const securityModule = path.join(productionDir, 'security.cjs')
if (!fs.existsSync(securityModule)) throw new Error('production main security module is missing')
const { normalizeServerOrigin } = require(securityModule)
const origin = normalizeServerOrigin(arg('--server-origin') || '')
const editionMarkerPath = path.join(productionDir, 'edition.json')
const edition = fs.existsSync(editionMarkerPath) ? JSON.parse(fs.readFileSync(editionMarkerPath, 'utf8')).edition : 'generic'
if (!['generic', 'owner', 'factory'].includes(edition)) throw new Error('unsupported Personal package edition')
const profilePath = qaRoot && (edition === 'generic'
  ? path.join(qaRoot, 'TradeLoom Enterprise Client')
  : path.join(qaRoot, 'TradeLoom', `Enterprise-${edition}`))
const configPath = profilePath && path.join(profilePath, 'enterprise-client.json')
const expectedSettingsPath = path.join(productionDir, 'index.html')

if (!credentialsFile || !evidenceFile || !qaRootValue || !path.isAbsolute(qaRootValue)) {
  throw new Error('smoke requires credentials-file, result-file, and an absolute --enterprise-qa-root')
}
if (codeStdinMode === codeFileMode) throw new Error('select exactly one synthetic code input mode')
const codeFileArgumentIndex = process.argv.indexOf('--code-file')
if (codeFileMode && process.argv[codeFileArgumentIndex + 1] && !process.argv[codeFileArgumentIndex + 1].startsWith('--')) {
  throw new Error('--code-file is a flag; the input path is fixed under the QA root')
}
if (!process.argv.includes('--smoke-enterprise')) throw new Error('the production main must run in synthetic smoke mode')
const originUrl = new URL(origin)
if (originUrl.protocol !== 'http:' || !['127.0.0.1', '[::1]'].includes(originUrl.hostname)) {
  throw new Error('synthetic login smoke is restricted to a normalized literal loopback HTTP address')
}
if (!/^[a-z0-9_-]{1,32}$/i.test(label)) throw new Error('invalid synthetic account label')
let qaRootStat
let realQaRoot
try {
  qaRootStat = fs.lstatSync(qaRoot)
  realQaRoot = fs.realpathSync.native(qaRoot)
} catch { throw new Error('QA root must be an existing real directory') }
function normalizedPath(value) {
  let resolved = path.resolve(value)
  if (/^\\\\\?\\UNC\\/iu.test(resolved)) resolved = '\\\\' + resolved.slice(8)
  else if (resolved.startsWith('\\\\?\\')) resolved = resolved.slice(4)
  return resolved.replace(/[\\/]+$/u, '').toLowerCase()
}
const samePath = (left, right) => normalizedPath(left) === normalizedPath(right)
const withinRoot = (root, target) => {
  const relative = path.relative(normalizedPath(root), normalizedPath(target))
  return relative === '' || (!path.isAbsolute(relative) && relative !== '..' && !relative.startsWith('..' + path.sep))
}
if (!qaRootStat.isDirectory() || qaRootStat.isSymbolicLink() || !samePath(qaRoot, realQaRoot)) {
  throw new Error('QA root must be an existing real directory')
}
const codeFilePath = path.join(realQaRoot, 'login-code.once')
if (codeFileMode) {
  let initialCodeSlot
  try {
    initialCodeSlot = fs.lstatSync(codeFilePath)
  } catch (error) {
    if (error.code !== 'ENOENT') throw new Error('one-shot code slot is inaccessible')
  }
  if (initialCodeSlot?.isSymbolicLink()) throw new Error('one-shot code slot cannot be a reparse point')
  if (initialCodeSlot && !initialCodeSlot.isFile()) throw new Error('one-shot code slot must be a regular file slot')
  if (initialCodeSlot) throw new Error('one-shot code slot must be absent at startup')
}
if (fs.existsSync(configPath)) throw new Error('synthetic smoke requires a fresh profile without saved server configuration')

// Keep this profile identical to the ordinary packaged launch's --user-data-dir.
app.setName('TradeLoom Enterprise Client Synthetic Smoke')
app.setPath('userData', profilePath)
app.setPath('sessionData', profilePath)
require(productionMain)

let stage = 'startup'
let failureCode = ''
let settings
let remote
const knownVerifyFailures = new Map([
  ['验证码已失效，请重新输入账号密码获取验证码。', 'email_code_expired'],
  ['验证码不正确，请重试；连续错误 5 次后需要重新登录。', 'email_code_rejected'],
  ['账号状态已变化，请重新登录。', 'account_state_changed'],
  ['登录未完成，请检查账号、绑定邮箱、验证码或发送频率。', 'server_login_rejected'],
  ['登录安全校验失败，请重试。', 'login_security_rejected'],
  ['登录入口不可用。', 'login_endpoint_unavailable'],
  ['服务器未提供织贸企业服务登录入口。', 'wrong_service_endpoint'],
  ['服务器未提供有效的 Django 登录入口。', 'django_login_token_missing'],
  ['服务器返回了非预期登录结果，请使用支持邮箱验证的服务器。', 'login_response_contract_mismatch'],
  ['服务器返回了非预期登录结果。', 'login_response_contract_mismatch'],
  ['服务器返回了非预期登录结果，已拒绝跳转。', 'verified_redirect_rejected'],
  ['登录会话未通过服务器验证。', 'session_policy_rejected'],
  ['无法安全连接服务器，请检查地址、网络和 HTTPS 证书。', 'authentication_transport_failed'],
  ['请先验证账号密码。', 'email_challenge_missing'],
  ['正在登录，请稍候。', 'login_ipc_busy'],
  ['登录会话已失效，请重新登录。', 'verified_session_invalidated'],
  ['登录窗口已关闭。', 'settings_window_closed'],
  ['无法打开已验证的企业会话，请重新登录。', 'verified_workbench_load_failed'],
])

function classifyVerifyFailure(error) {
  const message = typeof error?.message === 'string' ? error.message : ''
  for (const [known, category] of knownVerifyFailures) {
    if (message === known || message.endsWith(`: ${known}`) || message.endsWith(`Error: ${known}`)) return category
  }
  return 'unclassified_verify_ipc_error'
}

function writeEvidence(value) {
  const target = path.resolve(evidenceFile)
  fs.mkdirSync(path.dirname(target), { recursive: true })
  fs.writeFileSync(target, JSON.stringify(value, null, 2), { mode: 0o600 })
}
function windowClosed(win) {
  if (!win || win.isDestroyed()) return Promise.resolve()
  return new Promise(resolve => {
    const timer = setTimeout(resolve, 5000)
    win.once('closed', () => { clearTimeout(timer); resolve() })
    win.close()
  })
}
async function stopNormally() {
  const windows = BrowserWindow.getAllWindows().filter(win => !win.isDestroyed())
  await Promise.all(windows.map(windowClosed))
  app.quit()
}
function findSettingsWindow() {
  return BrowserWindow.getAllWindows().find(win => {
    if (win.isDestroyed() || win.webContents.isLoadingMainFrame()) return false
    try { return path.resolve(fileURLToPath(win.webContents.getURL())) === expectedSettingsPath }
    catch { return false }
  })
}
function waitForSettingsWindow() {
  return new Promise((resolve, reject) => {
    const deadline = Date.now() + 15000
    const poll = setInterval(() => {
      const win = findSettingsWindow()
      if (win) return finish(resolve, win)
      if (Date.now() >= deadline) finish(reject, new Error('settings window timeout'))
    }, 25)
    function finish(fn, value) { clearInterval(poll); fn(value) }
  })
}
function readCodeLine() {
  return new Promise((resolve, reject) => {
    process.stdin.setEncoding('utf8')
    let input = ''
    const onData = chunk => {
      input += chunk
      const newline = input.indexOf('\n')
      if (newline < 0) return
      cleanup()
      resolve(input.slice(0, newline).trim())
    }
    const onEnd = () => { cleanup(); resolve(input.trim()) }
    const onError = error => { cleanup(); reject(error) }
    function cleanup() {
      process.stdin.removeListener('data', onData)
      process.stdin.removeListener('end', onEnd)
      process.stdin.removeListener('error', onError)
    }
    process.stdin.on('data', onData)
    process.stdin.once('end', onEnd)
    process.stdin.once('error', onError)
  })
}
const codeFileFailureCodes = new Set([
  'code_file_timeout', 'code_file_invalid', 'code_file_permission_failure',
  'code_file_reparse_rejected', 'code_file_non_regular', 'code_file_outside_root',
])
function codeFileFailure(diagnostic) {
  const error = new Error('synthetic code file input failed')
  error.diagnostic = diagnostic
  return error
}
async function waitAndConsumeCodeFile() {
  const deadline = Date.now() + 85000
  let pathStat
  while (Date.now() < deadline) {
    try { pathStat = fs.lstatSync(codeFilePath); break }
    catch (error) {
      if (error.code !== 'ENOENT') throw codeFileFailure('code_file_permission_failure')
      await new Promise(resolve => setTimeout(resolve, 100))
    }
  }
  if (!pathStat) throw codeFileFailure('code_file_timeout')
  if (pathStat.isSymbolicLink()) throw codeFileFailure('code_file_reparse_rejected')
  if (!pathStat.isFile()) throw codeFileFailure('code_file_non_regular')
  let realPath
  try { realPath = fs.realpathSync.native(codeFilePath) }
  catch { throw codeFileFailure('code_file_permission_failure') }
  if (!withinRoot(realQaRoot, realPath) || !samePath(path.dirname(realPath), realQaRoot)
      || path.basename(realPath).toLowerCase() !== 'login-code.once') throw codeFileFailure('code_file_outside_root')

  let descriptor
  const knownRegularFile = true
  let removed = false
  try {
    descriptor = fs.openSync(codeFilePath, 'r')
    const fileStat = fs.fstatSync(descriptor)
    if (!fileStat.isFile()) throw codeFileFailure('code_file_non_regular')
    const buffer = Buffer.alloc(129)
    const bytesRead = fs.readSync(descriptor, buffer, 0, buffer.length, 0)
    fs.closeSync(descriptor)
    descriptor = undefined
    try { fs.unlinkSync(codeFilePath); removed = true }
    catch { throw codeFileFailure('code_file_permission_failure') }
    if (fileStat.size > 128 || bytesRead > 128) throw codeFileFailure('code_file_invalid')
    const match = /^([0-9]{6})(?:\r?\n)?$/u.exec(buffer.subarray(0, bytesRead).toString('utf8'))
    if (!match) throw codeFileFailure('code_file_invalid')
    return match[1]
  } catch (error) {
    if (descriptor !== undefined) {
      try { fs.closeSync(descriptor) } catch {}
    }
    if (knownRegularFile && !removed) {
      try { fs.unlinkSync(codeFilePath) } catch {}
    }
    if (codeFileFailureCodes.has(error?.diagnostic)) throw error
    throw codeFileFailure('code_file_permission_failure')
  }
}

app.whenReady().then(async () => {
  try {
    stage = 'synthetic-input-preflight'

    stage = 'fresh-local-settings'
    settings = await waitForSettingsWindow()
    const api = 'window.tradeloomEnterprise'
    const initialConfig = await settings.webContents.executeJavaScript(`${api}.getConfig()`)
    const initial = await settings.webContents.executeJavaScript(`(() => ({
      server: document.querySelector('#server-origin')?.value,
      username: document.querySelector('#username')?.value,
      password: document.querySelector('#password')?.value,
      codeStepHidden: document.querySelector('#email-step')?.hidden,
      checkVisible: !document.querySelector('#check-company')?.hidden,
      confirmHidden: document.querySelector('#confirm-company')?.hidden,
      loginHidden: document.querySelector('#login-button')?.hidden
    }))()`)
    if (initialConfig.serverOrigin !== '' || initialConfig.recentOrigins?.length
        || initial.server || initial.username || initial.password || !initial.codeStepHidden
        || !initial.checkVisible || !initial.confirmHidden || !initial.loginHidden) {
      throw new Error('profile or local login page is not fresh')
    }

    stage = 'company-discovery'
    const company = await settings.webContents.executeJavaScript(`${api}.checkCompany(${JSON.stringify(origin)})`)
    if (!company || company.ok === false || company.serverOrigin !== origin
        || typeof company.companyId !== 'string' || !company.companyId
        || typeof company.companyName !== 'string' || !company.companyName) {
      throw new Error('local fixture company discovery did not return a valid identity')
    }

    stage = 'company-confirmation'
    await settings.webContents.executeJavaScript(`${api}.confirmCompany(${JSON.stringify(origin)})`)

    stage = 'password-authentication'
    const data = JSON.parse(fs.readFileSync(path.resolve(credentialsFile), 'utf8'))
    const credential = data.accounts?.[label] || data[label]
    if (!credential || typeof credential.username !== 'string' || !credential.username
        || typeof credential.password !== 'string' || !credential.password) throw new Error('synthetic account missing')
    const started = await settings.webContents.executeJavaScript(`${api}.signIn(${JSON.stringify({
      serverOrigin: origin,
      username: credential.username,
      password: credential.password,
    })})`)
    if (started?.step !== 'email_code') throw new Error('password stage did not require email verification')
    credential.password = ''

    stage = 'email-code-input'
    process.stdout.write('TRADELOOM_SMOKE_EMAIL_CODE_READY\n')
    let code
    if (codeFileMode) {
      try {
        code = await waitAndConsumeCodeFile()
      } catch (error) {
        failureCode = codeFileFailureCodes.has(error?.diagnostic) ? error.diagnostic : 'code_file_permission_failure'
        throw new Error('synthetic code file input failed')
      }
    } else {
      try { code = await readCodeLine() }
      catch {
        failureCode = 'stdin_read_failed'
        throw new Error('synthetic code input failed')
      }
    }
    if (!code) {
      failureCode = codeFileMode ? 'code_file_invalid' : 'stdin_closed_without_code'
      throw new Error('synthetic code input was empty')
    }
    if (!/^\d{6}$/.test(code)) {
      failureCode = codeFileMode ? 'code_file_invalid' : 'stdin_code_not_six_digits'
      throw new Error('synthetic code input was invalid')
    }

    stage = 'email-verification-ipc'
    let connected
    try {
      connected = await settings.webContents.executeJavaScript(`${api}.verifyCode(${JSON.stringify(code)})`)
    } catch (error) {
      failureCode = classifyVerifyFailure(error)
      throw new Error('synthetic verification IPC failed')
    }

    stage = 'verified-target-contract'
    if (connected?.serverOrigin !== origin || connected?.targetUrl !== `${origin}/enterprise/`) {
      failureCode = 'verified_target_contract_mismatch'
      throw new Error('verified target contract mismatch')
    }

    stage = 'authenticated-workbench-readback'
    remote = BrowserWindow.getAllWindows().find(win => win !== settings && !win.isDestroyed())
    if (!remote) throw new Error('production main did not open the enterprise window')
    const page = await remote.webContents.executeJavaScript(`(() => ({
      url: location.href,
      title: document.title,
      ready: document.readyState === 'complete',
      bodyPresent: Boolean(document.body && document.body.children.length && document.body.innerText.trim()),
      passwordFormPresent: Boolean(document.querySelector('input[type="password"]')),
      preloadPresent: typeof window.tradeloomEnterprise !== 'undefined',
      nodePresent: typeof require !== 'undefined'
    }))()`)
    const finalUrl = new URL(page.url)
    if (!page.ready || !page.bodyPresent || page.passwordFormPresent
        || finalUrl.origin !== origin || finalUrl.pathname !== '/enterprise/'
        || /server error|not found/i.test(page.title)) {
      throw new Error('authenticated enterprise page did not load expected content')
    }
    if (page.preloadPresent || page.nodePresent) throw new Error('remote page exposed local Electron privileges')

    const ses = remote.webContents.session
    const policyResponse = await ses.fetch(`${origin}/enterprise/capabilities/?ui=1`, {
      redirect: 'manual', cache: 'no-store', credentials: 'include',
    })
    if (!policyResponse.ok || policyResponse.redirected) throw new Error('authenticated capability readback failed')
    const policy = await policyResponse.json()
    if (policy.authentication?.email_verified !== true || policy.configuration_conflict !== false
        || typeof policy.role !== 'string' || !policy.capabilities || typeof policy.capabilities !== 'object') {
      throw new Error('authenticated policy did not confirm an email-verified, conflict-free session')
    }

    stage = 'persisted-connection-readback'
    const stored = JSON.parse(fs.readFileSync(configPath, 'utf8'))
    if (stored.serverOrigin !== origin || stored.companyId !== company.companyId
        || stored.companyBindings?.[origin] !== company.companyId) {
      throw new Error('confirmed company connection was not persisted after workspace load')
    }

    stage = 'flush-and-normal-exit'
    if (typeof ses.cookies.flushStore !== 'function' || typeof ses.flushStorageData !== 'function') {
      throw new Error('Electron session storage flush API is unavailable')
    }
    await Promise.resolve(ses.cookies.flushStore())
    ses.flushStorageData()

    writeEvidence({
      status: 'login-passed-reopen-pending',
      client: 'TradeLoom Enterprise Electron synthetic smoke',
      accountLabel: label,
      codeInputMode: codeFileMode ? 'one_shot_file' : 'stdin',
      productionMain,
      productionMainSha256: createHash('sha256').update(fs.readFileSync(productionMain)).digest('hex'),
      edition,
      origin,
      profilePath,
      companyDiscoveryPassed: true,
      companyConfirmationPassed: true,
      passwordStageRequiredEmailCode: true,
      emailVerificationPassed: true,
      authenticatedPageLoaded: true,
      authenticatedPageContentPresent: true,
      emailVerifiedPolicyReadback: true,
      configurationConflict: false,
      role: policy.role,
      remotePreloadAbsent: true,
      remoteNodeAbsent: true,
      connectionPersisted: true,
      cookiesFlushed: true,
      storageFlushed: true,
      normalAppReopenValidated: false,
      expectedReopenProfile: profilePath,
      titlePresent: Boolean(page.title),
      finalPath: finalUrl.pathname,
    })
    console.log(JSON.stringify({ status: 'login-passed-reopen-pending', accountLabel: label, origin }))
    await stopNormally()
  } catch {
    const diagnostic = failureCode || 'stage_failed'
    writeEvidence({ status: 'failed', stage, codeInputMode: codeFileMode ? 'one_shot_file' : 'stdin', diagnostic })
    console.error(JSON.stringify({ status: 'failed', stage, codeInputMode: codeFileMode ? 'one_shot_file' : 'stdin', diagnostic }))
    await stopNormally()
    app.exit(1)
  }
}).catch(async () => {
  writeEvidence({ status: 'failed', stage: 'startup', diagnostic: 'stage_failed' })
  console.error(JSON.stringify({ status: 'failed', stage: 'startup', diagnostic: 'stage_failed' }))
  await stopNormally()
  app.exit(1)
})
