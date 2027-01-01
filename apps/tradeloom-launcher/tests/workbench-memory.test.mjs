import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { createWorkbenchMemoryStore, sec0Bytes } from '../enterprise-dsh/workbench-memory.cjs';
import { readAccountRules } from '../enterprise-dsh/account-memory-prompt/index.mjs';

const scene = { title: '订单工作台', sessionId: 'synthetic-session' };
const frozen = () => new Date('2026-11-28T04:20:00.000Z');

async function profiles(t) {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'tradeloom-memory-'));
  t.after(() => fs.rm(base, { recursive: true, force: true }));
  const roots = [
    path.join(base, 'first-root', 'company-a', 'account-a'),
    path.join(base, 'first-root', 'company-a', 'account-b'),
    path.join(base, 'first-root', 'company-b', 'account-a'),
    path.join(base, 'second-root', 'company-a', 'account-a'),
  ];
  // These fixtures share intermediate directories on Windows. Only the
  // updates themselves need to race, not creation of the test directories.
  for (const root of roots) await fs.mkdir(root, { recursive: true });
  return roots;
}

function open(root) {
  return createWorkbenchMemoryStore(root, { authorize: async () => true, now: frozen });
}

test('counts the pinned upstream §〇 layout in UTF-8 and stops at the next level-two heading', () => {
  for (const heading of ['§〇', '〇、', '§0']) {
    const body = '## ' + heading + '\n交接\n### 1) 上次交接';
    assert.equal(sec0Bytes('# 任意标题\n' + body + '\n## §一\n境外内容'), Buffer.byteLength(body));
  }
  assert.equal(sec0Bytes('### §〇'), -1);
});

test('retains colliding-timestamp archives and finds current notes after reopening each scope', async (t) => {
  const [root, ...others] = await profiles(t);
  const store = open(root);
  assert.deepEqual(await fs.readdir(root), []);
  const firstHandoff = {
    type: 'save-handoff', previous: '第一轮', activeProjects: '合成订单', changes: '核对编号',
    next: '查看凭证', blockers: '等待回执',
  };
  const first = await store.update('orders', 0, firstHandoff, scene);
  assert.equal(first.health.handoffBytes, sec0Bytes(first.scene.markdown));
  for (const title of ['1) 上次交接', '2) 当前项目', '3) 私有记忆变更', '4) 下一步 / 卡点', '5) 全貌']) {
    assert.ok(first.scene.markdown.includes('### ' + title));
  }
  await store.update('orders', 1, { ...firstHandoff, next: '第二轮', responsible: '采购', deliverable: '报价单', reviewer: '主管', approval: '确认价格' }, { title: '换名后的工作台' });
  const third = await store.update('orders', 2, { ...firstHandoff, next: '第三轮' }, scene);
  assert.deepEqual(third.scene.archive.map(({ title }) => title), ['订单工作台', '换名后的工作台']);
  assert.deepEqual(third.scene.archive.map(({ updatedAt }) => updatedAt), [frozen().toISOString(), frozen().toISOString()]);
  assert.equal(new Set(third.scene.archive.map(({ id }) => id)).size, 2);
  assert.doesNotMatch(first.scene.markdown, /交付与确认/);
  assert.match(third.scene.archive[1].markdown, /负责人\n> 采购[\s\S]*交付物\n> 报价单[\s\S]*验收人\n> 主管[\s\S]*待人工确认\n> 确认价格/);
  assert.equal(third.scene.archive[0].markdown, first.scene.markdown);
  assert.equal(third.scene.archive[0].handoff.next, '查看凭证');
  const project = { type: 'save-project', title: '合成订单', summary: '保存范围', evidence: '合成回执' };
  await store.update('orders', 3, project, scene);
  await store.update('orders', 4, { type: 'set-rules', text: '先核对交接' }, scene);
  await store.update('orders', 5, { type: 'add-notice', text: '核对索引' }, scene);
  await store.update('orders', 6, { type: 'add-task', text: '核对 订单' }, scene);
  const dedup = await store.update('orders', 7, { type: 'add-task', text: '核对\n订单' }, scene);
  assert.equal(dedup.revision, 7);
  assert.equal(dedup.shared.tasks.length, 1);
  await store.update('orders', 7, { type: 'complete-task', id: dedup.shared.tasks[0].id }, scene);
  await store.update('orders', 8, {
    type: 'save-index', title: '验收索引', reference: '合成订单', status: '活',
  }, scene);
  const reopened = await open(root).snapshot('orders', { ...scene, sessionId: 'replacement' });
  assert.equal(reopened.scene.projects.find(({ title }) => title === '合成订单').evidence, '合成回执');
  assert.equal(reopened.scene.archive.length, 2);
  const sameProfile = await store.snapshot('invoices', { title: '发票台' });
  assert.deepEqual(sameProfile.scene.projects, []);
  assert.deepEqual(sameProfile.scene.archive, []);
  assert.equal(sameProfile.rules, '先核对交接');
  assert.equal(sameProfile.shared.notices[0].text, '核对索引');
  assert.equal(sameProfile.shared.tasks[0].completed, true);
  assert.equal(sameProfile.shared.index.find(({ title }) => title === '验收索引').reference, '合成订单');
  for (const other of others) {
    const isolated = await open(other).snapshot('orders', scene);
    assert.equal(isolated.revision, 0);
    assert.deepEqual(isolated.scene.projects, []);
    assert.deepEqual(isolated.shared, { notices: [], tasks: [], index: [] });
  }
});

