import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import test from 'node:test'
import { PRESET, customerAnalysisAuthority, apply as restrictAnalysis } from '../customer-analysis.js'

const source = 'a'.repeat(32)
const company = 'b'.repeat(32)
function harness(dependencies = {}) {
  const agents = new Map()
  const requests = [], prompt = []
  const ctx = { agents, tools: dependencies.tools ?? { schemas: () => [{ name: 'tradeloom_customer_excerpt' }, { name: 'tradeloom_customer_propose' }] }, workspaceRegistry: { list: () => [{ path: 'synthetic', id: 'w' }] },
    sessionController: {
      async create({ sessionId, agentPreset }) {
        const agent = dependencies.create ? await dependencies.create(sessionId, agentPreset)
          : { id: sessionId, ctx: { plugin: async () => {} }, session: { id: sessionId, header: { agentPreset } } }
        agents.set(sessionId, agent)
        return { sessionId, agentPreset }
      },
      async prompt(value) { prompt.push(value); return { accepted: true } },
    },
  }
  const authority = customerAnalysisAuthority(ctx, {
    workspacePath: async () => 'synthetic',
    async bridge(action, body) {
      requests.push({ action, body })
      if (action === 'bind') return { grant: 'synthetic-assignment', context: { source_id: source, line_count: 1 } }
      if (action === 'excerpt') return { lines: [{ line: 1, text: 'Lin: Please send the final landed price.' }] }
      return { id: 'synthetic-proposal', status: 'pending' }
    },
  })
  return { authority, agents, requests, prompt }
}

test('launch uses a fresh session and only its live agent may use the assignment', async () => {
  const { authority, agents, requests, prompt } = harness()
  const { sessionId, status } = await authority.launch(company, source)
  assert.equal(status, 'submitted')
  const allowed = agents.get(sessionId)
  assert.equal(allowed.session.header.agentPreset, PRESET)
  assert.equal(prompt[0].sessionId, sessionId)
  assert.match(prompt[0].content[0].text, /tradeloom_customer_excerpt/)
  assert.doesNotMatch(prompt[0].content[0].text, /synthetic-assignment/)
  await authority.run('excerpt', { start: 1, end: 1 }, { agent: allowed })
  assert.deepEqual(requests.at(-1).body, { session_id: sessionId, grant: 'synthetic-assignment', start: 1, end: 1 })
  await assert.rejects(authority.run('excerpt', {}, { agent: { ...allowed } }), /assignment_unavailable/)
  agents.delete(sessionId)
  await assert.rejects(authority.run('propose', {}, { agent: allowed }), /assignment_unavailable/)
})

const runtime = process.env.TRADELOOM_TEST_DSH_MODULES
test('packaged DSH registers and executes exactly the assigned native tools', { skip: !runtime }, async t => {
  const sdk = name => import(pathToFileURL(resolve(runtime, '@deepseek-ai', name, 'lib/index.js')).href)
  const [{ Context }, { createScope }, { default: Tools }, Native, { default: Prompt }] = await Promise.all(
    ['cordis', 'dsh-scope', 'dsh-tools', 'dsh-tool-executor-native', 'dsh-system-prompt'].map(sdk))
  const ctx = new Context()
  t.after(() => ctx.fiber.dispose())
  await ctx.plugin(Prompt)
  await ctx.plugin(Tools)
  const generation = {}
  const presetScope = createScope(ctx, generation)
  await presetScope.ctx.plugin({ inject: ['tools'], apply: restrictAnalysis })
  await presetScope.ctx.plugin(Native)
  const { agents, authority, requests } = harness({ tools: ctx.tools, async create(sessionId, preset) {
    const agent = { id: sessionId, session: { id: sessionId, header: { agentPreset: preset } } }
    agent.ctx = createScope(ctx, agent, { parent: generation }).ctx
    return agent
  } })
  const ambient = ['bash', 'read', 'tradeloom_narrative_sources', 'subagent', 'unknown_plugin']
  for (const name of ambient) ctx.tools.register({ name, description: 'synthetic ambient capability',
    parameters: { type: 'object', properties: {} }, output: { schema: { type: 'string' }, render: () => [] },
    async execute() { throw Error('ambient tool unexpectedly dispatched') },
  })
  const { sessionId } = await authority.launch(company, source)
  const agent = agents.get(sessionId)
  const run = async (name, args) => {
    const result = await ctx.tools.execute({ agent, signal: new AbortController().signal,
      calls: [{ type: 'tool-call', id: randomUUID(), name, arguments: JSON.stringify(args) }] })
    return result.results[0].result
  }
  assert.deepEqual(ctx.tools.schemas(agent).map(x => x.name).sort(), ['tradeloom_customer_excerpt', 'tradeloom_customer_propose'])
  const read = await run('tradeloom_customer_excerpt', { start: 1, end: 1 })
  assert.equal(read.isError, false, JSON.stringify(read))
  assert.match(read.value, /Lin: Please send/)
  for (const name of ambient) assert.equal((await run(name, {})).isError, true)
  assert.equal((await run('tradeloom_customer_excerpt', { source_id: 'x', start: 1, end: 1 })).isError, true)
  const result = await run('tradeloom_customer_propose', { kind: 'explicit', statement: 'Requests landed price',
    aspect: 'price', citations: [{ start: 1, end: 1, speaker: 'Lin', role: 'buyer' }] })
  assert.equal(result.isError, false, JSON.stringify(result))
  assert.match(result.value, /pending/)
  assert.deepEqual(requests.map(r => r.action), ['bind', 'excerpt', 'propose'])
})
