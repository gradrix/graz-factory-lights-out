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
function drawPool(nodes) {
  const panel=get('pool')
  panel.replaceChildren()
  panel.hidden=!nodes?.length
  if (panel.hidden) return
  const head=add(panel,'div')
  head.className='row'
  add(head,'h2','CPU workers')
  add(head,'small','Active slots · last 200 jobs within 24 hours')
  const row=add(panel,'div')
  row.className='row'
  for(const node of nodes){
    const card=add(row,'article')
    card.className=node.ready?(node.active?'running':'passed'):'stale'
    const title={'rig':'Rig','acer':'Acer','azure-vm':'Azure VM'}[node.host]
    add(card,'b',title+' · '+(node.ready?node.active+' / '+node.slots+' active':'Unavailable'))
    add(card,'div',node.kinds.map(k=>({index:'Index',python:'Python',comparison:'Skills'})[k]+' '+node.counts[k]).join(' · '))
    if(node.errors) add(card,'small','Execution or transport errors · '+node.errors)
  }
}
function drawCpu(check) {
  const panel=get('cpu')
  panel.replaceChildren()
  panel.hidden=!check
  if (!check) return
  const head=add(panel,'div')
  head.className='row'
  add(head,'h2','CPU verification')
  add(head,'small',(check.commit?.slice(0,8)||'Unknown revision')+' · '+new Date(check.started*1000).toLocaleString())
  const row=add(panel,'div')
  row.className='row'
  check.workers.forEach((worker,i)=>{
    const card=add(row,'article')
    card.className=worker.status
    const name=worker.host==='local'?'Controller':'Azure VM'
    add(card,'b',name+' · '+worker.status+(worker.fallback?' · local fallback':''))
    const elapsed=worker.status==='running'?Math.max(0,data.at-check.started):worker.seconds
    const totals=worker.tests?number(worker.tests)+' tests · '+number(worker.skipped)+' skipped':''
    add(card,'div','Shard '+(i+1)+' of '+check.workers.length+(elapsed!=null?' · '+duration(elapsed):'')+(totals?' · '+totals:''))
  })
}
function draw() {
  if (!data) return
  const monitor=location.hash==='#atoms'
  get('desk').hidden=monitor
  get('atoms').hidden=!monitor
  get('page').textContent=monitor?'Atom monitor':'Control desk'
  drawCpu(data.cpu_check)
  drawPool(data.pool)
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
    if(!run.rounds?.length && !run.progressive) continue
    builds.push({key:req.issue+'/'+run.id,title:req.issue+' · '+clock(run.start),direct:run.progressive,
      status:run.outcome||run.phase,stages:[{goal:run.objective,status:run.outcome||run.phase,rounds:run.rounds}],
      calls:run.usage?.reduce((n,r)=>n+r.calls,0),tokens:run.usage?.reduce((n,r)=>n+r.tokens,0),
      missing:run.usage?.some(r=>r.missing)})
  }
  for(const el of [rail,focus,counts,select]) el.replaceChildren()
  for(const b of builds) add(select,'option',b.title+' · '+b.status).value=b.key
  get('progress').replaceChildren()
  const b=builds.find(row=>row.key===previous)||builds.find(row=>['planning','building','running'].includes(row.status))||builds[0]
  for(const id of ['signals','allocation']) get(id).replaceChildren()
  const g=data.infra.gpu, holder=data.infra.lease?.holder
  get('resource').textContent='Rig · '+(g?g.name+' · '+g.util+'% GPU · '+g.mem_used+' / '+g.mem_total+' MiB · '+g.temp+' °C':'GPU telemetry unavailable')+
     ' · Lease '+(holder?.name||'idle')+(holder?.idle?' (lent)':'')
  const study=data.study
  get('study').hidden=!study
  if(study)get('study').textContent='Local research · '+study.status+
    (study.started?' · '+study.inputs+' runs · '+study.calls+' calls · started '+clock(study.started):'')+
    (study.queued?' · next review queued':'')
  if(!b){get('graph').replaceChildren();add(focus,'p','No recorded builds in this window.');return}
  select.value=b.key
  if(b.direct){
    const labels={trying:'Pi attempt',submitted:'Pi proposal submitted',escalated:'Handed to planner'}
    add(get('signals'),'strong',labels[b.direct.status]+' · '+b.direct.commands+' shell call'+(b.direct.commands===1?'':'s')+' · '+b.direct.checks+' suite run'+(b.direct.checks===1?'':'s'))
  }
  if(b.parent)add(get('signals'),'strong','From '+b.parent)
  for(const [key,label] of [['holdout','Independent test'],['regression','Prior contract']]){
    if(typeof b[key]==='boolean')add(get('signals'),'strong',label+(b[key]?' passed':' failed'))
  }
  for(const [role,r] of Object.entries(b.roles||{})){
    const timing=r.timed?' · '+duration(r.seconds)+' across '+r.timed+' timed calls':''
    add(get('allocation'),'small',role+' · '+(r.models||[]).join(', ')+' · '+r.calls+' calls · '+
      number(r.tokens)+' tokens'+timing+(r.errors?' · '+r.errors+' errors':''))
  }
  const all=b.stages.flatMap(m=>m.rounds.flatMap(r=>r.steps))
  for(const a of all){
    const segment=add(get('progress'),'div')
    segment.className=a.status
    segment.title=a.id+' · '+a.status
  }
  const traces=all.flatMap(a=>a.traces||[])
  for(const [label,value] of [
      ['Accepted atoms',all.filter(a=>a.status==='accepted').length+' / '+all.length],
      ['Queue attempts',traces.length],['Queue tool calls',traces.reduce((n,a)=>n+a.tools.length,0)],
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
        if(a.overlap) add(button,'small','Pipeline · '+a.overlap+(a.launch_lead_s!=null?' · launched '+a.launch_lead_s+'s early':''))
        add(button,'small',a.status+' · '+a.traces.length+(a.traces.length===1?' attempt · ':' attempts · ')+number(a.generated+a.prompt)+' tokens')
        button.onclick=()=>{selectedAtom=id;drawMonitor();if(innerWidth<=740)focus.scrollIntoView({block:'start'})}
        const item={id,a,button,i,j,repair:round.repair_of}
        nodes.push(item)
        if(id===selectedAtom)chosen=item
      }
    })
  })
  chosen??=nodes.find(row=>row.a===active)
  drawGraph(nodes,chosen,b)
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
      const tag=add(chain,'span',tool.name+(tool.failed?' ×':''))
      if(tool.decision)add(tag,'small',[tool.runtime,tool.decision].filter(Boolean).join(' · '))
      if(tool.seconds!=null)add(tag,'small',tool.seconds.toFixed(2)+'s')
      tag.className=tool.failed?'fail':
        ['write','edit'].includes(tool.name)?'change':['python','check'].includes(tool.name)?'verify':''
    }
  }
  add(focus,'small','T = model turn · × = tool failure. GPU utilization and memory are rig-wide. Tool inputs and outputs are private.')
}
const openGoals=new Set()

