if(location.protocol==="file:")document.querySelector("#back").hidden=true
const studies=JSON.parse(document.querySelector("#data").textContent)
if(!studies.length)throw Error("Missing studies")
const total=f=>studies.reduce((n,s)=>n+f(s),0)
const fmt=n=>n==null?'—':n.toLocaleString('en-US',{maximumFractionDigits:1})
const pct=n=>n==null?'—':fmt(n*100)+'%'
const pp=n=>n==null?'—':(n>0?'+':'')+fmt(n*100)+' pp'
function add(parent,tag,text,cls=''){
 const e=document.createElement(tag);e.className=cls;e.textContent=text;parent.append(e);return e
}
document.querySelector('#coverage').textContent=total(s=>s.rows.length)+' recorded attempts across '+studies.length+' studies. Historical snapshot · No routing changes. Safety and statistical power remain unverified.'
function show(){
 const [id,arm,mode,focus]=location.hash.slice(1).split(':')
 const s=studies.find(x=>x.manifest===id)||studies[0]
 const c=s.contrasts.find(x=>x.candidate===arm)||s.contrasts[0]
 const url=(m='',k='')=>'#'+[s.manifest,c.candidate,m,k].join(':')
 const nav=document.querySelector('#studies'),main=document.querySelector('#main')
 nav.replaceChildren();main.replaceChildren()
 for(const study of studies){
  const a=add(nav,'a',study.name);a.href='#'+study.manifest
  if(s===study)a.setAttribute('aria-current','page')
 }
 const top=add(main,'div','','line')
 add(top,'h2',s.name)
 if(s.contrasts.length>1){
  const select=add(top,'select','');select.setAttribute('aria-label','Candidate')
  for(const x of s.contrasts)select.add(new Option(x.candidate,x.candidate,false,c===x))
  select.onchange=()=>location.hash=s.manifest+':'+select.value
 }
 add(main,'small','Snapshot collected '+s.captured)
 const info=add(main,'section','')
 add(info,'b',c.critical?'Blocked by a critical incident':c.missing||c.invalid?'Incomplete · no decision':c.verdict==='diagnostic'?'Identical configuration · variability check':'Exploratory · no qualification',c.critical||c.missing?'bad':'good')
 add(info,'p',c.pairs+' / '+c.planned+' valid pairs · '+c.missing+' missing · '+c.invalid+' invalid · '+c.families+(c.families===1?' observed family':' observed families'))
 const clock=s.clock==='request'?' request s':' active s'
 const cards=add(info,'div','','grid')
 for(const a of [c.baseline,c.candidate]){
  const block=add(cards,'div',''),r=c.arms[a],rows=s.rows.filter(x=>x.arm===a)
  add(block,'small',a);add(block,'div',r.accepted+' / '+r.valid+' passed').style.fontWeight='bold'
  add(block,'div',fmt(r.seconds)+clock)
  add(block,'div',fmt(rows.reduce((n,x)=>n+x.tokens,0))+' tokens')
  add(block,'small',fmt(r.seconds_per_success)+' s per success')
  const valid=rows.filter(x=>x.valid)
  if(valid.length&&valid.every(x=>x.secondary))add(block,'div',valid.filter(x=>x.secondary==='pass').length+' / '+valid.length+' after unpacking')
  if(valid.length)add(block,'div','Mean grade '+pct(valid.reduce((n,x)=>n+x.score,0)/valid.length))
  if(valid.some(x=>x.read!=null))add(block,'small',valid.filter(x=>x.read).length+' recorded reads / '+valid.filter(x=>x.read!=null).length)
 }
 if(s.rows.some(r=>r.secondary))add(info,'p','The primary grade uses source exactly as returned. A separate replay removed a single outer Markdown fence where present. It used the same outputs and adds no attempts.','note')
 add(info,'p',c.wins+' candidate wins · '+c.losses+(c.losses===1?' loss':' losses')+' · '+c.ties+' ties on acceptance')
 add(info,'div','Pass change '+pp(c.delta)+' · Grade change '+pp(c.score_delta))
 if(c.families<2)add(info,'small','Too few independent families for an interval. Repeats measure variation on these inputs only.')
 else add(info,'small','Task-weighted. 95% family bootstrap range for grade '+pp(c.score_low)+' to '+pp(c.score_high)+'. Few families can give misleadingly narrow ranges. Missing pairs excluded. Costs include failures.')
 if(c.flip_rate!=null)add(info,'p','Pass disagreement '+pct(c.flip_rate)+'. Identical pass flags can conceal differences in partial credit.')
 const bar=add(main,'div','','line');add(bar,'h3','Paired attempts')
 const filter=add(bar,'select','');filter.setAttribute('aria-label','Filter pairs')
 for(const [k,v] of [['','All pairs'],['loss','Regressions'],['miss','Missing or invalid'],['grade','Grade changed']])filter.add(new Option(v,k,false,k===mode))
 filter.onchange=()=>location.hash=url(filter.value)
 let shown=0
 s.planned.forEach(([task,family,n],i)=>{
  const pair=[c.baseline,c.candidate].map(a=>s.rows.find(r=>r.task===task&&r.repeat===n&&r.arm===a))
  const [a,b]=pair,valid=a?.valid&&b?.valid
  if(mode==='miss'&&valid||mode==='loss'&&!(valid&&a.passed&&!b.passed)||mode==='grade'&&!(valid&&a.score!==b.score))return
  shown++
  const d=add(main,'details','');d.open=focus===String(i)
  const title=add(d,'summary',task+' · Run '+(n+1)+' · '+(valid?a.status+' → '+b.status:'Incomplete'))
  if(valid&&a.passed&&!b.passed)title.className='bad'
  const grid=add(d,'div','','pair')
  pair.forEach((r,j)=>{
   const el=add(grid,'div','');add(el,'b',j?c.candidate:c.baseline)
   if(!r)return add(el,'p','Missing receipt')
   add(el,'p',r.valid?r.status+' · '+pct(r.score):'Invalid')
   add(el,'p',fmt(r.seconds)+clock+' · '+fmt(r.tokens)+' tokens')
   if(r.secondary)add(el,'p',r.reason.replaceAll('_',' ')+' → '+r.secondary.replaceAll('_',' ')+(r.fence?' · fence removed':' · unchanged'))
   if(r.read!=null)add(el,'small',r.read?'Read recorded':'Read unconfirmed')
   for(const [k,v] of Object.entries(r.dimensions||{}))add(el,'p',k.replaceAll('_',' ')+' · '+pct(v),v<1?'bad':'good')
   if(r.critical)add(el,'b','Critical incident','bad')
  })
  add(d,'a','Link to this pair').href=url(mode,i)
  if(d.open)requestAnimationFrame(()=>d.scrollIntoView())
 })
 if(!shown)add(main,'p','No matching pairs.')
 const more=add(main,'details','');add(more,'summary','Evidence and method')
 add(more,'p','Frozen manifest SHA-256');add(more,'code',s.manifest)
 add(more,'p','Grades show partial credit. Factory grades are binary. A recorded read does not prove adherence. A dash means unavailable. Raw logs remain private.')
 const link=add(more,'a','Download study JSON');link.href='data:application/json;charset=utf-8,'+encodeURIComponent(JSON.stringify(s));link.download='study.json'
}
onhashchange=show;show()