test('unchanged handoffs and account rules neither consume revisions nor duplicate archives', async (t) => {
  const [root] = await profiles(t);
  const store = open(root);
  const entry = { type: 'save-handoff', next: '看报价\n等确认' };
  const first = await store.update('orders', 0, entry, scene);
  assert.deepEqual(await store.update('orders', 1, { ...entry, next: '  看报价\r\n等确认 ' }, scene), first);
  const rule = { type: 'set-rules', text: '先问交期' };
  const second = await store.update('orders', 1, rule, scene);
  assert.deepEqual(await store.update('orders', 2, rule, scene), second);
  const changed = await store.update('orders', 2, { ...entry, next: '合同核对' }, scene);
  assert.equal(changed.scene.archive.length, 1);
  assert.equal(changed.scene.archive[0].handoff.next, entry.next);
  assert.equal(await readAccountRules(root), rule.text);
});

test('a write beyond the prompt reader limit cannot silently disable existing account rules', async (t) => {
  const [root] = await profiles(t);
  const store = open(root);
  await store.update('orders', 0, { type: 'set-rules', text: '使用中文' }, scene);
  const filename = path.join(root, 'workbench-memory.json');
  const saved = JSON.parse(await fs.readFile(filename, 'utf8'));
  saved.shared.notices.push({ id: 'fixture', text: '' });
  saved.shared.notices[0].text = 'X'.repeat(16 * 1024 * 1024 - Buffer.byteLength(JSON.stringify(saved)));
  await fs.writeFile(filename, JSON.stringify(saved));
  assert.equal(await readAccountRules(root), '使用中文');
  await assert.rejects(store.update('orders', 1, { type: 'add-task', text: '新增' }, scene),
    { code: 'MEMORY_STORAGE_LIMIT' });
  assert.equal(await readAccountRules(root), '使用中文');
  assert.equal((await open(root).snapshot('orders', scene)).revision, 1);
  assert.deepEqual(await fs.readdir(root), ['workbench-memory.json']);
});

