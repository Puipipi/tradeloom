import { lstatSync, realpathSync } from 'node:fs'
import { lstat, open, realpath } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { TextDecoder } from 'node:util'

export const name = '@tradeloom/dsh-account-memory-prompt'
export const inject = ['systemPrompt']

const home = path.resolve(fileURLToPath(new URL('../../../../../', import.meta.url)))
const maxStoreBytes = 16 * 1024 * 1024

function sameFile(a, b) {
  return b.isFile() && b.nlink === 1n && a.dev === b.dev && a.ino === b.ino
    && a.size === b.size && a.mtimeNs === b.mtimeNs && a.ctimeNs === b.ctimeNs
}

async function readSnapshot(profileRoot, tag) {
  if (!path.isAbsolute(profileRoot)) return
  const file = path.join(profileRoot, 'workbench-memory.json')
  let handle
  try {
    const entry = await lstat(file, { bigint: true })
    if (!entry.isFile() || entry.nlink !== 1n || entry.size > maxStoreBytes || await realpath(file) !== file) return
    handle = await open(file, 'r')
    if (!sameFile(entry, await handle.stat({ bigint: true }))) return
    const size = Number(entry.size)
    const bytes = Buffer.alloc(size + 1)
    const { bytesRead } = await handle.read(bytes, 0, bytes.length, 0)
    if (bytesRead !== size || !sameFile(entry, await handle.stat({ bigint: true }))) return
    const data = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes.subarray(0, bytesRead)))
    if (data?.version !== 1 || !Number.isSafeInteger(data.revision) || data.revision < 0
      || !Array.isArray(data.scenes) || !Array.isArray(data.shared?.notices)
      || !Array.isArray(data.shared?.tasks) || !Array.isArray(data.shared?.index)
      || typeof data.rules !== 'string') return
    const bound = Object.hasOwn(data, 'accountTag')
    if (bound && (typeof tag !== 'string' || !/^[a-f0-9]{64}$/u.test(tag) || data.accountTag !== tag)) return
    // A pre-tag project owner cannot be verified in the rules-only reader.
    if (!bound && (Object.hasOwn(data, 'publications')
      || data.scenes.some(scene => scene.projects?.some(project => project.review)))) return
    const rules = data.rules.trim()
    if (Buffer.byteLength(data.rules) > 1024 || rules.split(/\r\n?|\n/u).length > 10
        || Buffer.from(rules).toString('utf8') !== rules) return
    // A tracked write replaces the file. Recheck the name after closing the handle.
    return { bound, rules, current: () => realpathSync(file) === file && sameFile(entry, lstatSync(file, { bigint: true })) }
  } catch {
    return
  } finally {
    await handle?.close().catch(() => {})
  }
}

export async function readAccountRules(profileRoot) {
  const tag = process.env.TRADELOOM_ACCOUNT_MEMORY_TAG
  try {
    const result = await readSnapshot(profileRoot, tag)
    return tag === process.env.TRADELOOM_ACCOUNT_MEMORY_TAG && result?.current() ? result.rules : ''
  } catch { return '' }
}

export function apply(ctx) {
  const tag = process.env.TRADELOOM_ACCOUNT_MEMORY_TAG
  const active = () => process.env.TRADELOOM_ACCOUNT_MEMORY_PROMPT === '1' && home === process.env.DSH_HOME
    && path.basename(home) === 'native-dsh-host' && process.connected !== false
    && process.env.TRADELOOM_SCENE_HANDOFF_PROMPT !== '1' && !process.env.TRADELOOM_ENTERPRISE_ROLE
    && process.env.TRADELOOM_ACCOUNT_MEMORY_TAG === tag && (tag === undefined || /^[a-f0-9]{64}$/u.test(tag))
  if (!active()) return
  const root = path.dirname(home)
  let owner, requireBinding = false
  try {
    owner = lstatSync(root, { bigint: true })
    if (!owner.isDirectory() || realpathSync(root) !== root) return
  } catch { return }
  ctx.on('system-prompt/assemble', async (_assembly, context, next) => {
    const signal = context?.signal
    const current = () => active() && !signal?.aborted && signal === context?.signal
    const started = current()
    const base = await next()
    // A cached assembly is never evidence of ownership or freshness.
    const sections = base.sections.filter(s => s.name !== 'tradeloom:account-memory-rules' && s.name !== 'tradeloom:scene-handoff')
    const assembly = sections.length === base.sections.length ? base : { ...base, sections }
    if (!started || !current()) return assembly
    let rules
    try {
      const result = await readSnapshot(root, tag)
      const now = lstatSync(root, { bigint: true })
      if (now.dev !== owner.dev || now.ino !== owner.ino || !current() || !result?.current()
          || (requireBinding && !result.bound)) return assembly
      requireBinding ||= result.bound
      rules = result.rules
    } catch { return assembly }
    if (!rules) return assembly
    return {
      ...assembly,
      sections: [...assembly.sections, { name: 'tradeloom:account-memory-rules', text: rules, interpolate: false }],
    }
  })
}
