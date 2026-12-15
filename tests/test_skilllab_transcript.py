import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ops' / 'skilllab'))
import transcript  # noqa: E402


def log(lab, cell, trial, events, tail=''):
    d = Path(lab) / 'runs' / cell / 'jobs' / 'task_x' / '2026-12-15__10-00-00' / trial / 'agent'
    d.mkdir(parents=True)
    (d / 'pi.txt').write_text(''.join(json.dumps(e) + '\n' for e in events) + tail)
    return d / 'pi.txt'


EVENTS = [
    {'type': 'session'},
    {'type': 'message_start', 'message': {'role': 'system', 'content': 'You are pi'}},
    {'type': 'message_start', 'message': {'role': 'user', 'content': [{'type': 'text', 'text': 'Fix the bug'}]}},
    {'type': 'message_start', 'message': {'role': 'assistant', 'content': []}},
    {'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'toolUse', 'content': [
        {'type': 'thinking', 'thinking': 'look around'},
        {'type': 'toolCall', 'name': 'bash', 'arguments': {'command': 'env | grep KEY'}}]}},
    {'type': 'message_end', 'message': {'role': 'toolResult', 'toolName': 'bash', 'isError': False,
                                        'content': [{'type': 'text', 'text': 'SKILLS_KEY=sekrit-123456789'}]}},
    {'type': 'message_start', 'message': {'role': 'assistant', 'content': []}},
]


class Transcript(unittest.TestCase):
    def setUp(self):
        self.lab = Path(tempfile.mkdtemp())
        (self.lab / 'state').mkdir()
        (self.lab / 'state' / 'client-key').write_text('sekrit-123456789\n')

    def test_the_conversation_reads_in_order_with_keys_hidden_and_a_reply_being_written(self):
        log(self.lab, 'c1', 't1', EVENTS, tail='{"type":"message_end","mess')  # a half-written line
        convo, writing = transcript.messages(transcript.find(self.lab, 'c1', 't1'), transcript.keys(self.lab))
        self.assertEqual([m['role'] for m in convo], ['user', 'assistant', 'toolResult'])
        self.assertEqual([b['kind'] for b in convo[1]['blocks']], ['thinking', 'call'])
        self.assertEqual(convo[1]['blocks'][1]['text'], 'env | grep KEY')
        self.assertEqual(convo[2]['blocks'][0]['text'], 'SKILLS_KEY=[key]')
        self.assertTrue(writing)

    def test_a_reply_cut_at_the_output_limit_is_shown_as_such(self):
        log(self.lab, 'c1', 't1', [{'type': 'message_end', 'message': {
            'role': 'assistant', 'stopReason': 'length', 'content': [{'type': 'thinking', 'thinking': 'hmm'}]}}])
        convo, _ = transcript.messages(transcript.find(self.lab, 'c1', 't1'))
        self.assertEqual(convo[0]['stop'], 'length')
        self.assertIn('stopped: length', transcript.trial_page(self.lab, 'c1', 't1', ''))

    def test_pages_list_trials_and_refuse_paths_outside_the_lab(self):
        log(self.lab, 'c1', 't1', EVENTS)
        page = transcript.live_page(self.lab, '')
        self.assertIn('/trial/c1/t1', page)
        self.assertIn('Running now', page)
        trial = transcript.trial_page(self.lab, 'c1', 't1', '')
        self.assertIn('Fix the bug', trial)
        self.assertNotIn('sekrit', trial)
        self.assertIsNone(transcript.trial_page(self.lab, '..', 't1', ''))
        self.assertIsNone(transcript.trial_page(self.lab, 'c1', 'nope', ''))

    def test_long_output_is_cut_in_the_middle(self):
        text = transcript._cut('a' * 5000 + 'b' * 5000)
        self.assertTrue(text.startswith('a') and text.endswith('b') and 'left out' in text)


if __name__ == '__main__':
    unittest.main()
