import json
import tempfile
import unittest
from pathlib import Path

from harness.persistence.store import LocalStore
from harness.knowledge.projects import Spaces
from harness.knowledge.sessions import ChatSessions
from harness.workspace.files import WorkspaceService
from tests import test_runtime as runtime_fixture
from tests.offline_loop import OfflineAsyncCase


class ProjectStoreTests(unittest.TestCase):
    def test_goal_restart_atomic_edits_cycles_and_revision(self):
        with tempfile.TemporaryDirectory() as folder:
            path=str(Path(folder)/'state.sqlite')
            store=LocalStore(path)
            source_chat=ChatSessions(store).create({})
            source_message=store.add_message('user','Synthetic project',session_id=source_chat['id'])
            goal=store.create_goal(dict(title='Plan the festival',description='Choose a day'),dict(creator='assistant',sourceMessageId=source_message['id'],runId='synthetic-run'))
            goal=store.update_goal(goal['id'],dict(title='Plan the kite festival',expectedRevision=1))
            goal=store.update_goal(goal['id'],dict(description='Confirm the venue',expectedRevision=2))
            child=store.create_goal(dict(title='Book the park',parentId=goal['id']))
            with self.assertRaisesRegex(ValueError,'cycle'): store.update_goal(goal['id'],dict(parentId=child['id']))
            with self.assertRaises(ValueError): store.update_goal(goal['id'],dict(title='',description='Incorrect'))
            with self.assertRaisesRegex(ValueError,'revision'): store.update_goal(goal['id'],dict(title='Stale',expectedRevision=1))
            with self.assertRaisesRegex(ValueError,'not found'): store.update_goal('missing',dict(title='Missing'))
            with self.assertRaises(ValueError): store.update_goal(goal['id'],dict(unsupported=True))
            with self.assertRaises(ValueError): store.update_goal(goal['id'],{})
            chat=ChatSessions(store).create({})
            source=store.add_message('user','hey',session_id=chat['id'])
            ChatSessions(store).generate_title(chat['id'],'Festival logistics',1,source['id'])
            store.close(); store=LocalStore(path)
            try:
                self.assertEqual(ChatSessions(store).get(chat['id'])['title'],'Festival logistics')
                saved=next(g for g in store.list_goals() if g['id']==goal['id'])
                self.assertEqual(saved['creator'],'assistant')
                self.assertEqual(saved['sourceSessionId'],source_chat['id'])
                self.assertEqual((saved['title'],saved['description'],saved['revision']),('Plan the kite festival','Confirm the venue',3))
                store.update_goal(goal['id'],dict(title='Mixed edit',steps=[dict(id='visit',title='Visit venue',status='pending')],expectedRevision=3))
                self.assertEqual(next(g for g in store.list_goals() if g['id']==child['id'])['parentId'],goal['id'])
            finally: store.close()

    def test_space_idempotence_owner_corrections_missing_and_forgotten_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            store=LocalStore(':memory:'); workspace=WorkspaceService(Path(folder)); spaces=Spaces(store,workspace)
            try:
                chat=ChatSessions(store).create({}); message=store.add_message('user','Synthetic project',session_id=chat['id'])
                origin=dict(creator='assistant',sourceMessageId=message['id'],runId='run-one')
                goal=store.create_goal(dict(title='Kite festival'),origin)
                (Path(folder)/'plan.md').write_text('Synthetic artifact')
                body=dict(title='Festival project',links=[dict(kind='chat',id=chat['id']),dict(kind='goal',id=goal['id']),dict(kind='artifact',id='plan.md')])
                space=spaces.save(body,origin)
                self.assertEqual(space['id'],spaces.save(body,origin)['id'])
                self.assertEqual(len(space['links']),3)
                self.assertEqual(goal['id'],store.create_goal(dict(title='Kite festival'),origin)['id'])
                with self.assertRaises(ValueError): spaces.save(dict(id=space['id'],expectedRevision=1,links=[dict(kind='artifact',id='../private')]),origin)
                changed=spaces.save(dict(id=space['id'],expectedRevision=1,remove=[dict(kind='goal',id=goal['id'])]),owner=True)
                with self.assertRaisesRegex(ValueError,'removed'): spaces.save(dict(id=space['id'],expectedRevision=changed['revision'],links=[dict(kind='goal',id=goal['id'])]),origin)
                with self.assertRaisesRegex(ValueError,'protected'): spaces.save(dict(id=space['id'],title='Override',expectedRevision=changed['revision']),origin)
                self.assertTrue(store.list_goals())
                store.db.execute('INSERT INTO retired_document_sources VALUES (?)',('message:'+message['id'],))
                self.assertEqual(spaces.read(space['id'])['links'],[])
                self.assertFalse(store.list_goals()[0]['sourceAvailable'])
            finally: store.close()

    def test_generated_titles_owner_wins_and_source_forgetting(self):
        store=LocalStore(':memory:'); chats=ChatSessions(store)
        try:
            chat=chats.create({}); source=store.add_message('user','hey',session_id=chat['id'])
            self.assertEqual(chats.get(chat['id'])['title'],'New conversation')
            title=chats.generate_title(chat['id'],'Kite festival planning',1,source['id'])
            self.assertEqual(title['titleOrigin'],'generated')
            chats.update(chat['id'],dict(title='My private choice'))
            with self.assertRaisesRegex(ValueError,'owner'): chats.generate_title(chat['id'],'Overwritten title',2,source['id'])
            other=chats.create({}); other_source=store.add_message('user','hey',session_id=other['id'])
            chats.generate_title(other['id'],'Garden project',1,other_source['id'])
            store.db.execute('INSERT INTO retired_document_sources VALUES (?)',('message:'+other_source['id'],))
            self.assertEqual(chats.get(other['id'])['title'],'New conversation')
            self.assertEqual(chats.get(chat['id'])['title'],'My private choice')
            with self.assertRaises(ValueError): chats.generate_title(other['id'],'Contact example@example.com',3,other_source['id'])
            chats.update(other['id'],dict(archived=True))
            with self.assertRaises(ValueError): chats.generate_title(other['id'],'Archived work',3,other_source['id'])
        finally: store.close()


