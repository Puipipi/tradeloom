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
  const ctx = { agents, tools: { schemas: () => [{ name: 'tradeloom_customer_excerpt' }, { name: 'tradeloom_customer_marks' }, { name: 'tradeloom_customer_history' }, { name: 'tradeloom_customer_propose' }] }, workspaceRegistry: { list: () => [{ path: 'synthetic', id: 'w' }] },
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
    assert.deepEqual(request.tools.map(x => x.name).sort(), ['tradeloom_customer_excerpt', 'tradeloom_customer_history', 'tradeloom_customer_marks', 'tradeloom_customer_propose'])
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
  assert.deepEqual(ctx.tools.schemas(agent).map(x => x.name).sort(), ['tradeloom_customer_excerpt', 'tradeloom_customer_history', 'tradeloom_customer_marks', 'tradeloom_customer_propose'])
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
    for (const name of ['tradeloom_customer_excerpt', 'tradeloom_customer_history', 'tradeloom_customer_marks', 'tradeloom_customer_propose', 'tradeloom_first_inquiry']) {
      const rejected = await ctx.tools.execute({ agent, signal: new AbortController().signal,
        calls: [{ type: 'tool-call', id: randomUUID(), name, arguments: JSON.stringify({ start: 1, end: 9999, topic: 'spoof' }) }] })
      assert.equal(rejected.results[0].result.isError, true, name)
    }
    output.push({ source: row.source, session: sessionId, ...result })
  }
  await writeFile(process.env.TRADELOOM_TEST_INQUIRY_OUTPUT, JSON.stringify(output))
})

