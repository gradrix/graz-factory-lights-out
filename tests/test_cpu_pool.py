"""Placement and recovery without a live SSH connection."""
import json
from pathlib import Path
import socket
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from gflo import cpu_pool as pool
from gflo import scratchpad, code_graph


class Pool(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(sock.close)
        sock.bind(str(self.root/'acer.sock'))
        self.config = self.root/'nodes.json'
        self.config.write_text(json.dumps({'acer': dict(kinds=['python', 'index'], slots=1)}))
        self.state = self.root/'acer.json'
        self.state.write_text(json.dumps(dict(at=time.time(), cores=4, load=0, free_mb=8000)))
        self.patch = patch.object(pool, 'ROOT', self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_roundtrip_and_limit(self):
        packet = pool.pack(dict(kind='python', files={'a':'hello'}))
        self.assertEqual(pool.unpack(packet)['files']['a'], 'hello')
        with self.assertRaises(ValueError):
            pool.unpack(packet[:-2])
        with patch.object(pool, 'LIMIT', 10), self.assertRaises(ValueError):
            pool.unpack(packet)

    def test_reservation_released_on_exception_and_second_task_overflows(self):
        with self.assertRaises(RuntimeError):
            with pool.reserve(self.root,'python',20) as first:
                self.assertEqual(first[1], 'acer')
                with pool.reserve(self.root,'python',20) as second:
                    self.assertEqual(second[1], 'rig')
                raise RuntimeError
        with pool.reserve(self.root,'python',20) as third:
            self.assertEqual(third[1], 'acer')

    def test_stale_low_memory_and_unsupported_jobs_are_local(self):
        for row in [dict(at=0, free_mb=5000),dict(at=time.time(),free_mb=100)]:
            self.state.write_text(json.dumps(row))
            self.assertEqual(pool.options(self.root,'python',time.time()), {})
        self.assertEqual(pool.dispatch('deploy',{},lambda: 'local', None), 'local')

    def test_failure_is_evidence_and_disconnect_recovers_once_then_cools_down(self):
        bad = dict(exit_code=1, output='private output', timed_out=False)
        with patch.object(pool,'exchange',side_effect=[bad, OSError()]) as remote, \
             patch.object(scratchpad,'local',return_value='local') as local:
            def call():
                return scratchpad.execute({'code':'private code'}, {})
            self.assertEqual(call(),bad)
            local.assert_not_called()
            self.assertEqual(call(),'local')
            self.assertEqual(call(),'local')
            self.assertEqual((remote.call_count,local.call_count),(2,2))
        self.assertNotIn('private', str(pool.recent(self.root)))

    def test_foreign_graph_data_cannot_supply_extra_paths(self):
        files = {'a.py':'def demo(): pass'}
        with patch.object(pool,'exchange',return_value={'foreign':{}}):
            self.assertEqual(code_graph.scheduled_index(files),code_graph.index(files))

    def test_history_transfer_and_queue_change_cost(self):
        idle = dict(load=0,cores=4,slots=2)
        def estimate(size, busy=0, seconds=.5):
            return pool.cost('python','azure-vm',size,idle,[
                dict(ok=True,kind='python',host='azure-vm',size=1000,seconds=seconds)],busy)
        self.assertLess(estimate(1000),estimate(1000,1))
        self.assertLess(estimate(1000),estimate(3000000))
        self.assertLess(estimate(1000),estimate(1000,seconds=4))

    def test_comparisons_match_local_and_refresh_only_changed_arms(self):
        from ops.skilllab import compare_pool, lab
        rows = [dict(arm=a,task='t',score=1,skill_opened=False,skill_read_verified=True,exception='secret')
                for a in ('none','a','b')]
        arms = ['a','b']
        compare_pool.CACHE.clear()
        with patch.object(pool,'dispatch',side_effect=lambda kind,payload,local,decode: decode(local())) as call:
            def check():
                self.assertEqual(compare_pool.comparisons(lab,rows,arms),
                                 [lab.compare(rows,a) for a in arms])
            check()
            self.assertNotIn('secret', str(call.call_args.args[1]))
            rows[1]['skill_read_verified'] = False
            check()
            rows[1]['score'] = .5
            check()
            self.assertEqual(call.call_count, 1)
            rows[0]['score'] = .25
            check()
            self.assertEqual(call.call_count, 2)

    def test_workbench_reuses_only_identical_evidence_and_keeps_provisional_labels_local(self):
        from ops.skilllab import workbench
        workbench._assessment.cache_clear()
        rows = [dict(arm='a', task='test', score=1)]
        with patch.object(workbench.evidence,'assess',return_value=dict(finding='Pilot only')) as assess:
            workbench.assessment(rows,'a',1)['finding'] = 'Provisional'
            self.assertEqual(workbench.assessment(rows,'a',1)['finding'], 'Pilot only')
            self.assertEqual(assess.call_count,1)
            rows[0]['score'] = .5
            workbench.assessment(rows,'a',1)
            workbench.assessment(rows,'a',1,['test'])
            workbench.assessment(rows,'a',2,['test'])
            self.assertEqual(assess.call_count,4)
        workbench._assessment.cache_clear()
