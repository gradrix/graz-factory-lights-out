"""Integration order and isolation under controlled overlapping processes."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from gflo import queue, lookahead


RUN = r"""
import json,sys,subprocess,tempfile,time
from pathlib import Path
state=Path(sys.argv[sys.argv.index('--state')+1])
task=json.loads(Path(sys.argv[sys.argv.index('run')+1]).read_text())
name=task['objective']
mode=state.name
run='aaaaaaaaaaaa' if name=='a' else 'bbbbbbbbbbbb'
root=state/run
root.mkdir(parents=True,exist_ok=True)
def patch(text):
    return f'diff --git a/{name}.py b/{name}.py\nnew file mode 100644\n--- /dev/null\n+++ b/{name}.py\n@@ -0,0 +1 @@\n+{text}\n'
(root/'change.patch').write_text(patch('final'))
if name=='b':
    assert (Path(task['repo'])/'a.py').read_text()=='final\n'
    (state/'second').touch()
    if mode=='reject':
        time.sleep(20)
if '--preview-dir' in sys.argv:
    preview=Path(sys.argv[sys.argv.index('--preview-dir')+1])
    (preview/'candidate.patch').write_text(patch('stale' if mode=='changed' else 'final'))
    if mode!='changed':
        (preview/'ready').touch()
        until=time.monotonic()+6
        while not (state/'second').exists() and time.monotonic()<until:
            time.sleep(.02)
        assert (state/'second').exists()
        if mode=='retry':
            (preview/'revoked').touch()
    else:
        time.sleep(.3)
print('Run: '+run)
sys.exit(2 if mode=='reject' else 0)
"""


class Lookahead(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.repo=self.root/'repo'
        self.repo.mkdir()
        queue.git(self.repo,'init','-q')
        self.commit(self.repo,'seed')
        self.steps=[dict(id=k,objective=k,atom=dict(id=k,files=[k+'.py'],test_path=f'tests/test_{k}.py'))
                    for k in ('a','b')]
        self.out=self.root/'out'
        self.clone=self.out/'integration'
        self.built=[]

    def commit(self,repo,title):
        queue.git(repo,'add','.')
        queue.git(repo,'-c','user.name=T','-c','user.email=t@local','commit','-qm',title,'--allow-empty')

    def build(self, repo, objective, directory, atom, speculative=False):
        self.built.append((objective,speculative))
        target=repo/atom['test_path']
        target.parent.mkdir(exist_ok=True)
        target.write_text('assert True\n')
        self.commit(repo,'atom test: '+objective)
        directory.mkdir(parents=True)
        (directory/'task.json').write_text(json.dumps(dict(repo=str(repo),objective=objective)))

    def drive(self,mode):
        path=self.root/'spec'
        path.write_text(json.dumps(dict(repo='repo', steps=self.steps)))
        return queue.run_queue(path,self.out,state=self.root/mode,config='config',environment_store='env',
             build_task=self.build,command=[sys.executable,'-c',RUN],overlap=True,
             status=lambda run:dict(status='exhausted' if mode=='reject' else 'accepted'))

    def test_exact_candidate_overlaps_and_commits_in_order(self):
        self.assertEqual(self.drive('ok')['committed'],2)
        self.assertEqual(self.built,[('a',False),('b',True)])
        state=json.loads((self.out/'queue.json').read_text())
        self.assertEqual(state['overlap']['a']['status'],'used run')
        self.assertEqual(queue.git(self.clone,'log','--format=%s','--reverse').splitlines(),
            ['seed','atom test: a','gflo queue step a (run aaaaaaaaaaaa)','atom test: b','gflo queue step b (run bbbbbbbbbbbb)'])
        self.assertEqual(self.drive('ok')['committed'],2)
        self.assertEqual(len(self.built),2)
        self.assertFalse(list(self.out.glob('ahead-*')))

    def test_rejected_parent_discards_active_successor_and_test(self):
        self.assertEqual(self.drive('reject')['committed'],0)
        self.assertTrue((self.root/'reject/second').exists())
        self.assertFalse((self.out/'steps/b').exists())
        self.assertEqual(queue.git(self.clone,'rev-parse','HEAD'),queue.git(self.repo,'rev-parse','HEAD'))
        self.assertFalse(list(self.out.glob('ahead-*')))

    def test_retry_invalidates_even_identical_candidate(self):
        self.assertEqual(self.drive('retry')['committed'],2)
        self.assertEqual(self.built,[('a',False),('b',True),('b',False)])

    def test_candidate_changed_before_acceptance_rebuilds(self):
        self.assertEqual(self.drive('changed')['committed'],2)
        self.assertEqual(self.built,[('a',False),('b',True),('b',False)])

    def test_read_dependency_keeps_serial_execution(self):
        self.steps[1]['atom']['read']=['a.py']
        self.assertEqual(self.drive('ok')['committed'],2)
        self.assertEqual(self.built,[('a',False),('b',False)])
        a,b=[s['atom'] for s in self.steps]
        self.assertFalse(lookahead.independent(b,a))
        self.assertFalse(lookahead.independent(a,dict(b,read=['a.py/data'])))
        self.assertFalse(lookahead.independent(a,dict(b,read=[],handoff=dict(upstream=[dict(id='a')]))))
        self.assertFalse(lookahead.independent(a,dict(b,read=None)))
        self.assertFalse(lookahead.independent(a,dict(b,read=[],files=a['files'])))
        self.assertFalse(lookahead.independent(a,dict(b,read=[],update_tests={'tests/test_old.py':'pass'})))
