'use strict'
const { test } = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { readFile, writeFile, mkdtemp, rm } = require('node:fs/promises')
const { tmpdir } = require('node:os')
const { join } = require('node:path')
const { pathToFileURL } = require('node:url')
const { setImmediate: tick } = require('node:timers/promises')
const { createMemoryWindow } = require('../enterprise-dsh/workbench-memory-window.cjs')
const { createAccountProvider } = require('../enterprise-dsh/account-provider.cjs')
const { createAssistantProvider } = require('../enterprise-dsh/assistant-provider.cjs')
const { projectWorkbench } = require('../enterprise-dsh/projection.cjs')

async function fixture(t) {
  const root = await mkdtemp(join(tmpdir(), 'tl-owner-'))
  const lifetime = new AbortController()
  const revision = 'e'.repeat(64)
  const origin = 'https://offline.invalid'
  const state = { user: 'a'.repeat(64), allowed: true, scene: 'customers', revision }
  const policy = { role: 'owner', ui_revision: revision, authentication: { email_verified: true },
    configuration_conflict: false, capabilities: { local_workbench: true, owner_tools: true },
    workbench: { personal: ['customers', 'products', 'records'] } }
  // No HTTP transport. Only the account and role policy reads are defined.
  const session = { async fetch(url) {
    if (url === origin + '/enterprise/workbench/assistant-scope/') {
      const response = Response.json({ scope: state.user, revision: state.revision }, { status: state.allowed ? 200 : 403 })
      if (state.revokeAfterRead) state.allowed = false
      return response
    }
    assert.equal(url, origin + '/enterprise/capabilities/?ui=1')
    return Response.json(policy)
  } }
  await writeFile(join(root, 'release-manifest.json'), '{}')
  const config = { origin, session, mode: 'personal', runtime: { root }, ownsSession: () => true }
  const accounts = createAccountProvider({ ...config, profileBase: join(root, 'accounts') })
  let child
  class Child extends EventEmitter {
    constructor() {
      super()
      child = this
      this.webContents = new EventEmitter()
      this.webContents.ipc = new Map()
      this.webContents.ipc.handle = this.webContents.ipc.set.bind(this.webContents.ipc)
      this.webContents.setWindowOpenHandler = () => {}
    }
    async loadFile(file) { this.webContents.mainFrame = { url: pathToFileURL(file).href } }
    show() {}
    isDestroyed() { return this.dead === true }
    destroy() { this.dead = true; this.emit('closed') }
    invoke(action, ...args) {
      return this.webContents.ipc.get('workbench-memory:' + action)(
        { senderFrame: this.webContents.mainFrame }, ...args)
    }
  }
  const memory = createMemoryWindow({ BrowserWindow: Child, parent: {}, currentScene: () => ({
    id: state.scene, name: '重名场景' }), colorScheme: () => 'light',
    resolveScope: signal => accounts.resolveMemoryScope({ signal, authorize: () => true, policyRevision: revision }),
  })
  t.after(async () => {
    memory.close()
    lifetime.abort()
    await tick()
    await rm(root, { recursive: true, force: true })
  })
  assert.ok(await memory.open())
  const reopen = async () => { memory.close(); assert.ok(await memory.open()); return child }
  const current = () => child.invoke('read').then(result => result?.snapshot)
  const write = async cmd => child.invoke('update', (await current()).revision, cmd)
  let read
  const sessionId = require('node:crypto').randomUUID()
  const roleRead = async () => {
    if (read) return read(sessionId, lifetime.signal)
    const seat = projectWorkbench(policy, 'personal').assistantSeats.get('customers/assistant-center')
    assert.equal(seat.fixed, false)
    const provider = createAssistantProvider({ ...config, profileBase: join(root, 'roles'),
      resolveMemoryScope: args => accounts.resolveMemoryScope(args),
      async launchHost(options) {
        read = options.resolveRoleHandoff
        return { signal: lifetime.signal, async stop() {}, async resolveRoleBinding({sceneId, panelId, roleId}) {
          return { sceneId, panelId, roleId, sessionId, workspaceId:'bound', bindingRevision:'1' }
        } }
      },
    })
    const opened = await provider.open({ ...seat, ...config, policyRevision: revision, generation: 1,
      signal: lifetime.signal, authorizeRequest: () => false, authorizeGuest: () => false,
      recallEpoch: () => 0, isRecallCurrent: purpose => purpose === 'handoff' })
    assert.ok(opened)
    return read(sessionId, lifetime.signal)
  }
  const damageFixture = async () => {
    const scope = await accounts.resolveMemoryScope({
      signal: lifetime.signal, authorize: () => true, policyRevision: revision,
    })
    assert.ok(scope.profileRoot.startsWith(join(root, 'accounts')))
    await writeFile(join(scope.profileRoot, 'workbench-memory.json'), '{')
  }
  return { child, state, current, write, roleRead, reopen, damageFixture }
}

