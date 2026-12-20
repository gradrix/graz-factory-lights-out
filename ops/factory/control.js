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
function appActions(card,name,app,previous) {
  if(!['private','public','preview'].includes(app.visibility) || !/^[a-z][a-z0-9-]{0,28}[a-z0-9]$/.test(name) || !Number.isSafeInteger(app.revision))return
  const panel=add(card,'details')
  panel.id='actions-'+name
  add(panel,'summary','Manage application')
  add(panel,'p','Choose a command to run on the owner terminal. Public changes and deletion require separate confirmation in Hermes.')
  const select=add(panel,'select')
  select.setAttribute('aria-label','Action for '+name)
  const actions=['status']
  if(app.state==='active'){
    actions.push('test')
    if(app.visibility!=='preview'){
      actions.push('update','suspend')
      if(app.canRollback)actions.push('rollback')
    }
    actions.push('archive')
  }else if(app.state==='suspended')actions.push('resume')
  else if(app.state==='archived'){
    if(app.visibility!=='preview')actions.push('restore')
    actions.push('delete')
  }
  for(const action of actions)add(select,'option',action)
  if(previous?.revision===String(app.revision)){
    panel.open=true
    if(actions.includes(previous.action))select.value=previous.action
  }
  panel.dataset.revision=app.revision
  const note=add(panel,'p')
  const command=add(panel,'code')
  const copy=add(panel,'button','Copy command')
  select.onchange=()=>{
    const action=select.value
    const revision=['test','status'].includes(action)?'':' --revision '+app.revision
    const update=action==='update'?' --artifact ARTIFACT --visibility '+app.visibility:''
    command.textContent='factory-app '+action+' '+name+revision+update
    note.textContent=action==='delete'?'Permanent deletion includes the managed source repository.':
      action==='update'?'Ask Hermes to stage the change with app_update and replace ARTIFACT with its ID.':
      'Hermes tool · app_'+action+' '+name
    copy.textContent='Copy command'
  }
  select.onchange()
  copy.onclick=async()=>{
    try{await navigator.clipboard.writeText(command.textContent);copy.textContent='Copied'}
    catch{copy.textContent='Select and copy the command above'}
  }
}
function handoff() {
  const link=get('open')
  link.hidden=!data?.inventory.some(a=>a.repo===target.value)
  if (!link.hidden) link.href=forge+target.value+'/issues/new?template=ask.yaml'
  else link.removeAttribute('href')
}
target.oninput=target.onchange=handoff
get('copy').onclick=async () => {
  const draft=get('draft').value.trim()
  const feedback=get('feedback')
  if (!draft) {feedback.textContent='Describe the request first.';return}
  if(get('open').hidden){feedback.textContent='Select a listed repository first.';return}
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
function validPR(url){
  return typeof url==='string' && url.startsWith(forge) && /^[\w.-]+\/[\w.-]+\/pulls\/\d+$/.test(url.slice(forge.length))
}
function draw() {
  if (!data) return
  drawCpu(data.cpu_check)
  drawPool(data.pool)
  drawMonitor()
  const experimental=get('experiments').checked
  const apps=data.inventory.filter(a=>a.experiment===experimental)
  const catalog=get('repositories')
  catalog.replaceChildren()
  for(const app of data.inventory)if(app.managed?.visibility!=="preview")add(catalog,'option',app.repo).value=app.repo
  const inventory=get('inventory'), requests=get('requests')
  const expanded=new Set([...document.querySelectorAll('details[open]')].map(d=>d.id))
  const choices=new Map([...inventory.querySelectorAll('details[open][data-revision]')].map(panel=>
    [panel.id,{revision:panel.dataset.revision,action:panel.querySelector('select').value}]))
  inventory.replaceChildren()
  requests.replaceChildren()
  for (const app of apps) {
    if(!app.repo.toLowerCase().includes(get('appSearch').value.toLowerCase()))continue
    const card=add(inventory,'article')
    const managed=app.managed
    if(managed){
      const preview=managed.visibility==='preview'
      const name=app.repo.split('/')[1]
      add(add(card,'h3'),preview?'span':'a',preview?name:app.repo,preview?undefined:forge+app.repo)
      add(card,'strong',managed.visibility+' · '+managed.state)
      const stale=Date.now()/1000-(managed.checked||0)>600
      add(card,'p',stale?'Health check stale':managed.health||'Health unknown')
      if(managed.url)add(card,'a','Open application ↗',managed.url)
      if(managed.expires)add(card,'p','Preview expiry '+new Date(managed.expires*1000).toLocaleString())
      add(card,'p','Version '+managed.version+' · '+managed.storage)
      add(card,'small',managed.resources||'Resource usage unavailable')
      const details=add(card,'details')
      details.id=app.repo
      details.open=expanded.has(details.id)
      add(details,'summary','Release history')
      for(const row of managed.events)add(details,'p',[row.at,row.action,row.version,row.visibility].join(' · '))
      appActions(card,name,managed,choices.get('actions-'+name))
      continue
    }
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
  if (!inventory.children.length) inventory.textContent='No repositories reported in this view.'
  handoff()
  for (const req of data.requests) {
    const [repo,id]=req.issue.split('#')
    if (repo.split('/')[1]?.startsWith('u29-eval-')!==get('evalRequests').checked) continue
    if(!(req.issue+' '+req.title).toLowerCase().includes(get('requestSearch').value.toLowerCase()))continue
    const card=add(requests,'article'), run=req.runs[0]
    add(card,'small',req.issue+' · ')
    add(card,'strong',run?.stale?'No recent activity':run?.deploy?.phase || run?.outcome || run?.phase || 'Thread')
    if (run?.workers?.length) add(card,'small',' · '+run.workers.join(', '))
    add(card,'h3',req.title)
    add(add(card,'p'),'a','Conversation →',conversationLink(req.issue))
    if(run?.final?.summary)add(card,'p',run.final.summary)
    if(validPR(run?.pr))
      add(add(card,'p'),'a','View pull request ↗',run.pr)
    if(run)
      add(card,'button','Inspect build').onclick=()=>inspectBuild(req.issue+'/'+run.id)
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
  if (!requests.children.length) requests.textContent='No matching requests in the recent activity window.'
  get('status').textContent='Updated '+new Date(data.at*1000).toLocaleTimeString()
}
get('experiments').onchange=draw
get('evalRequests').onchange=draw
get('requestSearch').oninput=get('appSearch').oninput=draw
async function refresh() {
  try {
    const response=await fetch('/api.json',{cache:'no-store'})
    if (!response.ok) throw Error()
    data=await response.json()
    draw()
    document.body.classList.remove('offline')
  } catch {document.body.classList.add('offline');get('status').textContent='Refresh failed · data may be stale'}
}
const number = n => n==null ? '—' : n.toLocaleString()
const duration = s => s==null ? '—' : s<60 ? Math.round(s)+'s' : Math.floor(s/60)+'m '+Math.floor(s%60)+'s'
const clock = t => t ? new Date(t*1000).toLocaleTimeString() : '—'
const titles={conversation:'Conversation',home:'Work now',work:'Work',atoms:'Build history',build:'Build details',apps:'Applications',ask:'New request',research:'Research'}
const filters=['All','Active','Needs attention','Successful','Trials']
let view,params,selectedAtom,pinned,historyLink='#atoms'
function navigate(){
  let [route,query]=location.hash.slice(1).split('?')
  if(route==='requests')route='work'
  view=Object.hasOwn(titles,route)?route:'home'
  params=new URLSearchParams(query)
  pinned=params.get('id')
  selectedAtom=params.get('atom')
  const work=['conversation','work','ask','atoms','build'].includes(view)
  for(const section of document.querySelectorAll('[data-view]'))section.hidden=section.dataset.view!==view
  get('workTabs').hidden=!work
  for(const a of document.querySelectorAll('nav a,.tabs a')){
    const current=a.closest('nav')?(work?'work':view):(view==='build'?'atoms':view)
    if(a.hash==='#'+current)a.setAttribute('aria-current','page')
    else a.removeAttribute('aria-current')
  }
  get('page').textContent=titles[view]
  document.title=titles[view]+' · Factory'
  get('newRequest').hidden=view==='ask'
  if(view==='atoms'){
    get('search').value=params.get('q')||''
    historyLink=location.hash
  }
  credentials()
  openThread()
  get('back').href=historyLink
  draw()
  window.scrollTo(0,0)
}
window.addEventListener('hashchange',navigate)
function buildLink(key,atom){
  return '#build?'+new URLSearchParams(atom?{id:key,atom}:{id:key})
}
function inspectBuild(key,atom){location.hash=buildLink(key,atom)}
function updateHistory(filter,page){
  params=new URLSearchParams()
  if(filter!=='All')params.set('filter',filter)
  if(get('search').value)params.set('q',get('search').value)
  if(page>1)params.set('page',page)
  historyLink='#atoms'+(params.size?'?'+params:'')
  history.replaceState(null,'',historyLink)
  if(data)drawMonitor()
}
get('search').oninput=()=>updateHistory(params.get('filter')||'All',1)
get('clear').onclick=()=>{get('search').value='';updateHistory('All',1);get('search').focus()}
const stepsOf=b=>b.stages.flatMap(s=>s.rounds.flatMap(r=>r.steps))
function row(container,b,query=''){
  const steps=stepsOf(b)
  const match=query && steps.find(s=>s.id.toLowerCase().includes(query))
  const item=add(container,'a','',buildLink(b.key,match?.key))
  item.className='run '+(b.live?'live':b.problem?'problem':'')
  const heading=add(item,'div')
  add(heading,'b',b.goal||b.title)
  const date=new Date(b.updated*1000).toLocaleString(undefined,{dateStyle:'medium',timeStyle:'short'})
  const meta=[b.goal?b.title:'Experiment',date,steps.length?steps.filter(s=>s.status==='accepted').length+'/'+steps.length+' atoms':'No atoms recorded']
  if(b.calls)meta.push(number(b.tokens)+' tokens'+(b.missing?' (partial)':''))
  if(match)meta.push(match.id)
  add(heading,'small',meta.join(' · '))
  add(item,'strong',b.label+' →')
}
function historyRows(builds){
  const q=get('search').value.trim().toLowerCase()
  const filter=filters.includes(params.get('filter'))?params.get('filter'):'All'
  const matches=builds.filter(b=>!q || [b.title,b.key,b.goal,b.label,...stepsOf(b).map(a=>a.id)].join(' ').toLowerCase().includes(q))
  const groups=[matches,matches.filter(b=>b.live),matches.filter(b=>b.problem),matches.filter(b=>b.success),matches.filter(b=>b.trial)]
  const selected=groups[filters.indexOf(filter)]
  const pages=Math.max(1,Math.ceil(selected.length/8))
  const page=Math.min(pages,Math.max(1,parseInt(params.get('page'),10)||1))
  const offset=(page-1)*8
  const list=get('list'), bar=get('filters'), pager=get('pager')
  for(const node of [list,bar,pager])node.replaceChildren()
  filters.forEach((name,i)=>{
    const button=add(bar,'button',name+' · '+groups[i].length)
    button.setAttribute('aria-pressed',String(name===filter))
    button.onclick=()=>updateHistory(name,1)
  })
  get('range').textContent=selected.length?(offset+1)+'–'+Math.min(offset+8,selected.length)+' of '+selected.length+' builds':'No matching builds'
  for(const b of selected.slice(offset,offset+8))row(list,b,q)
  if(!selected.length)add(list,'article',filter==='Active'?'No active builds match this view. See Home for waiting jobs.':'Try a different search or clear the filters.')
  if(pages>1){
    const prev=add(pager,'button','← Previous')
    add(pager,'small','Page '+page+' of '+pages)
    const next=add(pager,'button','Next →')
    prev.disabled=page===1
    next.disabled=page===pages
    for(const [button,n] of [[prev,page-1],[next,page+1]])button.onclick=()=>{updateHistory(filter,n);window.scrollTo(0,0)}
  }
}
function drawWork(builds){
  const live=builds.filter(b=>b.live), current=get('current'), queue=get('queue'), alerts=get('alerts')
  for(const node of [current,queue,alerts])node.replaceChildren()
  const report=get('outcomes'), o=data.outcomes
  report.replaceChildren()
  if(o){
    add(report,'h3',o.verified+' of '+o.intents+' requests reached a verified pull request')
    add(report,'p',o.first_verified+' on the first observed attempt · '+o.deployed+' recorded live · '+o.rollbacks+' rollbacks')
    add(report,'p',o.runs+' runs · '+o.interrupted+' without recent progress · '+o.resumes+' automatic resumes · '+o.interventions+' logged interventions')
    if(o.mean_to_verified_s!=null)add(report,'p','Mean time to verified PR · '+duration(o.mean_to_verified_s))
    if(o.tokens_per_verified!=null)add(report,'p',number(o.tokens_per_verified)+' tokens per verified request')
    add(report,'p',number(o.tokens)+' recorded tokens · '+o.missing_cost+' runs with incomplete costs')
    add(report,'p','Recorded steps · '+duration(o.wait_s)+' GPU wait · '+duration(o.model_s)+' inference · '+duration(o.check_s)+' checks')
    add(report,'small','Grouped by issue, request text and base commit. Unmatched runs · '+o.unmatched+'. Deployment history does not confirm current health.')
  }
  const lease=data.infra.lease, holder=lease?.holder, waiting=lease?.waiting||[]
  const jobs=waiting.filter(j=>j.name?.startsWith('factory:'))
  const active=live.filter(b=>!b.gpu?.waiting).flatMap(b=>b.stages.flatMap((s,i)=>s.rounds.flatMap(r=>
    r.steps.filter(a=>a.status==='running').map(a=>({b,a,key:[b.key,i,r.name,a.id].join('/')})))))
  add(current,'small','FACTORY  /  '+live.length+' active build'+(live.length===1?'':'s'))
  add(current,'h2',active.length?active.length+' running atom'+(active.length===1?'':'s'):'No running atoms detected')
  for(const {b,a,key} of active){
    const trace=a.traces.at(-1)
    const phase=trace?.pending?'Model response pending':trace?.worked?'Verifying':trace?.tools.at(-1)?.name||'Starting'
    const button=add(current,'button',(b.goal||b.title)+'  /  '+a.id+'  ↗')
    add(button,'div',phase+' · '+a.turns+' turns · '+duration(data.at-a.start)+' elapsed')
    button.onclick=()=>inspectBuild(b.key,key)
  }
  for(const b of live.filter(b=>!active.some(x=>x.b===b))){
    const phase=b.gpu?.waiting?b.label:b.direct?.status==='trying'?'Pi working · '+b.direct.commands+' shell calls':b.role||b.status
    add(current,'button',(b.goal||b.title)+' · '+phase+' ↗').onclick=()=>inspectBuild(b.key)
  }
  if(!live.length)add(current,'p',jobs.length?'Factory is waiting for GPU time.':
    holder?.name?.startsWith('factory:')?'Factory holds the GPU. No active step reported yet.':'No active build reported.')
  if(active.length)add(current,'small','Each atom is one testable change. Select it to see checks, tools and retries.')
  if(['reviewing','prototyping'].includes(data.study?.status))add(current,'small','Research · '+data.study.status)
  add(queue,'small','GPU  /  '+(data.infra.gpu?data.infra.gpu.util+'% utilization':'telemetry unavailable'))
  add(queue,'h2',holder?(holder.idle?'Lending · ':'Assigned · ')+holder.name:lease?'Unassigned':'Scheduler unavailable')
  add(queue,'small',waiting.length?'Waiting for GPU':'No waiters reported')
  for(const job of waiting)add(queue,'p',job.name+' · '+job.cls)
  add(queue,'a','Scheduler details','/gpu')
  for(const req of data.requests){
    const run=req.runs[0]
    if(run?.stale)add(alerts,'a',req.issue+' · No recent activity since '+new Date(run.updated*1000).toLocaleString()+' · Review issue ↗',req.link)
  }
}
function drawMonitor(){
  const rail=get('rail'), focus=get('focus'), counts=get('counts')
  const builds=(data.projects||[]).map(p=>({...p,key:'project/'+p.name,title:'Trial · '+p.name,
    live:p.active}))
  for(const req of data.requests) for(const run of req.runs){
    builds.push({key:req.issue+'/'+run.id,title:req.issue,goal:req.title,run,stale:run.stale,direct:run.progressive,
      live:run.active,gpu:run.gpu,lifecycle:run.lifecycle,next_action:run.next_action,updated:run.updated,finished:run.finished,
      status:run.outcome||run.phase,stages:[{goal:run.objective,status:run.outcome||run.phase,rounds:run.rounds}],
      calls:run.usage?.reduce((n,r)=>n+r.calls,0),tokens:run.usage?.reduce((n,r)=>n+r.tokens,0),
      missing:run.usage?.some(r=>r.missing)})
  }
  builds.sort((a,b)=>Number(b.live)-Number(a.live)||b.updated-a.updated)
  for(const b of builds){
    b.trial=b.key.startsWith('project/')
    b.status=b.lifecycle||b.status
    b.problem=b.stale||['deploy_failed','rolled_back','reconciling','failed','failed_holdout','rejected','stopped','error','exhausted'].includes(b.status)
    b.success=['verified','delivered','accepted','deployed'].includes(b.status)
    b.label=b.live && b.gpu?.waiting?'Waiting for GPU'+(b.gpu.seconds==null?'':' · '+duration(b.gpu.seconds)):
      b.live && b.gpu?.lending?'Lending GPU':String(b.status||'Unknown').replaceAll('_',' ')
    b.stages.forEach((s,i)=>s.rounds.forEach(r=>r.steps.forEach(a=>{a.key=[b.key,i,r.name,a.id].join('/')})))
  }
  if(view==='home'){
    drawWork(builds)
    get('recent').replaceChildren()
    const past=builds.filter(b=>!b.live).slice(0,4)
    for(const b of past)row(get('recent'),b)
    if(!past.length)add(get('recent'),'small','No recent builds.')
    return
  }
  if(view==='atoms')return historyRows(builds)
  if(view==='research'){
    get('trials').replaceChildren()
    const trials=builds.filter(b=>b.trial).slice(0,5)
    for(const b of trials)row(get('trials'),b)
    if(!trials.length)add(get('trials'),'small','No recorded trials.')
    const lease=data.infra.lease
    const active=lease?.holder?.name
    const queued=(lease?.waiting||[]).filter(j=>j.name?.startsWith('skills:'))
    get('skills').textContent=(active?.startsWith('skills:')?'GPU assigned to '+active.slice(7):'No skill run holding the GPU')+
      (queued.length?' · Waiting for GPU · '+queued.map(j=>j.name.slice(7)).join(', '):'')
    const trial=data.portfolio
    get('portfolio').hidden=!trial
    if(trial)get('portfolio').textContent=`Factory vs solo Pi · ${trial.completed}/${trial.planned} runs finished. Verified by both ${trial.both} · Factory only ${trial.factory_only} · Pi only ${trial.solo_only} · neither ${trial.neither} · waiting for peer ${trial.incomplete}.`
    const study=data.study
    get('study').textContent=study?'Local study · '+study.status+' · '+study.calls+' calls'+(study.queued?' · queued':''):'No study reported.'
    return
  }
  if(view!=='build')return
  const b=builds.find(row=>row.key===pinned)
  get('detail').hidden=!b
  get('buildTitle').textContent=b?(b.goal||b.title)+' · '+b.label:'Build unavailable in the current history window'
  if(!b)return
  const result=get('result')
  result.replaceChildren()
  if(b.live && b.gpu?.waiting){
    const card=add(result,'article')
    add(card,'strong',b.status+' · '+(b.calls||0)+' model calls')
    add(card,'p',b.gpu.holder?'GPU assigned to '+b.gpu.holder+'. This build is waiting for inference.':'Waiting for the scheduler to assign the GPU.')
    add(card,'a','View GPU queue →','/gpu')
  }
  if(b.next_action && !b.gpu?.waiting)add(result,'p',b.next_action)
  if(b.run){
    const card=add(result,'article')
    add(card,'small',b.title+' · '+new Date(b.run.start*1000).toLocaleString())
    add(card,'p',b.run.final?.summary||b.run.error||b.run.objective||'No review recorded.')
    add(add(card,'p'),'a','Conversation →',conversationLink(b.title))
    if(validPR(b.run.pr))add(card,'a','View pull request ↗',b.run.pr)
    if(/^[\w.-]+\/[\w.-]+#\d+$/.test(b.title))add(add(card,'div'),'a','Open request ↗',forge+b.title.replace('#','/issues/'))
  }
  for(const el of [rail,focus,counts,get('progress')])el.replaceChildren()
  for(const id of ['signals','allocation']) get(id).replaceChildren()
  const g=data.infra.gpu, holder=data.infra.lease?.holder
  get('resource').textContent='Rig · '+(g?g.name+' · '+g.util+'% GPU · '+g.mem_used+' / '+g.mem_total+' MiB · '+g.temp+' °C':'GPU telemetry unavailable')+
     ' · Lease '+(holder?.name||'idle')+(holder?.idle?' (lent)':'')
  add(get('signals'),'strong',b.title+' · '+new Date(b.updated*1000).toLocaleString())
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
     (b.stale?' · No recent update':''))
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
        button.onclick=()=>{selectedAtom=id;history.replaceState(null,'',buildLink(b.key,id));drawMonitor();if(innerWidth<=740)focus.scrollIntoView({block:'start'})}
        const item={id,a,button,i,j,repair:round.repair_of}
        nodes.push(item)
        if(id===selectedAtom)chosen=item
      }
    })
  })
  chosen??=nodes.find(row=>row.a===active)
  drawGraph(nodes,chosen,b)
  if(!chosen){add(focus,'p','No atoms recorded for this build yet.');return}
  for(const n of nodes)n.button.setAttribute('aria-pressed',String(n===chosen))
  const a=chosen.a
  add(focus,'small','ATOM  /  '+a.status+' · '+clock(a.start)+' → '+(a.end?clock(a.end):a.status==='running'?'in progress':'—'))
  add(focus,'h2',a.id)
  add(focus,'p',a.objective+(a.objective_cut?'…':''))
  add(focus,'small',a.writes+' writable · '+a.reads+' additional inputs'+(a.parents?.length?' · From '+a.parents.join(', '):''))
  if(selectedAtom){const follow=add(focus,'button','Follow current atom');follow.onclick=()=>{selectedAtom=null;history.replaceState(null,'',buildLink(b.key));drawMonitor()}}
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

