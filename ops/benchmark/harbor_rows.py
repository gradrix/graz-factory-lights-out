"""Harbor job results as rolebench-style rows, so standings.py can compare models on public suites (unit 25 stage 2).

    harbor_rows.py JOB_DIR OUT SUITE MODEL

Reads JOB_DIR/<trial>/result.json and writes OUT/SUITE/MODEL/none/results.jsonl, one row per task:
{"id", "reward", "scored", "error"}. The reward is the verifier's (0..1). An agent timeout is the model's failure (scored,
reward 0); any other exception (image build, environment, verifier crash) is the harness's, so the row is unscored and
the task is asked again on a rerun. Rows hold task names and rewards only, no task content.
"""
import json
import sys
from pathlib import Path

AGENT_FAULTS = {'AgentTimeoutError', 'ContextLengthExceededError', 'OutputLengthExceededError'}


def row(result):
    exception = result.get('exception_info') or {}
    kind = exception.get('exception_type') if isinstance(exception, dict) else None
    rewards = ((result.get('verifier_result') or {}).get('rewards') or {})
    reward = rewards.get('reward')
    if kind and kind not in AGENT_FAULTS:
        return {'id': result['task_name'], 'reward': None, 'scored': False, 'error': kind}
    return {'id': result['task_name'], 'reward': float(reward or 0.0), 'scored': True, 'error': kind}


def convert(job, out, suite, model):
    rows = [row(json.loads(p.read_text())) for p in sorted(Path(job).glob('*/result.json'))]
    cell = Path(out) / suite / model / 'none'
    cell.mkdir(parents=True, exist_ok=True)
    (cell / 'results.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
    return rows


if __name__ == '__main__':
    if len(sys.argv) != 5:
        raise SystemExit(__doc__)
    found = convert(*sys.argv[1:])
    print(f"{sys.argv[3]} {sys.argv[4]}: {sum(r['scored'] for r in found)}/{len(found)} scored, "
          f"reward sum {sum(r['reward'] or 0 for r in found):.2f}")
