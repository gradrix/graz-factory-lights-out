"""Opt-in coder selection from operator-designated search and confirmation reports."""
import json
from pathlib import Path

from ops.skilllab import evidence


def profile(config):
    root = Path(__file__).resolve().parents[2]
    config = dict(config, worker=config.get('worker', 'pi'), sampling=config.get('sampling', {}))
    settings = {k:config.get(k) for k in ('model','worker','reasoning','max_tokens','thinking_budget',
                                         'sampling','image','navigation','skill_adapter','public_docs','use_server_context','scratch_python')}
    return evidence.digest([settings, evidence.tree(root/'gflo'), evidence.tree(root/'ops/factory')])


def select(config):
    key = profile(config)
    for entry in config['skill_evidence']:
        skill = Path(entry['skill'])
        try:
            revision = evidence.digest([evidence.tree(skill)])
            seen = set()
            for phase in ('search','confirm'):
                report = json.loads(Path(entry[phase]).read_text())
                cases = set(report['cases'])
                base, cost = report['tokens_per_success']
                if (report['split'] != phase or report['role'] != 'coder' or report['profile'] != key or report['revision'] != revision
                        or report['skill'] != skill.name or report['repeats'] < 2 or report['tasks'] < 20
                        or len(cases) != report['tasks'] or seen & cases
                        or report['finding'] not in ('Quality candidate','Efficiency candidate')
                        or report['passed']['low90'] < 0 or not 0 < cost <= base):
                    break
                seen.update(cases)
            else:
                return str(skill)
        except (OSError, KeyError, TypeError, ValueError):
            continue
    return None
