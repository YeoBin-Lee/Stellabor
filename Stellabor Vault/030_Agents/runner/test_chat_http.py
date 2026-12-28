"""Local HTTP boundary tests; model providers are always mocked."""
import os as _os; _os.environ["STELLABOR_NO_CONNECTOR"] = "1"   # tests never call the real Google connector (claude)
import http.client
import http.server
import json
import threading
import unittest
from unittest.mock import patch

import os, tempfile
os.environ.setdefault('STELLABOR_AUTH_DIR', tempfile.mkdtemp(prefix='stellabor_auth_test_'))   # does not touch the real login files
import auth
from server import Handler


class ChatHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def setUp(self):
        self.submit_patch = patch('chat_service.service.submit', return_value={
            'ok': True, 'conversation_id': 'test-thread', 'job_id': 'test-job'})
        self.snapshot_patch = patch('chat_service.service.snapshot', return_value={
            'conversation_id': 'test-thread', 'messages': [], 'running': False})
        self.submit = self.submit_patch.start()
        self.snapshot = self.snapshot_patch.start()
        self.addCleanup(self.submit_patch.stop)
        self.addCleanup(self.snapshot_patch.stop)

    def request(self, method='POST', body=b'{"message":"test"}', headers=None,
                path='/api/chat'):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port,
                                                timeout=3)
        self.addCleanup(connection.close)
        h = {'X-Stellabor-Token': auth.service_token()}   # after login: requests authenticated with the local token
        h.update(headers or {})
        connection.request(method, path, body=body, headers=h)
        response = connection.getresponse()
        return response.status, json.loads(response.read()), dict(response.getheaders())

    def test_json_submission(self):
        host = '127.0.0.1:%d' % self.server.server_port
        status, data, headers = self.request(headers={
            'Content-Type': 'application/json; charset=utf-8',
            'Origin': 'http://' + host})
        self.assertEqual(status, 202)
        self.assertTrue(data['ok'])
        self.submit.assert_called_once_with('test', None)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertNotIn('Access-Control-Allow-Origin', headers)

    def test_requires_json_content_type(self):
        for headers in ({}, {'Content-Type': 'text/plain'}):
            with self.subTest(headers=headers):
                self.assertEqual(self.request(body=b'', headers=headers)[0], 415)
        self.submit.assert_not_called()

    def test_foreign_origin(self):
        for origin in ('https://evil.example', 'null'):
            with self.subTest(origin=origin):
                self.assertEqual(self.request(body=b'', headers={
                    'Content-Type': 'application/json', 'Origin': origin})[0], 403)
        self.submit.assert_not_called()

    def test_invalid_size(self):
        for size in ('0', '-1', '100001'):
            with self.subTest(size=size):
                self.assertEqual(self.request(body=b'', headers={
                    'Content-Type': 'application/json', 'Content-Length': size})[0], 413)
        self.submit.assert_not_called()

    def test_invalid_json_and_length(self):
        for body in (b'{', b'[]', b'null', b'\xff'):
            with self.subTest(body=body):
                self.assertEqual(self.request(body=body, headers={
                    'Content-Type': 'application/json'})[0], 400)
        self.assertEqual(self.request(body=b'', headers={
            'Content-Type': 'application/json', 'Content-Length': 'invalid'})[0], 400)
        self.submit.assert_not_called()

    def test_get_snapshot(self):
        status, data, _ = self.request(method='GET', body=None,
                                      path='/api/chat?conversation_id=test-thread')
        self.assertEqual(status, 200)
        self.assertFalse(data['running'])
        self.snapshot.assert_called_once_with('test-thread')
        self.submit.assert_not_called()

    def test_rejects_malicious_host(self):
        for method in ('GET', 'POST'):
            with self.subTest(method=method):
                status, _, _ = self.request(method=method, body=b'', headers={
                    'Host': 'evil.example:%d' % self.server.server_port,
                    'Content-Type': 'application/json'})
                self.assertEqual(status, 403)
        self.submit.assert_not_called()
        self.snapshot.assert_not_called()


if __name__ == '__main__':
    unittest.main()
