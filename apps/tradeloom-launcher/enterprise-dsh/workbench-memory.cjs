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
const { randomUUID } = require('node:crypto');
const { TextDecoder } = require('node:util');

const HANDOFF_FIELDS = ['previous', 'activeProjects', 'changes', 'next', 'blockers', 'responsible', 'deliverable', 'reviewer', 'approval'];
const PROJECT_FIELDS = ['title', 'status', 'summary', 'evidence', 'next', 'risks', 'artifacts'];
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

function handoffMarkdown(scene, title) {
  const latest = scene.archive.at(-1);
  const sections = [
    '## §〇 当前交接',
    '### 1) 上次交接\n' + asQuote(scene.handoff.previous)
      + (latest ? '\n- 上次交接已归档：' + latest.id : ''),
    '### 2) 当前项目\n' + asQuote(scene.handoff.activeProjects),
    '### 3) 私有记忆变更\n' + asQuote(scene.handoff.changes),
    '### 4) 下一步 / 卡点\n下一步\n' + asQuote(scene.handoff.next) + '\n卡点\n'
      + asQuote(scene.handoff.blockers),
    '### 5) 全貌（自动生成）\n- 项目记忆 ' + scene.projects.length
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
    list.push({ id: randomUUID(), ...entry });
    return;
  }
  const index = list.findIndex((item) => item.id === id);
  if (index < 0) throw memoryError('MEMORY_NOT_FOUND', '没有找到该记忆条目。');
  list[index] = { id, ...entry };
}

function ordinary(value) {
  return limit(text(value), 2048, 10);
}

function applyCommand(data, scene, command, updatedAt) {
  switch (command.type) {
    case 'set-rules': {
      const rules = limit(text(command.text), RULES_LIMIT, 10);
      if (data.rules === rules) return false;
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
          markdown: handoffMarkdown(scene, scene.handoffTitle),
        });
      }
      scene.handoff = handoff;
      scene.handoffTitle = scene.title;
      scene.updatedAt = updatedAt;
      break;
    }
    case 'save-project': {
      const project = fields(command, PROJECT_FIELDS);
      required(limit(project.title, 256, 1));
      const markdown = limit(projectMarkdown(project), 8192);
      upsert(scene.projects, command.id, { ...project, markdown, updatedAt });
      break;
    }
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
      const index = fields(command, ['title', 'reference', 'status']);
      required(index.title);
      required(index.reference);
      limit(Object.values(index).join('\n'), 2048, 10);
      upsert(data.shared.index, command.id, { ...index, updatedAt });
      break;
    }
    default:
      throw memoryError('MEMORY_INVALID', '无法识别该记忆操作。');
  }
  return true;
}

function createWorkbenchMemoryStore(profileRoot, { authorize = () => false, now = () => new Date() } = {}) {
  if (typeof profileRoot !== 'string' || !path.isAbsolute(profileRoot)) {
    throw memoryError('MEMORY_INVALID', '记忆需要已验证的企业账号目录。');
  }
  const file = path.join(profileRoot, 'workbench-memory.json');

  async function check(operation, sceneId, identity, command) {
    if (typeof sceneId !== 'string' || !/^[a-z\d][a-z\d_-]{0,127}$/i.test(sceneId)) {
      throw memoryError('MEMORY_INVALID', '场景标识无效。');
    }
    if (await authorize({ operation, sceneId, identity, command }) !== true) {
      throw memoryError('MEMORY_FORBIDDEN', '当前会话无权访问此记忆。');
    }
  }

  async function read() {
    try {
      const info = await fs.lstat(file);
      if (!info.isFile() || info.nlink !== 1) throw new Error('Invalid memory file');
      const data = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(await fs.readFile(file)));
      if (data.version !== 1 || !Number.isSafeInteger(data.revision) || !Array.isArray(data.scenes)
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

  function result(data, scene, title) {
    const markdown = handoffMarkdown(scene, title);
    const handoffBytes = sec0Bytes(markdown);
    return {
      revision: data.revision,
      rules: data.rules,
      scene: { ...scene, title, markdown },
      shared: data.shared,
      health: { handoffBytes, handoffLimit: 4096, projectLimit: 8192, rulesLimit: RULES_LIMIT },
    };
  }

  async function snapshot(sceneId, identity) {
    await check('read', sceneId, identity);
    const data = await read();
    await check('read', sceneId, identity);
    const { scene, title } = select(data, sceneId, identity);
    return result(data, scene, title);
  }

  async function transact(sceneId, expectedRevision, command, identity) {
    if (!command || typeof command.type !== 'string') {
      throw memoryError('MEMORY_INVALID', '记忆操作无效。');
    }
    await check('write', sceneId, identity, command);
    await check('read', sceneId, identity, command);
    const data = await read();
    if (expectedRevision !== data.revision) {
      throw memoryError('MEMORY_STALE', '记忆已更新，请重新读取后再保存。');
    }
    const { scene, title } = select(data, sceneId, identity);
    scene.title = title;
    if (!applyCommand(data, scene, command, now().toISOString())) {
      await check('read', sceneId, identity, command);
      await check('write', sceneId, identity, command);
      return result(data, scene, title);
    }
    if (!data.scenes.includes(scene)) data.scenes.push(scene);
    data.revision += 1;
    const after = result(data, scene, title);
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

  return { snapshot, update };
}

module.exports = { createWorkbenchMemoryStore, sec0Bytes };
