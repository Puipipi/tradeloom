const { test } = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { runInNewContext } = require('node:vm')

const source = readFileSync(join(__dirname, '../enterprise-dsh/panel-renderers.js'), 'utf8')
const fragment = source.slice(source.indexOf('function addDatabaseBackup('),
  source.indexOf('window.enterprisePanelRenderers =')) + '\naddDatabaseBackup'
const idle = () => new Promise(resolve => setImmediate(resolve))
const directory = 'Example\\backups\\database'
const latest = { name: 'example.dump', bytes: 42, createdAt: 0, verifiable: true }

async function mount(results) {
  const calls = []
  function el(tag, className, textContent = '') {
    return {
      tag, textContent, children: [], style: {}, isConnected: true,
      append(...nodes) { this.children.push(...nodes) },
      setAttribute(key, value) { this[key] = value },
      addEventListener(key, handler) { this[key] = handler },
      remove() { this.isConnected = false },
    }
  }
  const content = el('div')
  const add = runInNewContext(fragment, { el, requestAnimationFrame: cb => cb() })
  add({ async databaseBackup(action) {
    calls.push(action)
    return results.shift()
  } }, content)
  await idle()
  const [box] = content.children
  const [start, verify, offline] = box.children.filter(n => n.tag === 'button')
  const status = box.children.find(n => n.role === 'status')
  return { calls, box, start, verify, offline, status }
}

test('Backup caption maps separate files to defaults, overrides and an intact archive pair', async () => {
  const { box, calls, status, verify } = await mount([{ ok: true, directory, latest: null }])
  const guide = box.children.find(n => n.tag === 'details')
  assert.ok(guide)
  assert.ok(box.children.some(n => n.tag === 'p' && /附件请另存.*换机/.test(n.textContent)))
  assert.equal(guide.children[0].tag, 'summary')
  assert.match(guide.children[0].textContent, /另存.*工作簿原件.*任务图片.*交付文件/)
  const text = guide.children.map(n => n.textContent).join('\n')
  assert.match(text, /保存位置.*上两级.*数据目录/)
  assert.match(text, /工作簿原件.*private\/intake.*隐藏文件/)
  assert.match(text, /任务图片.*app\/data\/runtime\/uploads/)
  assert.match(text, /交付文件.*app\/data\/runtime\/artifacts.*历史版本/)
  assert.match(text, /默认.*自定义.*实际/)
  assert.match(text, /\.dump.*\.hmac.*改名/)
  assert.match(text, /暂停.*上传.*生成/)
  assert.match(text, /服务配置.*发信凭据/)
  assert.ok(box.children.some(n => n.textContent.includes(directory)))
  assert.doesNotMatch(status.textContent, /已完成|验证通过/)
  assert.equal(verify.disabled, true)
  assert.deepEqual(calls, ['status'])
})

test('The live status distinguishes creating an archive from checking a trial restore', async () => {
  const saved = { ok: true, directory, latest }
  const { calls, start, verify, status } = await mount([saved, saved, { ...saved, verified: true }])
  start.click()
  await idle()
  assert.match(status.textContent, /数据库备份已完成.*工作簿原件.*任务图片.*交付文件不在备份内.*另存/)
  assert.doesNotMatch(status.textContent, /恢复验证通过/)
  assert.equal(verify.disabled, false)
  verify.click()
  await idle()
  assert.match(status.textContent, /验证通过.*临时库.*公司标识.*关键表.*未核对附件/)
  assert.match(status.textContent, /工作簿原件.*任务图片.*交付文件不在备份内.*另存/)
  assert.deepEqual(calls, ['status', 'start', 'verify'])
})

test('An unverified archive never gets a success caption and denied access removes the panel', async () => {
  const { calls, box, start, verify, status } = await mount([
    { ok: true, directory, latest }, { ok: false, code: 'unverified' }, { ok: false, code: 'denied' },
  ])
  verify.click()
  await idle()
  assert.match(status.textContent, /完整性检查失败/)
  assert.doesNotMatch(status.textContent, /已完成|验证通过/)
  assert.equal(verify.disabled, true)
  start.click()
  await idle()
  assert.equal(box.isConnected, false)
  assert.deepEqual(calls, ['status', 'verify', 'start'])
})

