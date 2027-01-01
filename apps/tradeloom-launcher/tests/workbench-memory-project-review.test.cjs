'use strict'
const assert = require('node:assert/strict')
const { test } = require('node:test')
const fs = require('node:fs/promises')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { createWorkbenchMemoryStore } = require('../enterprise-dsh/workbench-memory.cjs')

const account = 'a'.repeat(64)
const owner = Object.freeze({ owner: account, title: '同名场景' })
const other = Object.freeze({ owner: 'b'.repeat(64), title: owner.title })
const scene = 'products'
const create = (summary, evidence = '旧单 A2') => ({
  type: 'save-project', title: '同名项目', status: '进行中', summary, evidence, next: '复核', risks: '', artifacts: '',
})
const propose = (id, summary = '18 mm', evidence = '修订单 A3') =>
  ({ ...create(summary, evidence), type: 'propose-project', id, baseVersion: 1 })
const decide = (id, proposalId, decision = 'approve') =>
  ({ type: 'review-project', id, proposalId, decision })
async function setup(t) {
  const root = await fs.mkdtemp(path.join(tmpdir(), 'tl-review-'))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  const bytes = () => fs.readFile(path.join(root, 'workbench-memory.json'), 'utf8')
  const open = (identity = owner, allow = () => true) => createWorkbenchMemoryStore(root, {
    projectOwner: identity, authorize: req => req.identity === identity && allow(req),
  })
  const store = open()
  const update = (version, cmd, target = scene) => store.update(target, version, cmd, owner)
  const read = (target = scene) => open().snapshot(target, owner)
  return { root, open, bytes, update, read }
}

test('same titles stay separate through pending, rejection, owner approval, reload and direct edits', async t => {
  const { root, update, read, bytes } = await setup(t)
  await update(0, { type: 'save-handoff', next: '核对本单' })
  await update(1, create('12 mm'))
  const before = await update(2, create('B原文', 'B原件'))
  const [a,b] = before.scene.projects
  assert.notEqual(a.id,b.id)
  const pending = await update(3, propose(a.id))
  const pendingB = await update(4, propose(b.id, 'B拒绝内容', 'B候选依据'))
  const [pa,pb] = pendingB.scene.projects.map(p => p.review.proposals[0])
  assert.equal(pa.status,'pending')
  assert.equal(pa.baseVersion,1)
  assert.equal(pending.scene.projects[0].summary,'12 mm')
  assert.equal(pending.scene.markdown,before.scene.markdown)
  assert.doesNotMatch(JSON.stringify(pendingB.scene.projects[1]),/修订单 A3|18 mm/)
  const role = createWorkbenchMemoryStore(root, { authorize: req => req.operation === 'read' && req.identity === owner })
  const roleRead = () => role.snapshot(scene, owner)
  assert.doesNotMatch(JSON.stringify(await roleRead()),/修订单 A3|B拒绝内容|proposals|ownerKey/)
  await assert.rejects(role.update(scene,5,decide(a.id,pa.id),owner),{code:'MEMORY_FORBIDDEN'})
  await assert.rejects(update(5,decide(b.id,pa.id)),{code:'MEMORY_NOT_FOUND'})
  await update(5,decide(b.id,pb.id,'reject'))
  await assert.rejects(update(5,decide(a.id,pa.id)),{code:'MEMORY_STALE'})
  await update(6,decide(a.id,pa.id))
  const fresh = await read()
  const [aa,bb] = fresh.scene.projects
  assert.deepEqual([aa.id,aa.summary,aa.evidence,aa.review.version],[a.id,'18 mm','修订单 A3',2])
  assert.deepEqual([bb.id,bb.summary,bb.evidence,bb.review.version],[b.id,'B原文','B原件',1])
  assert.equal(aa.review.history[0].evidence,'旧单 A2')
  assert.equal(aa.review.history[0].summary,'12 mm')
  const receipt = aa.review.proposals[0]
  assert.equal(receipt.id,pa.id)
  assert.equal(receipt.status,'approved')
  assert.equal(receipt.publishedVersion,2)
  assert.ok(receipt.decidedAt && receipt.submittedAt)
  assert.equal(receipt.decidedBy,aa.review.account)
  assert.equal(receipt.submittedBy,aa.review.account)
  assert.equal(bb.review.proposals[0].status,'rejected')
  assert.notEqual(aa.review.account,bb.review.account)
  assert.doesNotMatch(JSON.stringify(fresh),/ownerKey|a{64}/)
  assert.doesNotMatch(await bytes(),/a{64}/)
  assert.doesNotMatch(JSON.stringify(await roleRead()),/B拒绝内容|旧单 A2|proposals/)
  assert.equal(fresh.scene.markdown,before.scene.markdown)
  for (const [project, proposal] of [[a,pa],[b,pb]]) {
    await assert.rejects(update(7,decide(project.id,proposal.id)),{code:'MEMORY_STALE'})
  }
  const direct = await update(7,{...create('20 mm','人工改正 A4'),id:a.id})
  const last = direct.scene.projects[0]
  assert.equal(last.review.version,3)
  assert.equal(last.review.history[1].evidence,'修订单 A3')
  assert.equal(last.review.proposals[0].id,pa.id)
  assert.equal(last.summary,'20 mm')
  assert.equal((await read('customers')).scene.projects.length,0)
})

