// Executed in each upstream worker; retain evidence upstream otherwise discards.
import {writeFileSync, readFileSync} from 'node:fs';
import {createHash, randomUUID} from 'node:crypto';
import {join} from 'node:path';
const command: string[] = JSON.parse(process.env.SFLO_QUALITY_TEST!);
const files: string[] = JSON.parse(process.env.SFLO_QUALITY_FILES!);
const receipt = join(process.env.SFLO_QUALITY_RECEIPTS!, randomUUID()+'.json');
const record: any = {command, cwd:process.cwd(), started:Date.now(), files:Object.fromEntries(files.map(p=>[p,createHash('sha256').update(readFileSync(p)).digest('hex')]))};
writeFileSync(receipt,JSON.stringify(record));
const child=Bun.spawn(command,{stdout:'pipe',stderr:'pipe'});
const [stdout,stderr,code]=await Promise.all([new Response(child.stdout).text(),new Response(child.stderr).text(),child.exited]);
Object.assign(record,{code,seconds:(Date.now()-record.started)/1000,stdout,stderr});
writeFileSync(receipt,JSON.stringify(record,null,2));
process.exit(code);
