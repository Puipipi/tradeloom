'use strict'

const fs = require('node:fs/promises')
const path = require('node:path')
const { pathToFileURL } = require('node:url')
const { randomUUID } = require('node:crypto')
const { listCloudflareZones, prepareCloudflare, resolveCloudflareTarget, PublishError, hasCompletedCloudflarePublish } = require('./cloudflare-publish.cjs')
const { cloudflareConnector, cloudflarePublishLock } = require('./cloudflare-connector.cjs')

function projectActivationFailure(result, publishing) {
  if (publishing && !result.ok && result.reason !== 'windows-login-recovery-enable-failed') {
    return { ...result, message: (result.message || '') + ' 请核对发布域名的 DNS、边缘证书和登录页是否收到 Cloudflare 挑战。使用原域名重试会复用本安装已创建的资源。' }
  }
  return result
}

const { httpsOrigin, companyInfo, validCompanyName } = require('./connection-protocol.cjs')

class PublicEndpointUnavailable extends Error {}

async function endpointJson(url, fetch) {
  const response = await fetch(url, {
    credentials: 'omit', redirect: 'error', cache: 'no-store', signal: AbortSignal.timeout(6000),
  })
  if ((response.url && response.url !== url) || response.redirected
      || (response.status >= 300 && response.status < 400)) return null
  const step = url.endsWith('/api/health') ? '公网健康检查' : '公网公司身份检查'
  if (response.headers.get('cf-mitigated') === 'challenge') {
    const ray = response.headers.get('cf-ray')
    const correlation = typeof ray === 'string' && ray.length === 20 && /^[0-9a-fA-F]{16}-[A-Z]{3}$/.test(ray)
      ? `Cloudflare Ray ID：${ray}。` : ''
    throw new PublicEndpointUnavailable(`${step}遇到 Cloudflare 网页验证。请在公网请求可通过后重试。${correlation}`)
  }
  if (response.headers.has('cf-mitigated')) return null
  if (response.status === 403) {
    throw new PublicEndpointUnavailable(`${step}收到 HTTP 403，请求被拒绝。请核对企业地址，并联系管理员检查访问策略。`)
  }
  if (response.status === 530) {
    throw new PublicEndpointUnavailable(`${step}收到 HTTP 530，公网连接暂不可用。请在公网访问恢复后重试。`)
  }
  if (response.status !== 200 || !response.body
      || !/^application\/json(?:;|$)/i.test(response.headers.get('content-type') || '')) return null
  const reader = response.body.getReader()
  const chunks = []
  let size = 0
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      size += value.length
      if (size > 4096) return null
      chunks.push(value)
    }
  } finally { void reader.cancel().catch(() => {}) }
  try { return JSON.parse(Buffer.concat(chunks).toString('utf8')) } catch { return null }
}

async function hasHealthyDatabase(origin, fetch) {
  const health = await endpointJson(origin + '/api/health', fetch)
  return health?.status === 'ok' && health.database === 'postgresql' && health.database_ok === true
}

async function checkEndpoint(origin, fetch) {
  try {
    if (await hasHealthyDatabase(origin, fetch)) {
      return { ok: true, message: '本机可通过受信 HTTPS 访问织贸健康接口，服务报告数据库正常。尚无法确认它就是本机这套安装，也未验证其他电脑能否访问。' }
    }
    return { ok: false, message: 'HTTPS 已响应，但织贸健康接口没有通过检查。请核对转发地址和服务状态。' }
  } catch (error) {
    if (error instanceof PublicEndpointUnavailable) return { ok: false, message: error.message }
    return { ok: false, message: '连通检查失败。请核对域名、端口、证书和反向代理设置。检查未改动当前连接。' }
  }
}