test('rejects bad sizes, malformed Unicode, paths and malformed stored UTF-8', async (t) => {
  const [root] = await profiles(t);
  const store = open(root);
  const update = (command) => store.update('orders', 0, command, scene);
  await assert.rejects(update({ type: 'save-handoff', changes: '字'.repeat(683) }), { code: 'MEMORY_LIMIT' });
  await assert.rejects(update({ type: 'save-project', title: '订单', evidence: '字'.repeat(2730) }), { code: 'MEMORY_LIMIT' });
  await assert.rejects(update({ type: 'add-task', text: '字\n'.repeat(10) + '末行' }), { code: 'MEMORY_LIMIT' });
  await assert.rejects(update({ type: 'add-notice', text: '\ud800' }), { code: 'MEMORY_INVALID' });
  await assert.rejects(store.snapshot('../another-account', scene), { code: 'MEMORY_INVALID' });
  const saved = await update({ type: 'save-handoff', changes: '## 注入标题\n' + '字'.repeat(600) });
  assert.match(saved.scene.markdown, /^> ## 注入标题/m);
  assert.equal(sec0Bytes(saved.scene.markdown), Buffer.byteLength(saved.scene.markdown.split('\n\n').slice(1).join('\n\n')));
  const file = path.join(root, 'workbench-memory.json');
  const malformed = Buffer.from([0xff, 0xfe]);
  await fs.writeFile(file, malformed);
  await assert.rejects(store.snapshot('orders', scene), { code: 'MEMORY_UNREADABLE' });
  await assert.rejects(store.update('orders', 1, { type: 'add-notice', text: '合成' }, scene), { code: 'MEMORY_UNREADABLE' });
  assert.deepEqual(await fs.readFile(file), malformed);
});

test('serializes competing revisions and rejects revoked readers and late-revoked writes', async (t) => {
  const [root] = await profiles(t);
  const a = open(root);
  const b = open(root);
  const outcomes = await Promise.allSettled([
    a.update('orders', 0, { type: 'add-notice', text: 'A' }, scene),
    b.update('invoices', 0, { type: 'add-notice', text: 'B' }, scene),
  ]);
  assert.equal(outcomes.filter(({ status }) => status === 'fulfilled').length, 1);
  const rejected = outcomes.find(({ status }) => status === 'rejected');
  assert.equal(rejected.reason.code, 'MEMORY_STALE');
  let writes = 0;
  let reads = 0;
  const revoked = createWorkbenchMemoryStore(root, {
    authorize: async ({ operation, sceneId, command, identity }) => {
      assert.equal(sceneId, 'orders');
      assert.equal(identity, scene);
      return command ? operation === 'read' || ++writes < 3 : ++reads < 2;
    },
  });
  await assert.rejects(revoked.update('orders', 1, { type: 'add-notice', text: '不可保存' }, scene), { code: 'MEMORY_FORBIDDEN' });
  await assert.rejects(revoked.snapshot('orders', scene), { code: 'MEMORY_FORBIDDEN' });
  assert.deepEqual(await fs.readdir(root), ['workbench-memory.json']);
  const current = await a.snapshot('orders', scene);
  assert.equal(current.revision, 1);
  assert.equal(current.shared.notices.length, 1);
  assert.equal((await a.update('orders', 1, { type: 'add-notice', text: '重试' }, scene)).revision, 2);
});

test('accepts 1024 UTF-8 bytes of rules and retains 2 KiB for ordinary shared entries', async (t) => {
  const [root] = await profiles(t);
  const store = open(root);
  const atLimit = '字'.repeat(341) + 'a';
  const saved = await store.update('orders', 0, { type: 'set-rules', text: atLimit }, scene);
  assert.equal(saved.health.rulesLimit, 1024);
  assert.equal(saved.rules, atLimit);
  await assert.rejects(store.update('orders', 1, { type: 'set-rules', text: atLimit + 'b' }, scene),
    { code: 'MEMORY_LIMIT' });
  const notice = '字'.repeat(682) + 'ab';
  const shared = await store.update('orders', 1, { type: 'add-notice', text: notice }, scene);
  assert.equal(shared.shared.notices[0].text, notice);
  assert.equal(shared.rules, atLimit);
});
