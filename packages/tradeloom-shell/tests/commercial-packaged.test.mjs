import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { createRequire, registerHooks } from 'node:module'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import test from 'node:test'
import * as business from '../business-tools.js'
import * as policy from '../tool-policy.js'
import * as stepLimit from '../step-policy.js'
import { ROLE_PRESETS } from '../roles.js'
import { packagedContext } from './fixtures/packaged-preset.mjs'

const runtime = process.env.TRADELOOM_TEST_DSH_MODULES
const django = process.env.TRADELOOM_DJANGO_PORT
for (const [role,toolName,listKey] of [
  ['market','tradeloom_market_trials','trials'], ['quote','tradeloom_quote_history','quotes'],
]) {
  test('ordinary packaged ' + role + ' agent reads saved Django records', {skip:!runtime || !django}, async t => {
    const installed = createRequire(resolve(runtime,'../package.json'))
    let resolving = false
    const hook = registerHooks({resolve(specifier, context, next) {
      if (resolving || !specifier.startsWith('@deepseek-ai/')) return next(specifier,context)
      resolving = true
      try { return {shortCircuit:true,url:pathToFileURL(installed.resolve(specifier)).href} }
      finally { resolving = false }
    }})
    t.after(() => hook.deregister())
    let received
    const {ctx} = await packagedContext(t, request => {
      assert.ok(request.tools.some(tool => tool.name === toolName))
      const previous = request.messages.findLast(row => row.role === 'tool')
      if (!previous) return {name:toolName,args:{}}
      assert.ok(!previous.isError, JSON.stringify(previous))
      const envelope = JSON.parse(previous.content[0].text)
      assert.ok(envelope.ok, JSON.stringify(envelope))
      received = JSON.parse(envelope.data)[listKey]
      return null
    }, ROLE_PRESETS[role], {'business-turn-limit':stepLimit,'tradeloom-tool-policy':policy,'business-tools':business}, true)
    ctx.provide('webServer',{protocol:'http:',host:'192.168.100.9',port:3088,getOrigin:() => 'http://192.168.100.9:3088'})
    ctx.provide('sceneMemoryOriginAuthority',{})
    ctx.provide('workflowFileAuthority',{})
    const sessionId = randomUUID()
    await ctx.sessionController.create({workspaceId:'synthetic',sessionId,agentPreset:ROLE_PRESETS[role]})
    await ctx.sessionController.prompt({sessionId,requestId:randomUUID(),mode:'queue',
      content:[{type:'text',text:'Read the saved records.'}]},AbortSignal.timeout(10000))
    const agent = ctx.agents.get(sessionId)
    await agent.whenIdle()
    assert.ok(received?.length, JSON.stringify(agent.session.snapshotEvents(0).filter(e => e.type === 'agent/error' || e.type === 'turn/end')))
  })
}
