import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import httpx

from harness.application.runtime import Runtime
from harness.core.config import Config
from tests.ui_acceptance import TOKEN, serve


class GatewayQueueTest(unittest.TestCase):
    def test_switch_while_reaction_is_running(self):
        started, release = threading.Event(), threading.Event()
        calls = []
        aliases = ['opencode-example', 'chatgpt-example']
        key = 'synthetic-gateway-test-key'

        class Gateway(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, data):
                body = json.dumps(data).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path != '/v1/models' or self.headers.get('Authorization') != 'Bearer '+key:
                    return self.send_error(403)
                self.respond(dict(object='list', data=[dict(id=name, object='model') for name in aliases]))

            def do_POST(self):
                if self.path != '/v1/chat/completions' or self.headers.get('Authorization') != 'Bearer '+key:
                    return self.send_error(403)
                data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                model = data['model']
                calls.append(model)
                message = dict(role='assistant', content='Second answer')
                reason = 'stop'
                if model == aliases[0]:
                    if not any(tool['function']['name'] == 'react_to_message' for tool in data['tools']):
                        return self.send_error(400)
                    started.set()
                    release.wait(15)
                    reason = 'tool_calls'
                    function = dict(name='react_to_message', arguments=json.dumps(dict(reaction='thumbs_up')))
                    message = dict(role='assistant', content=None, tool_calls=[
                        dict(id='call_reaction', type='function', function=function)])
                self.respond(dict(id='chatcmpl-example', object='chat.completion', created=int(time.time()), model=model,
                                  choices=[dict(index=0, message=message, finish_reason=reason)],
                                  usage=dict(prompt_tokens=10, completion_tokens=4, total_tokens=14)))

        def factory(config, store):
            store.set_setting('nightlyDreamEnabled', False)
            return Runtime(config, store=store)

        with ThreadingHTTPServer(('127.0.0.1', 0), Gateway) as server, tempfile.TemporaryDirectory() as directory:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                root = Path(directory)
                config = Config(root=root, data_dir=root/'.assistant', port=0, token=TOKEN, encryption_secret=TOKEN,
                                litellm_base_url=f'http://127.0.0.1:{server.server_port}/v1', litellm_api_key=key)
                with serve(config, factory) as origin, httpx.Client(base_url=origin+'/api/',
                        headers={'Authorization':'Bearer '+TOKEN}, trust_env=False, timeout=15) as api:
                    models = api.get('models').raise_for_status()
                    self.assertNotIn(key, models.text)
                    def submit(alias):
                        response = api.post('chat-turns', json=dict(message='Test '+alias, sessionId='legacy',
                                            requestId=str(uuid4()), modelId='litellm:'+alias))
                        self.assertEqual(response.status_code, 202, response.text)
                        return response.json()
                    first = submit(aliases[0])
                    try:
                        self.assertTrue(started.wait(10), api.get('chat-turns/'+first['id']).text)
                        second = submit(aliases[1])
                        self.assertEqual(second['status'], 'queued')
                    finally:
                        release.set()
                    for idx, turn in enumerate([first, second]):
                        deadline = time.monotonic()+15
                        while time.monotonic() < deadline:
                            result = api.get('chat-turns/'+turn['id']).raise_for_status().json()
                            if result['status'] not in ('queued','running'):
                                break
                            time.sleep(0.05)
                        self.assertEqual(result['status'], 'succeeded', result)
                        self.assertEqual(result['modelId'], 'litellm:'+aliases[idx])
                        self.assertEqual(result['context']['reportedModel'], aliases[idx])
                        self.assertEqual(bool(result['assistantMessageId']), bool(idx))
                    self.assertEqual(calls, aliases)
            finally:
                release.set()
                server.shutdown()
                thread.join(5)
