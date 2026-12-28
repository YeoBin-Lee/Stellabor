import os as _os; _os.environ["STELLABOR_NO_CONNECTOR"] = "1"   # tests never call the real Google connector (claude)
import json
import unittest
from unittest.mock import patch
import agent_bridge as b


class BridgeTests(unittest.TestCase):
    def test_claude_auth_failure_is_not_success(self):
        raw = json.dumps({'type': 'result', 'subtype': 'success', 'is_error': True,
                          'result': '401 OAuth expired'})
        self.assertFalse(b.parse_result('claude', raw, 0)[0])

    def test_codex_requires_completed_turn(self):
        raw = json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'partial'}})
        self.assertFalse(b.parse_result('codex', raw, 0)[0])
        self.assertEqual(b.parse_result('codex', raw + '\n' + json.dumps({'type': 'turn.completed'}), 0)[:2], (True, 'partial'))
        self.assertFalse(b.parse_result('codex', raw + '\n' + json.dumps({'type': 'turn.failed'}), 0)[0])

    def test_bad_output_and_exit_code(self):
        for p in b.PROVIDERS:
            self.assertFalse(b.parse_result(p, 'not json', 0)[0])
            self.assertFalse(b.parse_result(p, '{}', 1)[0])

    def test_path_traversal_rejected(self):
        for name in ('../outside', 'a/b', '', 'x' * 81):
            with self.assertRaises(ValueError):
                b.thread_path(name)

    def test_recursive_invocation_rejected(self):
        with patch.dict('os.environ', {'STELLABOR_BRIDGE_ACTIVE': '1'}):
            with self.assertRaises(ValueError):
                b.send('claude', 'nested')


if __name__ == '__main__':
    unittest.main()
