"""Goal title and description edits (issue #49)."""
# Import the module, not the class, so unittest does not run its tests again here.
from harness.application.runtime import Runtime
from tests import test_runtime
from tests.offline_loop import OfflineAsyncCase


class GoalEditTests(OfflineAsyncCase):
    # Borrow the temporary database and fake model used by the runtime tests.
    asyncSetUp = test_runtime.RuntimeTests.asyncSetUp
    asyncTearDown = test_runtime.RuntimeTests.asyncTearDown
    runner = test_runtime.RuntimeTests.runner
    request = test_runtime.RuntimeTests.request

    def make_goal(self):
        return self.runtime.store.create_goal(dict(title='Plan the festival', description='Choose a day'))

    def saved(self, goal):
        return next(g for g in self.runtime.store.list_goals() if g['id'] == goal['id'])

    async def test_agent_can_edit_title_and_description(self):
        goal = self.make_goal()
        await self.runtime.operate('goals', {'action': 'update', 'id': goal['id'],
                                             'title': 'Plan the kite festival', 'description': 'Confirm the venue'})
        self.assertEqual(self.saved(goal)['title'], 'Plan the kite festival')
        self.assertEqual(self.saved(goal)['description'], 'Confirm the venue')

    async def test_owner_route_can_edit_description(self):
        goal = self.make_goal()
        status, _ = await self.request(f"/goals/{goal['id']}", {'description': 'Confirm the venue'}, 'PATCH')
        self.assertEqual(status, 200)
        self.assertEqual(self.saved(goal)['description'], 'Confirm the venue')

    async def test_invalid_title_changes_nothing(self):
        goal = self.make_goal()
        with self.assertRaisesRegex(ValueError, 'title'):
            await self.runtime.operate('goals', {'action': 'update', 'id': goal['id'],
                                                 'title': '', 'status': 'paused'})
        self.assertEqual(self.saved(goal)['status'], 'active')

    async def test_bad_edits_are_rejected_by_both_routes(self):
        goal = self.make_goal()
        cases = [({}, 'no goal fields'), ({'titel': 'Typo'}, 'Invalid goal'),
                 ({'description': None}, 'description'), ({'description': 123}, 'description')]
        for patch, message in cases:
            with self.subTest(route='agent', patch=patch), self.assertRaisesRegex(ValueError, message):
                await self.runtime.operate('goals', {'action': 'update', 'id': goal['id'], **patch})
            with self.subTest(route='app', patch=patch):
                status, body = await self.request(f"/goals/{goal['id']}", patch, 'PATCH')
                self.assertGreaterEqual(status, 400)
                self.assertRegex(body['error'], message)
        self.assertEqual(self.saved(goal), goal)

    async def test_description_can_be_cleared(self):
        goal = self.make_goal()
        await self.runtime.operate('goals', {'action': 'update', 'id': goal['id'], 'description': ''})
        self.assertEqual(self.saved(goal)['description'], '')

    async def test_agent_cannot_mark_a_step_completed(self):
        goal = self.make_goal()
        steps = [{'id': 'one', 'title': 'Book the venue', 'status': 'completed'}]
        with self.assertRaisesRegex(ValueError, 'evidence'):
            await self.runtime.operate('goals', {'action': 'update', 'id': goal['id'], 'steps': steps})
        self.assertEqual(self.saved(goal)['steps'], [])

    async def restart(self):
        # Close the app and open it again on the same database file.
        await self.runtime.close()
        self.runtime = Runtime(self.config, browser=self.browser, google=self.google, runner=self.runner)

    async def test_single_field_edits_survive_restart(self):
        for field, value in (('title', 'Plan the kite festival'), ('description', 'Confirm the venue')):
            with self.subTest(field=field):
                goal = self.make_goal()
                await self.runtime.operate('goals', {'action': 'update', 'id': goal['id'], field: value})
                await self.restart()
                saved = self.saved(goal)
                self.assertEqual(saved[field], value)
                other = 'description' if field == 'title' else 'title'
                self.assertEqual(saved[other], goal[other])

    async def test_missing_goal_is_an_explicit_failure(self):
        with self.assertRaisesRegex(ValueError, 'Goal not found'):
            await self.runtime.operate('goals', {'action': 'update', 'id': 'missing', 'title': 'New'})
        status, body = await self.request('/goals/missing', {'title': 'New'}, 'PATCH')
        self.assertGreaterEqual(status, 400)
        self.assertRegex(body['error'], 'Goal not found')

    async def test_invalid_new_goals_are_not_saved(self):
        step = {'id': 'a', 'title': ' ', 'status': 'pending'}
        for data in ({'title': 'T', 'description': None}, {'title': '  '}, {'title': 'T', 'steps': [step]}):
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, 'Invalid goal'):
                self.runtime.store.create_goal(data)
        self.assertEqual(self.runtime.store.list_goals(), [])

    async def test_bad_step_status_gives_a_short_bad_request(self):
        goal = self.make_goal()
        steps = [{'id': 'a', 'title': 'Private step text', 'status': 'done'}]
        status, body = await self.request(f"/goals/{goal['id']}", {'steps': steps}, 'PATCH')
        self.assertEqual(status, 400)
        self.assertEqual(body['error'], 'Invalid goal steps.0.status: unsupported value')

    async def test_title_and_steps_are_saved_together_or_not_at_all(self):
        goal = self.make_goal()
        step = {'id': 'one', 'title': 'Book the venue', 'status': 'pending'}
        await self.runtime.operate('goals', {'action': 'update', 'id': goal['id'],
                                             'title': 'Plan the kite festival', 'steps': [step]})
        saved = self.saved(goal)
        self.assertEqual((saved['title'], saved['steps']), ('Plan the kite festival', [step]))
        for title, steps in (('  ', []), ('Another title', [{'id': 'two'}])):
            with self.subTest(title=title), self.assertRaisesRegex(ValueError, 'Invalid goal'):
                await self.runtime.operate('goals', {'action': 'update', 'id': goal['id'],
                                                     'title': title, 'steps': steps})
        self.assertEqual(self.saved(goal), saved)

    async def test_owner_route_cannot_complete_a_step(self):
        goal = self.make_goal()
        steps = [{'id': 'one', 'title': 'Book the venue', 'status': 'completed'}]
        status, body = await self.request(f"/goals/{goal['id']}", {'steps': steps}, 'PATCH')
        self.assertEqual(status, 400)
        self.assertRegex(body['error'], 'evidence')
        self.assertEqual(self.saved(goal)['steps'], [])

    async def test_agent_steps_that_are_not_a_list_keep_the_existing_steps(self):
        step = {'id': 'one', 'title': 'Book the venue', 'status': 'pending'}
        goal = self.runtime.store.create_goal(dict(title='Plan the festival', steps=[step]))
        for steps in ('Book the hall', None, {'id': 'two'}):
            with self.subTest(steps=steps), self.assertRaisesRegex(ValueError, 'Invalid goal steps'):
                await self.runtime.operate('goals', {'action': 'update', 'id': goal['id'], 'steps': steps})
        self.assertEqual(self.saved(goal)['steps'], [step])

    async def test_agent_goal_with_steps_that_are_not_a_list_is_not_created(self):
        with self.assertRaisesRegex(ValueError, 'Invalid goal steps'):
            await self.runtime.operate('goals', {'action': 'create', 'title': 'Plan', 'steps': 'Book the hall'})
        self.assertEqual(self.runtime.store.list_goals(), [])

    async def test_agent_goal_without_steps_is_created_empty(self):
        for args in ({}, {'steps': None}):
            with self.subTest(args=args):
                goal = await self.runtime.operate('goals', {'action': 'create', 'title': 'Plan', **args})
                self.assertEqual(goal['steps'], [])

    async def test_agent_text_steps_become_pending_steps(self):
        goal = self.make_goal()
        await self.runtime.operate('goals', {'action': 'update', 'id': goal['id'], 'steps': ['Book the hall']})
        [step] = self.saved(goal)['steps']
        self.assertEqual((step['title'], step['status']), ('Book the hall', 'pending'))
