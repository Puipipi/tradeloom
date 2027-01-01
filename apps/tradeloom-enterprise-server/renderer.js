'use strict'

const $ = (id) => document.getElementById(id)
const panels = ['overview', 'mail', 'admin', 'binding']
const startupProgressMessages = Object.freeze({
  'runtime-files': '正在准备本机运行文件…',
  'runtime-packages': '正在复制工作台所需的组件…',
  'runtime-database': '正在复制数据库运行文件…',
  postgresql: '正在准备本机数据库…',
  application: '正在准备业务数据并检查服务配置…',
  'business-data': '正在准备工作簿存储并检查业务数据表…',
  'pages-access': '正在准备工作台页面和用户组权限…',
  'web-service': '正在启动网页服务并检查就绪状态…',
})
let state = {}
let editing = false
let viewingMail = false
let pendingAction = ''
let bindingStarted = false
let bindingPendingUsername = ''
const smtpReady = () => state.smtp_configured === true && Boolean(state.smtp_from_email)
const healthy = () => state.running === true && state.healthy === true && state.database_running === true
const ready = () => state.ok === true && healthy() && state.has_admin === true && smtpReady() && state.admin_email_state === 'ready'

function notice(message) { $('notice').textContent = message || '' }
function show(id, value) { $(id).hidden = !value }
function formFields(form) { return Object.fromEntries(new FormData(form).entries()) }
function stage() {
  if (state.running !== true || state.healthy === false || state.database_running === false || ready()) return 'overview'
  if (state.has_admin === true && smtpReady() && state.admin_email_state === 'ready') return 'overview'
  if (viewingMail || !smtpReady()) return 'mail'
  if (!state.has_admin) return 'admin'
  return 'binding'
}

let startupTimer = null
const startupMotion = $('startup-motion')
const startupToggle = $('startup-toggle')
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)')
function resetStartupMotion() {
  delete startupMotion.dataset.animate
  startupToggle.hidden = startupTimer === null || !reducedMotion.matches
  startupToggle.textContent = '开启动画'
}
reducedMotion.addEventListener('change', resetStartupMotion)
startupToggle.addEventListener('click', () => {
  if (startupTimer === null || !reducedMotion.matches) return
  if (startupMotion.dataset.animate) delete startupMotion.dataset.animate
  else startupMotion.dataset.animate = 'true'
  startupToggle.textContent = startupMotion.dataset.animate ? '减少动画' : '开启动画'
})

function showStartup(active) {
  show('startup-motion', active)
  show('startup-elapsed', active)
  if (!active && startupTimer !== null) {
    clearInterval(startupTimer)
    startupTimer = null
    delete startupMotion.dataset.phase
    resetStartupMotion()
  } else if (active && startupTimer === null) {
    const start = performance.now()
    const tick = () => {
      $('startup-elapsed').textContent = '已等待 ' + Math.floor((performance.now() - start) / 1000) + ' 秒'
    }
    tick()
    startupTimer = setInterval(tick, 1000)
    resetStartupMotion()
  }
}

function paint() {
  const visible = stage()
  showStartup(pendingAction === 'start')
  for (const id of panels) show(id, id === visible)
  const checking = ['status', 'start', 'open'].includes(pendingAction)
  $('server-state').textContent = checking ? '检查中'
    : state.running === true ? '运行中' : state.running === false ? '未启动' : '待检查'
  $('database-state').textContent = checking ? '检查中'
    : state.database_running === true ? '运行中' : state.database_running === false ? '已停止' : '待检查'
  $('health-state').textContent = checking ? '检查中' : healthy() ? '通过'
    : state.healthy === false || state.database_running === false ? '未通过' : '待检查'
  show('start', state.ok === true && !state.running)
  show('install-note', state.installed === false)
  show('open-console', ready())
  show('admin-status', state.has_admin === true && state.running === true && visible !== 'mail' && state.admin_email_state !== 'inactive')
  const adminState = {
    ready: state.admin_email_verified === true ? '管理员邮箱已验证。' : '已有登录邮箱，历史验证状态未知。',
    pending: '管理员邮箱待验证，请完成邮箱绑定。',
    unbound: '管理员尚未绑定邮箱，请完成邮箱绑定。',
    inactive: '没有已启用的密码管理员，请恢复原有账号。',
  }
  $('admin-status').textContent = adminState[state.admin_email_state] || ''
  show('mail-tab', ['admin', 'binding'].includes(visible) && smtpReady())
  show('smtp-saved', smtpReady() && !editing)
  show('smtp-guide', !state.smtp_configured || editing)
  show('smtp-unreadable', state.smtp_configured === true && !smtpReady())
  $('sender-address').value = state.smtp_from_email || ''
  show('smtp-edit', state.smtp_configured === true && !editing)
  show('smtp-cancel', state.smtp_configured === true && editing)
  show('smtp-form', !state.smtp_configured || editing)
  const returnFromMail = smtpReady() && viewingMail && !editing
  show('smtp-back', returnFromMail)
  show('smtp-first-admin-next', visible === 'mail' && returnFromMail && state.has_admin === false)
  $('smtp-title').textContent = state.smtp_configured ? '验证码发信 SMTP' : '配置验证码发信'
  $('smtp-back').textContent = viewingMail && !state.has_admin ? '继续设置首位管理员' : '返回管理员设置'
  const inactive = state.admin_email_state === 'inactive'
  const pending = state.admin_binding_pending === true || bindingStarted
  show('inactive-note', inactive)
  show('binding-form', !inactive)
  show('resend-binding', pending)
  show('code-form', !inactive && pending)
  const keepEditable = ['status', 'start', 'admin-code', 'bind-email-start', 'bind-email-resend'].includes(pendingAction)
  for (const element of document.querySelectorAll('button, input, select')) {
    element.disabled = Boolean(pendingAction) && !keepEditable
  }
  for (const element of document.querySelectorAll('[data-server-action]')) {
    element.disabled = Boolean(pendingAction)
    if (pendingAction && element.dataset.serverAction === pendingAction) element.setAttribute('aria-busy', 'true')
    else element.removeAttribute('aria-busy')
  }
}

