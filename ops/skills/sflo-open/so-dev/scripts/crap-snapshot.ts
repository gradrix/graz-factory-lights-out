import {readFileSync} from 'node:fs';
import {join,resolve} from 'node:path';
import {sha256,type Snapshot} from './quality-diff';

/** Upstream EDN has no source ranges. Select every discovered function in a changed
 * file, and declare partial inventory; never pretend this is exact hunk attribution. */
export function bobSnapshot(root:string,files:string[],edn:string,lcov:string,manifest:Record<string,string>):Snapshot {
 const records=new Set(lcov.split('\n').filter(l=>l.startsWith('SF:')).map(l=>resolve(root,l.slice(3))));
 const namespaces=files.map(path=>({path,namespace:path.replace(/^.*?\bsrc\//,'').replace(/\.[^.]+$/,'').replaceAll('/','.')}));
 const functions:any[]=[];const seen=new Set<string>();
 const string='"(?:[^"\\\\]|\\\\.)*"';
 const pattern=new RegExp(`\\{:name (${string}), :namespace (${string}), :complexity (\\d+), :coverage ([\\d.]+|nil), :crap ([\\d.]+|nil)\\}`,'g');
 for(const match of edn.matchAll(pattern)){
  const name=JSON.parse(match[1]),namespace=JSON.parse(match[2]);
  const candidates=namespaces.filter(x=>namespace===x.namespace||namespace.startsWith(x.namespace+'.')).sort((a,b)=>b.namespace.length-a.namespace.length);
  if(!candidates.length||candidates.length>1&&candidates[0].namespace.length===candidates[1].namespace.length)throw Error('Unmapped or ambiguous upstream namespace '+namespace);
  const path=candidates[0].path,content=readFileSync(join(root,path));
  if(manifest[path]!==sha256(content))throw Error('Measurement source changed: '+path);
  const id=namespace+'/'+name;if(seen.has(id))throw Error('Ambiguous upstream function identity '+id);seen.add(id);
  const covered=records.has(resolve(root,path))&&match[4]!=='nil';
  functions.push({id,path,startLine:1,endLine:content.toString('utf8').split('\n').length,fileSha256:sha256(content),complexity:Number(match[3]),coverage:covered?Number(match[4])/100:null,status:covered?'mapped-whole-file-range':'missing-file-coverage'});
 }
 if(!edn.startsWith('{:entries [')||edn.includes(':name')&&!functions.length)throw Error('Unrecognized upstream snapshot');
 return {schemaVersion:1,method:'bob-crapper-6fd92c4/lcov-lines/whole-file-selection-v1',inventory:'partial',provenance:{sourceBinding:'verified',inputManifest:manifest,coverage:'fresh successful coverage command in isolated manifest-bound snapshot',complexity:'pinned upstream Crapper; scanner omissions remain unknown',selection:'whole-file ranges: all discovered functions in changed/impacted files'},functions};
}
