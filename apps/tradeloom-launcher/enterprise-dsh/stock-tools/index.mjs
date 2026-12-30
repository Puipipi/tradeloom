import { randomUUID } from 'node:crypto'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const name = '@tradeloom/dsh-stock-tools'
export const inject = ['tools']

const home = path.resolve(fileURLToPath(new URL('../../../../../', import.meta.url)))
const output = {
  schema: {
    type: 'object',
    additionalProperties: false,
    required: ['ok', 'data', 'error_code'],
    properties: { ok: { type: 'boolean' }, data: { type: 'string' }, error_code: { type: 'string' } },
  },
  render: (_args, value) => [{ type: 'text', text: JSON.stringify(value) }],
}
const failure = error_code => ({ ok: false, data: '', error_code })

function requestStock(query, signal) {
  if (!process.connected || typeof process.send !== 'function' || signal.aborted) return null
  const requestId = randomUUID()
  return new Promise(resolve => {
    const receive = message => {
      if (message?.type === 'tradeloom-stock-result' && message.requestId === requestId) {
        finish(typeof message.data === 'string' ? message.data : null)
      }
    }
    const cancel = () => finish(null)
    const timer = setTimeout(cancel, 15500)
    function finish(value) {
      clearTimeout(timer)
      process.off('message', receive)
      process.off('disconnect', cancel)
      signal.removeEventListener('abort', cancel)
      resolve(value)
    }
    process.on('message', receive)
    process.once('disconnect', cancel)
    signal.addEventListener('abort', cancel, { once: true })
    try {
      process.send({ type: 'tradeloom-stock-read', requestId, query }, error => {
        if (error) cancel()
      })
    } catch { cancel() }
  })
}

async function read(query, exec) {
  if (!exec?.agent?.session?.header || !(exec.signal instanceof AbortSignal)) return failure('agent_session_required')
  const session = exec.agent.session
  const signal = exec.signal
  const data = await requestStock(query, signal)
  if (signal.aborted || exec.agent?.session !== session || exec.signal !== signal) return failure('stock_read_unavailable')
  return data ? { ok: true, data, error_code: '' } : failure('stock_read_unavailable')
}

export function apply(ctx) {
  if (process.env.TRADELOOM_ACCOUNT_STOCK_TOOLS !== '1' || home !== process.env.DSH_HOME) return
  ctx.tools.register({
    name: 'tradeloom_stock_entry_list',
    description: 'Read up to 20 Stock Entries available through the ERPNext connection. Check company on each entry. These are movements, not current stock balances. Pass the previous result’s next_offset to continue.',
    parameters: {
      type: 'object', additionalProperties: false,
      properties: { offset: { type: 'integer', minimum: 0, description: 'Zero-based page offset. Omit for the first page.' } },
    },
    output,
    execute(args, exec) {
      if (!args || typeof args !== 'object' || Array.isArray(args) || Object.keys(args).some(key => key !== 'offset')
          || (args.offset !== undefined && (!Number.isSafeInteger(args.offset) || args.offset < 0))) return failure('invalid_arguments')
      return read({ kind: 'list', offset: args.offset ?? 0 }, exec)
    },
  })
  ctx.tools.register({
    name: 'tradeloom_stock_entry_detail',
    description: 'Read the allowlisted fields and item rows of a single ERPNext Stock Entry by exact document number.',
    parameters: {
      type: 'object', additionalProperties: false, required: ['name'],
      properties: { name: { type: 'string', minLength: 1, maxLength: 256, description: 'Exact Stock Entry document number.' } },
    },
    output,
    execute(args, exec) {
      if (!args || typeof args !== 'object' || Array.isArray(args) || Object.keys(args).some(key => key !== 'name')
          || typeof args.name !== 'string' || !args.name.trim() || args.name.length > 256) return failure('invalid_arguments')
      return read({ kind: 'detail', name: args.name }, exec)
    },
  })
}
