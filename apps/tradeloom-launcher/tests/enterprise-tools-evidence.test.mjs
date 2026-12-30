import assert from 'node:assert/strict'
import { test } from 'node:test'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { apply } from '../enterprise-dsh/enterprise-tools/index.mjs'

const home = path.resolve(fileURLToPath(new URL('../../../../../', new URL('../enterprise-dsh/enterprise-tools/index.mjs', import.meta.url))))
function tool(t, role = 'center') {
  const keys = ['TRADELOOM_ENTERPRISE_ROLE', 'DSH_HOME']
  const prior = keys.map(key => process.env[key])
  t.after(() => keys.forEach((key, i) => {
    if (prior[i] === undefined) delete process.env[key]
    else process.env[key] = prior[i]
  }))
  process.env.TRADELOOM_ENTERPRISE_ROLE = role
  process.env.DSH_HOME = home
  const tools = []
  apply({ tools: { register(value) { tools.push(value) } } })
  assert.equal(tools.length, 1)
  assert.equal(tools[0].name, 'tradeloom_enterprise_read')
  return tools[0]
}

function receipt(reader, query, data, match) {
  const value = data ? { ok: true, data: JSON.stringify({ ok: true, kind: query.kind, ...data }), error_code: '' }
    : { ok: false, data: '', error_code: 'enterprise_read_unavailable' }
  const blocks = reader.output.render(query, value)
  assert.deepEqual(blocks[0], { type: 'text', text: JSON.stringify(value) })
  assert.equal(blocks[1]?.type, 'text', 'missing read-only outcome')
  assert.match(blocks[1].text, match)
  assert(!blocks[1].text.includes('PRIVATE'))
}

test('source list, bounded window, missing sheet and ambiguous file have different receipts', t => {
  const reader = tool(t, 'user-profile')
  const q = { kind: 'source' }
  receipt(reader, q, { files: [{ display_name: 'PRIVATE' }] }, /文件列表.*本页 1.*未读取单元格/)
  receipt(reader, q, { files: [], total: 0 }, /文件列表.*本页 0.*未读取单元格/)
  receipt(reader, q, { cells: { C6: 'PRIVATE' } }, /当前窗口.*1/)
  receipt(reader, q, { cells: {} }, /当前窗口.*0.*不代表/)
  receipt(reader, q, { status: 'sheet_unavailable' }, /未读取.*页签/)
  receipt(reader, q, { status: 'ambiguous' }, /同名.*核对/)
  receipt(reader, q, { status: 'not_found_or_ambiguous' }, /未找到.*同名/)
})
test('empty orders, a filtered page, invalid continuation and failed reads are distinct', t => {
  const reader = tool(t)
  receipt(reader, { kind: 'order' }, { orders: [], total: 0 }, /只读.*没有匹配/)
  receipt(reader, { kind: 'delivery' }, { orders: [{}], total: 12 }, /本页.*1.*共.*12/)
  receipt(reader, { kind: 'delivery' }, { status: 'invalid_page' }, /翻页.*重新/)
  receipt(reader, { kind: 'delivery' }, null, /未能读取.*不代表/)
  const denied = { ok: false, data: '', error_code: 'invalid_request' }
  assert.match(reader.output.render({}, denied)[1].text, /未发起查询/)
})
test('queued delivery never claims task completion or a business action', t => {
  const reader = tool(t)
  receipt(reader, { kind: 'inbox' }, { recent: [{ status: 'queued' }] }, /投递记录.*执行结果未知/)
  receipt(reader, { kind: 'inbox' }, { recent: [] }, /未返回近期投递记录.*未知/)
  receipt(reader, { kind: 'sku' }, { item: null }, /没有匹配/)
  receipt(reader, { kind: 'sku' }, { item: { sku: 'PRIVATE' } }, /找到匹配记录/)
  receipt(reader, { kind: 'customer' }, { profiles: [], status: 'ambiguous' }, /同名.*核对/)
})
test('unrecognized response shape never claims zero matches', t => {
  const reader = tool(t)
  receipt(reader, { kind: 'order' }, { status: 'PRIVATE', orders: [], total: 0 }, /需核对/)
  receipt(reader, { kind: 'order' }, { kind: 'delivery', orders: [] }, /需核对/)
  receipt(reader, { kind: 'order' }, { total: 8, orders: [] }, /本页.*0.*共.*8/)
  receipt(reader, { kind: 'customer' }, { profiles: 'x' }, /需核对/)
  receipt(reader, { kind: 'sku' }, { item: [] }, /需核对/)
})
for (const change of ['replace signal', 'remove agent', 'replace session', 'abort', 'keep']) {
  test('pending reader response · ' + change, async t => {
    const reader = tool(t)
    const controller = new AbortController()
    const exec = { signal: controller.signal, agent: { session: { id: 'test' } } }
    const before = process.listenerCount('message')
    const child = Object.getOwnPropertyDescriptor(process, 'connected')
    const send = Object.getOwnPropertyDescriptor(process, 'send')
    let request
    t.after(() => {
      for (const [key, value] of [['send', send], ['connected', child]]) {
        if (value) Object.defineProperty(process, key, value)
        else delete process[key]
      }
    })
    Object.defineProperty(process, 'connected', { configurable: true, value: true })
    Object.defineProperty(process, 'send', { configurable: true, value(message, cb) { request = message; cb() } })
    const promise = reader.execute({ kind: 'order', key: 'TEST' }, exec)
    assert.equal(request.type, 'tradeloom-enterprise-read')
    if (change === 'replace signal') exec.signal = new AbortController().signal
    if (change === 'remove agent') delete exec.agent
    if (change === 'replace session') exec.agent.session = { id: 'other' }
    if (change === 'abort') controller.abort()
    const data = JSON.stringify({ ok: true, kind: 'order', orders: [], total: 0 })
    process.emit('message', { type: 'tradeloom-enterprise-result', requestId: request.requestId, data })
    const value = await promise
    assert.equal(process.listenerCount('message'), before)
    assert.equal(value.ok, change === 'keep', 'old request published after its execution context ended')
    assert.equal(value.data, change === 'keep' ? data : '')
  })
}
