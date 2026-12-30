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
  const [start, verify] = box.children.filter(n => n.tag === 'button')
  const status = box.children.find(n => n.role === 'status')
  return { calls, box, start, verify, status }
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
