import json
import unittest
from pathlib import Path

from harness.agents.playbooks import PLAYBOOKS, PlaybookCatalog
from harness.application.runtime import Runtime
from harness.core.config import Config
from harness.persistence.store import LocalStore
from tests.offline_loop import OfflineAsyncCase, RetryTemporaryDirectory


class PlaybooksTests(OfflineAsyncCase):
    async def asyncSetUp(self):
        self.tmp = RetryTemporaryDirectory(dir=Path.cwd())
        self.root = Path(self.tmp.name)
        self.config = Config(
            root=self.root,
            data_dir=self.root / ".assistant",
            port=8787,
            token="x" * 32,
            encryption_secret="y" * 32,
            api_key="synthetic-key",
        )
        self.store = LocalStore(":memory:")
        self.runtime = Runtime(self.config, store=self.store)

    async def asyncTearDown(self):
        await self.runtime.close()
        self.tmp.cleanup()

    async def test_catalog_lists_five_curated_playbooks_and_deep_copies(self):
        catalog = PlaybookCatalog()
        listed = catalog.list()
        self.assertEqual(len(listed), 5)
        self.assertEqual([item["id"] for item in listed], [item["id"] for item in PLAYBOOKS])
        listed[0]["name"] = "Mutated"
        self.assertEqual(catalog.get("morning-executive-brief")["name"], "Morning Executive Brief")
        with self.assertRaisesRegex(ValueError, "Playbook not found"):
            catalog.get("does-not-exist")

    async def test_get_playbooks_route(self):
        response = await self.runtime.dispatch("GET", "/api/playbooks")
        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.body)
        self.assertEqual(len(payload["playbooks"]), 5)
        ids = {item["id"] for item in payload["playbooks"]}
        self.assertEqual(
            ids,
            {
                "morning-executive-brief",
                "deep-competitor-research",
                "inbox-triage-drafter",
                "spreadsheet-health-audit",
                "change-only-web-monitor",
            },
        )

    async def test_launch_workflow_playbooks_with_default_and_custom_prompts(self):
        brief = await self.runtime.dispatch(
            "POST",
            "/api/playbooks/morning-executive-brief/launch",
            {},
        )
        self.assertEqual(brief.status_code, 201)
        brief_data = json.loads(brief.body)
        self.assertEqual(brief_data["playbookId"], "morning-executive-brief")
        self.assertEqual(brief_data["kind"], "workflow")
        self.assertEqual(len(brief_data["resource"]["nodes"]), 4)
        self.assertEqual(brief_data["resource"]["output"], "answer")

        research = await self.runtime.dispatch(
            "POST",
            "/api/playbooks/deep-competitor-research/launch",
            {"prompt": "Compare local-first AI agent harnesses in 2026."},
        )
        self.assertEqual(research.status_code, 201)
        research_data = json.loads(research.body)
        self.assertEqual(research_data["resource"]["prompt"], "Compare local-first AI agent harnesses in 2026.")
        self.assertEqual(len(research_data["resource"]["nodes"]), 5)

        events = [event for event in self.store.list_events(50) if event["type"] == "playbook.launched"]
        self.assertEqual(len(events), 2)

    async def test_launch_schedule_playbook_sets_changes_only_delivery(self):
        response = await self.runtime.dispatch(
            "POST",
            "/api/playbooks/change-only-web-monitor/launch",
            {"prompt": "Watch changelog pages for breaking API updates.", "intervalMinutes": 120},
        )
        self.assertEqual(response.status_code, 201)
        data = json.loads(response.body)
        self.assertEqual(data["playbookId"], "change-only-web-monitor")
        self.assertEqual(data["kind"], "schedule")
        schedule = data["resource"]
        self.assertEqual(schedule["intervalSeconds"], 7200)
        self.assertEqual(schedule["prompt"], "Watch changelog pages for breaking API updates.")
        self.assertEqual(self.store.get_setting(f"deliveryPolicy:{schedule['id']}"), "changes")

    async def test_launch_validation_rejects_bad_inputs(self):
        missing = await self.runtime.dispatch("POST", "/api/playbooks/unknown/launch", {})
        self.assertEqual(missing.status_code, 404)

        bad_interval = await self.runtime.dispatch(
            "POST",
            "/api/playbooks/change-only-web-monitor/launch",
            {"intervalMinutes": 0},
        )
        self.assertEqual(bad_interval.status_code, 400)

        wrong_kind_override = await self.runtime.dispatch(
            "POST",
            "/api/playbooks/morning-executive-brief/launch",
            {"intervalMinutes": 30},
        )
        self.assertEqual(wrong_kind_override.status_code, 400)

        bad_model = await self.runtime.dispatch(
            "POST",
            "/api/playbooks/morning-executive-brief/launch",
            {"model": "not-a-valid-model"},
        )
        self.assertEqual(bad_model.status_code, 400)


if __name__ == "__main__":
    unittest.main()
