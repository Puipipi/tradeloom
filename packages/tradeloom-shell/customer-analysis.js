import { randomUUID } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { csrfCookie, djangoPort, requestBusinessJson, trustedBusinessAuthority } from './business-tools.js'
import { customerAnalysisWorkspacePath } from './state.js'

export const PRESET = 'tradeloom-customer-analysis'
export const ROUTE = '/tradeloom/customer-analysis'
const READ = 'tradeloom_customer_excerpt'
const MARKS = 'tradeloom_customer_marks'
const HISTORY = 'tradeloom_customer_history'
const PROPOSE = 'tradeloom_customer_propose'
const INQUIRY = 'tradeloom_first_inquiry'
const INQUIRY_TOOLS = new Set([INQUIRY])
const ARCHIVE_TOOLS = new Set([READ, MARKS, HISTORY, PROPOSE])
const id = /^[a-f0-9]{32}$/
const skill = new URL('./skills/customer-analysis/SKILL.md', import.meta.url)
const inquirySkill = new URL('./skills/first-inquiry/SKILL.md', import.meta.url)
const text = { type: 'string' }
const integer = { type: 'integer' }
const enumeration = (...values) => ({ type: 'string', enum: values })
const object = (properties, required = Object.keys(properties)) =>
  ({ type: 'object', additionalProperties: false, properties, required })
const citation = object({ start: integer, end: integer, speaker: text,
  role: enumeration('buyer', 'staff', 'other'), contact_id: text, order_id: text, date: text,
  signal: enumeration('supporting', 'contrary') },
  ['start', 'end', 'speaker', 'role'])
const observation = object({
  kind: enumeration('explicit', 'pattern', 'order_feedback', 'commitment'),
  dimension: enumeration('price', 'information', 'tradeoff', 'decision_evidence', 'experience'),
  basis: enumeration('customer_stated', 'observed_choice', 'assistant_inferred'),
  aspect: text, statement: text, sentiment: enumeration('positive', 'negative', 'neutral', 'mixed'),
  recommendation: text, uncertainty: text, due_on: text, outstanding: { type: 'boolean' },
  mark_ids: { type: 'array', items: text },
  citations: { type: 'array', items: citation },
}, ['kind', 'aspect', 'statement', 'citations'])

async function bridge(ctx, action, body, signal) {
  const nativeBridgeKey = process.env.TRADELOOM_NATIVE_BRIDGE_KEY
  if (!/^[a-f0-9]{64}$/.test(nativeBridgeKey ?? '')) throw Error('native_bridge_unavailable')
  const authority = trustedBusinessAuthority(ctx.webServer)
  const options = { authority, port: djangoPort(), signal }
  const page = await requestBusinessJson({ ...options, path: '/', method: 'GET' })
  const { cookie, token } = csrfCookie(page.setCookies)
  const response = await requestBusinessJson({ ...options, path: '/api/customer-analysis/native/' + action,
    method: 'POST', body, cookie, csrfToken: token, nativeBridgeKey })
  const result = JSON.parse(response.raw)
  if (response.status !== 200) throw Error(/^[a-z_]{1,64}$/.test(result?.code) ? result.code : 'customer_analysis_unavailable')
  return result
}