const project = { type: 'save-project', title: '材料', summary: '12 mm', evidence: 'SOURCE-12' }
const proposal = id => ({ type:'propose-project', id, baseVersion:1, title:'材料', summary:'18 mm',
  evidence:'SOURCE-18', status:'', next:'', risks:'', artifacts:'' })

test('verified account window rechecks user, scene, policy and sender, optional role receives handoff only', async t => {
  const { child, state, current, write, roleRead, reopen } = await fixture(t)
  await write({type:'save-handoff',next:'HANDOFF_ONLY'})
  const projectA = (await write(project)).snapshot.scene.projects[0]
  const before = await roleRead()
  assert.match(before,/HANDOFF_ONLY/)
  const staged = await write(proposal(projectA.id))
  assert.equal(staged.ok,true)
  const proposalId = staged.snapshot.scene.projects[0].review.proposals[0].id
  const decision = { type:'review-project', id:projectA.id, proposalId, decision:'approve' }
  const revision = staged.snapshot.revision
  const endpoint = child.webContents.ipc.get('workbench-memory:update')
  assert.equal(await endpoint({senderFrame:{...child.webContents.mainFrame}},revision,decision),null)
  assert.equal(await roleRead(),before)
  state.user = 'b'.repeat(64)
  assert.equal(await child.invoke('update',revision,decision),null)
  assert.ok(child.isDestroyed())
  await reopen()
  assert.deepEqual((await current()).scene.projects,[])
  assert.equal((await write(decision)).code,'MEMORY_NOT_FOUND')
  state.user = 'a'.repeat(64)
  state.scene = 'products'
  const second = await reopen()
  assert.deepEqual((await current()).scene.projects,[])
  assert.equal((await write(decision)).code,'MEMORY_NOT_FOUND')
  state.scene = 'customers'
  assert.equal(await second.invoke('read'),null)
  const third = await reopen()
  state.revision = 'f'.repeat(64)
  assert.equal(await third.invoke('update',revision,decision),null)
  state.revision = 'e'.repeat(64)
  const fourth = await reopen()
  state.allowed = false
  assert.equal(await fourth.invoke('update',revision,decision),null)
  state.allowed = true
  await reopen()
  assert.equal((await current()).revision,revision)
  assert.equal((await write(decision)).ok,true)
  await reopen()
  assert.equal((await current()).scene.projects[0].summary,'18 mm')
  assert.equal(await roleRead(),before)
  assert.doesNotMatch(before,/SOURCE|12 mm|18 mm/)
})

test('unreadable storage allows recovery only after rechecking the active owner', async t => {
  const { child, state, write, damageFixture } = await fixture(t)
  await write(project)
  await damageFixture()
  assert.deepEqual(await child.invoke('read'), { ok:false, code:'MEMORY_UNREADABLE' })
  state.revokeAfterRead = true
  assert.equal(await child.invoke('read'),null)
  assert.ok(child.isDestroyed())
})

