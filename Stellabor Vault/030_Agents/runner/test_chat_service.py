import os as _os; _os.environ["STELLABOR_NO_CONNECTOR"] = "1"   # tests never call the real Google connector (claude)
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from chat_service import ChatService


class ChatTests(unittest.TestCase):
    def make(self, send, **kwargs):
        folder = Path(tempfile.mkdtemp(prefix='stellabor-chat-test-'))
        service = ChatService(folder / 'state', send=send, artifact_dir=folder / 'artifacts', **kwargs)
        self.addCleanup(service.executor.shutdown, wait=True)
        return service

    def finished(self, service, cid):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = service.snapshot(cid)
            if not state['running']:
                return state
            time.sleep(.01)
        self.fail('Job did not finish')

    def test_parallel_and_cross_review_history(self):
        barrier = threading.Barrier(2)
        calls = []
        def send(provider, prompt, **kwargs):
            calls.append((provider, prompt, kwargs))
            barrier.wait(timeout=2)
            return dict(ok=True, status='succeeded', answer=provider + ' successful answer')
        service = self.make(send)
        cid = service.submit('First request')['conversation_id']
        state = self.finished(service, cid)
        self.assertEqual(len(calls), 4)
        self.assertIsNone(state['error'])
        self.assertEqual(state['artifact']['outcome'], 'Done')
        artifact = service.artifact_dir / Path(state['artifact']['path']).name
        content = artifact.read_text(encoding='utf-8')
        self.assertIn('type: deliverable', content)
        self.assertIn('First request', content)
        self.assertIn('claude — cross-review', content)
        self.assertIn('codex — cross-review', content)
        self.assertIn('Your part: work out', calls[0][1] if calls[0][0] == 'claude' else calls[1][1])
        self.assertTrue(all('other draft' in p for _, p, k in calls if '-review-' in k['thread']))
        service.submit('Second request', cid)
        self.finished(service, cid)
        self.assertIn('First request', calls[4][1])
        self.assertEqual(len(set(c[2]['thread'] for c in calls)), 8)

    def test_partial_failure_and_false_success(self):
        def send(provider, prompt, **kwargs):
            return dict(ok=True, status='failed', answer='misleading') if provider == 'claude' else dict(ok=True, status='succeeded', answer='valid')
        service = self.make(send)
        state = self.finished(service, service.submit('test')['conversation_id'])
        self.assertIn('claude', state['error'])
        self.assertEqual(len([m for m in state['messages'] if m['role'] == 'assistant']), 2)
        self.assertNotIn('misleading', json.dumps(state))
        self.assertEqual(state['artifact']['outcome'], 'Partly failed')

    def test_busy_and_capacity(self):
        entered, release = threading.Event(), threading.Event()
        def send(*args, **kwargs):
            entered.set()
            release.wait(3)
            return dict(ok=False, status='failed', error='test failure')
        service = self.make(send, max_jobs=1)
        cid = service.submit('test')['conversation_id']
        try:
            self.assertTrue(entered.wait(2))
            with self.assertRaisesRegex(ValueError, 'already working'):
                service.submit('same', cid)
            with self.assertRaisesRegex(ValueError, 'Too many'):
                service.submit('another')
        finally:
            release.set()
        self.finished(service, cid)

    def test_review_failure_does_not_report_success(self):
        def send(provider, prompt, **kwargs):
            if provider == 'claude' and '-review-' in kwargs['thread']:
                raise RuntimeError('authentication required')
            return dict(ok=True, status='succeeded', answer='proposal or review')
        service = self.make(send)
        state = self.finished(service, service.submit('test')['conversation_id'])
        self.assertIn('claude cross-review', state['error'])
        self.assertEqual(state['messages'][-1]['status'], 'failed')
        self.assertEqual(state['artifact']['outcome'], 'Partly failed')
        self.assertFalse(any(m['status'] == 'running' for m in state['messages']))

    def test_all_failed(self):
        service = self.make(lambda *a, **k: dict(ok=False, status='failed', error='timeout'))
        state = self.finished(service, service.submit('test')['conversation_id'])
        self.assertIn('claude', state['error'])
        self.assertIn('codex', state['error'])
        self.assertEqual(state['artifact']['outcome'], 'Failed')
        self.assertEqual(state['messages'][-1]['status'], 'failed')

    def test_restart_recovery(self):
        state = Path(tempfile.mkdtemp(prefix='stellabor-chat-recovery-'))
        (state / 'existing.json').write_text(json.dumps(dict(conversation_id='existing', running=True,
            messages=[dict(id='1', role='assistant', status='running', content='wait')])), encoding='utf-8')
        service = ChatService(state, artifact_dir=state / 'artifacts', send=lambda *a, **k: self.fail('Must not retry'))
        self.addCleanup(service.executor.shutdown, wait=True)
        result = service.snapshot('existing')
        self.assertFalse(result['running'])
        self.assertEqual(result['messages'][0]['status'], 'interrupted')
        self.assertIn('restarted', result['error'])

    def test_validation(self):
        service = self.make(lambda *a, **k: {})
        for value in ('', ' ' * 10, 'a' * 12001, None):
            with self.assertRaises(ValueError):
                service.submit(value)
        with self.assertRaises(ValueError):
            service.snapshot('../outside')

    def test_bounded_history_is_valid_json(self):
        messages = [dict(role='user', agent=None, content='older', status='succeeded'),
                    dict(role='assistant', agent='claude', content='x' * 17000, status='succeeded'),
                    dict(role='user', agent=None, content='newest', status='succeeded')]
        encoded = ChatService._history(messages)
        value = json.loads(encoded)
        self.assertLessEqual(len(encoded), 16000)
        self.assertEqual(value['omitted'], 1)
        self.assertEqual([m['content'] for m in value['messages']], ['older', 'newest'])

    def test_artifact_write_failure_is_reported(self):
        service = self.make(lambda *a, **k: dict(ok=True, status='succeeded', answer='valid'))
        service.artifact_dir.write_text('occupied', encoding='utf-8')
        state = self.finished(service, service.submit('test')['conversation_id'])
        self.assertIsNone(state['artifact'])
        self.assertIn('Could not save the output', state['error'])


if __name__ == '__main__':
    unittest.main()
