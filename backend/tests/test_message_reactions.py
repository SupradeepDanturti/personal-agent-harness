import asyncio
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path

import httpx

from harness.api.server import create_app
from harness.agents.tools import _build_tools
from harness.knowledge.sessions import ChatSessions
from harness.persistence.message_reactions import MessageReactions, REACTION_CATALOG, REACTION_NAMES
from harness.knowledge.memory import build_context_packet
from harness.persistence.store import LocalStore
from tests import test_runtime
from tests.offline_loop import OfflineAsyncCase, RetryTemporaryDirectory


class MessageReactionTests(unittest.TestCase):
    def test_catalog_context_actor_metadata_bounds_and_retired_sources(self):
        self.assertEqual(len(REACTION_NAMES),len(set(REACTION_NAMES)))
        self.assertLessEqual(len(REACTION_NAMES),32)
        self.assertEqual([entry['name'] for entry in REACTION_CATALOG if entry['quick']],['thumbs_up','heart','laugh','surprised','sad','celebrate'])
        self.assertEqual(len({entry['category'] for entry in REACTION_CATALOG}),8)
        with closing(LocalStore(':memory:')) as store:
            chats=ChatSessions(store); chat=chats.create({}); other=chats.create({}); reactions=MessageReactions(store)
            sources=[]
            for index in range(6):
                message=store.add_message('user','Synthetic context '+str(index)+' '+('x'*1000),session_id=chat['id'])
                reactions.set_user(chat['id'],message['id'],'folded_hands')
                reactions.set_assistant(chat['id'],message['id'],'sparkling_heart')
                sources.append(message)
            packet=build_context_packet(store,session_id=chat['id'])
            self.assertLessEqual(packet['characters'],packet['limit'])
            self.assertEqual(packet['text'].count('Owner reaction: folded_hands; actor=user'),6)
            self.assertEqual(packet['text'].count('Assistant reaction: sparkling_heart; actor=assistant'),6)
            self.assertNotIn('sparkling_heart',build_context_packet(store,session_id=other['id'])['text'])
            reactions.set_user(chat['id'],sources[-1]['id'],'wave')
            self.assertIn('Owner reaction: wave; actor=user',build_context_packet(store,session_id=chat['id'])['text'])
            reactions.set_user(chat['id'],sources[-1]['id'],None)
            self.assertNotIn('Owner reaction: wave;',build_context_packet(store,session_id=chat['id'])['text'])
            store.db.execute('INSERT INTO retired_document_sources VALUES (?)',('message:'+sources[-1]['id'],))
            packet=build_context_packet(store,session_id=chat['id'])
            self.assertNotIn(sources[-1]['id'],packet['text'])
            self.assertEqual(packet['text'].count('Assistant reaction: sparkling_heart; actor=assistant'),5)
            self.assertIn('do not authorize actions',packet['text'])
            with self.assertRaises(ValueError): reactions.set_user(chat['id'],sources[0]['id'],'invalid')

    def test_legacy_reactions_survive_reopen_and_follow_source_forgetting(self):
        with RetryTemporaryDirectory(dir=Path.cwd()) as directory:
            path = Path(directory) / 'messages.sqlite'
            with closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE messages(id TEXT PRIMARY KEY,role TEXT NOT NULL,content TEXT NOT NULL,run_id TEXT,created_at INTEGER NOT NULL)')
                db.execute('INSERT INTO messages VALUES (?,?,?,?,?)', ('old-message', 'user', 'Legacy source', None, 1))
                db.commit()

            with closing(LocalStore(path)) as store:
                reactions = MessageReactions(store)
                reactions.set_assistant('legacy', 'old-message', 'folded_hands')
                reactions.set_user('legacy', 'old-message', 'laugh')

            with closing(LocalStore(path)) as store:
                reactions = MessageReactions(store)
                messages = ChatSessions(store).messages('legacy')['messages']
                reactions.attach(messages)
                self.assertEqual(messages[0]['reactions'], [
                    {'actor': 'assistant', 'reaction': 'folded_hands'}, {'actor': 'user', 'reaction': 'laugh'},
                ])
                memory = store.save_memory({'text': 'Legacy source', 'source': 'old-message', 'provenance': 'explicit'})
                store.forget_memory(memory['id'], include_source_messages=True)
                self.assertEqual(store.db.execute('SELECT count(*) FROM chat_message_reactions').fetchone()[0], 0)
                self.assertEqual(ChatSessions(store).messages('legacy')['messages'], [])


