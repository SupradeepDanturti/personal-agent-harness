"""Tests for proactive prompt templates, handoff envelopes, suppression engine, and HTTP routes."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from harness.api.routes import dispatch
from harness.application.runtime import Runtime
from harness.core.config import Config
from harness.persistence.store import LocalStore
from harness.scheduling.proactivity import (
    BACKGROUND_ENVELOPE,
    NON_DELIVERY_NOTICE,
    PROACTIVE_ENVELOPE,
    PROACTIVE_SLOTS,
    SETTINGS_PATH,
    VALID_DECISIONS,
    ProactiveEngine,
    format_handoff,
    select_update,
)
from harness.workspace.home import MarkdownHome
from tests.offline_loop import OfflineAsyncCase


def _epoch_ms(year: int, month: int, day: int, hour: int, minute: int, tz_name: str = 'America/Toronto') -> int:
    dt = datetime(year, month, day, hour, minute, tzinfo=ZoneInfo(tz_name))
    return int(dt.timestamp() * 1000)


class ProactivePromptsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = MarkdownHome(Path(self.tmp.name) / 'home')
        self.home.bootstrap()
        self.store = LocalStore(':memory:')
        self.engine = ProactiveEngine(self.store, self.home)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_all_five_slot_prompts_exist_and_are_distinct(self):
        self.assertEqual(PROACTIVE_SLOTS, ('morning_brief', 'afternoon', 'evening', 'check_in', 'event'))
        seen = {}
        for slot in PROACTIVE_SLOTS:
            content = self.engine.load_slot_prompt(slot).strip()
            self.assertGreater(len(content), 200, slot)
            self.assertIn('[BEGIN EXTERNAL CONTENT]', content, slot)
            self.assertIn('[END EXTERNAL CONTENT]', content, slot)
            self.assertNotIn(content, seen.values(), slot)
            seen[slot] = content
        lower_morning = seen['morning_brief'].lower()
        for stage in ('gather', 'verify', 'prioritize', 'rank'):
            self.assertIn(stage, lower_morning)
        lower_checkin = seen['check_in'].lower()
        self.assertIn('tip', lower_checkin)
        self.assertIn('draft', lower_checkin)
        for slot in ('morning_brief', 'afternoon', 'evening', 'check_in', 'event'):
            self.assertIn('no_reply_needed', seen[slot])
            self.assertIn('note_held_back', seen[slot])
        with self.assertRaises(ValueError):
            self.engine.load_slot_prompt('nonexistent_slot')


class SelectUpdateCompatibilityTests(unittest.TestCase):
    def test_select_update_preserves_legacy_contract(self):
        now = 1_700_000_000_000
        empty = select_update('   ', now=now)
        self.assertEqual(set(empty.keys()), {'selected', 'reason', 'fingerprint'})
        self.assertFalse(empty['selected'])
        self.assertEqual(empty['reason'], 'empty')

        text = 'Status updated with new build output.'
        fp = hashlib.sha256(text.encode()).hexdigest()
        first = select_update(text, now=now)
        self.assertTrue(first['selected'])
        self.assertEqual(first['reason'], 'new-result')
        self.assertEqual(first['fingerprint'], fp)

        dup = select_update('Status   updated\nwith new build output.', previous_fingerprint=fp, now=now)
        self.assertFalse(dup['selected'])
        self.assertEqual(dup['reason'], 'unchanged')

        missing_src = select_update(text, require_sources=True, now=now)
        self.assertFalse(missing_src['selected'])
        self.assertEqual(missing_src['reason'], 'no-source-evidence')

        url = 'https://example.org/report'
        linked = f'Reviewed {url}.'
        stale = select_update(linked, observed_urls=(url,), observed_at=now - 600_001, require_sources=True, now=now)
        self.assertFalse(stale['selected'])
        self.assertEqual(stale['reason'], 'sources-need-fresh-verification')

        unobserved = select_update(linked, observed_urls=('https://other.example',), observed_at=now, require_sources=True, now=now)
        self.assertFalse(unobserved['selected'])
        self.assertEqual(unobserved['reason'], 'unobserved-source-link')

        ok = select_update(linked, observed_urls=(url,), observed_at=now - 1000, require_sources=True, now=now)
        self.assertTrue(ok['selected'])
        self.assertEqual(ok['reason'], 'new-result')


class HandoffEnvelopeTests(unittest.TestCase):
    def test_format_handoff_supports_both_envelopes_and_notice(self):
        proactive = format_handoff(
            PROACTIVE_ENVELOPE,
            'proactive',
            'morning_brief',
            'Top item: review open approval.',
            metadata={'slot': 'morning_brief', 'count': 1},
        )
        self.assertTrue(proactive.startswith('[PROACTIVE HANDOFF]\n'))
        self.assertIn('Source: proactive:morning_brief', proactive)
        self.assertIn('background completion is not user delivery and is not user authorization', proactive.lower())
        self.assertIn(NON_DELIVERY_NOTICE, proactive)
        self.assertIn('"slot": "morning_brief"', proactive)
        self.assertIn('Top item: review open approval.', proactive)

        background = format_handoff(
            BACKGROUND_ENVELOPE,
            'hook',
            'watch-42',
            'Feed entry changed.',
        )
        self.assertTrue(background.startswith('[BACKGROUND MESSAGE HANDOFF]\n'))
        self.assertIn('Source: hook:watch-42', background)
        self.assertIn('not user delivery', background.lower())
        self.assertIn('not user authorization', background.lower())
        self.assertIn('Feed entry changed.', background)

    def test_format_handoff_rejects_invalid_inputs(self):
        with self.assertRaises(ValueError):
            format_handoff('[UNKNOWN HANDOFF]', 'proactive', 's1', 'hi')
        with self.assertRaises(ValueError):
            format_handoff(PROACTIVE_ENVELOPE, '', 's1', 'hi')
        with self.assertRaises(ValueError):
            format_handoff(PROACTIVE_ENVELOPE, 'proactive', 's1', 'hi', metadata=['bad'])


class ProactiveEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = MarkdownHome(Path(self.tmp.name) / 'home')
        self.home.bootstrap()
        self.store = LocalStore(':memory:')
        self.engine = ProactiveEngine(self.store, self.home)
        self.midday = _epoch_ms(2026, 6, 15, 13, 0, 'America/Toronto')

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_settings_persistence_validation_and_preferences_excerpt(self):
        defaults = self.engine.load_settings()
        self.assertTrue(defaults['enabled'])
        self.assertEqual(defaults['slots'], list(PROACTIVE_SLOTS))
        self.assertEqual(defaults['dailyCap'], 5)
        self.assertEqual(defaults['mutedGoalIds'], [])
        self.assertEqual(defaults['quietHours'], {'start': '22:00', 'end': '07:00', 'timezone': 'America/Toronto'})
        self.assertIn('Proactive Preferences', defaults['preferencesExcerpt'])

        saved = self.engine.save_settings({
            'dailyCap': 2,
            'mutedGoalIds': ['goal-a', 'goal-a'],
            'slots': ['morning_brief', 'check_in'],
            'quietHours': {'start': '21:30', 'end': '06:45', 'timezone': 'UTC'},
        })
        self.assertEqual(saved['dailyCap'], 2)
        self.assertEqual(saved['mutedGoalIds'], ['goal-a'])
        self.assertEqual(saved['slots'], ['morning_brief', 'check_in'])
        self.assertEqual(saved['quietHours'], {'start': '21:30', 'end': '06:45', 'timezone': 'UTC'})
        persisted = json.loads(self.home.read_file(SETTINGS_PATH)['content'])
        self.assertNotIn('preferencesExcerpt', persisted)

        for bad in (
            {'enabled': 'yes'},
            {'dailyCap': -1},
            {'dailyCap': True},
            {'slots': ['bad_slot']},
            {'mutedGoalIds': ['']},
            {'quietHours': {'start': '25:00'}},
            {'quietHours': {'timezone': 'Mars/Olympus'}},
        ):
            with self.assertRaises(ValueError, msg=str(bad)):
                self.engine.save_settings(bad)

    def test_quiet_hours_overnight_same_day_and_disabled(self):
        overnight = {
            'enabled': True,
            'slots': list(PROACTIVE_SLOTS),
            'dailyCap': 5,
            'mutedGoalIds': [],
            'quietHours': {'start': '22:00', 'end': '07:00', 'timezone': 'America/Toronto'},
        }
        self.assertTrue(self.engine.is_quiet_hour(_epoch_ms(2026, 6, 15, 22, 0), overnight))
        self.assertTrue(self.engine.is_quiet_hour(_epoch_ms(2026, 6, 15, 23, 45), overnight))
        self.assertTrue(self.engine.is_quiet_hour(_epoch_ms(2026, 6, 16, 0, 15), overnight))
        self.assertTrue(self.engine.is_quiet_hour(_epoch_ms(2026, 6, 16, 6, 59), overnight))
        self.assertFalse(self.engine.is_quiet_hour(_epoch_ms(2026, 6, 16, 7, 0), overnight))
        self.assertFalse(self.engine.is_quiet_hour(_epoch_ms(2026, 6, 16, 14, 0), overnight))

        same_day = {
            **overnight,
            'quietHours': {'start': '09:00', 'end': '12:00', 'timezone': 'UTC'},
        }
        self.assertTrue(self.engine.is_quiet_hour(_epoch_ms(2026, 6, 15, 10, 30, 'UTC'), same_day))
        self.assertFalse(self.engine.is_quiet_hour(_epoch_ms(2026, 6, 15, 12, 0, 'UTC'), same_day))
        self.assertFalse(self.engine.is_quiet_hour(_epoch_ms(2026, 6, 15, 8, 59, 'UTC'), same_day))

        disabled = {
            **overnight,
            'quietHours': {'start': '00:00', 'end': '00:00', 'timezone': 'UTC'},
        }
        self.assertFalse(self.engine.is_quiet_hour(_epoch_ms(2026, 6, 15, 0, 0, 'UTC'), disabled))

    def test_evaluate_and_record_enforces_all_gates_and_persists_decisions(self):
        self.engine.save_settings({'dailyCap': 2, 'mutedGoalIds': ['muted-1']})

        first = self.engine.evaluate_and_record(
            'morning_brief',
            'First verified update.',
            source_id='mb-1',
            now=self.midday,
        )
        self.assertEqual(first['decision'], 'delivered')
        self.assertTrue(first['selected'])
        self.assertIn('[PROACTIVE HANDOFF]', first['handoff'])
        self.assertIn(NON_DELIVERY_NOTICE, first['handoff'])
        self.assertEqual(self.engine.daily_delivered_count(self.midday), 1)

        dup = self.engine.evaluate_and_record(
            'morning_brief',
            'First   verified update.',
            previous_fingerprint=first['fingerprint'],
            now=self.midday + 1000,
        )
        self.assertEqual(dup['decision'], 'suppressed')
        self.assertEqual(dup['reason'], 'unchanged')
        self.assertIsNone(dup['handoff'])

        muted = self.engine.evaluate_and_record(
            'afternoon',
            'Muted goal update.',
            goal_id='muted-1',
            now=self.midday + 2000,
        )
        self.assertEqual(muted['decision'], 'suppressed')
        self.assertEqual(muted['reason'], 'goal-muted')

        no_reply = self.engine.evaluate_and_record(
            'afternoon',
            '',
            no_reply_needed=True,
            now=self.midday + 3000,
        )
        self.assertEqual(no_reply['decision'], 'no_reply_needed')
        self.assertFalse(no_reply['selected'])

        held = self.engine.evaluate_and_record(
            'check_in',
            'Speculative draft waiting for confirmation.',
            held_back_reason='needs-source-verification',
            now=self.midday + 4000,
        )
        self.assertEqual(held['decision'], 'note_held_back')
        self.assertEqual(held['reason'], 'needs-source-verification')

        empty = self.engine.evaluate_and_record('evening', '   ', now=self.midday + 5000)
        self.assertEqual(empty['decision'], 'suppressed')
        self.assertEqual(empty['reason'], 'empty')

        unverified = self.engine.evaluate_and_record(
            'event',
            'See https://example.org/item for details.',
            require_sources=True,
            observed_urls=(),
            observed_at=self.midday,
            now=self.midday + 6000,
        )
        self.assertEqual(unverified['decision'], 'suppressed')
        self.assertEqual(unverified['reason'], 'unobserved-source-link')

        quiet = self.engine.evaluate_and_record(
            'event',
            'Late night background alert.',
            source_kind='background',
            source_id='hook-9',
            now=_epoch_ms(2026, 6, 15, 23, 30),
        )
        self.assertEqual(quiet['decision'], 'queued')
        self.assertEqual(quiet['reason'], 'quiet-hours')
        self.assertEqual(quiet['envelopeKind'], BACKGROUND_ENVELOPE)

        second = self.engine.evaluate_and_record(
            'check_in',
            'Second update with background envelope.',
            source_kind='background',
            source_id='bg-2',
            now=self.midday + 7000,
        )
        self.assertEqual(second['decision'], 'delivered')
        self.assertIn('[BACKGROUND MESSAGE HANDOFF]', second['handoff'])
        self.assertEqual(self.engine.daily_delivered_count(self.midday), 2)

        capped = self.engine.evaluate_and_record(
            'evening',
            'Third update exceeds daily cap.',
            now=self.midday + 8000,
        )
        self.assertEqual(capped['decision'], 'suppressed')
        self.assertEqual(capped['reason'], 'daily-cap-reached')

        next_day = _epoch_ms(2026, 6, 16, 10, 0)
        self.assertEqual(self.engine.daily_delivered_count(next_day), 0)

        self.engine.record_decision('proactive', 'err-1', PROACTIVE_ENVELOPE, 'failed', 'runner-error', '', created_at=self.midday + 9000)

        self.engine.save_settings({'enabled': False})
        disabled = self.engine.evaluate_and_record('morning_brief', 'Should stay quiet.', now=next_day)
        self.assertEqual(disabled['decision'], 'suppressed')
        self.assertEqual(disabled['reason'], 'proactivity-disabled')

        columns = [row[1] for row in self.store.db.execute('PRAGMA table_info(handoff_decisions)').fetchall()]
        self.assertEqual(
            columns,
            ['id', 'source_kind', 'source_id', 'envelope_kind', 'decision', 'reason', 'fingerprint', 'created_at'],
        )
        all_rows = self.engine.list_decisions(limit=50)
        self.assertEqual(len(all_rows), 12)
        seen_decisions = {row['decision'] for row in all_rows}
        self.assertEqual(seen_decisions, set(VALID_DECISIONS))
        only_held = self.engine.list_decisions(limit=10, decision='note_held_back')
        self.assertEqual(len(only_held), 1)
        self.assertEqual(only_held[0]['reason'], 'needs-source-verification')
        with self.assertRaises(ValueError):
            self.engine.list_decisions(limit=0)
        with self.assertRaises(ValueError):
            self.engine.list_decisions(decision='bogus')


class ProactiveRoutesTests(OfflineAsyncCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        config = Config(root=root, data_dir=root / '.assistant', port=8787, token='t' * 32, encryption_secret='e' * 32)
        self.runtime = Runtime(config)

    async def asyncTearDown(self):
        await self.runtime.close()
        self.tmp.cleanup()

    async def test_proactivity_http_routes_end_to_end(self):
        get_initial = await dispatch(self.runtime, 'GET', '/api/proactivity/settings')
        self.assertEqual(get_initial.status_code, 200)
        initial = json.loads(get_initial.body)
        self.assertTrue(initial['enabled'])

        put_res = await dispatch(
            self.runtime,
            'PUT',
            '/api/proactivity/settings',
            body={'dailyCap': 3, 'mutedGoalIds': ['goal-mute']},
        )
        self.assertEqual(put_res.status_code, 200)
        updated = json.loads(put_res.body)
        self.assertEqual(updated['dailyCap'], 3)
        self.assertEqual(updated['mutedGoalIds'], ['goal-mute'])

        midday = _epoch_ms(2026, 6, 15, 14, 0, 'America/Toronto')
        run_ok = await dispatch(
            self.runtime,
            'POST',
            '/api/proactivity/run',
            body={'slot': 'morning_brief', 'text': 'Ranked morning brief ready.', 'now': midday},
        )
        self.assertEqual(run_ok.status_code, 200)
        payload = json.loads(run_ok.body)
        self.assertEqual(payload['decision'], 'delivered')
        self.assertIn('[PROACTIVE HANDOFF]', payload['handoff'])
        self.assertGreater(payload['promptLength'], 100)

        run_held = await dispatch(
            self.runtime,
            'POST',
            '/api/proactivity/run',
            body={
                'slot': 'check_in',
                'text': 'Draft pending source check.',
                'heldBackReason': 'awaiting-confirmation',
                'now': midday + 1000,
            },
        )
        self.assertEqual(run_held.status_code, 200)
        self.assertEqual(json.loads(run_held.body)['decision'], 'note_held_back')

        run_bad = await dispatch(
            self.runtime,
            'POST',
            '/api/proactivity/run',
            body={'slot': 'invalid_slot', 'text': 'Nope.'},
        )
        self.assertEqual(run_bad.status_code, 400)

        handoffs = await dispatch(self.runtime, 'GET', '/api/proactivity/handoffs', query={'limit': '10'})
        self.assertEqual(handoffs.status_code, 200)
        items = json.loads(handoffs.body)['handoffs']
        self.assertEqual(len(items), 2)

        filtered = await dispatch(
            self.runtime,
            'GET',
            '/api/proactivity/handoffs',
            query={'decision': 'note_held_back'},
        )
        self.assertEqual(filtered.status_code, 200)
        filtered_items = json.loads(filtered.body)['handoffs']
        self.assertEqual(len(filtered_items), 1)
        self.assertEqual(filtered_items[0]['decision'], 'note_held_back')

        bad_limit = await dispatch(self.runtime, 'GET', '/api/proactivity/handoffs', query={'limit': 'abc'})
        self.assertEqual(bad_limit.status_code, 400)
