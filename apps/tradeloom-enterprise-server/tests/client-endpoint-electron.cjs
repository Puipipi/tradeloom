'use strict'

const { app, BrowserWindow, session } = require('electron')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const path = require('node:path')
const os = require('node:os')
const { createServer } = require('node:https')
const { X509Certificate } = require('node:crypto')
const { createClientEndpoint, projectActivationFailure } = require('../client-endpoint.cjs')
const { configuredConsoleOrigin, publicResult } = require('../backend.cjs')

const recoveryFailure = publicResult({
  ok: false,
  reason: 'windows-login-recovery-enable-failed',
  message: 'HTTPS 已验证并保存，但 Windows 登录恢复任务未能启用。请从同一安装的常规服务器入口重新启动以重试。',
})
assert.equal(recoveryFailure.reason, 'windows-login-recovery-enable-failed', 'The backend must preserve the allowlisted recovery failure reason.')
assert.equal(publicResult({ ok: false, reason: 'untrusted-private-detail' }).reason, undefined, 'The backend must discard unrecognized reason values.')
const projectedRecoveryFailure = projectActivationFailure(recoveryFailure, true)
assert.equal(projectedRecoveryFailure.message, recoveryFailure.message, 'The frontend must retain the backend recovery message as the canonical wording.')
assert.match(projectedRecoveryFailure.message, /HTTPS 已验证并保存，但 Windows 登录恢复任务未能启用/)
assert.match(projectedRecoveryFailure.message, /同一安装的常规服务器入口/)
assert.doesNotMatch(projectedRecoveryFailure.message, /DNS|边缘证书|Cloudflare 挑战/)
assert.equal(projectedRecoveryFailure.ok, false)
assert.match(projectActivationFailure({ ok: false, message: '普通发布失败。' }, true).message, /DNS、边缘证书/,
  'Other Cloudflare publication failures must retain the existing retry guidance.')

app.on('window-all-closed', () => {})
app.commandLine.appendSwitch('no-proxy-server')
const [fixtures, evidence, trustMode] = process.argv.slice(-3)

