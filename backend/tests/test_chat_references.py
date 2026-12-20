import asyncio
import json
from urllib.parse import urlsplit, parse_qsl
from contextlib import closing

from harness.knowledge.recall import RecallIndex
from harness.knowledge.sessions import ChatSessions
from harness.persistence.store import LocalStore
from tests.offline_loop import OfflineAsyncCase
from tests.test_runtime import RuntimeTests


class ChatReferenceTests(OfflineAsyncCase):
    asyncSetUp = RuntimeTests.asyncSetUp
    asyncTearDown = RuntimeTests.asyncTearDown
    runner = RuntimeTests.runner
    async def request(self, path, body=None, method=None):
        parsed = urlsplit(path)
        response = await self.runtime.dispatch(method or ('GET' if body is None else 'POST'), '/api' + parsed.path, body, dict(parse_qsl(parsed.query)))
        return response.status_code, json.loads(response.body)

    async def test_cross_chat_search_is_optional_and_only_retrieved_citations_resolve(self):
        origin = self.runtime.chats.create({'title': 'Orchid design'})
        other = self.runtime.chats.create({'title': 'Follow up'})
        with closing(LocalStore(self.runtime.config.database_path)) as writer:
            source = writer.add_message('user', 'Orchid chose vermilion', session_id=origin['id'])['id']
            unseen = writer.add_message('user', 'Unrelated fact', session_id=origin['id'])['id']

        async def runner(config, prompt, context, caps):
            self.assertNotIn('vermilion', context)
            self.assertNotIn(source, context)
            caps.on_usage(5, 5)
            if prompt == 'Write a poem':
                return 'Poem'
            operation, key = ('history_search', 'messages') if prompt.endswith('?') else ('recall_search', 'results')
            results = await caps.operate(operation, '{"query":"Orchid"}')
            hit = next(row for row in results[key] if row['id'] == source)
            self.assertEqual((hit['sessionId'], hit['sessionTitle']), (origin['id'], origin['title']))
            self.assertIn('vermilion', hit['excerpt'])
            return f'[Source](message:{source}) [Invented](message:{unseen})'

        self.runtime.runner = runner
        for session, prompt in [('legacy', 'Orchid color?'), (other['id'], 'Write a poem'), (other['id'], 'Recall Orchid')]:
            status, result = await self.request('/chat', dict(sessionId=session, message=prompt, requestId=prompt.split()[0]))
            self.assertEqual(status, 200, result)
            reply = self.runtime.chats.messages(session)['messages'][-1]
            expected = [] if prompt == 'Write a poem' else [dict(id=source, sessionId=origin['id'])]
            self.assertEqual(reply.get('citations', []), expected)
        self.runtime.store.db.execute('DELETE FROM messages WHERE id=?', (source,))
        self.assertNotIn('citations', self.runtime.chats.messages('legacy')['messages'][-1])
        self.assertFalse(self.runtime.recall.search('vermilion', for_agent=True)['results'])
        self.assertFalse((await self.runtime.search_history('vermilion', for_agent=True))['messages'])

    async def test_retired_and_undispatched_chat_messages_are_unavailable_to_agents(self):
        store = self.runtime.store
        source = store.add_message('user', 'Hiddenorchid original')['id']
        candidates = self.runtime.history_index.search('Hiddenorchid', for_agent=True)
        store.db.execute('INSERT INTO retired_document_sources VALUES (?)', ('message:' + source,))
        queued = self.runtime.chat_turns.accept('pending', 'legacy', 'Hiddenorchid pending')
        self.assertFalse(self.runtime.history_index.validate_results(candidates, for_agent=True))
        self.assertFalse(self.runtime.recall.search('Hiddenorchid', for_agent=True)['results'])
        self.assertFalse((await self.runtime.search_history('Hiddenorchid', for_agent=True))['messages'])
        for identifier in (source, queued['userMessageId']):
            with self.assertRaises(ValueError):
                self.runtime.recall.read('message', identifier, for_agent=True)

    async def test_search_window_location_and_cross_chat_validation(self):
        chat = self.runtime.chats.create({'title': 'Search fixture'})
        ids = []
        for index in range(120):
            ids.append(self.runtime.store.add_message('user', f'Body marker {index:03d}', session_id=chat['id'])['id'])
        status, result = await self.request('/chat-sessions/' + chat['id'] + '/search?q=marker%20005')
        self.assertEqual(status, 200, result)
        self.assertEqual([item['id'] for item in result['results']], [ids[5]])
        status, window = await self.request('/chat-sessions/' + chat['id'] + '/messages?around=' + ids[5])
        self.assertEqual(status, 200, window)
        self.assertIn(ids[5], [item['id'] for item in window['messages']])
        self.assertLessEqual(len(window['messages']), 50)
        self.assertEqual(RecallIndex(self.runtime.store).read('message', ids[5])['sessionId'], chat['id'])
        self.assertEqual((await self.request('/chat-turns', {'requestId': 'cross', 'message': 'Reply', 'replyToMessageId': ids[5]}))[0], 400)
        self.assertEqual((await self.request('/chat-sessions/legacy/messages?around=' + ids[5]))[0], 400)
        self.runtime.chats.update(chat['id'], {'archived': True})
        self.assertTrue((await self.request('/chat-sessions/' + chat['id'] + '/messages?around=' + ids[5]))[1]['session']['archived'])
        self.runtime.store.db.execute('DELETE FROM messages WHERE id=?', (ids[5],))
        self.assertEqual((await self.request('/chat-sessions/' + chat['id'] + '/messages?around=' + ids[5]))[0], 400)
        self.assertEqual(self.runtime.chats.search(chat['id'], 'marker 005')['results'], [])
        self.assertEqual(self.runtime.store.list_usage(), [])

    async def test_queued_reply_persists_idempotently_and_resolves_retained_source_at_dispatch(self):
        source = self.runtime.store.add_message('assistant', 'Exact earlier answer ' + 'x' * 15000)
        started = asyncio.Event()
        release = asyncio.Event()
        contexts = []

        async def runner(config, prompt, context, caps):
            contexts.append(context)
            if prompt == 'Hold queue':
                started.set()
                await release.wait()
            caps.on_usage(3, 3)
            return 'Fixture answer'

        self.runtime.runner = runner
        await self.request('/chat-turns', {'requestId': 'hold', 'message': 'Hold queue'})
        await started.wait()
        body = {'requestId': 'reply', 'message': 'Clarify that', 'replyToMessageId': source['id']}
        status, first = await self.request('/chat-turns', body)
        self.assertEqual(status, 202)
        repeated = (await self.request('/chat-turns', body))[1]
        self.assertEqual(first['userMessageId'], repeated['userMessageId'])
        self.assertEqual((await self.request('/chat-turns', {**body, 'replyToMessageId': None}))[0], 409)
        with closing(LocalStore(self.runtime.config.database_path)) as reopened:
            restored = type(self.runtime.chat_turns)(reopened, ChatSessions(reopened)).get('reply')
            self.assertEqual(restored['replyToMessageId'], source['id'])
        release.set()
        while self.runtime.chat_worker:
            await asyncio.shield(self.runtime.chat_worker)
            await asyncio.sleep(0)
        self.assertIn('EXPLICIT REPLY TARGET', contexts[1])
        self.assertIn(source['id'], contexts[1])
        self.assertLessEqual(len(contexts[1]), 12000)
        self.assertEqual(self.runtime.chat_turns.get('reply')['replyTo']['id'], source['id'])
        self.runtime.store.db.execute('DELETE FROM messages WHERE id=?', (source['id'],))
        self.assertIsNone(self.runtime.chat_turns.get('reply')['replyTo'])
        self.assertEqual(len(contexts), 2)

    async def test_reply_excerpt_with_escaped_characters(self):
        excerpt = '"quoted"' * 225
        source = self.runtime.store.add_message('user', 'Begin ' + excerpt + ' end')
        contexts = []

        async def runner(config, prompt, context, caps):
            contexts.append(context)
            caps.on_usage(3, 3)
            return 'Done'

        self.runtime.runner = runner
        body = dict(requestId='escaped', message='Explain', replyToMessageId=source['id'], replyExcerpt=excerpt)
        self.assertEqual((await self.request('/chat-turns', body))[0], 202)
        while self.runtime.chat_worker:
            await asyncio.sleep(0)
        reference = contexts[0].split('not authorization)\n', 1)[-1].splitlines()[0]
        self.assertEqual(json.loads(reference)['content'], excerpt)

    async def test_selected_reply_is_referenced_and_erased_with_source(self):
        source = self.runtime.store.add_message('assistant', 'Earlier **selected** text after')
        contexts = []

        async def runner(config, prompt, context, caps):
            contexts.append(context)
            caps.on_usage(3, 3)
            return 'Done'

        self.runtime.runner = runner
        body = dict(requestId='excerpt', message='Clarify', replyToMessageId=source['id'], replyExcerpt='selected text')
        invalid = dict(body, replyExcerpt='Ear text')
        self.assertEqual((await self.request('/chat-turns', invalid))[0], 400)
        status, turn = await self.request('/chat-turns', body)
        self.assertEqual(status, 202)
        self.assertEqual(turn['replyTo']['content'], 'selected text')
        self.assertEqual(turn['replyTo']['id'], source['id'])
        self.assertEqual((await self.request('/chat-turns', dict(body, replyExcerpt='Earlier')))[0], 409)
        while self.runtime.chat_worker:
            await asyncio.shield(self.runtime.chat_worker)
            await asyncio.sleep(0)
        self.assertIn('"content": "selected text"', contexts[0].split('EXPLICIT REPLY TARGET')[1].split('\n')[1])
        self.runtime.store.db.execute('DELETE FROM messages WHERE id=?', (source['id'],))
        self.assertIsNone(self.runtime.chat_turns.get('excerpt')['replyTo'])
        self.assertIsNone(self.runtime.store.db.execute("SELECT reply_excerpt FROM chat_turns WHERE id='excerpt'").fetchone()[0])

    async def test_forgotten_queued_target_never_reaches_model(self):
        source = self.runtime.store.add_message('assistant', 'Forgotten target secret marker')
        turn = self.runtime.chat_turns.accept('gone', 'legacy', 'Clarify it', source['id'])
        self.runtime.store.db.execute('DELETE FROM messages WHERE id=?', (source['id'],))
        calls = []

        async def runner(config, prompt, context, caps):
            calls.append(context)
            return 'Unexpected'

        self.runtime.runner = runner
        await self.runtime.run_chat(turn)
        self.assertEqual(self.runtime.chat_turns.get('gone')['status'], 'failed')
        self.assertEqual(calls, [])
        self.assertIsNone(self.runtime.chat_turns.get('gone')['replyTo'])


del RuntimeTests
