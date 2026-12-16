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
  const monitor=location.hash==='#atoms'
  get('desk').hidden=monitor
  get('atoms').hidden=!monitor
  get('page').textContent=monitor?'Atom monitor':'Control desk'
  if (monitor) drawMonitor()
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
setInterval(refresh,15000)
window.addEventListener('hashchange',draw)

const number = n => n==null ? '—' : n.toLocaleString()
const duration = s => s==null ? '—' : s<60 ? Math.round(s)+'s' : Math.floor(s/60)+'m '+Math.floor(s%60)+'s'
const clock = t => t ? new Date(t*1000).toLocaleTimeString() : '—'
let selectedAtom
get('build').onchange=()=>{selectedAtom=null;drawMonitor()}
function drawMonitor(){
  const select=get('build'), previous=select.value, rail=get('rail'), focus=get('focus'), counts=get('counts')
  const builds=(data.projects||[]).map(p=>({...p,key:'project/'+p.name,title:'Trial · '+p.name}))
  for(const req of data.requests) for(const run of req.runs){
    if(!run.rounds?.length) continue
    builds.push({key:req.issue+'/'+run.id,title:req.issue+' · '+clock(run.start),
      status:run.outcome||run.phase,stages:[{goal:run.objective,status:run.outcome||run.phase,rounds:run.rounds}],
      calls:run.usage?.reduce((n,r)=>n+r.calls,0),tokens:run.usage?.reduce((n,r)=>n+r.tokens,0),
      missing:run.usage?.some(r=>r.missing)})
  }
  for(const el of [rail,focus,counts,select]) el.replaceChildren()
  for(const b of builds) add(select,'option',b.title+' · '+b.status).value=b.key
  get('progress').replaceChildren()
  const b=builds.find(row=>row.key===previous)||builds[0]
  const g=data.infra.gpu, holder=data.infra.lease?.holder
  get('resource').textContent='Rig · '+(g?g.name+' · '+g.util+'% GPU · '+g.mem_used+' / '+g.mem_total+' MiB · '+g.temp+' °C':'GPU telemetry unavailable')+
     ' · Lease '+(holder?.name||'idle')+(holder?.idle?' (lent)':'')
  if(!b){add(focus,'p','No recorded builds in this window.');return}
  select.value=b.key
  const all=b.stages.flatMap(m=>m.rounds.flatMap(r=>r.steps))
  for(const a of all){
    const segment=add(get('progress'),'div')
    segment.className=a.status
    segment.title=a.id+' · '+a.status
  }
  const traces=all.flatMap(a=>a.traces||[])
  for(const [label,value] of [
      ['Accepted atoms',all.filter(a=>a.status==='accepted').length+' / '+all.length],
      ['Worker attempts',traces.length],['Tool calls',traces.reduce((n,a)=>n+a.tools.length,0)],
      ['Build tokens'+(b.missing?' · partial':''),b.calls?number(b.tokens):'—']]){
    const cell=add(counts,'div')
    add(cell,'small',label);add(cell,'b',value)
  }
  if(b.updated) add(rail,'small','Last activity '+clock(b.updated)+(b.role&&!b.finished?' · Pending '+b.role:'')+
     (!b.finished&&data.at-b.updated>300?' · No recent update':''))
  const active=all.find(a=>a.status==='running')||all.filter(a=>a.start).at(-1)||all[0]
  let chosen
  const nodes=[]
  b.stages.forEach((stage,i)=>{
    add(rail,'h3',(b.key.startsWith('project/')?'Milestone '+(i+1):'Issue build')+' · '+stage.status)
    if(stage.goal){
      const d=add(rail,'details')
      d.id='goal-'+b.key+'-'+i
      d.open=openGoals.has(d.id)
      d.ontoggle=()=>d.open?openGoals.add(d.id):openGoals.delete(d.id)
      add(d,'summary','Objective');add(d,'small',stage.goal)
    }
    if(!stage.rounds.length) add(rail,'small',stage.status==='waiting'?'Waiting for preceding work':'No atoms recorded yet')
    stage.rounds.forEach((round,j)=>{
      add(rail,'small',j?'↳ Repair round '+j:'Initial plan')
      for(const a of round.steps){
        const id=[b.key,i,round.name,a.id].join('/')
        const button=add(rail,'button',a.id)
        button.className=a.status==='running'?'working':a.status==='accepted'?'ok':a.status==='exhausted'?'bad':''
        add(button,'small',a.status+' · '+a.traces.length+' attempts · '+number(a.generated+a.prompt)+' tokens')
        button.onclick=()=>{selectedAtom=id;drawMonitor();if(innerWidth<=740)focus.scrollIntoView({block:'start'})}
        const item={id,a,button}
        nodes.push(item)
        if(id===selectedAtom)chosen=item
      }
    })
  })
  chosen??=nodes.find(row=>row.a===active)
  if(!chosen){add(focus,'p','Select a build with recorded atoms.');return}
  for(const n of nodes)n.button.setAttribute('aria-pressed',String(n===chosen))
  const a=chosen.a
  add(focus,'small','ATOM  /  '+a.status+' · '+clock(a.start)+' → '+(a.end?clock(a.end):a.status==='running'?'in progress':'—'))
  add(focus,'h2',a.id)
  add(focus,'p',a.objective+(a.objective_cut?'…':''))
  add(focus,'small',a.writes+' writable · '+a.reads+' additional inputs'+(a.parents?.length?' · From '+a.parents.join(', '):''))
  if(selectedAtom){const follow=add(focus,'button','Follow current atom');follow.onclick=()=>{selectedAtom=null;drawMonitor()}}
  if(!a.traces.length)add(focus,'p','No worker trace recorded yet.')
  for(const t of [...a.traces].reverse()){
    const row=add(focus,'section')
    if(t.passed===false) row.className='bad'
    const state=t.passed===true?'Passed':t.passed===false?'Failed':t.worked?'Verification unreported':
       a.status!=='running'?'Incomplete':t.pending?'Awaiting model':'In progress'
    add(row,'strong','Attempt '+t.number+' · '+state)
    add(row,'small',(t.container?'  Pi / Docker':'')+' · '+clock(t.start)+' · '+t.turns+' model replies')
    add(row,'p','Worker '+duration(t.elapsed)+' · GPU wait '+duration(t.wait)+' · '+t.tools.length+' tool calls')
    if(t.prompt+t.generated){
      add(add(row,'div'),'div').style.width=(100*t.prompt/(t.prompt+t.generated))+'%'
      row.lastChild.className='meter'
      add(row,'small',number(t.prompt)+' input  /  '+number(t.generated)+' generated tokens'+(t.missing?' · partial':''))
    }else add(row,'small','No token measurements yet')
    const chain=add(row,'div');chain.className='chain'
    let turn
    for(const tool of t.tools){
      if(tool.turn!==turn){turn=tool.turn;add(chain,'span','T'+turn).className='turn'}
      add(chain,'span',tool.name+(tool.failed?' ×':'')).className=tool.failed?'fail':
        ['write','edit'].includes(tool.name)?'change':['python','check'].includes(tool.name)?'verify':''
    }
  }
  add(focus,'small','T = model turn · × = tool failure. GPU utilization and memory are rig-wide. Tool inputs and outputs are private.')
}
const openGoals=new Set()