test('Returned copy retries pin one job and never claim a remote receipt', async () => {
  const jobId = 'a'.repeat(32)
  const snapshot = { ...latest, jobId, creationRecorded: true, hasSample: true }
  const saved = { ok: true, directory, latest: snapshot }
  const { calls, box, offline, status } = await mount([
    saved, { ok: false, code: 'missing-copy' }, { ok: false, code: 'bad-copy' },
    { ok: false, code: 'copy-only', jobId, checkedAt: 1799999990 },
    { ...saved, verified: true, checkedCopy: 'offline', latest: { ...snapshot, offlineCheckedAt: 1799999999, offlineAt: 1800000000 } },
    { ok: false, code: 'changed' },
  ])
  assert.equal(offline.disabled, false)
  for (const message of [/未找到同号/, /校验失败/, /文件校验通过.*试恢复失败/, /离线副本.*本机恢复验证通过.*订单标识和单号一致/, /最近备份已变更/]) {
    offline.click()
    await idle()
    assert.match(status.textContent, message)
    assert.doesNotMatch(status.textContent, /异机恢复通过|对方已收到|发送成功/)
    if (calls.length === 5) assert.ok(box.children.some(n => n.textContent.includes(jobId)
      && n.textContent.includes('异机收件和恢复均未确认')))
  }
  assert.equal(offline.disabled, true)
  assert.deepEqual(JSON.parse(JSON.stringify(calls)), ['status', ...Array(5).fill({ jobId, copy: 'offline' })])
})

test('Backup IPC rejects extra inputs and withholds results after owner or scene changes', async () => {
  const host = readFileSync(join(__dirname, '../enterprise-dsh/host.cjs'), 'utf8')
  const start = host.indexOf("contents.ipc.handle('enterprise-dsh:database-backup'")
  const end = host.indexOf('\n  })', start)
  assert.ok(start >= 0 && end > start)
  const base = 'http://127.0.0.1:27417'
  const url = base + '/enterprise/'
  let handler, onRequest, calls = 0
  const context = {
    contents: { ipc: { handle: (_, fn) => { handler = fn } } }, databaseBackupAvailable: true,
    activeScene: 'database', base, localSender: event => event.local,
    parent: { isDestroyed: () => false, webContents: { getURL: () => url, mainFrame: { url } } },
    authorize: async () => true,
    databaseBackup: async (request, authorize) => {
      calls++
      assert.equal(await authorize(), true)
      onRequest?.()
      return { ok: true, request }
    },
  }
  runInNewContext(host.slice(start, end + 5), context)
  const pin = { jobId: 'd'.repeat(32), copy: 'offline' }
  const call = (arg, local = true) => handler({ local }, arg)
  for (const invalid of [{ ...pin, path: 'elsewhere' }, { ...pin, jobId: '../' }, { ...pin, copy: 'remote' }]) {
    assert.equal((await call(invalid)).code, 'denied')
  }
  assert.equal((await call(pin, false)).code, 'denied')
  assert.equal(calls, 0)
  assert.equal((await call(pin)).request, pin)
  onRequest = () => { context.authorize = async () => false }
  assert.equal((await call(pin)).code, 'denied')
  context.authorize = async () => true
  onRequest = () => { context.activeScene = 'other' }
  assert.equal((await call(pin)).code, 'denied')
})

test('No success for acknowledgement, another job or the wrong restore scope', async () => {
  const jobId = 'b'.repeat(32)
  const pinned = { ...latest, jobId, offlineCheckedAt: 1799999999, offlineAt: 1800000000 }
  const ok = { ok: true, directory, latest: pinned, verified: true, checkedCopy: 'offline' }
  const { offline, status } = await mount([
    { ok: true, directory, latest: { ...latest, jobId } }, { ...ok, verified: false },
    { ...ok, latest: { ...pinned, jobId: 'c'.repeat(32) } }, { ...ok, checkedCopy: 'local' },
    { ...ok, latest: { ...latest, jobId } },
  ])
  for (let i = 0; i < 4; i++) {
    offline.click()
    await idle()
    assert.match(status.textContent, /失败/)
    assert.doesNotMatch(status.textContent, /验证通过|已完成/)
  }
})
