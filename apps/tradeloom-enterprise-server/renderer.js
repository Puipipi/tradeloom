'use strict'

const $ = (id) => document.getElementById(id)
const panels = ['overview', 'mail', 'admin', 'binding']
let state = {}
let editing = false
let viewingMail = false
let busy = false
let bindingStarted = false
const smtpReady = () => state.smtp_configured === true && Boolean(state.smtp_from_email)
const ready = () => state.running === true && state.has_admin === true && smtpReady() && state.admin_email_state === 'ready'

function notice(message) { $('notice').textContent = message || '' }
function show(id, value) { $(id).hidden = !value }
function formFields(form) { return Object.fromEntries(new FormData(form).entries()) }
function stage() {
  if (state.running !== true || ready()) return 'overview'
  if (viewingMail || !smtpReady()) return 'mail'
  if (!state.has_admin) return 'admin'
  return 'binding'
}

function paint() {
  const visible = stage()
  for (const id of panels) show(id, id === visible)
  $('server-state').textContent = state.running === true ? '运行中' : state.running === false ? '未启动' : '待检查'
  $('database-state').textContent = state.database_running === true ? '运行中' : state.database_running === false ? '已停止' : '待检查'
  $('health-state').textContent = state.healthy === true ? '通过' : state.healthy === false ? '未通过' : '待检查'
  show('start', state.ok === true && !state.running)
  show('install-note', state.installed === false)
  show('open-console', ready())
  show('admin-status', state.has_admin === true && state.running === true)
  const adminState = {
    ready: state.admin_email_verified === true ? '管理员邮箱已验证。' : '已有登录邮箱，历史验证状态未知。',
    pending: '管理员邮箱待验证，请完成邮箱绑定。',
    unbound: '管理员尚未绑定邮箱，请完成邮箱绑定。',
    inactive: '没有已启用的密码管理员，请恢复原有账号。',
  }
  $('admin-status').textContent = state.has_admin ? '首位管理员已创建。' + (adminState[state.admin_email_state] || '') : ''
  show('mail-tab', ['admin', 'binding'].includes(visible) && smtpReady())
  show('smtp-saved', smtpReady() && !editing)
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
  for (const element of document.querySelectorAll('button, input, select')) element.disabled = busy
}

async function run(action, payload, success, autoPrepare = false) {
  if (busy) return
  busy = true
  paint()
  notice('正在处理…')
  try {
    let result = await window.tradeLoomServer.invoke(action, payload)
    if (autoPrepare && result.ok && result.installed === false && result.running === false) {
      notice('正在准备本机数据库和服务…')
      result = await window.tradeLoomServer.invoke('start')
    }
    notice(result.message)
    if (action === 'open') return
    if (typeof result.running === 'boolean') state = { ...state, ...result }
    else if (action === 'status') state = { ok: false }
    if (result.ok) success?.()
    if (ready()) {
      const opened = await window.tradeLoomServer.invoke('open')
      notice(opened.message)
    }
  } catch { notice('无法确认操作结果，请刷新状态。') }
  finally { busy = false; paint() }
}

$('refresh').addEventListener('click', () => run('status'))
$('start').addEventListener('click', () => run('start'))
$('open-console').addEventListener('click', () => run('open'))
$('mail-tab').addEventListener('click', () => { viewingMail = true; paint() })
$('smtp-back').addEventListener('click', () => { viewingMail = false; paint() })
$('smtp-edit').addEventListener('click', () => { editing = true; paint() })
$('smtp-cancel').addEventListener('click', () => { editing = false; $('smtp-form').reset(); paint() })
$('smtp-form').addEventListener('submit', (event) => {
  event.preventDefault()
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
  const { username, email, code } = $('admin-form').elements
  if (!username.reportValidity() || !email.reportValidity()) return
  code.value = ''
  run('create', { username: username.value.trim(), email: email.value.trim() })
})
$('admin-form').addEventListener('submit', (event) => {
  event.preventDefault()
  const { username, email, password, code, password_confirm: confirmation } = formFields(event.target)
  if (password !== confirmation) { notice('两次输入的密码不一致。'); return }
  for (const field of ['password', 'password_confirm', 'code']) event.target.elements[field].value = ''
  run('create', { username: username.trim(), email: email.trim(), password, code })
})
$('binding-form').addEventListener('submit', (event) => {
  event.preventDefault()
  const { username, email } = formFields(event.target)
  if (!email.trim()) { notice('请填写管理员邮箱。'); return }
  run('mail', { operation: 'bind-email-start', username: username.trim(), email: email.trim() },
      () => { bindingStarted = true })
})
$('resend-binding').addEventListener('click', () => {
  const username = $('binding-form').elements.username
  if (username.reportValidity()) run('mail', { operation: 'bind-email-resend', username: username.value.trim() })
})
$('code-form').addEventListener('submit', (event) => {
  event.preventDefault()
  const username = $('binding-form').elements.username.value.trim()
  if (!username) { notice('请填写管理员账号。'); return }
  const { code } = formFields(event.target)
  event.target.reset()
  run('mail', { operation: 'bind-email-verify', username, code }, () => {
    bindingStarted = false
    $('binding-form').reset()
  })
})
run('status', undefined, undefined, true)
