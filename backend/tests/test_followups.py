import asyncio
import json

from tests import test_runtime
from tests.offline_loop import OfflineAsyncCase


class FollowupTests(OfflineAsyncCase):
    asyncSetUp = test_runtime.RuntimeTests.asyncSetUp
    asyncTearDown = test_runtime.RuntimeTests.asyncTearDown
    movie = 'Add Interstellar to my movie list'
    drama = 'Add Goblin to my K-drama list'

    async def runner(self, config, prompt, context, caps):
        caps.on_usage(1, 1)
        if prompt.startswith('Classify follow-up'):
            self.assertTrue(caps.read_only)
            self.assertIsNone(caps.operate)
            return json.dumps(dict(add=json.loads(prompt.splitlines()[1])['id']))
        if prompt.startswith('Combine replies'):
            self.assertTrue(caps.read_only)
            self.assertIsNone(caps.operate)
            return 'Added Interstellar and Goblin'
        if prompt == self.drama:
            self.assertEqual(self.runtime.chat_turns.get('b')['leaderId'], 'a')
        if hasattr(self, 'lists'):
            name, title = ('Movies', 'Interstellar') if prompt == self.movie else ('K-drama', 'Goblin')
            await caps.operate('append', json.dumps(dict(name=name, title=title)))
        self.writes.append(prompt)
        return 'Done ' + prompt

    def submit(self, identifier, message):
        return self.runtime.submit_chat(dict(requestId=identifier, message=message))[1]

    def barrier(self, prefix):
        entered, release = asyncio.Event(), asyncio.Event()

        async def blocked(config, prompt, context, caps):
            if prompt.startswith(prefix):
                entered.set()
                await release.wait()
            return await self.runner(config, prompt, context, caps)

        self.runtime.runner = blocked
        return entered, release

    async def check_pair(self, inflight):
        self.writes = []
        self.lists = {'Movies': [], 'K-drama': []}
        entered, release = asyncio.Event(), asyncio.Event()

        async def append(operation, args, *extra, **kwargs):
            if args['name'] == 'Movies':
                entered.set()
                await release.wait()
            self.lists[args['name']].append(args['title'])
            return dict(ok=True)

        self.runtime.operate = append
        first = self.submit('a', self.movie)
        if inflight:
            await asyncio.wait_for(entered.wait(), 5)
        second = self.submit('b', self.drama)
        release.set()
        await asyncio.wait_for(asyncio.gather(first, second), 5)
        self.assertEqual(self.writes, [self.movie, self.drama])
        turns = self.runtime.chat_turns
        self.assertEqual(self.lists, {'Movies': ['Interstellar'], 'K-drama': ['Goblin']})
        reply = turns.get('a')['assistantMessageId']
        self.assertEqual(turns.get('b')['assistantMessageId'], reply)
        self.assertEqual(turns.message_content(reply), 'Added Interstellar and Goblin')
        self.assertEqual(len(self.runtime.store.list_messages(10)), 3)
        history = self.runtime.store.list_messages(10, session_id='legacy', for_agent=True)
        self.assertEqual([row['content'] for row in history], [self.movie, self.drama, 'Added Interstellar and Goblin'])
        self.assertIsNone(self.submit('b', self.drama))

    async def test_conversational_pair_keeps_previous_result(self):
        first = 'Could you suggest something to cook?'
        second = 'What could I serve with that?'
        calls = []

        async def runner(config, prompt, context, caps):
            caps.on_usage(1, 1)
            if prompt.startswith('Classify follow-up'):
                return json.dumps(dict(add='b'))
            if prompt.startswith('Combine replies'):
                return 'Chickpea tacos with slaw'
            calls.append(prompt)
            if prompt == second:
                self.assertIn('Chickpea tacos', context)
                return 'Slaw'
            return 'Chickpea tacos'

        self.runtime.runner = runner
        await asyncio.gather(self.submit('a', first), self.submit('b', second))
        turns = self.runtime.chat_turns
        reply = turns.get('a')['assistantMessageId']
        self.assertEqual(calls, [first, second])
        self.assertEqual(turns.get('b')['status'], 'succeeded')
        self.assertEqual(turns.get('b')['assistantMessageId'], reply)
        self.assertEqual(turns.message_content(reply), 'Chickpea tacos with slaw')

    async def test_already_queued(self):
        await self.check_pair(False)

    async def test_in_flight(self):
        await self.check_pair(True)

    async def test_cancel_during_decision(self):
        self.writes = []
        entered, release = self.barrier('Classify')
        first = self.submit('a', self.movie)
        second = self.submit('b', self.drama)
        await asyncio.wait_for(entered.wait(), 5)
        await self.runtime.cancel_chat('b', 'queued')
        release.set()
        await asyncio.wait_for(asyncio.gather(first, second), 5)
        self.assertEqual(self.writes, [self.movie])
        self.assertEqual(self.runtime.chat_turns.get('b')['status'], 'cancelled')

    async def test_recover_claim(self):
        turns = self.runtime.chat_turns
        leader = turns.accept('a', 'legacy', self.movie)
        candidate = turns.accept('b', 'legacy', self.drama)
        turns.start('a')
        self.assertTrue(turns.claim(leader, candidate))
        turns.recover()
        self.assertIsNone(turns.next_queued())
        for identifier in ('a', 'b'):
            self.assertEqual(turns.get(identifier)['status'], 'interrupted')

    async def test_partial_failure(self):
        self.writes = []

        async def unavailable(config, prompt, context, caps):
            if prompt == self.drama:
                raise ValueError('Unavailable list')
            return await self.runner(config, prompt, context, caps)

        self.runtime.runner = unavailable
        await asyncio.gather(self.submit('a', self.movie), self.submit('b', self.drama))
        turns = self.runtime.chat_turns
        self.assertEqual(turns.get('a')['status'], 'succeeded')
        self.assertEqual(turns.get('b')['status'], 'failed')
        reply = turns.get('b')['assistantMessageId']
        self.assertEqual(reply, turns.get('a')['assistantMessageId'])
        self.assertIn(self.movie, turns.message_content(reply))
        self.assertIn('Unavailable list', turns.message_content(reply))

    async def test_failed_leader_releases_unused_claim(self):
        async def fail(config, prompt, context, caps):
            if prompt == self.movie:
                raise ValueError('Failed')
            if prompt == self.drama:
                return 'Added Goblin'
            return await self.runner(config, prompt, context, caps)

        self.runtime.runner = fail
        await asyncio.wait_for(asyncio.gather(self.submit('a', self.movie), self.submit('b', self.drama)), 5)
        turns = self.runtime.chat_turns
        self.assertEqual(turns.get('a')['status'], 'failed')
        self.assertEqual(turns.get('b')['status'], 'succeeded')
        self.assertIsNone(turns.get('b')['leaderId'])

    async def test_unrelated_request_stays_separate(self):
        calls = []

        async def separate(config, prompt, context, caps):
            caps.on_usage(1, 1)
            if prompt.startswith('Classify follow-up'):
                return '{}'
            calls.append(prompt)
            return 'Processed ' + prompt

        self.runtime.runner = separate
        weather = 'Show the weather'
        await asyncio.gather(self.submit('a', self.movie), self.submit('b', weather))
        turns = self.runtime.chat_turns
        self.assertEqual(calls, [self.movie, weather])
        self.assertNotEqual(turns.get('a')['assistantMessageId'], turns.get('b')['assistantMessageId'])

    async def test_synthesis_error_preserves_both_results(self):
        self.writes = []

        async def unavailable(config, prompt, context, caps):
            if prompt.startswith('Combine replies'):
                raise ValueError('No synthesis')
            return await self.runner(config, prompt, context, caps)

        self.runtime.runner = unavailable
        await asyncio.gather(self.submit('a', self.movie), self.submit('b', self.drama))
        turns = self.runtime.chat_turns
        reply = turns.message_content(turns.get('a')['assistantMessageId'])
        self.assertIn(self.movie, reply)
        self.assertIn(self.drama, reply)
        self.assertEqual(self.writes, [self.movie, self.drama])

    correction = 'Actually, put it in Watched instead'

    async def check_correction(self, after=False, approval=False):
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        original = self.runtime.operate

        async def operate(operation, args, *extra, **kwargs):
            if operation == 'chat_title':
                return {}
            calls.append(args)
            if approval:
                return await original(operation, args, *extra, **kwargs)
            return dict(ok=True)

        async def runner(config, prompt, context, caps):
            caps.on_usage(1, 1)
            if prompt.startswith('Classify follow-up'):
                return json.dumps(dict(correct='b'))
            if prompt.startswith('Apply correction'):
                data = json.loads(prompt.splitlines()[1])
                self.assertEqual(data['correction'], self.correction)
                if after:
                    self.assertIsNone(caps.operate)
                    self.assertEqual(data['priorAttempts'][0]['status'], 'proposed' if approval else 'completed')
                    outcome = data['priorAttempts'][0]['outcome']
                    if approval:
                        self.assertEqual(outcome['status'], 'pending')
                        return 'Approval pending'
                    self.assertTrue(outcome['ok'])
                    return 'Movies updated. Move it?'
                self.assertFalse(data['priorAttempts'])
                await caps.operate('append', json.dumps(dict(name='Watched')))
                return 'Watched updated'
            self.assertEqual(prompt, self.movie)
            await caps.operate('chat_title', '{}')
            if after:
                if approval:
                    await caps.operate('propose_action', json.dumps(dict(kind='skill.save',
                        payload=dict(name='movies', content='Interstellar'))))
                else:
                    await caps.operate('append', json.dumps(dict(name='Movies')))
            entered.set()
            await release.wait()
            await asyncio.gather(*(caps.operate('append', json.dumps(dict(name='Movies'))) for _ in range(2)))
            return 'Obsolete draft'

        self.runtime.runner = runner
        self.runtime.operate = operate
        first = self.submit('a', self.movie)
        await asyncio.wait_for(entered.wait(), 5)
        second = self.submit('b', self.correction)
        release.set()
        await asyncio.wait_for(asyncio.gather(first, second), 5)
        turns = self.runtime.chat_turns
        reply = turns.get('a')['assistantMessageId']
        self.assertEqual(reply, turns.get('b')['assistantMessageId'])
        self.assertEqual(turns.message_content(reply), 'Approval pending' if approval else
                         'Movies updated. Move it?' if after else 'Watched updated')
        self.assertEqual(len(calls), 1)
        if approval:
            self.assertEqual(calls[0]['payload']['name'], 'movies')
        else:
            self.assertEqual(calls[0]['name'], 'Movies' if after else 'Watched')
        self.assertIsNone(self.submit('a', self.movie))
        self.assertIsNone(self.submit('b', self.correction))

    async def test_correction_before_parallel_writes(self):
        await self.check_correction()

    async def test_correction_after_write(self):
        await self.check_correction(after=True)

    async def test_correction_after_proposal(self):
        await self.check_correction(after=True, approval=True)

    async def test_model_mismatch(self):
        turns = self.runtime.chat_turns
        leader = turns.accept('a', 'legacy', self.movie)
        turns.accept('b', 'legacy', self.correction, model_id='different')
        turns.start('a')
        self.assertIsNone(await self.runtime.claim_followup(leader, self.movie))
        self.assertEqual(turns.next_queued()['id'], 'b')

    async def test_restart_after_write(self):
        turns = self.runtime.chat_turns
        entered, release = asyncio.Event(), asyncio.Event()

        async def runner(config, prompt, context, caps):
            caps.on_usage(1, 1)
            if prompt.startswith('Classify follow-up'):
                return json.dumps(dict(add='b'))
            await caps.operate('files', json.dumps(dict(action='write', path='movies.md', content='Interstellar')))
            entered.set()
            await release.wait()
            return 'Done'

        self.runtime.runner = runner
        first = self.submit('a', self.movie)
        second = self.submit('b', self.drama)
        await asyncio.wait_for(entered.wait(), 5)
        turns.recover()
        release.set()
        await asyncio.wait_for(asyncio.gather(first, second), 5)
        self.assertEqual((self.root / 'workspace/movies.md').read_text(), 'Interstellar')
        self.assertIn('write completed', turns.get('a')['error'])
        self.assertIsNone(self.submit('a', self.movie))
        self.assertIsNone(self.submit('b', self.drama))
        self.assertIsNone(turns.next_queued())

    async def test_cancel_correction_during_classification(self):
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def runner(config, prompt, context, caps):
            caps.on_usage(1, 1)
            if prompt.startswith('Classify follow-up'):
                entered.set()
                await release.wait()
                return json.dumps(dict(correct='b'))
            calls.append(prompt)
            return 'Done'

        self.runtime.runner = runner
        first = self.submit('a', self.movie)
        second = self.submit('b', self.correction)
        await asyncio.wait_for(entered.wait(), 5)
        await self.runtime.cancel_chat('b', 'queued')
        release.set()
        await asyncio.wait_for(asyncio.gather(first, second), 5)
        self.assertEqual(calls, [self.movie])
        self.assertEqual(self.runtime.chat_turns.get('b')['status'], 'cancelled')
