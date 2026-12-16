'use strict'
const get = id => document.getElementById(id)
const forge = 'https://git.ts.vpn.lmgx.site/'
const target = get('target')
let data
function add(parent, tag, text='', href) {
  const node=document.createElement(tag)
  node.textContent=text
  if (href) node.href=href
  parent.append(node)
  return node
}
function handoff() {
  const link=get('open')
  if (target.value) link.href=forge+target.value+'/issues/new?template=ask.yaml'
  else link.removeAttribute('href')
}
target.onchange=handoff
get('copy').onclick=async () => {
  const draft=get('draft').value.trim()
  const feedback=get('feedback')
  if (!draft) {feedback.textContent='Describe the request first.';return}
  const rollback=get('kind').selectedIndex===3
  const body=(rollback?'Prepare a reviewed revert to the named release. Verify before deployment. ':'')+
    draft+'\n\n'+get('access').value+'. Do not expose publicly without separate approval.'
  try {
    await navigator.clipboard.writeText(body)
    feedback.textContent='Copied. Choose “'+(rollback?'Something changed or built':get('kind').value)+'” in Forgejo.'
  } catch { feedback.textContent=body }
}
function draw() {
  if (!data) return
  const experimental=get('experiments').checked
  const apps=data.inventory.filter(a=>a.experiment===experimental)
  const old=target.value
  target.replaceChildren()
  const inventory=get('inventory'), requests=get('requests')
  const expanded=new Set([...document.querySelectorAll('details[open]')].map(d=>d.id))
  inventory.replaceChildren()
  requests.replaceChildren()
  for (const app of apps) {
    add(target,'option',app.repo)
    const card=add(inventory,'article')
    add(add(card,'h3'),'a',app.repo,forge+app.repo)
    const container=data.infra.containers.find(c=>c.name==='gflo-svc-'+app.service)
    add(card,'small',app.service?(container?.status || 'Container not observed'):'No registered service')
    if (app.history.length) {
      const details=add(card,'details')
      details.id=app.repo
      details.open=expanded.has(details.id)
      add(details,'summary','Deployment history · '+app.history[0].status)
      for (const row of app.history) add(details,'p',[row.at,row.status,row.image].join(' · '))
    }
    const change=add(card,'a','Request work ↗','#ask')
    change.style.display='block'
    change.onclick=()=>{target.value=app.repo;handoff()}
  }
  if (!apps.length) inventory.textContent='No repositories reported in this view.'
  if (apps.some(a=>a.repo===old)) target.value=old
  handoff()
  for (const req of data.requests) {
    const [repo,id]=req.issue.split('#')
    if (repo.split('/')[1]?.startsWith('u29-eval-')!==experimental) continue
    const card=add(requests,'article'), run=req.runs[0]
    add(card,'small',req.issue+' · ')
    add(card,'strong',run?.deploy?.phase || run?.outcome || run?.phase || 'Thread')
    if (run?.workers?.length) add(card,'small',' · '+run.workers.join(', '))
    add(card,'h3',req.title)
    if (run?.usage?.length) {
      const details=add(card,'details')
      details.id=req.issue+'-usage'
      details.open=expanded.has(details.id)
      const hosted=run.usage.some(r=>r.hosted)
      const calls=run.usage.reduce((n,r)=>n+r.calls,0)
      add(details,'summary',(hosted?'Hosted calls recorded':'Local calls recorded')+' · '+calls+' calls')
      for (const r of run.usage) add(details,'p',r.role+' · '+r.model+' · '+r.calls+' calls · '+
        r.tokens.toLocaleString()+' tokens'+(r.missing?' · '+r.missing+' unmetered':'')+(r.errors?' · '+r.errors+' errors':''))
    }
    if (typeof run?.integration_check==='boolean')
      add(card,'small','Independent test '+(run.integration_check?'passed':'failed'))
    if (run?.objective) add(card,'p',run.objective)
    if (run?.error) add(card,'p',run.error)
    if (req.log.length) add(card,'p',req.log.at(-1).text)
    if (/^[\w.-]+\/[\w.-]+$/.test(repo) && /^\d+$/.test(id))
      add(card,'a','Read & reply ↗',forge+repo+'/issues/'+id)
  }
  if (!requests.children.length) requests.textContent='No activity in the last three days.'
  get('status').textContent='Updated '+new Date(data.at*1000).toLocaleTimeString()
}
get('experiments').onchange=draw
async function refresh() {
  try {
    const response=await fetch('/api.json',{cache:'no-store'})
    if (!response.ok) throw Error()
    data=await response.json()
    draw()
  } catch {get('status').textContent='Refresh failed · data may be stale'}
}
refresh()
setInterval(refresh,30000)
