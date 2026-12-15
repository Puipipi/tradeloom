import { lstat, open, realpath } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { TextDecoder } from 'node:util'

export const name = '@tradeloom/dsh-account-memory-prompt'
export const inject = ['systemPrompt']

const home = path.resolve(fileURLToPath(new URL('../../../../../', import.meta.url)))
const maxStoreBytes = 16 * 1024 * 1024

export async function readAccountRules(profileRoot) {
  const file = path.join(profileRoot, 'workbench-memory.json')
  let handle
  try {
    const entry = await lstat(file)
    if (!entry.isFile() || entry.nlink !== 1 || await realpath(file) !== file) return ''
    handle = await open(file, 'r')
    const info = await handle.stat()
    if (!info.isFile() || info.nlink !== 1 || info.ino !== entry.ino || info.dev !== entry.dev
      || info.size > maxStoreBytes) return ''
    const bytes = Buffer.alloc(info.size + 1)
    const { bytesRead } = await handle.read(bytes, 0, bytes.length, 0)
    if (bytesRead !== info.size) return ''
    const data = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes.subarray(0, bytesRead)))
    if (data?.version !== 1 || !Number.isSafeInteger(data.revision) || data.revision < 0
      || !Array.isArray(data.scenes) || !Array.isArray(data.shared?.notices)
      || !Array.isArray(data.shared?.tasks) || !Array.isArray(data.shared?.index)
      || typeof data.rules !== 'string') return ''
    const rules = data.rules.trim()
    return Buffer.byteLength(data.rules) <= 1024 && rules.split(/\r\n?|\n/u).length <= 10 && Buffer.from(rules).toString('utf8') === rules
      ? rules : ''
  } catch {
    return ''
  } finally {
    await handle?.close().catch(() => {})
  }
}

export function apply(ctx) {
  if (process.env.TRADELOOM_ACCOUNT_MEMORY_PROMPT !== '1'
    || home !== process.env.DSH_HOME) return
  ctx.on('system-prompt/assemble', async (_assembly, _context, next) => {
    const assembly = await next()
    if (_context?.signal?.aborted || assembly.sections.some(section => section.name === 'tradeloom:account-memory-rules')) return assembly
    const rules = await readAccountRules(path.dirname(home))
    if (!rules || _context?.signal?.aborted) return assembly
    return {
      ...assembly,
      sections: [...assembly.sections, { name: 'tradeloom:account-memory-rules', text: rules, interpolate: false }],
    }
  })
}
