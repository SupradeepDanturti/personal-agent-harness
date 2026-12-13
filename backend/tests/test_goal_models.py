"""The goal models hold every rule about what a goal may contain (#49)."""
import unittest

from harness.persistence.goal_models import Goal, GoalPatch

STEP = {'id': 'a', 'title': 'Book the venue', 'status': 'pending'}
GOAL = {'id': 'g', 'title': 'Plan the festival', 'description': '', 'status': 'active',
        'steps': [], 'createdAt': 1, 'updatedAt': 1}


class GoalModelTests(unittest.TestCase):
    def test_completed_step_keeps_its_result(self):
        step = {**STEP, 'status': 'completed', 'result': 'Booked'}
        self.assertEqual(Goal.model_validate({**GOAL, 'steps': [step]}).model_dump()['steps'], [step])

    def test_invalid_goals_are_rejected(self):
        cases = [{'title': '  '}, {'title': 'x' * 201}, {'title': 'Plan\nthe festival'}, {'description': None},
                 {'description': 'x' * 12001}, {'status': 'done'},
                 {'steps': [{'id': 'a'}]}, {'steps': [{**STEP, 'title': ' '}]}, {'steps': [STEP, STEP]},
                 {'steps': [{**STEP, 'id': str(n)} for n in range(101)]}]
        for change in cases:
            with self.subTest(change=str(change)[:60]), self.assertRaises(ValueError):
                Goal.model_validate({**GOAL, **change})

    def test_patch_rejects_protected_fields_and_empty_edits(self):
        for patch in ({}, {'expectedRevision': 1}, {'id': 'other'}, {'createdAt': 2}, {'updatedAt': 2}, {'titel': 'Typo'}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                GoalPatch.model_validate(patch)

    def test_title_is_saved_without_surrounding_spaces(self):
        self.assertEqual(Goal.model_validate({**GOAL, 'title': '  Plan  '}).title, 'Plan')

    def test_patch_covers_exactly_the_editable_fields(self):
        self.assertEqual(set(GoalPatch.model_fields),
                         set(Goal.model_fields) - {'id', 'createdAt', 'updatedAt'} | {'parentId', 'expectedRevision'})