function requestDetails(action, payload) {
  const operation = action === 'mail' ? payload?.operation || 'mail' : ''
  if (action === 'create') {
    const codeRequest = !Object.hasOwn(payload || {}, 'password')
    return {
      key: codeRequest ? 'admin-code' : 'create',
      message: codeRequest ? '正在发送首位管理员邮箱验证码…' : '正在验证邮箱验证码并创建管理员…',
      identity: codeRequest ? { form: 'admin-form', fields: ['username', 'email'], username: payload.username, email: payload.email } : null,
    }
  }
  if (action === 'mail') {
    const messages = {
      smtp: '正在保存验证码邮件配置…',
      'smtp-replace': '正在更新验证码邮件配置…',
      'bind-email-start': '正在发送管理员邮箱验证码…',
      'bind-email-resend': '正在重发管理员邮箱验证码…',
      'bind-email-verify': '正在验证管理员邮箱…',
    }
    const key = operation === 'smtp-replace' ? 'smtp' : operation
    const identity = operation === 'bind-email-start'
      ? { form: 'binding-form', fields: ['username', 'email'], username: payload.username, email: payload.email }
      : operation === 'bind-email-resend'
        ? { form: 'binding-form', fields: ['username'], username: payload.username }
        : null
    return { key, message: messages[operation] || '正在处理邮件设置…', identity, operation }
  }
  const messages = {
    status: '正在刷新服务器状态…',
    start: '正在准备本机数据库和服务…',
    open: '正在打开登录页面…',
  }
  return { key: action, message: messages[action] || '正在处理服务器设置…', identity: null }
}

function identityChanged(identity) {
  if (!identity) return false
  const fields = $(identity.form).elements
  return identity.fields.some(name => fields[name].value.trim() !== identity[name])
}

function bindingUsernameMatchesPending() {
  const username = $('binding-form').elements.username.value.trim()
  if (!bindingPendingUsername || username === bindingPendingUsername) return true
  notice('账号已更改，请恢复原账号后重发或验证绑定码。')
  return false
}

function showOpenResult(result) {
  // A failed recheck invalidates the earlier status. A page load failure can be retried.
  if (result.stage === 'status' && !result.ok) state = { ok: false }
  notice(result.message)
}

async function run(action, payload, success, autoPrepare = false) {
  if (pendingAction) return
  const request = requestDetails(action, payload)
  let opening = action === 'open'
  let stopStartupProgress = () => {}
  const watchStartupProgress = () => {
    if (typeof window.tradeLoomServer.onStartupProgress !== 'function') return
    stopStartupProgress = window.tradeLoomServer.onStartupProgress(stageName => {
      if (pendingAction === 'start' && Object.hasOwn(startupProgressMessages, stageName)) {
        startupMotion.dataset.phase = stageName
        notice(startupProgressMessages[stageName])
      }
    })
  }
  pendingAction = request.key
  paint()
  notice(request.message)
  if (action === 'start') watchStartupProgress()
  try {
    let result = await window.tradeLoomServer.invoke(action, payload)
    if (autoPrepare && result.ok && result.installed === false && result.running === false) {
      pendingAction = 'start'
      paint()
      notice('正在准备本机数据库和服务…')
      watchStartupProgress()
      result = await window.tradeLoomServer.invoke('start')
    }
    if (identityChanged(request.identity)) {
      const bindingRequest = action === 'mail' && ['bind-email-start', 'bind-email-resend'].includes(request.operation)
      if (bindingRequest && result.ok) {
        if (typeof result.running === 'boolean') state = { ...state, ...result }
        if (request.operation === 'bind-email-start') success?.()
        if (!bindingPendingUsername) bindingPendingUsername = request.identity.username
      }
      const identityLabel = request.identity.fields.includes('email') ? '账号或邮箱' : '账号'
      notice(result.ok
        ? `验证码请求已完成；${identityLabel}已更改，请核对发码时的信息后再继续。`
        : `验证码请求未成功；${identityLabel}已更改，请核对当前信息后重试。`)
      if (request.identity.form === 'admin-form' || bindingRequest) {
        return
      }
    }
    if (action === 'open') return showOpenResult(result)
    const serviceAction = action === 'status' || action === 'start'
    if (serviceAction) state = typeof result.running === 'boolean' ? result : { ok: false }
    else if (typeof result.running === 'boolean') state = { ...state, ...result }
    // Opening login performs a fresh status check before loading the page.
    notice(serviceAction && result.ok && ready() ? requestDetails('open').message : result.message)
    if (result.ok) success?.()
    if (result.ok && ready()) {
      opening = true
      showOpenResult(await window.tradeLoomServer.invoke('open'))
    }
  } catch {
    if (opening || action === 'status' || action === 'start') state = { ok: false }
    notice('无法确认操作结果，请刷新状态。')
  }
  finally { stopStartupProgress(); pendingAction = ''; paint() }
}

