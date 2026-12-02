import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { createRequire } from 'node:module'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { resolve, join } from 'node:path'
import { pathToFileURL } from 'node:url'

export async function packagedContext(t, nextStep, presetId, customPlugins, normalRuntime = false) {
  const runtime = process.env.TRADELOOM_TEST_DSH_MODULES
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
  if (normalRuntime) await ctx.plugin(Native)
  await ctx.plugin(AgentLoop, { agents: [], maxParallelToolCalls: 1 })
  await ctx.plugin(Loader)
  ctx.loader.builtins.group = Group
  const fixturePlugins = { persona: Persona, 'native-executor': Native,
    ...customPlugins }
  const { parse } = createRequire(resolve(runtime, '../package.json'))('yaml')
  const patch = parse(await readFile(new URL('../../cordis.patch.yml', import.meta.url), 'utf8'))
  const preset = patch.flatMap(row => row.insert ?? []).find(row => row.config?.id === presetId).config
  await ctx.plugin(Presets, { default: presetId })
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

