import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from harness.persistence.store import LocalStore
from harness.knowledge.sessions import ChatSessions
from harness.knowledge.memory import build_context_packet
from tests.test_runtime import RuntimeTests
from tests.offline_loop import OfflineAsyncCase


class SessionStoreTests(unittest.TestCase):
    def setUp(self):
        self.store=LocalStore(':memory:'); self.chats=ChatSessions(self.store)
    def tearDown(self): self.store.close()

    def test_legacy_rows_keep_ids_and_schema_and_new_sessions_persist(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            path=str(Path(directory)/'old.sqlite')
            db=sqlite3.connect(path)
            db.execute('CREATE TABLE messages(id TEXT PRIMARY KEY,role TEXT NOT NULL,content TEXT NOT NULL,run_id TEXT,created_at INTEGER NOT NULL)')
            db.execute('INSERT INTO messages VALUES (?,?,?,?,?)',('old-id','user','Retained before sessions',None,1))
            db.commit(); db.close()
            store=LocalStore(path)
            try:
                chats=ChatSessions(store)
                self.assertEqual(chats.messages('legacy')['messages'][0]['id'],'old-id')
                session=chats.create({'title':'Project Orion'})
                store.add_message('user','New scoped message',session_id=session['id'])
                store.db.execute('INSERT INTO messages VALUES (?,?,?,?,?)',('raw-id','assistant','Raw legacy writer',None,2))
            finally: store.close()
            store=LocalStore(path)
            try:
                chats=ChatSessions(store)
                self.assertEqual([m['id'] for m in chats.messages('legacy')['messages']],['old-id','raw-id'])
                self.assertEqual(chats.messages(session['id'])['messages'][0]['content'],'New scoped message')
            finally: store.close()

    def test_keyset_pages_identical_timestamps_no_duplicates_or_cross_session_cursor(self):
        session=self.chats.create({})
        other=self.chats.create({'title':'Other'})
        ids=[]
        for i in range(131):
            m=self.store.add_message('user',f'Message {i}',session_id=session['id']); ids.append(m['id'])
            self.store.db.execute('UPDATE messages SET created_at=123 WHERE id=?',(m['id'],))
        seen=[]; cursor=None
        while True:
            page=self.chats.messages(session['id'],cursor)
            seen=[m['id'] for m in page['messages']]+seen
            if not page['hasMore']: break
            cursor=page['nextBefore']
        self.assertEqual(seen,ids)
        with self.assertRaisesRegex(ValueError,'cursor not found'): self.chats.messages(other['id'],ids[0])
        self.assertEqual(self.chats.get(session['id'])['messageCount'],131)
        self.store.db.execute('DELETE FROM messages WHERE id=?',(ids[0],))
        self.assertEqual(self.chats.get(session['id'])['messageCount'],130)
        self.assertIsNone(self.store.db.execute('SELECT * FROM chat_message_sessions WHERE message_id=?',(ids[0],)).fetchone())

    def test_archive_restore_validation_and_no_silent_message_relocation(self):
        session=self.chats.create({})
        self.store.add_message('user','First title\twith spaces',session_id=session['id'])
        self.assertEqual(self.chats.get(session['id'])['title'],'New conversation')
        self.chats.update(session['id'],{'title':'Renamed','archived':True})
        self.assertNotIn(session['id'],[s['id'] for s in self.chats.list()])
        self.assertEqual(self.chats.list(True)[0]['id'],session['id'])
        with self.assertRaisesRegex(ValueError,'Restore'): self.store.add_message('user','Rejected',session_id=session['id'])
        self.chats.update(session['id'],{'archived':False})
        self.assertEqual(len(self.chats.messages(session['id'])['messages']),1)
        self.assertEqual(self.chats.messages('legacy')['messages'],[])
        for body in ({'title':''},{'title':'x\ny'},{'archived':'false'},{'unknown':True}):
            with self.assertRaises(ValueError): self.chats.update(session['id'],body)

    def test_context_scopes_recent_and_summary_but_all_history_remains_searchable(self):
        from harness.knowledge.recall import RecallIndex
        session=self.chats.create({}); other=self.chats.create({})
        a=self.store.add_message('user','Selected current fact',session_id=session['id'])
        self.store.add_message('user','Unrelated zephyrotherchatmarker',session_id=other['id'])
        self.store.set_setting('conversationSummary',{'text':'Legacy summary only'})
        self.store.set_setting('conversationSummary:'+session['id'],{'text':'Scoped selected summary'})
        packet=build_context_packet(self.store,'selected',session['id'])
        self.assertIn('Scoped selected summary',packet['text'])
        self.assertNotIn('Legacy summary only',packet['text'])
        self.assertNotIn('zephyrotherchatmarker',packet['text'])
        self.assertIn(a['id'],[s['id'] for s in packet['sources']])
        self.assertEqual(packet['characters'],len(packet['text']))
        self.assertEqual(packet['modelCalls'],0)
        self.assertTrue(RecallIndex(self.store).search('zephyrotherchatmarker')['results'])

    def test_forget_redacts_conversation_titles_and_invalidates_session_summaries(self):
        phrase='private title claim'
        session=self.chats.create({'title':phrase})
        memory=self.store.save_memory({'text':phrase,'source':'user','provenance':'explicit'})
        self.store.set_setting('conversationSummary:'+session['id'],{'text':phrase})
        self.store.forget_memory(memory['id'])
        self.assertEqual(self.chats.get(session['id'])['title'],'[forgotten]')
        self.assertIsNone(self.store.get_setting('conversationSummary:'+session['id']))


class SessionRuntimeTests(OfflineAsyncCase):
    asyncSetUp=RuntimeTests.asyncSetUp
    asyncTearDown=RuntimeTests.asyncTearDown
    runner=RuntimeTests.runner
    request=RuntimeTests.request

    async def test_chat_request_reuses_durable_failure_and_never_replays_its_proposal(self):
        calls = []

        async def runner(config, prompt, context, caps):
            calls.append(prompt)
            caps.on_evidence(['https://example.com/reviewed-source'])
            caps.on_usage_details({'modelRequests': 1})
            await caps.operate('propose_action', '{"kind":"skill.save","payload":{"name":"turn-test","content":"# Fixture"}}')
            raise ValueError('Synthetic provider failure')

        self.runtime.runner = runner
        body = {'message': 'Durable failure marker', 'requestId': 'failed-turn'}
        for _ in range(2):
            status, response = await self.request('/chat', body)
            self.assertEqual(status, 400)
            self.assertIn('Synthetic provider failure', response['error'])
        status, conflict = await self.request('/chat-turns', {**body, 'message': 'Different message'})
        self.assertEqual(status, 409, conflict)
        status, turn = await self.request('/chat-turns/failed-turn', method='GET')
        self.assertEqual(status, 200)
        self.assertEqual(turn['status'], 'failed')
        _, history = await self.request('/chat-sessions/legacy/messages', method='GET')
        self.assertEqual(history['messages'][0]['approvals'][0]['id'], self.runtime.store.list_approvals()[0]['id'])
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.runtime.store.list_approvals()), 1)
        self.assertEqual(len(self.runtime.store.list_messages()), 1)
        self.assertEqual(self.runtime.store.list_usage()[0]['runId'], turn['runId'])
        receipts = {event['type']: event['detail'] for event in self.runtime.store.list_events()
                    if event['detail'].get('chatTurnId') == turn['id']}
        self.assertEqual(set(receipts), {'source.observed', 'run.started', 'run.usage', 'run.failed'})
        self.assertTrue(all(detail['runId'] == turn['runId'] for detail in receipts.values()))
        self.assertEqual(receipts['source.observed']['urls'], ['https://example.com/reviewed-source'])

    async def test_cancel_and_recover_interruption_without_replaying(self):
        started = asyncio.Event()

        async def runner(config, prompt, context, caps):
            started.set()
            await asyncio.Event().wait()

        self.runtime.runner = runner
        body = {'message': 'Cancel this reply', 'requestId': 'cancelled-turn'}
        self.assertEqual((await self.request('/chat-turns', body))[0], 202)
        await started.wait()
        self.assertEqual((await self.request('/chat-turns/cancelled-turn/cancel', {}))[1]['status'], 'cancelled')
        self.assertEqual((await self.request('/chat-turns', body))[1]['status'], 'cancelled')
        if self.runtime.chat_worker:
            await self.runtime.chat_worker
        store = self.runtime.store
        turns = self.runtime.chat_turns
        turns.accept('crashed-turn', 'legacy', 'Interrupted request')
        turns.start('crashed-turn')
        with closing(LocalStore(self.runtime.config.database_path)) as reopened:
            recovered = type(turns)(reopened, ChatSessions(reopened))
            recovered.recover()
            self.assertEqual(recovered.get('crashed-turn')['status'], 'interrupted')
        self.assertEqual((await self.request('/chat-turns', {'message': 'Interrupted request', 'requestId': 'crashed-turn'}))[1]['status'], 'interrupted')
        self.assertEqual([message['role'] for message in store.list_messages()], ['user', 'user'])

    async def test_session_chat_stats_routes_and_template_execution(self):
        status,session=await self.request('/chat-sessions',{'title':'Resume me'})
        self.assertEqual(status,201)
        status,result=await self.request('/chat',{'message':'Session request','sessionId':session['id']})
        self.assertEqual(status,200,result)
        self.assertEqual(result['sessionId'],session['id'])
        self.assertLessEqual(result['context']['characters'],12000)
        self.assertEqual(len(self.runtime.chats.messages(session['id'])['messages']),2)
        self.assertEqual(self.runtime.chats.messages('legacy')['messages'],[])
        status,template=await self.request('/workflow-templates',{'name':'Reusable evidence team','specialists':[
            {'role':'Evidence researcher','prompt':'Find original sources'},
            {'role':'Skeptic','prompt':'Check counterexamples'}]})
        self.assertEqual(status,201,template)
        status,workflow=await self.request('/workflows',{'prompt':'Use the reviewed team','templateId':template['id']})
        self.assertEqual(status,202,workflow)
        self.assertEqual(workflow['nodes'][0]['role'],'Evidence researcher')
        self.assertEqual((await self.request('/workflow-templates/'+template['id'],method='DELETE'))[0],200)
        self.assertEqual(self.runtime.store.get_workflow(workflow['id'])['nodes'][0]['role'],'Evidence researcher')

    async def test_template_catalog_is_read_only_bounded_and_forget_removes_private_instructions(self):
        phrase='Private "Montréal" claim'
        template=self.runtime.templates.save({'name':'Sourced team','specialists':[
            {'role':'Researcher','prompt':phrase}, {'role':'Reviewer','prompt':'Verify sources'}]})
        catalogue=await self.runtime.operate('workflow_templates',{},read_only=True)
        self.assertNotIn('specialists',catalogue['templates'][0])
        assignment=await self.runtime.operate('workflow_templates',{'id':template['id'],'offset':0},read_only=True)
        self.assertEqual(len(assignment['specialists']),1)
        self.assertEqual(assignment['specialists'][0]['prompt'],phrase)
        self.assertEqual(self.runtime.store.list_tasks(),[])
        memory=self.runtime.store.save_memory({'text':phrase,'source':'user','provenance':'explicit'})
        self.runtime.store.forget_memory(memory['id'])
        self.assertEqual(self.runtime.templates.list(),[])

    async def test_chat_queue_runs_across_sessions_and_preserves_causal_context(self):
        session = self.runtime.chats.create({})
        side = self.runtime.chats.create({})
        started = asyncio.Event()
        release = asyncio.Event()
        decisions = []
        calls = []

        async def runner(config, prompt, context, caps):
            if prompt.startswith('Classify follow-up'):
                decisions.append((caps.read_only, caps.operate, 'sidemarker' in prompt))
                caps.on_usage(1, 1)
                return '{}'
            calls.append((prompt, context))
            if prompt == 'First prompt':
                started.set()
                await release.wait()
                recalled = await caps.operate('recall_search', '{"query":"sidemarker"}')
                self.assertEqual(recalled['results'], [])
            caps.on_usage(5, 5)
            return f'Reply for {prompt}'

        self.runtime.runner = runner
        await self.request('/chat-turns', {'message': 'First prompt', 'sessionId': session['id'], 'requestId': 'first'})
        await started.wait()
        second_body = {'message': 'Second prompt', 'sessionId': session['id'], 'requestId': 'second'}
        status, queued = await self.request('/chat-turns', second_body)
        self.assertEqual((status, queued['status']), (202, 'queued'))
        self.assertEqual((await self.request('/chat-turns', second_body))[1]['userMessageId'], queued['userMessageId'])
        await self.request('/chat-turns', {'message': 'Third prompt', 'sessionId': session['id'], 'requestId': 'third'})
        side_reply = asyncio.create_task(self.request('/chat', {'message': 'sidemarker', 'sessionId': side['id'], 'requestId': 'side'}))
        try:
            await asyncio.sleep(0)
            page = (await self.request('/chat-sessions/'+session['id']+'/messages'))[1]
            self.assertEqual([turn['status'] for turn in page['activeTurns']], ['running', 'queued', 'queued'])
            self.assertEqual([message['content'] for message in page['messages']], ['First prompt', 'Second prompt', 'Third prompt'])
            self.assertFalse(side_reply.done())
            self.assertEqual((await self.request('/chat-sessions/'+side['id'], {'archived': True}, 'PATCH'))[0], 409)
        finally:
            release.set()
        status, result = await side_reply
        self.assertEqual(status, 200, result)
        self.assertEqual(decisions, [(True, None, False), (True, None, False)])
        self.assertEqual(result['message'], 'Reply for sidemarker')
        self.assertEqual([prompt for prompt, _ in calls], ['First prompt', 'Second prompt', 'Third prompt', 'sidemarker'])
        self.assertIn('Reply for First prompt', calls[1][1])
        self.assertNotIn('Third prompt', calls[1][1])
        self.assertNotIn('sidemarker', calls[2][1])
        self.assertLess(calls[2][1].index('Reply for First prompt'), calls[2][1].index('Second prompt'))
        self.assertLess(calls[2][1].index('Reply for Second prompt'), calls[2][1].index('Third prompt'))
        self.assertFalse(self.runtime.chat_busy)

    async def test_shutdown_keeps_queued_messages_and_restart_resumes_in_order(self):
        started = asyncio.Event()

        async def runner(config, prompt, context, caps):
            started.set()
            await asyncio.Event().wait()

        self.runtime.runner = runner
        await self.request('/chat-turns', {'message': 'Active reply', 'requestId': 'active'})
        await started.wait()
        await self.request('/chat-turns', {'message': 'Cancel only this reply', 'requestId': 'cancel-queued'})
        await self.request('/chat-turns', {'message': 'Keep this queued reply', 'requestId': 'keep-queued'})
        self.assertEqual((await self.request('/chat-turns/active/cancel', {'expectedStatus': 'queued'}))[0], 409)
        self.assertEqual((await self.request('/chat-turns/cancel-queued/cancel', {'expectedStatus': 'queued'}))[1]['status'], 'cancelled')
        self.assertEqual(self.runtime.chat_turns.get('active')['status'], 'running')

        await self.runtime.close()
        self.runtime = type(self.runtime)(self.config, browser=self.browser, google=self.google, runner=self.runner)
        self.assertEqual(self.runtime.chat_turns.get('active')['status'], 'interrupted')
        self.assertEqual(self.runtime.chat_turns.get('keep-queued')['status'], 'queued')
        await self.runtime.start()
        await self.runtime.chat_worker
        self.assertEqual(self.runtime.chat_turns.get('keep-queued')['status'], 'succeeded')
        self.assertEqual(self.runtime.chat_turns.get('cancel-queued')['status'], 'cancelled')
        self.assertEqual(len(self.runtime.store.list_messages()), 4)

    async def test_compaction_uses_one_session_and_drops_stale_snapshot(self):
        session=self.runtime.chats.create({})
        for i in range(45): self.runtime.store.add_message('user',f'Selected {i}',session_id=session['id'])
        self.runtime.store.add_message('user','Not in this summary')
        async def runner(config,prompt,context,caps):
            self.assertNotIn('Not in this summary',context)
            caps.on_usage(5,5); return 'Scoped summary'
        self.runtime.runner=runner
        result=await self.runtime.compact_history(session['id'])
        self.assertTrue(result['compacted'])
        self.assertIsNone(self.runtime.store.get_setting('conversationSummary'))
        self.assertEqual(self.runtime.store.get_setting('conversationSummary:'+session['id'])['text'],'Scoped summary')
        self.runtime.store.add_message('user','Another selected turn',session_id=session['id'])
        async def corrected(config,prompt,context,caps):
            self.runtime.store.add_message('user','Concurrent selected turn',session_id=session['id'])
            caps.on_usage(5,5); return 'Stale summary'
        self.runtime.runner=corrected
        with self.assertRaisesRegex(ValueError,'changed during compaction'): await self.runtime.compact_history(session['id'])
        self.assertEqual(self.runtime.store.get_setting('conversationSummary:'+session['id'])['text'],'Scoped summary')


del RuntimeTests
