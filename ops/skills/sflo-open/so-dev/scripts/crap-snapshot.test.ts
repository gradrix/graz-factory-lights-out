import {test,expect} from 'bun:test';
import {mkdtempSync,writeFileSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {bobSnapshot} from './crap-snapshot';
import {sha256} from './quality-diff';
test('absent LCOV file is unknown; matching file permits measured zero',()=>{
 const root=mkdtempSync(join(tmpdir(),'crap-normalize-'));try{writeFileSync(join(root,'a.ts'),'export function f() {}');const manifest={'a.ts':sha256('export function f() {}')},edn='{:entries [\n{:name "f", :namespace "a", :complexity 2, :coverage 0.0, :crap 6.0}\n]}';
 expect(bobSnapshot(root,['a.ts'],edn,'',manifest).functions[0].coverage).toBeNull();
 expect(bobSnapshot(root,['a.ts'],edn,'SF:a.ts\nDA:1,0\nend_of_record',manifest).functions[0].coverage).toBe(0);
 expect(()=>bobSnapshot(root,['a.ts'],edn,'',{'a.ts':'stale'})).toThrow('changed');
 }finally{rmSync(root,{recursive:true});}
});
