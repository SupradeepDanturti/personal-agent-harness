import asyncio
import base64
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from harness.application.runtime import Runtime
from harness.core.config import Config
from harness.persistence.message_reactions import MessageReactions
from harness.persistence.store import LocalStore
from tests.offline_loop import OfflineAsyncCase


class DiscoveryTests(OfflineAsyncCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path.cwd())
        root = Path(self.tmp.name)
        self.config = Config(root=root, data_dir=root / '.assistant', token='synthetic-access-token-at-least-24-characters',
                             api_key='synthetic', encryption_secret='synthetic-encryption-key-at-least-24-characters', run_token_reservation=100, daily_token_limit=10000)
        self.runtime = Runtime(self.config, runner=self.runner)
        self.store = self.runtime.store
        self.store.set_setting('nightlyDreamEnabled', False)
        self.message = self.store.add_message('user', 'Retained project source')

    async def runner(self, config, prompt, context, caps):
        caps.on_usage(1, 1)
        return 'Complete'

    async def asyncTearDown(self):
        await self.runtime.close()
        self.tmp.cleanup()

    def card(self, **patch):
        return dict(kind='idea', headline='Review the project plan', summary='A useful project result',
                    reason='The retained plan has a clear next step', deliveryKey='project-review',
                    proposedAction='Review the plan before making changes', sourceIds=['message:' + self.message['id']], **patch)

    async def request(self, path, body=None):
        response = await self.runtime.dispatch('GET' if body is None else 'POST', '/api' + path, body)
        return response.status_code, json.loads(response.body)

    async def test_real_run_publishes_once_and_failure_publishes_nothing(self):
        seen = []
        async def runner(config, prompt, context, caps):
            self.assertIn('DISCOVERY GUIDANCE', context)
            first = await caps.operate('discovery', json.dumps(dict(self.card(), action='publish')))
            second = await caps.operate('discovery', json.dumps(dict(self.card(), action='publish')))
            self.assertEqual(first['id'], second['id'])
            self.assertEqual(self.runtime.discovery.items(), [])
            seen.append(first['id'])
            caps.on_usage(2, 2)
            return 'Done'
        self.runtime.runner = runner
        await self.runtime.model('Complete project work', 'Retained context')
        self.assertEqual([item['id'] for item in self.runtime.discovery.items()], seen)
        self.assertEqual(self.runtime.discovery.items()[0]['author'], 'assistant')
        async def failing(config, prompt, context, caps):
            await caps.operate('discovery', json.dumps(dict(self.card(), action='publish', headline='Failed work', deliveryKey='failed')))
            raise ValueError('Synthetic failure')
        self.runtime.runner = failing
        with self.assertRaisesRegex(ValueError, 'Synthetic failure'): await self.runtime.model('Fail', '')
        self.assertEqual(len(self.runtime.discovery.items()), 1)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM discovery_items WHERE state='pending'").fetchone()[0], 0)

    async def test_restart_discards_unpublished_cards_without_touching_delivered_work(self):
        delivered = self.runtime.discovery.publish(self.card(), {'runId': 'delivered'})
        self.runtime.discovery.finish('delivered', True)
        interrupted = self.runtime.discovery.publish(dict(self.card(), headline='Interrupted result', deliveryKey='interrupted'), {'runId': 'interrupted'})
        self.assertEqual(self.runtime.discovery.recover(), 1)
        self.assertEqual([item['id'] for item in self.runtime.discovery.items()], [delivered['id']])
        retried = self.runtime.discovery.publish(dict(self.card(), headline='Interrupted result', deliveryKey='interrupted'), {'runId': 'retried'})
        self.assertNotEqual(interrupted['id'], retried['id'])

    async def test_disabled_generation_limits_expiry_and_read_only(self):
        self.runtime.discovery.configure(dict(enabled=False, instructions='Only meaningful results', dailyLimit=1))
        with self.assertRaisesRegex(ValueError, 'disabled'): self.runtime.discovery.publish(self.card(), {'runId': 'run'})
        self.runtime.discovery.configure(dict(enabled=True, instructions='', dailyLimit=1))
        first = self.runtime.discovery.publish(self.card(), {'runId': 'run'})
        self.runtime.discovery.finish('run', True)
        with self.assertRaisesRegex(ValueError, 'limit'): self.runtime.discovery.publish(dict(self.card(), headline='Another', deliveryKey='other'), {'runId': 'other'})
        with self.assertRaisesRegex(ValueError, 'read-only'): await self.runtime.operate('discovery', {'action': 'publish'}, read_only=True)
        self.store.db.execute('UPDATE discovery_items SET expires_at=1 WHERE id=?', (first['id'],))
        self.assertEqual(self.runtime.discovery.items(), [])
        with self.assertRaisesRegex(ValueError, 'unavailable'): self.runtime.discovery.discuss(first['id'])

    async def test_feedback_ranking_undo_restart_and_no_actions(self):
        first = self.runtime.discovery.publish(self.card(), {'runId': 'a'})
        second = self.runtime.discovery.publish(dict(self.card(), headline='Explore the timeline', deliveryKey='timeline'), {'runId': 'b'})
        self.runtime.discovery.finish('a', True); self.runtime.discovery.finish('b', True)
        self.runtime.discovery.feedback(first['id'], 'more')
        self.assertEqual(self.runtime.discovery.get(second['id'])['rank'], 1)
        self.runtime.discovery.feedback(first['id'], 'less')
        self.assertEqual(len(self.runtime.discovery.items()), 1)
        self.assertEqual(self.runtime.discovery.get(second['id'])['rank'], -1)
        self.runtime.discovery.feedback(first['id'], None)
        self.assertEqual(len(self.runtime.discovery.items()), 2)
        self.assertEqual(self.store.list_tasks(), [])
        self.assertEqual(self.store.list_approvals(), [])
        self.runtime.discovery.feedback(first['id'], 'less')
        self.store.close()
        self.runtime.store = self.store = LocalStore(self.config.database_path)
        self.runtime.discovery.store = self.store
        self.assertEqual(len(self.runtime.discovery.items()), 1)

    async def test_discussion_is_only_a_draft_and_provenance_is_trusted(self):
        turn, worker = self.runtime.submit_chat({'message': 'A real source', 'requestId': 'discovery-source', 'sessionId': 'legacy'})
        if worker: await worker
        result = self.runtime.discovery.publish(dict(self.card(), sessionId='invented', runId='invented'),
                                                {'runId': 'trusted', 'chatTurnId': turn['id']})
        self.runtime.discovery.finish('trusted', True)
        item = self.runtime.discovery.get(result['id'])
        self.assertEqual(item['runId'], 'trusted'); self.assertEqual(item['sessionId'], 'legacy')
        before = len(self.store.list_messages())
        status, draft = await self.request('/discovery/' + item['id'] + '/discuss', {})
        self.assertEqual(status, 200)
        self.assertIn('message:' + self.message['id'], draft['draft'])
        self.assertEqual(len(self.store.list_messages()), before)

    async def test_source_correction_or_forgetting_removes_only_related_cards(self):
        first = self.runtime.discovery.publish(self.card(), {'runId': 'a'})
        self.runtime.discovery.finish('a', True)
        other_message = self.store.add_message('user', 'Unrelated source')
        other = self.runtime.discovery.publish(dict(self.card(), sourceIds=['message:' + other_message['id']], headline='Unrelated idea', deliveryKey='unrelated'), {'runId': 'b'})
        self.runtime.discovery.finish('b', True)
        memory = self.store.save_memory(dict(text='A forgotten marker', source='user', provenance='explicit', sourceIds=[self.message['id']]))
        self.store.forget_memory(memory['id'], True)
        self.assertEqual([i['id'] for i in self.runtime.discovery.items()], [other['id']])
        self.store.db.execute('UPDATE messages SET content=? WHERE id=?', ('Corrected source', other_message['id']))
        self.assertEqual(self.runtime.discovery.items(), [])
        self.assertIsNone(self.store.db.execute('SELECT id FROM discovery_items WHERE id=?', (first['id'],)).fetchone())

    async def test_forgetting_unicode_claim_removes_matching_text_with_unrelated_sources(self):
        phrase = 'caf\u00e9 preference\nsecond line'
        memory = self.store.save_memory(dict(text=phrase, source='user', provenance='explicit', sourceIds=['owner-entry']))
        related = self.runtime.discovery.publish(dict(self.card(), summary=phrase), {'runId': 'unicode'})
        self.runtime.discovery.finish('unicode', True)
        self.store.forget_memory(memory['id'], False)
        self.assertIsNone(self.store.db.execute('SELECT id FROM discovery_items WHERE id=?', (related['id'],)).fetchone())

    async def test_background_task_cards_wait_for_completion_and_keep_current_task_source(self):
        async def runner(config, prompt, context, caps):
            task = self.store.list_tasks()[0]
            await caps.operate('discovery', json.dumps(dict(self.card(), action='publish', sourceIds=['task:' + task['id']])))
            self.assertEqual(self.runtime.discovery.items(), [])
            caps.on_usage(1, 1)
            return 'Completed project analysis'
        self.runtime.runner = runner
        task = self.store.create_task(dict(prompt='Analyze project'))
        await self.runtime.run_task(task)
        items = self.runtime.discovery.items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['taskId'], task['id'])
        self.assertEqual(self.store.get_task(task['id'])['status'], 'completed')
        self.store.db.execute('DELETE FROM tasks WHERE id=?', (task['id'],))
        self.assertEqual(self.runtime.discovery.items(), [])

    async def test_export_omits_retired_raw_source_even_when_history_was_retained(self):
        memory = self.store.save_memory(dict(text='FORGOTTEN_CLAIM_MARKER', source='user', provenance='explicit', sourceIds=[self.message['id']]))
        self.store.forget_memory(memory['id'], False)
        self.assertIn(self.message['id'], [message['id'] for message in self.store.list_messages()])
        records = self.runtime.readable_export.records([dict(kind='conversation', id='legacy')])
        self.assertEqual(records[0]['messages'], [])
        self.assertNotIn('FORGOTTEN_CLAIM_MARKER', json.dumps(records))

    async def test_export_accepts_valid_nightly_document_source_references(self):
        source = self.runtime.documents.save(dict(path='memory/agent/reviewed.md', content='Unselected source document', sourceIds=[]),
                                             owner=True, privacy_revision=self.store.revision())
        dream = self.runtime.documents.save(dict(path='memory/dreams/2026-12-12.md', content='Selected nightly document',
                                                sourceIds=['document:' + source['id']]), nightly=True, privacy_revision=self.store.revision())
        records = self.runtime.readable_export.records([dict(kind='document', id=dream['id'])])
        self.assertEqual(len(records), 1)
        self.assertNotIn('Unselected source document', json.dumps(records))
        self.assertIn('document:' + source['id'], json.dumps(records))

    async def test_export_selection_reactions_safe_manifest_and_revision_conflict(self):
        other = self.runtime.chats.create({'title': 'Unrelated PRIVATE_MARKER'})
        self.store.add_message('user', 'UNRELATED_BODY_MARKER', session_id=other['id'])
        self.store.set_setting('localOperationalSetting', 'CONFIGURATION_MARKER')
        self.store.add_message('user', '[forgotten] REDACTED_MARKER')
        MessageReactions(self.store).set_assistant('legacy', self.message['id'], 'celebrate')
        goal = self.store.create_goal(dict(title='Exported goal', description='Owner plan', steps=[]))
        document = self.runtime.documents.save(dict(path='memory/agent/export.md', content='A sourced document',
            sourceIds=['message:' + self.message['id']]), privacy_revision=self.store.revision())
        selection = [dict(kind='conversation', id='legacy'), dict(kind='goal', id=goal['id']), dict(kind='document', id=document['id'])]
        preview = self.runtime.readable_export.preview(selection)
        exported = self.runtime.readable_export.download(selection, preview['digest'])
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(exported['base64']))) as archive:
            self.assertEqual(set(archive.namelist()), {'manifest.json', 'records.json', 'work.md'})
            records = archive.read('records.json').decode()
            self.assertIn('celebrate', records); self.assertIn('assistant', records)
            for marker in ('PRIVATE_MARKER', 'UNRELATED_BODY_MARKER', 'CONFIGURATION_MARKER', 'REDACTED_MARKER'):
                self.assertNotIn(marker, records)
            self.assertEqual(json.loads(archive.read('manifest.json'))['schemaVersion'], 1)
            self.assertIn('A sourced document', archive.read('work.md').decode())
        self.store.add_message('user', 'Source changed')
        with self.assertRaisesRegex(ValueError, 'changed since preview'): self.runtime.readable_export.download(selection, preview['digest'])
        with self.assertRaisesRegex(ValueError, 'Select'): self.runtime.readable_export.preview([])
        self.store.add_message('user', 'Bearer\n' + 's' * 40, session_id=other['id'])
        with self.assertRaisesRegex(ValueError, 'credential-like'): self.runtime.readable_export.preview([dict(kind='conversation', id=other['id'])])
        with self.assertRaisesRegex(ValueError, 'unavailable'): self.runtime.readable_export.preview([dict(kind='goal', id='missing')])


if __name__ == '__main__': unittest.main()
