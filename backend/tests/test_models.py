import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from harness.agents.capabilities import AgentCapabilities
from harness.agents.runner import run_assistant
from harness.core.config import Config
from harness.integrations.models import catalog, proxy_url, selected_config
from harness.knowledge.sessions import ChatSessions
from harness.persistence.chat_turns import ChatTurns
from harness.persistence.store import LocalStore


class ModelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = Config(root=Path('.'), data_dir=Path('.'), litellm_base_url='http://proxy.test/v1', litellm_api_key='private-proxy-key')

    async def test_catalog_discovers_provider_aliases_without_secrets(self):
        def respond(request):
            self.assertEqual(str(request.url), 'http://proxy.test/v1/models')
            self.assertEqual(request.headers['authorization'], 'Bearer private-proxy-key')
            return httpx.Response(200, json={'data': [{'id': 'opencode-alpha'}, {'id': 'chatgpt-beta'}, {'id': 'other'}]})
        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch('harness.integrations.models.httpx.AsyncClient', return_value=client):
            result = await catalog(self.config)
        self.assertEqual([item['provider'] for item in result['models']], ['OpenAI', 'ChatGPT', 'OpenCode', 'LiteLLM'])
        self.assertFalse(result['models'][0]['configured'])
        self.assertNotIn('private-proxy-key', json.dumps(result))
        self.assertFalse(result['models'][1]['supportsResearch'])

    async def test_discovery_errors_hide_proxy_response_and_credentials(self):
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(500, text='private-proxy-key')))
        with patch('harness.integrations.models.httpx.AsyncClient', return_value=client):
            with self.assertRaisesRegex(ValueError, '^LiteLLM model discovery failed'):
                await catalog(self.config)

    def test_urls_and_native_restriction(self):
        self.config.litellm_base_url = 'http://proxy.test'
        self.assertEqual(proxy_url(self.config), 'http://proxy.test/v1')
        for value in ['https://user:password@proxy.test', 'file:///tmp/proxy', 'https://proxy.test?key=secret']:
            self.config.litellm_base_url = value
            with self.assertRaises(ValueError): proxy_url(self.config)
        with self.assertRaises(ValueError): selected_config(self.config, 'another-native-model')

    def test_turn_selection_persists_and_idempotency_checks_it(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'test.sqlite'
            store = LocalStore(path)
            turns = ChatTurns(store, ChatSessions(store))
            turns.accept('first', 'legacy', 'One', model_id='litellm:opencode-alpha')
            turns.accept('second', 'legacy', 'Two')
            store.close()
            store = LocalStore(path)
            try:
                turns = ChatTurns(store, ChatSessions(store))
                self.assertEqual(turns.next_queued()['modelId'], 'litellm:opencode-alpha')
                with self.assertRaises(ValueError): turns.accept('first', 'legacy', 'One')
                self.assertEqual(turns.get('second')['modelId'], 'gpt-6-luna')
            finally:
                store.close()

    async def test_sdk_chat_completions_routes_function_tools(self):
        requests = []
        def respond(request):
            self.assertEqual(str(request.url), 'http://proxy.test/v1/chat/completions')
            payload = json.loads(request.content)
            requests.append(payload)
            self.assertEqual(payload['model'], 'opencode-alpha')
            self.assertNotIn('web_search', json.dumps(payload.get('tools', [])))
            if len(requests) == 1:
                message = dict(role='assistant', content=None, tool_calls=[dict(id='call_1', type='function', function=dict(name='remember', arguments='{"text":"Test preference"}'))])
                finish = 'tool_calls'
            else:
                self.assertTrue(any(item['role'] == 'tool' for item in payload['messages']))
                message = dict(role='assistant', content='Saved')
                finish = 'stop'
            return httpx.Response(200, json=dict(id='response', object='chat.completion', created=1, model='opencode-alpha', choices=[dict(index=0, message=message, finish_reason=finish)], usage=dict(prompt_tokens=1, completion_tokens=1, total_tokens=2)))
        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        remembered = []
        config = selected_config(self.config, 'litellm:opencode-alpha')
        with patch('harness.agents.runner.ModelClient', return_value=client):
            result = await run_assistant(config, 'Remember this', '', AgentCapabilities(remember=remembered.append, web_search=True))
        self.assertEqual(result, 'Saved')
        self.assertEqual(remembered, ['Test preference'])
        self.assertEqual(len(requests), 2)


class ModelRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from tests import test_runtime
        await test_runtime.RuntimeTests.asyncSetUp(self)
        self.config.litellm_base_url = 'http://proxy.test/v1'
        self.config.litellm_api_key = 'private-proxy-key'
        self.seen = []
        self.runtime.discovered_model_ids = {'litellm:chatgpt-beta', 'litellm:opencode-alpha'}

    async def asyncTearDown(self):
        from tests import test_runtime
        await test_runtime.RuntimeTests.asyncTearDown(self)

    async def runner(self, config, prompt, context, caps):
        self.seen.append(config.model)
        caps.on_usage(1, 1)
        return 'Synthetic result'

    async def test_chatgpt_without_api_key_pins_research_and_reports(self):
        self.config.api_key = ''
        account = 'litellm:account/chatgpt-example'
        with patch('harness.integrations.models.SOCKET') as socket, patch('harness.integrations.models.catalog', return_value=dict(models=[dict(id=account, configured=True)])):
            socket.is_socket.return_value = True
            response = await self.runtime.dispatch('GET', '/api/models')
            self.assertEqual(json.loads(response.body)['defaultModelId'], account)
            self.assertTrue(json.loads((await self.runtime.dispatch('GET','/api/chat-sessions')).body)['modelConfigured'])
            turn, waiter = self.runtime.submit_chat(dict(requestId='account-report', message='Do deep research on batteries with examples'))
            await waiter
            graph = self.runtime.store.list_workflows()[0]
            self.assertEqual(graph['modelId'], account)
            self.runtime.store.set_setting('defaultModelId', 'litellm:opencode-alpha')
            for node in graph['nodes']:
                task = self.runtime.store.get_task(graph['id']+':'+node['id'])
                self.assertEqual(task['modelId'],account)
                await self.runtime.run_task(task)
                self.assertEqual(self.runtime.store.get_task(task['id'])['status'],'completed')
            self.runtime.advance_workflows()
            self.assertEqual(self.seen,[account]*4)
            view = self.runtime.workflow_view(graph)
            self.assertTrue(view['reportPath'].endswith('.md'))
            self.assertEqual(self.runtime.chat_turns.get(turn['id'])['status'],'succeeded')

    async def test_default_jobs_delegation_occurrences_and_retry_keep_origin(self):
        route = 'litellm:opencode-alpha'
        with patch('harness.integrations.models.catalog',return_value=dict(models=[dict(id=route, configured=True)])):
            changed = await self.runtime.dispatch('PUT','/api/models/default',dict(modelId=route))
            self.assertEqual(json.loads(changed.body)['defaultModelId'],route)
            response = await self.runtime.dispatch('POST','/api/tasks',dict(prompt='Check options'))
            parent = json.loads(response.body)
            self.assertEqual(parent['modelId'],route)
            plan = self.runtime.create_schedule(dict(prompt='Check schedule', runAt=1999999999999))
            workflow = self.runtime.create_workflow(dict(prompt='Evaluate designs'))
            invalid = await self.runtime.dispatch('PUT','/api/models/default',dict(modelId='litellm:unknown'))
            self.assertEqual(invalid.status_code,400)
            self.assertEqual(self.runtime.default_model,route)
            await self.runtime.dispatch('PUT','/api/models/default',dict(modelId='gpt-6-luna'))
        store = self.runtime.store
        child = store.create_delegated_task(parent['id'],'Compare results')
        occurrence = store.dispatch_occurrence(plan['id'], 2000000000000, None)
        for job in [child, occurrence, *store.workflow_tasks(workflow['id'])]:
            self.assertEqual(job['modelId'],route)
        await self.runtime.run_task(child)
        await self.runtime.run_task(occurrence)
        self.assertEqual(self.seen,[route,route])
        store.update_task(parent['id'],dict(status='running'))
        store.update_task(parent['id'],dict(status='failed',error='Test retry'))
        self.runtime.retry_task(parent['id'])
        self.assertEqual(store.get_task(parent['id'])['modelId'],route)

    async def test_chat_created_job_ignores_model_override_in_tool_arguments(self):
        route = 'litellm:opencode-alpha'
        async def runner(config, prompt, context, caps):
            if not caps.read_only:
                await caps.operate('workflow', json.dumps(dict(action='create',prompt='Check model',modelId='gpt-6-luna')))
                await caps.operate('delegate', json.dumps(dict(prompt='Second opinion',modelId='gpt-6-luna')))
            caps.on_usage(1,1)
            return 'Created'
        self.runtime.runner = runner
        _, waiter = self.runtime.submit_chat(dict(requestId='team',message='Use specialists',modelId=route))
        await waiter
        graphs = self.runtime.store.list_workflows()
        self.assertEqual(len(graphs),2)
        for graph in graphs:
            self.assertEqual(graph['modelId'],route)
            self.assertTrue(all(t['modelId']==route for t in self.runtime.store.workflow_tasks(graph['id'])))

    async def test_queued_turns_keep_their_own_models(self):
        first, waiter = self.runtime.submit_chat(dict(requestId='proxy', message='Hello', modelId='litellm:chatgpt-beta'))
        second, next_waiter = self.runtime.submit_chat(dict(requestId='native', message='Hello again'))
        await waiter
        await next_waiter
        self.assertEqual(self.seen, ['litellm:chatgpt-beta', 'gpt-6-luna'])
        self.assertEqual(self.runtime.chat_turns.get(first['id'])['modelId'], 'litellm:chatgpt-beta')
        self.assertEqual(self.runtime.chat_turns.get(second['id'])['status'], 'succeeded')

    async def test_proxy_research_fails_without_dispatch_or_fallback(self):
        turn, waiter = self.runtime.submit_chat(dict(requestId='research', message='Do deep research on batteries', modelId='litellm:opencode-alpha'))
        await waiter
        result = self.runtime.chat_turns.get(turn['id'])
        self.assertEqual(result['status'], 'failed')
        self.assertIn('unavailable for LiteLLM', result['error'])
        self.assertEqual(self.seen, [])
        self.assertEqual(self.runtime.store.list_workflows(), [])

    async def test_unknown_proxy_alias_is_rejected_on_both_chat_routes(self):
        for route in ('/api/chat', '/api/chat-turns'):
            with patch('harness.integrations.models.catalog', return_value=dict(models=[dict(id='litellm:known', configured=True)])):
                response = await self.runtime.dispatch('POST', route, dict(requestId='unknown', message='Hello', modelId='litellm:unknown'))
            self.assertEqual(response.status_code, 400)
            self.assertIsNone(self.runtime.chat_turns.get('unknown'))
        self.assertEqual(self.seen, [])

    async def test_existing_proxy_turn_retry_does_not_require_discovery(self):
        body = dict(requestId='retry', message='Hello', modelId='litellm:chatgpt-beta')
        turn, waiter = self.runtime.submit_chat(body)
        await waiter
        with patch('harness.integrations.models.catalog', side_effect=AssertionError('must not discover')):
            await self.runtime.validate_chat_model(body)
            retried, _ = self.runtime.submit_chat(body)
        self.assertEqual(retried['id'], turn['id'])
        self.assertEqual(self.seen, ['litellm:chatgpt-beta'])
