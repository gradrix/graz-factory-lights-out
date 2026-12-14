import {lstat,readFile,writeFile,mkdir,chmod,realpath,readdir} from 'node:fs/promises';
import {resolve,dirname,join,isAbsolute} from 'node:path';
import {createHash} from 'node:crypto';
import {parseArgs} from 'node:util';
const hash=(bytes:string|Uint8Array)=>createHash('sha256').update(bytes).digest('hex');
function safePath(path:string){
  if(!path || isAbsolute(path) || path.includes('\\') || path.split('/').some(x=>!x||x==='.'||x==='..'))throw Error('Invalid relative file path');
  return path;
}
async function regular(root:string,path:string){
  const file=resolve(root,safePath(path));const info=await lstat(file);
  if(!info.isFile()||info.isSymbolicLink()||await realpath(file)!==file)throw Error('Expected regular non-symlink file: '+path);
  return {file,mode:info.mode&0o7777};
}
export async function freeze(root:string,out:string,paths:string[]){
  root=await realpath(root);out=resolve(out);
  if(!paths.length||new Set(paths).size!==paths.length)throw Error('Supply unique nonempty file list');
  const files=[];
  for(const path of [...paths].sort()){
    const source=await regular(root,path);const bytes=await readFile(source.file);
    files.push({path,sha256:hash(bytes),sourceMode:source.mode,mode:source.mode&0o111?0o555:0o444,bytes});
  }
  await mkdir(out); // Exclusive reservation; never replace another candidate.
  for(const f of files){const dest=join(out,'files',f.path);await mkdir(dirname(dest),{recursive:true});await writeFile(dest,f.bytes,{flag:'wx',mode:f.mode});await chmod(dest,f.mode);}
  const body=JSON.stringify({version:1,files:files.map(({bytes,...entry})=>entry)},null,2)+'\n';
  await writeFile(join(out,'candidate.json'),body,{flag:'wx'});
  await verify(out,hash(body),root);
  return hash(body);
}
async function inventory(root:string,prefix=''):Promise<string[]>{
  const files:string[]=[];
  for(const entry of await readdir(join(root,prefix),{withFileTypes:true})){
    const path=prefix?prefix+'/'+entry.name:entry.name;
    if(entry.isSymbolicLink())throw Error('Snapshot drift: symlink');
    if(entry.isDirectory())files.push(...await inventory(root,path));else if(entry.isFile())files.push(path);else throw Error('Snapshot drift: special file');
  }
  return files.sort();
}
export async function verify(snapshot:string,identity:string,currentRoot?:string){
  snapshot=await realpath(snapshot);
  const body=await readFile(join(snapshot,'candidate.json'),'utf8');
  if(!/^[a-f0-9]{64}$/.test(identity)||hash(body)!==identity)throw Error('Candidate identity mismatch');
  const manifest=JSON.parse(body);
  if(manifest.version!==1||!Array.isArray(manifest.files)||!manifest.files.length)throw Error('Invalid candidate manifest');
  const expected=manifest.files.map((f:any)=>safePath(f.path)).sort();
  if(new Set(expected).size!==expected.length||JSON.stringify(await inventory(join(snapshot,'files')))!==JSON.stringify(expected))throw Error('Snapshot drift: inventory');
  const live=currentRoot?await realpath(currentRoot):undefined;
  for(const f of manifest.files){
    const saved=await regular(join(snapshot,'files'),f.path);
    if(hash(await readFile(saved.file))!==f.sha256||saved.mode!==f.mode)throw Error('Snapshot drift: '+f.path);
    if(live){const current=await regular(live,f.path);if(hash(await readFile(current.file))!==f.sha256||current.mode!==f.sourceMode)throw Error('Source drift: '+f.path);}
  }
  return identity;
}
if(import.meta.main){
  const {values:v,positionals}=parseArgs({allowPositionals:true,options:{root:{type:'string'},out:{type:'string'},file:{type:'string',multiple:true},snapshot:{type:'string'},candidate:{type:'string'},'current-root':{type:'string'}}});
  const [command]=positionals;
  if(command==='freeze'&&v.root&&v.out&&v.file)console.log(JSON.stringify({candidate:await freeze(v.root,v.out,v.file),snapshot:resolve(v.out)}));
  else if(command==='verify'&&v.snapshot&&v.candidate)console.log(JSON.stringify({candidate:await verify(v.snapshot,v.candidate,v['current-root']),status:'verified'}));
  else throw Error('Use freeze --root DIR --out NEW_DIR --file PATH (repeat), or verify --snapshot DIR --candidate SHA [--current-root DIR]');
}