async function verify() {
  const dataRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'tl-endpoint-'))
  app.setPath('userData', dataRoot)
  let probes = 0
  let company = { product: 'tradeloom-enterprise', protocol: 1, companyId: 'df42f2af-06ed-4d13-85fd-d447e39116e1', companyName: '合成公司' }
  const tls = createServer({
    key: await fs.readFile(path.join(fixtures, 'tls.key')),
    cert: await fs.readFile(path.join(fixtures, 'tls.pem')),
  }, (req, res) => {
    if (req.headers.cookie) return res.writeHead(403).end()
    res.setHeader('Content-Type', 'application/json')
    if (req.url === '/api/connection-info/') return res.end(JSON.stringify(company))
    if (req.url !== '/api/health') return res.writeHead(404).end()
    probes++
    res.end('{"status":"ok","database":"postgresql","database_ok":true}')
  })
  await new Promise(resolve => tls.listen(0, '127.0.0.1', resolve))
  const target = 'https://127.0.0.1:' + tls.address().port
  try {
    await app.whenReady()
    if (trustMode === 'trusted-fixture') {
      // Trust only the synthetic test CA in the isolated test process and partition.
      const ca = new X509Certificate(await fs.readFile(path.join(fixtures, 'ca.pem')))
      const probe = session.fromPartition('tradeloom-client-endpoint-probe')
      probe.setCertificateVerifyProc(({ hostname, certificate }, callback) => {
        try {
          const cert = new X509Certificate(certificate.data)
          const valid = ca.ca && ca.verify(ca.publicKey) && cert.checkIssued(ca)
            && Date.now() >= Date.parse(ca.validFrom) && Date.now() <= Date.parse(ca.validTo)
            && hostname === '127.0.0.1' && cert.checkIP(hostname)
            && cert.verify(ca.publicKey) && Date.now() >= Date.parse(cert.validFrom)
            && Date.now() <= Date.parse(cert.validTo)
          callback(valid ? 0 : -2)
        } catch { callback(-2) }
      })
    }
    const config = path.join(dataRoot, 'server-config.json')
    const draft = path.join(dataRoot, 'personal-client-endpoint-draft.json')
    const initial = '{"http_port":27417,"external_https_url":"","https_enabled":false}'
    await fs.writeFile(config, initial)
    const origin = 'http://127.0.0.1:27417'
    let verified = false
    let owner = true
    let copied = ''
    let window
    let confirmation = () => ({ response: 0 })
    let activation = null
    let presentedWindow
    let completeTransition
    const transition = new Promise(resolve => { completeTransition = resolve })
    function HiddenWindow(options) {
      window = new BrowserWindow(options)
      window.show = () => {}
      return window
    }
    const backend = async (action, payload) => {
      if (action === 'manage-activate-https') {
        assert.ok(parent.isDestroyed(), 'The old privileged window should have closed')
        assert.equal(window.getTitle(), '正在验证并启用 HTTPS')
        activation = payload
        return { ok: false, message: 'HTTPS 地址未通过本安装身份及连通检查，原连接已恢复。' }
      }
      const status = { ok: owner, running: owner, healthy: owner, console_target: backend.consoleTarget() }
      if (action === 'company-read') return { ...status, company }
      if (action === 'company-save') {
        assert.equal(payload.sessionKey, 'a'.repeat(32))
        company = { ...company, companyName: payload.companyName }
        return { ok: true, company }
      }
      assert.equal(action, 'manage-status')
      return status
    }
    backend.consoleTarget = () => origin + '/enterprise/console/'
    const startupPresentation = {
      options: (width, height) => {
        assert.deepEqual([width, height], [650, 720])
        return { x: 2600, y: 30 }
      },
      show: target => { presentedWindow = target; target.show() },
    }
    const open = createClientEndpoint({
      BrowserWindow: HiddenWindow, session, backend, dataRoot, configuredConsoleOrigin,
      startupPresentation,
      clipboard: { writeText: text => { copied = text } },
      dialog: { showMessageBox: (_parent, options) => options.type === 'question' ? confirmation() : { response: 0 } },
      preparePublish: async () => assert.fail('reading the publication page must not contact Cloudflare'),
      connector: async () => assert.fail('reading the publication page must not write connector state'),
      acquirePublishLock: async () => assert.fail('reading the publication page must not acquire a publish lock'),
    })
    const parent = new BrowserWindow({ show: false })
    const options = {
      parent, origin, authorize: async () => verified,
      consoleSession: { cookies: { get: ({url}) => [{ domain: '127.0.0.1', hostOnly: true, httpOnly: true, secure: url.startsWith('https:'), path: '/', value: 'a'.repeat(32) }] } },
      onActivationStart: () => parent.destroy(), onActivationResult: () => completeTransition(),
    }
    assert.equal(await open(options), false)
    verified = true
    owner = false
    assert.equal(await open(options), true)
    assert.deepEqual([window.getBounds().x, window.getBounds().y], [2600, 30])
    assert.equal(presentedWindow, window, 'the editor uses the cooperative presentation show behavior')

    assert.equal(window.isModal(), false)
    const run = body => window.webContents.executeJavaScript(body)
    const waitForSettings = () => run(`(async () => {
      const save = document.getElementById('save')
      for (let i = 0; i < 400 && save.disabled; i++) await new Promise(resolve => setTimeout(resolve, 25))
      if (save.disabled) throw Error(document.getElementById('publication-status').textContent)
    })()`)
    await run(`(async () => {
      const retry = document.getElementById('retry-read')
      for (let i = 0; i < 400 && retry.hidden; i++) await new Promise(resolve => setTimeout(resolve, 25))
      if (retry.hidden) throw Error('installation check did not offer retry')
    })()`)
    assert.equal(await run('document.getElementById("company-name").value'), '')
    assert.equal(await run('document.getElementById("save").disabled'), true)
    owner = true
    await run('document.getElementById("retry-read").click()')
    await waitForSettings()
    assert.equal(await run('document.title'), '公网发布与个人端连接')
    assert.match(await run('document.getElementById("publication-status").textContent'), /本机 HTTP 地址/)
    assert.equal(await run('document.getElementById("publish-controls").hidden'), false)
    assert.match(await run('document.getElementById("publication-help").textContent'), /Cloudflare 一键发布/)
    async function click(id, value) {
      const button = JSON.stringify(id)
      return run('(async () => {' +
        'const button = document.getElementById(' + button + ');' +
        'const wait = async () => {' +
        'for(let i=0;i<400 && button.disabled;i++) await new Promise(r=>setTimeout(r,25));' +
        'if(button.disabled) throw Error("Action timed out");};' +
        'await wait();' +
        (value === undefined ? '' : 'document.querySelector("#draft").value=' + JSON.stringify(value) + ';') +
        'button.click(); await wait(); return document.querySelector(button.id==="probe"?"#probe-result":"#result").textContent;})()')
    }
    assert.equal(await run('document.getElementById("copy").disabled'), true)
    assert.equal((await run('window.clientEndpoint.copy()')).ok, false)
    assert.equal(copied, '')
    await run('(async () => { for(let i=0;i<400 && document.querySelector("#save-company").disabled;i++) await new Promise(r=>setTimeout(r,25)); document.querySelector("#company-name").value="测试贸易公司" })()')
    assert.match(await click('save-company'), /公司名称已保存/)
    assert.equal(company.companyName, '测试贸易公司')
    assert.match(await click('save', origin), /请输入有效的 HTTPS/)
    await assert.rejects(fs.readFile(draft), { code: 'ENOENT' })
    assert.match(await click('save', target + '/enterprise/'), /尚未启用/)
    if (trustMode === 'trusted-fixture') {
      assert.match(await click('probe'), /尚无法确认它就是本机这套安装/, 'server requests: ' + probes)
      assert.equal(probes, 1)
    } else {
      assert.match(await click('probe'), /连通检查失败/)
      assert.equal(probes, 0)
    }
    assert.deepEqual(JSON.parse(await fs.readFile(draft, 'utf8')), { url: target })

    assert.match(await click('probe', 'https://127.0.0.1:1'), /连通检查失败/)
    window.destroy()
    assert.equal(await open(options), true)
    await run('(async () => { for(let i=0;i<400 && document.querySelector("#save").disabled;i++) await new Promise(r=>setTimeout(r,25)); })()')
    assert.equal(await run('document.querySelector("#draft").value'), target)
    verified = false
    assert.match(await click('save', 'https://127.0.0.1:2'), /重新登录/)
    assert.deepEqual(JSON.parse(await fs.readFile(draft, 'utf8')), { url: target })
    assert.equal(await fs.readFile(config, 'utf8'), initial)
    verified = true
    assert.match(await click('activate', target), /已取消启用/)
    assert.equal(activation, null)
    confirmation = () => { verified = false; return { response: 1 } }
    assert.match(await click('activate', target), /重新登录/)
    assert.equal(activation, null)
    verified = true
    confirmation = () => ({ response: 1 })
    const transitioned = Promise.race([
      transition,
      new Promise((_, reject) => setTimeout(() => reject(new Error('Activation transition timed out')), 10000)),
    ])
    void run('document.querySelector("#activate").click()').catch(() => {})
    await transitioned
    assert.deepEqual(activation, { origin: target, current: origin })
    const httpsParent = new BrowserWindow({ show: false })
    backend.consoleTarget = () => target + '/enterprise/console/'
    assert.equal(await open({ ...options, parent: httpsParent, origin: target }), true)
    await waitForSettings()
    assert.match(await run('document.getElementById("publication-status").textContent'), /当前通过 HTTPS 访问/)
    assert.match(await run('document.getElementById("publication-help").textContent'), /不提供 Cloudflare 发布或重配/)
    assert.equal(await run('document.getElementById("publish-controls").hidden'), true)
    const copiedMessage = await click('copy')
    if (trustMode === 'trusted-fixture') {
      assert.match(copiedMessage, /已复制公司连接/)
      assert.equal(copied, target + '#company=' + company.companyId)
    } else {
      assert.match(copiedMessage, /未能验证/)
      assert.equal(copied, '')
    }
    assert.equal(await run('document.getElementById("activate").hidden'), true)
    assert.equal((await run('window.clientEndpoint.activate("https://other.fixture.test")')).ok, false)
    window.destroy()
    httpsParent.destroy()
    await fs.writeFile(evidence, 'PASS: Electron renderer, synthetic auth/ownership, draft isolation, refused connection, TLS mode=' + trustMode + ', guarded activation and independent transition.\n')
  } finally {
    tls.close()
    await fs.rm(dataRoot, { recursive: true, force: true }).catch(() => {})
  }
}

verify().then(() => app.exit(0), async error => {
  await fs.writeFile(evidence, error.stack)
  app.exit(1)
})
