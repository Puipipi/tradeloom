import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { createRequire, registerHooks } from 'node:module'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { resolve, join } from 'node:path'
import { pathToFileURL } from 'node:url'
import test from 'node:test'
import { PRESET, customerAnalysisAuthority, apply as restrictAnalysis } from '../customer-analysis.js'

const source = 'a'.repeat(32)
const company = 'b'.repeat(32)
function harness(dependencies = {}) {
  const agents = new Map()
  const requests = [], prompt = []
  const ctx = { agents, tools: { schemas: () => [{ name: 'tradeloom_customer_excerpt' }, { name: 'tradeloom_customer_marks' }, { name: 'tradeloom_customer_propose' }] }, workspaceRegistry: { list: () => [{ path: 'synthetic', id: 'w' }] },
    sessionController: {
      async create({ sessionId, agentPreset }) {
        const agent = { id: sessionId, ctx: { on: () => {}, plugin: async () => {} }, session: { id: sessionId, header: { agentPreset } } }
        agents.set(sessionId, agent)
        return { sessionId, agentPreset }
      },
      async prompt(value) { prompt.push(value); return { accepted: true } },
    },
  }
  const authority = customerAnalysisAuthority(dependencies.nativeCtx ?? ctx, {
    workspacePath: async () => dependencies.workspace ?? 'synthetic',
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

// This local model adapter derives its tool arguments only from the tool results
// in the actual model request. No database or precomputed mark IDs are supplied.
function scriptedChineseAnalysis() {
  let offset = 0, lineData, proposals, index = 0, lastCall
  const marks = []
  return function next(request) {
    const response = request.messages.findLast(row => row.role === 'tool')
    if (lastCall) {
      assert.ok(response && !response.isError, JSON.stringify(response))
      const data = JSON.parse(response.content.find(block => block.type === 'text').text)
      if (lastCall === 'excerpt') lineData = data.lines
      if (lastCall === 'marks') {
        assert.equal(data.offset, offset)
        marks.push(...data.items)
        offset = data.next_offset
      }
      if (lastCall === 'propose') assert.equal(data.status, 'pending')
    }
    if (!lineData) {
      lastCall = 'excerpt'
      return { name: 'tradeloom_customer_excerpt', args: { start: 1, end: 28 } }
    }
    if (offset !== null) {
      lastCall = 'marks'
      return { name: 'tradeloom_customer_marks', args: { offset } }
    }
    if (!proposals) {
      assert.ok(marks.length > 20)
      const scenarios = [
        [25, '交期与面料', '本次可以晚两天，但不接受更换面料。'],
        [26, '比较方式', '本次请按耐洗程度挑两款。'],
        [28, '打样决定', '本次选 C 打样，选项由销售提出。'],
      ]
      proposals = scenarios.map(([line, aspect, statement]) => {
        const refs = marks.filter(m => m.evidence.line === line && m.role === 'buyer')
        assert.ok(refs.length, 'missing mark on line ' + line)
        for (const m of refs) {
          const lineText = Array.from(lineData[line - 1].text)
          assert.equal(lineText.slice(m.evidence.start, m.evidence.end).join(''), m.evidence.quote)
        }
        if (line === 25) {
          assert.equal(refs.find(m => m.category === 'trade_off')?.evidence.quote, '晚两天可以')
          assert.equal(refs.find(m => m.category === 'red_line')?.evidence.quote, '别给我换面料')
        }
        if (line === 26) {
          const shortlist = refs.find(m => m.category === 'shortlist')
          assert.match(shortlist.details.criteria, /耐洗/)
          assert.match(shortlist.details.quantity, /两款/)
        }
        if (line === 28) {
          const selection = refs.find(m => m.category === 'selection')
          assert.equal(selection.details.choice, 'C')
          assert.equal(selection.details.resolved, true)
          const options = selection.related.find(r => r.line === 27 && r.speaker === '销售')
          assert.equal(options.quote, 'A快/B便宜/C可定制')
          assert.equal(selection.speaker, '林')
        }
        return { kind: 'explicit', aspect, statement, mark_ids: refs.map(m => m.id),
          recommendation: '下次联系时请按本次要求确认。',
          citations: [{ start: line, end: line, speaker: '林', role: 'buyer', contact_id: refs[0].contact_id }] }
      })
    }
    const args = proposals[index++]
    lastCall = args ? 'propose' : undefined
    return args ? { name: 'tradeloom_customer_propose', args } : null
  }
}

const runtime = process.env.TRADELOOM_TEST_DSH_MODULES
async function packagedContext(t, nextStep) {
  const sdk = name => import(pathToFileURL(resolve(runtime, '@deepseek-ai', name, 'lib/index.js')).href)
  const [{ Context }, { default: Tools }, Native, { default: Prompt },
    { SessionStore }, { SessionProjectionRegistry }, { AgentRegistry }, { AgentLoop }, { default: Controller }, { SessionQueryError },
    { default: Loader }, { default: Group }, { default: Presets }, Persona] = await Promise.all(
    ['cordis', 'dsh-tools', 'dsh-tool-executor-native', 'dsh-system-prompt',
     'dsh-session', 'dsh-session-projection', 'dsh-agent', 'dsh-agent-loop', 'dsh-api-session-controller', 'dsh-session-query', 'cordis-plugin-loader',
     'cordis-plugin-group', 'dsh-agent-preset-registry', 'dsh-persona'].map(sdk))
  const ctx = new Context()
  t.after(() => ctx.fiber.dispose())
  ctx.provide('llm', { async prepareCall(config) {
    return { config, adapterDefaults: {}, async *stream(request) {
      const next = nextStep(request)
      const block = next ? { type: 'tool-call', id: randomUUID(), name: next.name, arguments: JSON.stringify(next.args) }
        : { type: 'text', text: 'Synthetic analysis submitted.' }
      yield { type: 'block-start', index: 0, blockType: block.type }
      yield { type: 'block-end', index: 0, block }
      yield { type: 'finish', reason: { kind: next ? 'tool-calls' : 'stop' } }
    } }
  } })
  await ctx.plugin(SessionStore)
  await ctx.plugin(SessionProjectionRegistry)
  await ctx.plugin(AgentRegistry)
  await ctx.plugin(Prompt)
  await ctx.plugin(Tools)
  await ctx.plugin(AgentLoop, { agents: [], maxParallelToolCalls: 1 })
  await ctx.plugin(Loader)
  ctx.loader.builtins.group = Group
  const fixturePlugins = { persona: Persona, 'native-executor': Native,
    'customer-analysis': { inject: ['tools'], apply: restrictAnalysis } }
  const { parse } = createRequire(resolve(runtime, '../package.json'))('yaml')
  const patch = parse(await readFile(new URL('../cordis.patch.yml', import.meta.url), 'utf8'))
  const preset = patch.flatMap(row => row.insert ?? []).find(row => row.config?.id === PRESET).config
  await ctx.plugin(Presets, { default: PRESET })
  const plugins = preset.plugins.map(({ id, config }) => {
    assert.ok(fixturePlugins[id], id)
    ctx.loader.builtins[id] = fixturePlugins[id]
    return { id, name: 'cordis:' + id, ...(config ? { config } : {}) }
  })
  await ctx.get('agentPresets').register({ ...preset, plugins })
  const directory = await mkdtemp(join(tmpdir(), 'tl-customer-synthetic-'))
  t.after(() => rm(directory, { recursive: true, force: true }))
  const workspace = { id: 'synthetic', path: directory, sessionIds: [], async attachSession(id) { this.sessionIds.push(id) } }
  const noop = () => {}
  for (const [key, value] of Object.entries({
    agentDefaultModel: { currentSelection: () => ({ provider: 'synthetic', model: 'scripted' }) },
    workspaceRegistry: { list: () => [workspace], get: () => workspace, archivedSessionIds: [] },
    attachments: { admitPromptContent: content => content }, fs: {}, typertGateway: {}, remoteAccess: {},
    typert: { resources: { register: noop }, lookups: { configure: noop }, contexts: { configureHost: noop } },
    fileUploads: { registerAgentResolver: () => noop, bindPrompt: () => ({ commit: noop, [Symbol.dispose]: noop }) },
    sessionQuery: { async observeSession() { throw new SessionQueryError('empty synthetic store', 'SESSION_QUERY_SESSION_NOT_FOUND') } },
  })) ctx.provide(key, value)
  await ctx.plugin(Controller)
  return { ctx, directory }
}

function liveAuthority(ctx, directory) {
  const host = '192.168.99.99', port = Number(process.env.TRADELOOM_DSH_BIND_PORT)
  ctx.provide('webServer', { protocol: 'http:', host, port, getOrigin: () => 'http://' + host + ':' + port })
  return customerAnalysisAuthority(ctx, { workspacePath: async () => directory })
}

test('packaged DSH registers and executes exactly the assigned native tools', { skip: !runtime }, async t => {
  const scripted = [
    { name: 'tradeloom_customer_excerpt', args: { start: 1, end: 1 } },
    { name: 'tradeloom_customer_propose', args: { kind: 'explicit', aspect: 'price', statement: 'Requests landed price',
      citations: [{ start: 1, end: 1, speaker: 'Lin', role: 'buyer' }] } },
  ]
  const chinese = process.env.TRADELOOM_TEST_CHINESE_MARKS === '1'
  const chineseStep = scriptedChineseAnalysis()
  let steps = 0
  const { ctx, directory } = await packagedContext(t, request => {
    assert.deepEqual(request.tools.map(x => x.name).sort(), ['tradeloom_customer_excerpt', 'tradeloom_customer_marks', 'tradeloom_customer_propose'])
    const next = chinese ? chineseStep(request) : scripted[steps]
    steps++
    return next
  })
  const liveCompany = process.env.TRADELOOM_TEST_CUSTOMER_ID
  const liveSource = process.env.TRADELOOM_TEST_CUSTOMER_SOURCE
  const customerId = liveCompany || company, sourceId = liveSource || source
  assert.equal(Boolean(liveCompany), Boolean(liveSource))
  let authority, requests
  if (liveCompany) {
    // Only the HTTP Host/Origin represents the synthetic desktop; the production
    // bridge connects to the isolated Django loopback server and obtains real CSRF.
    authority = liveAuthority(ctx, directory)
  } else {
    ({ authority, requests } = harness({ nativeCtx: ctx, workspace: directory }))
  }
  const ambient = ['bash', 'read', 'tradeloom_narrative_sources', 'subagent', 'unknown_plugin']
  for (const name of ambient) ctx.tools.register({ name, description: 'synthetic ambient capability',
    parameters: { type: 'object', properties: {} }, output: { schema: { type: 'string' }, render: () => [] },
    async execute() { throw Error('ambient tool unexpectedly dispatched') },
  })
  const { sessionId } = await authority.launch(customerId, sourceId)
  const agent = ctx.agents.get(sessionId)
  await agent.whenIdle()
  assert.deepEqual(authority.status(sessionId, customerId, sourceId), { sessionId, status: 'completed', proposals: chinese ? 3 : 1 })
  assert.equal(authority.status(sessionId, sourceId, customerId), null)
  const events = agent.session.snapshotEvents(0)
  assert.ok(chinese ? steps >= 7 : steps === 3, JSON.stringify(events.filter(row => row.type === 'agent/error' || row.type === 'turn/end')))
  if (requests) assert.deepEqual(requests.map(r => r.action), ['bind', 'excerpt', 'propose'])
  const run = async (name, args) => {
    const result = await ctx.tools.execute({ agent, signal: new AbortController().signal,
      calls: [{ type: 'tool-call', id: randomUUID(), name, arguments: JSON.stringify(args) }] })
    return result.results[0].result
  }
  assert.deepEqual(ctx.tools.schemas(agent).map(x => x.name).sort(), ['tradeloom_customer_excerpt', 'tradeloom_customer_marks', 'tradeloom_customer_propose'])
  const read = await run('tradeloom_customer_excerpt', { start: 1, end: 1 })
  assert.equal(read.isError, false, JSON.stringify(read))
  assert.match(read.value, chinese ? /林/ : /Lin: Please send/)
  assert.equal((await run('tradeloom_customer_marks', { offset: 0, source_id: 'forged' })).isError, true)
  if (chinese) {
    const passage = { start: 25, end: 25, speaker: '林', role: 'buyer' }
    for (const key of ['forged-mark', process.env.TRADELOOM_TEST_STALE_MARK_ID, process.env.TRADELOOM_TEST_FOREIGN_MARK_ID]) {
      assert.ok(key)
      const denied = await run('tradeloom_customer_propose', { kind: 'explicit', aspect: 'invalid',
        statement: 'scope test', mark_ids: [key], citations: [passage] })
      assert.equal(denied.isError, true, JSON.stringify(denied))
    }
  }
  for (const name of ambient) assert.equal((await run(name, {})).isError, true)
  assert.equal((await run('tradeloom_customer_excerpt', { source_id: 'x', start: 1, end: 1 })).isError, true)
  if (chinese) return
  const result = await run('tradeloom_customer_propose', { kind: 'explicit', statement: 'Requests landed price',
    aspect: 'price', citations: [{ start: 1, end: 1, speaker: 'Lin', role: 'buyer' }] })
  assert.equal(result.isError, false, JSON.stringify(result))
  assert.match(result.value, /pending/)
  if (requests) assert.deepEqual(requests.map(r => r.action), ['bind', 'excerpt', 'propose', 'excerpt', 'propose'])
})


test('packaged first inquiry reads only its signed assignment', { skip: !runtime || !process.env.TRADELOOM_TEST_INQUIRIES }, async t => {
  const cases = JSON.parse(await readFile(process.env.TRADELOOM_TEST_INQUIRIES, 'utf8'))
  let result, promptContext
  const { ctx, directory } = await packagedContext(t, request => {
    assert.deepEqual(request.tools.map(tool => tool.name), ['tradeloom_first_inquiry'])
    const previous = request.messages.findLast(row => row.role === 'tool')
    if (!previous) {
      const prompt = request.messages.findLast(row => row.role === 'user').content[0].text
      promptContext = JSON.parse(prompt.slice(prompt.lastIndexOf('\n') + 1))
      assert.deepEqual(Object.keys(promptContext).sort(), ['selection', 'source_id'])
      return { name: 'tradeloom_first_inquiry', args: {} }
    }
    assert.ok(!previous.isError, JSON.stringify(previous))
    result = JSON.parse(previous.content[0].text)
    assert.ok(result.assessment.action.kind)
    return null
  })
  const authority = liveAuthority(ctx, directory)
  // Resolve the installed SDK exactly as the desktop host would, without installing
  // packages in the checkout. The only stub at the HTTP boundary is the human peer.
  const require = createRequire(resolve(runtime, '../package.json'))
  let resolving = false
  const hooks = registerHooks({ resolve(specifier, context, next) {
    if (resolving || !specifier.startsWith('@deepseek-ai/')) return next(specifier, context)
    resolving = true
    try { return { shortCircuit: true, url: pathToFileURL(require.resolve(specifier)).href } }
    finally { resolving = false }
  } })
  t.after(() => hooks.deregister())
  const { customerAnalysisHandler } = await import('../host.js')
  const peer = randomUUID()
  const handler = customerAnalysisHandler({ connection: { requestRejection: req =>
    req.headers.authorization === peer ? undefined : 403 } }, authority)
  const server = createServer(handler)
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  t.after(() => new Promise(resolve => server.close(resolve)))
  const url = 'http://127.0.0.1:' + server.address().port + '/tradeloom/customer-analysis'
  const output = []
  for (const row of cases) {
    result = promptContext = null
    const launch = await fetch(url, { method: 'POST', headers: { authorization: peer, 'content-type': 'application/json' },
      body: JSON.stringify({ customer_id: row.customer, source_id: row.source, inquiry: row.selection }) })
    assert.equal(launch.status, 200)
    const { sessionId } = await launch.json()
    const agent = ctx.agents.get(sessionId)
    await agent.whenIdle()
    const params = new URLSearchParams({ customer_id: row.customer, source_id: row.source, session_id: sessionId })
    const progress = await fetch(url + '?' + params, { headers: { authorization: peer } })
    assert.equal(progress.status, 200)
    const status = await progress.json()
    assert.equal(status.status, 'completed', JSON.stringify(agent.session.snapshotEvents(0).filter(e => e.type === 'turn/end')))
    assert.equal(status.proposals, 0)
    assert.deepEqual(status.assessment, result.assessment)
    assert.equal(promptContext.source_id, row.source)
    assert.equal(promptContext.selection.end, row.selection.end)
    for (const name of ['tradeloom_customer_excerpt', 'tradeloom_customer_marks', 'tradeloom_customer_propose', 'tradeloom_first_inquiry']) {
      const rejected = await ctx.tools.execute({ agent, signal: new AbortController().signal,
        calls: [{ type: 'tool-call', id: randomUUID(), name, arguments: JSON.stringify({ start: 1, end: 9999, topic: 'spoof' }) }] })
      assert.equal(rejected.results[0].result.isError, true, name)
    }
    output.push({ source: row.source, session: sessionId, ...result })
  }
  await writeFile(process.env.TRADELOOM_TEST_INQUIRY_OUTPUT, JSON.stringify(output))
})