async function readVerifiedCompanyLink(origin, expected, fetch) {
  if (!expected || httpsOrigin(origin) !== origin) return null
  try {
    if (!await hasHealthyDatabase(origin, fetch)) return null
    const actual = companyInfo(await endpointJson(origin + '/api/connection-info/', fetch))
    return actual?.companyId === expected.companyId && actual?.companyName === expected.companyName
      ? origin + '#company=' + expected.companyId : null
  } catch (error) {
    if (error instanceof PublicEndpointUnavailable) throw error
    return null
  }
}

async function verifiedCompanyLink(origin, expected, fetch) {
  try { return await readVerifiedCompanyLink(origin, expected, fetch) } catch { return null }
}

function createClientEndpoint({ BrowserWindow, clipboard, dialog, session, backend, dataRoot, configuredConsoleOrigin, startupPresentation, isClosing = () => false, resolvePublish = resolveCloudflareTarget, preparePublish = prepareCloudflare, connector = cloudflareConnector, acquirePublishLock = cloudflarePublishLock }) {
  const page = path.join(__dirname, 'client-endpoint.html')
  const pageUrl = pathToFileURL(page).href
  const draftPath = path.join(dataRoot, 'personal-client-endpoint-draft.json')

  let editor
  let editorContext
  let activating = false
  const open = async ({ parent, origin, authorize, consoleSession, onActivationStart, onActivationResult }) => {
    const canActivate = Boolean(dialog && onActivationResult && /^http:\/\/127\.0\.0\.1:[1-9]\d{3,4}$/u.test(origin))
    const matchesInstallation = status => status.ok && status.running && status.healthy
      && configuredConsoleOrigin(status.console_target) === origin
    const allowed = async (withCompany = false) => {
      if (!await authorize()) return false
      const status = await backend(withCompany ? 'company-read' : 'manage-status')
      if (!matchesInstallation(status) || !await authorize()) return false
      return status
    }
    // Only the disabled, empty shell can appear before the installation check.
    if (activating || parent.isDestroyed() || !await authorize() || activating || parent.isDestroyed()) return false
    if (editor && !editor.isDestroyed()) {
      const existing = editor
      if (editorContext.parent !== parent || editorContext.origin !== origin
          || editorContext.consoleSession !== consoleSession || !await allowed()
          || existing !== editor || existing.isDestroyed() || activating || parent.isDestroyed()) return false
      if (existing.isMinimized()) existing.restore()
      existing.focus()
      return true
    }

    const window = new BrowserWindow({
      parent, modal: false, show: false, width: 650, height: 720,
      ...startupPresentation?.options(650, 720),
      title: '公网发布与个人端连接', autoHideMenuBar: true,
      webPreferences: {
        preload: path.join(__dirname, 'client-endpoint-preload.cjs'),
        partition: 'tradeloom-client-endpoint-editor-' + randomUUID(),
        sandbox: true, contextIsolation: true, nodeIntegration: false, devTools: false,
      },
    })
    editor = window
    editorContext = { parent, origin, consoleSession }
    const closeEditor = () => { if (!window.isDestroyed()) window.destroy() }
    parent.once('closed', closeEditor)
    window.once('closed', () => {
      parent.removeListener('closed', closeEditor)
      if (editor === window) editor = editorContext = undefined
    })
    window.removeMenu()
    const contents = window.webContents
    const probeSession = session.fromPartition('tradeloom-client-endpoint-probe')
    contents.setWindowOpenHandler(() => ({ action: 'deny' }))
    contents.on('will-navigate', event => event.preventDefault())
    contents.on('will-frame-navigate', event => event.preventDefault())
    contents.on('will-redirect', event => event.preventDefault())
    contents.session.setPermissionRequestHandler((_contents, _permission, allow) => allow(false))
    contents.session.setPermissionCheckHandler(() => false)
    const exact = event => !window.isDestroyed() && event.sender === contents
      && event.senderFrame === contents.mainFrame && event.senderFrame?.url === pageUrl

    let settingsReady = false
    let busy = null
    let probing = false
    let reusePublished = false
    let discovery
    window.once('closed', () => discovery?.abort())
    async function discover(event, value) {
      if (!canActivate || ['activate', 'publish', 'read'].includes(busy)) {
        return { ok: false, message: '请在本机管理页面空闲时读取域名。' }
      }
      discovery?.abort()
      const controller = new AbortController()
      discovery = controller
      const { signal } = controller
      const timer = setTimeout(() => controller.abort(), 30000)
      const denied = { ok: false, message: '无法确认本机服务或管理员权限，请重新登录后重试。' }
      const current = () => !signal.aborted && exact(event) && !parent.isDestroyed()
      const lookup = async () => {
        if (!await allowed() || !current()) return denied
        const result = await listCloudflareZones({
          dataRoot, origin, fetch: probeSession.fetch.bind(probeSession), signal,
        }, value)
        if (!current() || !await authorize() || !current()) return denied
        return { ok: true, ...result }
      }
      try {
        return await Promise.race([lookup(), new Promise(resolve => signal.addEventListener('abort', () =>
          resolve({ ok: false, message: '读取域名超时或已取消，请重新读取。' }), { once: true }))])
      } catch (error) {
        return { ok: false, message: error instanceof PublishError ? error.message : '无法读取域名，请检查网络和令牌权限。' }
      } finally {
        clearTimeout(timer)
        if (discovery === controller) discovery = null
      }
    }
    contents.ipc.handle('tl-server:client-endpoint', async (event, action, input) => {
      if (!exact(event) || activating || !['read', 'save', 'probe', 'copy', 'activate', 'publish', 'zones', 'company-save'].includes(action)) return { ok: false, message: '当前不能执行此操作。' }
      if (!settingsReady && action !== 'read') return { ok: false, message: '请先读取本机设置。' }
      if (action === 'zones') return discover(event, input)
      const report = message => {
        if (action === 'publish' && exact(event)) contents.send('tl-server:publish-progress', message)
      }
      const isProbe = action === 'probe'
      const exclusive = value => ['activate', 'publish', 'read'].includes(value)
      if (isProbe ? probing || exclusive(busy) : busy || (probing && exclusive(action))) {
        return { ok: false, message: '相关操作仍在进行，请稍后重试。' }
      }
      if (exclusive(action)) discovery?.abort()
      if (isProbe) probing = true
      else busy = action
      try {
        if (action === 'read') settingsReady = false
        const status = await allowed(action === 'read' || action === 'copy')
        if (!status || !exact(event)) return { ok: false, message: '未能确认本机服务与管理员权限，请检查服务后重试或重新登录。' }
        if (action === 'read') {
          const raw = await fs.readFile(draftPath, 'utf8').catch(error => {
            if (error.code === 'ENOENT') return '{}'
            throw error
          })
          const company = companyInfo(status.company)
          reusePublished = await hasCompletedCloudflarePublish(dataRoot, origin)
          if (!company || !await authorize() || !exact(event)) return { ok: false, message: '暂时无法读取公司信息。' }
          const draft = httpsOrigin(JSON.parse(raw).url) || ''
          settingsReady = true
          return { ok: true, origin, draft, canActivate, reusePublished,
            serviceStatus: { running: status.running === true, healthy: status.healthy === true,
              databaseRunning: typeof status.database_running === 'boolean' ? status.database_running : null }, company }
        }
        if (action === 'company-save') {
          const companyName = typeof input === 'string' ? input.trim() : ''
          if (!validCompanyName(companyName)) return { ok: false, message: '公司名称须为 1 到 80 个字，不含控制字符。' }
          const cookies = await consoleSession?.cookies.get({ url: origin + '/enterprise/', name: 'sessionid' }) || []
          const [cookie] = cookies
          if (cookies.length !== 1 || !cookie.hostOnly || !cookie.httpOnly || cookie.path !== '/'
              || cookie.domain !== new URL(origin).hostname || cookie.secure !== origin.startsWith('https:')
              || typeof cookie.value !== 'string' || !/^[a-z0-9]{32}$/.test(cookie.value)
              || !await allowed() || !exact(event)) return { ok: false, message: '请重新登录后保存公司名称。' }
          const local = await backend('company-save', { companyName, sessionKey: cookie.value })
          const company = companyInfo(local.ok && local.company)
          if (!company || !await authorize() || !exact(event)) return { ok: false, message: '无法确认公司名称已更新，请重新打开核对。' }
          return { ok: true, company, message: '公司名称已保存。' }
        }
        if (action === 'copy') {
          if (httpsOrigin(origin) !== origin) return { ok: false, message: '请先验证并启用 HTTPS。' }
          const link = await readVerifiedCompanyLink(origin, companyInfo(status.company), probeSession.fetch.bind(probeSession))
          if (!link) return { ok: false, message: '当前 HTTPS 未能验证为本安装，请检查连接后再复制。' }
          if (reusePublished && !await hasCompletedCloudflarePublish(dataRoot, origin)) {
            return { ok: false, message: '本机发布记录已变化，请重新打开此窗口核对。' }
          }
          if (!await allowed() || !exact(event)) return { ok: false, message: '请重新登录后复制连接。' }
          clipboard.writeText(link)
          return { ok: true, message: reusePublished
            ? '已验证当前 HTTPS 服务和公司身份，已复制原公司连接。'
            : '已复制公司连接，请将整条链接发给使用个人端的同事。' }
        }
        const publishing = action === 'publish'
        if (publishing && !canActivate) return { ok: false, message: '请从本机 HTTP 管理页面发布。' }
        let publishInput
        let target
        if (publishing) {
          const resolved = await resolvePublish({
            dataRoot, origin, report, fetch: probeSession.fetch.bind(probeSession),
          }, input)
          if (resolved.needsHostname) return { ok: false, needsHostname: true, message: resolved.message }
          publishInput = { ...resolved, token: typeof input?.token === 'string' ? input.token.trim() : '' }
          target = publishInput.target
          if (!await allowed() || !exact(event)) return { ok: false, message: '请在本机以有权限的管理员账号重新登录。' }
        } else target = httpsOrigin(input)
        if (!target) return { ok: false, message: '请输入有效的 HTTPS 服务器地址，例如 https://trade.example.com。' }
        if (action === 'activate' || publishing) {
          if (!canActivate || activating) return { ok: false, message: '请在本机 HTTP 管理界面启用 HTTPS。' }
          report('等待确认，请在弹窗中核对即将启用的网址。')
          const confirmation = await dialog.showMessageBox(window, {
            type: 'question', buttons: ['取消', publishing ? '发布并启用' : '验证并启用'], defaultId: 0, cancelId: 0,
            message: `启用 ${target}？`, detail: publishing
              ? `Cloudflare 将为本安装准备 ${new URL(target).hostname} 的专用隧道和代理 DNS 记录。织贸验证通过后，请用新地址重新登录。`
              : '服务会短暂重启。验证通过后，请用新地址重新登录。验证失败时会尝试恢复原连接。',
          })
          if (confirmation.response !== 1) return { ok: false, message: '已取消启用。' }
          report('正在复核管理员权限和本机服务…')
          if (!await allowed() || !exact(event)) return { ok: false, message: '请在本机以有权限的管理员账号重新登录。' }
          // The tray may have started stopping services while confirmation was pending.
          if (isClosing()) return { ok: false, message: '正在退出，本次未启用新地址。' }
          activating = true
          let progress, restartClock
          let publishLock
          try {
            const publicFetch = probeSession.fetch.bind(probeSession)
            if (publishing) {
              report('正在检查发布锁和本机连接器…')
              publishLock = await acquirePublishLock(dataRoot)
              if (!publishLock?.held()) return { ok: false, message: '本安装已有发布操作在执行，请稍后重试。' }
              const prepared = await preparePublish({
                origin, dataRoot, report, fetch: publicFetch, connector: (operation, payload) => connector(dataRoot, operation, payload),
                authorize: async () => publishLock.held() && exact(event) && await allowed() && exact(event) && publishLock.held(),
              }, publishInput)
              report('连接器已准备，正在复核启用条件…')
              if (prepared !== target || !await allowed() || !exact(event) || !publishLock.held()) return { ok: false, message: '请重新登录后继续发布。' }
              input = undefined
            }
            progress = new BrowserWindow({
              show: false, width: 490, height: 210, title: '正在验证并启用 HTTPS', autoHideMenuBar: true,
              webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false, devTools: false },
            })
            progress.removeMenu()
            const keepOpen = event => event.preventDefault()
            progress.on('close', keepOpen)
            progress.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
            progress.webContents.on('will-navigate', event => event.preventDefault())
            await progress.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(
              '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>正在验证并启用 HTTPS</title><main style="font:15px system-ui;padding:8px 16px"><strong>正在重启服务并验证公网连接</strong><p>本机连接会短暂中断。验证结束后会显示结果，请勿重复发布。</p><progress style="width:100%"></progress></main></html>',
            ))
            if (!await allowed() || !exact(event) || (publishing && !publishLock.held())) return { ok: false, message: '权限已变化，请重新登录。' }
            progress.show()
            const restartStart = Date.now()
            restartClock = setInterval(() => {
              if (!progress.isDestroyed()) progress.setTitle('正在验证并启用 HTTPS · 已等待 ' + Math.floor((Date.now() - restartStart) / 1000) + ' 秒')
            }, 1000)
            window.destroy()
            onActivationStart?.()
            const activation = { current: origin, origin: target, ...(publishing ? { cloudflare: true } : {}) }
            let result = await backend('manage-activate-https', activation).catch(() => ({
              ok: false, message: '未能确认启用结果。请检查当前服务器状态。',
            }))
            clearInterval(restartClock)
            if (!progress.isDestroyed()) progress.setTitle(result.ok ? '启用成功' : '请检查启用结果')
            result = projectActivationFailure(result, publishing)
            await dialog.showMessageBox(progress, {
              type: result.ok ? 'info' : 'warning', buttons: ['继续'], message: result.message || '请检查当前服务器状态。',
            })
            await onActivationResult()
            return result
          } finally {
            clearInterval(restartClock)
            if (progress && !progress.isDestroyed()) progress.destroy()
            publishLock?.release()
            activating = false
          }
        }
        if (action === 'probe') {
          const result = await checkEndpoint(target, probeSession.fetch.bind(probeSession))
          if (!await authorize() || !exact(event)) return { ok: false, message: '请重新登录后检查。' }
          return result
        }
        const temporary = draftPath + '.' + randomUUID()
        try {
          await fs.writeFile(temporary, JSON.stringify({ url: target }) + '\n', { flag: 'wx' })
          if (!await authorize() || !exact(event)) return { ok: false, message: '权限已变化，草稿未保存。' }
          await fs.rename(temporary, draftPath)
        } finally { await fs.rm(temporary, { force: true }).catch(() => {}) }
        return { ok: true, draft: target, message: '草稿已保存，尚未启用。个人端继续使用当前地址。' }
      } catch (error) {
        return { ok: false, message: error instanceof PublishError || error instanceof PublicEndpointUnavailable
          ? error.message : '未能完成操作。请检查本机安装和草稿文件后重试。' }
      } finally {
        if (isProbe) probing = false
        else busy = null
      }
    })
    try {
      await window.loadFile(page)
      if (window.isDestroyed() || parent.isDestroyed()) return false
      if (startupPresentation) startupPresentation.show(window)
      else window.show()
      return true
    } catch {
      if (!window.isDestroyed()) window.destroy()
      return false
    }
  }
  open.isActivating = () => activating
  return open
}

module.exports = { createClientEndpoint, checkEndpoint, httpsOrigin, companyInfo, validCompanyName, verifiedCompanyLink, projectActivationFailure }