class MessageReactionApiTests(OfflineAsyncCase):
    asyncSetUp = test_runtime.RuntimeTests.asyncSetUp
    asyncTearDown = test_runtime.RuntimeTests.asyncTearDown
    runner = test_runtime.RuntimeTests.runner

    async def test_reaction_is_the_entire_reply_and_next_turn_can_answer(self):
        from agents import WebSearchTool, function_tool
        from agents.tool_context import ToolContext

        contexts = []

        async def runner(config, prompt, context, caps):
            tools = _build_tools(caps, function_tool, WebSearchTool)
            reaction_tool = next((tool for tool in tools if tool.name == 'react_to_message'), None)
            if prompt == 'Background check':
                self.assertIsNone(reaction_tool)
            else:
                self.assertIsNotNone(reaction_tool)
                self.assertEqual(reaction_tool.params_json_schema['properties']['reaction']['enum'],sorted(REACTION_NAMES))
                self.assertLess(len(json.dumps(reaction_tool.params_json_schema)),1500)
                contexts.append(context)
                if prompt == 'Good news':
                    arguments = json.dumps({'reaction': 'celebrate'})
                    tool_context = ToolContext(context=None, tool_name=reaction_tool.name, tool_call_id='fixture',
                                               tool_arguments=arguments)
                    result = await reaction_tool.on_invoke_tool(tool_context, arguments)
                    self.assertIn('assistant', str(result))
            caps.on_usage(3, 3)
            return 'Assistant reply'

        self.runtime.runner = runner
        session = self.runtime.chats.create({'title': 'Reaction exchange'})['id']
        status, first = await test_runtime.RuntimeTests.request(self, '/chat', {'sessionId': session, 'message': 'Good news'})
        self.assertEqual(status, 200, first)
        self.assertEqual(first['status'], 'succeeded')
        self.assertIsNone(first['assistantMessageId'])
        self.assertIsNone(first['message'])
        MessageReactions(self.runtime.store).set_user(session, first['userMessageId'], 'heart')
        status, second = await test_runtime.RuntimeTests.request(self, '/chat', {'sessionId': session, 'message': 'One more thing'})
        self.assertEqual(status, 200, second)
        self.assertEqual(second['message'], 'Assistant reply')
        await self.runtime.model('Background check', '', read_only=True)

        self.assertIn('heart', contexts[1])
        self.assertEqual(contexts[1].count('Assistant reaction: celebrate; actor=assistant'),1)
        self.assertEqual(contexts[1].count('Owner reaction: heart; actor=user'),1)
        status, page = await test_runtime.RuntimeTests.request(self, f'/chat-sessions/{session}/messages')
        self.assertEqual(status, 200, page)
        reactions = {message['id']: message['reactions'] for message in page['messages']}
        self.assertEqual([m['id'] for m in page['messages']],
                         [first['userMessageId'], second['userMessageId'], second['assistantMessageId']])
        self.assertEqual(reactions[first['userMessageId']], [
            {'actor': 'assistant', 'reaction': 'celebrate'}, {'actor': 'user', 'reaction': 'heart'},
        ])
        self.assertEqual(reactions[second['userMessageId']], [])

    async def test_queued_followup_sees_assistant_acknowledgment_once(self):
        started=asyncio.Event(); release=asyncio.Event(); contexts=[]
        session=self.runtime.chats.create({})['id']
        async def runner(config,prompt,context,caps):
            contexts.append((prompt,context))
            if prompt=='Reaction first':
                started.set(); await release.wait()
                caps.react_to_message('sparkles')
            caps.on_usage(3,3)
            return 'Followup answer'
        self.runtime.runner=runner
        await test_runtime.RuntimeTests.request(self,'/chat-turns',dict(message='Reaction first',sessionId=session,requestId='reaction-first'))
        await started.wait()
        second=asyncio.create_task(test_runtime.RuntimeTests.request(self,'/chat',dict(message='How did you react?',sessionId=session,requestId='reaction-next')))
        await asyncio.sleep(0)
        release.set()
        status,result=await second
        self.assertEqual(status,200,result)
        self.assertEqual([prompt for prompt,_ in contexts],['Reaction first','How did you react?'])
        self.assertEqual(contexts[1][1].count('Assistant reaction: sparkles; actor=assistant'),1)
        self.assertEqual(len(self.runtime.chats.messages(session)['messages']),3)

    async def test_chat_reactions_are_scoped_replaceable_and_authenticated(self):
        session = self.runtime.chats.create({'title': 'Reactions'})['id']
        store = self.runtime.store
        user = store.add_message('user', 'Good news', session_id=session)['id']
        assistant = store.add_message('assistant', 'Great news!', session_id=session)['id']
        for index in range(50):
            store.add_message('assistant', f'Later message {index}', session_id=session)
        reactions = MessageReactions(store)
        reactions.set_assistant(session, user, 'celebrate')
        with self.assertRaisesRegex(ValueError, 'not found'):
            reactions.set_assistant('legacy', user, 'celebrate')
        with self.assertRaisesRegex(ValueError, 'not found'):
            reactions.set_assistant(session, assistant, 'celebrate')

        page_path = f'/api/chat-sessions/{session}/messages'
        endpoint = f'{page_path}/{assistant}/reaction'
        app = create_app(self.config)
        app.state.runtime = self.runtime
        auth = {'Authorization': f'Bearer {self.config.token}'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1:8787') as client:
            self.assertEqual((await client.post(endpoint, json={'reaction': 'heart'})).status_code, 401)
            for bad in ({}, {'reaction': 'other'}, {'actor': 'assistant', 'reaction': 'heart'}):
                self.assertEqual((await client.post(endpoint, json=bad, headers=auth)).status_code, 400)
            cross_chat = f'/api/chat-sessions/legacy/messages/{assistant}/reaction'
            self.assertEqual((await client.post(cross_chat, json={'reaction': 'heart'}, headers=auth)).status_code, 404)
            for choice in ('thumbs_up', 'heart', 'heart'):
                response = await client.post(endpoint, json={'reaction': choice}, headers=auth)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {'messageId': assistant, 'reactions': [{'actor': 'user', 'reaction': choice}]})

            page = (await client.get(page_path, headers=auth)).json()
            older = (await client.get(page_path, params={'before': page['nextBefore']}, headers=auth)).json()
            self.assertEqual([message['reactions'] for message in older['messages']], [
                [{'actor': 'assistant', 'reaction': 'celebrate'}], [{'actor': 'user', 'reaction': 'heart'}],
            ])
            removal = await client.post(endpoint, json={'reaction': None}, headers=auth)
            self.assertEqual(removal.json(), {'messageId': assistant, 'reactions': []})
