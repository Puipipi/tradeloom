'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const { tmpdir } = require('node:os');
const path = require('node:path');
const { createWorkbenchMemoryStore } = require('../enterprise-dsh/workbench-memory.cjs');

const owner = Object.freeze({ owner: 'a'.repeat(64), title: '同名场景' });
const other = Object.freeze({ ...owner, owner: 'b'.repeat(64) });
const rules = text => ({ type: 'set-rules', text });
const handoff = next => ({ type: 'save-handoff', next });
const project = summary => ({ type: 'save-project', title: '私有同名项目', summary, evidence: '原件-11' });
const manual = reference => ({ type: 'save-index', title: '目录', reference, status: '待核' });
const propose = (id, baseVersion = 1, reference = '公开摘要') =>
  ({ ...manual(reference), type: 'propose-index', id, baseVersion });
const decide = (id, proposalId, decision = 'approve') => ({ type: 'review-index', id, proposalId, decision });
const denied = { code: 'MEMORY_FORBIDDEN' };
const missing = { code: 'MEMORY_NOT_FOUND' };
const stale = { code: 'MEMORY_STALE' };

async function fixture(t) {
  const root = await fs.mkdtemp(path.join(tmpdir(), 'tl-memory-provenance-'));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const open = (projectOwner = owner, authorize = () => true) => createWorkbenchMemoryStore(root, {
    projectOwner, authorize, now: () => new Date('2025-01-01T00:00:00Z'),
  });
  const store = open();
  const file = path.join(root, 'workbench-memory.json');
  const bytes = () => fs.readFile(file);
  const write = (revision, command, scene = 'orders') => store.update(scene, revision, command, owner);
  const read = (scene = 'orders') => open().snapshot(scene, owner);
  const source = (revision, scene = 'orders') => open().source(scene, revision, owner);
  return { root, file, bytes, open, read, write, source };
}

test('owner binding starts before the first project and restricts role reads to current handoff', async t => {
  const { write, open, bytes, read } = await fixture(t);
  await write(0, rules('账户私有'));
  await write(1, handoff('旧记录'));
  await write(2, handoff('今日交接'));
  await write(3, manual('共享文档'));
  const before = await bytes();
  await assert.rejects(open(owner).snapshot('orders', { ...owner }), denied);
  for (const scene of ['orders', 'empty']) {
    await assert.rejects(open(other).snapshot(scene, other), denied);
    await assert.rejects(open(other).update(scene, 4, rules('替换'), other), denied);
    await assert.rejects(open(other).source(scene, 1, other), denied);
  }
  assert.deepEqual(await bytes(), before);
  await write(4, project('仅项目可见'));
  const role = open(null);
  const restricted = await role.snapshot('orders', owner);
  assert.equal(restricted.scene.handoff.next, '今日交接');
  assert.equal(restricted.scene.markdown, (await read()).scene.markdown);
  assert.deepEqual(restricted.scene.archive, []);
  assert.deepEqual(restricted.scene.projects, []);
  assert.doesNotMatch(JSON.stringify(restricted), /账户私有|旧记录|共享文档|私有同名项目|仅项目可见|ownerKey|accountTag/);
  await assert.rejects(role.update('orders', 5, handoff('改写'), owner), denied);
  await assert.rejects(role.source('orders', 1, owner), denied);
  const again = { ...owner };
  const restored = await open(again).snapshot('orders', again);
  assert.equal(restored.rules, '账户私有');
  assert.doesNotMatch(JSON.stringify(restored), /ownerKey|a{64}|accountTag/);
});

test('pre-tag verified projects still limit access from other scenes before any new write', async t => {
  const { write, open, file, bytes } = await fixture(t);
  await write(0, project('原订单'));
  const legacy = JSON.parse(await bytes());
  delete legacy.accountTag;
  delete legacy.scenes[0].projects[0].review.revision;
  await fs.writeFile(file, JSON.stringify(legacy));
  const original = await bytes();
  await assert.rejects(open(other).snapshot('new', other), denied);
  await assert.rejects(open(null).update('new', 1, manual('错误'), owner), denied);
  assert.deepEqual((await open(null).snapshot('orders', owner)).scene.projects, []);
  assert.deepEqual(await bytes(), original);
  assert.equal((await write(1, rules('新规则'))).scene.projects[0].review.revision, null);
});

