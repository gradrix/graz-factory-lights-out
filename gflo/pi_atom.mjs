// Pinned Pi agent core. No extensions, interactive shell, credentials or session store.
import { createInterface } from 'node:readline'
const { runAgentLoop } = await import(process.argv[2] + '/lib/node_modules/@earendil-works/pi-coding-agent/node_modules/@earendil-works/pi-agent-core/dist/agent-loop.js')
const lines = createInterface({input: process.stdin})[Symbol.asyncIterator]()
async function receive() {
  const line = await lines.next()
  if (line.done) throw Error('Factory disconnected')
  return JSON.parse(line.value)
}
async function rpc(value) {
  console.log(JSON.stringify(value))
  return receive()
}
const { tools: schema, messages: initial } = await receive()
const tools = schema.map(({function: fn}) => ({
  ...fn, label: fn.name,
  async execute(id, args) {
    const data = await rpc({op:'tool', name:fn.name, args})
    return {content:[{type:'text', text:JSON.stringify(data)}], details:{}}
  }
}))
let cursor = 0
async function stream(model, context) {
  const results = context.messages.slice(cursor).filter(m => m.role === 'toolResult').map(m => ({
    role:'tool', tool_call_id:m.toolCallId, content:m.content.map(c => c.text).join('')
  }))
  cursor = context.messages.length
  const reply = await rpc({op:'model', results})
  const content = (reply.tool_calls || []).map(({id, function:fn}) => ({
    type:'toolCall', id, name:fn.name, arguments:JSON.parse(fn.arguments)
  }))
  const stopReason = content.length ? 'toolUse' : 'stop'
  if (reply.content) content.unshift({type:'text', text:reply.content})
  const answer = {role:'assistant', content, stopReason, timestamp:Date.now(), ...model}
  return {async *[Symbol.asyncIterator]() {yield {type:'done', message:answer}}, result:async () => answer}
}
const prompts = initial.slice(1).map(({content}) => ({role:'user', content, timestamp:Date.now()}))
await runAgentLoop(prompts,
  {systemPrompt:initial[0].content, messages:[], tools}, {model:{provider:'factory', api:'openai-completions', id:'local'},
   toolExecution:'sequential', convertToLlm:messages => messages}, async () => {}, undefined, stream)
console.log(JSON.stringify({op:'done'}))
