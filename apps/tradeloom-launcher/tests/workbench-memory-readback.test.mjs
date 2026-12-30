import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { pathToFileURL } from 'node:url';
import { createWorkbenchMemoryStore } from '../enterprise-dsh/workbench-memory.cjs';
import { createMemoryWindow } from '../enterprise-dsh/workbench-memory-window.cjs';
import { readAccountRules } from '../enterprise-dsh/account-memory-prompt/index.mjs';

const memoryFile = root => path.join(root, 'workbench-memory.json');
const owner = Object.freeze({ owner: 'synthetic-A', title: 'Overview' });
const sceneId = 'center';

async function profile(t) {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'memory-readback-'));
  t.after(async () => {
    await fs.rm(memoryFile(root), { force: true });
    await fs.rmdir(root); // Fail if any temporary writes remain.
  });
  return root;
}

function seed(root, identity = owner) {
  let revision = 0;
  const store = createWorkbenchMemoryStore(root, {
    authorize: r => r.identity === identity && [sceneId, 'products'].includes(r.sceneId),
    now: () => new Date(Date.UTC(2026, 0, 1, 0, 0, revision)),
  });
  return async (command, scene = sceneId) => {
    const result = await store.update(scene, revision, command, identity);
    revision = result.revision;
    return result;
  };
}

function reader(root, identity = owner, scene = sceneId) {
  return createWorkbenchMemoryStore(root, {
    authorize: r => r.operation === 'read' && r.identity === identity && r.sceneId === scene,
  });
}

test('empty, denied and unreadable results are distinct and reads never create a store', async t => {
  const root = await profile(t);
  const store = reader(root);
  const fresh = await store.snapshot(sceneId, owner);
  assert.equal(fresh.revision, 0);
  assert.equal(fresh.rules, '');
  assert.equal(fresh.scene.updatedAt, undefined);
  assert.equal(fresh.scene.handoffTitle, undefined);
  assert.ok(Object.values(fresh.scene.handoff).every(value => value === ''));
  assert.deepEqual(fresh.shared, { notices: [], tasks: [], index: [] });
  assert.deepEqual(await fs.readdir(root), []);
  await fs.writeFile(memoryFile(root), '{broken');
  await assert.rejects(store.snapshot(sceneId, owner), { code: 'MEMORY_UNREADABLE' });
  await assert.rejects(createWorkbenchMemoryStore(root).snapshot(sceneId, owner), { code: 'MEMORY_FORBIDDEN' });
  await assert.rejects(store.snapshot(sceneId, { ...owner }), { code: 'MEMORY_FORBIDDEN' });
  await assert.rejects(store.snapshot('products', owner), { code: 'MEMORY_FORBIDDEN' });
  assert.equal(await fs.readFile(memoryFile(root), 'utf8'), '{broken');
});

