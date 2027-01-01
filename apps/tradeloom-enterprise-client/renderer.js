const input = document.querySelector('#server-origin')
const username = document.querySelector('#username')
const password = document.querySelector('#password')
const code = document.querySelector('#email-code')
const status = document.querySelector('#status')
const button = document.querySelector('#login-button')
const heading = document.querySelector('h1')
const intro = document.querySelector('#login-intro')
const form = document.querySelector('#connect-form')
const actions = document.querySelector('#connection-actions')
const cancelChange = document.querySelector('#cancel-change')
const account = document.querySelector('#account-fields')
const companyInfo = document.querySelector('#company-info')
const checkButton = document.querySelector('#check-company')
const confirmButton = document.querySelector('#confirm-company')
const browserLoginButton = document.querySelector('#open-browser-login')
const deepSeekSettings = document.querySelector('#deepseek-settings')
const deepSeekKey = document.querySelector('#deepseek-api-key')
const deepSeekStatus = document.querySelector('#deepseek-key-status')
const saveDeepSeek = document.querySelector('#save-deepseek-key')
const removeDeepSeek = document.querySelector('#remove-deepseek-key')
let deepSeekEditor

function showDeepSeekState(editor) {
  deepSeekStatus.textContent = editor.configured ? '已在本机保存。' : '本机尚未保存。'
  deepSeekKey.placeholder = editor.configured ? '输入新密钥可替换' : ''
  deepSeekKey.disabled = saveDeepSeek.disabled = editor.saving === true
  removeDeepSeek.disabled = editor.saving === true || !editor.configured
}

async function showDeepSeekSettings(visible) {
  deepSeekSettings.hidden = true
  deepSeekKey.value = ''
  const editor = {}
  deepSeekEditor = editor
  if (!visible) return
  const metadata = await window.tradeloomEnterprise.describeDeepSeekKey().catch(() => null)
  if (!metadata || deepSeekEditor !== editor) return
  Object.assign(editor, metadata)
  showDeepSeekState(editor)
  deepSeekSettings.hidden = false
}

async function updateDeepSeekKey(write) {
  const editor = deepSeekEditor
  if (!editor?.token || busy || editor.saving) return
  editor.saving = true
  saveDeepSeek.disabled = removeDeepSeek.disabled = deepSeekKey.disabled = true
  try {
    const result = await write(editor.token)
    if (deepSeekEditor === editor) {
      Object.assign(editor, result)
      showDeepSeekState(editor)
      const change = result.configured ? '已保存。' : '已移除。'
      deepSeekStatus.textContent = change + '请先保存工作，彻底退出织贸再打开。若已收至托盘，请右键织贸图标选择「彻底退出」。'
    }
  } catch {
    if (deepSeekEditor === editor) deepSeekStatus.textContent = '无法更新本机密钥。请重新打开服务器与账号设置。'
  } finally {
    editor.saving = false
    if (deepSeekEditor === editor) {
      deepSeekKey.disabled = saveDeepSeek.disabled = false
      removeDeepSeek.disabled = !editor.configured
    }
  }
}

deepSeekSettings.addEventListener('submit', event => {
  event.preventDefault()
  const value = deepSeekKey.value.trim()
  deepSeekKey.value = ''
  if (value) void updateDeepSeekKey(token => window.tradeloomEnterprise.saveDeepSeekKey(token, value))
})
removeDeepSeek.addEventListener('click', () => {
  deepSeekKey.value = ''
  void updateDeepSeekKey(token => window.tradeloomEnterprise.removeDeepSeekKey(token))
})