function drawGraph(nodes,chosen,b){
  const graph=get('graph')
  const x=graph.scrollLeft,y=graph.scrollTop,same=graph.dataset.build===b.key
  graph.dataset.build=b.key
  graph.replaceChildren()
  if(!nodes.length){add(graph,'small','Waiting for the first planned atom.');return}
  const board=add(graph,'div'),ns='http://www.w3.org/2000/svg'
  const svg=document.createElementNS(ns,'svg')
  board.append(svg)
  const map=new Map(), latest=new Map(), slots=new Map()
  let offset=0,stage=-1,right=0,bottom=0
  for(const n of nodes){
    if(n.i!==stage){offset=right;stage=n.i;latest.clear()}
    const edges=(n.a.incoming||[]).map(id=>[map.get(id),false])
    for(const id of n.a.parents||[]){
      if(!edges.some(([p])=>p===latest.get(id)))edges.push([latest.get(id),false])
    }
    if(n.repair)edges.push([latest.get(n.repair),true])
    n.column=offset
    for(const [p] of edges)if(p)n.column=Math.max(n.column,p.column+1)
    right=Math.max(right,n.column+1)
    const lane=slots.get(n.column)||0
    slots.set(n.column,lane+1)
    n.x=12+242*n.column;n.y=12+96*lane
    bottom=Math.max(bottom,n.y+88)
    for(const [p,repair] of edges){
      if(!p)continue
      const path=document.createElementNS(ns,'path'),start=p.x+190,end=n.x,mid=(start+end)/2
      path.setAttribute('d','M'+start+' '+(p.y+38)+' C'+mid+' '+(p.y+38)+' '+mid+' '+(n.y+38)+' '+end+' '+(n.y+38))
      path.setAttribute('stroke',repair?'#b65026':'#247a71')
      path.setAttribute('stroke-width',p===chosen||n===chosen?'3':'1.5')
      path.setAttribute('fill','none')
      if(repair)path.setAttribute('stroke-dasharray','5 4')
      svg.append(path)
    }
    const card=add(board,'button')
    card.style.left=n.x+'px';card.style.top=n.y+'px'
    card.className=n.a.status
    card.setAttribute('aria-pressed',String(n===chosen))
    card.title=n.a.id+' · '+n.a.status
    add(card,'small','M'+(n.i+1)+' · '+(n.j?'Repair '+n.j:'Initial')+' · '+n.a.status)
    add(card,'b',n.a.id)
    add(card,'small',n.a.traces.length+(n.a.traces.length===1?' attempt · ':' attempts · ')+number(n.a.prompt+n.a.generated)+' tokens')
    card.onclick=()=>n.button.click()
    map.set(n.a.ref,n);latest.set(n.a.id,n)
  }
  board.style.width=(right*242-28)+'px';board.style.height=bottom+'px'
  svg.setAttribute('width','100%');svg.setAttribute('height','100%')
  if(same){graph.scrollLeft=x;graph.scrollTop=y}
  if(chosen&&!selectedAtom&&graph.dataset.follow!==chosen.id){
    graph.dataset.follow=chosen.id
    graph.scrollLeft=chosen.x-graph.clientWidth+214
    graph.scrollTop=chosen.y-12
  }
  const fails=nodes.filter(n=>n.a.status==='exhausted').length
  const tools=nodes.flatMap(n=>n.a.traces.flatMap(t=>t.tools))
  const blocked=tools.filter(t=>t.name==='request_context'&&!t.failed).length
  const failures=tools.filter(t=>t.failed).length
  if(fails)add(get('signals'),'small',fails+(fails===1?' exhausted atom':' exhausted atoms'))
  if(blocked)add(get('signals'),'small',blocked+' context requests')
  if(failures)add(get('signals'),'small',failures+' tool failures')
}