test('rule and manual reference sources are revision and scene specific, including clear and legacy edits', async t => {
  const { write, bytes, read, source, open } = await fixture(t);
  const legacy = open(null);
  await legacy.update('orders', 0, rules('旧规则'), { title: '历史' });
  const row = (await legacy.update('orders', 1, manual('旧索引'), { title: '历史' })).shared.index[0];
  await write(2, rules('首版'));
  await write(3, { ...manual('索引一'), id: row.id });
  await write(4, rules(''), 'reports');
  await write(5, { ...manual('索引二'), id: row.id }, 'reports');
  assert.deepEqual((await source(3)).legacy, { text: '旧规则' });
  assert.equal((await source(3)).values.text, '首版');
  assert.equal((await source(4)).legacy.reference, '旧索引');
  assert.equal((await source(4)).legacy.updatedAt, row.updatedAt);
  assert.equal((await source(4)).values.reference, '索引一');
  assert.equal((await source(5, 'reports')).values.text, '');
  assert.equal((await source(6, 'reports')).id, row.id);
  assert.equal((await source(6, 'reports')).legacy, undefined);
  await assert.rejects(source(3, 'reports'), missing);
  await assert.rejects(source(1), missing);
  await assert.rejects(source('3'), { code: 'MEMORY_INVALID' });
  let calls = 0;
  await assert.rejects(open(owner, () => ++calls < 2).source('orders', 3, owner), denied);
  const before = await bytes();
  assert.equal((await write(6, rules(''))).revision, 6);
  assert.deepEqual(await bytes(), before);
  const latest = await read();
  assert.equal(latest.rules, '');
  assert.equal(latest.shared.index[0].reference, '索引二');
  assert.doesNotMatch(JSON.stringify(latest), /旧规则|旧索引|首版|索引一|publications/);
});

test('archive keeps saved handoff text and counts through new projects and title changes', async t => {
  const { write, open } = await fixture(t);
  const saved = await write(0, handoff('原任务'));
  assert.equal(saved.scene.handoffRevision, 1);
  const created = await write(1, project('版本一'));
  assert.notEqual(created.scene.markdown, saved.scene.markdown);
  const renamed = { ...owner, title: '新标题' };
  const next = await open(renamed).update('orders', 2, handoff('新任务'), renamed);
  const archive = next.scene.archive[0];
  assert.equal(archive.markdown, saved.scene.markdown);
  assert.equal(archive.sourceRevision, 1);
  assert.deepEqual(archive.handoff, saved.scene.handoff);
  assert.doesNotMatch(next.scene.markdown, /原任务|版本一/);
  assert.match(next.scene.markdown, /新标题/);
});

test('only the exact approved reference crosses scenes and later approval keeps its stable identity', async t => {
  const { write, read, source, bytes } = await fixture(t);
  const a = (await write(0, project('内部甲'))).scene.projects[0];
  const b = (await write(1, project('内部乙'))).scene.projects[1];
  const command = propose(a.id);
  const pending = write(2, command);
  command.reference = '事后替换';
  const proposal = (await pending).scene.projects[0].review.shares[0];
  assert.equal(proposal.values.reference, '公开摘要');
  assert.equal(proposal.submittedRevision, 3);
  assert.deepEqual((await read('reports')).shared.index, []);
  const approve = decide(a.id, proposal.id);
  const before = await bytes();
  await assert.rejects(write(3, approve, 'reports'), missing);
  await assert.rejects(write(3, decide(b.id, proposal.id)), missing);
  await assert.rejects(write(3, { ...approve, reference: '偷换' }), { code: 'MEMORY_INVALID' });
  await assert.rejects(write(3, { ...manual('绕过'), projectId: a.id }), { code: 'MEMORY_INVALID' });
  await assert.rejects(write(3, propose(a.id)), { code: 'MEMORY_INVALID' });
  await assert.rejects(write(3, propose(b.id, 1, '   ')), { code: 'MEMORY_INVALID' });
  assert.deepEqual(await bytes(), before);
  const result = await write(3, approve);
  const entry = result.shared.index[0];
  assert.equal(result.scene.projects[0].review.shares[0].decidedRevision, 4);
  assert.deepEqual(Object.keys(entry).sort(), ['id', 'reference', 'status', 'title', 'updatedAt']);
  assert.equal(entry.reference, '公开摘要');
  const peer = await read('reports');
  assert.deepEqual(peer.shared.index, [entry]);
  for (const secret of [a.id, proposal.id, '原件-11', '内部甲', '内部乙', '私有同名项目', '事后替换']) {
    assert.equal(JSON.stringify(peer).includes(secret), false);
  }
  assert.doesNotMatch(peer.scene.markdown, /公开摘要/);
  await assert.rejects(write(4, approve), stale);
  await assert.rejects(write(4, { ...manual('覆盖'), id: entry.id }, 'reports'), denied);
  await write(4, { ...project('内部新版'), id: a.id });
  const rev = (await write(5, propose(a.id, 2, '另行核准'))).scene.projects[0].review;
  assert.equal(rev.history[0].revision, 1);
  assert.equal(rev.history[0].summary, '内部甲');
  assert.equal(rev.revision, 5);
  assert.equal((await read('reports')).shared.index[0].reference, '公开摘要');
  const update = await write(6, decide(a.id, rev.shares[1].id));
  assert.equal(update.shared.index.length, 1);
  assert.equal(update.shared.index[0].id, entry.id);
  assert.equal(update.shared.index[0].reference, '另行核准');
  const first = await source(4);
  assert.equal(first.projectId, a.id);
  assert.equal(first.projectVersion, 1);
  assert.equal(first.proposalId, proposal.id);
  assert.equal(first.values.reference, '公开摘要');
  assert.equal((await source(7)).projectVersion, 2);
  await assert.rejects(source(4, 'reports'), missing);
});

