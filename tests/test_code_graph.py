from pathlib import Path
import subprocess
import tempfile
import unittest

from gflo import code_graph, atom_context


class CodeGraphTests(unittest.TestCase):
    def test_scoped_navigation_refreshes_without_loading_any_module(self):
        files = {'pkg/a.py':'from .b import B\nraise Exception()',
                 'pkg/b.py':'class B:\n    def renew_key(self): pass',
                 'x.py':'from pkg import b',
                 'broken.py':'def broken(',
                 'secret.py':'def private(): pass'}
        task = dict(atom=dict(files=['pkg/a.py'],test_path='broken.py'),atom_read=['pkg/b.py','x.py'])
        def ask():
            return atom_context.navigate(task,lambda p:dict(text=files[p]),'symbols',{'query':'renew key'})
        modules = ask()['modules']
        self.assertEqual(modules[0]['path'],'pkg/b.py')
        self.assertEqual(modules[0]['definitions'][0],'B.renew_key:2')
        self.assertEqual(set(modules[0]['used_by']),{'pkg/a.py','x.py'})
        self.assertNotIn('secret',str(modules))
        files['pkg/b.py']='def rotate(): pass'
        self.assertNotIn('renew_key',str(ask()))

    def test_target_beyond_old_window_includes_source_and_importer(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for i in range(110):
                (root/f'a{i}.py').write_text('# filler\n'*200)
            (root/'z.py').write_text('def reconcile_balances(): pass')
            (root/'y.py').write_text('from z import reconcile_balances')
            (root/'a.py').symlink_to('z.py')
            (root/'vault.py').write_text('$ANSIBLE_VAULT;1.1;AES256')
            for args in (['init','-q'],['add','.'],['-c','user.name=t','-c','user.email=t@local','commit','-qm','seed']):
                subprocess.run(['git',*args],cwd=root,check=True)
            (root/'z.py').write_text('private dirty edit')
            (root/'other.py').write_text('private untracked')
            files,omitted,graph=code_graph.snapshot(root,'Reconcile balances')
            self.assertEqual(list(files)[:2],['z.py','y.py'])
            self.assertTrue(omitted)
            self.assertNotIn('private',str((files,graph)))
            self.assertNotIn('a.py',files)
            self.assertNotIn('vault.py',files)
            selected,_,graph = code_graph.snapshot(root,'other',budget=2000,
                         choose=lambda *a:['../bad','vault.py','a.py','z.py','z.py'])
            self.assertEqual(graph['selected_by_model'],['z.py'])
            self.assertIn('z.py',selected)
            self.assertLessEqual(sum(len(s.encode()) for s in files.values()),120000)
