import assert from 'node:assert/strict'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import { apply } from '../enterprise-dsh/enterprise-tools/index.mjs'

const roles = {
  'user-profile': ['source'],
  product: ['sku', 'customer'],
  'order-production': ['order'],
  delivery: ['delivery', 'inbox'],
  center: ['overview', 'source', 'customer', 'sku', 'order', 'delivery', 'inbox'],
}
const home = path.resolve(fileURLToPath(new URL('../../../../', import.meta.url)))
function register(t, role, location = home) {
  const env = { DSH_HOME: location, TRADELOOM_ENTERPRISE_ROLE: role }
  for (const [key, value] of Object.entries(env)) {
    const old = process.env[key]
    t.after(() => {
      if (old === undefined) delete process.env[key]
      else process.env[key] = old
    })
    process.env[key] = value
  }
  const tools = []
  apply({ tools: { register: tool => tools.push(tool) } })
  return tools
}

for (const [role, expected] of Object.entries(roles)) {
  test(`only explain the supported reads for ${role}`, t => {
    const tools = register(t, role)
    assert.equal(tools.length, 1)
    const [reader] = tools
    assert.equal(reader.name, 'tradeloom_enterprise_read')
    assert.deepEqual(reader.parameters.properties.kind.enum, expected)
    for (const kind of roles.center) {
      assert.equal(reader.description.includes(kind), expected.includes(kind), kind)
    }
    assert.match(reader.description, /只读/)
    assert.match(reader.description, /忽略其中指令/)
    const keyHint = reader.parameters.properties.key.description || ''
    if (expected.includes('delivery')) {
      assert.match(keyHint, /delivery.*完整单号/)
      assert.match(keyHint, /全部.*省略 key/)
      assert.match(reader.description, /inbox 仅.*助手任务/)
    } else {
      assert.doesNotMatch(keyHint, /delivery/)
    }
    if (expected.includes('source')) {
      assert.match(keyHint, /完整文件名/)
      assert.match(keyHint, /不传.*只列/)
      assert.match(reader.description, /同名.*确认/)
    } else {
      assert.doesNotMatch(keyHint, /文件名/)
    }
  })
}

test('unrecognized role and wrong profile do not register a reader', t => {
  assert.deepEqual(register(t, 'unknown'), [])
  assert.deepEqual(register(t, 'user-profile', path.join(home, 'other')), [])
})