test('packaged five-dimension profile uses original passages and reviewed history', {
  skip: !runtime || !process.env.TRADELOOM_TEST_DIMENSIONS,
}, async t => {
  const input = JSON.parse(await readFile(process.env.TRADELOOM_TEST_DIMENSIONS, 'utf8'))
  let lines, offset = 0, contact, orders, history, queue, submitted = 0, previous
  const marks = []
  const { ctx, directory } = await packagedContext(t, request => {
    assert.deepEqual(request.tools.map(x => x.name).sort(), ['tradeloom_customer_excerpt', 'tradeloom_customer_history', 'tradeloom_customer_marks', 'tradeloom_customer_propose'])
    const response = request.messages.findLast(m => m.role === 'tool')
    if (response) {
      assert.ok(!response.isError, JSON.stringify(response.content))
      const value = JSON.parse(response.content[0].text)
      if (previous === 'excerpt') lines = value.lines
      if (previous === 'marks') { marks.push(...value.items); offset = value.next_offset }
      if (previous === 'history') history = value.sequences
      if (previous === 'propose') { assert.equal(value.status, 'pending'); submitted++ }
    }
    const call = (action, args) => { previous = action; return { name: 'tradeloom_customer_' + action, args } }
    if (!lines) {
      const prompt = request.messages.findLast(m => m.role === 'user').content[0].text
      const bound = JSON.parse(prompt.slice(prompt.lastIndexOf('\n') + 1))
      contact = bound.contacts.find(x => x.name === '林').id
      orders = Object.fromEntries(bound.orders.map(x => [x.reference, x.id]))
      return call('excerpt', { start: 1, end: bound.line_count })
    }
    if (offset !== null) return call('marks', { offset })
    if (!history) return call('history', { contact_id: contact })
    if (!queue) {
      assert.ok(history.some(x => x.order_count >= 2 && x.contrary_count >= 1))
      for (const seq of history) {
        assert.deepEqual(Object.keys(seq).sort(), ['contact_id','contrary_count','order_count','sequence_key','steps'])
        assert.equal(seq.contact_id, contact)
      }
      const line = fragment => {
        const found = lines.find(item => item.text.includes(fragment))
        assert.ok(found, fragment)
        return found.line
      }
      const cite = (n, signal = 'supporting') => {
        const original = lines[n-1].text
        assert.ok(original.startsWith('林:'))
        return { start:n, end:n, speaker:'林', role:'buyer', contact_id:contact,
          order_id:orders[original.match(/SO-(ONE|TWO)/)[0]], signal }
      }
      const signals = (dim, names, ids) => {
        const selected = marks.filter(m => m.details.dimension === dim && names.includes(m.details.signal) && ids.includes(m.evidence.line))
        for (const name of names) assert.ok(selected.some(m => m.details.signal === name), name)
        return selected
      }
      const explicit = (dim, names, ids, aspect, statement, recommendation, extra = {}) => {
        const chosen = signals(dim, names, ids)
        return { dimension:dim, basis:'customer_stated', kind:dim === 'experience' ? 'order_feedback' : 'explicit',
          aspect, statement, recommendation, citations:ids.map(n => cite(n)), mark_ids:chosen.map(m => m.id), ...extra }
      }
      const price = line('一次报到底'), info = line('自己定'), trade = line('晚两天可以'), qc = line('质检要报告'),
        experience = line('老板面前很被动'), choice = line('就选A款'), rating = line('整体七分'), total = line('含税含运'),
        contrary = line('上次你们提前提醒过'), memo = line('内部一页更新')
      const negative = line('不是要你代替我拍板')
      assert.ok(!marks.some(m => m.details.signal === 'value_premium'))
      assert.ok(!marks.some(m => m.evidence.line === negative && m.details.signal === 'delegate_decision'))
      const observed = signals('tradeoff',['choice'],[choice])[0]
      assert.ok(observed.details.confound || observed.uncertainty)
      queue = [
        explicit('price',['single_quote','compare_prices'],[price,total],'报价范围','客户要一次报清含税含运的总价，与其他两家比较。',
          '给出同规格、同费用范围的报价。',{ uncertainty:'未表示愿意为某项价值加价。' }),
        explicit('information',['shortlist','raw_data','self_decides'],[info],'资料与分工','销售先筛两款，提供检测数据，买家自己定。',
          '给两款短名单和检测原始数据，交由买家确认。'),
        explicit('tradeoff',['conditional_tradeoff'],[trade],'本次条件','本单可晚两天，颜色必须与上批一致。','锁定颜色标准并确认这次交期。'),
        explicit('tradeoff',['choice'],[choice],'库存限制下的选择','B 缺货时选了 A。','下次重新确认两种是否都有库存。',
          { basis:'observed_choice', uncertainty:'替代款缺货，无法判断两款均有库存时会选哪一种。' }),
        explicit('decision_evidence',['personal_acceptance','proof'],[qc],'放行条件','联系人个人认可，质检要报告才放行。','分别向质检交报告、向买家确认结果。'),
        explicit('experience',['product_acceptance'],[experience],'产品','买家说布没问题。','保留产品验收原话。',{sentiment:'positive'}),
        explicit('experience',['notice'],[experience],'交期沟通','买家对本次改交期未被提前告知不满。','交期可能变化时提前通知。',{sentiment:'negative'}),
        explicit('experience',['position'],[experience],'内部处境','买家说自己在老板面前被动。','给买家可转发的进度摘要。',{sentiment:'negative'}),
        explicit('experience',['overall_rating'],[rating],'总体评价','本次整体评价七分。','确认下次最希望改善的事项。'),
        { dimension:'experience',basis:'assistant_inferred',kind:'order_feedback',aspect:'改善沟通的推断',sentiment:'neutral',
          statement:'提前发一页进度更新可能有助于买家对内沟通。',recommendation:'下次变更前给出可转发的一页更新。',
          uncertainty:'上次有提前提醒；此次的反应不能概括其他订单，也不是买家给的评分。',
          citations:[cite(experience),cite(memo),cite(contrary,'contrary')],mark_ids:[] },
      ]
    }
    const next = queue.shift()
    return next ? call('propose', next) : null
  })
  const authority = liveAuthority(ctx, directory)
  const { sessionId } = await authority.launch(input.customer, input.source)
  const agent = ctx.agents.get(sessionId)
  await agent.whenIdle()
  assert.equal(submitted, 10, JSON.stringify(agent.session.snapshotEvents(0).filter(e => e.type === 'turn/end')))
  assert.equal(authority.status(sessionId,input.customer,input.source).status,'completed')
  for (const contactId of input.unrelated_contacts) {
    const result = await ctx.tools.execute({ agent, signal:new AbortController().signal,
      calls:[{ type:'tool-call',id:randomUUID(),name:'tradeloom_customer_history',arguments:JSON.stringify({ contact_id:contactId }) }] })
    assert.equal(result.results[0].result.isError, false)
    assert.deepEqual(JSON.parse(result.results[0].result.value), { sequences:[] })
  }
})
