import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from harness.agents.capabilities import AgentCapabilities
from harness.agents.runner import ModelRequestError, run_assistant
from harness.agents.research import html_followup, requests_research
from tests import test_runtime
from tests.offline_loop import OfflineAsyncCase


class ResearchTests(OfflineAsyncCase):
    asyncSetUp = test_runtime.RuntimeTests.asyncSetUp
    asyncTearDown = test_runtime.RuntimeTests.asyncTearDown
    request = test_runtime.RuntimeTests.request
    runner = test_runtime.RuntimeTests.runner

    async def finish_stages(self):
        for _ in range(6):
            await self.runtime.tick()
            if self.runtime.active:
                await asyncio.gather(*list(self.runtime.active.values()))
            await asyncio.sleep(0)

    async def test_verifier_retry_reserves_separate_usage(self):
        attempts = []
        async def runner(config, prompt, context, caps):
            if caps.research_stage == 'verify':
                attempts.append((config.model, prompt, context, caps.read_only))
                if len(attempts) == 1:
                    raise ModelRequestError(503)
            caps.on_usage(1, 2)
            return 'Notes'
        self.runtime.runner = runner
        await self.request('/chat', {'message': 'Deep research on public parks'})
        await self.finish_stages()
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        self.assertTrue(attempts[0][-1])
        rows = self.runtime.store.db.execute('SELECT status,input_tokens,reserved_tokens FROM usage').fetchall()
        self.assertEqual([r[0] for r in rows].count('completed'), 4)
        self.assertEqual([r[0] for r in rows].count('failed'), 1)
        self.assertTrue(all(r[1] == r[2] for r in rows if r[0] == 'failed'))

    async def test_verifier_stops_after_second_temporary_failure(self):
        stages = []
        async def runner(config, prompt, context, caps):
            stages.append(caps.research_stage)
            if caps.research_stage == 'verify':
                raise ModelRequestError(503)
            caps.on_usage(1, 2)
            return 'Notes'
        self.runtime.runner = runner
        await self.request('/chat', {'message': 'Deep research on public parks'})
        await self.finish_stages()
        self.assertEqual(stages.count('verify'), 2)
        self.assertNotIn('answer', stages)
        self.assertFalse(any(e['type'] == 'artifact.written' for e in self.runtime.store.list_events()))

    async def test_account_failure_attribution(self):
        import httpx
        from dataclasses import replace
        config = replace(self.config, model='litellm:account/chatgpt-example', litellm_api_key='local',
                         litellm_base_url='http://localhost/v1')
        caps = AgentCapabilities(read_only=True, research_stage='verify')
        for status, cause in [(401, 'access'), (404, 'model unavailable'), (422, 'input'),
                              (429, 'quota'), (502, 'failed'), (503, 'temporarily')]:
            models = []
            def respond(request):
                models.append(json.loads(request.content)['model'])
                return httpx.Response(status, json={'error': 'private user content'})
            with patch('harness.integrations.models.SOCKET'), patch(
                    'harness.integrations.models.account_transport', return_value=httpx.MockTransport(respond)):
                with self.assertLogs('openai.agents', level='ERROR') as logs, self.assertRaisesRegex(ModelRequestError, cause) as caught:
                    await run_assistant(config, 'Research', '', caps)
            self.assertEqual(models, ['chatgpt-example'])
            self.assertNotIn('private', str(caught.exception))
            self.assertNotIn('private', str(logs.output))
            self.assertEqual(caught.exception.transient, status == 503)

    async def test_explicit_intent(self):
        for phrase in ('write it in html', 'artifact I mean in html format', 'Convert that report into HTML please'):
            self.assertTrue(html_followup(phrase), phrase)
        for phrase in ('Build a new HTML project', 'Make a new report in HTML', 'Convert this report to HTML and rewrite the examples',
                       'Turn the pathlib report into an HTML dashboard', 'Explain HTML', 'No HTML please', 'Write it in HTML about a different subject', 'Do not export HTML'):
            self.assertFalse(html_followup(phrase), phrase)
        for phrase in ('What kind and how? "A game on Steam"\nresearch on this. deep research with examples',
                       'Can you do in-depth research on battery recycling?', 'Please research this thoroughly'):
            self.assertTrue(requests_research(phrase), phrase)
        for phrase in ('Explain how deep research works.', 'Do not do deep research on this.',
                       'Deep research on travel. No web searches.', 'Translate "deep research on parks"',
                       '> Deep research on sales', 'Deep research failed again', 'What is the price?', 'Write a quick summary.'):
            self.assertFalse(requests_research(phrase), phrase)

    async def test_incomplete_research_settles_usage_without_publishing(self):
        from agents.items import ModelResponse
        from agents.usage import Usage
        usage = Usage(input_tokens=12, output_tokens=6000)
        response = ModelResponse(output=[
            {'type': 'web_search_call', 'id': 'ws_1', 'status': 'completed', 'action': {
                'type': 'search', 'query': 'test', 'sources': [{'type': 'url', 'url': 'https://example.org/'}]}},
            {'type': 'message', 'id': 'msg_1', 'role': 'assistant', 'content': [], 'status': 'incomplete'}],
            usage=usage, response_id=None)
        run = SimpleNamespace(context_wrapper=SimpleNamespace(usage=usage),
                              raw_responses=[response], final_output='partial')
        client = SimpleNamespace(close=AsyncMock())
        evidence, tokens = [], []
        caps = AgentCapabilities(research_stage='verify', read_only=True, web_search=True,
                                 on_usage=lambda i, o: tokens.append(o), on_evidence=evidence.extend)
        with patch('agents.Runner.run', AsyncMock(return_value=run)), patch('openai.AsyncOpenAI', return_value=client):
            with self.assertRaisesRegex(ValueError, 'cut short'):
                await run_assistant(self.config, 'Research', '', caps)
        self.assertEqual(tokens, [6000])
        self.assertEqual(evidence, ['https://example.org/'])

    async def test_routing_preserves_queue_and_delivers_one_report(self):
        stages = []
        async def runner(config, prompt, context, caps):
            caps.on_usage(2, 4)
            if not caps.research_stage:
                self.assertEqual(prompt, 'Follow-up marker')
                return 'Continuing'
            stages.append(caps.research_stage)
            self.assertTrue(caps.read_only)
            self.assertIsNone(caps.operate)
            self.assertIn('Earlier topic', context)
            self.assertIn('Selected reference', context)
            self.assertNotIn('Follow-up marker', context)
            self.assertNotIn('Unrelated chat', context)
            self.assertEqual(caps.web_search, caps.research_stage != 'answer')
            if caps.research_stage == 'answer':
                self.assertIn('verified facts', prompt)
                self.assertIn('https://example.org/', prompt)
                return '# Report\n\n[Source](https://example.org/)\n[Guessed](https://example.org/wrong)'
            caps.on_evidence(['https://example.org/'])
            return 'verified facts' if caps.research_stage == 'verify' else 'research'
        self.runtime.runner = runner
        session = self.runtime.chats.create({})['id']
        self.runtime.store.add_message('user', 'Earlier topic', session_id=session)
        self.runtime.store.add_message('user', 'Unrelated chat')
        await self.request('/chat-sessions/'+session+'/attachments',
                           dict(requestId='source', name='notes.md', content='Selected reference'))
        body = {'sessionId': session, 'message': 'Deep research with examples', 'requestId': 'study',
                'attachmentIds': ['source']}
        status, first = await self.request('/chat', body)
        self.assertEqual(status, 200, first)
        self.assertIn('research team', first['message'])
        self.assertEqual((await self.request('/chat', body))[1], first)
        self.assertEqual(len(self.runtime.store.list_workflows()), 1)
        status, follow = await self.request('/chat', {'message': 'Follow-up marker', 'sessionId': session})
        self.assertEqual(follow['message'], 'Continuing')
        path = f'/chat-sessions/{session}/messages'
        job = (await self.request(path))[1]['messages'][2]['research']
        self.assertEqual(job['status'], 'queued')
        self.assertIsNone(job['reportPath'])
        await self.finish_stages()
        job = (await self.request(path))[1]['messages'][2]['research']
        self.assertEqual(job['status'], 'completed')
        self.assertEqual(stages, ['specialist-1', 'specialist-2', 'verify', 'answer'])
        workflow = (await self.request('/workflows/'+job['workflowId']))[1]
        self.assertEqual(workflow['reportPath'], job['reportPath'])
        self.assertIn('[Source](https://example.org/)', workflow['result'])
        self.assertNotIn('/wrong', workflow['result'])
        self.assertEqual((await self.runtime.workspace.read(job['reportPath']))['content'], workflow['result'])
        self.assertEqual(len([e for e in self.runtime.store.list_events() if e['type']=='artifact.written']), 1)

    async def test_html_followup_uses_full_report_without_new_model_calls(self):
        calls = []
        async def runner(config, prompt, context, caps):
            calls.append(caps.research_stage)
            caps.on_usage(1, 1)
            if caps.research_stage == 'answer':
                return '# Report\n\n' + 'word ' * 2400 + '\n\n| Item | Cost |\n|---|---|\n| Last row | $12 |\n\n<script>unsafe()</script>'
            return 'Notes'
        self.runtime.runner = runner
        session = self.runtime.chats.create({})['id']
        await self.request('/chat', {'sessionId': session, 'message': 'Deep research with examples'})
        await self.finish_stages()
        self.runtime.store.add_message('assistant', '```html\n<html>truncated', session_id=session)
        for index, prompt in enumerate(('write it in html', 'artifact I mean in html format')):
            body = {'sessionId': session, 'message': prompt, 'requestId': f'conversion-{index}'}
            status, first = await self.request('/chat', body)
            self.assertEqual(status, 200, first)
            self.assertIn('converting', first['message'])
            self.assertEqual((await self.request('/chat', body))[1], first)
            await self.finish_stages()
            page = (await self.request('/chat-sessions/'+session+'/messages'))[1]
            job = page['messages'][-1]['research']
            self.assertTrue(job['reportPath'].endswith('.html'))
            html = (await self.runtime.workspace.read(job['reportPath']))['content']
            self.assertIn('<td>Last row</td>', html)
            self.assertNotIn('<script>', html)
            self.assertTrue(html.endswith('</html>'))
        self.assertEqual(len(calls), 4)
        await self.request('/chat', {'message': 'write it in html'})
        self.assertIsNone(calls[-1])

    async def test_named_html_conversion_and_reply(self):
        markdown = '# Pathlib\n\n[Example one](https://example.org/a)\n\n[Example two](https://example.org/b)'
        async def runner(config, prompt, context, caps):
            if caps.research_stage:
                if caps.research_stage == 'answer':
                    return markdown if 'pathlib' in prompt else '# Parks'
                caps.on_evidence(['https://example.org/a', 'https://example.org/b'])
            return 'Notes'
        self.runtime.runner = runner
        session = self.runtime.chats.create({})['id']
        async def chat(message, **kwargs):
            return (await self.request('/chat', dict(sessionId=session, message=message, **kwargs)))[1]['message']
        async def last():
            return (await self.request(f'/chat-sessions/{session}/messages'))[1]['messages'][-1]
        named = ('Please turn the pathlib research report from this chat into a readable HTML artifact '
                 'with both examples and the original links. Keep the Markdown original. Let me open it here.')
        direct = 'Convert this report to HTML.'
        await chat('Deep research on Python pathlib')
        self.assertIn('queued', await chat(named))
        await self.finish_stages()
        original = (await self.request(f'/chat-sessions/{session}/messages'))[1]['messages'][1]
        source = original['research']['reportPath']
        await chat('Deep research on parks')
        await self.finish_stages()
        self.assertIn('converting', await chat(direct))
        await self.finish_stages()
        markdown += '\n\nEdited after publication'
        await self.runtime.workspace.write(source, markdown)
        for _ in range(5):
            await chat('Discuss something else')
        self.assertIn('Which report', await chat(direct))
        self.assertIn('could not find', (await self.request('/chat', {'message': named}))[1]['message'])
        for message, options in [(named, {}), (direct, dict(replyToMessageId=original['id']))]:
            self.assertIn('converting', await chat(message, **options))
            await self.finish_stages()
            path = (await last())['research']['reportPath']
            self.assertTrue(path.endswith('.html'))
            html = (await self.runtime.workspace.read(path))['content']
            self.assertIn('Edited after publication', html)
            self.assertIn('href="https://example.org/a">Example one', html)
            self.assertIn('href="https://example.org/b">Example two', html)
            self.assertEqual((await self.runtime.workspace.read(source))['content'], markdown)

    async def test_research_can_request_html_from_the_start(self):
        await self.request('/chat', {'message': 'Deep research on public parks as an HTML report'})
        await self.finish_stages()
        job = (await self.request('/chat-sessions/legacy/messages'))[1]['messages'][-1]['research']
        self.assertEqual(job['status'], 'completed')
        self.assertTrue(job['reportPath'].endswith('.html'))
        self.assertIn('</html>', (await self.runtime.workspace.read(job['reportPath']))['content'])

    async def test_sources_follow_the_original_research(self):
        async def runner(config, prompt, context, caps):
            caps.on_usage(1, 1)
            if caps.research_stage == 'answer':
                return '[API](https://example.org/api) [Again](https://example.org/api) [Mail](mailto:a@example.org) [Other][x]\n\n[x]: https://example.org/other'
            caps.on_evidence(['https://example.org/api', 'https://example.org/unused'])
            return 'Notes'
        self.runtime.runner = runner
        async def read_report(path):
            response = await self.runtime.dispatch('GET', '/api/files/read', query={'path': path})
            return json.loads(response.body)

        for prompt in ('Deep research on parks', 'Convert this report to HTML', 'Deep research on parks as an HTML report'):
            await self.request('/chat', {'message': prompt})
            await self.finish_stages()
            messages = (await self.request('/chat-sessions/legacy/messages'))[1]['messages']
            path = messages[-1]['research']['reportPath']
            file = await read_report(path)
            self.assertEqual(file['reportSources'], [dict(label='API', url='https://example.org/api')])
        await self.runtime.workspace.write('reports/workflow-other.html', file['content'])
        self.assertNotIn('reportSources', await read_report('reports/workflow-other.html'))

    async def test_retry_and_cancel(self):
        write = self.runtime.workspace.write
        self.runtime.workspace.write = AsyncMock(side_effect=OSError('No space'))
        await self.request('/chat', {'message': 'Do deep research on transport'})
        identifier = self.runtime.store.list_workflows()[0]['id']
        await self.finish_stages()
        path = '/workflows/'+identifier
        failed = (await self.request(path))[1]
        self.assertEqual(failed['status'], 'failed')
        self.assertNotIn('reportPath', failed)
        self.runtime.workspace.write = write
        await self.request(path+'/retry', {})
        await self.finish_stages()
        done = (await self.request(path))[1]
        self.assertEqual(done['status'], 'completed')
        self.assertEqual([n['task']['attempts'] for n in done['nodes']], [1, 1, 1, 2])
        await self.request('/chat', {'message': 'Deep research on road trips'})
        other = next(w for w in self.runtime.store.list_workflows() if w['id'] != identifier)
        await self.request('/workflows/'+other['id']+'/cancel', {})
        await self.finish_stages()
        self.assertEqual(self.runtime.store.get_task(other['id'])['status'], 'cancelled')
        self.assertEqual(len(await self.runtime.workspace.list('reports')), 1)
