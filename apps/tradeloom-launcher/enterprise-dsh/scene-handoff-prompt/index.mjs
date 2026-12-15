import { randomUUID } from 'node:crypto'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const name = '@tradeloom/dsh-scene-handoff-prompt'
export const inject = ['systemPrompt', 'agents']

const home = path.resolve(fileURLToPath(new URL('../../../../../', import.meta.url)))
const sectionName = 'tradeloom:scene-handoff'
const sessionPattern = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/u

function requestHandoff(sessionId, signal) {
  if (!process.connected || typeof process.send !== 'function' || signal.aborted) return null
  const requestId = randomUUID()
  return new Promise(resolve => {
    const receive = message => {
      if (message?.type === 'tradeloom-scene-handoff-result' && message.requestId === requestId) {
        const { text } = message
        finish(typeof text === 'string' && Buffer.byteLength(text) <= 4096 ? text : null)
      }
    }
    const cancel = () => finish(null)
    const timer = setTimeout(cancel, 3000)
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
      process.send({ type: 'tradeloom-scene-handoff', requestId, sessionId }, error => {
        if (error) cancel()
      })
    } catch { cancel() }
  })
}

function firstTurn(ctx, session) {
  const boundary = ctx.agents.turnBoundaryOf(session)
  return boundary?.lastTurn === 1 && Number.isSafeInteger(boundary.openTurnStartSeq)
    ? boundary.openTurnStartSeq : null
}

export function apply(ctx) {
  if (process.env.TRADELOOM_SCENE_HANDOFF_PROMPT !== '1' || home !== process.env.DSH_HOME) return
  ctx.on('system-prompt/assemble', async (_assembly, context, next) => {
    const assembly = await next()
    const session = context?.agent?.session
    const signal = context?.signal
    if (assembly.sections.some(section => section.name === sectionName)) return assembly
    if (!context?.modelSelection || !(signal instanceof AbortSignal) || signal.aborted
        || typeof session?.id !== 'string' || !sessionPattern.test(session.id)) return assembly
    try {
      const turn = firstTurn(ctx, session)
      if (turn === null) return assembly
      const text = await requestHandoff(session.id, signal)
      if (!text || signal.aborted || context?.agent?.session !== session || firstTurn(ctx, session) !== turn) return assembly
      return {
        ...assembly,
        sections: [...assembly.sections, { name: sectionName, text, interpolate: false }],
      }
    } catch { return assembly }
  })
}
