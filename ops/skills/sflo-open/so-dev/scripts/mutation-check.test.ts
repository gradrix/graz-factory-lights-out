import {test,expect} from 'bun:test';
import {quote,checkedPath,classify} from './mutation-check';
import {resolve} from 'node:path';
test('shell argv retains quotes and metacharacters as data',()=>{expect(quote("a'b $(touch sentinel)")).toBe("'a'\\''b $(touch sentinel)'");});
test('source selection rejects escaping the snapshot root',()=>{expect(()=>checkedPath(resolve('/tmp/project'),'../other')).toThrow();expect(checkedPath(resolve('/tmp/project'),'src/a.ts')).toBe('src/a.ts');});
test('compiler errors and unfinished invocations cannot count as assertion evidence',()=>{expect(classify([{code:1,stderr:'SyntaxError',stdout:''},{code:1,stderr:'error: expect(received).toBe(expected)',stdout:''},{started:1}])).toEqual({assertionFailures:1,unclassifiedFailures:1,interrupted:1});});
test('test names and stdout text cannot impersonate assertion diagnostics',()=>{expect(classify([{code:1,stderr:'TypeError: missing value\n(fail) wraps AssertionError from a dependency',stdout:'AssertionError: logged text'},{code:1,stderr:'AssertionError: false != true',stdout:''}])).toEqual({assertionFailures:1,unclassifiedFailures:1,interrupted:0});});
