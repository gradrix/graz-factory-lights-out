"""A paused comparison must not acquire a lease or modify interrupted evidence."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class BenchmarkHold(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lab = self.root / 'skills-lab'
        self.lab.mkdir()
        self.out = self.root / 'output'
        self.out.mkdir()
        self.env = dict(os.environ, HOME=tmp.name, SKILLS_LAB=str(self.lab))

    def test_cells(self):
        for location in (self.out, self.lab):
            with self.subTest(location=location):
                (location/'STOP').touch()
                result = subprocess.run(['bash','ops/skilllab/cell.sh','--arm','none','--tasks','missing',
                                         '--out',self.out],env=self.env,capture_output=True)
                self.assertEqual(result.returncode,130)
                self.assertFalse((self.lab/'state').exists())
                (location/'STOP').unlink()

    def test_scheduled_study(self):
        text = Path('ops/factory/study_install.sh').read_text()
        tick = text.split("<<'TICK'\n")[1].split('\nTICK')[0]
        area = self.root/'factory/study'
        area.mkdir(parents=True)
        (area/'STOP').touch()
        result = subprocess.run(['bash','-c',tick],env=self.env,capture_output=True)
        self.assertEqual(result.returncode,0)
        self.assertEqual(list(area.iterdir()),[area/'STOP'])

    def test_interrupted_trial_survives_retry(self):
        old = self.out/'jobs/sample'
        old.mkdir(parents=True)
        (old/'trial.log').write_text('original')
        (self.out/'cell.json').write_text('{}')
        tasks = self.root/'tasks'
        tasks.write_text('sample\n')
        result = subprocess.run(['bash','ops/skilllab/cell.sh','--arm','none','--tasks',tasks,
                                 '--out',self.out],env=dict(self.env,GPU_LEASE_BIN='/bin/false'),
                                capture_output=True)
        self.assertEqual(result.returncode,1,result.stderr)
        self.assertEqual([p.read_text() for p in self.out.glob('interrupted.*/sample/trial.log')],['original'])
        self.assertFalse(old.exists())

    def test_direct_study(self):
        (self.out/'STOP').touch()
        cmd = ['python3','ops/factory/study.py',self.root,self.out/'runs','missing','missing','missing']
        for extra,code in [([],0),(['--pending'],1)]:
            result = subprocess.run(cmd+extra,env=self.env,capture_output=True)
            self.assertEqual(result.returncode,code,result.stderr)
            self.assertFalse(result.stderr)
