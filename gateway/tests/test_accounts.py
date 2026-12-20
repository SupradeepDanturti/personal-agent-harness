import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import accounts


class AccountServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_provider_errors_are_sanitized(self):
        with patch.object(accounts.login, 'model_ids', return_value=('example',)), patch('litellm.aresponses') as call:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=accounts.app), base_url='http://test') as api:
                for status, expected in [(401, 401), (404, 404), (400, 422), (429, 429), (504, 503), (None, 502)]:
                    error = RuntimeError('private provider body')
                    error.status_code = status
                    call.side_effect = error
                    response = await api.post('/v1/responses', json=dict(model='chatgpt-example', input='Research'))
                    self.assertEqual(response.status_code, expected)
                    self.assertNotIn('private', response.text)

    async def test_chatgpt_search_forwards_only_supported_parameters(self):
        with patch.object(accounts.login, 'model_ids', return_value=('example', 'second')), patch('litellm.aresponses', new_callable=AsyncMock) as call:
            call.return_value.model_dump = lambda **kwargs: dict(model='example',output=[],status='completed')
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=accounts.app), base_url='http://test') as api:
                request = dict(model='chatgpt-example', input='Research', tools=[dict(type='web_search')],
                               include=['web_search_call.action.sources'], api_key='untrusted',api_base='https://wrong.invalid')
                response = await api.post('/v1/responses',json=request)
                self.assertEqual(response.status_code,200)
                self.assertEqual(call.call_args.kwargs['model'],'chatgpt/example')
                self.assertEqual(call.call_args.kwargs['include'],request['include'])
                self.assertNotIn('api_key',call.call_args.kwargs)
                self.assertNotIn('api_base',call.call_args.kwargs)
                request['tools'] = [dict(type='computer_use_preview')]
                self.assertEqual((await api.post('/v1/responses',json=request)).status_code,400)
                request.update(model='chatgpt-second', tools=[dict(type='web_search')])
                self.assertEqual((await api.post('/v1/responses',json=request)).status_code,200)
                self.assertEqual(call.call_args.kwargs['model'],'chatgpt/second')
                request['model'] = 'chatgpt-disconnected'
                self.assertEqual((await api.post('/v1/responses',json=request)).status_code,404)
                self.assertEqual(call.await_count,2)

    async def test_opencode_key_lifecycle_and_model_routing(self):
        key = "test-only-personal-key"
        async def upstream(url):
            if 'console/api' in url:
                return httpx.Response(200, request=httpx.Request('GET',url), json={
                    provider: {'models':{'example': {}}} for provider in ('opencode','opencode-go')})
            go = '/go/' in url
            def item(name):
                return dict(id=name, type='chat', api={'chat-completions':dict(base_url=accounts.GO_BASE if go else accounts.OPENCODE_BASE)},
                            capabilities=dict(tools=dict(supported=True)), cost=dict(text=dict(input=dict(price=1))))
            return httpx.Response(200, request=httpx.Request('GET',url), json={'data':[item('example'),item('denied')]})

        with tempfile.TemporaryDirectory() as folder, patch.object(accounts, 'account_file', Path(folder)/'opencode.json'):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=accounts.app), base_url='http://test') as api:
                with patch('accounts.httpx.AsyncClient') as factory:
                    client = factory.return_value.__aenter__.return_value
                    client.get = AsyncMock(side_effect=upstream)
                    result = await api.post('/accounts/opencode', json=dict(action='connect',key=key))
                    self.assertEqual(result.json()['opencode'], dict(connected=True, count=2))
                    self.assertNotIn(key,result.text)
                    self.assertEqual(factory.call_args.kwargs['headers']['Authorization'], 'Bearer '+key)
                    client.get = AsyncMock(side_effect=ValueError(key))
                    failed = await api.post('/accounts/opencode', json=dict(action='connect',key='invalid-value'))
                    self.assertEqual(failed.status_code,400)
                    self.assertNotIn(key,failed.text)
                catalog = (await api.get('/v1/models')).json()['data']
                self.assertEqual([m['id'] for m in catalog], ['opencode-credits-example', 'opencode-go-example'])
                with patch('litellm.acompletion', new_callable=AsyncMock) as call:
                    call.return_value.model_dump = lambda **kwargs: {'choices': []}
                    for model, endpoint in zip(catalog, [accounts.OPENCODE_BASE, accounts.GO_BASE]):
                        reply = await api.post('/v1/chat/completions', json=dict(model=model['id'],api_base='https://wrong.invalid',messages=[]))
                        self.assertEqual(reply.status_code,200)
                        self.assertEqual(call.call_args.kwargs['api_base'],endpoint)
                        self.assertEqual(call.call_args.kwargs['api_key'],key)
                result = await api.post('/accounts/opencode', json=dict(action='disconnect'))
                self.assertFalse(result.json()['opencode']['connected'])
                self.assertFalse(accounts.account_file.exists())
                self.assertEqual((await api.post('/v1/chat/completions',json=dict(model=catalog[0]['id']))).status_code,401)
