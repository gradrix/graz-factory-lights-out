import {spawnSync,spawn} from 'node:child_process';
import {mkdirSync,readFileSync,writeFileSync,existsSync,cpSync,symlinkSync,lstatSync,readdirSync,mkdtempSync} from 'node:fs';
import {resolve,join,dirname,relative,isAbsolute,sep} from 'node:path';
import {homedir,tmpdir} from 'node:os';
import {createHash} from 'node:crypto';
import lock from './quality-tools.json';
import {bobSnapshot} from './crap-snapshot';
function terminateTree(pid:number){
 // Upstream starts separate sessions for tests. Kill descendants as well as its group.
 const ps=spawnSync('ps',['-axo','pid=,ppid='],{encoding:'utf8'}),relations=(ps.stdout??'').trim().split('\n').map(s=>s.trim().split(/\s+/).map(Number));
 const descendants:number[]=[];const visit=(parent:number)=>{for(const [child,p] of relations)if(p===parent){visit(child);descendants.push(child);}};visit(pid);
 for(const child of descendants)try{process.kill(child,'SIGKILL');}catch{}
 try{process.kill(-pid,'SIGKILL');}catch{try{process.kill(pid,'SIGKILL');}catch{}}
}

export function quote(value:string){return "'"+value.replaceAll("'","'\\''")+"'";}
export function checkedPath(root:string,path:string){const p=resolve(root,path),r=relative(root,p);if(!r||r==='..'||r.startsWith('..'+sep)||isAbsolute(r))throw Error('Source must be a file inside root: '+path);return r;}
export function classify(receipts:any[]){
  const diagnostic=(r:any)=>/^(?:error: expect\(|AssertionError(?::|$))/m.test((r.stderr??'').replace(/\x1b\[[0-9;]*m/g,''));
  return {assertionFailures:receipts.filter(r=>r.code!==undefined&&r.code!==0&&diagnostic(r)).length,
    unclassifiedFailures:receipts.filter(r=>r.code!==undefined&&r.code!==0&&!diagnostic(r)).length,
    interrupted:receipts.filter(r=>r.code===undefined).length};
}
const sha=(b:any)=>createHash('sha256').update(b).digest('hex');
function exec(argv:string[],cwd:string){const r=spawnSync(argv[0],argv.slice(1),{cwd,encoding:'utf8',maxBuffer:16*1024*1024});if(r.error||r.status!==0)throw Error(`${argv[0]} failed: ${r.error??r.stderr}`);return r.stdout;}
async function run(argv:string[],cwd:string,budget:number,env:NodeJS.ProcessEnv){
 const start=performance.now();let output='',budgetExpired=false;
 const child=spawn(argv[0],argv.slice(1),{cwd,env,detached:process.platform!=='win32',stdio:['ignore','pipe','pipe']});
 child.stdout.on('data',x=>output+=x);child.stderr.on('data',x=>output+=x);
 const timer=setTimeout(()=>{budgetExpired=true;terminateTree(child.pid!);},budget*1000);
 const code=await new Promise<number|null>((res,rej)=>{child.once('error',rej);child.once('close',res);}).finally(()=>clearTimeout(timer));
 return {code,budgetExpired,seconds:(performance.now()-start)/1000,output};
}
function parse(args:string[]){const options:any={files:[],workers:2,seconds:120},allowed=new Set(['file','tools','root','test-json','base','coverage-json','lcov','out','seconds','workers']);for(let i=0;i<args.length;i++){const key=args[i];if(!key.startsWith('--')||!args[i+1]||!allowed.has(key.slice(2)))throw Error('Expected recognized --option value: '+key);const v=args[++i];if(key==='--file')options.files.push(v);else options[key.slice(2)]=v;}return options;}
export async function main(args:string[]){
 const action=args.shift(),o=parse(args),cache=resolve(o.tools??join(homedir(),'.cache','sflo-quality')),python=join(cache,process.platform==='win32'?'Scripts/python.exe':'bin/python');
 if(action==='setup'){
  mkdirSync(dirname(cache),{recursive:true});exec(['uv','venv','--python',lock.python,cache],process.cwd());
  exec(['uv','pip','install','--python',python,...lock.packages],process.cwd());
  writeFileSync(join(cache,'sflo-toolchain.json'),JSON.stringify(lock));console.log(cache);return;
 }
 if(action!=='run'&&action!=='measure')throw Error('Use setup [--tools DIR], run or measure --root DIR --test-json \'["bun","test"]\' --file SOURCE [--base REF] [--coverage-json JSON --lcov PATH] [--tools DIR] [--out DIR] [--seconds 120]');
 if(action==='measure'&&!o['coverage-json'])throw Error('measure requires a fresh --coverage-json command');
 if(process.platform==='win32')throw Error('This pinned upstream Mutator uses POSIX process groups and symlink overlays. Native Windows is unsupported; use a validated Linux/WSL environment. Diff report processing is independent of this restriction.');
 if(!existsSync(python)||!existsSync(join(cache,'sflo-toolchain.json'))||sha(readFileSync(join(cache,'sflo-toolchain.json')))!==sha(JSON.stringify(lock)))throw Error('Pinned toolchain missing or changed; run setup first.');
 const root=resolve(o.root??process.cwd()),command=JSON.parse(o['test-json']??'null');
 if(!Array.isArray(command)||command.length===0||command.some(x=>typeof x!=='string'))throw Error('--test-json must be a nonempty string argv array');
 if(!o.files.length)throw Error('Select impacted source with --file (also required for test-only diffs).');
 const files=o.files.map((p:string)=>checkedPath(root,p));
 if(files.some((p:string)=>p.endsWith('.swift')))throw Error('Bob Mutator does not support Swift. Use a project-owned Swift mutation command; preserve the same fresh-baseline and assertion-evidence contract.');
 for(const p of files)if(!lstatSync(join(root,p)).isFile())throw Error('Selected path is not a regular source file: '+p);
 const budget=Number(o.seconds),workers=Number(o.workers);if(!(budget>0&&Number.isFinite(budget)&&workers>=1&&Number.isInteger(workers)))throw Error('Invalid budget or workers');
 const out=resolve(o.out??mkdtempSync(join(tmpdir(),'sflo-mutation-')));if(out===root||!relative(root,out).startsWith('..'))throw Error('Evidence directory must be outside project root');if(existsSync(join(out,'run.json')))throw Error('Evidence directory already contains a run');
 mkdirSync(out,{recursive:true});const snapshot=join(out,'snapshot'),receipts=join(out,'test-receipts');mkdirSync(snapshot);mkdirSync(receipts);
 const names=exec(['git','ls-files','-z','--cached','--others','--exclude-standard','--','.'],root).split('\0').filter(Boolean);
 const manifest:Record<string,string>={};
 for(const p of names){const r=checkedPath(root,p);if(r.split(sep).some(part=>part==='.git'||part==='node_modules'||part==='.metrics'||part==='coverage'||part==='target'||part==='.build'||part==='.env'||part.startsWith('.env.')))continue;const from=join(root,r);if(!existsSync(from)||!lstatSync(from).isFile())continue;manifest[r]=sha(readFileSync(from));mkdirSync(dirname(join(snapshot,r)),{recursive:true});cpSync(from,join(snapshot,r));}
 for(const p of files)if(!manifest[p])throw Error('Selected source absent from Git snapshot: '+p);
 if(existsSync(join(root,'node_modules')))symlinkSync(join(root,'node_modules'),join(snapshot,'node_modules'),'dir');
 // Worker source copies and outputs are isolated. Project test commands remain trusted code.
 const baseline=await run(command,snapshot,budget,process.env);writeFileSync(join(out,'baseline.log'),baseline.output);
 const result:any={schemaVersion:1,root,files,selection:'explicit impacted files',platform:process.platform,toolchain:lock,manifest,baseline,scope:'selected files; scanner-supported functions only',base:o.base??null};delete result.baseline.output;
 if(o.base)result.diff=exec(['git','diff','--no-ext-diff','--stat',o.base,'--','.'],root);
 const save=()=>writeFileSync(join(out,'run.json'),JSON.stringify(result,null,2));
 const modified=(directory:string)=>Object.entries(manifest).filter(([p,h])=>!existsSync(join(directory,p))||sha(readFileSync(join(directory,p)))!==h).map(([p])=>p);
 const assertSnapshot=()=>{const changed=modified(snapshot);if(changed.length){result.status='modified-snapshot';result.modifiedSnapshot=changed;save();throw Error('Project command modified snapshot inputs: '+changed.join(', '));}};
 if(baseline.code!==0){result.status='invalid-baseline';save();throw Error('Fresh baseline failed; see '+out);}
 assertSnapshot();
 const covArgs:string[]=[];
 if(o['coverage-json']){
  const covCommand=JSON.parse(o['coverage-json']);if(!Array.isArray(covCommand)||!covCommand.length||covCommand.some(x=>typeof x!=='string'))throw Error('Invalid coverage argv');
  const lcovPath=join(snapshot,checkedPath(snapshot,o.lcov??'coverage/lcov.info'));
  if(existsSync(lcovPath))throw Error('LCOV output already existed before coverage; select a fresh generated path');
  const cov=await run(covCommand,snapshot,budget,process.env);writeFileSync(join(out,'coverage.log'),cov.output);result.coverage={code:cov.code,seconds:cov.seconds};
  if(cov.code!==0||!existsSync(lcovPath)){result.status='invalid-coverage';save();throw Error('Coverage acquisition failed; see '+out);}
  const recorded=readFileSync(lcovPath,'utf8').split('\n').filter(x=>x.startsWith('SF:')).map(x=>resolve(snapshot,x.slice(3)));
  const missing=files.filter((p:string)=>!recorded.includes(join(snapshot,p)));if(missing.length){result.status='missing-file-coverage';result.missingCoverage=missing;save();throw Error('Selected files missing from fresh LCOV: '+missing.join(', '));}
  // Upstream discovers fixed report paths, not our --lcov option.
  const canonical=join(snapshot,'coverage','lcov.info');if(lcovPath!==canonical){mkdirSync(dirname(canonical),{recursive:true});cpSync(lcovPath,canonical);}
  covArgs.push('--use-existing-coverage');
 }else{covArgs.push('--no-coverage');result.coverage={method:'all generated sites executed; no coverage selection'};}
 assertSnapshot();
 if(action==='measure'){
  if(files.some((p:string)=>! /\.(ts|tsx|mts|cts|js|jsx|mjs|cjs)$/.test(p)))throw Error('This collector normalizes TS/JS only; use the language-specific snapshot adapter.');
  const measured=await run([python,'-m','crapper','--use-existing-coverage',...files],snapshot,budget,process.env);
  writeFileSync(join(out,'crap.log'),measured.output);result.measurement={code:measured.code,seconds:measured.seconds};
  if(measured.code!==0){result.status='tool-error';save();throw Error('Crapper failed');}
  const normalized=bobSnapshot(snapshot,files,readFileSync(join(snapshot,'.metrics','crap.edn'),'utf8'),readFileSync(join(snapshot,o.lcov??'coverage/lcov.info'),'utf8'),manifest);
  const prefix=exec(['git','rev-parse','--show-prefix'],root).trim();
  for(const f of normalized.functions){f.path=prefix+f.path;f.id=prefix+f.id;}
  normalized.provenance.inputManifest=Object.fromEntries(Object.entries(manifest).map(([path,hash])=>[prefix+path,hash]));
  normalized.provenance.inputScope={kind:'git-files',prefix:prefix.replace(/\/$/,'')};
  normalized.provenance.gitRoot=exec(['git','rev-parse','--show-toplevel'],root).trim();
  assertSnapshot();result.sourceChangedDuringRun=modified(root);
  if(result.sourceChangedDuringRun.length){result.status='stale-candidate';save();throw Error('Candidate changed during measurement');}
  writeFileSync(join(out,'snapshot.json'),JSON.stringify(normalized,null,2));result.status='measured-partial-inventory';save();console.log(JSON.stringify({status:result.status,functions:normalized.functions.length,seconds:measured.seconds,snapshot:join(out,'snapshot.json')},null,2));return;
 }
 const env={...process.env,SFLO_QUALITY_TEST:JSON.stringify(command),SFLO_QUALITY_FILES:JSON.stringify(files),SFLO_QUALITY_RECEIPTS:receipts};
 const shim=join(import.meta.dir,'mutation-test.ts'),testCommand=[process.execPath,shim].map(quote).join(' ');
 const mutation=await run([python,'-m','mutator','--mutate-all',...covArgs,'--max-workers',String(workers),'--test-command',testCommand,'--verbose',...files],snapshot,budget,env);
 writeFileSync(join(out,'mutation.log'),mutation.output);
 const totals=mutation.output.match(/^Total\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+([\d.]+%|n\/a)\s*$/m);
 result.mutation={code:mutation.code,budgetExpired:mutation.budgetExpired,seconds:mutation.seconds,counts:totals?{killed:+totals[1],survived:+totals[2],uncovered:+totals[3],sites:+totals[4]}:null};
 result.failureEvidence=classify(readdirSync(receipts).map(p=>JSON.parse(readFileSync(join(receipts,p),'utf8'))));
 assertSnapshot();result.sourceChangedDuringRun=modified(root);
 const counts=result.mutation.counts,f=result.failureEvidence;
 result.status=result.sourceChangedDuringRun.length?'stale-candidate':mutation.budgetExpired?'budget-exceeded':!counts||![0,3].includes(mutation.code??-1)?'tool-error':counts.sites===0?'no-supported-sites':f.unclassifiedFailures||f.interrupted||f.assertionFailures!==counts.killed?'review-failures':counts.survived?'survivors':counts.uncovered?'uncovered-sites':'assertion-sensitive';
 save();console.log(JSON.stringify({status:result.status,files,counts,seconds:result.mutation.seconds,failureEvidence:f,evidence:out},null,2));
 if(result.status!=='assertion-sensitive')process.exitCode=3;
}
if(import.meta.main)main(process.argv.slice(2)).catch(e=>{console.error(e.message);process.exitCode=2;});
