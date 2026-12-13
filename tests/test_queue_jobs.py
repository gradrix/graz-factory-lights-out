"""The rig queue's gates run against known-good and known-bad results (unit 25 dig-deeper, 2026-12-10).

A gate or alarm that was never shown to fail is not a gate. These tests run the real job scripts from
ops/benchmark/jobs/u25/ with bash, in a fake HOME: `docker` is a stub (GPU present, no CPU fallback in the router log),
and rolebench.py is replaced by a stub that writes the results a test supplies, so the job's own logic (cell checks,
standings, gate arithmetic, done/ dependencies) is what is exercised.
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JOBS = ROOT / 'ops' / 'benchmark' / 'jobs' / 'u25'

FAKE_ROLEBENCH = '''import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args[0] == 'report':
    sys.exit(0)
out = Path(args[1]); role = args[args.index('--role') + 1]; model = args[args.index('--models') + 1]
fixture = Path(os.environ['FAKE_RESULTS']) / f'{role}-{model}.jsonl'
if not fixture.exists():
    sys.exit(3)  # the model failed to run at all
cell = out / role / model / 'none'
cell.mkdir(parents=True, exist_ok=True)
shutil = __import__('shutil'); shutil.copy(fixture, cell / 'results.jsonl')
'''


def qa_rows(right, n_correct=16, n_defective=54, **extra):
    """QA rows: the first RIGHT items (correct first, then defective) get the right verdict."""
    rows = []
    for k in range(n_correct + n_defective):
        label = 'correct' if k < n_correct else 'defective'
        good = 'pass' if label == 'correct' else 'repair'
        bad = 'repair' if label == 'correct' else 'pass'
        rows.append(dict({'id': f'q{k}', 'label': label, 'scored': True, 'malformed': False,
                          'decision': good if k < right else bad}, **extra))
    return rows


@unittest.skipUnless(shutil.which('bash'), 'bash needed')
class Gate110(unittest.TestCase):
    """Constrained QA verdicts: adopt only with enough scored rows, few malformed, and qwen4 not shown worse."""

    def run_job(self, gpt_rows, qwen_rows, greedy_rows):
        with tempfile.TemporaryDirectory() as home:
            home = Path(home)
            code = home / 'code'
            (code / 'ops' / 'benchmark').mkdir(parents=True)
            for name in ('queue_lib.sh', 'standings.py'):
                shutil.copy(ROOT / 'ops' / 'benchmark' / name, code / 'ops' / 'benchmark' / name)
            (code / 'ops' / 'benchmark' / 'rolebench.py').write_text(FAKE_ROLEBENCH)
            (code / 'ops' / 'models').mkdir()
            shutil.copy(ROOT / 'ops' / 'models' / 'registry.json', code / 'ops' / 'models' / 'registry.json')
            bin_dir = home / 'bin'
            bin_dir.mkdir()
            (bin_dir / 'docker').write_text('#!/bin/sh\nexit 0\n')  # GPU present; router log without CPU fallback
            (bin_dir / 'docker').chmod(0o755)
            (bin_dir / 'python3').symlink_to(shutil.which('python3') or shutil.which('python'))
            fixtures = home / 'fixtures'
            fixtures.mkdir()
            for model, rows in (('gpt-oss-20b', gpt_rows), ('qwen4-35b', qwen_rows)):
                if rows is not None:
                    (fixtures / f'qa-{model}.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
            greedy = home / 'rolebench' / 'u06' / 'qa' / 'qwen4-35b' / 'qa' / 'qwen4-35b' / 'none'
            greedy.mkdir(parents=True)
            (greedy / 'results.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in greedy_rows))
            (home / 'rolebench' / 'base.json').write_text(json.dumps({'endpoint': 'http://127.0.0.1:1', 'model': 'unset'}))
            job = home / '110.sh'
            job.write_text((JOBS / '110-probe-constrained.sh').read_text().replace('__CODE__', str(code)))
            env = dict(os.environ, HOME=str(home), PATH=f'{bin_dir}:{os.environ["PATH"]}', FAKE_RESULTS=str(fixtures),
                       GFLO_QUEUE=str(home / 'queue'))
            done = subprocess.run(['bash', str(job)], env=env, capture_output=True, text=True, timeout=120)
            return done.returncode, done.stdout + done.stderr

    def test_passes_when_constrained_output_works(self):
        rc, log = self.run_job(qa_rows(60), qa_rows(60), qa_rows(60))
        self.assertEqual(rc, 0, log)
        self.assertIn('GATE PASS', log)

    def test_fails_when_every_request_errored(self):
        errors = [dict(r, scored=False, error='HTTP 500') for r in qa_rows(0)]
        rc, log = self.run_job(errors, qa_rows(60), qa_rows(60))
        self.assertNotEqual(rc, 0, log)

    def test_fails_when_a_model_produced_no_results(self):
        rc, log = self.run_job(None, qa_rows(60), qa_rows(60))
        self.assertNotEqual(rc, 0, log)

    def test_fails_when_rows_lack_the_scored_flag(self):
        unflagged = [{k: v for k, v in r.items() if k != 'scored'} for r in qa_rows(60)]
        rc, log = self.run_job(unflagged, qa_rows(60), qa_rows(60))
        self.assertNotEqual(rc, 0, log)

    def test_fails_when_most_verdicts_are_still_malformed(self):
        malformed = [dict(r, malformed=True, decision=None) if k < 30 else r for k, r in enumerate(qa_rows(60))]
        rc, log = self.run_job(malformed, qa_rows(60), qa_rows(60))
        self.assertNotEqual(rc, 0, log)

    def test_fails_when_the_leader_gets_clearly_worse(self):
        rc, log = self.run_job(qa_rows(60), qa_rows(30), qa_rows(65))
        self.assertNotEqual(rc, 0, log)
        self.assertIn('GATE FAIL', log)


class JobDependencies(unittest.TestCase):
    def test_jobs_that_depend_on_110_check_done(self):
        for name in ('135-stage2c-harder-items.sh', '145-e2e-role-mix.sh', '150-sampling-repeats.sh'):
            self.assertIn('done/110-', (JOBS / name).read_text(), name)

    def test_every_job_declares_an_estimate(self):
        for job in JOBS.glob('*.sh'):
            self.assertRegex(job.read_text().splitlines()[0], r'^# eta_min: \d+$', job.name)




DOCKER_STUB = '''#!/bin/sh
# exec ... nvidia-smi: answers from $GPU_ANSWERS (one 0/1 per call, last one repeats); restart: logged; logs: $ROUTER_LOG
case $1 in
  exec) n=$(cat "$STATE/calls" 2>/dev/null || echo 0); echo $((n+1)) > "$STATE/calls"
        set -- $GPU_ANSWERS; shift $(( n < $# ? n : $# - 1 )); exit $1;;
  restart) echo restart >> "$STATE/restarts";;
  logs) cat "$ROUTER_LOG";;
esac
exit 0
'''


@unittest.skipUnless(shutil.which('bash'), 'bash needed')
class GpuGuard(unittest.TestCase):
    """run_role's guard: restart the router once when the GPU is gone, stop the queue if it stays gone, and mark a cell
    INVALID_CPU (rc 91) when the router log shows a CPU fallback during the run. Each path is shown firing."""

    def run_role(self, gpu_answers, router_log='', stale_invalid=False):
        with tempfile.TemporaryDirectory() as home:
            home = Path(home)
            code = home / 'code'
            (code / 'ops' / 'benchmark').mkdir(parents=True)
            shutil.copy(ROOT / 'ops' / 'benchmark' / 'queue_lib.sh', code / 'ops' / 'benchmark' / 'queue_lib.sh')
            (code / 'ops' / 'benchmark' / 'rolebench.py').write_text(
                'import pathlib, sys\nif sys.argv[1] == "run": (pathlib.Path(sys.argv[2]) / "ran").write_text("1")\n')
            bin_dir, state = home / 'bin', home / 'state'
            bin_dir.mkdir()
            state.mkdir()
            (bin_dir / 'docker').write_text(DOCKER_STUB)
            (bin_dir / 'sleep').write_text('#!/bin/sh\nexit 0\n')
            for stub in ('docker', 'sleep'):
                (bin_dir / stub).chmod(0o755)
            (bin_dir / 'python3').symlink_to(shutil.which('python3') or shutil.which('python'))
            (home / 'router.log').write_text(router_log)
            cell = home / 'out' / 'qa' / 'm'
            if stale_invalid:
                cell.mkdir(parents=True)
                (cell / 'INVALID_CPU').touch()
                (cell / 'old-rows').touch()
            env = dict(os.environ, HOME=str(home), PATH=f'{bin_dir}:{os.environ["PATH"]}', GFLO_QUEUE=str(home / 'queue'),
                       STATE=str(state), GPU_ANSWERS=gpu_answers, ROUTER_LOG=str(home / 'router.log'))
            script = f'CODE={code}; source {code}/ops/benchmark/queue_lib.sh; run_role {home}/out qa m /dev/null'
            done = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=60)
            restarts = len((state / 'restarts').read_text().split()) if (state / 'restarts').exists() else 0
            return {'rc': done.returncode, 'out': done.stdout + done.stderr, 'restarts': restarts,
                    'ran': (cell / 'ran').exists(), 'invalid': (cell / 'INVALID_CPU').exists(),
                    'stale': (cell / 'old-rows').exists()}

    def test_a_healthy_gpu_runs_the_cell(self):
        result = self.run_role('0')
        self.assertEqual((result['rc'], result['restarts'], result['ran'], result['invalid']), (0, 0, True, False), result['out'])

    def test_a_lost_gpu_is_restored_by_one_router_restart(self):
        result = self.run_role('1 0')
        self.assertEqual((result['rc'], result['restarts'], result['ran']), (0, 1, True), result['out'])
        self.assertIn('GPU lost in router', result['out'])

    def test_a_gpu_that_stays_lost_stops_without_running(self):
        result = self.run_role('1 1')
        self.assertEqual((result['rc'], result['restarts'], result['ran']), (90, 1, False), result['out'])

    def test_a_cpu_fallback_during_the_run_marks_the_cell_invalid(self):
        result = self.run_role('0', router_log='load_backend: no usable GPU found, --gpu-layers option will be ignored\n')
        self.assertEqual((result['rc'], result['invalid']), (91, True), result['out'])

    def test_an_invalid_cell_is_cleared_before_its_rerun(self):
        result = self.run_role('0', stale_invalid=True)
        self.assertEqual((result['rc'], result['stale'], result['invalid'], result['ran']), (0, False, False, True), result['out'])


@unittest.skipUnless(shutil.which('bash'), 'bash needed')
class HarderItemJobs(unittest.TestCase):
    def test_135_waits_for_the_harvest_and_107_writes_its_markers(self):
        harvest = (JOBS / '107-harvest-qa-items.sh').read_text()
        later = (JOBS / '135-stage2c-harder-items.sh').read_text()
        self.assertIn('harvest.done', harvest)
        self.assertIn('harvest.failed', harvest)
        self.assertIn('until [ -f $Q/harvest.done ] || [ -f $Q/harvest.failed ]', later)


FAKE_SERVE = 'import sys\nprint("serve", *sys.argv[1:])\n'
FAKE_PROBE = """import os, sys
usable = os.environ['USABLE'].split()
open(sys.argv[2], 'w').write(' '.join(m for m in sys.argv[3:] if m in usable) + '\\n')
sys.exit(0 if usable else 1)
"""


@unittest.skipUnless(shutil.which('bash'), 'bash needed')
class TierB(unittest.TestCase):
    """Job 127 lists the tier B models that are fast enough; jobs 128 and 130 run those and fail without a list."""

    def run_jobs(self, jobs, usable='', router_log='', stale=None):
        with tempfile.TemporaryDirectory() as home:
            home = Path(home)
            code, queue, bin_dir, state = home / 'code', home / 'queue', home / 'bin', home / 'state'
            for path in (code / 'ops' / 'benchmark', code / 'ops' / 'models', queue / 'logs', bin_dir, state, home / 'rolebench'):
                path.mkdir(parents=True)
            for name in ('queue_lib.sh', 'standings.py'):
                shutil.copy(ROOT / 'ops' / 'benchmark' / name, code / 'ops' / 'benchmark' / name)
            shutil.copy(ROOT / 'ops' / 'models' / 'registry.json', code / 'ops' / 'models' / 'registry.json')
            (code / 'ops' / 'serve.py').write_text(FAKE_SERVE)
            (code / 'ops' / 'benchmark' / 'serve_probe.py').write_text(FAKE_PROBE)
            (code / 'ops' / 'benchmark' / 'rolebench.py').write_text(
                'import os, sys\nif sys.argv[1] == "run": open(os.environ["STATE"] + "/ran", "a").write('
                'sys.argv[sys.argv.index("--models") + 1] + "\\n")\n')
            (queue / 'harvest.done').touch()
            if stale:
                (queue / 'tierb-ok.txt').write_text(stale)
            (bin_dir / 'docker').write_text(DOCKER_STUB)
            (bin_dir / 'docker').chmod(0o755)
            (bin_dir / 'python3').symlink_to(shutil.which('python3') or shutil.which('python'))
            (home / 'router.log').write_text(router_log)
            env = dict(os.environ, HOME=str(home), PATH=f'{bin_dir}:{os.environ["PATH"]}', GFLO_QUEUE=str(queue),
                       STATE=str(state), GPU_ANSWERS='0', ROUTER_LOG=str(home / 'router.log'), USABLE=usable)
            codes = []
            for name in jobs:
                job = home / name
                job.write_text((JOBS / name).read_text().replace('__CODE__', str(code)))
                codes.append(subprocess.run(['bash', str(job)], env=env, capture_output=True, text=True, timeout=60).returncode)
            ran = (state / 'ran').read_text().split() if (state / 'ran').exists() else []
            return codes, ran

    def test_only_the_fast_enough_models_run(self):
        codes, ran = self.run_jobs(['127-tierb-serving.sh', '128-qa-new-models.sh'], usable='qwen3-coder-next')
        self.assertEqual((codes, ran), ([0, 0], ['seed-oss-36b', 'qwen3-coder-next']))
        codes, ran = self.run_jobs(['127-tierb-serving.sh', '130-tierb-cheap.sh'], usable='qwen3-coder-next')
        self.assertEqual((codes, ran), ([0, 0], ['qwen3-coder-next'] * 2))

    def test_no_fast_model_fails_the_gate_and_tier_b_does_not_run(self):
        codes, ran = self.run_jobs(['127-tierb-serving.sh', '128-qa-new-models.sh', '130-tierb-cheap.sh'], stale='haru-122b')
        self.assertEqual((codes, ran), ([1, 1, 1], ['seed-oss-36b']))

    def test_a_model_the_router_could_not_fit_fails_the_gate(self):
        log = 'W common_fit_params: failed to fit params to free device memory: n_gpu_layers already set by user to 99, abort'
        codes, ran = self.run_jobs(['127-tierb-serving.sh', '130-tierb-cheap.sh'], usable='haru-122b', router_log=log)
        self.assertEqual((codes, ran), ([1, 1], []))




def plan_rows(right, n=30):
    """Orchestrator rows: the first RIGHT plans name exactly the files of the real change, the rest name none of them."""
    return [{'id': f'p{k}', 'scored': True, 'file_recall': float(k < right), 'file_precision': float(k < right)} for k in range(n)]


@unittest.skipUnless(shutil.which('bash'), 'bash needed')
class OrchestratorCut(unittest.TestCase):
    """Jobs that cut on the orchestrator role read every OUT holding current rows for it. devstral's screen cell ran with a
    broken chat template and its rerun (job 125) lives in its own OUT; jobs 135 and 150 did not read it, so a model that
    advances was cut on our fault (unit 25, 2026-12-10)."""

    def run_job(self, name, rerun):
        with tempfile.TemporaryDirectory() as home:
            home = Path(home)
            code, queue, bin_dir, state, bench = home / 'code', home / 'queue', home / 'bin', home / 'state', home / 'rolebench'
            for path in (code / 'ops' / 'benchmark', code / 'ops' / 'models', queue, bin_dir, state,
                         bench / 'qa-real' / 'items', bench / 'research-items-hard'):
                path.mkdir(parents=True)
            for script in ('queue_lib.sh', 'standings.py'):
                shutil.copy(ROOT / 'ops' / 'benchmark' / script, code / 'ops' / 'benchmark' / script)
            shutil.copy(ROOT / 'ops' / 'models' / 'registry.json', code / 'ops' / 'models' / 'registry.json')
            (code / 'ops' / 'benchmark' / 'rolebench.py').write_text(
                'import os, sys\na = sys.argv\nif a[1] == "run": open(os.environ["STATE"] + "/ran", "a").write('
                'a[a.index("--role") + 1] + ":" + a[a.index("--models") + 1] + "\\n")\n')
            (queue / 'harvest.done').touch()
            (bench / 'qa-real' / 'items' / 'harvest.json').write_text('{}')
            (bench / 'research-items-hard' / 'items.json').write_text('{}')
            (bench / 'base.json').write_text('{}')
            for out, model, right in (('u06', 'qwen4-35b', 25), ('u06', 'devstral2-24b', 8), ('u25/s1-devstral', 'devstral2-24b', rerun)):
                cell = bench / out / 'orchestrator' / model / 'orchestrator' / model / 'none'
                cell.mkdir(parents=True)
                (cell / 'results.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in plan_rows(right)))
                (cell / 'config.json').write_text(json.dumps({'out': out}))  # other settings: the later OUT replaces, no repeat
            (bin_dir / 'docker').write_text(DOCKER_STUB)
            (bin_dir / 'docker').chmod(0o755)
            (bin_dir / 'python3').symlink_to(shutil.which('python3') or shutil.which('python'))
            (home / 'router.log').write_text('')
            env = dict(os.environ, HOME=str(home), PATH=f'{bin_dir}:{os.environ["PATH"]}', GFLO_QUEUE=str(queue),
                       STATE=str(state), GPU_ANSWERS='0', ROUTER_LOG=str(home / 'router.log'))
            job = home / name
            job.write_text((JOBS / name).read_text().replace('__CODE__', str(code)))
            done = subprocess.run(['bash', str(job)], env=env, capture_output=True, text=True, timeout=120)
            ran = (state / 'ran').read_text().split() if (state / 'ran').exists() else []
            return set(ran), done.stdout + done.stderr

    def test_a_rerun_that_holds_up_advances(self):
        for name, role in (('135-stage2c-harder-items.sh', 'researcher'), ('150-sampling-repeats.sh', 'orchestrator')):
            ran, log = self.run_job(name, rerun=24)
            self.assertIn(f'{role}:qwen4-35b', ran, log)
            self.assertIn(f'{role}:devstral2-24b', ran, log)

    def test_a_rerun_that_is_shown_worse_is_still_cut(self):
        for name, role in (('135-stage2c-harder-items.sh', 'researcher'), ('150-sampling-repeats.sh', 'orchestrator')):
            ran, log = self.run_job(name, rerun=8)
            self.assertIn(f'{role}:qwen4-35b', ran, log)
            self.assertNotIn(f'{role}:devstral2-24b', ran, log)


if __name__ == '__main__':
    unittest.main()


FAKE_GATE = r'''import json, os, sys
a = sys.argv
out, config = a[a.index('run') + 2], json.load(open(a[a.index('--config') + 1]))
arm = 'hybrid' if config.get('mode') == 'hybrid' else 'skill' if config.get('review_skill_file') else 'mix'
open(os.environ['STATE'] + '/gates', 'a').write(arm + ' ' + json.dumps(config, sort_keys=True) + '\n')
os.makedirs(out + '/features', exist_ok=True)
open(out + '/features/results.jsonl', 'w').write('')
if arm == 'hybrid' and os.environ.get('HOSTED_CALLS') == '1':
    json.dump({'calls': [{'model': config['review_model']}, {'model': config['model']}]}, open(config['budget_file'], 'w'))
'''


@unittest.skipUnless(shutil.which('bash'), 'bash needed')
class ReviewArms(unittest.TestCase):
    """Job 210 (2026-12-13): the hybrid arm must really call the hosted reviewer, the skill arm must carry the
    micro-skill, the arms alternate, and a missing login stops it before any GPU time is spent."""

    def run_job(self, login=True, hosted_calls='1'):
        with tempfile.TemporaryDirectory() as home:
            home = Path(home)
            code, queue, bin_dir, state = home / 'code', home / 'queue', home / 'bin', home / 'state'
            for path in (code / 'ops' / 'benchmark', code / 'ops' / 'models', code / 'ops' / 'skills' / 'micro' / 'qa',
                         queue, bin_dir, state, home / 'rolebench'):
                path.mkdir(parents=True)
            shutil.copy(ROOT / 'ops' / 'benchmark' / 'queue_lib.sh', code / 'ops' / 'benchmark' / 'queue_lib.sh')
            shutil.copy(ROOT / 'ops' / 'models' / 'registry.json', code / 'ops' / 'models' / 'registry.json')
            (code / 'ops' / 'skills' / 'micro' / 'qa' / 'trace-inputs.md').write_text('trace')
            (code / 'ops' / 'benchmark' / 'gate.py').write_text(FAKE_GATE)
            (code / 'ops' / 'benchmark' / 'gate_repeats.py').write_text(
                'import os, sys\nopen(os.environ["STATE"] + "/verdicts", "a").write(" ".join(sys.argv[1:]) + "\\n")\n')
            (home / 'rolebench' / 'base.json').write_text('{"endpoint": "http://x"}')
            if login:
                (queue / 'hosted-auth.json').write_text('{"tokens": {}}')
            (bin_dir / 'docker').write_text(DOCKER_STUB)
            (bin_dir / 'docker').chmod(0o755)
            (bin_dir / 'python3').symlink_to(shutil.which('python3') or shutil.which('python'))
            (home / 'router.log').write_text('')
            env = dict(os.environ, HOME=str(home), PATH=f'{bin_dir}:{os.environ["PATH"]}', GFLO_QUEUE=str(queue),
                       STATE=str(state), GPU_ANSWERS='0', ROUTER_LOG=str(home / 'router.log'), HOSTED_CALLS=hosted_calls)
            job = home / '210.sh'
            job.write_text((JOBS / '210-review-arms.sh').read_text().replace('__CODE__', str(code)))
            done = subprocess.run(['bash', str(job)], env=env, capture_output=True, text=True, timeout=60)
            gates = [line.split(' ', 1) for line in (state / 'gates').read_text().splitlines()] if (state / 'gates').exists() else []
            verdicts = (state / 'verdicts').read_text().splitlines() if (state / 'verdicts').exists() else []
            return done.returncode, done.stdout + done.stderr, [(arm, json.loads(c)) for arm, c in gates], verdicts

    def test_the_arms_alternate_and_each_carries_its_reviewer(self):
        rc, out, gates, verdicts = self.run_job()
        self.assertEqual(rc, 0, out)
        self.assertEqual([arm for arm, _ in gates], ['hybrid', 'skill', 'mix'] * 2)
        hybrid, skill, mix = gates[0][1], gates[1][1], gates[2][1]
        self.assertEqual({c['model'] for _, c in gates}, {'qwen4-35b'})  # the coder is the same in every arm
        self.assertEqual(hybrid['review_model'], 'codex:gpt-6.1-sol')
        self.assertTrue(skill['review_skill_file'].endswith('trace-inputs.md'))
        self.assertEqual((skill['review_model'], mix['review_model']), ('flash-next-coder', 'flash-next-coder'))
        self.assertNotIn('review_skill_file', mix)
        self.assertNotEqual(gates[0][1]['budget_file'], gates[3][1]['budget_file'])  # a budget per run
        self.assertEqual(len(verdicts), 2)
        self.assertIn('hybrid-1', verdicts[0]); self.assertIn('mix-1', verdicts[0].split('--new')[0])

    def test_a_hybrid_run_without_a_hosted_call_fails_the_job(self):
        rc, out, gates, verdicts = self.run_job(hosted_calls='0')
        self.assertEqual(rc, 1)
        self.assertIn('made no Codex call', out)
        self.assertEqual(verdicts, [])

    def test_no_staged_login_stops_before_any_run(self):
        rc, out, gates, _ = self.run_job(login=False)
        self.assertEqual((rc, gates), (1, []))
        self.assertIn('no staged hosted login', out)
