/*
 * sec0Bytes and §〇 section layout adapted from 淋雨家工作台.
 * https://github.com/mashanglinyu/luanyujia-workbench/blob/873b53f11a7cf73f9e08efe472025ccf589a4c7d/12-%E6%BA%90%E7%A0%81%E7%85%A7%E6%90%AC/%E5%B7%A5%E5%85%B7/%E5%9C%BA%E6%99%AF%E8%AE%B0%E5%BF%86.mjs
 *
 * MIT License
 *
 * Copyright (c) 2026 淋雨家 (mashanglinyu)
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

const fs = require('node:fs/promises');
const path = require('node:path');
const { createHash, randomUUID } = require('node:crypto');
const { TextDecoder } = require('node:util');

const HANDOFF_FIELDS = ['previous', 'activeProjects', 'changes', 'next', 'blockers', 'responsible', 'deliverable', 'reviewer', 'approval'];
const PROJECT_FIELDS = ['title', 'status', 'summary', 'evidence', 'next', 'risks', 'artifacts'];
const INDEX_FIELDS = ['title', 'reference', 'status'];
const RULES_LIMIT = 1024;
// Match the account-memory-prompt reader. A larger store silently loses
// global rules when a new prompt is assembled.
const STORE_LIMIT = 16 * 1024 * 1024;
const pendingUpdates = new Map();

function sec0Bytes(txt) {
  const h = txt.search(/^## (?:§〇|〇、|§0)/m);
  if (h < 0) return -1;
  const rest = txt.slice(h);
  const next = rest.indexOf('\n## ', 5);
  return Buffer.byteLength(next >= 0 ? rest.slice(0, next) : rest);
}

function memoryError(code, message) {
  return Object.assign(new Error(message), { code });
}

function text(value = '') {
  if (typeof value !== 'string' || Buffer.from(value, 'utf8').toString('utf8') !== value) {
    throw memoryError('MEMORY_INVALID', '记忆内容必须是有效的 UTF-8 文本。');
  }
  return value.replace(/\r\n?/g, '\n').trim();
}

function limit(value, bytes, lines = Infinity) {
  if (Buffer.byteLength(value) > bytes || value.split('\n').length > lines) {
    throw memoryError('MEMORY_LIMIT', '记忆内容超过字节数或行数上限。');
  }
  return value;
}

function required(value) {
  if (!value) throw memoryError('MEMORY_INVALID', '请填写必填的记忆内容。');
  return value;
}

function fields(source, names) {
  return Object.fromEntries(names.map((name) => [name, text(source[name])]));
}

function asQuote(value) {
  return (value || '（无）').split('\n').map((line) => '> ' + line).join('\n');
}

function projectMarkdown(project) {
  return [
    '# ' + project.title,
    ...[
      ['状态', project.status], ['摘要', project.summary], ['依据', project.evidence],
      ['下一步', project.next], ['风险', project.risks], ['产物', project.artifacts],
    ].map(([label, value]) => '## ' + label + '\n' + asQuote(value)),
  ].join('\n\n');
}

function handoffMarkdown(scene, title, projectCount = scene.projects.length) {
  const latest = scene.archive.at(-1);
  const sections = [
    '## §〇 当前交接',
    '### 1) 上次交接\n' + asQuote(scene.handoff.previous)
      + (latest ? '\n- 上次交接已归档：' + latest.id : ''),
    '### 2) 当前项目\n' + asQuote(scene.handoff.activeProjects),
    '### 3) 私有记忆变更\n' + asQuote(scene.handoff.changes),
    '### 4) 下一步 / 卡点\n下一步\n' + asQuote(scene.handoff.next) + '\n卡点\n'
      + asQuote(scene.handoff.blockers),
    '### 5) 全貌（自动生成）\n- 项目记忆 ' + projectCount
      + ' 份 · 交接归档 ' + scene.archive.length + ' 份 · 共享索引见记忆面板',
  ];
  const checks = [['负责人', 'responsible'], ['交付物', 'deliverable'], ['验收人', 'reviewer'], ['待人工确认', 'approval']]
    .filter(([, key]) => scene.handoff[key])
    .map(([label, key]) => label + '\n' + asQuote(scene.handoff[key]));
  if (checks.length) sections.push('### 6) 交付与确认\n' + checks.join('\n'));
  return '# ' + title + ' · 场景私有记忆\n\n' + sections.join('\n\n');
}

function upsert(list, id, entry) {
  if (id === undefined) {
    id = randomUUID();
    list.push({ id, ...entry });
    return id;
  }
  const index = list.findIndex((item) => item.id === id);
  if (index < 0) throw memoryError('MEMORY_NOT_FOUND', '没有找到该记忆条目。');
  list[index] = { id, ...entry };
  return id;
}

function ordinary(value) {
  return limit(text(value), 2048, 10);
}

// A project belongs to the verified private account that saved this version.
// No identity comes from the renderer, a title, or the free-text owner fields.
function hasAccountScope(identity) {
  return typeof identity?.owner === 'string' && /^[a-f0-9]{64}$/.test(identity.owner);
}

function projectKey(identity, sceneId, id) {
  if (!hasAccountScope(identity)) return null;
  return createHash('sha256').update(JSON.stringify(['project-owner-v1', identity.owner, sceneId, id])).digest('hex');
}

function projectDenied() {
  throw memoryError('MEMORY_FORBIDDEN', '无法核对当前账号和项目归属。');
}

function accountTag(identity) {
  if (!hasAccountScope(identity)) return null;
  return createHash('sha256').update('workbench-memory-v1:' + identity.owner).digest('hex');
}

// The profile directory is still chosen exclusively by the verified host.
// A bound store cannot be reopened as a different account via an empty scene.
function checkAccount(data, identity) {
  if (Object.hasOwn(data, 'accountTag')) {
    if (!data.accountTag || accountTag(identity) !== data.accountTag) projectDenied();
    return true;
  }
  // Older stores may already have verified project owners but no account tag.
  let bound = false;
  for (const scene of data.scenes) {
    for (const project of scene.projects) {
      if (!project.review) continue;
      const key = projectKey(identity, scene.id, project.id);
      if (!key || key !== project.review.ownerKey) projectDenied();
      bound = true;
    }
  }
  return bound;
}

function indexFields(command) {
  const value = fields(command, INDEX_FIELDS);
  required(value.title);
  required(value.reference);
  limit(Object.values(value).join('\n'), 2048, 10);
  return value;
}

// Keep prior text separate from ordinary snapshots. Historical entries carry
// their originating scene, never a renderer-provided owner or source path.
function recordPublication(data, scene, updatedAt, kind, values, previous, link = {}) {
  if (!data.accountTag) return;
  const log = data.publications ??= [];
  const event = { revision: data.revision + 1, sceneId: scene.id, updatedAt, kind, values, ...link };
  if (previous && !log.some(row => row.kind === kind && row.id === link.id)) {
    // The prior value predates version tracking. Do not invent its author or revision.
    event.legacy = previous;
  }
  log.push(event);
}

function projectFields(source) {
  const project = fields(source, PROJECT_FIELDS);
  required(limit(project.title, 256, 1));
  limit(projectMarkdown(project), 8192);
  return project;
}

function publishProject(project, values, updatedAt, ownerKey, revision, approved) {
  const account = ownerKey.slice(0, 12);
  const review = project.review ?? { ownerKey, version: 0, history: [], proposals: [] };
  if (project.title) {
    // A legacy record has no verified author or version. Keep the original as such.
    review.history.push({ ...fields(project, PROJECT_FIELDS), updatedAt: project.updatedAt,
      version: review.version || null, account: review.version ? account : null,
      revision: review.revision ?? null });
  }
  review.version++;
  review.revision = revision;
  for (const candidate of [...review.proposals, ...(review.shares ?? [])]) {
    if (candidate.status === 'pending') {
      candidate.status = 'outdated';
      candidate.outdatedAt = updatedAt;
    }
  }
  if (approved) approved.publishedVersion = review.version;
  Object.assign(project, values, { markdown: projectMarkdown(values), updatedAt, review });
}

function changeProject(data, scene, command, updatedAt, editor) {
  const { type, id } = command;
  const direct = type === 'save-project';
  const create = direct && id === undefined;
  const project = create ? { id: randomUUID() }
    : typeof id === 'string' && scene.projects.find(item => item.id === id);
  if (!project) throw memoryError('MEMORY_NOT_FOUND', '没有找到该项目。');
  const ownerKey = projectKey(editor, scene.id, project.id);
  const review = project.review;
  if (review && (!ownerKey || review.ownerKey !== ownerKey)) projectDenied();
  if (direct) {
    const values = projectFields(command);
    if (ownerKey) {
      publishProject(project, values, updatedAt, ownerKey, data.revision + 1);
    } else {
      // Keep existing direct-author stores working without inventing an owner.
      Object.assign(project, values, { markdown: projectMarkdown(values), updatedAt });
    }
    if (create) scene.projects.push(project);
    return;
  }
  if (!ownerKey || !review) projectDenied();
  const account = ownerKey.slice(0, 12);
  const invalid = () => { throw memoryError('MEMORY_INVALID', '请核对项目修改和依据。'); };
  const stale = () => { throw memoryError('MEMORY_STALE', '项目或建议已更新，请重新读取。'); };
  if (type === 'propose-index' || type === 'review-index') {
    // A project approval never implies permission to publish even its title.
    // Only explicitly supplied, separately reviewed index fields can cross scenes.
    const shares = review.shares ??= [];
    if (type === 'propose-index') {
      const keys = ['type', 'id', 'baseVersion', ...INDEX_FIELDS];
      if (Object.keys(command).length !== keys.length || !keys.every(k => Object.hasOwn(command, k))) invalid();
      if (command.baseVersion !== review.version) stale();
      const values = indexFields(command);
      if (shares.some(s => s.status === 'pending')) invalid();
      shares.push({ id: randomUUID(), baseVersion: review.version, values, status: 'pending',
        submittedAt: updatedAt, submittedBy: account, submittedRevision: data.revision + 1 });
      return;
    }
    if (typeof command.proposalId !== 'string' ||
        Object.keys(command).some(k => !['type', 'id', 'proposalId', 'decision'].includes(k)) ||
        !['approve', 'reject'].includes(command.decision)) invalid();
    const share = shares.find(s => s.id === command.proposalId);
    if (!share) throw memoryError('MEMORY_NOT_FOUND', '没有找到该项目的共享建议。');
    if (share.status !== 'pending' || share.baseVersion !== review.version) stale();
    const approve = command.decision === 'approve';
    Object.assign(share, { status: approve ? 'approved' : 'rejected', decidedAt: updatedAt,
      decidedBy: account, decidedRevision: data.revision + 1 });
    if (approve) {
      const values = indexFields(share.values);
      const prior = shares.findLast(s => s.status === 'approved' && s.indexId);
      if (prior) {
        const last = data.publications?.findLast(row => row.id === prior.indexId);
        const entry = data.shared.index.find(row => row.id === prior.indexId);
        if (last?.sceneId !== scene.id || last.projectId !== project.id || last.proposalId !== prior.id ||
            !entry || INDEX_FIELDS.some(key => entry[key] !== last.values[key])) stale();
      }
      share.indexId = upsert(data.shared.index, prior?.indexId, { ...values, updatedAt });
      recordPublication(data, scene, updatedAt, 'index', values, null, { id: share.indexId,
        projectId: project.id, projectVersion: review.version, proposalId: share.id });
    }
    return;
  }
  if (type === 'propose-project') {
    const keys = ['type', 'id', 'baseVersion', ...PROJECT_FIELDS];
    if (Object.keys(command).length !== keys.length || !keys.every(key => Object.hasOwn(command, key))) invalid();
    if (command.baseVersion !== review.version) stale();
    const values = projectFields(command);
    if (!values.evidence || PROJECT_FIELDS.every(key => values[key] === project[key])) invalid();
    if (review.proposals.some(item => item.status === 'pending' &&
        PROJECT_FIELDS.every(key => values[key] === item.values[key]))) invalid();
    review.proposals.push({ id: randomUUID(), baseVersion: review.version, values,
      status: 'pending', submittedAt: updatedAt, submittedBy: account });
    return;
  }
  // A decision names a stored candidate. It cannot supply replacement content.
  if (Object.keys(command).some(key => !['type', 'id', 'proposalId', 'decision'].includes(key)) ||
      !['approve', 'reject'].includes(command.decision)) invalid();
  const candidate = review.proposals.find(item => item.id === command.proposalId);
  if (!candidate) throw memoryError('MEMORY_NOT_FOUND', '没有找到该项目的建议。');
  if (candidate.status !== 'pending' || candidate.baseVersion !== review.version) stale();
  const approve = command.decision === 'approve';
  Object.assign(candidate, { status: approve ? 'approved' : 'rejected', decidedAt: updatedAt, decidedBy: account });
  if (approve) {
    const values = projectFields(candidate.values);
    required(values.evidence);
    publishProject(project, values, updatedAt, ownerKey, data.revision + 1, candidate);
  }
}

function applyCommand(data, scene, command, updatedAt, editor) {
  switch (command.type) {
    case 'set-rules': {
      const rules = limit(text(command.text), RULES_LIMIT, 10);
      if (data.rules === rules) return false;
      recordPublication(data, scene, updatedAt, 'rules', { text: rules }, data.rules ? { text: data.rules } : null);
      data.rules = rules;
      break;
    }
    case 'save-handoff': {
      const handoff = fields(command, HANDOFF_FIELDS);
      limit(Object.values(handoff).filter(Boolean).join('\n'), 2048, 10);
      if (HANDOFF_FIELDS.every(key => handoff[key] === (scene.handoff[key] ?? ''))) return false;
      if (scene.updatedAt) {
        scene.archive.push({
          id: randomUUID(),
          title: scene.handoffTitle,
          updatedAt: scene.updatedAt,
          handoff: scene.handoff,
          markdown: handoffMarkdown(scene, scene.handoffTitle, scene.handoffProjectCount),
          sourceRevision: scene.handoffRevision ?? null,
        });
      }
      scene.handoff = handoff;
      scene.handoffTitle = scene.title;
      scene.handoffProjectCount = scene.projects.length;
      scene.handoffRevision = data.revision + 1;
      scene.updatedAt = updatedAt;
      break;
    }
    case 'save-project':
    case 'propose-project':
    case 'review-project':
    case 'propose-index':
    case 'review-index':
      changeProject(data, scene, command, updatedAt, editor);
      break;
    case 'add-notice':
      upsert(data.shared.notices, undefined, { text: required(ordinary(command.text)), updatedAt });
      break;
    case 'add-task': {
      const taskText = required(ordinary(command.text));
      const normalize = (value) => value.trim().replace(/\s+/gu, ' ');
      if (data.shared.tasks.some((task) => !task.completed &&
        normalize(task.text) === normalize(taskText))) return false;
      upsert(data.shared.tasks, undefined, { text: taskText, completed: false, updatedAt });
      break;
    }
    case 'complete-task': {
      const task = data.shared.tasks.find((item) => item.id === command.id);
      if (!task) throw memoryError('MEMORY_NOT_FOUND', '没有找到该待办。');
      if (task.completed) return false;
      Object.assign(task, { completed: true, updatedAt });
      break;
    }
    case 'save-index': {
      if (Object.keys(command).some(key => !['type', 'id', ...INDEX_FIELDS].includes(key))) {
        throw memoryError('MEMORY_INVALID', '请核对索引条目。');
      }
      const index = indexFields(command);
      if (command.id && data.publications?.some(row => row.id === command.id && row.projectId)) {
        throw memoryError('MEMORY_FORBIDDEN', '项目共享条目须由原项目归属方重新确认。');
      }
      const previous = data.shared.index.find(row => row.id === command.id);
      const id = upsert(data.shared.index, command.id, { ...index, updatedAt });
      const legacy = previous && { ...fields(previous, INDEX_FIELDS), updatedAt: previous.updatedAt ?? null };
      recordPublication(data, scene, updatedAt, 'index', index, legacy, { id });
      break;
    }
    default:
      throw memoryError('MEMORY_INVALID', '无法识别该记忆操作。');
  }
  return true;
}

function createWorkbenchMemoryStore(profileRoot, { authorize = () => false, now = () => new Date(), projectOwner } = {}) {
  if (typeof profileRoot !== 'string' || !path.isAbsolute(profileRoot)) {
    throw memoryError('MEMORY_INVALID', '记忆需要已验证的企业账号目录。');
  }
  const file = path.join(profileRoot, 'workbench-memory.json');

  async function check(operation, sceneId, identity, command) {
    if (typeof sceneId !== 'string' || !/^[a-z\d][a-z\d_-]{0,127}$/i.test(sceneId)) {
      throw memoryError('MEMORY_INVALID', '场景标识无效。');
    }
    if (hasAccountScope(projectOwner) && identity !== projectOwner) projectDenied();
    if (await authorize({ operation, sceneId, identity, command }) !== true) {
      throw memoryError('MEMORY_FORBIDDEN', '当前会话无权访问此记忆。');
    }
  }

  async function read() {
    try {
      const info = await fs.lstat(file);
      if (!info.isFile() || info.nlink !== 1) throw new Error('Invalid memory file');
      const data = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(await fs.readFile(file)));
      if (data.version !== 1 || !Number.isSafeInteger(data.revision) || data.revision < 0 || !Array.isArray(data.scenes)
        || data.scenes.some(s => !Array.isArray(s?.projects) || !Array.isArray(s.archive) || !s.handoff)
        || (Object.hasOwn(data, 'publications') && (!Array.isArray(data.publications) || !data.accountTag))
        || typeof data.rules !== 'string' || !Array.isArray(data.shared?.notices)
        || !Array.isArray(data.shared?.tasks) || !Array.isArray(data.shared?.index)) {
        throw new Error('Invalid memory format');
      }
      return data;
    } catch (error) {
      if (error.code !== 'ENOENT') throw memoryError('MEMORY_UNREADABLE', '记忆文件无法读取。');
      return { version: 1, revision: 0, rules: '', scenes: [], shared: { notices: [], tasks: [], index: [] } };
    }
  }

  function select(data, sceneId, identity) {
    const title = limit(text(identity?.title || sceneId), 256, 1);
    const scene = data.scenes.find((entry) => entry.id === sceneId) || {
      id: sceneId,
      title,
      handoff: fields({}, HANDOFF_FIELDS),
      archive: [],
      projects: [],
    };
    return { scene, title };
  }

  function result(data, scene, title, identity, bound = Boolean(data.accountTag)) {
    const editor = projectOwner === identity && hasAccountScope(identity);
    const handoffOnly = bound && !editor;
    // Identical contents or timestamps do not establish authorship. Supply
    // the editor with read-only row IDs and its own verified revision only.
    // Neither the journal nor another scene's details belong in the snapshot.
    const latestIndex = new Map();
    const protectedIndex = new Set();
    if (editor) {
      for (const event of data.publications ?? []) {
        if (event.kind === 'index') latestIndex.set(event.id, event);
        if (event.projectId && event.id) protectedIndex.add(event.id);
      }
    }
    const projects = handoffOnly ? [] : scene.projects.map(({ review, ...published }) => {
      if (!review) return published;
      const key = projectKey(identity, scene.id, published.id);
      if (!key || key !== review.ownerKey) projectDenied();
      // The verified owner alone receives proposals and decision history.
      if (editor) published.review = { account: key.slice(0, 12), version: review.version,
        proposals: review.proposals, history: review.history, revision: review.revision ?? null,
        shares: review.shares ?? [] };
      if (editor) {
        const share = review.shares?.findLast(item => item.status === 'approved');
        const event = share?.indexId && latestIndex.get(share.indexId);
        if (event && event.sceneId === scene.id && event.projectId === published.id &&
            event.proposalId === share.id && event.projectVersion === share.baseVersion &&
            event.revision === share.decidedRevision && event.updatedAt === share.decidedAt &&
            INDEX_FIELDS.every(field => event.values?.[field] === share.values?.[field])) {
          published.review.currentIndexRevision = event.revision;
        }
      }
      return published;
    });
    const markdown = handoffMarkdown(scene, title);
    const handoffBytes = sec0Bytes(markdown);
    return {
      revision: data.revision,
      rules: handoffOnly ? '' : data.rules,
      scene: { id: scene.id, title, markdown, projects,
        handoff: handoffOnly ? fields(scene.handoff, HANDOFF_FIELDS) : scene.handoff,
        archive: handoffOnly ? [] : scene.archive,
        ...(scene.updatedAt && !handoffOnly ? { updatedAt: scene.updatedAt, handoffTitle: scene.handoffTitle } : {}),
        ...(editor ? { projectReviewEnabled: true, handoffRevision: scene.handoffRevision ?? null } : {}) },
      shared: handoffOnly ? { notices: [], tasks: [], index: [] } : data.shared,
      ...(protectedIndex.size ? { readOnlyIndexIds: data.shared.index.filter(row => protectedIndex.has(row.id)).map(row => row.id) } : {}),
      health: { handoffBytes, handoffLimit: 4096, projectLimit: 8192, rulesLimit: RULES_LIMIT },
    };
  }

  async function snapshot(sceneId, identity) {
    await check('read', sceneId, identity);
    const data = await read();
    await check('read', sceneId, identity);
    const bound = checkAccount(data, identity);
    const { scene, title } = select(data, sceneId, identity);
    return result(data, scene, title, identity, bound);
  }

  // Explicit, single-record owner lookup. No old rule, reference or proposal
  // is ever appended to the current handoff or the default role snapshot.
  async function source(sceneId, revision, identity) {
    await check('read', sceneId, identity);
    if (identity !== projectOwner || !hasAccountScope(identity)) projectDenied();
    if (!Number.isSafeInteger(revision) || revision < 1) throw memoryError('MEMORY_INVALID', '请指定原始记录版本。');
    const data = await read();
    await check('read', sceneId, identity);
    checkAccount(data, identity);
    const event = data.publications?.find(row => row.sceneId === sceneId && row.revision === revision);
    if (!event) throw memoryError('MEMORY_NOT_FOUND', '没有找到该版本的原始记录。');
    return event;
  }

  async function transact(sceneId, expectedRevision, command, identity) {
    if (!command || typeof command.type !== 'string') {
      throw memoryError('MEMORY_INVALID', '记忆操作无效。');
    }
    await check('write', sceneId, identity, command);
    await check('read', sceneId, identity, command);
    const data = await read();
    const bound = checkAccount(data, identity);
    const editor = projectOwner === identity && hasAccountScope(identity);
    if ((bound || hasAccountScope(projectOwner)) && !editor) projectDenied();
    if (editor) data.accountTag = accountTag(identity);
    if (expectedRevision !== data.revision) {
      throw memoryError('MEMORY_STALE', '记忆已更新，请重新读取后再保存。');
    }
    const { scene, title } = select(data, sceneId, identity);
    scene.title = title;
    if (!applyCommand(data, scene, command, now().toISOString(), identity === projectOwner ? identity : undefined)) {
      await check('read', sceneId, identity, command);
      await check('write', sceneId, identity, command);
      return result(data, scene, title, identity);
    }
    if (!data.scenes.includes(scene)) data.scenes.push(scene);
    data.revision += 1;
    const after = result(data, scene, title, identity);
    if (after.health.handoffBytes > after.health.handoffLimit) {
      throw memoryError('MEMORY_LIMIT', '当前交接超过 4096 字节。');
    }
    const encoded = JSON.stringify(data);
    if (Buffer.byteLength(encoded) > STORE_LIMIT) {
      throw memoryError('MEMORY_STORAGE_LIMIT', '本次保存会超过工作台记忆容量，原记录未改变。');
    }
    const tmp = path.join(profileRoot, '.workbench-memory-' + randomUUID() + '.tmp');
    const fileHandle = await fs.open(tmp, 'wx', 0o600);
    try {
      try {
        await fileHandle.writeFile(encoded, 'utf8');
        await fileHandle.sync();
      } finally {
        await fileHandle.close();
      }
      await check('read', sceneId, identity, command);
      await check('write', sceneId, identity, command);
      await fs.rename(tmp, file);
    } finally {
      await fs.rm(tmp, { force: true });
    }
    return after;
  }

  async function update(sceneId, expectedRevision, command, identity) {
    // IPC commands are flat. Pin the checked values through waits and reauthorization.
    if (command && typeof command === 'object') command = Object.freeze({ ...command });
    await check('write', sceneId, identity, command);
    const canonicalRoot = await fs.realpath(profileRoot);
    const key = process.platform === 'win32' ? canonicalRoot.toLowerCase() : canonicalRoot;
    const previous = pendingUpdates.get(key) || Promise.resolve();
    const result = previous.then(() => transact(sceneId, expectedRevision, command, identity));
    const settled = result.catch(() => {});
    pendingUpdates.set(key, settled);
    try {
      return await result;
    } finally {
      if (pendingUpdates.get(key) === settled) pendingUpdates.delete(key);
    }
  }

  return { snapshot, update, source };
}

module.exports = { createWorkbenchMemoryStore, sec0Bytes };