let checked = false
let confirmed = false
function resetCompany() {
  checked = false
  confirmed = false
  account.hidden = true
  account.disabled = true
  companyInfo.hidden = true
  confirmButton.hidden = true
  browserLoginButton.hidden = true
  checkButton.hidden = false
  username.value = ''
  password.value = ''
  button.hidden = true
  button.disabled = true
}
let busy = false
let emailStep = false
let connection
function setStep(value) {
  emailStep = value
  document.querySelector('#password-step').hidden = value
  document.querySelector('#email-step').hidden = !value
  for (const field of [input, username, password]) { field.required = !value; field.disabled = value }
  code.required = value
  code.disabled = !value
  code.value = ''
  password.value = ''
  button.hidden = !value && !confirmed
  button.disabled = !value && !confirmed
  button.textContent = value ? '验证并登录' : '登录'
}
setStep(false)
function showConnection(changing = false) {
  const { connected, serverOrigin, edition } = connection
  const title = connected ? '服务器与账号' : '登录织贸'
  heading.textContent = `${title} · ${{ owner: '老板版', factory: '工厂版' }[edition] || '个人端'}`
  intro.textContent = changing
    ? '粘贴企业管理员提供的新连接地址，检查并确认后再登录。'
    : '请从企业管理员处取得连接地址。确认企业名称和地址后，再输入织贸账号。'
  intro.hidden = connected && !changing
  actions.hidden = !connected || changing
  void showDeepSeekSettings(connected && !changing && edition !== 'factory')
  document.querySelector('#current-server').textContent = serverOrigin
  form.hidden = connected && !changing
  cancelChange.hidden = !changing
  resetCompany()
  setStep(false)
  input.value = changing ? '' : serverOrigin
  username.value = ''
  status.textContent = ''
}
if (new URLSearchParams(location.search).get('startup') === '1') {
  heading.textContent = '织贸'
  intro.textContent = '正在检查已保存的公司连接…'
  form.hidden = true
  actions.hidden = true
  deepSeekSettings.hidden = true
  document.querySelector('#startup-motion').hidden = false
  const elapsed = document.querySelector('#startup-elapsed')
  const tick = () => { elapsed.textContent = '已等待 ' + Math.floor(performance.now() / 1000) + ' 秒' }
  tick()
  elapsed.hidden = false
  const timer = setInterval(tick, 1000)
  window.addEventListener('pagehide', () => clearInterval(timer), { once: true })
  status.textContent = '正在验证公司与登录会话。'
} else {
  window.tradeloomEnterprise.getConfig().then(config => {
    connection = config
    const recent = document.querySelector('#recent-connections')
    for (const origin of config.recentOrigins) {
      const option = document.createElement('option')
      option.value = origin
      recent.append(option)
    }
    showConnection()
  })
}
// Electron may prefix rejected IPC messages with the invoke channel.
const expiredStepMessages = [
  '验证码已失效，请重新输入账号密码获取验证码。', '验证请求已失效，请重新输入账号密码。',
  '请先验证账号密码。', '账号状态已变化，请重新登录。',
]
async function perform(operation, pendingMessage = '正在验证…') {
  if (busy) return
  busy = true
  for (const item of document.querySelectorAll('button:not(#save-deepseek-key, #remove-deepseek-key)')) item.disabled = true
  input.disabled = true
  status.textContent = pendingMessage
  try {
    return await operation()
  } catch (error) {
    const message = String(error?.message || '操作失败，请重试。')
    const expired = emailStep && expiredStepMessages.find(text => message.endsWith(text))
    if (expired) {
      setStep(false)
      password.focus()
    }
    status.textContent = expired || message
    status.scrollIntoView({ block: 'nearest' })
  }
  finally { input.disabled = emailStep; busy = false; for (const item of document.querySelectorAll('button:not(#save-deepseek-key, #remove-deepseek-key)')) item.disabled = false; button.disabled = !emailStep && !confirmed }
}
input.addEventListener('input', () => {
  resetCompany()
  status.textContent = ''
  void window.tradeloomEnterprise.restartLogin().catch(() => {})
})
checkButton.addEventListener('click', () => perform(async () => {
  resetCompany()
  const address = input.value
  let company
  try {
    company = await window.tradeloomEnterprise.checkCompany(address)
  } catch {
    if (address === input.value) status.textContent = '无法检查企业连接，请重试。'
    return
  }
  if (company.ok === false) {
    if (connection.connected) {
      const config = await window.tradeloomEnterprise.getConfig().catch(() => null)
      if (config && !config.connected) {
        connection = config
        cancelChange.hidden = true
        heading.textContent = heading.textContent.replace('服务器与账号', '登录织贸')
      }
    }
    if (address === input.value) status.textContent = company.message
    return
  }
  if (address !== input.value) return
  checked = true
  checkButton.hidden = true
  document.querySelector('#company-name').textContent = company.companyName
  document.querySelector('#company-id').textContent = company.companyId
  document.querySelector('#company-address').textContent = company.serverOrigin
  companyInfo.hidden = false
  confirmButton.hidden = false
  status.textContent = '请核对企业名称、企业标识和连接地址。'
}))
confirmButton.addEventListener('click', () => perform(async () => {
  if (!checked) return
  const address = input.value
  const result = await window.tradeloomEnterprise.confirmCompany(address)
  if (address !== input.value) return
  confirmed = true
  account.hidden = false
  account.disabled = false
  confirmButton.hidden = true
  browserLoginButton.hidden = !result?.browserLoginAvailable
  button.hidden = false
  button.disabled = false
  status.textContent = ''
  username.focus()
}))
browserLoginButton.addEventListener('click', () => perform(async () => {
  if (!confirmed) return
  await window.tradeloomEnterprise.openBrowserLogin()
  status.textContent = '请在浏览器中完成网页验证和登录。'
}, '正在打开浏览器…'))
form.addEventListener('submit', async event => {
  event.preventDefault()
  const pendingMessage = emailStep
    ? '正在验证邮箱验证码…'
    : '正在验证账号，可能需要发送邮箱验证码…'
  await perform(async () => {
    if (emailStep) {
      const value = code.value; code.value = ''
      await window.tradeloomEnterprise.verifyCode(value)
      status.textContent = '登录成功。'
    } else {
      if (!confirmed) return
      const credentials = { serverOrigin: input.value, username: username.value, password: password.value }
      password.value = ''
      try {
        const result = await window.tradeloomEnterprise.signIn(credentials)
        if (result?.step === 'email_code') {
          setStep(true)
          status.textContent = result.resumed
            ? '上次的验证码仍有效，本次未重复发送。请查看之前收到的邮件。'
            : '请输入账号绑定邮箱收到的验证码。'
          code.focus()
        }
      } finally { credentials.password = '' }
    }
  }, pendingMessage)
})
document.querySelector('#change-server').addEventListener('click', () => {
  showConnection(true)
  input.focus()
})
cancelChange.addEventListener('click', async () => {
  const canceled = await perform(async () => {
    await window.tradeloomEnterprise.restartLogin()
    showConnection()
    return true
  })
  if (canceled) document.querySelector('#change-server').focus()
})
for (const [id, reason] of [['switch-account', 'switch'], ['sign-out', 'logout']]) {
  document.querySelector('#' + id).addEventListener('click', () => perform(async () => {
    if (!await window.tradeloomEnterprise.signOut(reason)) {
      status.textContent = ''
      return
    }
    connection.connected = false
    showConnection()
    status.textContent = '已退出登录。'
    username.focus()
  }))
}
document.querySelector('#resend-code').addEventListener('click', () => perform(async () => {
  await window.tradeloomEnterprise.resendCode()
  status.textContent = '验证码已重新发送，旧验证码已失效。'
}, '正在重新发送邮箱验证码…'))
document.querySelector('#restart-login').addEventListener('click', () => perform(async () => {
  await window.tradeloomEnterprise.restartLogin()
  resetCompany(); setStep(false); status.textContent = ''; input.focus()
}))
