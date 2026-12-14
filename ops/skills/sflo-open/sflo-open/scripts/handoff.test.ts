import {test,expect,afterEach} from 'bun:test';
import {mkdtemp,mkdir,writeFile,rm,chmod,symlink} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {freeze,verify} from './handoff';
const roots:string[]=[];
afterEach(async()=>{for(const root of roots.splice(0))await rm(root,{recursive:true,force:true});});
async function fixture(){const dir=await mkdtemp(join(tmpdir(),'handoff-'));roots.push(dir);const root=join(dir,'source');await mkdir(root);await writeFile(join(root,'job.ts'),'export const ok=true;');return {dir,root,out:join(dir,'snapshot')};}
test('snapshot remains reviewable after source edits; live acceptance detects drift',async()=>{
 const f=await fixture();const identity=await freeze(f.root,f.out,['job.ts']);
 await writeFile(join(f.root,'job.ts'),'export const ok=false;');
 await expect(verify(f.out,identity)).resolves.toBe(identity);
 await expect(verify(f.out,identity,f.root)).rejects.toThrow('Source drift');
});
test('unchanged current source passes; snapshots cannot overwrite another handoff',async()=>{
 const f=await fixture();const identity=await freeze(f.root,f.out,['job.ts']);
 await expect(verify(f.out,identity,f.root)).resolves.toBe(identity);
 await expect(freeze(f.root,f.out,['job.ts'])).rejects.toThrow();
});
test('pinned identity rejects a replaced manifest and modified snapshot bytes',async()=>{
 const f=await fixture();const identity=await freeze(f.root,f.out,['job.ts']);
 await chmod(join(f.out,'files/job.ts'),0o644);await writeFile(join(f.out,'files/job.ts'),'changed');await chmod(join(f.out,'files/job.ts'),0o444);
 await expect(verify(f.out,identity)).rejects.toThrow('Snapshot drift');
 await writeFile(join(f.out,'candidate.json'),'{}');
 await expect(verify(f.out,identity)).rejects.toThrow('Candidate identity');
});
test('rejects traversal, duplicate files, symlinks and empty handoffs',async()=>{
 const f=await fixture();
 for(const paths of [[],['../job.ts'],['/job.ts'],['job.ts','job.ts']])await expect(freeze(f.root,f.out,paths)).rejects.toThrow();
 await symlink(join(f.root,'job.ts'),join(f.root,'alias.ts'));
 await expect(freeze(f.root,f.out,['alias.ts'])).rejects.toThrow('regular non-symlink');
});
test('special permission-bit drift invalidates current-source acceptance',async()=>{
 const f=await fixture();await chmod(join(f.root,'job.ts'),0o755);const identity=await freeze(f.root,f.out,['job.ts']);
 await chmod(join(f.root,'job.ts'),0o4755);
 await expect(verify(f.out,identity,f.root)).rejects.toThrow('Source drift');
});
