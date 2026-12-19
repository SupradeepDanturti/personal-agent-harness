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