let issueToken='', thread='', threadData, version=0, pending, sending=false
const drafts=new Map()
const conversationLink=issue=>'#conversation?'+new URLSearchParams({issue})
function credentials(){
  get('connect').hidden=!['ask','conversation'].includes(view)
  get('connection').textContent=issueToken?'Forgejo · token loaded for this tab':'Connect Forgejo to send messages'
  get('forget').hidden=!issueToken
  get('connect').open=!issueToken && view==='conversation'
}
get('attach').onclick=()=>{
  const value=get('credential').value.trim()
  if(!/^[a-zA-Z0-9_-]{32,128}$/.test(value)){get('authStatus').textContent='Check your token format.';return}
  issueToken=value
  get('credential').value=''
  get('authStatus').textContent=''
  credentials()
  if(view==='conversation')openThread()
}
get('forget').onclick=()=>{
  issueToken=''
  get('credential').value=''
  drafts.clear()
  get('reply').value=''
  credentials()
  openThread()
}
async function chat(payload){
  const res=await fetch('/conversation',{method:'POST',cache:'no-store',redirect:'error',
    headers:{'Content-Type':'application/json',Authorization:'Bearer '+issueToken},body:JSON.stringify(payload)})
  const result=await res.json()
  if(!res.ok)throw Error(result.error||'Check Forgejo before retrying.')
  return result
}
function openThread(){
  version++
  threadData=null
  thread=''
  get('composer').hidden=true
  get('messages').replaceChildren()
  get('subject').textContent=get('threadState').textContent=get('chatStatus').textContent=''
  if(view!=='conversation')return
  const id=params.get('issue')||''
  const valid=/^[\w.-]+\/[\w.-]+#[1-9]\d*$/.test(id)
  get('threadLink').hidden=!valid
  if(!valid){get('chatStatus').textContent='Invalid request link.';return}
  thread=id
  get('reply').value=drafts.get(id)?.body||''
  get('threadLink').href=forge+id.replace('#','/issues/')
  get('subject').textContent=id
  if(issueToken)syncThread()
  else get('chatStatus').textContent='Connect to load this conversation or open it in Forgejo.'
}
function replyState(){
  const draft=drafts.get(thread)
  const changed=draft && (draft.updated!==threadData.updated ||
    JSON.stringify(draft.messages)!==JSON.stringify(threadData.messages))
  get('reviewChange').hidden=!changed || threadData.partial || !threadData.writable
  get('replyButton').disabled=!!(changed || threadData.partial || !threadData.writable)
  get('chatStatus').textContent=threadData.partial?'History incomplete. Read and reply in Forgejo.':
    !threadData.writable?'Read only. Manage this request in Forgejo.':
    changed?'The conversation changed while you were writing. Review the latest messages before replying.':''
}
function saveDraft(reviewed){
  if(!threadData)return
  const body=get('reply').value
  const basis=reviewed?threadData:drafts.get(thread)||threadData
  if(body.trim())drafts.set(thread,{body,updated:basis.updated,messages:basis.messages})
  else drafts.delete(thread)
  replyState()
}
get('reply').oninput=()=>saveDraft(false)
get('reviewChange').onclick=()=>saveDraft(true)
function address(){
  const [repo,id]=thread.split('#')
  return {repo,number:Number(id)}
}
async function syncThread(){
  if(!thread||!issueToken||sending)return
  const ticket=++version
  try{
    const result=await chat({...address(),action:'read'})
    if(ticket!==version)return
    const box=get('messages')
    const follow=!threadData || box.scrollHeight-box.scrollTop-box.clientHeight<60
    if(!threadData || JSON.stringify(threadData.messages)!==JSON.stringify(result.messages)){
      const previous=box.scrollTop
      box.replaceChildren()
      for(const post of result.messages){
        const bot=post.author==='factory'
        const item=add(box,'article')
        item.className='bubble '+(bot?'factory':'owner')
        add(item,'small',post.author+' · '+new Date(post.at).toLocaleString())
        add(item,'p',post.body.replace(/^<!-- gflo:[a-z]+ -->\s*/, '')).className='message'
      }
      box.scrollTop=follow?box.scrollHeight:previous
    }
    threadData=result
    get('subject').textContent=result.title
    get('threadState').textContent=thread+' · '+result.state+' · Synced '+new Date().toLocaleTimeString()
    get('composer').hidden=!result.writable
    replyState()
  }catch(e){if(ticket===version)get('chatStatus').textContent=e.message}
}
get('sync').onclick=syncThread
function review(payload,title,body){
  if(!issueToken){get('connect').open=true;get('credential').focus();return}
  pending=payload
  get('preview').textContent=body
  get('confirmTitle').textContent=title
  get('confirm').showModal()
}
get('create').onclick=()=>{
  const title=get('subjectInput').value.trim(), draft=get('draft').value.trim(), index=get('kind').selectedIndex
  if(!title||!draft||get('open').hidden){get('sendStatus').textContent='Select a listed repository and enter a title and request.';return}
  const body=(index===3?'Prepare a reviewed revert. Verify before deployment. ':'')+draft+
    (index===1?'':'\n\n'+get('access').value+'. Do not expose publicly without separate approval.')
  const kind=['change','question','project','change'][index]
  review({action:'create',repo:target.value,title,body,kind},'New '+kind+' · '+target.value,title+'\n\n'+body)
}
get('replyButton').onclick=()=>{
  const body=get('reply').value.trim()
  const draft=drafts.get(thread)
  if(body && draft && threadData?.writable && !get('replyButton').disabled)
    review({...address(),action:'reply',updated:draft.updated,body},'Reply to '+thread,body)
}
get('cancel').onclick=()=>get('confirm').close()
get('commit').onclick=()=>submitReview(false)
get('checkDelivery').onclick=()=>submitReview(true)
async function submitReview(checkOnly){
  if(sending||!pending)return
  const payload=pending
  pending=null
  sending=true
  version++
  get('commit').disabled=get('checkDelivery').disabled=get('cancel').disabled=true
  const creating=payload.action==='create'
  const note=get(creating?'sendStatus':'chatStatus')
  try{
    // Retain only the random receipt ID under a digest, never the draft or bearer token.
    const {updated,...intent}=payload
    const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(JSON.stringify(intent)))
    const key='factory:pending:'+Array.from(new Uint8Array(bytes)).join('-')
    payload.operation=localStorage.getItem(key)||crypto.randomUUID().replaceAll('-','')
    if(!checkOnly)localStorage.setItem(key,payload.operation)
    const result=await chat(checkOnly?{...payload,action:'check_'+payload.action}:payload)
    localStorage.removeItem(key)
    const issue=payload.repo+'#'+result.number
    note.textContent=''
    if(result.recovered)alert('Found the existing submission in '+issue+'. No second message was sent.')
    if(creating){
      get('draft').value=get('subjectInput').value=''
      if(result.routed===false)alert('Issue created, but Factory labels are missing. Check Forgejo before resubmitting.')
      location.hash=conversationLink(issue)
    }else{
      drafts.delete(issue)
      if(issue===thread)get('reply').value=''
    }
  }catch(error){note.textContent=error.message+' Review the same message and choose Check delivery to look it up without sending.'}
  finally{
    sending=false
    get('confirm').close()
    get('commit').disabled=get('checkDelivery').disabled=get('cancel').disabled=false
  }
  if(!creating&&!note.textContent)syncThread()
}
get('confirm').oncancel=e=>{if(sending)e.preventDefault()}
setInterval(()=>{if(!document.hidden && view==='conversation' && !get('confirm').open)syncThread()},20000)