class ProjectRuntimeTests(OfflineAsyncCase):
    asyncSetUp=runtime_fixture.RuntimeTests.asyncSetUp
    asyncTearDown=runtime_fixture.RuntimeTests.asyncTearDown
    runner=runtime_fixture.RuntimeTests.runner
    request=runtime_fixture.RuntimeTests.request

    async def test_malformed_steps_leave_goal_and_revision_unchanged(self):
        goal = await self.runtime.operate('goals', dict(action='create', title='Festival', steps=['Book hall']))
        original = self.runtime.store.list_goals()
        path = '/goals/' + goal['id']
        for steps in (None, 'Book hall', {}, False, [None], ['OK', 42], [[]], [{'title': 'Missing ID'}]):
            with self.subTest(steps=steps):
                patch = dict(title='Changed', steps=steps, expectedRevision=goal['revision'])
                with self.assertRaises(ValueError):
                    await self.runtime.operate('goals', dict(action='update', id=goal['id'], **patch))
                self.assertEqual(self.runtime.store.list_goals(), original)
                status, _ = await self.request(path, patch, 'PATCH')
                self.assertEqual(status, 400)
                self.assertEqual(self.runtime.store.list_goals(), original)
        renamed = await self.runtime.operate('goals', dict(action='update', id=goal['id'], title='Kites'))
        self.assertEqual(renamed['steps'], goal['steps'])
        changed = await self.runtime.operate('goals', dict(action='update', id=goal['id'], steps=['Send invites']))
        self.assertEqual(changed['steps'][0]['status'], 'pending')
        self.assertEqual(changed['steps'][0]['title'], 'Send invites')
        cleared = await self.runtime.operate('goals', dict(action='update', id=goal['id'], steps=[]))
        self.assertEqual(cleared['steps'], [])

    async def test_invalid_goal_creation_never_saves_a_partial_list(self):
        for steps in ('Book hall', {}, 0, [None], ['OK', False]):
            with self.subTest(steps=steps):
                body = dict(title='Festival', steps=steps)
                with self.assertRaises(ValueError):
                    await self.runtime.operate('goals', dict(action='create', **body))
                status, _ = await self.request('/goals', body)
                self.assertEqual(status, 400)
        self.assertEqual(self.runtime.store.list_goals(), [])
        created = await self.runtime.operate('goals', dict(action='create', title='Festival', steps=None))
        self.assertEqual(created['steps'], [])

    async def test_real_agent_creates_sourced_goal_child_document_artifact_space_and_title(self):
        observed={}
        async def runner(config,prompt,context,caps):
            async def operate(operation,body): return await caps.operate(operation,json.dumps(body))
            goal=await operate('goals',dict(action='create',title='Plan festival',description='Choose venue'))
            goal=await operate('goals',dict(action='update',id=goal['id'],title='Plan kite festival',description='Confirm venue',expectedRevision=goal['revision']))
            child=await operate('goals',dict(action='create',title='Reserve park',parentId=goal['id']))
            doc=await operate('memory_documents',dict(action='save',path='memory/agent/festival.md',content='# Festival plan',sourceIds=['message:'+goal['sourceMessageId']]))
            await operate('files',dict(action='write',path='festival.md',content='Synthetic festival artifact'))
            space=await operate('spaces',dict(action='save',title='Kite festival',links=[dict(kind='chat',id=goal['sourceSessionId']),dict(kind='document',id=doc['id']),dict(kind='artifact',id='festival.md'),dict(kind='goal',id=goal['id'])]))
            await operate('chat_title',dict(title='Festival preparation'))
            observed.update(goal=goal,child=child,space=space)
            caps.on_usage(5,5)
            return 'Project organized'
        self.runtime.runner=runner
        chat=self.runtime.chats.create({})
        status,data=await self.request('/chat',dict(message='hey',sessionId=chat['id']))
        self.assertEqual(status,200,data)
        goal=observed['goal']
        self.assertEqual(goal['creator'],'assistant')
        self.assertEqual(goal['sourceSessionId'],chat['id'])
        self.assertEqual(observed['child']['parentId'],goal['id'])
        self.assertEqual(len(observed['space']['links']),4)
        self.assertEqual(self.runtime.chats.get(chat['id'])['title'],'Festival preparation')
        self.assertEqual(len(self.runtime.chats.messages(chat['id'])['messages']),2)
        status,data=await self.request('/goals/'+goal['id'],dict(description='Owner refinement',expectedRevision=goal['revision']),'PATCH')
        self.assertEqual(status,200,data)
        self.assertEqual(data['description'],'Owner refinement')
        status,data=await self.request('/goals/'+goal['id'],dict(steps=[dict(id='unsupported',title='Unsupported',status='completed')]),'PATCH')
        self.assertEqual(status,400,data)
        with self.assertRaisesRegex(ValueError,'evidence'):
            await self.runtime.operate('goals',dict(action='update',id=goal['id'],steps=[dict(id='unsupported',title='Unsupported',status='completed')]))
        with self.assertRaisesRegex(ValueError,'owning'):
            await self.runtime.operate('complete_goal_step',dict(goalId=goal['id'],stepId='unsupported',result='claim'))

    async def test_owner_title_race_and_unknown_goal_patch(self):
        chat=self.runtime.chats.create({})
        async def runner(config,prompt,context,caps):
            self.runtime.chats.update(chat['id'],dict(title='Owner title'))
            with self.assertRaisesRegex(ValueError,'owner'):
                await caps.operate('chat_title',json.dumps(dict(title='Generated title')))
            caps.on_usage(5,5)
            return 'Done'
        self.runtime.runner=runner
        status,data=await self.request('/chat',dict(message='Synthetic topic',sessionId=chat['id']))
        self.assertEqual(status,200,data)
        self.assertEqual(self.runtime.chats.get(chat['id'])['title'],'Owner title')
        goal=self.runtime.store.create_goal(dict(title='Original'))
        with self.assertRaisesRegex(ValueError,'Invalid'):
            await self.runtime.operate('goals',dict(action='update',id=goal['id'],title='Changed',unknown='fail'))
        self.assertEqual(self.runtime.store.list_goals()[0]['title'],'Original')