test('reject and supersession by direct or reviewed project edits do not publish an index', async t => {
  const { write, read } = await fixture(t);
  const { id } = (await write(0, project('初稿'))).scene.projects[0];
  const getShares = result => result.scene.projects[0].review.shares;
  const rejected = getShares(await write(1, propose(id)))[0];
  assert.equal(getShares(await write(2, decide(id, rejected.id, 'reject')))[0].status, 'rejected');
  await assert.rejects(write(3, decide(id, rejected.id)), stale);
  const pending = getShares(await write(3, propose(id)))[1];
  const direct = await write(4, { ...project('人工更新'), id });
  assert.equal(getShares(direct)[1].status, 'outdated');
  await assert.rejects(write(5, decide(id, pending.id)), stale);
  await assert.rejects(write(5, propose(id)), stale);
  const latest = getShares(await write(5, propose(id, 2)))[2];
  const proposal = await write(6, { ...project('有凭据的建议'), type: 'propose-project', id, baseVersion: 2,
    status: '待核', next: '', risks: '', artifacts: '' });
  const accepted = await write(7, { type: 'review-project', id, decision: 'approve',
    proposalId: proposal.scene.projects[0].review.proposals[0].id });
  assert.equal(accepted.scene.projects[0].summary, '有凭据的建议');
  assert.equal(getShares(accepted)[2].status, 'outdated');
  await assert.rejects(write(8, decide(id, latest.id)), stale);
  assert.deepEqual((await read('reports')).shared.index, []);
});

test('last-moment revocation and competing reviews cannot leak or double publish', async t => {
  const { open, write, bytes, root, read } = await fixture(t);
  const { id } = (await write(0, project('保留'))).scene.projects[0];
  const pending = (await write(1, propose(id))).scene.projects[0].review.shares[0];
  const approve = decide(id, pending.id);
  const before = await bytes();
  const revoked = open(owner, async req => req.operation !== 'write' ||
    !(await fs.readdir(root)).some(name => name.endsWith('.tmp')));
  await assert.rejects(revoked.update('orders', 2, approve, owner), denied);
  assert.deepEqual(await bytes(), before);
  assert.deepEqual(await fs.readdir(root), ['workbench-memory.json']);
  const results = await Promise.allSettled([approve, decide(id, pending.id, 'reject')].map(command =>
    open().update('orders', 2, command, owner)));
  assert.equal(results.filter(r => r.status === 'fulfilled').length, 1);
  assert.equal(results.find(r => r.status === 'rejected').reason.code, 'MEMORY_STALE');
  const final = await read();
  assert.equal(final.revision, 3);
  const approved = final.scene.projects[0].review.shares[0].status === 'approved';
  assert.equal(final.shared.index.length, approved ? 1 : 0);
  assert.equal(JSON.parse(await bytes()).publications?.length ?? 0, approved ? 1 : 0);
});

test('a changed approved target fails closed instead of overwriting a conflicting record', async t => {
  const { write, file, bytes } = await fixture(t);
  const { id } = (await write(0, project('原文'))).scene.projects[0];
  const first = (await write(1, propose(id))).scene.projects[0].review.shares[0];
  await write(2, decide(id, first.id));
  const next = (await write(3, propose(id, 1, '核对后的摘要'))).scene.projects[0].review.shares[1];
  const inconsistent = JSON.parse(await bytes());
  inconsistent.shared.index[0].reference = '不同来源';
  await fs.writeFile(file, JSON.stringify(inconsistent));
  const before = await bytes();
  await assert.rejects(write(4, decide(id, next.id)), stale);
  assert.deepEqual(await bytes(), before);
});