test('a read-only snapshot keeps saved source, archive, shared data and live title separate', async t => {
  const root = await profile(t);
  const save = seed(root);
  const old = await save({ type: 'save-handoff', next: 'ARCHIVED' });
  const current = await save({ type: 'save-handoff', next: 'CURRENT', previous: 'MANUAL',
    responsible: 'planner', reviewer: 'reviewer', deliverable: 'sample', approval: 'pending' });
  const project = await save({ type: 'save-project', title: 'PROJECT', evidence: 'EVIDENCE', artifacts: 'ARTIFACT' });
  await save({ type: 'save-handoff', next: 'OTHER_SCENE' }, 'products');
  await save({ type: 'set-rules', text: 'RULE' });
  await save({ type: 'add-notice', text: 'NOTICE' });
  await save({ type: 'add-task', text: 'TASK' });
  const last = await save({ type: 'save-index', title: 'INDEX', reference: 'sheet A2', status: 'unverified' });
  const before = await fs.readFile(memoryFile(root));
  const renamed = Object.freeze({ ...owner, title: 'Renamed' });
  const store = reader(root, renamed);
  const snapshot = await store.snapshot(sceneId, renamed);
  const { scene, shared, health } = snapshot;
  assert.deepEqual(Object.keys(snapshot).sort(), ['health', 'revision', 'rules', 'scene', 'shared']);
  assert.equal(snapshot.revision, 8);
  assert.equal(scene.id, sceneId);
  assert.equal(scene.title, renamed.title);
  assert.equal(scene.handoffTitle, owner.title);
  assert.equal(scene.updatedAt, current.scene.updatedAt);
  assert.notEqual(scene.updatedAt, project.scene.projects[0].updatedAt);
  assert.deepEqual(scene.handoff, current.scene.handoff);
  assert.equal(scene.handoff.previous, 'MANUAL');
  assert.equal(scene.archive.length, 1);
  assert.equal(scene.archive[0].title, owner.title);
  assert.equal(scene.archive[0].updatedAt, old.scene.updatedAt);
  assert.equal(scene.archive[0].handoff.next, 'ARCHIVED');
  assert.equal(scene.archive[0].markdown, old.scene.markdown);
  assert.deepEqual(scene.projects, project.scene.projects);
  assert.equal(scene.projects[0].evidence, 'EVIDENCE');
  assert.deepEqual(shared, last.shared);
  assert.equal(shared.index[0].reference, 'sheet A2');
  assert.equal(shared.tasks[0].completed, false);
  assert.equal(shared.notices[0].text, 'NOTICE');
  assert.equal(snapshot.rules, 'RULE');
  assert.equal(await readAccountRules(root), 'RULE');
  assert.match(scene.markdown, /^# Renamed /);
  assert.match(scene.markdown, /CURRENT/);
  assert.ok(scene.markdown.includes(scene.archive[0].id));
  assert.doesNotMatch(scene.markdown, /ARCHIVED|EVIDENCE|ARTIFACT|PROJECT|RULE|NOTICE|TASK|INDEX/);
  assert.doesNotMatch(JSON.stringify(snapshot), /OTHER_SCENE|synthetic-A/);
  assert.equal(health.handoffBytes, Buffer.byteLength(scene.markdown.slice(scene.markdown.indexOf('## §〇'))));
  const other = await reader(root, owner, 'products').snapshot('products', owner);
  assert.deepEqual(other.shared, shared);
  assert.equal(other.rules, snapshot.rules);
  assert.equal(other.scene.handoff.next, 'OTHER_SCENE');
  assert.deepEqual(other.scene.projects, []);
  assert.deepEqual(other.scene.archive, []);
  const unseen = await reader(root, owner, 'customers').snapshot('customers', owner);
  assert.equal(unseen.scene.handoff.next, '');
  assert.deepEqual(unseen.shared, shared);
  await assert.rejects(store.update(sceneId, snapshot.revision,
    { type: 'complete-task', id: shared.tasks[0].id }, renamed), { code: 'MEMORY_FORBIDDEN' });
  assert.deepEqual(await fs.readFile(memoryFile(root)), before);
});

test('snapshot rechecks its exact read scope after disk access, even for a missing file', async t => {
  const root = await profile(t);
  for (const populated of [false, true]) {
    if (populated) await seed(root)({ type: 'save-handoff', next: 'PRIVATE_A' });
    let checks = 0;
    const store = createWorkbenchMemoryStore(root, { authorize: request => {
      assert.equal(request.identity, owner);
      assert.equal(request.sceneId, sceneId);
      assert.equal(request.operation, 'read');
      return ++checks === 1;
    } });
    await assert.rejects(store.snapshot(sceneId, owner), { code: 'MEMORY_FORBIDDEN' });
    assert.equal(checks, 2);
  }
});

// Only the Electron window and scope service are doubles. Exercise the real child
// handlers and the real store, including the post-read verification barrier.
function childHarness(t, scope) {
  let child;
  let current = { id: sceneId, name: owner.title };
  class Child extends EventEmitter {
    constructor() {
      super();
      child = this;
      this.handlers = new Map();
      this.webContents = Object.assign(new EventEmitter(), {
        mainFrame: {}, setWindowOpenHandler() {},
        ipc: { handle: (name, fn) => this.handlers.set(name, fn) },
      });
    }
    loadFile(file) { this.webContents.mainFrame.url = pathToFileURL(file).href; }
    show() {}
    isDestroyed() { return !!this.closed; }
    destroy() { this.closed = true; this.emit('closed'); }
    read(frame = this.webContents.mainFrame) {
      return this.handlers.get('workbench-memory:read')({ senderFrame: frame });
    }
  }
  const window = createMemoryWindow({ BrowserWindow: Child, colorScheme: () => 'dark',
    currentScene: () => current, resolveScope: scope });
  t.after(() => window.close());
  return { window, child: () => child, leaveScene: () => { current = undefined; } };
}

test('late account A read is suppressed after switching to B at identical scene and revision', async t => {
  const a = await profile(t);
  const b = await profile(t);
  const bOwner = Object.freeze({ owner: 'synthetic-B', title: owner.title });
  await seed(a)({ type: 'save-handoff', next: 'PRIVATE_A' });
  await seed(b, bOwner)({ type: 'save-handoff', next: 'PRIVATE_B' });
  const before = await Promise.all([a, b].map(root => fs.readFile(memoryFile(root))));
  let active = a;
  const reached = Promise.withResolvers();
  const resume = Promise.withResolvers();
  let untilPause = 0;
  const h = childHarness(t, async signal => {
    const bound = active;
    return { profileRoot: bound, identity: bound === a ? owner.owner : bOwner.owner,
      async verify() {
        if (untilPause && --untilPause === 0) {
          reached.resolve();
          await resume.promise;
        }
        return !signal.aborted && active === bound;
      } };
  });
  assert.equal(await h.window.open(), true);
  const old = h.child();
  const first = await old.read();
  assert.equal(first.snapshot.scene.handoff.next, 'PRIVATE_A');
  assert.equal(await old.read({ ...old.webContents.mainFrame }), null);
  untilPause = 2;
  const pending = old.read();
  await Promise.race([reached.promise, pending.then(() => assert.fail('returned before recheck'))]);
  active = b;
  resume.resolve();
  assert.equal(await pending, null);
  assert.ok(old.isDestroyed());
  assert.equal(await h.window.open(), true);
  const next = await h.child().read();
  assert.equal(next.snapshot.revision, first.snapshot.revision);
  assert.equal(next.snapshot.scene.id, first.snapshot.scene.id);
  assert.equal(next.snapshot.scene.handoff.next, 'PRIVATE_B');
  assert.doesNotMatch(JSON.stringify(next), /PRIVATE_A/);
  assert.equal(await old.read(), null);
  h.leaveScene();
  assert.equal(await h.child().read(), null);
  assert.deepEqual(await Promise.all([a, b].map(root => fs.readFile(memoryFile(root)))), before);
});

test('scope missing at open and an unreadable file in a live child have different outcomes', async t => {
  const root = await profile(t);
  let allowed = false;
  const h = childHarness(t, async () => allowed && ({
    profileRoot: root, identity: owner.owner, verify: async () => allowed,
  }));
  assert.equal(await h.window.open(), false);
  assert.equal(h.child(), undefined);
  allowed = true;
  await fs.writeFile(memoryFile(root), Buffer.from([0xff]));
  assert.equal(await h.window.open(), true);
  assert.deepEqual(await h.child().read(), { ok: false, code: 'MEMORY_UNREADABLE' });
  allowed = false;
  assert.equal(await h.child().read(), null);
  assert.ok(h.child().isDestroyed());
});
