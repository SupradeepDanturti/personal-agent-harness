import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from harness.agents.capabilities import AgentCapabilities
from harness.agents.runner import run_assistant
from harness.agents.research import requests_research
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

    async def test_explicit_intent(self):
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
