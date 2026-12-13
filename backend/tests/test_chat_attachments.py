import asyncio
from contextlib import closing

from harness.application.runtime import Runtime
from harness.knowledge.sessions import ChatSessions
from harness.persistence.chat_attachments import ChatAttachments
from harness.persistence.chat_turns import ChatTurns
from harness.persistence.store import LocalStore
from tests.offline_loop import OfflineAsyncCase
from tests.test_runtime import RuntimeTests


class ChatAttachmentTests(OfflineAsyncCase):
    asyncSetUp = RuntimeTests.asyncSetUp
    asyncTearDown = RuntimeTests.asyncTearDown
    runner = RuntimeTests.runner
    request = RuntimeTests.request

    async def upload(self, identifier, name='fixture.md', content='Synthetic attachment', session_id='legacy'):
        return await self.request('/chat-sessions/' + session_id + '/attachments',
                                  dict(requestId=identifier, name=name, content=content))

    async def test_upload_limits_types_idempotency_and_scoped_reference_validation(self):
        first = (await self.upload('file-one'))[1]
        self.assertEqual((await self.upload('file-one'))[1], first)
        self.assertEqual(self.runtime.store.db.execute('SELECT count(*) FROM chat_attachments').fetchone()[0], 1)
        self.assertEqual((await self.upload('file-one', content='Different'))[0], 409)
        for name, content in [('script.py', 'print(1)'), ('../secret.md', 'text'), ('binary.txt', 'a' + chr(0)), ('too-big.txt', 'a' * 8193), ('empty.txt', '')]:
            self.assertEqual((await self.upload('invalid', name, content))[0], 400, name)
        other = self.runtime.chats.create({})['id']
        self.assertEqual((await self.request('/chat-sessions/' + other + '/attachments/file-one'))[0], 400)
        for identifiers in [['file-one', 'file-one'], ['missing'], ['file-one'] * 4]:
            self.assertEqual((await self.request('/chat-turns', dict(requestId='invalid-turn', message='No model work', attachmentIds=identifiers)))[0], 400)
        self.assertEqual((await self.request('/chat-turns', dict(requestId='cross', sessionId=other, message='No model work', attachmentIds=['file-one'])))[0], 400)
        await self.upload('big-one', content='a' * 5000)
        await self.upload('big-two', content='b' * 5000)
        self.assertEqual((await self.request('/chat-turns', dict(requestId='too-many-bytes', message='No model work', attachmentIds=['big-one','big-two'])))[0], 400)
        self.assertEqual(self.runtime.store.list_messages(), [])
        self.assertEqual(self.runtime.store.list_usage(), [])

    async def test_workspace_reference_binds_digest_and_changed_or_unreadable_file_fails_before_model(self):
        await self.runtime.workspace.write('reports/fixture.md', 'Original artifact')
        status, attachment = await self.request('/chat-sessions/legacy/attachments', dict(requestId='workspace-file', path='reports/fixture.md'))
        self.assertEqual(status, 201, attachment)
        self.assertNotIn('path', attachment)
        self.assertEqual(attachment['origin'], 'workspace')
        for path in ['../private.md', 'C:/Users/private.md', 'missing.md']:
            status, error = await self.request('/chat-sessions/legacy/attachments', dict(requestId='invalid-path', path=path))
            self.assertEqual(status, 400, error)
            self.assertNotIn(str(self.root), str(error))
        turn = self.runtime.chat_turns.accept('changed', 'legacy', 'Read this', attachment_ids=['workspace-file'])
        await self.runtime.workspace.write('reports/fixture.md', 'Changed artifact')
        calls = []

        async def runner(config, prompt, context, caps):
            calls.append(context)
            return 'Unexpected'

        self.runtime.runner = runner
        await self.runtime.run_chat(turn)
        self.assertEqual(self.runtime.chat_turns.get('changed')['status'], 'failed')
        self.assertIn('changed', self.runtime.chat_turns.get('changed')['error'])
        self.assertEqual(calls, [])
        self.assertEqual((await self.request('/chat-sessions/legacy/attachments/workspace-file'))[0], 409)

    async def test_two_queued_files_survive_restart_and_retry_without_cross_chat_leakage(self):
        await self.upload('first-file', content='FIRST ATTACHMENT MARKER')
        other = self.runtime.chats.create({})['id']
        await self.upload('second-file', content='SECOND ATTACHMENT MARKER', session_id=other)
        self.runtime.chat_turns.accept('first-turn', 'legacy', 'Review first', attachment_ids=['first-file'])
        self.runtime.chat_turns.accept('second-turn', other, 'Review second', attachment_ids=['second-file'])
        with closing(LocalStore(self.runtime.config.database_path)) as reopened:
            turns = ChatTurns(reopened, ChatSessions(reopened))
            self.assertEqual(turns.get('first-turn')['attachmentIds'], ['first-file'])
            self.assertEqual(ChatAttachments(reopened).metadata(other, 'second-file')['name'], 'fixture.md')
        contexts = []

        async def runner(config, prompt, context, caps):
            contexts.append(context)
            caps.on_usage(3, 3)
            return 'Synthetic attachment response'

        await self.runtime.close()
        self.runtime = Runtime(self.config, browser=self.browser, google=self.google, runner=runner)
        self.runtime.store.set_setting('nightlyDreamEnabled', False)
        await self.runtime.start()
        while self.runtime.chat_worker:
            await asyncio.shield(self.runtime.chat_worker)
            await asyncio.sleep(0)
        self.assertEqual(len(contexts), 2)
        self.assertIn('FIRST ATTACHMENT MARKER', contexts[0])
        self.assertNotIn('SECOND ATTACHMENT MARKER', contexts[0])
        self.assertIn('SECOND ATTACHMENT MARKER', contexts[1])
        self.assertNotIn('FIRST ATTACHMENT MARKER', contexts[1])
        self.assertTrue(all(len(context) <= 12000 and str(self.root) not in context for context in contexts))
        self.assertEqual((await self.request('/chat-turns', dict(requestId='first-turn', message='Review first', attachmentIds=['first-file'])))[1]['status'], 'succeeded')
        self.assertEqual(len(contexts), 2)
        self.assertEqual((await self.request('/chat-turns', dict(requestId='first-turn', message='Review first', attachmentIds=[])))[0], 409)

    async def test_forgetting_claim_or_source_removes_attachment_and_blocks_queued_dispatch(self):
        phrase = 'Forgotten attachment marker'
        await self.upload('private-file', content=phrase)
        turn = self.runtime.chat_turns.accept('private-turn', 'legacy', 'Explain file', attachment_ids=['private-file'])
        memory = self.runtime.store.save_memory(dict(text=phrase, source='user', provenance='explicit'))
        await self.runtime.forget(memory['id'])
        self.assertEqual(self.runtime.store.db.execute('SELECT count(*) FROM chat_attachments').fetchone()[0], 0)
        self.assertTrue(self.runtime.chat_turns.get('private-turn')['attachments'][0]['unavailable'])
        await self.runtime.run_chat(turn)
        self.assertEqual(self.runtime.chat_turns.get('private-turn')['status'], 'failed')
        self.assertEqual(self.runtime.store.list_usage(), [])
        await self.upload('source-file', content='Different retained content')
        source_turn = self.runtime.chat_turns.accept('source-turn', 'legacy', 'Linked source', attachment_ids=['source-file'])
        self.runtime.store.db.execute('DELETE FROM messages WHERE id=?', (source_turn['userMessageId'],))
        self.assertEqual(self.runtime.store.db.execute('SELECT count(*) FROM chat_attachments').fetchone()[0], 0)


del RuntimeTests