test('owner uses actual memory form, separately cancels, rejects and approves without clearing other drafts',
  { skip: !process.env.TRADELOOM_DOM_MODULE }, async t => {
  const { JSDOM } = require(process.env.TRADELOOM_DOM_MODULE)
  const { child, current, write, reopen } = await fixture(t)
  await write(project)
  await write({ ...project, summary:'B-ONLY', evidence:'SHEET-B' })
  const from = f => readFile(join(__dirname,'../enterprise-dsh',f),'utf8')
  const dom = new JSDOM(await from('workbench-memory.html'),{ runScripts:'outside-only' })
  const { window } = dom
  t.after(() => window.close())
  window.TextEncoder = TextEncoder
  let pending, accept = false
  window.confirm = () => accept
  window.workbenchMemory = {
    read: () => pending = child.invoke('read'),
    update: (revision,command) => pending = child.invoke('update',revision,structuredClone(command)),
    invalidateLeave() {},
  }
  const { document } = window
  const settle = async () => { await pending; await tick() }
  const click = (label, parent = document) => {
    const btn = [...parent.querySelectorAll('button')].find(el=>el.textContent===label)
    assert.ok(btn,label)
    btn.click()
  }
  const fields = (form,index,value) => {
    const el = form.querySelectorAll('textarea')[index]
    el.value=value
    el.dispatchEvent(new window.Event('input',{ bubbles:true }))
  }
  const blocks = () => document.querySelectorAll('section > details')
  const expand = el => { el.open=true; el.dispatchEvent(new window.Event('toggle')) }
  const status = () => document.querySelector('#status').textContent
  window.eval(await from('workbench-memory-ui.js'))
  await settle()
  click('项目记忆')
  assert.notEqual(blocks()[0].textContent,blocks()[1].textContent)
  expand(blocks()[1])
  fields(blocks()[1],0,'B-DRAFT')
  expand(blocks()[0])
  fields(blocks()[0],0,'18 mm')
  fields(blocks()[0],1,'')
  click('提交待审建议',blocks()[0])
  assert.match(status(),/证据/)
  assert.equal((await current()).revision,2)
  fields(blocks()[0],1,'SOURCE-18')
  click('提交待审建议',blocks()[0])
  await settle()
  assert.match(status(),/当前项目内容未变/)
  assert.match(blocks()[0].textContent,/待审核/)
  assert.match(blocks()[0].textContent,/原文：12 mm\n建议：18 mm/)
  assert.match(blocks()[0].textContent,/原文：SOURCE-12\n建议：SOURCE-18/)
  assert.doesNotMatch(blocks()[1].textContent,/SOURCE-18/)
  click('采纳并更新项目',blocks()[0])
  click('驳回建议',blocks()[0])
  assert.equal((await current()).revision,3)
  accept=true
  click('驳回建议',blocks()[0])
  await settle()
  assert.match(status(),/已驳回/)
  assert.equal((await current()).scene.projects[0].summary,'12 mm')
  fields(blocks()[0],0,'19 mm')
  fields(blocks()[0],1,'SOURCE-19')
  click('提交待审建议',blocks()[0])
  await settle()
  fields(blocks()[0],0,'LOCAL')
  click('采纳并更新项目',blocks()[0])
  assert.match(status(),/未提交/)
  assert.equal((await current()).revision,5)
  fields(blocks()[0],0,'12 mm')
  click('采纳并更新项目',blocks()[0])
  await settle()
  assert.match(status(),/已采纳/)
  assert.match(blocks()[0].textContent,/原版本 1/)
  assert.match(blocks()[0].textContent,/审核账号/)
  assert.equal(blocks()[1].querySelector('textarea').value,'B-DRAFT')
  assert.equal((await current()).scene.projects[1].summary,'B-ONLY')
  await reopen()
  const saved=(await current()).scene.projects[0]
  assert.equal(saved.summary,'19 mm')
  assert.equal(saved.evidence,'SOURCE-19')
  assert.deepEqual(saved.review.proposals.map(item=>item.status),['rejected','approved'])
})