$('refresh').addEventListener('click', () => run('status'))
$('start').addEventListener('click', () => run('start'))
$('open-console').addEventListener('click', () => run('open'))
$('mail-tab').addEventListener('click', () => { viewingMail = true; paint() })
$('smtp-back').addEventListener('click', () => { viewingMail = false; paint() })
$('smtp-edit').addEventListener('click', () => { editing = true; paint() })
$('smtp-cancel').addEventListener('click', () => {
  editing = false
  $('smtp-form').reset()
  paint()
})
$('smtp-form').addEventListener('submit', (event) => {
  event.preventDefault()
  if (pendingAction) return
  const data = formFields(event.target)
  event.target.elements.password.value = ''
  data.port = Number(data.port)
  for (const field of ['host', 'username', 'from_email']) data[field] = data[field].trim()
  run('mail', { operation: state.smtp_configured ? 'smtp-replace' : 'smtp', smtp: data }, () => {
    editing = false
    viewingMail = !ready()
    event.target.reset()
  })
})
$('send-admin-code').addEventListener('click', () => {
  if (pendingAction) return
  const { username, email, code } = $('admin-form').elements
  if (!username.reportValidity() || !email.reportValidity()) return
  code.value = ''
  run('create', { username: username.value.trim(), email: email.value.trim() })
})
$('admin-form').addEventListener('submit', (event) => {
  event.preventDefault()
  if (pendingAction) return
  const { username, email, password, code, password_confirm: confirmation } = formFields(event.target)
  if (password !== confirmation) { notice('两次输入的密码不一致。'); return }
  for (const field of ['password', 'password_confirm', 'code']) event.target.elements[field].value = ''
  run('create', { username: username.trim(), email: email.trim(), password, code })
})
$('binding-form').addEventListener('submit', (event) => {
  event.preventDefault()
  if (pendingAction) return
  const { username, email } = formFields(event.target)
  if (!email.trim()) { notice('请填写管理员邮箱。'); return }
  run('mail', { operation: 'bind-email-start', username: username.trim(), email: email.trim() },
      () => { bindingStarted = true; bindingPendingUsername = username.trim() })
})
$('resend-binding').addEventListener('click', () => {
  if (pendingAction) return
  const username = $('binding-form').elements.username
  if (!bindingUsernameMatchesPending()) return
  if (username.reportValidity()) run('mail', { operation: 'bind-email-resend', username: username.value.trim() }, () => {
    if (!bindingPendingUsername) bindingPendingUsername = username.value.trim()
  })
})
$('code-form').addEventListener('submit', (event) => {
  event.preventDefault()
  if (pendingAction) return
  if (!bindingUsernameMatchesPending()) return
  const username = $('binding-form').elements.username.value.trim()
  if (!username) { notice('请填写管理员账号。'); return }
  const { code } = formFields(event.target)
  event.target.reset()
  run('mail', { operation: 'bind-email-verify', username, code }, () => {
    bindingStarted = false
    bindingPendingUsername = ''
    $('binding-form').reset()
  })
})
window.tradeLoomServer.onStartupHint(hint => {
  const autoStartFresh = hint?.autoStartFresh === true
  if (hint?.localOwner === true) {
    document.title = '织贸本机老板版'
    $('setup-title').textContent = '织贸本机老板版'
    $('setup-subtitle').textContent = '本机服务使用当前 Windows 账号。可在服务器管理的“登录安全”中选配 SMTP。'
  }
  if (autoStartFresh) {
    state = { ok: true, installed: false, running: false }
    paint()
    void run('start')
  } else if (hint?.initialSetupState?.ok === true && hint.initialSetupState.installed === true
    && hint.initialSetupState.running === true
    && (hint.initialSetupState.has_admin === false || hint.initialSetupState.smtp_configured === false
      || ['missing', 'inactive', 'unbound', 'pending'].includes(hint.initialSetupState.admin_email_state))) {
    state = hint.initialSetupState
    paint()
  } else {
    void run('status', undefined, undefined, true)
  }
})