test('unbound projects stay readable without attributing legacy authors, review requires a bound owner', async t => {
  const { root, read, update, bytes } = await setup(t)
  const legacy = createWorkbenchMemoryStore(root,{authorize: () => true})
  const old = await legacy.update(scene,0,create('legacy'),{ title:'同名场景' })
  const { id } = old.scene.projects[0]
  const original = await bytes()
  const legacyProject = (await read()).scene.projects[0]
  assert.equal(legacyProject.review,undefined)
  assert.equal(legacyProject.summary,'legacy')
  await assert.rejects(update(1,propose(id)),{code:'MEMORY_FORBIDDEN'})
  assert.equal(await bytes(),original)
  const saved = await update(1,{...create('owner version'),id})
  const project = saved.scene.projects[0]
  assert.equal(project.review.version,1)
  assert.equal(project.review.history[0].version,null)
  assert.equal(project.review.history[0].summary,'legacy')
  assert.equal(project.review.history[0].account,null)
  await assert.rejects(legacy.update(scene,2,propose(id),owner),{code:'MEMORY_FORBIDDEN'})
  await assert.rejects(legacy.update(scene,2,{...create('rewrite'),id},owner),{code:'MEMORY_FORBIDDEN'})
  await update(2,propose(id))
})

test('wrong scope, cross-scene, stale candidate, spoofed actor or replacement body cannot publish', async t => {
  const { open, read, update, bytes } = await setup(t)
  const { id } = (await update(0,create('old'))).scene.projects[0]
  const saved = await bytes()
  await assert.rejects(open(other).snapshot(scene,other),{code:'MEMORY_FORBIDDEN'})
  await assert.rejects(open(other).update(scene,1,propose(id),other),{code:'MEMORY_FORBIDDEN'})
  await assert.rejects(update(1,propose(id),'customers'),{code:'MEMORY_NOT_FOUND'})
  for (const cmd of [{...propose(id),owner:'fake'},propose(id,'x',' '),propose(id,'old','旧单 A2'),
                    {...propose(id),status:'x'.repeat(8193)}, {...propose(id),baseVersion:2}]) {
    await assert.rejects(update(1,cmd))
  }
  assert.equal(await bytes(),saved)
  const pending = await update(1,propose(id))
  const candidate = pending.scene.projects[0].review.proposals[0]
  const action = decide(id,candidate.id)
  for (const override of [{id:'absent'}, {decision:'ok'}, {summary:'swap'}, {decidedBy:'forged'}]) {
    await assert.rejects(update(2,{...action,...override}))
  }
  await assert.rejects(open(other).update(scene,2,action,other),{code:'MEMORY_FORBIDDEN'})
  await assert.rejects(update(2,action,'customers'),{code:'MEMORY_NOT_FOUND'})
  await update(2,{...create('manual'),id})
  await assert.rejects(update(3,action),{code:'MEMORY_STALE'})
  const current=(await read()).scene.projects[0]
  assert.equal(current.summary,'manual')
  assert.equal(current.review.proposals[0].status,'outdated')
})

test('approving one of two suggestions retires the other and preserves both original sources', async t => {
  const { update, read, bytes } = await setup(t)
  const { id } = (await update(0,create('12 mm'))).scene.projects[0]
  await update(1,propose(id))
  const pending = await bytes()
  await assert.rejects(update(2,propose(id)),{code:'MEMORY_INVALID'})
  assert.equal(await bytes(),pending)
  const both = await update(2,propose(id,'24 mm','另一份报价 B6'))
  const [first,second] = both.scene.projects[0].review.proposals
  await update(3,decide(id,second.id))
  await assert.rejects(update(4,decide(id,first.id)),{code:'MEMORY_STALE'})
  const project = (await read()).scene.projects[0]
  assert.equal(project.summary,'24 mm')
  assert.equal(project.evidence,'另一份报价 B6')
  assert.equal(project.review.history[0].evidence,'旧单 A2')
  assert.deepEqual(project.review.proposals.map(p=>[p.status,p.values.evidence]),
    [['outdated','修订单 A3'],['approved','另一份报价 B6']])
})

test('revoke before rename leaves pending bytes intact and two simultaneous decisions settle once',async t=>{
  const { open, bytes, update, read, root } = await setup(t)
  const { id } = (await update(0,create('12 mm'))).scene.projects[0]
  const { id: pid } = (await update(1,propose(id))).scene.projects[0].review.proposals[0]
  const before = await bytes()
  const revoked = open(owner, async req => req.operation !== 'write' ||
    !(await fs.readdir(root)).some(name=>name.endsWith('.tmp')))
  await assert.rejects(revoked.update(scene,2,decide(id,pid),owner),{code:'MEMORY_FORBIDDEN'})
  assert.equal(await bytes(),before)
  assert.deepEqual(await fs.readdir(root),['workbench-memory.json'])
  const results = await Promise.allSettled(['approve','reject'].map(choice=>
    open().update(scene,2,decide(id,pid,choice),owner)))
  assert.equal(results.filter(x=>x.status==='fulfilled').length,1)
  assert.equal(results.find(x=>x.status==='rejected').reason.code,'MEMORY_STALE')
  const final=await read()
  assert.equal(final.revision,3)
  const p=final.scene.projects[0]
  assert.equal(p.summary,p.review.proposals[0].status==='approved'?'18 mm':'12 mm')
})