navigate()
refresh()
setInterval(refresh,15000)

get('askHermes').onclick=()=>{get('hermes').showModal();get('question').focus()}
get('dismiss').onclick=()=>get('hermes').close()
for(const button of get('suggest').children) button.onclick=()=>{
  get('question').value=button.textContent
  get('question').focus()
}
get('inquiry').onsubmit=async event=>{
  event.preventDefault()
  const question=get('question').value.trim(), reply=get('reply'), source=get('source')
  if(!question || get('sendQuestion').disabled)return
  const inputs=[get('question'),get('sendQuestion'),...get('suggest').children]
  inputs.forEach(node=>node.disabled=true)
  source.textContent=''
  reply.textContent='Requesting a GPU turn and running local Qwen4…'
  const start=Date.now()
  const timer=setInterval(()=>reply.textContent='Waiting for the local reply · '+Math.floor((Date.now()-start)/1000)+'s · GPU queue or inference',1000)
  try {
    const response=await fetch('/hermes',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({question}),signal:AbortSignal.timeout(110000)})
    const result=await response.json()
    reply.textContent=response.ok?result.answer:result.error
    if(response.ok)source.textContent='Snapshot '+new Date(result.at*1000).toLocaleTimeString()+
      ' · Active requests '+result.facts.active_requests+' · GPU waiters '+(result.facts.gpu_waiters??'unknown')
  }catch{
    reply.textContent='Could not reach Hermes. Check the dashboard connection and GPU queue.'
  }finally{
    clearInterval(timer)
    inputs.forEach(node=>node.disabled=false)
  }
}
