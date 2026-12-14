"""Exploring a live app after deploy (ops/factory/explore.py, unit 30 slice B): checks without a model, the judge's
answer shape, and the verdict. The browser itself runs on the rig (Playwright image); here it is replaced."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ops' / 'factory'))
import explore  # noqa: E402


def page(url, text, **extra):
    return {'url': url, 'status': 200, 'title': 't', 'text': text, 'links': [], 'forms': 0, 'buttons': [],
            'console_errors': [], 'failed_requests': [], 'error': None, **extra}


SHELL = page('https://c/', 'Services\nNo services yet\nSet INVENTORY_PATH to an Ansible inventory to populate this view.')
REAL = page('https://c/', 'Services\nnode-1 web up 12% CPU\nazure-vm proxy up 3% CPU')


class Problems(unittest.TestCase):
    def test_an_app_that_says_it_is_not_set_up_is_a_problem_once_per_phrase(self):
        found = explore.problems([SHELL, page('https://c/board', 'No repositories configured; set GUARD_RUNGS to enable '
                                                                  'task creation. No repositories configured (set GUARD_RUNGS).')])
        self.assertEqual([f['page'] for f in found], ['https://c/', 'https://c/board', 'https://c/board'])
        self.assertIn('INVENTORY_PATH', found[0]['problem'])

    def test_real_content_and_honest_empty_states_are_not_problems(self):
        self.assertEqual(explore.problems([REAL, page('https://c/jobs', 'Running jobs\nNo running jobs.'),
                                           page('https://c/env', 'Settings are read from the environment at startup.')]), [])

    def test_load_errors_status_console_and_failed_requests_are_problems(self):
        found = explore.problems([page('https://c/a', '', error='TimeoutError: 30000 ms'),
                                  page('https://c/b', 'x', status=502),
                                  page('https://c/c', 'x', console_errors=['TypeError: x is undefined'],
                                       failed_requests=['https://c/api/services'])])
        self.assertEqual([f['problem'].split(':')[0] for f in found],
                         ['did not load', 'HTTP 502', 'console error', 'request failed'])
        self.assertEqual(explore.problems([]), [{'page': None, 'problem': 'no page could be opened'}])


class Judge(unittest.TestCase):
    CRITERIA = ['Lists every host', 'Shows the loaded model', 'A stopped service turns red within 2 minutes']

    def run_explore(self, pages, rows, summary='s'):
        seen = {}
        def ask(client, config, system, payload, check, phase):
            if system == explore.PROPOSE:
                seen['proposed'] = json.loads(payload)
                if isinstance(self.proposals, Exception):
                    raise self.proposals
                self.assertIsNone(check(self.proposals))
                return self.proposals
            seen['payload'] = json.loads(payload)
            seen['config'] = config
            answer = {'criteria': rows, 'summary': summary}
            self.assertIsNone(check(answer))
            return answer
        with tempfile.TemporaryDirectory() as tmp:
            result = explore.explore('https://c/', 'Build a control plane.', {'intent': {'acceptance': self.CRITERIA}},
                                     {'model': 'm'}, tmp, client=object(), browse=lambda url, out, limit: pages, ask=ask)
            self.assertEqual(json.loads((Path(tmp) / 'explore.json').read_text())['verdict'], result['verdict'])
        return result, seen

    proposals = {'proposals': []}

    def test_a_working_app_gets_proposals_and_risky_ones_are_never_rated_low(self):
        self.proposals = {'proposals': [
            {'title': 'Show when each host was last seen', 'why': 'https://c/ lists hosts without times', 'criteria': ['Each host row shows its last-seen time'], 'risk': 'low'},
            {'title': 'Add a button to restart a service', 'why': 'x', 'criteria': ['A restart button per service'], 'risk': 'low'},
            {'title': 'Let the owner delete old runs', 'why': 'x', 'criteria': ['Old runs can be removed'], 'risk': 'high'}]}
        result, seen = self.run_explore([REAL], [{'verdict': 'met'}] * 3)
        self.assertEqual(result['verdict'], 'ok')
        self.assertEqual([p['risk'] for p in result['proposals']], ['low', 'medium', 'high'])
        self.assertEqual(seen['proposed']['request'], 'Build a control plane.')
        self.assertEqual(seen['proposed']['pages'][0]['url'], REAL['url'])

    def test_an_app_with_gaps_gets_no_proposals_and_a_failed_proposal_never_changes_the_verdict(self):
        self.proposals = {'proposals': [{'title': 'x', 'criteria': ['y'], 'risk': 'low'}]}
        result, seen = self.run_explore([REAL], [{'verdict': 'met'}, {'verdict': 'not_met'}, {'verdict': 'met'}])
        self.assertEqual((result['verdict'], result['proposals']), ('gaps', []))
        self.assertNotIn('proposed', seen)
        self.proposals = RuntimeError('model down')
        result, _ = self.run_explore([REAL], [{'verdict': 'met'}] * 3)
        self.assertEqual((result['verdict'], result['proposals']), ('ok', []))
        self.assertIn('model down', result['proposals_error'])

    def test_malformed_proposals_are_sent_back(self):
        good = {'title': 'Show times', 'criteria': ['Times shown'], 'risk': 'low'}
        for bad in ({'proposals': [good] * 4}, {'proposals': [dict(good, risk='none')]}, {'proposals': [dict(good, criteria=[])]},
                    {'proposals': [dict(good, title=' ')]}, {'other': []}):
            self.assertIsNotNone(explore.check_proposals(bad), bad)
        self.assertIsNone(explore.check_proposals({'proposals': [good]}))

    def test_all_met_or_unverifiable_on_a_clean_app_is_ok(self):
        result, seen = self.run_explore([REAL], [{'verdict': 'met'}, {'verdict': 'met'}, {'verdict': 'unverifiable'}])
        self.assertEqual(result['verdict'], 'ok')
        self.assertEqual(seen['payload']['criteria'], self.CRITERIA)  # the engine's acceptance, in order
        self.assertEqual([r['criterion'] for r in result['criteria']], self.CRITERIA)

    def test_the_exploration_has_its_own_wall_deadline_and_shares_the_call_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = {'model': 'm', 'budget_file': '/b.json', 'budget_attempt': 'o-lab-1/100'}
            seen = {}
            def ask(client, cfg, system, payload, check, phase):
                seen.setdefault('configs', []).append(cfg)
                return {'criteria': [{'verdict': 'met'}] * 3, 'summary': 's'} if system == explore.JUDGE else {'proposals': []}
            explore.explore('https://c/', 'r', {'intent': {'acceptance': self.CRITERIA}}, config, tmp, client=object(),
                            browse=lambda url, out, limit: [REAL], ask=ask)
        self.assertEqual({(c['budget_file'], c['budget_attempt']) for c in seen['configs']}, {('/b.json', 'o-lab-1/100/explore')})
        self.assertEqual(config['budget_attempt'], 'o-lab-1/100')  # the caller's config is untouched

    def test_a_criterion_not_met_or_partial_is_a_gap(self):
        for bad in ('not_met', 'partial'):
            result, _ = self.run_explore([REAL], [{'verdict': 'met'}, {'verdict': bad, 'evidence': 'none'}, {'verdict': 'met'}])
            self.assertEqual(result['verdict'], 'gaps')
            self.assertIn(f'{bad.replace("_", " ")}: Shows the loaded model', explore.report(result))

    def test_an_unconfigured_page_is_a_gap_even_when_the_judge_is_satisfied(self):
        result, _ = self.run_explore([SHELL], [{'verdict': 'met'}] * 3)
        self.assertEqual(result['verdict'], 'gaps')
        self.assertIn('INVENTORY_PATH', explore.report(result))

    def test_wrong_answers_are_refused_and_failures_recorded_not_raised(self):
        check = explore.check(self.CRITERIA)
        self.assertIsNotNone(check({'criteria': [{'verdict': 'met'}] * 2}))
        self.assertIsNotNone(check({'criteria': [{'verdict': 'fine'}] * 3}))
        def broken(url, out, limit):
            raise RuntimeError('the browser failed')
        with tempfile.TemporaryDirectory() as tmp:
            result = explore.explore('https://c/', 'r', None, {'model': 'm'}, tmp, client=object(), browse=broken)
        self.assertEqual((result['verdict'], result['error']), ('error', 'RuntimeError: the browser failed'))

    def test_without_engine_criteria_the_request_is_the_criterion(self):
        self.assertEqual(explore.criteria_of('Show the weather.\n', None), ['Show the weather.'])


if __name__ == '__main__':
    unittest.main()


class JudgeRules(unittest.TestCase):
    def test_the_judge_marks_what_pages_cannot_show_unverifiable_and_reads_displayed_data_as_data(self):
        # control-plane#23 2026-12-14: the judge read an issue title ("Board shows no issues ...") as the app's warning,
        # called an empty repository's empty list a gap and marked "can't be confirmed" partial: a fix built for nothing
        self.assertIn('never "partial"', explore.JUDGE)
        self.assertIn('An empty list is right when the source has nothing to list', explore.JUDGE)
        self.assertIn('is data, not the app\'s own message', explore.JUDGE)
