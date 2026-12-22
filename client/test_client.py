import json
import unittest

import httpx

from personal_harness_client import Harness, HarnessError


class ClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.requests = []
        self.responses = []

        def send(request):
            self.requests.append(request)
            self.assertEqual(request.url.host, '127.0.0.1')
            self.assertEqual(request.headers['authorization'], 'Bearer ' + 'x' * 32)
            return httpx.Response(200, json=self.responses.pop(0))

        self.client = Harness('x' * 32, transport=httpx.MockTransport(send))

    async def test_forward(self):
        for path in ('//other.host', 'api/../secret', 'api/browser/manual/input', 'api/%2e%2e', 'oauth'):
            with self.assertRaises(HarnessError):
                await self.client.forward('GET', path)
        self.responses.append({})
        await self.client.forward('GET', 'api/workflows', b'q=a%20b')
        self.assertEqual(str(self.requests[0].url), 'http://127.0.0.1:8788/api/workflows?q=a%20b')

    def test_voice(self):
        self.responses.extend([{'status': 'queued'}, {'status': 'succeeded', 'assistantMessageId': 'abc'},
                               {'content': 'answer'}])
        self.assertEqual(self.client.ask('hello', lambda: True), 'answer')
        body = json.loads(self.requests[0].content)
        self.assertEqual(body['sessionId'], 'legacy')
        self.assertNotIn('modelId', body)
        self.assertEqual(self.requests[1].url.path, '/api/chat-turns/' + body['requestId'])
        self.assertEqual(self.requests[2].url.path, '/api/chat-sessions/legacy/messages/abc')

    def test_cancel(self):
        self.responses.extend([{'status': 'running'}, {}])
        states = iter([True, False, False])
        self.assertEqual(self.client.ask('hello', lambda: next(states)), '')
        self.assertTrue(self.requests[-1].url.path.endswith('/cancel'))

    def test_dashboard_receipt(self):
        self.responses.extend([{'call': {'id': 'abc', 'name': 'system_status', 'arguments': {}}}, {'closed': True}])
        self.client.serve('turn', 'test', lambda name, args: {'ok': True, 'cpuPercent': 10}, lambda: True)
        self.assertEqual(json.loads(self.requests[1].content), {
            'key': 'test', 'id': 'abc', 'result': {'ok': True, 'cpuPercent': 10}})