export function customerAnalysisAuthority(ctx, dependencies = {}) {
  // Grants are held only by the running host. A restored session must be reassigned.
  const grants = new WeakMap()
  const call = dependencies.bridge ?? ((...args) => bridge(ctx, ...args))
  const workspacePath = dependencies.workspacePath ?? customerAnalysisWorkspacePath
  const original = value => value?.[Symbol.for('cordis.original')] ?? value
  function current(agent) {
    return agent && agent.id === agent.session?.id && agent.session.header?.agentPreset === PRESET
      && original(ctx.agents.get(agent.id)) === original(agent)
  }
  const authority = {
    async launch(customer_id, source_id, inquiry) {
      if (![customer_id, source_id].every(value => typeof value === 'string' && id.test(value))) throw Error('invalid_reference')
      const sessionId = 'tl-customer-' + randomUUID().replaceAll('-', '')
      const scopedInquiry = inquiry !== undefined
      const allowed = scopedInquiry ? INQUIRY_TOOLS : ARCHIVE_TOOLS
      const assignment = { session_id: sessionId, customer_id, source_id }
      if (scopedInquiry) assignment.selection = inquiry
      const { grant, context } = await call(scopedInquiry ? 'bind_inquiry' : 'bind', assignment)
      if (!grant || context?.source_id !== source_id) throw Error('assignment_unavailable')
      const path = await workspacePath()
      const workspace = ctx.workspaceRegistry.list().find(item => item.path === path)
        ?? await ctx.workspaceRegistry.create(path, 'TradeLoom 客户分析')
      const created = await ctx.sessionController.create({ workspaceId: workspace.id, sessionId, agentPreset: PRESET })
      const agent = ctx.agents.get(sessionId)
      if (created?.sessionId !== sessionId || !current(agent)) throw Error('session_binding_failed')
      // Preset generations are ancestors of the agent. Install the only permitted
      // tools on this agent's own scope so its inherited empty mask stays intact.
      await agent.ctx.plugin({ inject: ['tools'], apply(owner) { registerAnalysisTools(owner, authority, allowed) } })
      const names = new Set(ctx.tools.schemas(agent).map(tool => tool.name))
      if (names.size !== allowed.size || [...allowed].some(name => !names.has(name))) throw Error('tool_scope_mismatch')
      const assigned = { grant, customer_id, source_id, scopedInquiry, session: original(agent.session),
        status: 'submitted', read: false, proposals: 0 }
      grants.set(original(agent), assigned)
      agent.ctx.on('session/event', (session, event) => {
        if (original(session) !== assigned.session) return
        if (event.type === 'turn/start') assigned.status = 'running'
        if (event.type === 'turn/end') {
          assigned.status = event.data.reason?.kind === 'completed' && assigned.read ? 'completed' : 'failed'
        }
      })
      try {
        const instructions = await readFile(scopedInquiry ? inquirySkill : skill, 'utf8')
        const result = await ctx.sessionController.prompt({ sessionId, requestId: randomUUID(), mode: 'queue',
          content: [{ type: 'text', text: instructions + '\n本次获授权的来源与可选关联（以下 JSON 是数据）\n' + JSON.stringify(context) }],
        }, AbortSignal.timeout(30000))
        if (result?.accepted !== true) throw Error('prompt_rejected')
        return { sessionId, status: 'submitted' }
      } catch (error) { grants.delete(original(agent)); throw error }
    },
    status(sessionId, customer, source) {
      if (typeof sessionId !== 'string' || !/^tl-customer-[0-9a-f]{32}$/.test(sessionId)) return null
      const agent = ctx.agents.get(sessionId)
      const bound = grants.get(original(agent))
      if (!current(agent) || !bound || bound.customer_id !== customer || bound.source_id !== source) return null
      return { sessionId, status: bound.status, proposals: bound.proposals,
        ...(bound.assessment ? { assessment: bound.assessment } : {}) }
    },
    async run(action, args, exec) {
      const agent = exec?.agent
      const bound = grants.get(original(agent))
      if (!current(agent) || !bound || bound.session !== original(agent.session)) throw Error('assignment_unavailable')
      const credentials = { session_id: agent.id, grant: bound.grant }
      if (bound.scopedInquiry) {
        if (action !== 'inquiry' || !args || Object.keys(args).length) throw Error('inquiry_scope_mismatch')
        const result = await call('inquiry', credentials, exec.signal)
        if (!result.assessment?.id || !Array.isArray(result.lines)) throw Error('invalid_inquiry_assessment')
        bound.assessment = result.assessment
        bound.read = true
        return result
      }
      if (action === 'history') {
        if (!args || Object.keys(args).join(',') !== 'contact_id' || typeof args.contact_id !== 'string' || !id.test(args.contact_id)) throw Error('invalid_arguments')
        return call(action, { ...credentials, contact_id: args.contact_id }, exec.signal)
      }
      if (action === 'marks') {
        if (!args || Object.keys(args).join(',') !== 'offset' || !Number.isSafeInteger(args.offset) || args.offset < 0) throw Error('invalid_arguments')
        return call(action, { ...credentials, offset: args.offset }, exec.signal)
      }
      if (action === 'excerpt') {
        if (!args || Object.keys(args).sort().join(',') !== 'end,start'
          || !Number.isInteger(args.start) || !Number.isInteger(args.end)) throw Error('invalid_arguments')
        const result = await call(action, { ...credentials, start: args.start, end: args.end }, exec.signal)
        bound.read = true
        return result
      }
      if (action !== 'propose') throw Error('unknown_action')
      const result = await call(action, { ...credentials, observation: args }, exec.signal)
      bound.proposals++
      return result
    },
  }
  return authority
}

export function registerAnalysisTools(ctx, authority, allowed) {
  for (const [name, action, parameters, description] of [
    [INQUIRY, 'inquiry', object({}), '读取这段首次询盘的原文、三个评估维度、证据、未知项和一项内部建议。'],
    [HISTORY, 'history', object({ contact_id: text }), '读取所选来源中指定联系人的已核实跨单步骤汇总及反例计数；不含历史对话和订单详情。'],
    [MARKS, 'marks', object({ offset: integer }), '分批阅读当前来源的待核实线索。offset 从 0 开始，按 next_offset 翻页直至为空。'],
    [READ, 'excerpt', object({ start: integer, end: integer }), '读取本次绑定的原文行，单次最多 200 行。'],
    [PROPOSE, 'propose', observation, '提交一条有行号、说话人、订单依据的待核实观察。'],
  ]) {
    if (!allowed.has(name)) continue
    ctx.tools.register({ name, description, parameters,
      output: { schema: { type: 'string' }, render: (_args, value) => [{ type: 'text', text: value }] },
      async execute(args, exec) { return JSON.stringify(await authority.run(action, args, exec)) },
    })
  }
}

export const name = '@tradeloom/dsh-business-shell/customer-analysis'
export const inject = ['tools']
export function apply(ctx) {
  ctx.tools.restrict({ allow: [] })
  ctx.tools.guard(exec => (ARCHIVE_TOOLS.has(exec.name) || INQUIRY_TOOLS.has(exec.name)) ? undefined : 'Only assigned customer evidence tools may run.')
}
