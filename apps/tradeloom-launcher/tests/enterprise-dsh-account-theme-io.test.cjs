const assert = require('node:assert/strict')
const { test } = require('node:test')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { runInNewContext } = require('node:vm')

const source = readFileSync(join(__dirname, '../enterprise-dsh/panel-theme.cjs'), 'utf8')
const record = { preference: 'dark', pending: null }

function fixture(fail) {
  const module = { exports: {} }
  const ops = [], files = new Map([['theme', JSON.stringify({ preference: 'light', pending: 'dark' })]])
  const fs = {
    readFileSync: name => files.get(name),
    writeFileSync(name, body, options) {
      ops.push('write')
      assert.equal(options.flag, 'wx')
      assert.equal(options.mode, 0o600)
      assert.equal(name, 'theme.unique.tmp')
      if (fail === 'collision') {
        files.set(name, 'previous')
        throw Object.assign(new Error('exists'), { code: 'EEXIST' })
      }
      files.set(name, body)
      if (fail === 'write') throw new Error('partial write')
    },
    renameSync(name, target) {
      ops.push('rename')
      if (fail === 'rename') throw new Error('rename error')
      files.set(target, files.get(name))
      files.delete(name)
    },
    rmSync(name, options) {
      ops.push('remove')
      assert.equal(name, 'theme.unique.tmp')
      assert.equal(options.force, true)
      files.delete(name)
    },
  }
  runInNewContext(source, { module, require(id) {
    if (id === 'node:fs') return fs
    if (id === 'node:crypto') return { randomUUID: () => 'unique' }
    assert.fail('Unexpected import ' + id)
  } })
  return { store: module.exports.createAccountThemeStore('theme'), ops, files }
}

test('Account theme commit does no further blocking file work after rename', () => {
  const { store, ops, files } = fixture()
  store.write(record)
  assert.deepEqual(ops, ['write', 'rename'])
  assert.deepEqual([...files], [['theme', JSON.stringify(record)]])
  assert.equal(store.read().preference, 'dark')
  assert.equal(store.read().pending, null)
})

test('Account theme never removes a pre-existing temporary file', () => {
  const { store, ops, files } = fixture('collision')
  assert.throws(() => store.write(record), { code: 'EEXIST' })
  assert.deepEqual(ops, ['write'])
  assert.equal(files.get('theme.unique.tmp'), 'previous')
})

for (const stage of ['write', 'rename']) {
  test('Account theme cleans the temporary file on ' + stage + ' failure and preserves the previous preference', () => {
    const { store, ops, files } = fixture(stage)
    assert.throws(() => store.write(record), stage === 'write' ? /partial write/ : /rename error/)
    assert.deepEqual(ops, stage === 'write' ? ['write', 'remove'] : ['write', 'rename', 'remove'])
    assert.deepEqual([...files], [['theme', JSON.stringify({ preference: 'light', pending: 'dark' })]])
  })
}
